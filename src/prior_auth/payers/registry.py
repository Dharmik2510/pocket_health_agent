"""Payer registry (factory): payer_id -> adapter, built once from settings.

To add an insurer: write an adapter that satisfies ``PayerAdapter``, register it here, and
run a worker on ``payer_queue(<payer_id>)``. The stretch kit's Cobalt Mutual (portal only)
and Tamarack Community Care (fax only) would each be one adapter.
"""

from datetime import date

from prior_auth.config import Settings
from prior_auth.domain.clock import parse_dt
from prior_auth.errors import NonRetryableError
from prior_auth.kit import KitRepository
from prior_auth.payers.base import PayerAdapter
from prior_auth.payers.northlake import NorthlakeAdapter
from prior_auth.payers.reviewer import DatabricksReviewer, OfflineReviewer, Reviewer
from prior_auth.payers.simulator import PayerSimulator


class PayerRegistry:
    def __init__(self, adapters: dict[str, PayerAdapter]) -> None:
        self._adapters = adapters

    def get(self, payer_id: str) -> PayerAdapter:
        try:
            return self._adapters[payer_id]
        except KeyError:
            raise NonRetryableError(f"no adapter registered for payer {payer_id!r}") from None

    def known(self, payer_id: str) -> bool:
        return payer_id in self._adapters

    @property
    def payer_ids(self) -> list[str]:
        return sorted(self._adapters)

    @classmethod
    def from_settings(cls, settings: Settings, kit: KitRepository, rate_limit_override: int | None = None) -> "PayerRegistry":
        reviewer: Reviewer
        if settings.reviewer_provider == "databricks":
            reviewer = DatabricksReviewer(settings.databricks_base_url, settings.databricks_token, settings.reviewer_model)
        else:
            reviewer = OfflineReviewer(today=parse_dt(settings.kit_today).date())
        simulator = PayerSimulator(
            db_path=settings.runtime_dir / "northlake.sqlite",
            payer_id="northlake",
            prefix="NL",
            reviewer=reviewer,
            rate_limit_per_minute=settings.payer_rate_limit_per_minute if rate_limit_override is None else rate_limit_override,
            chaos_failure_rate=settings.payer_chaos_failure_rate,
        )
        northlake = NorthlakeAdapter(
            guide_path=kit.payer_file("northlake_health_plan.md"),
            roster_path=kit.payer_file("eligibility_roster.csv"),
            simulator=simulator,
        )
        return cls({"northlake": northlake})


def today_of(settings: Settings) -> date:
    return parse_dt(settings.kit_today).date()
