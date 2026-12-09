"""The interface every insurer adapter implements (ports-and-adapters / strategy pattern).

Nothing outside ``payers/`` knows how Northlake (or any insurer) works. Adding an insurer
means writing one adapter, registering it, and giving it its own task queue. No workflow
or engine change.
"""

from datetime import date
from typing import Optional, Protocol

from prior_auth.domain.models import (
    AgentMode,
    Assessment,
    AuthRuleResult,
    CoverageResult,
    Order,
    PayerDecision,
    PollRequest,
    SourceDocument,
    SubmissionReceipt,
    SubmissionRequest,
)


class PayerAdapter(Protocol):
    payer_id: str
    display_name: str

    def guide_text(self) -> str:
        """The insurer's published guide, handed to the agent as-is."""

    def requires_auth(self, cpt_code: str) -> AuthRuleResult:
        """Deterministic lookup in the insurer's authorization table."""

    def check_coverage(self, member_id: str, on_date: date) -> CoverageResult:
        """Is the member covered on the date of service?"""

    async def submit(self, request: SubmissionRequest) -> SubmissionReceipt:
        """Send a request. Never returns a decision. Idempotent on request.idempotency_key."""

    async def poll(self, request: PollRequest) -> PayerDecision:
        """Current status for a tracking ID."""

    def heuristic_assessment(
        self,
        order: Order,
        documents: list[SourceDocument],
        sim_today: date,
        mode: AgentMode = AgentMode.INITIAL_REVIEW,
        payer_response: Optional[PayerDecision] = None,
    ) -> Assessment:
        """Rule-based stand-in used only when no model is available (offline mode, tests)."""
