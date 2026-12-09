"""Turn the model's ``submit_assessment`` arguments into a typed Assessment, or explain why not.

Errors are returned as text so the agent loop can hand them back to the model for one more
try, rather than crashing the workflow on a malformed tool call.
"""

import json
from typing import Any

from prior_auth.domain.models import Assessment, Citation, CriterionAssessment, JustificationStatement, Route


class AssessmentError(ValueError):
    pass


def as_text(content: Any) -> str:
    """Model content as plain text: keeps text blocks, drops reasoning/thinking blocks."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type", "text") == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    return str(content)


def _citations(items: Any) -> list[Citation]:
    out = []
    for c in items or []:
        if isinstance(c, dict) and c.get("source_id") and c.get("quote"):
            out.append(Citation(source_id=str(c["source_id"]), quote=str(c["quote"])))
    return out


def parse_arguments(raw: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError as e:
        raise AssessmentError(f"arguments are not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise AssessmentError("arguments must be a JSON object")
    return data


def parse_assessment(raw: str | dict[str, Any], allowed_routes: list[str]) -> Assessment:
    data = parse_arguments(raw)
    route = str(data.get("route", ""))
    if route not in allowed_routes:
        raise AssessmentError(f"route must be one of {allowed_routes}, got {route!r}")
    try:
        confidence = float(data.get("confidence", 0))
    except (TypeError, ValueError):
        raise AssessmentError("confidence must be a number between 0 and 1") from None
    criteria = [
        CriterionAssessment(
            criterion=str(c.get("criterion", "")),
            status=str(c.get("status", "unknown")) if c.get("status") in {"met", "not_met", "unknown"} else "unknown",
            evidence=_citations(c.get("evidence")),
            note=str(c.get("note", "")),
        )
        for c in data.get("criteria") or []
        if isinstance(c, dict)
    ]
    justification = [
        JustificationStatement(statement=str(s.get("statement", "")), citations=_citations(s.get("citations")))
        for s in data.get("justification") or []
        if isinstance(s, dict) and s.get("statement")
    ]
    return Assessment(
        route=Route(route),
        summary=str(data.get("summary", "")),
        criteria=criteria,
        justification=justification,
        missing_information=[str(x) for x in data.get("missing_information") or []],
        concerns=[str(x) for x in data.get("concerns") or []],
        confidence=max(0.0, min(1.0, confidence)),
        recommended_next_step=str(data.get("recommended_next_step", "")),
    )


def assessment_to_arguments(a: Assessment) -> dict[str, Any]:
    """Inverse of parse_assessment (used by the offline model to speak the same protocol)."""
    return {
        "route": a.route.value,
        "summary": a.summary,
        "criteria": [
            {"criterion": c.criterion, "status": c.status, "note": c.note,
             "evidence": [{"source_id": e.source_id, "quote": e.quote} for e in c.evidence]}
            for c in a.criteria
        ],
        "justification": [
            {"statement": s.statement, "citations": [{"source_id": e.source_id, "quote": e.quote} for e in s.citations]}
            for s in a.justification
        ],
        "missing_information": a.missing_information,
        "concerns": a.concerns,
        "confidence": a.confidence,
        "recommended_next_step": a.recommended_next_step,
    }
