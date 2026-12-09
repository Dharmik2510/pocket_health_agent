"""The agent's tools: their specs (what the model sees) and their approval tiers.

Approval tiers answer the brief's question "which tools can it call without a person?":

* READ_ONLY: the agent calls these freely. They have no side effects and are safe to retry.
* CONTROL: end the agent's turn. ``submit_assessment`` returns its structured answer,
  ``ask_human`` hands the case to a person.
* Not exposed at all: submitting to the insurer. The agent *proposes*; the workflow submits,
  and only after deterministic guardrails pass. A model can never send anything by itself.
"""

from typing import Any

READ_ONLY = frozenset(
    {"get_order", "check_coverage", "lookup_auth_requirement", "get_payer_guide", "get_clinical_documents",
     "get_payer_response"}
)
CONTROL = frozenset({"submit_assessment", "ask_human"})

ROUTES_INITIAL = ["not_required", "ready_to_submit", "missing_evidence", "criteria_not_met", "needs_human"]
ROUTES_RESPONSE = ["resubmit_with_info", "missing_evidence", "request_peer_to_peer", "accept_denial", "needs_human"]


def _fn(name: str, description: str, properties: dict[str, Any] | None = None, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties or {}, "required": required or []},
        },
    }


_CITATION = {
    "type": "object",
    "properties": {
        "source_id": {"type": "string", "description": "doc_id of the document quoted"},
        "quote": {"type": "string", "description": "Exact words copied from that document"},
    },
    "required": ["source_id", "quote"],
}


def tool_specs(routes: list[str]) -> list[dict[str, Any]]:
    """OpenAI-format tool specs. ``routes`` limits which routes are valid for this mode."""
    return [
        _fn("get_order", "The imaging order: patient, CPT and ICD-10 codes, priority, appointment, insurer."),
        _fn("check_coverage", "Is the member's coverage active on the appointment date? (eligibility roster)"),
        _fn("lookup_auth_requirement", "Does the insurer's table say this CPT code needs authorization?"),
        _fn("get_payer_guide", "The insurer's full prior-authorization guide, including medical-necessity criteria."),
        _fn("get_clinical_documents", "The clinical note behind the order, plus any addenda a reviewer added. "
                                      "Each has a doc_id you must use when citing."),
        _fn("get_payer_response", "The insurer's latest decision on this request (only after a pend or denial)."),
        _fn("ask_human", "Stop and hand the case to a person. Use when you cannot decide safely.",
            {"reason": {"type": "string"}, "question": {"type": "string"}}, ["reason"]),
        _fn(
            "submit_assessment",
            "Return your final, structured assessment. This ends your turn.",
            {
                "route": {"type": "string", "enum": routes},
                "summary": {"type": "string", "description": "Two or three sentences a coordinator can act on"},
                "criteria": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "criterion": {"type": "string", "description": "The criterion, as the guide states it"},
                            "status": {"type": "string", "enum": ["met", "not_met", "unknown"]},
                            "evidence": {"type": "array", "items": _CITATION},
                            "note": {"type": "string"},
                        },
                        "required": ["criterion", "status", "evidence"],
                    },
                },
                "justification": {
                    "type": "array",
                    "description": "The clinical justification for the insurer. Every statement must cite.",
                    "items": {
                        "type": "object",
                        "properties": {"statement": {"type": "string"}, "citations": {"type": "array", "items": _CITATION}},
                        "required": ["statement", "citations"],
                    },
                },
                "missing_information": {"type": "array", "items": {"type": "string"}},
                "concerns": {"type": "array", "items": {"type": "string"},
                             "description": "Anything missing, odd or contradictory in the order or note"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "recommended_next_step": {"type": "string"},
            },
            ["route", "summary", "criteria", "justification", "confidence"],
        ),
    ]
