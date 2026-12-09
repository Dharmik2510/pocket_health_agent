"""Northlake Health Plan adapter.

Everything Northlake-specific lives here and in its kit files:
* the authorization table is parsed from Northlake's own guide (data, not hard-coded)
* coverage comes from the eligibility roster
* submit/poll go to the simulated back end, which calls the shared reviewer endpoint
"""

import csv
import re
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import Optional

from prior_auth.domain.models import (
    AgentMode,
    Assessment,
    AuthRuleResult,
    CoverageResult,
    Order,
    PayerDecision,
    PollRequest,
    SourceDocument,
    SubmissionReceipt,
    SubmissionRequest,
)
from prior_auth.payers import northlake_heuristics
from prior_auth.payers.simulator import PayerSimulator

TABLE_ROW = re.compile(r"^\|\s*([\d,\s]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*$")


class NorthlakeAdapter:
    payer_id = "northlake"
    display_name = "Northlake Health Plan"

    def __init__(self, guide_path: Path, roster_path: Path, simulator: PayerSimulator) -> None:
        self._guide_path = guide_path
        self._roster_path = roster_path
        self._sim = simulator

    # ------------------------------------------------------------------ guide

    def guide_text(self) -> str:
        return self._guide_path.read_text()

    @cached_property
    def auth_table(self) -> dict[str, tuple[bool, str]]:
        """CPT -> (required?, procedure), parsed from the guide's markdown table."""
        table: dict[str, tuple[bool, str]] = {}
        for line in self.guide_text().splitlines():
            m = TABLE_ROW.match(line.strip())
            if not m:
                continue
            codes, procedure, rule = m.groups()
            required = rule.strip().lower() == "required"
            for code in re.findall(r"\d{5}", codes):
                table[code] = (required, procedure.strip())
        return table

    def requires_auth(self, cpt_code: str) -> AuthRuleResult:
        hit = self.auth_table.get(cpt_code)
        if hit is None:
            return AuthRuleResult(required=None, rule=f"CPT {cpt_code} is not in Northlake's table")
        required, procedure = hit
        word = "required" if required else "not required"
        return AuthRuleResult(required=required, rule=f"Northlake table: {procedure} ({cpt_code}) - authorization {word}")

    # ------------------------------------------------------------------ coverage

    def check_coverage(self, member_id: str, on_date: date) -> CoverageResult:
        with self._roster_path.open() as f:
            rows = [r for r in csv.DictReader(f) if r["member_id"] == member_id]
        if not rows:
            return CoverageResult(active=False, reason=f"member {member_id} is not on Northlake's roster")
        for r in rows:
            start = date.fromisoformat(r["coverage_start"]) if r["coverage_start"] else date.min
            end = date.fromisoformat(r["coverage_end"]) if r["coverage_end"] else date.max
            if start <= on_date <= end:
                return CoverageResult(active=True, reason=f"active on {on_date}", plan=r["plan"],
                                      coverage_start=r["coverage_start"], coverage_end=r["coverage_end"])
        r = rows[-1]
        return CoverageResult(
            active=False,
            reason=f"coverage {r['coverage_start']} to {r['coverage_end'] or 'open'} does not include {on_date}",
            plan=r["plan"], coverage_start=r["coverage_start"], coverage_end=r["coverage_end"],
        )

    # ------------------------------------------------------------------ submit / poll

    async def submit(self, request: SubmissionRequest) -> SubmissionReceipt:
        return await self._sim.submit(request)

    async def poll(self, request: PollRequest) -> PayerDecision:
        return await self._sim.poll(request)

    # ------------------------------------------------------------------ offline stand-in

    def heuristic_assessment(
        self,
        order: Order,
        documents: list[SourceDocument],
        sim_today: date,
        mode: AgentMode = AgentMode.INITIAL_REVIEW,
        payer_response: Optional[PayerDecision] = None,
    ) -> Assessment:
        return northlake_heuristics.assess(order, documents, sim_today, mode, payer_response)
