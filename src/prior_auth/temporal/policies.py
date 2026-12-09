"""Task queues, timeouts and retry policies, in one place.

Separate task queues give each kind of work its own worker pool and its own rate limit:

    prior-auth-workflows        workflow code + audit/notify (local activities)
    prior-auth-llm              model calls       (rate-limited: the room shares one key)
    prior-auth-tools            agent tools, validation, guardrails (cheap, read-only)
    prior-auth-payer-<payer_id> insurer calls     (rate-limited per insurer: Northlake allows 30/min)

A slow or rate-limited insurer can therefore never starve model calls or another insurer.
"""

from dataclasses import dataclass
from datetime import timedelta

from temporalio.common import RetryPolicy

WORKFLOW_QUEUE = "prior-auth-workflows"
LLM_QUEUE = "prior-auth-llm"
TOOLS_QUEUE = "prior-auth-tools"


def payer_queue(payer_id: str) -> str:
    return f"prior-auth-payer-{payer_id}"


# Error types (ApplicationError.type) that must never be retried.
NON_RETRYABLE = ["NonRetryableError", "StepFailed", "IllegalTransition"]


@dataclass(frozen=True)
class StepPolicy:
    start_to_close: timedelta
    retry: RetryPolicy
    schedule_to_close: timedelta | None = None


# Model calls: few attempts with real backoff, so we don't hammer the shared budget.
LLM = StepPolicy(
    start_to_close=timedelta(seconds=120),
    retry=RetryPolicy(initial_interval=timedelta(seconds=3), backoff_coefficient=2.0,
                      maximum_interval=timedelta(seconds=60), maximum_attempts=4,
                      non_retryable_error_types=NON_RETRYABLE),
)

# Local, deterministic work: fast, a handful of retries.
TOOLS = StepPolicy(
    start_to_close=timedelta(seconds=30),
    retry=RetryPolicy(initial_interval=timedelta(seconds=1), backoff_coefficient=2.0,
                      maximum_interval=timedelta(seconds=20), maximum_attempts=5,
                      non_retryable_error_types=NON_RETRYABLE),
)

# Insurer calls: keep trying for up to an hour (outages, 429s), honouring Retry-After.
PAYER = StepPolicy(
    start_to_close=timedelta(seconds=120),
    schedule_to_close=timedelta(hours=1),
    retry=RetryPolicy(initial_interval=timedelta(seconds=2), backoff_coefficient=2.0,
                      maximum_interval=timedelta(minutes=2), maximum_attempts=0,  # 0 = until schedule_to_close
                      non_retryable_error_types=NON_RETRYABLE),
)

# Audit and notifications: best effort, never block a case.
SIDE_CHANNEL = StepPolicy(
    start_to_close=timedelta(seconds=10),
    retry=RetryPolicy(initial_interval=timedelta(milliseconds=200), maximum_attempts=5),
)

AGENT_CHILD_TIMEOUT = timedelta(minutes=30)
