"""Run each workflow's first task inside the real Temporal sandbox (no server). Used by
test_temporal_sandbox.py in a subprocess so the SDK core's stderr can be inspected."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from temporalio.worker import Replayer  # noqa: E402

from prior_auth.config import load_settings  # noqa: E402
from prior_auth.domain.models import AgentMode, AgentTask, WorkflowInput  # noqa: E402
from prior_auth.kit import KitRepository  # noqa: E402
from prior_auth.temporal.workflows import (  # noqa: E402
    AgentReviewWorkflow,
    PriorAuthWorkflow,
    workflow_runner,
)
from test_temporal_sandbox import _history  # noqa: E402


async def main() -> None:
    settings = load_settings()
    msg = KitRepository(settings.kit_dir).load_feed()[0]
    replayer = Replayer(workflows=[PriorAuthWorkflow, AgentReviewWorkflow], workflow_runner=workflow_runner())
    await replayer.replay_workflow(await _history(
        "PriorAuthWorkflow", WorkflowInput(message=msg, config=settings.workflow_config(True)), signal=msg))
    await replayer.replay_workflow(await _history(
        "AgentReviewWorkflow", AgentTask(case_id="c", mode=AgentMode.INITIAL_REVIEW, order=msg.order,
                                         documents=[], max_steps=3)))
    print("SANDBOX OK")


asyncio.run(main())
