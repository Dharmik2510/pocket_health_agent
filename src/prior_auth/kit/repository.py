"""Reads the synthetic domain kit from disk (orders feed, clinical notes, payer files).

This is the only module that knows the kit's file layout. In production it would be
replaced by an EHR integration and a document store behind the same methods.
"""

import json
from functools import cached_property
from pathlib import Path

from prior_auth.domain.models import FeedMessage, Order, SourceDocument

# Insurer display name in the feed -> our payer_id (adapter key).
PAYER_IDS = {
    "northlake health plan": "northlake",
    "cobalt mutual": "cobalt",
    "tamarack community care": "tamarack",
}


def payer_id_for(payer_name: str) -> str:
    return PAYER_IDS.get(payer_name.strip().lower(), "")


class KitRepository:
    def __init__(self, kit_dir: Path, dataset: str = "core") -> None:
        self.kit_dir = Path(kit_dir)
        self.dataset_dir = self.kit_dir / dataset
        self.feed_path = self.dataset_dir / "orders" / "ehr_orders.json"

    # ------------------------------------------------------------------ feed

    def load_feed(self, path: Path | None = None) -> list[FeedMessage]:
        """All feed messages, oldest first (the feed file is not in time order)."""
        raw = json.loads(Path(path or self.feed_path).read_text())
        messages = [self._message(m) for m in raw.get("messages", [])]
        return sorted(messages, key=lambda m: _sortable(m.sent_at))

    @staticmethod
    def _message(m: dict) -> FeedMessage:
        o = m["order"]
        patient = o.get("patient", {})
        coverage = o.get("coverage", {})
        procedure = o.get("procedure", {})
        provider = o.get("ordering_provider", {})
        order = Order(
            order_id=o.get("order_id", ""),
            patient_ref=patient.get("patient_ref", ""),
            age_years=patient.get("age_years"),
            sex=patient.get("sex", ""),
            payer_name=coverage.get("payer_name", ""),
            payer_id=payer_id_for(coverage.get("payer_name", "")),
            member_id=coverage.get("member_id", ""),
            cpt_code=str(procedure.get("cpt_code", "") or ""),
            procedure_description=procedure.get("description", ""),
            diagnosis_codes=list(o.get("diagnosis_codes") or []),
            priority=o.get("priority", "routine"),
            ordering_provider_ref=provider.get("provider_ref", ""),
            ordering_specialty=provider.get("specialty", ""),
            requested_site=o.get("requested_site", ""),
            appointment_at=o.get("appointment_at", ""),
            clinical_note_ref=o.get("clinical_note_ref", ""),
        )
        return FeedMessage(
            message_id=m["message_id"],
            message_type=m.get("message_type", "order.created"),
            sent_at=m.get("sent_at", ""),
            order=order,
        )

    # ------------------------------------------------------------------ clinical notes

    def note_path(self, note_ref: str) -> Path | None:
        """Resolve a ``clinical_note_ref``. The kit says refs are relative to the feed's folder;
        in practice they resolve against the dataset folder, so try both."""
        if not note_ref:
            return None
        for base in (self.feed_path.parent, self.dataset_dir, self.kit_dir):
            candidate = (base / note_ref).resolve()
            if candidate.is_file() and self.kit_dir.resolve() in candidate.parents:
                return candidate
        return None

    def clinical_note(self, order: Order) -> SourceDocument | None:
        path = self.note_path(order.clinical_note_ref)
        if path is None:
            return None
        return SourceDocument(
            doc_id=path.name, kind="clinical_note", text=path.read_text(), author=order.ordering_provider_ref
        )

    # ------------------------------------------------------------------ payer files

    def payer_file(self, name: str) -> Path:
        return self.dataset_dir / "payers" / name

    @cached_property
    def glossary(self) -> str:
        path = self.kit_dir / "glossary.md"
        return path.read_text() if path.exists() else ""


def _sortable(ts: str) -> str:
    # Normalise the kit's unpadded hours ("T9:11") so string sort matches time order.
    from prior_auth.domain.clock import parse_dt

    try:
        return parse_dt(ts).isoformat()
    except ValueError:
        return ts
