"""Model clients behind one interface (``ChatModel.complete``).

* ``DatabricksChatModel``: Claude Sonnet on the Databricks serving endpoint (OpenAI-compatible).
  Uses native tool calling, and falls back to a JSON protocol if the endpoint rejects tools.
* ``OfflineChatModel``: a deterministic stand-in that speaks the same tool protocol, so the
  whole system runs (and is testable) with no network and no key.

Errors are mapped to RetryableError / NonRetryableError; Temporal does the retrying.
"""

import json
import re
from datetime import date
from typing import Any, Protocol

from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    RateLimitError,
)

from prior_auth.agent.parsing import assessment_to_arguments
from prior_auth.domain.models import (
    AgentMode,
    LlmReply,
    LlmRequest,
    Order,
    PayerDecision,
    SourceDocument,
    ToolCallSpec,
)
from prior_auth.errors import NonRetryableError, RetryableError


class ChatModel(Protocol):
    async def complete(self, request: LlmRequest) -> LlmReply: ...


# =========================================================================== Databricks


class DatabricksChatModel:
    def __init__(self, base_url: str, token: str, model: str, max_tokens: int = 2500) -> None:
        # max_retries=0 because Temporal owns retries (with backoff, limits and visibility).
        self._client = AsyncOpenAI(api_key=token, base_url=base_url, timeout=120, max_retries=0)
        self._model = model
        self._max_tokens = max_tokens
        self._json_mode = False  # flips on if the endpoint does not accept native tools

    async def complete(self, request: LlmRequest) -> LlmReply:
        try:
            if not self._json_mode:
                try:
                    return await self._native(request)
                except BadRequestError as e:
                    if "tool" not in str(e).lower():
                        raise
                    self._json_mode = True  # endpoint can't do tools: degrade, don't fail
            return await self._json_protocol(request)
        except RateLimitError as e:
            raise RetryableError(f"model rate limited: {e}", _retry_after(e)) from e
        except (APIConnectionError, APITimeoutError, InternalServerError) as e:
            raise RetryableError(f"model unavailable: {e}") from e
        except AuthenticationError as e:
            raise NonRetryableError("the model rejected the key (the shared key stops working at 9pm)") from e
        except BadRequestError as e:
            raise NonRetryableError(f"model rejected the request: {e}") from e

    async def _native(self, request: LlmRequest) -> LlmReply:
        resp = await self._client.chat.completions.create(
            model=self._model,
            messages=request.messages,
            tools=request.tools,
            tool_choice="auto",
            temperature=0,
            max_tokens=self._max_tokens,
        )
        msg = resp.choices[0].message
        calls = [ToolCallSpec(id=c.id, name=c.function.name, arguments=c.function.arguments or "{}")
                 for c in (msg.tool_calls or [])]
        return LlmReply(content=msg.content or "", tool_calls=calls, model=self._model, tokens=_tokens(resp))

    async def _json_protocol(self, request: LlmRequest) -> LlmReply:
        """Fallback: describe the tools in the prompt and ask for a JSON reply."""
        catalog = json.dumps([t["function"] for t in request.tools])
        protocol = (
            "\n\nTOOLS (reply with JSON only, no prose):\n" + catalog +
            '\nTo call tools reply {"tool_calls": [{"name": "...", "arguments": {...}}]}.'
        )
        messages: list[dict[str, Any]] = []
        for m in request.messages:
            if m["role"] == "system":
                messages.append({"role": "system", "content": m["content"] + protocol})
            elif m["role"] == "tool":
                messages.append({"role": "user", "content": f"TOOL RESULT {m.get('tool_call_id')}: {m['content']}"})
            elif m.get("tool_calls"):
                calls = [{"name": c["function"]["name"], "arguments": json.loads(c["function"]["arguments"] or "{}")}
                         for c in m["tool_calls"]]
                messages.append({"role": "assistant", "content": json.dumps({"tool_calls": calls})})
            else:
                messages.append({"role": m["role"], "content": m.get("content") or ""})
        resp = await self._client.chat.completions.create(
            model=self._model, messages=messages, temperature=0, max_tokens=self._max_tokens
        )
        content = resp.choices[0].message.content or ""
        calls: list[ToolCallSpec] = []
        match = re.search(r"\{.*\}", content, re.S)
        if match:
            try:
                data = json.loads(match.group(0))
                for i, c in enumerate(data.get("tool_calls") or []):
                    calls.append(ToolCallSpec(id=f"json_{request.step}_{i}", name=str(c.get("name")),
                                              arguments=json.dumps(c.get("arguments") or {})))
            except (json.JSONDecodeError, AttributeError):
                pass
        return LlmReply(content=content, tool_calls=calls, model=f"{self._model} (json mode)", tokens=_tokens(resp))


def _tokens(resp: Any) -> int:
    usage = getattr(resp, "usage", None)
    return int(getattr(usage, "total_tokens", 0) or 0)


def _retry_after(error: Exception) -> float | None:
    response = getattr(error, "response", None)
    value = response.headers.get("retry-after") if response is not None else None
    try:
        return float(value) if value else None
    except ValueError:
        return None


# =========================================================================== Offline


class OfflineChatModel:
    """A scripted stand-in for the model. Same protocol, deterministic, no network.

    It investigates in a fixed order, then asks the insurer's adapter for its rule-based
    assessment. Clearly labelled as offline everywhere it appears (model name, audit trail).
    """

    INITIAL_PLAN = ["get_order", "check_coverage", "lookup_auth_requirement", "get_payer_guide", "get_clinical_documents"]
    RESPONSE_PLAN = ["get_order", "get_payer_response", "get_clinical_documents"]

    def __init__(self, registry: Any, today: date) -> None:
        self._registry = registry
        self._today = today

    async def complete(self, request: LlmRequest) -> LlmReply:
        response_mode = any(
            "resubmit_with_info" in json.dumps(t) for t in request.tools if t["function"]["name"] == "submit_assessment"
        )
        plan = self.RESPONSE_PLAN if response_mode else self.INITIAL_PLAN
        results = _tool_results(request.messages)
        called = set(results)
        for name in plan:
            if name not in called:
                return _call(request.step, name, {})

        order = Order(**json.loads(results["get_order"]))
        if not response_mode:
            coverage = json.loads(results["check_coverage"])
            if not coverage.get("active", False):
                return _call(request.step, "ask_human", {"reason": f"coverage problem: {coverage.get('reason')}"})
            rule = json.loads(results["lookup_auth_requirement"])
            if rule.get("required") is False:
                return _call(request.step, "submit_assessment", {
                    "route": "not_required", "summary": rule.get("rule", ""), "criteria": [],
                    "justification": [], "confidence": 0.95})
        docs = [SourceDocument(**d) for d in json.loads(results["get_clinical_documents"])["documents"]]
        payer_response = PayerDecision(**json.loads(results["get_payer_response"])) if response_mode else None
        adapter = self._registry.get(order.payer_id)
        mode = AgentMode.PAYER_RESPONSE if response_mode else AgentMode.INITIAL_REVIEW
        assessment = adapter.heuristic_assessment(order, docs, self._today, mode, payer_response)
        return _call(request.step, "submit_assessment", assessment_to_arguments(assessment))


def _call(step: int, name: str, args: dict) -> LlmReply:
    return LlmReply(tool_calls=[ToolCallSpec(id=f"call_{step}_{name}", name=name, arguments=json.dumps(args))],
                    model="offline-heuristic")


def _tool_results(messages: list[dict]) -> dict[str, str]:
    """Map tool name -> latest result content, by pairing tool_call ids with their names."""
    names: dict[str, str] = {}
    out: dict[str, str] = {}
    for m in messages:
        for c in m.get("tool_calls") or []:
            names[c["id"]] = c["function"]["name"]
        if m.get("role") == "tool" and m.get("tool_call_id") in names:
            out[names[m["tool_call_id"]]] = m["content"]
    return out
