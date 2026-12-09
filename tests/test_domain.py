"""State machine, deadline math and order validation."""

from datetime import date

import pytest

from prior_auth.domain.clock import auth_deadline, parse_dt
from prior_auth.domain.models import AuthState as S
from prior_auth.domain.states import ALLOWED, TERMINAL, IllegalTransition, check_transition
from prior_auth.domain.validation import changed_fields, validate_order


def test_every_working_state_can_reach_a_person():
    for state in ALLOWED:
        if state is not S.NEEDS_HUMAN:
            assert S.NEEDS_HUMAN in ALLOWED[state], state


def test_terminal_states_are_final():
    assert TERMINAL == {S.AUTHORIZED, S.NOT_REQUIRED, S.DENIED, S.ESCALATED}
    with pytest.raises(IllegalTransition):
        check_transition(S.AUTHORIZED, S.NEEDS_HUMAN)


def test_cannot_skip_the_guardrails():
    with pytest.raises(IllegalTransition):
        check_transition(S.AGENT_REVIEW, S.SUBMITTING)


@pytest.mark.parametrize("appointment,expected", [
    ("2026-12-16T09:30:00-05:00", date(2026, 12, 14)),  # Wed -> Mon
    ("2026-12-21T10:00:00-05:00", date(2026, 12, 17)),  # Mon -> Thu (skips the weekend)
    ("2026-12-10T11:15:00-05:00", date(2026, 12, 8)),   # Thu -> Tue (today in the kit)
])
def test_auth_deadline_is_two_business_days_before(appointment, expected):
    assert auth_deadline(appointment) == expected


def test_parse_tolerates_unpadded_hours_from_the_feed():
    assert parse_dt("2026-12-05T9:11:00-05:00").hour == 9


def test_validation_flags_bad_codes(feed):
    order = feed[0].order
    order.cpt_code = "7214"
    order.diagnosis_codes = ["not-a-code"]
    result = validate_order(order, known_payer=True, note_exists=True)
    assert not result.ok
    assert any("CPT" in p for p in result.problems)
    assert any("ICD-10" in p for p in result.problems)


def test_kit_orders_are_valid(feed, services):
    for m in feed:
        assert validate_order(m.order, services.payers.known(m.order.payer_id),
                              services.kit.note_path(m.order.clinical_note_ref) is not None).ok


def test_update_message_only_moves_the_appointment(feed):
    first = next(m for m in feed if m.message_id == "MSG-5007")
    update = next(m for m in feed if m.message_id == "MSG-5391")
    assert changed_fields(first.order, update.order) == ["appointment_at"]


def test_feed_is_sorted_by_time(feed):
    times = [parse_dt(m.sent_at) for m in feed]
    assert times == sorted(times)
