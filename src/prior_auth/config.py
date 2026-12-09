"""Settings, read once from the environment (and an optional .env file).

Two kinds of configuration live here:

* ``Settings``: process-level config for workers and the CLI (keys, URLs, rate limits).
  It may differ between machines and is never sent into a workflow.
* ``WorkflowConfig`` (in domain.models): the knobs a workflow's *logic* depends on
  (timers, step caps, thresholds). It is passed in as workflow input so it is recorded
  in history and replays deterministically.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from prior_auth.domain.models import WorkflowConfig

load_dotenv()


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _float(name: str, default: float) -> float:
    raw = _env(name)
    return float(raw) if raw else default


def _int(name: str, default: int) -> int:
    raw = _env(name)
    return int(raw) if raw else default


def _bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    return default if not raw else raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # Temporal
    temporal_address: str
    temporal_namespace: str
    # Model access
    databricks_base_url: str
    databricks_token: str
    agent_model: str
    reviewer_model: str
    llm_provider: str  # "databricks" | "offline"
    reviewer_provider: str  # "databricks" | "offline"
    # Files
    kit_dir: Path
    runtime_dir: Path
    # Simulation and behaviour
    day_seconds: float
    kit_today: str
    max_agent_steps: int
    confidence_threshold: float
    review_reminder_days: float
    max_review_reminders: int
    # Rate limits and chaos
    llm_max_per_second: float
    payer_max_per_second: float
    payer_rate_limit_per_minute: int
    payer_chaos_failure_rate: float
    # Security and observability
    payload_encryption_key: str
    log_level: str
    log_json: bool
    prometheus_bind: str

    @property
    def has_model_access(self) -> bool:
        return bool(self.databricks_token and self.databricks_base_url)

    def workflow_config(self, search_attributes_enabled: bool = False) -> WorkflowConfig:
        """The deterministic knobs handed to each workflow at start."""
        return WorkflowConfig(
            day_seconds=self.day_seconds,
            kit_today=self.kit_today,
            max_agent_steps=self.max_agent_steps,
            confidence_threshold=self.confidence_threshold,
            review_reminder_days=self.review_reminder_days,
            max_review_reminders=self.max_review_reminders,
            search_attributes_enabled=search_attributes_enabled,
        )


def _provider(name: str, has_key: bool) -> str:
    value = _env(name, "auto").lower()
    if value == "auto":
        return "databricks" if has_key else "offline"
    if value not in {"databricks", "offline"}:
        raise ValueError(f"{name} must be databricks, offline or auto, got {value!r}")
    return value


def load_settings() -> Settings:
    token = _env("DATABRICKS_TOKEN")
    base_url = _env("DATABRICKS_BASE_URL")
    has_key = bool(token and base_url)
    return Settings(
        temporal_address=_env("TEMPORAL_ADDRESS", "localhost:7233"),
        temporal_namespace=_env("TEMPORAL_NAMESPACE", "default"),
        databricks_base_url=base_url,
        databricks_token=token,
        agent_model=_env("AGENT_MODEL", "buildnight-sonnet"),
        reviewer_model=_env("REVIEWER_MODEL", "northlake-reviewer"),
        llm_provider=_provider("LLM_PROVIDER", has_key),
        reviewer_provider=_provider("REVIEWER_PROVIDER", has_key),
        kit_dir=Path(_env("KIT_DIR", "./kit")).resolve(),
        runtime_dir=Path(_env("RUNTIME_DIR", "./.runtime")).resolve(),
        day_seconds=_float("DAY_SECONDS", 10.0),
        kit_today=_env("KIT_TODAY", "2026-12-08T09:00:00-05:00"),
        max_agent_steps=_int("MAX_AGENT_STEPS", 10),
        confidence_threshold=_float("CONFIDENCE_THRESHOLD", 0.7),
        # How long a paused case waits for a person: a reminder every N simulated days, then escalate.
        # Default 1 day x 30 reminders = 30 days, i.e. 5 real minutes at DAY_SECONDS=10 (enough for a demo).
        review_reminder_days=_float("REVIEW_REMINDER_DAYS", 1.0),
        max_review_reminders=_int("MAX_REVIEW_REMINDERS", 30),
        llm_max_per_second=_float("LLM_MAX_PER_SECOND", 1.0),
        payer_max_per_second=_float("PAYER_MAX_PER_SECOND", 0.5),
        payer_rate_limit_per_minute=_int("PAYER_RATE_LIMIT_PER_MINUTE", 30),
        payer_chaos_failure_rate=_float("PAYER_CHAOS_FAILURE_RATE", 0.0),
        payload_encryption_key=_env("PAYLOAD_ENCRYPTION_KEY"),
        log_level=_env("LOG_LEVEL", "INFO"),
        log_json=_bool("LOG_JSON", False),
        prometheus_bind=_env("PROMETHEUS_BIND"),
    )
