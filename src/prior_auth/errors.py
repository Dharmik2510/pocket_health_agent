"""Domain errors, independent of Temporal.

Services raise these. The Temporal activity layer translates them into ApplicationError
(retryable or not, with the insurer's Retry-After), and the in-process runner retries them
itself. Workflow/engine code only ever sees ``StepFailed``.
"""


class RetryableError(Exception):
    """A transient failure (429, 503, timeout). Safe to try again."""

    def __init__(self, message: str, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class NonRetryableError(Exception):
    """Trying again will not help (bad request, invalid key, malformed data)."""


class StepFailed(Exception):
    """Raised to the engine when a step failed after all its retries."""

    def __init__(self, step: str, message: str) -> None:
        super().__init__(f"{step}: {message}")
        self.step = step
        self.message = message
