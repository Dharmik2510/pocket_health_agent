"""The five core orders end five different ways, end to end through the real engine."""

import pytest

from prior_auth.domain.models import AuthState, ReviewAction, ReviewDecision
from prior_auth.engine.simulate import load_playbook, simulate

EXPECTED = {
    "ORD-2026-1001": AuthState.AUTHORIZED,    # 8 weeks physio, symptoms persist
    "ORD-2026-1003": AuthState.NOT_REQUIRED,  # CT abdomen/pelvis is not on the auth list
    "ORD-2026-1005": AuthState.DENIED,        # headache alone; submitted on request, denied
    "ORD-2026-1007": AuthState.ESCALATED,     # coverage ended 2026-11-30
    "ORD-2026-1008": AuthState.AUTHORIZED,    # pack-years missing -> person adds addendum -> approved
}


@pytest.fixture
async def results(services, feed, settings, playbook_path):
    return await simulate(services, feed, settings.workflow_config(), load_playbook(playbook_path))


async def test_five_orders_five_outcomes(results):
    assert {oid: status.state for oid, (_e, status) in results.items()} == EXPECTED


async def test_every_case_reaches_a_terminal_state(results):
    assert all(status.terminal for _e, status in results.values())


async def test_update_message_is_applied_not_worked_twice(results):
    engine, status = results["ORD-2026-1001"]
    assert status.appointment_at == "2026-12-16T11:00:00-05:00"
    assert status.submissions == 1
    assert engine.s.seen_message_ids == ["MSG-5007", "MSG-5391"]


async def test_duplicate_delivery_is_ignored(results):
    engine, _ = results["ORD-2026-1001"]
    from prior_auth.domain.models import FeedMessage

    again = FeedMessage(message_id="MSG-5391", message_type="order.updated", sent_at="", order=engine.s.order)
    assert engine.on_feed_message(again) == "duplicate message ignored"


async def test_missing_evidence_pauses_then_resumes_with_a_citable_addendum(results):
    engine, status = results["ORD-2026-1008"]
    kinds = [t.reason for t in status.transitions if t.to_state is AuthState.NEEDS_HUMAN]
    assert any("missing_evidence" in k for k in kinds)
    assert any(d.doc_id == "addendum-1" for d in engine.s.documents)
    cited = {c.source_id for st in engine.s.draft.justification for c in st.citations}
    assert "addendum-1" in cited


async def test_no_coverage_never_reaches_the_insurer(results):
    _, status = results["ORD-2026-1007"]
    assert status.submissions == 0 and status.agent_runs == 0


async def test_without_a_reviewer_cases_escalate_instead_of_hanging(services, feed, settings):
    results = await simulate(services, feed, settings.workflow_config(), playbook=None)
    assert results["ORD-2026-1007"][1].state is AuthState.ESCALATED
    assert results["ORD-2026-1008"][1].state is AuthState.ESCALATED
    assert all(status.terminal for _e, status in results.values())


async def test_review_validator_rejects_actions_that_are_not_offered(services, feed, settings):
    from prior_auth.engine.lifecycle import CaseEngine
    from prior_auth.engine.local_runtime import LocalPorts

    msg = next(m for m in feed if m.order.order_id == "ORD-2026-1007")
    engine = CaseEngine.new(msg, settings.workflow_config(), LocalPorts(services))
    with pytest.raises(ValueError):  # not paused yet
        engine.validate_review(ReviewDecision(action=ReviewAction.ESCALATE, reviewer="a"))


async def test_audit_trail_explains_the_decision(results, services):
    events = services.audit_store.read("prior-auth-ORD-2026-1001")
    kinds = [e["kind"] for e in events]
    for expected in ("case_opened", "order_updated", "agent_result", "verification", "submitted", "decision"):
        assert expected in kinds
    agent = next(e for e in events if e["kind"] == "agent_result")
    assert agent["data"]["steps"] and agent["data"]["criteria"]
