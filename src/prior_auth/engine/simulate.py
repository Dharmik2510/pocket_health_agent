"""Run feed messages through the engine in-process (no Temporal). Used by tests and the CLI."""

import json
from pathlib import Path

from prior_auth.domain.models import CaseStatus, FeedMessage, WorkflowConfig
from prior_auth.engine.lifecycle import CaseEngine
from prior_auth.engine.local_runtime import LocalPorts, Playbook
from prior_auth.services import Services


def load_playbook(path: Path | None) -> Playbook:
    if path is None or not Path(path).exists():
        return Playbook()
    data = json.loads(Path(path).read_text())
    return Playbook(entries={k: list(v) for k, v in data.get("decisions", {}).items()},
                    reviewer=data.get("reviewer", "playbook-reviewer"))


async def simulate(services: Services, messages: list[FeedMessage], config: WorkflowConfig,
                   playbook: Playbook | None = None) -> dict[str, tuple[CaseEngine, CaseStatus]]:
    """Deliver every message (creating one engine per order, de-duplicating the rest), then run each case."""
    engines: dict[str, CaseEngine] = {}
    for message in messages:
        order_id = message.order.order_id
        if order_id not in engines:
            ports = LocalPorts(services, playbook or Playbook())
            engine = CaseEngine.new(message, config, ports)
            ports.state = engine.s
            ports.validator = engine.validate_review
            engines[order_id] = engine
        else:
            engines[order_id].on_feed_message(message)
    results = {}
    for order_id, engine in engines.items():
        results[order_id] = (engine, await engine.run())
    return results
