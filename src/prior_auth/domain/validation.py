"""Deterministic order validation: cheap checks that never need judgment.

A malformed order (missing CPT, bad ICD-10, no appointment) is rejected by the insurer
anyway, so we catch it before spending a model call and send it to a person instead.
"""

import re

from prior_auth.domain.clock import parse_dt
from prior_auth.domain.models import Order, ValidationResult

CPT_RE = re.compile(r"^\d{5}$")
# ICD-10-CM: letter, digit, digit/letter, optional dot + up to 4 alphanumerics (e.g. M54.16, Z87.891)
ICD10_RE = re.compile(r"^[A-TV-Z][0-9][0-9AB](\.[0-9A-TV-Z]{1,4})?$")


def validate_order(order: Order, known_payer: bool, note_exists: bool) -> ValidationResult:
    problems: list[str] = []
    if not order.order_id:
        problems.append("missing order_id")
    if not order.member_id:
        problems.append("missing member ID")
    if not known_payer:
        problems.append(f"no adapter for insurer {order.payer_name!r}")
    if not CPT_RE.match(order.cpt_code or ""):
        problems.append(f"missing or invalid CPT code {order.cpt_code!r}")
    if not order.diagnosis_codes:
        problems.append("no ICD-10 diagnosis code")
    for code in order.diagnosis_codes:
        if not ICD10_RE.match(code):
            problems.append(f"invalid ICD-10 code {code!r}")
    try:
        parse_dt(order.appointment_at)
    except (ValueError, TypeError):
        problems.append(f"invalid appointment time {order.appointment_at!r}")
    if order.priority not in {"routine", "urgent"}:
        problems.append(f"unknown priority {order.priority!r}")
    if not note_exists:
        problems.append(f"clinical note not found: {order.clinical_note_ref!r}")
    return ValidationResult(ok=not problems, problems=problems)


def changed_fields(before: Order, after: Order) -> list[str]:
    """Names of order fields that differ (used to classify an order.updated message)."""
    return [name for name in vars(before) if getattr(before, name) != getattr(after, name)]


# Fields whose change does not alter the clinical question or the insurer request.
LOGISTICS_FIELDS = frozenset({"appointment_at", "requested_site"})
