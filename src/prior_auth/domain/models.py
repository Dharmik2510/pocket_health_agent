"""Domain data: plain dataclasses that cross every boundary.

Everything here is JSON-serializable with Temporal's default data converter:
dataclasses, str-based enums, lists, dicts, str/int/float/bool and Optional.
Timestamps are ISO-8601 strings (not datetime objects) so they serialize identically
everywhere and are easy to read in the Temporal UI.

"sim" times are in the kit's simulated world (today = 2026-12-08), where one day passes
in ``WorkflowConfig.day_seconds`` real seconds.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

# --------------------------------------------------------------------------- enums


class AuthState(str, Enum):
    """Where a prior-authorization case is in its lifecycle. See domain/states.py."""

    RECEIVED = "received"
    CHECKING_COVERAGE = "checking_coverage"
    CHECKING_AUTH_RULES = "checking_auth_rules"
    AGENT_REVIEW = "agent_review"
    VERIFYING = "verifying"
    SUBMITTING = "submitting"
    AWAITING_DECISION = "awaiting_decision"
    PAYER_RESPONSE_REVIEW = "payer_response_review"
    NEEDS_HUMAN = "needs_human"
    # Terminal states: every case must end in exactly one of these.
    AUTHORIZED = "authorized"
    NOT_REQUIRED = "not_required"
    DENIED = "denied"
    ESCALATED = "escalated"


class Route(str, Enum):
    """The agent's routing decision. The first five answer an initial review,
    the last three answer an insurer's response."""

    NOT_REQUIRED = "not_required"
    READY_TO_SUBMIT = "ready_to_submit"
    MISSING_EVIDENCE = "missing_evidence"
    CRITERIA_NOT_MET = "criteria_not_met"
    NEEDS_HUMAN = "needs_human"
    RESUBMIT_WITH_INFO = "resubmit_with_info"
    REQUEST_PEER_TO_PEER = "request_peer_to_peer"
    ACCEPT_DENIAL = "accept_denial"


class AgentMode(str, Enum):
    INITIAL_REVIEW = "initial_review"
    PAYER_RESPONSE = "payer_response"


class Actor(str, Enum):
    """Who made a decision. Every audit event names one."""

    RULES = "rules"
    AGENT = "agent"
    GUARDRAIL = "guardrail"
    PAYER = "payer"
    HUMAN = "human"
    SYSTEM = "system"


class ReviewAction(str, Enum):
    """What a human reviewer can do with a paused case."""

    RESUME = "resume"  # continue, optionally with new evidence (an addendum)
    SUBMIT_ANYWAY = "submit_anyway"  # submit the agent's draft despite its concerns
    ESCALATE = "escalate"  # hand the case to a person outside the system (terminal)
    CLOSE_DENIED = "close_denied"  # accept that it is denied (terminal)
    MARK_NOT_REQUIRED = "mark_not_required"  # terminal
    RECORD_MANUAL_AUTH = "record_manual_auth"  # e.g. won on a peer-to-peer call (terminal)


# --------------------------------------------------------------------------- orders and documents


@dataclass
class Order:
    order_id: str
    patient_ref: str
    payer_name: str
    payer_id: str  # our internal key, e.g. "northlake" ("" if unknown)
    member_id: str
    cpt_code: str
    procedure_description: str
    diagnosis_codes: list[str]
    priority: str  # "routine" | "urgent"
    appointment_at: str  # ISO datetime
    clinical_note_ref: str
    age_years: Optional[int] = None
    sex: str = ""
    ordering_provider_ref: str = ""
    ordering_specialty: str = ""
    requested_site: str = ""


@dataclass
class FeedMessage:
    """One message from the EHR order feed (order.created / order.updated)."""

    message_id: str
    message_type: str
    sent_at: str
    order: Order


@dataclass
class SourceDocument:
    """A document the agent may cite: the clinical note, or an addendum a reviewer adds."""

    doc_id: str  # e.g. "SYN-PT-0001.md" or "addendum-1"
    kind: str  # "clinical_note" | "addendum"
    text: str
    author: str = ""


# --------------------------------------------------------------------------- agent output


@dataclass
class Citation:
    source_id: str  # a SourceDocument.doc_id
    quote: str  # copied word for word from that document


@dataclass
class CriterionAssessment:
    criterion: str
    status: str  # "met" | "not_met" | "unknown"
    evidence: list[Citation] = field(default_factory=list)
    note: str = ""


@dataclass
class JustificationStatement:
    statement: str
    citations: list[Citation] = field(default_factory=list)


@dataclass
class Assessment:
    """The agent's structured answer, produced by its ``submit_assessment`` tool."""

    route: Route
    summary: str
    criteria: list[CriterionAssessment] = field(default_factory=list)
    justification: list[JustificationStatement] = field(default_factory=list)
    missing_information: list[str] = field(default_factory=list)
    concerns: list[str] = field(default_factory=list)
    confidence: float = 0.0
    recommended_next_step: str = ""


@dataclass
class AgentStepRecord:
    """One line of the agent's trace: a model call or a tool call."""

    step: int
    kind: str  # "llm" | "tool" | "control" | "error"
    name: str
    detail: str = ""


# --------------------------------------------------------------------------- insurer data


@dataclass
class PayerDecision:
    """An insurer status. Terminal statuses are APPROVED, DENIED and PENDED."""

    status: str  # RECEIVED | IN_REVIEW | PENDED | APPROVED | DENIED
    tracking_id: str = ""
    reason_code: str = ""
    reason_text: str = ""
    criteria: list[dict[str, Any]] = field(default_factory=list)
    missing_information: list[str] = field(default_factory=list)
    unsupported_statements: list[str] = field(default_factory=list)
    reviewed_as: str = ""
    peer_to_peer_available: bool = False
    auth_number: str = ""
    valid_until: str = ""  # sim date, approvals only
    respond_by: str = ""  # sim date, pends only
    peer_to_peer_until: str = ""  # sim date, denials only
    decided_at: str = ""  # sim datetime
    validation_problems: list[str] = field(default_factory=list)  # our checks on the reviewer's answer

    @property
    def is_final(self) -> bool:
        return self.status in {"APPROVED", "DENIED", "PENDED"}


# --------------------------------------------------------------------------- agent task / result


@dataclass
class AgentTask:
    case_id: str
    mode: AgentMode
    order: Order
    documents: list[SourceDocument]
    max_steps: int
    payer_response: Optional[PayerDecision] = None
    prior_assessment: Optional[Assessment] = None
    guardrail_feedback: list[str] = field(default_factory=list)
    reviewer_notes: list[str] = field(default_factory=list)


@dataclass
class AgentResult:
    route: Route
    reason: str
    assessment: Optional[Assessment] = None
    steps: list[AgentStepRecord] = field(default_factory=list)
    llm_calls: int = 0
    tool_calls: int = 0
    tokens: int = 0


# --------------------------------------------------------------------------- LLM wire format


@dataclass
class ToolCallSpec:
    id: str
    name: str
    arguments: str  # JSON string, exactly as the model produced it


@dataclass
class LlmRequest:
    case_id: str
    step: int
    messages: list[dict[str, Any]]  # OpenAI chat format
    tools: list[dict[str, Any]]  # OpenAI tool specs


@dataclass
class LlmReply:
    # Usually a string, but some endpoints return a list of content blocks
    # ([{"type": "text", "text": ...}, {"type": "reasoning", ...}]). Typed Any so a reply already
    # recorded in workflow history always decodes; read it with agent.parsing.as_text().
    content: Any = ""
    tool_calls: list[ToolCallSpec] = field(default_factory=list)
    model: str = ""
    tokens: int = 0


@dataclass
class ToolInvocation:
    case_id: str
    name: str
    arguments: dict[str, Any]
    order: Order
    documents: list[SourceDocument]
    payer_response: Optional[PayerDecision] = None


@dataclass
class ToolOutput:
    ok: bool
    content: str  # JSON text handed back to the model


# --------------------------------------------------------------------------- step inputs/outputs


@dataclass
class ValidationResult:
    ok: bool
    problems: list[str] = field(default_factory=list)


@dataclass
class CoverageResult:
    active: bool
    reason: str
    plan: str = ""
    coverage_start: str = ""
    coverage_end: str = ""


@dataclass
class AuthRuleResult:
    required: Optional[bool]  # None = the table does not say; let the agent and a human decide
    rule: str


@dataclass
class VerifyRequest:
    assessment: Assessment
    documents: list[SourceDocument]


@dataclass
class VerificationResult:
    ok: bool
    problems: list[str] = field(default_factory=list)
    statements_checked: int = 0
    citations_checked: int = 0


@dataclass
class SubmissionRequest:
    case_id: str
    payer_id: str
    idempotency_key: str
    order: Order
    clinical_justification: str
    attachments: list[SourceDocument]
    sim_now: str
    responding_to_pend: Optional[list[str]] = None


@dataclass
class SubmissionReceipt:
    accepted: bool
    tracking_id: str = ""
    rejected_reason: str = ""  # HTTP 422 from the insurer


@dataclass
class PollRequest:
    payer_id: str
    tracking_id: str
    sim_now: str


@dataclass
class Notification:
    case_id: str
    sim_at: str
    kind: str  # "at_risk" | "review_needed" | "review_reminder" | "outcome"
    message: str


@dataclass
class AuditEvent:
    event_id: str  # "<case_id>:<seq>", idempotent on retry
    case_id: str
    sim_at: str
    actor: Actor
    kind: str
    summary: str
    data: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- human review


@dataclass
class ReviewTask:
    """What a person is being asked to decide while the workflow is paused."""

    kind: str  # e.g. "missing_evidence", "no_coverage", "criteria_not_met"
    reason: str
    allowed_actions: list[ReviewAction]
    resume_to: AuthState  # where RESUME goes
    opened_at: str  # sim datetime
    due_by: str = ""  # sim datetime the person should act by
    reminders_sent: int = 0


@dataclass
class ReviewDecision:
    action: ReviewAction
    reviewer: str
    note: str = ""
    addendum_text: str = ""  # new evidence; becomes a citable SourceDocument
    auth_number: str = ""  # for RECORD_MANUAL_AUTH


# --------------------------------------------------------------------------- workflow state


@dataclass
class WorkflowConfig:
    """Knobs the lifecycle logic depends on. Passed as workflow input, so recorded in history."""

    day_seconds: float = 10.0
    kit_today: str = "2026-12-08T09:00:00-05:00"
    max_agent_steps: int = 10
    max_redrafts: int = 2
    max_submissions: int = 3
    confidence_threshold: float = 0.7
    submit_when_criteria_not_met: bool = False
    poll_initial_days: float = 0.25
    poll_max_days: float = 1.0
    at_risk_days: float = 1.0
    review_reminder_days: float = 1.0
    max_review_reminders: int = 3
    search_attributes_enabled: bool = False


@dataclass
class Transition:
    from_state: AuthState
    to_state: AuthState
    actor: Actor
    reason: str
    sim_at: str


@dataclass
class CaseState:
    """Everything a case knows. Serializable, so it survives continue-as-new."""

    case_id: str
    order: Order
    state: AuthState = AuthState.RECEIVED
    # time anchors: sim_now = sim_anchor + (real_now - real_anchor) / day_seconds days
    real_anchor: str = ""
    sim_anchor: str = ""
    auth_deadline: str = ""  # sim date: appointment minus 2 business days
    at_risk: bool = False
    # facts gathered
    coverage: Optional[CoverageResult] = None
    auth_rule: Optional[AuthRuleResult] = None
    documents: list[SourceDocument] = field(default_factory=list)
    # agent and guardrails
    agent_mode: AgentMode = AgentMode.INITIAL_REVIEW
    agent_runs: int = 0
    redrafts: int = 0
    draft: Optional[Assessment] = None
    last_agent_reason: str = ""
    guardrail_feedback: list[str] = field(default_factory=list)
    reviewer_notes: list[str] = field(default_factory=list)
    override_submit: bool = False
    # insurer
    submissions: int = 0
    tracking_id: str = ""
    payer_decision: Optional[PayerDecision] = None
    responding_to_pend: Optional[list[str]] = None
    auth_number: str = ""
    # human review
    pending_review: Optional[ReviewTask] = None
    # feed de-duplication and amendments
    seen_message_ids: list[str] = field(default_factory=list)
    pending_updates: list[FeedMessage] = field(default_factory=list)
    duplicates_ignored: int = 0
    # history
    transitions: list[Transition] = field(default_factory=list)
    audit_seq: int = 0
    outcome_reason: str = ""


@dataclass
class WorkflowInput:
    message: FeedMessage
    config: WorkflowConfig
    resume_state: Optional[CaseState] = None  # set on continue-as-new


@dataclass
class CaseStatus:
    """The query view operators see (board, show, UI)."""

    case_id: str
    order_id: str
    patient_ref: str
    cpt_code: str
    procedure: str
    state: AuthState
    terminal: bool
    at_risk: bool
    appointment_at: str
    auth_deadline: str
    sim_now: str
    days_to_deadline: float
    tracking_id: str
    auth_number: str
    submissions: int
    agent_runs: int
    pending_review: Optional[ReviewTask]
    last_route: str
    last_summary: str
    outcome_reason: str
    transitions: list[Transition]
