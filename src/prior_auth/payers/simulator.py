"""A simulated insurer back end: the parts of Northlake the shared endpoint does not cover.

What it simulates, per the kit's reviewer doc and Northlake's guide:

* submit returns a tracking ID, never a decision; the same idempotency key returns the same ID
* malformed requests (missing CPT / ICD-10) are rejected with a 422-style receipt
* the decision appears only after a delay (1-3 simulated days routine, up to 72h urgent)
* 30 calls a minute across all endpoints, over which you get a 429 with Retry-After
* optional chaos: random 503s, to show retries in the Temporal UI

State lives in SQLite so it survives worker restarts. Decisions are computed once and
cached (first writer wins), so concurrent or retried polls are safe.
"""

import hashlib
import json
import random
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from prior_auth.domain.clock import add_business_days, parse_dt
from prior_auth.domain.models import PayerDecision, PollRequest, SubmissionReceipt, SubmissionRequest
from prior_auth.domain.validation import CPT_RE, ICD10_RE
from prior_auth.errors import RetryableError
from prior_auth.payers.reviewer import Reviewer, to_decision

SCHEMA = """
CREATE TABLE IF NOT EXISTS submissions (
    idempotency_key TEXT PRIMARY KEY,
    tracking_id     TEXT UNIQUE NOT NULL,
    payer_id        TEXT NOT NULL,
    request_json    TEXT NOT NULL,
    submitted_at    TEXT NOT NULL,   -- sim time
    ready_at        TEXT NOT NULL,   -- sim time the decision becomes visible
    decision_json   TEXT             -- cached reviewer decision
);
CREATE TABLE IF NOT EXISTS calls (at REAL NOT NULL);  -- real epoch seconds, for the rate limit
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
"""


class PayerSimulator:
    def __init__(
        self,
        db_path: Path,
        payer_id: str,
        prefix: str,
        reviewer: Reviewer,
        rate_limit_per_minute: int = 30,
        chaos_failure_rate: float = 0.0,
    ) -> None:
        self.payer_id = payer_id
        self.prefix = prefix
        self.reviewer = reviewer
        self.rate_limit = rate_limit_per_minute
        self.chaos = chaos_failure_rate
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db_path = db_path
        self._lock = threading.Lock()
        with self._conn():
            pass

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._db_path, timeout=10)
            conn.executescript(SCHEMA)  # idempotent; survives the file being deleted by `reset`
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()

    # ------------------------------------------------------------------ guards

    def _gate(self) -> None:
        """Rate limit + chaos, applied to every endpoint like the real API."""
        if self.chaos and random.random() < self.chaos:
            raise RetryableError(f"{self.prefix}: 503 service unavailable (simulated chaos)")
        if self.rate_limit <= 0:
            return
        now = time.time()
        with self._conn() as c:
            c.execute("DELETE FROM calls WHERE at < ?", (now - 60,))
            (count,) = c.execute("SELECT COUNT(*) FROM calls").fetchone()
            if count >= self.rate_limit:
                (oldest,) = c.execute("SELECT MIN(at) FROM calls").fetchone()
                raise RetryableError(f"{self.prefix}: 429 rate limited", retry_after_seconds=max(1.0, 60 - (now - oldest)))
            c.execute("INSERT INTO calls(at) VALUES (?)", (now,))

    # ------------------------------------------------------------------ submit

    async def submit(self, req: SubmissionRequest) -> SubmissionReceipt:
        self._gate()
        problems = []
        if not CPT_RE.match(req.order.cpt_code or ""):
            problems.append("missing or invalid CPT code")
        if not req.order.diagnosis_codes or not all(ICD10_RE.match(c) for c in req.order.diagnosis_codes):
            problems.append("missing or invalid ICD-10 code")
        if problems:
            return SubmissionReceipt(accepted=False, rejected_reason="HTTP 422: " + "; ".join(problems))

        with self._conn() as c:
            row = c.execute(
                "SELECT tracking_id FROM submissions WHERE idempotency_key = ?", (req.idempotency_key,)
            ).fetchone()
            if row:  # idempotent replay: same key, same tracking ID
                return SubmissionReceipt(accepted=True, tracking_id=row[0])
            c.execute("INSERT OR IGNORE INTO counters(name, value) VALUES ('tracking', 0)")
            c.execute("UPDATE counters SET value = value + 1 WHERE name = 'tracking'")
            (n,) = c.execute("SELECT value FROM counters WHERE name = 'tracking'").fetchone()
            tracking_id = f"{self.prefix}-{n:06d}"
            submitted = parse_dt(req.sim_now)
            ready = submitted + timedelta(days=self._delay_days(tracking_id, req.order.priority))
            c.execute(
                "INSERT INTO submissions VALUES (?, ?, ?, ?, ?, ?, NULL)",
                (req.idempotency_key, tracking_id, req.payer_id, json.dumps(self._reviewer_request(tracking_id, req)),
                 submitted.isoformat(), ready.isoformat()),
            )
        return SubmissionReceipt(accepted=True, tracking_id=tracking_id)

    @staticmethod
    def _delay_days(tracking_id: str, priority: str) -> float:
        """Deterministic per tracking ID: routine 1-3 days, urgent 0.5-2 days."""
        h = int(hashlib.sha256(tracking_id.encode()).hexdigest(), 16)
        return (0.5 + (h % 4) * 0.5) if priority == "urgent" else (1 + h % 3)

    @staticmethod
    def _reviewer_request(tracking_id: str, req: SubmissionRequest) -> dict[str, Any]:
        """Exactly the request shape the shared reviewer endpoint expects."""
        return {
            "tracking_id": tracking_id,
            "member_id": req.order.member_id,
            "cpt_code": req.order.cpt_code,
            "diagnosis_codes": req.order.diagnosis_codes,
            "priority": req.order.priority,
            "appointment_date": parse_dt(req.order.appointment_at).date().isoformat(),
            "clinical_justification": req.clinical_justification,
            "attachments": [{"name": d.doc_id, "text": d.text} for d in req.attachments],
            "responding_to_pend": req.responding_to_pend,
        }

    # ------------------------------------------------------------------ poll

    async def poll(self, req: PollRequest) -> PayerDecision:
        self._gate()
        with self._conn() as c:
            row = c.execute(
                "SELECT request_json, submitted_at, ready_at, decision_json FROM submissions WHERE tracking_id = ?",
                (req.tracking_id,),
            ).fetchone()
        if row is None:
            raise RetryableError(f"{self.prefix}: unknown tracking ID {req.tracking_id}")
        request_json, submitted_at, ready_at, decision_json = row
        now = parse_dt(req.sim_now)
        if now < parse_dt(ready_at):
            halfway = parse_dt(submitted_at) + (parse_dt(ready_at) - parse_dt(submitted_at)) / 2
            return PayerDecision(status="IN_REVIEW" if now >= halfway else "RECEIVED", tracking_id=req.tracking_id)

        if decision_json is None:
            # Call the reviewer outside the DB lock; cache with "first writer wins".
            raw = await self.reviewer.review(json.loads(request_json))
            decision = self._finalize(to_decision(raw, req.tracking_id), parse_dt(ready_at))
            with self._conn() as c:
                c.execute(
                    "UPDATE submissions SET decision_json = ? WHERE tracking_id = ? AND decision_json IS NULL",
                    (json.dumps(asdict(decision)), req.tracking_id),
                )
                (decision_json,) = c.execute(
                    "SELECT decision_json FROM submissions WHERE tracking_id = ?", (req.tracking_id,)
                ).fetchone()
        return PayerDecision(**json.loads(decision_json))

    def _finalize(self, d: PayerDecision, decided_at: datetime) -> PayerDecision:
        """What Northlake does after a decision (from the reviewer doc)."""
        d.decided_at = decided_at.isoformat()
        if d.status == "APPROVED":
            digits = int(hashlib.sha256(d.tracking_id.encode()).hexdigest(), 16) % 100000
            d.auth_number = f"SYN-AUTH-{self.prefix}-{digits:05d}"
            d.valid_until = (decided_at + timedelta(days=60)).date().isoformat()
        elif d.status == "PENDED":
            d.respond_by = (decided_at + timedelta(days=5)).isoformat()
        elif d.status == "DENIED":
            d.peer_to_peer_until = add_business_days(decided_at.date(), 5).isoformat()
        return d
