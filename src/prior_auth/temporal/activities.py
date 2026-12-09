"""Temporal activities: thin adapters over ``Services``.

Each activity does one thing, is safe to retry, and translates domain errors:

    RetryableError    -> ApplicationError(retryable, next_retry_delay=Retry-After)
    NonRetryableError -> ApplicationError(non_retryable=True)

All the logic lives in services.py, so it is tested without Temporal.
"""

from datetime import timedelta
from typing import Awaitable, TypeVar

from temporalio import activity
from temporalio.exceptions import ApplicationError

from prior_auth.domain.models import (
    AuditEvent,
    AuthRuleResult,
    CoverageResult,
    LlmReply,
    LlmRequest,
    Notification,
    Order,
    PayerDecision,
    PollRequest,
    SourceDocument,
    SubmissionReceipt,
    SubmissionRequest,
    ToolInvocation,
    ToolOutput,
    ValidationResult,
    VerificationResult,
    VerifyRequest,
)
from prior_auth.errors import NonRetryableError, RetryableError
from prior_auth.services import Services

T = TypeVar("T")


async def _guard(work: Awaitable[T]) -> T:
    try:
        return await work
    except RetryableError as e:
        delay = timedelta(seconds=e.retry_after_seconds) if e.retry_after_seconds else None
        raise ApplicationError(str(e), type="RetryableError", next_retry_delay=delay) from e
    except NonRetryableError as e:
        raise ApplicationError(str(e), type="NonRetryableError", non_retryable=True) from e


class PriorAuthActivities:
    """One instance per worker process, holding the shared services (connections, caches)."""

    def __init__(self, services: Services) -> None:
        self.s = services

    # ---------------------------------------------------------------- tools queue
    @activity.defn(name="validate_order")
    async def validate_order(self, order: Order) -> ValidationResult:
        return await _guard(self.s.validate_order(order))

    @activity.defn(name="check_auth_rules")
    async def check_auth_rules(self, order: Order) -> AuthRuleResult:
        return await _guard(self.s.check_auth_rules(order))

    @activity.defn(name="load_documents")
    async def load_documents(self, order: Order) -> list[SourceDocument]:
        return await _guard(self.s.load_documents(order))

    @activity.defn(name="run_agent_tool")
    async def run_agent_tool(self, invocation: ToolInvocation) -> ToolOutput:
        return await _guard(self.s.run_agent_tool(invocation))

    @activity.defn(name="verify_assessment")
    async def verify_assessment(self, request: VerifyRequest) -> VerificationResult:
        return await _guard(self.s.verify_assessment(request))

    # ---------------------------------------------------------------- llm queue
    @activity.defn(name="llm_complete")
    async def llm_complete(self, request: LlmRequest) -> LlmReply:
        activity.logger.info("model call: case=%s step=%s", request.case_id, request.step)
        return await _guard(self.s.llm_complete(request))

    # ---------------------------------------------------------------- payer queues
    @activity.defn(name="check_coverage")
    async def check_coverage(self, order: Order) -> CoverageResult:
        return await _guard(self.s.check_coverage(order))

    @activity.defn(name="submit_to_payer")
    async def submit_to_payer(self, request: SubmissionRequest) -> SubmissionReceipt:
        activity.logger.info("submit: case=%s key=%s", request.case_id, request.idempotency_key)
        return await _guard(self.s.submit_to_payer(request))

    @activity.defn(name="poll_payer")
    async def poll_payer(self, request: PollRequest) -> PayerDecision:
        return await _guard(self.s.poll_payer(request))

    # ---------------------------------------------------------------- workflow queue (local activities)
    @activity.defn(name="record_audit")
    async def record_audit(self, event: AuditEvent) -> None:
        await self.s.record_audit(event)

    @activity.defn(name="notify_operators")
    async def notify_operators(self, notification: Notification) -> None:
        await self.s.notify_operators(notification)

    def by_queue(self) -> dict[str, list]:
        """Which activities each worker pool registers (payer queues are added per payer)."""
        return {
            "tools": [self.validate_order, self.check_auth_rules, self.load_documents, self.run_agent_tool,
                      self.verify_assessment],
            "llm": [self.llm_complete],
            "payer": [self.check_coverage, self.submit_to_payer, self.poll_payer],
            "workflow": [self.record_audit, self.notify_operators],
        }
