"""The CLI must render any state and any reason text (reasons contain '[kind]' prefixes)."""

import io

from rich.console import Console

from prior_auth.cli import _board_table
from prior_auth.domain.models import AuthState, CaseStatus, ReviewAction, ReviewTask


def _status(state: AuthState, reason: str) -> CaseStatus:
    task = ReviewTask(kind="missing_evidence", reason=reason, allowed_actions=[ReviewAction.RESUME],
                      resume_to=AuthState.AGENT_REVIEW, opened_at="2026-12-08T09:00:00-05:00")
    return CaseStatus(case_id="prior-auth-X", order_id="X", patient_ref="P", cpt_code="72148", procedure="MRI [L]",
                      state=state, terminal=False, at_risk=True, appointment_at="2026-12-16T09:30:00-05:00",
                      auth_deadline="2026-12-14", sim_now="2026-12-08T09:00:00-05:00", days_to_deadline=1.2,
                      tracking_id="", auth_number="", submissions=0, agent_runs=0, pending_review=task,
                      last_route="", last_summary="", outcome_reason=reason, transitions=[])


def test_board_renders_every_state_and_bracketed_reasons():
    rows = [_status(s, "[missing_evidence] needs [/] pack-years") for s in AuthState]
    console = Console(file=io.StringIO(), width=200)
    console.print(_board_table(rows))
    out = console.file.getvalue()
    assert "checking_coverage" in out and "[missing_evidence]" in out
