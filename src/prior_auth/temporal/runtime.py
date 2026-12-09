"""TemporalPorts: the engine's ports implemented with Temporal workflow APIs.

This is the only place the lifecycle touches Temporal:

* steps          -> activities on the right task queue, with that queue's retry policy
* the agent      -> a child workflow (its own history, visible in the UI, retried as a unit)
* time           -> workflow.now() and durable timers (survive worker restarts, cost nothing)
* human review   -> an Update handler sets a value; the engine waits on a condition
* audit/notify   -> local activities, best effort (the workflow history is the primary record)
* long histories -> continue-as-new at safe points, carrying the full CaseState
"""

import asyncio
from datetime import datetime, timedelta
from typing import Any, Optional

from temporalio import workflow
from temporalio.exceptions import ActivityError, ChildWorkflowError

with workflow.unsafe.imports_passed_through():
    from prior_auth.domain.models import (
        AgentResult,
        AgentTask,
        AuditEvent,
        AuthRuleResult,
        CaseState,
        CoverageResult,
        FeedMessage,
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
        WorkflowConfig,
        WorkflowInput,
    )
    from prior_auth.errors import StepFailed
    from prior_auth.temporal import policies, search
    from prior_auth.temporal.activities import PriorAuthActivities


def _cause(error: BaseException) -> str:
    """The innermost message, so operators see 'reviewer rejected the key', not 'activity failed'."""
    while getattr(error, "cause", None) is not None:
        error = error.cause  # type: ignore[assignment]
    return str(error)


class TemporalPorts:
    def __init__(self, config: WorkflowConfig, first_message: FeedMessage) -> None:
        self._config = config
        self._first_message = first_message
        self._payer_queue = policies.payer_queue(first_message.order.payer_id or "unknown")
        self._review: Optional[ReviewDecision] = None

    # ------------------------------------------------------------------ human review plumbing

    @property
    def review_in_flight(self) -> bool:
        return self._review is not None

    def deliver_review(self, decision: ReviewDecision) -> None:
        self._review = decision

    # ------------------------------------------------------------------ time

    def real_now(self) -> datetime:
        return workflow.now()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)  # a durable timer inside a workflow

    # ------------------------------------------------------------------ steps

    async def _run(self, step: str, method: Any, arg: Any, queue: str, policy: policies.StepPolicy) -> Any:
        try:
            return await workflow.execute_activity_method(
                method, arg, task_queue=queue,
                start_to_close_timeout=policy.start_to_close,
                schedule_to_close_timeout=policy.schedule_to_close,
                retry_policy=policy.retry,
            )
        except ActivityError as e:
            raise StepFailed(step, _cause(e)) from e

    async def validate_order(self, order: Order) -> ValidationResult:
        return await self._run("validate_order", PriorAuthActivities.validate_order, order,
                               policies.TOOLS_QUEUE, policies.TOOLS)

    async def check_coverage(self, order: Order) -> CoverageResult:
        return await self._run("check_coverage", PriorAuthActivities.check_coverage, order,
                               self._payer_queue, policies.PAYER)

    async def check_auth_rules(self, order: Order) -> AuthRuleResult:
        return await self._run("check_auth_rules", PriorAuthActivities.check_auth_rules, order,
                               policies.TOOLS_QUEUE, policies.TOOLS)

    async def load_documents(self, order: Order) -> list[SourceDocument]:
        return await self._run("load_documents", PriorAuthActivities.load_documents, order,
                               policies.TOOLS_QUEUE, policies.TOOLS)

    async def run_agent(self, task: AgentTask, attempt: int) -> AgentResult:
        try:
            # By name, to avoid a circular import with workflows.py.
            return await workflow.execute_child_workflow(
                "AgentReviewWorkflow", task, result_type=AgentResult,
                id=f"{workflow.info().workflow_id}-agent-{attempt}",
                task_queue=policies.WORKFLOW_QUEUE,
                execution_timeout=policies.AGENT_CHILD_TIMEOUT,
            )
        except ChildWorkflowError as e:
            raise StepFailed("agent", _cause(e)) from e

    async def verify(self, request: VerifyRequest) -> VerificationResult:
        return await self._run("verify_assessment", PriorAuthActivities.verify_assessment, request,
                               policies.TOOLS_QUEUE, policies.TOOLS)

    async def submit(self, request: SubmissionRequest) -> SubmissionReceipt:
        return await self._run("submit_to_payer", PriorAuthActivities.submit_to_payer, request,
                               self._payer_queue, policies.PAYER)

    async def poll(self, request: PollRequest) -> PayerDecision:
        return await self._run("poll_payer", PriorAuthActivities.poll_payer, request,
                               self._payer_queue, policies.PAYER)

    # ------------------------------------------------------------------ human in the loop

    async def wait_for_review(self, timeout_seconds: float) -> Optional[ReviewDecision]:
        try:
            await workflow.wait_condition(lambda: self._review is not None,
                                          timeout=timedelta(seconds=max(timeout_seconds, 1.0)))
        except asyncio.TimeoutError:
            return None
        decision, self._review = self._review, None
        return decision

    # ------------------------------------------------------------------ side channels

    async def _side(self, method: Any, arg: Any) -> None:
        try:
            await workflow.execute_local_activity_method(
                method, arg, start_to_close_timeout=policies.SIDE_CHANNEL.start_to_close,
                retry_policy=policies.SIDE_CHANNEL.retry)
        except ActivityError as e:  # best effort: history is still the primary record
            workflow.logger.warning("side channel failed: %s", _cause(e))

    async def audit(self, event: AuditEvent) -> None:
        await self._side(PriorAuthActivities.record_audit, event)

    async def notify(self, notification: Notification) -> None:
        await self._side(PriorAuthActivities.notify_operators, notification)

    def publish(self, state: CaseState) -> None:
        if not self._config.search_attributes_enabled:
            return
        workflow.upsert_search_attributes([
            search.AUTH_STATE.value_set(state.state.value),
            search.AT_RISK.value_set(state.at_risk),
            search.ORDER_ID.value_set(state.order.order_id),
            search.PAYER_ID.value_set(state.order.payer_id),
            search.AUTH_DEADLINE.value_set(state.auth_deadline),
        ])

    def checkpoint(self, state: CaseState) -> None:
        """Continue-as-new when Temporal suggests it (long waits make long histories)."""
        if workflow.info().is_continue_as_new_suggested() and workflow.all_handlers_finished():
            workflow.logger.info("continuing as new to keep history small")
            workflow.continue_as_new(WorkflowInput(message=self._first_message, config=self._config,
                                                   resume_state=state))

    def log(self, message: str) -> None:
        workflow.logger.info(message)
