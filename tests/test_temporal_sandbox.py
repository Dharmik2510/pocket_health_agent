"""Temporal checks that need no server.

1. Every payload type round-trips through Temporal's data converter (and the encryption codec).
2. Each workflow's first task runs inside the real Temporal sandbox (via the Replayer), which
   catches non-deterministic calls and restricted imports.
"""

import dataclasses
import os
import subprocess
import sys
from pathlib import Path

from google.protobuf.duration_pb2 import Duration
from google.protobuf.timestamp_pb2 import Timestamp
from temporalio.api.common.v1 import Payloads, WorkflowType
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import (
    HistoryEvent,
    WorkflowExecutionSignaledEventAttributes,
    WorkflowExecutionStartedEventAttributes,
    WorkflowTaskScheduledEventAttributes,
    WorkflowTaskStartedEventAttributes,
)
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.client import WorkflowHistory
from temporalio.converter import default

from prior_auth.domain.models import CaseStatus, WorkflowInput
from prior_auth.temporal.codec import EncryptionCodec, generate_key


async def test_payloads_round_trip_and_encrypt(feed, settings):
    value = WorkflowInput(message=feed[0], config=settings.workflow_config())
    conv = dataclasses.replace(default(), payload_codec=EncryptionCodec(generate_key()))
    payloads = await conv.encode([value])
    assert b"SYN-PT" not in payloads[0].data
    assert (await conv.decode(payloads, [WorkflowInput]))[0] == value


async def _history(wf_type: str, arg, signal=None) -> WorkflowHistory:
    ts = Timestamp()
    ts.GetCurrentTime()
    q = TaskQueue(name="prior-auth-workflows")
    events = [HistoryEvent(
        event_id=1, event_time=ts, event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED,
        workflow_execution_started_event_attributes=WorkflowExecutionStartedEventAttributes(
            workflow_type=WorkflowType(name=wf_type), task_queue=q,
            input=Payloads(payloads=await default().encode([arg])), attempt=1,
            original_execution_run_id="r", first_execution_run_id="r", workflow_task_timeout=Duration(seconds=10)))]
    if signal is not None:
        events.append(HistoryEvent(
            event_id=2, event_time=ts, event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_SIGNALED,
            workflow_execution_signaled_event_attributes=WorkflowExecutionSignaledEventAttributes(
                signal_name="order_message", input=Payloads(payloads=await default().encode([signal])))))
    n = len(events) + 1
    events += [
        HistoryEvent(event_id=n, event_time=ts, event_type=EventType.EVENT_TYPE_WORKFLOW_TASK_SCHEDULED,
                     workflow_task_scheduled_event_attributes=WorkflowTaskScheduledEventAttributes(task_queue=q)),
        HistoryEvent(event_id=n + 1, event_time=ts, event_type=EventType.EVENT_TYPE_WORKFLOW_TASK_STARTED,
                     workflow_task_started_event_attributes=WorkflowTaskStartedEventAttributes(scheduled_event_id=n)),
    ]
    return WorkflowHistory(workflow_id="wf", events=events)


def test_workflows_run_in_the_sandbox():
    """Runs in a subprocess: the SDK core reports workflow-task failures on the process's stderr."""
    proc = subprocess.run([sys.executable, str(Path(__file__).with_name("replay_smoke.py"))],
                          capture_output=True, text=True, timeout=120, env={**os.environ})
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    assert "Failing workflow task" not in output, output
    assert "SANDBOX OK" in proc.stdout


def test_query_type_is_a_plain_dataclass():
    assert dataclasses.is_dataclass(CaseStatus)
