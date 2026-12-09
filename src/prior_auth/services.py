"""Application services: the real work behind every step.

This is the "use case" layer. Temporal activities (temporal/activities.py) are thin wrappers
around these methods, and the in-process runner (engine/local_runtime.py) calls them directly.
Keeping the logic here means it is unit-testable without Temporal, and the same code runs in
both modes.

Services raise RetryableError / NonRetryableError, never Temporal exceptions.
"""

import json
import logging
from dataclasses import asdict, dataclass

from prior_auth.agent import guardrails
from prior_auth.agent.llm import ChatModel, DatabricksChatModel, OfflineChatModel
from prior_auth.audit import AuditStore
from prior_auth.config import Settings
from prior_auth.domain.clock import parse_dt
from prior_auth.domain.models import (
    AuditEvent,
    AuthRuleResult,
    CoverageResult,
    LlmReply,
    LlmRequest,
    Notification,
    Order,
    PayerDecision,
    PollRequest,
    SourceDocument,
    SubmissionReceipt,
    SubmissionRequest,
    ToolInvocation,
    ToolOutput,
    ValidationResult,
    VerificationResult,
    VerifyRequest,
)
from prior_auth.domain.validation import validate_order
from prior_auth.errors import NonRetryableError
from prior_auth.kit import KitRepository
from prior_auth.payers.registry import PayerRegistry, today_of

log = logging.getLogger("prior_auth.services")


@dataclass
class Services:
    settings: Settings
    kit: KitRepository
    payers: PayerRegistry
    model: ChatModel
    audit_store: AuditStore

    # ------------------------------------------------------------------ factory

    @classmethod
    def build(cls, settings: Settings, payer_rate_limit_override: int | None = None) -> "Services":
        """Composition root: wire concrete implementations from settings."""
        kit = KitRepository(settings.kit_dir)
        payers = PayerRegistry.from_settings(settings, kit, rate_limit_override=payer_rate_limit_override)
        model: ChatModel
        if settings.llm_provider == "databricks":
            model = DatabricksChatModel(settings.databricks_base_url, settings.databricks_token, settings.agent_model)
        else:
            model = OfflineChatModel(payers, today_of(settings))
        return cls(settings=settings, kit=kit, payers=payers, model=model, audit_store=AuditStore(settings.runtime_dir))

    # ------------------------------------------------------------------ intake (deterministic)

    async def validate_order(self, order: Order) -> ValidationResult:
        return validate_order(order, known_payer=self.payers.known(order.payer_id),
                              note_exists=self.kit.note_path(order.clinical_note_ref) is not None)

    async def check_coverage(self, order: Order) -> CoverageResult:
        adapter = self.payers.get(order.payer_id)
        return adapter.check_coverage(order.member_id, parse_dt(order.appointment_at).date())

    async def check_auth_rules(self, order: Order) -> AuthRuleResult:
        return self.payers.get(order.payer_id).requires_auth(order.cpt_code)

    async def load_documents(self, order: Order) -> list[SourceDocument]:
        note = self.kit.clinical_note(order)
        if note is None:
            raise NonRetryableError(f"clinical note not found: {order.clinical_note_ref}")
        return [note]

    # ------------------------------------------------------------------ agent

    async def llm_complete(self, request: LlmRequest) -> LlmReply:
        return await self.model.complete(request)

    async def run_agent_tool(self, inv: ToolInvocation) -> ToolOutput:
        """Execute one read-only agent tool. Results are JSON text for the model."""
        order = inv.order
        try:
            if inv.name == "get_order":
                payload = asdict(order)
            elif inv.name == "check_coverage":
                payload = asdict(await self.check_coverage(order))
            elif inv.name == "lookup_auth_requirement":
                payload = asdict(await self.check_auth_rules(order))
            elif inv.name == "get_payer_guide":
                payload = {"payer": order.payer_name, "guide": self.payers.get(order.payer_id).guide_text()}
            elif inv.name == "get_clinical_documents":
                payload = {"documents": [asdict(d) for d in inv.documents]}
            elif inv.name == "get_payer_response":
                payload = asdict(inv.payer_response) if inv.payer_response else {"error": "no insurer response yet"}
            else:
                return ToolOutput(ok=False, content=json.dumps({"error": f"unknown tool {inv.name}"}))
        except NonRetryableError as e:
            return ToolOutput(ok=False, content=json.dumps({"error": str(e)}))
        return ToolOutput(ok=True, content=json.dumps(payload, default=str))

    async def verify_assessment(self, req: VerifyRequest) -> VerificationResult:
        return guardrails.verify(req.assessment, req.documents)

    # ------------------------------------------------------------------ insurer

    async def submit_to_payer(self, req: SubmissionRequest) -> SubmissionReceipt:
        return await self.payers.get(req.payer_id).submit(req)

    async def poll_payer(self, req: PollRequest) -> PayerDecision:
        return await self.payers.get(req.payer_id).poll(req)

    # ------------------------------------------------------------------ audit and notifications

    async def record_audit(self, event: AuditEvent) -> None:
        self.audit_store.append(event)

    async def notify_operators(self, n: Notification) -> None:
        log.warning("[%s] %s: %s", n.case_id, n.kind, n.message)
        self.audit_store.notify(n)
