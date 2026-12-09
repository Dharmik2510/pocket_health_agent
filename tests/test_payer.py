"""Northlake adapter and simulated back end: auth table, coverage, idempotency, 422, delay, 429."""

from datetime import date

import pytest

from prior_auth.domain.models import Order, PollRequest, SourceDocument, SubmissionRequest
from prior_auth.errors import RetryableError
from prior_auth.payers.reviewer import to_decision


def _order(feed, order_id):
    return next(m.order for m in feed if m.order.order_id == order_id)


def test_auth_table_is_parsed_from_the_guide(services):
    nl = services.payers.get("northlake")
    assert nl.requires_auth("72148").required is True
    assert nl.requires_auth("74177").required is False
    assert nl.requires_auth("99999").required is None


def test_coverage_from_roster(services):
    nl = services.payers.get("northlake")
    assert nl.check_coverage("SYN-MBR-NL-0001", date(2026, 12, 16)).active
    lapsed = nl.check_coverage("SYN-MBR-NL-0007", date(2026, 12, 16))
    assert not lapsed.active and "2026-11-30" in lapsed.reason
    assert not nl.check_coverage("SYN-NOBODY", date(2026, 12, 16)).active


def _request(order: Order, key: str, now: str = "2026-12-08T09:00:00-05:00") -> SubmissionRequest:
    note = SourceDocument(doc_id="n.md", kind="clinical_note", text="Symptoms unchanged.")
    return SubmissionRequest(case_id="c", payer_id="northlake", idempotency_key=key, order=order,
                             clinical_justification="x", attachments=[note], sim_now=now)


async def test_submit_is_idempotent_and_never_returns_a_decision(services, feed):
    order = _order(feed, "ORD-2026-1001")
    a = await services.submit_to_payer(_request(order, "k1"))
    b = await services.submit_to_payer(_request(order, "k1"))
    c = await services.submit_to_payer(_request(order, "k2"))
    assert a.accepted and a.tracking_id == b.tracking_id != c.tracking_id
    status = await services.poll_payer(PollRequest("northlake", a.tracking_id, "2026-12-08T09:01:00-05:00"))
    assert status.status in {"RECEIVED", "IN_REVIEW"}


async def test_decision_appears_after_the_delay_and_is_cached(services, feed):
    order = _order(feed, "ORD-2026-1001")
    r = await services.submit_to_payer(_request(order, "k3"))
    later = "2026-12-20T09:00:00-05:00"
    d1 = await services.poll_payer(PollRequest("northlake", r.tracking_id, later))
    d2 = await services.poll_payer(PollRequest("northlake", r.tracking_id, later))
    assert d1.is_final and d1 == d2


async def test_malformed_request_is_rejected_with_422(services, feed):
    order = _order(feed, "ORD-2026-1001")
    order.cpt_code = ""
    r = await services.submit_to_payer(_request(order, "k4"))
    assert not r.accepted and "422" in r.rejected_reason


async def test_rate_limit_returns_retry_after(settings, feed):
    from prior_auth.services import Services

    svc = Services.build(settings, payer_rate_limit_override=2)
    order = _order(feed, "ORD-2026-1001")
    await svc.submit_to_payer(_request(order, "r1"))
    await svc.submit_to_payer(_request(order, "r2"))
    with pytest.raises(RetryableError) as e:
        await svc.submit_to_payer(_request(order, "r3"))
    assert e.value.retry_after_seconds and e.value.retry_after_seconds > 0


def test_reviewer_answer_is_validated():
    ok = to_decision({"status": "APPROVED", "reason_code": "CRITERIA_MET"}, "NL-1")
    assert ok.validation_problems == []
    odd = to_decision({"status": "APPROVED", "reason_code": "CRITERIA_NOT_MET"}, "NL-1")
    assert odd.validation_problems
    empty_pend = to_decision({"status": "PENDED", "reason_code": "MISSING_INFORMATION"}, "NL-1")
    assert empty_pend.validation_problems
    with pytest.raises(RetryableError):
        to_decision({"status": "MAYBE"}, "NL-1")
