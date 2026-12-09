"""Northlake's reviewer: the shared LLM endpoint, or an offline stand-in.

The endpoint is a language model and "can be wrong", so every answer goes through
``to_decision`` which validates shape and internal consistency before the workflow acts.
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

from prior_auth.domain.models import AgentMode, Order, PayerDecision, Route, SourceDocument
from prior_auth.errors import NonRetryableError, RetryableError
from prior_auth.payers import northlake_heuristics

STATUSES = {"APPROVED", "PENDED", "DENIED"}
REASONS_FOR = {
    "APPROVED": {"CRITERIA_MET"},
    "PENDED": {"MISSING_INFORMATION", "UNSUPPORTED_STATEMENT"},
    "DENIED": {"CRITERIA_NOT_MET", "UNSUPPORTED_STATEMENT"},
}


class Reviewer(Protocol):
    async def review(self, request: dict[str, Any]) -> dict[str, Any]: ...


class DatabricksReviewer:
    """Calls the shared ``northlake-reviewer`` endpoint exactly as its doc describes."""

    def __init__(self, base_url: str, token: str, model: str) -> None:
        # max_retries=0: Temporal owns retries, with backoff and visibility.
        self._client = AsyncOpenAI(api_key=token, base_url=base_url, timeout=90, max_retries=0)
        self._model = model

    async def review(self, request: dict[str, Any]) -> dict[str, Any]:
        try:
            reply = await self._client.chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": json.dumps(request)}],
                max_tokens=1500,
            )
        except RateLimitError as e:
            raise RetryableError(f"reviewer rate limited: {e}", _retry_after(e)) from e
        except (APIConnectionError, APITimeoutError, InternalServerError) as e:
            raise RetryableError(f"reviewer unavailable: {e}") from e
        except AuthenticationError as e:
            raise NonRetryableError("reviewer rejected the key (it may have expired)") from e
        except BadRequestError as e:
            body = getattr(e, "body", None)
            raise NonRetryableError(f"reviewer rejected the request: {json.dumps(body)[:600] if body else e}") from e
        content = reply.choices[0].message.content or ""
        try:
            return _parse_json(content)
        except ValueError as e:
            # The reviewer is an LLM: an unparseable answer is worth one more try.
            raise RetryableError(f"reviewer returned non-JSON: {content[:200]!r}") from e


class OfflineReviewer:
    """Deterministic stand-in that applies Northlake's criteria with simple rules."""

    def __init__(self, today: date) -> None:
        self._today = today

    async def review(self, request: dict[str, Any]) -> dict[str, Any]:
        attachments = request.get("attachments") or []
        if not attachments:
            return _decision("PENDED", "MISSING_INFORMATION", "No clinical note was attached.",
                             missing=["The clinical note"])
        order = Order(
            order_id="", patient_ref="", payer_name="Northlake Health Plan", payer_id="northlake",
            member_id=request.get("member_id", ""), cpt_code=request.get("cpt_code", ""),
            procedure_description="", diagnosis_codes=request.get("diagnosis_codes", []),
            priority=request.get("priority", "routine"), appointment_at=request.get("appointment_date", ""),
            clinical_note_ref="",
        )
        docs = [SourceDocument(doc_id=a.get("name", f"doc-{i}"), kind="attachment", text=a.get("text", ""))
                for i, a in enumerate(attachments)]
        result = northlake_heuristics.assess(order, docs, self._today, AgentMode.INITIAL_REVIEW)
        criteria = [{"criterion": c.criterion, "met": c.status == "met",
                     "evidence": c.evidence[0].quote if c.evidence else None} for c in result.criteria]
        if result.route is Route.READY_TO_SUBMIT:
            return _decision("APPROVED", "CRITERIA_MET", "The documentation meets Northlake's criteria.",
                             criteria=criteria)
        if result.route is Route.MISSING_EVIDENCE:
            return _decision("PENDED", "MISSING_INFORMATION", "More information is needed: "
                             + "; ".join(result.missing_information), criteria=criteria,
                             missing=result.missing_information)
        return _decision("DENIED", "CRITERIA_NOT_MET",
                         " ".join(result.concerns) or "The documentation does not meet Northlake's criteria.",
                         criteria=criteria)


def to_decision(raw: dict[str, Any], tracking_id: str) -> PayerDecision:
    """Validate the reviewer's answer. Shape errors raise (retry); logic errors are recorded."""
    status = str(raw.get("status", "")).upper()
    if status not in STATUSES:
        raise RetryableError(f"reviewer returned an unknown status {status!r}")
    reason = str(raw.get("reason_code", "")).upper()
    problems: list[str] = []
    if reason not in REASONS_FOR[status]:
        problems.append(f"reason code {reason!r} does not fit status {status}")
    missing = [str(x) for x in raw.get("missing_information") or []]
    unsupported = [str(x) for x in raw.get("unsupported_statements") or []]
    if status == "PENDED" and reason == "MISSING_INFORMATION" and not missing:
        problems.append("pended for missing information but listed none")
    if reason == "UNSUPPORTED_STATEMENT" and not unsupported:
        problems.append("flagged unsupported statements but listed none")
    criteria = [c for c in raw.get("criteria") or [] if isinstance(c, dict)]
    return PayerDecision(
        status=status,
        tracking_id=tracking_id,
        reason_code=reason,
        reason_text=str(raw.get("reason_text", "")),
        criteria=criteria,
        missing_information=missing,
        unsupported_statements=unsupported,
        reviewed_as=str(raw.get("reviewed_as", "")),
        peer_to_peer_available=bool(raw.get("peer_to_peer_available", False)),
        validation_problems=problems,
    )


def _decision(status: str, reason: str, text: str, criteria=None, missing=None) -> dict[str, Any]:
    return {
        "status": status, "reason_code": reason, "reason_text": text, "criteria": criteria or [],
        "missing_information": missing or [], "unsupported_statements": [], "reviewed_as": "routine",
        "peer_to_peer_available": status == "DENIED",
    }


def _parse_json(content: str) -> dict[str, Any]:
    text = content.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    if not text.startswith("{"):
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end == -1:
            raise ValueError("no JSON object")
        text = text[start : end + 1]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


def _retry_after(error: Exception) -> float | None:
    response = getattr(error, "response", None)
    value = response.headers.get("retry-after") if response is not None else None
    try:
        return float(value) if value else None
    except ValueError:
        return None
