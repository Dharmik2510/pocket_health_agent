"""Temporal workflow definitions. Deliberately thin: the logic is in engine/ and agent/.

PriorAuthWorkflow (one per order, ID = "prior-auth-<order_id>")
    signal  order_message   a feed message (duplicates ignored, updates applied)
    update  review          a person's decision on a paused case (validated before acceptance)
    query   status          what the board shows
    query   case_state      the full state, for debugging

AgentReviewWorkflow (child, ID = "<parent>-agent-<n>")
    runs the agent loop; each model call and tool call is its own activity
"""

from temporalio import workflow
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner, SandboxRestrictions

with workflow.unsafe.imports_passed_through():
    # Third-party code and our pure data types come from outside the sandbox (one copy,
    # shared by the data converter and the workflow, so enums and exceptions compare equal).
    from prior_auth.domain.models import (
        AgentResult,
        AgentTask,
        CaseState,
        CaseStatus,
        FeedMessage,
        LlmReply,
        LlmRequest,
        ReviewDecision,
        ToolInvocation,
        ToolOutput,
        WorkflowInput,
    )
    from prior_auth.temporal import policies
    from prior_auth.temporal.activities import PriorAuthActivities

# Logic modules are imported INSIDE the sandbox, so Temporal checks them for
# non-determinism (wall clocks, randomness, I/O) on every run.
from prior_auth.agent.loop import run_agent  # noqa: E402
from prior_auth.engine.lifecycle import CaseEngine  # noqa: E402
from prior_auth.temporal.runtime import TemporalPorts  # noqa: E402

# Pure modules shared with activities: always passed through, wherever they are imported.
PASSTHROUGH = ("prior_auth.domain", "prior_auth.errors", "prior_auth.textutil")


def workflow_runner() -> SandboxedWorkflowRunner:
    """The sandbox configuration every worker (and the replay tests) must use."""
    return SandboxedWorkflowRunner(restrictions=SandboxRestrictions.default.with_passthrough_modules(*PASSTHROUGH))


@workflow.defn(name="PriorAuthWorkflow")
class PriorAuthWorkflow:
    @workflow.init
    def __init__(self, inp: WorkflowInput) -> None:
        # Built in __init__ so signal/update handlers work even before run() starts
        # (signal-with-start delivers the first message immediately).
        self._ports = TemporalPorts(inp.config, inp.message)
        if inp.resume_state is not None:  # continue-as-new: pick up exactly where we were
            self._engine = CaseEngine(inp.resume_state, inp.config, self._ports)
        else:
            self._engine = CaseEngine.new(inp.message, inp.config, self._ports)

    @workflow.run
    async def run(self, inp: WorkflowInput) -> CaseStatus:
        return await self._engine.run()

    @workflow.signal(name="order_message")
    def order_message(self, message: FeedMessage) -> None:
        self._engine.on_feed_message(message)

    @workflow.update(name="review")
    async def review(self, decision: ReviewDecision) -> str:
        self._ports.deliver_review(decision)
        return f"accepted: {decision.action.value} by {decision.reviewer}"

    @review.validator
    def validate_review(self, decision: ReviewDecision) -> None:
        if self._ports.review_in_flight:
            raise ValueError("another review is already being applied; refresh and try again")
        self._engine.validate_review(decision)

    @workflow.query(name="status")
    def status(self) -> CaseStatus:
        return self._engine.status()

    @workflow.query(name="case_state")
    def case_state(self) -> CaseState:
        return self._engine.s


@workflow.defn(name="AgentReviewWorkflow")
class AgentReviewWorkflow:
    @workflow.run
    async def run(self, task: AgentTask) -> AgentResult:
        async def llm(request: LlmRequest) -> LlmReply:
            return await workflow.execute_activity_method(
                PriorAuthActivities.llm_complete, request, task_queue=policies.LLM_QUEUE,
                start_to_close_timeout=policies.LLM.start_to_close, retry_policy=policies.LLM.retry)

        async def tool(invocation: ToolInvocation) -> ToolOutput:
            return await workflow.execute_activity_method(
                PriorAuthActivities.run_agent_tool, invocation, task_queue=policies.TOOLS_QUEUE,
                start_to_close_timeout=policies.TOOLS.start_to_close, retry_policy=policies.TOOLS.retry)

        return await run_agent(task, llm, tool)
