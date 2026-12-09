"""In-process runtime: the same engine and agent loop, without a Temporal server.

Used by the test suite and by ``prior-auth simulate``. Time is virtual (a 3-day insurer wait
takes milliseconds). Retries mimic the Temporal retry policies: transient errors are retried
with backoff on the virtual clock, permanent errors fail the step immediately.

Human review is answered by a "playbook": a scripted reviewer that stands in for the ops
console, clearly labelled as such in the audit trail.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional

from prior_auth.agent.loop import run_agent
from prior_auth.domain.models import (
    AgentResult,
    AgentTask,
    AuditEvent,
    AuthRuleResult,
    CaseState,
    CoverageResult,
    Notification,
    Order,
    PayerDecision,
    PollRequest,
    ReviewAction,
    ReviewDecision,
    SourceDocument,
    SubmissionReceipt,
    SubmissionRequest,
    ValidationResult,
    VerificationResult,
    VerifyRequest,
)
from prior_auth.errors import NonRetryableError, RetryableError, StepFailed
from prior_auth.services import Services

log = logging.getLogger("prior_auth.local")

ReviewPolicy = Callable[[CaseState], Optional[ReviewDecision]]


@dataclass
class Playbook:
    """Scripted reviewer: order_id -> list of decisions, used in order.

    Example entry: {"ORD-2026-1008": [{"action": "resume", "addendum_text": "...", "note": "..."}]}
    """

    entries: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    reviewer: str = "playbook-reviewer"

    def __call__(self, state: CaseState) -> Optional[ReviewDecision]:
        queue = self.entries.get(state.order.order_id) or []
        if not queue or state.pending_review is None:
            return None
        spec = queue[0]
        action = ReviewAction(spec["action"])
        if action not in state.pending_review.allowed_actions:
            return None  # this entry is for a later pause
        queue.pop(0)
        return ReviewDecision(action=action, reviewer=spec.get("reviewer", self.reviewer), note=spec.get("note", ""),
                              addendum_text=spec.get("addendum_text", ""), auth_number=spec.get("auth_number", ""))


class LocalPorts:
    def __init__(self, services: Services, review_policy: ReviewPolicy | None = None, max_attempts: int = 4) -> None:
        self.services = services
        self.review_policy = review_policy or (lambda _state: None)
        self.max_attempts = max_attempts
        self._now = datetime(2026, 1, 1, tzinfo=timezone.utc)  # virtual real-time; only differences matter
        self.state: CaseState | None = None  # set by the runner so the playbook can see the case
        # set by the runner to the engine's update validator, so scripted reviews obey the same rules
        self.validator: Callable[[ReviewDecision], None] | None = None

    # ------------------------------------------------------------------ time

    def real_now(self) -> datetime:
        return self._now

    async def sleep(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)
        await asyncio.sleep(0)

    # ------------------------------------------------------------------ retries (mirror temporal/policies.py)

    async def _call(self, step: str, fn: Callable[[Any], Awaitable[Any]], arg: Any) -> Any:
        delay = 1.0
        for attempt in range(1, self.max_attempts + 1):
            try:
                return await fn(arg)
            except RetryableError as e:
                if attempt == self.max_attempts:
                    raise StepFailed(step, str(e)) from e
                await self.sleep(e.retry_after_seconds or delay)
                delay = min(delay * 2, 60)
            except NonRetryableError as e:
                raise StepFailed(step, str(e)) from e
        raise StepFailed(step, "unreachable")

    # ------------------------------------------------------------------ steps

    async def validate_order(self, order: Order) -> ValidationResult:
        return await self._call("validate_order", self.services.validate_order, order)

    async def check_coverage(self, order: Order) -> CoverageResult:
        return await self._call("check_coverage", self.services.check_coverage, order)

    async def check_auth_rules(self, order: Order) -> AuthRuleResult:
        return await self._call("check_auth_rules", self.services.check_auth_rules, order)

    async def load_documents(self, order: Order) -> list[SourceDocument]:
        return await self._call("load_documents", self.services.load_documents, order)

    async def run_agent(self, task: AgentTask, attempt: int) -> AgentResult:
        return await run_agent(
            task,
            llm=lambda req: self._call("llm_complete", self.services.llm_complete, req),
            tool=lambda inv: self._call("run_agent_tool", self.services.run_agent_tool, inv),
        )

    async def verify(self, request: VerifyRequest) -> VerificationResult:
        return await self._call("verify_assessment", self.services.verify_assessment, request)

    async def submit(self, request: SubmissionRequest) -> SubmissionReceipt:
        return await self._call("submit_to_payer", self.services.submit_to_payer, request)

    async def poll(self, request: PollRequest) -> PayerDecision:
        return await self._call("poll_payer", self.services.poll_payer, request)

    async def wait_for_review(self, timeout_seconds: float) -> Optional[ReviewDecision]:
        decision = self.review_policy(self.state) if self.state is not None else None
        if decision is not None and self.validator is not None:
            try:
                self.validator(decision)
            except ValueError as e:
                log.warning("scripted review rejected: %s", e)
                decision = None
        if decision is None:
            await self.sleep(timeout_seconds)
        else:
            await self.sleep(min(timeout_seconds, 2.0))  # a reviewer takes a moment
        return decision

    # ------------------------------------------------------------------ side channels

    async def audit(self, event: AuditEvent) -> None:
        await self.services.record_audit(event)

    async def notify(self, notification: Notification) -> None:
        self.services.audit_store.notify(notification)

    def publish(self, state: CaseState) -> None:
        pass

    def checkpoint(self, state: CaseState) -> None:
        pass

    def log(self, message: str) -> None:
        log.info(message)
