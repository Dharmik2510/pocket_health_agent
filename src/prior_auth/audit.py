"""Append-only audit trail and operator notifications (JSON lines on disk).

Every decision (rules, agent, guardrail, insurer, human) becomes one event. Writes are
idempotent on ``event_id`` so an activity retry can never duplicate a line. In production
this is write-once object storage or a ledger table; the interface stays the same.
"""

import json
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any

from prior_auth.domain.models import AuditEvent, Notification

_lock = threading.Lock()


def _json_default(value: Any) -> Any:
    if hasattr(value, "value"):  # enums
        return value.value
    raise TypeError(f"not JSON serializable: {type(value)}")


class AuditStore:
    def __init__(self, runtime_dir: Path) -> None:
        self.dir = runtime_dir / "audit"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.inbox = runtime_dir / "notifications.jsonl"

    def _path(self, case_id: str) -> Path:
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in case_id)
        return self.dir / f"{safe}.jsonl"

    def append(self, event: AuditEvent) -> bool:
        """Returns False if the event was already recorded (idempotent replay)."""
        path = self._path(event.case_id)
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                with path.open() as f:
                    if any(json.loads(line).get("event_id") == event.event_id for line in f if line.strip()):
                        return False
            with path.open("a") as f:
                f.write(json.dumps(asdict(event), default=_json_default) + "\n")
        return True

    def read(self, case_id: str) -> list[dict[str, Any]]:
        path = self._path(case_id)
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def cases(self) -> list[str]:
        return sorted(p.stem for p in self.dir.glob("*.jsonl"))

    def notify(self, n: Notification) -> None:
        self.inbox.parent.mkdir(parents=True, exist_ok=True)
        with _lock, self.inbox.open("a") as f:
            f.write(json.dumps(asdict(n)) + "\n")

    def notifications(self) -> list[dict[str, Any]]:
        if not self.inbox.exists():
            return []
        return [json.loads(line) for line in self.inbox.read_text().splitlines() if line.strip()]
