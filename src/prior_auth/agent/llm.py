"""Model clients behind one interface (``ChatModel.complete``).

* ``DatabricksChatModel``: Claude Sonnet on the Databricks serving endpoint (OpenAI-compatible).
  Uses native tool calling, and falls back to a JSON protocol if the endpoint rejects tools.
* ``OfflineChatModel``: a deterministic stand-in that speaks the same tool protocol, so the
  whole system runs (and is testable) with no network and no key.

Errors are mapped to RetryableError / NonRetryableError; Temporal does the retrying.
"""

import json
import os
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

from prior_auth.agent.parsing import as_text, assessment_to_arguments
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
    """Claude on a Databricks serving endpoint, via the OpenAI-compatible API.

    Serving endpoints differ in what they accept (some reject `temperature` because the model
    runs with extended thinking; some reject native tools). Instead of failing the case, the
    client walks a short list of request "profiles" on HTTP 400 and remembers the first one
    that works for the rest of the process. The full error is kept for the operator.
    """

    # (name, use native tools?, send temperature?)
    # The build-night endpoint (claude-sonnet-5-5) rejects `temperature` outright, so no profile
    # sends it by default; set MODEL_TEMPERATURE=0 to try it first on endpoints that accept it.
    PROFILES = [("native", True, False), ("json-protocol", False, False)]

    def __init__(self, base_url: str, token: str, model: str, max_tokens: int = 2500) -> None:
        # max_retries=0 because Temporal owns retries (with backoff, limits and visibility).
        self._client = AsyncOpenAI(api_key=token, base_url=base_url, timeout=120, max_retries=0)
        self._model = model
        self._max_tokens = max_tokens
        self._profile = 0  # index into PROFILES; only moves forward
        if os.environ.get("MODEL_TEMPERATURE", "").strip():
            self.PROFILES = [("native-temperature", True, True), *self.PROFILES]

    async def complete(self, request: LlmRequest) -> LlmReply:
        errors: list[str] = []
        while True:
            name, native, temperature = self.PROFILES[self._profile]
            try:
                if native:
                    return await self._native(request, temperature)
                return await self._json_protocol(request)
            except BadRequestError as e:
                errors.append(f"{name}: {_error_text(e)}")
                if self._profile + 1 >= len(self.PROFILES):
                    raise NonRetryableError("model rejected every request profile: " + " | ".join(errors)) from e
                self._profile += 1  # degrade, don't fail
            except RateLimitError as e:
                raise RetryableError(f"model rate limited: {e}", _retry_after(e)) from e
            except (APIConnectionError, APITimeoutError, InternalServerError) as e:
                raise RetryableError(f"model unavailable: {e}") from e
            except AuthenticationError as e:
                raise NonRetryableError("the model rejected the key (the shared key stops working at 9pm)") from e

    async def _native(self, request: LlmRequest, temperature: bool) -> LlmReply:
        extra = {"temperature": float(os.environ.get("MODEL_TEMPERATURE", "0") or 0)} if temperature else {}
        resp = await self._client.chat.completions.create(
            model=self._model,
            messages=_clean(request.messages),
            tools=request.tools,
            tool_choice="auto",
            max_tokens=self._max_tokens,
            **extra,
        )
        msg = resp.choices[0].message
        calls = [ToolCallSpec(id=c.id, name=c.function.name, arguments=c.function.arguments or "{}")
                 for c in (msg.tool_calls or [])]
        label = self._model
        return LlmReply(content=as_text(msg.content), tool_calls=calls, model=label, tokens=_tokens(resp))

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
                messages.append({"role": m["role"], "content": m.get("content") or "(empty)"})
        resp = await self._client.chat.completions.create(
            model=self._model, messages=_merge_same_role(messages), max_tokens=self._max_tokens
        )
        content = as_text(resp.choices[0].message.content)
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


def _clean(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Anthropic rejects empty text blocks: an assistant turn that only calls tools gets content=None."""
    out = []
    for m in messages:
        m = dict(m)
        if m.get("role") == "assistant" and m.get("tool_calls") and not m.get("content"):
            m["content"] = None
        out.append(m)
    return out


def _merge_same_role(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Anthropic requires alternating roles; tool results turned into user turns can repeat."""
    merged: list[dict[str, Any]] = []
    for m in messages:
        if merged and merged[-1]["role"] == m["role"] and m["role"] != "system":
            merged[-1] = {**merged[-1], "content": merged[-1]["content"] + "\n\n" + m["content"]}
        else:
            merged.append(m)
    return merged


def _error_text(error: Exception) -> str:
    body = getattr(error, "body", None)
    if body:
        return json.dumps(body)[:600] if not isinstance(body, str) else body[:600]
    return str(error)[:600]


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
