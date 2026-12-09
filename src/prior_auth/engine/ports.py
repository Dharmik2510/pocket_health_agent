"""Ports: everything the lifecycle engine needs from the outside world.

The engine (engine/lifecycle.py) is written only against this interface. Two adapters
implement it:

* temporal/runtime.py  -> TemporalPorts: activities, durable timers, updates, continue-as-new
* engine/local_runtime.py -> LocalPorts: direct service calls and a virtual clock (tests, simulate)

This is what makes the business logic testable without a Temporal server, and keeps every
Temporal API call in one small adapter.
"""

from datetime import datetime
from typing import Optional, Protocol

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
    ReviewDecision,
    SourceDocument,
    SubmissionReceipt,
    SubmissionRequest,
    ValidationResult,
    VerificationResult,
    VerifyRequest,
)


class LifecyclePorts(Protocol):
    # time (workflow.now()/durable timers on Temporal; a virtual clock in-process)
    def real_now(self) -> datetime: ...
    async def sleep(self, seconds: float) -> None: ...

    # steps (activities on Temporal). Each raises StepFailed once its retries are exhausted.
    async def validate_order(self, order: Order) -> ValidationResult: ...
    async def check_coverage(self, order: Order) -> CoverageResult: ...
    async def check_auth_rules(self, order: Order) -> AuthRuleResult: ...
    async def load_documents(self, order: Order) -> list[SourceDocument]: ...
    async def run_agent(self, task: AgentTask, attempt: int) -> AgentResult: ...
    async def verify(self, request: VerifyRequest) -> VerificationResult: ...
    async def submit(self, request: SubmissionRequest) -> SubmissionReceipt: ...
    async def poll(self, request: PollRequest) -> PayerDecision: ...

    # human in the loop: returns None on timeout
    async def wait_for_review(self, timeout_seconds: float) -> Optional[ReviewDecision]: ...

    # side channels (best effort: never block a case)
    async def audit(self, event: AuditEvent) -> None: ...
    async def notify(self, notification: Notification) -> None: ...
    def publish(self, state: CaseState) -> None: ...  # search attributes for operator queries
    def checkpoint(self, state: CaseState) -> None: ...  # may continue-as-new on Temporal
    def log(self, message: str) -> None: ...
