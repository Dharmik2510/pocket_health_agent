"""The prior-authorization lifecycle engine: the "supervisor" of the whole design.

One engine instance drives one case. It is a state machine loop:

    while the case is not terminal:
        apply any order updates that arrived
        run the handler for the current state   (each handler ends with a transition)

Rules for this file (they are what make it safe to run inside a Temporal workflow):
* no I/O, no clocks, no randomness: everything external goes through ``self.ports``
* every state change goes through ``_goto``, which checks the transition table, records it,
  audits it and publishes it for operators
* any step that fails after its retries sends the case to a person, never into limbo
"""

from dataclasses import replace
from datetime import datetime
from typing import Awaitable, Callable, Optional

from prior_auth.domain.clock import auth_deadline, days_between, parse_dt, sim_now
from prior_auth.domain.models import (
    Actor,
    AgentMode,
    AgentTask,
    Assessment,
    AuditEvent,
    AuthState,
    CaseState,
    CaseStatus,
    FeedMessage,
    Notification,
    PollRequest,
    ReviewAction,
    ReviewDecision,
    ReviewTask,
    Route,
    SourceDocument,
    SubmissionRequest,
    Transition,
    VerifyRequest,
    WorkflowConfig,
)
from prior_auth.domain.states import PRE_SUBMISSION, TERMINAL, check_transition
from prior_auth.domain.validation import LOGISTICS_FIELDS, changed_fields
from prior_auth.engine.ports import LifecyclePorts
from prior_auth.errors import StepFailed

A = ReviewAction
S = AuthState

# What a person may do, by the reason the case was paused.
KIND_ACTIONS: dict[str, list[ReviewAction]] = {
    "invalid_order": [A.RESUME, A.ESCALATE],
    "no_coverage": [A.RESUME, A.ESCALATE],
    "missing_evidence": [A.RESUME, A.SUBMIT_ANYWAY, A.ESCALATE],
    "criteria_not_met": [A.SUBMIT_ANYWAY, A.RESUME, A.ESCALATE],
    "low_confidence": [A.RESUME, A.SUBMIT_ANYWAY, A.ESCALATE],
    "agent_needs_human": [A.RESUME, A.SUBMIT_ANYWAY, A.MARK_NOT_REQUIRED, A.ESCALATE],
    "agent_rules_conflict": [A.RESUME, A.MARK_NOT_REQUIRED, A.ESCALATE],
    "guardrail_failed": [A.RESUME, A.ESCALATE],
    "submission_rejected": [A.RESUME, A.ESCALATE],
    "too_many_submissions": [A.ESCALATE, A.CLOSE_DENIED],
    "deadline_passed": [A.RESUME, A.RECORD_MANUAL_AUTH, A.ESCALATE],
    "reviewer_inconsistent": [A.RECORD_MANUAL_AUTH, A.CLOSE_DENIED, A.ESCALATE],
    "pend_needs_info": [A.RESUME, A.CLOSE_DENIED, A.ESCALATE],
    "peer_to_peer": [A.RECORD_MANUAL_AUTH, A.CLOSE_DENIED, A.ESCALATE],
    "order_changed": [A.RESUME, A.ESCALATE],
    "system_error": [A.RESUME, A.ESCALATE],
}
# Pauses that end in a denial if nobody acts before ``due_by`` (insurer-imposed clocks).
CLOSES_AS_DENIED_WHEN_DUE = {"pend_needs_info", "peer_to_peer"}
MAX_TRANSITIONS = 120  # loop guard: a bug must never spin a case forever


def case_id_for(order_id: str) -> str:
    return f"prior-auth-{order_id}"


class CaseEngine:
    def __init__(self, state: CaseState, config: WorkflowConfig, ports: LifecyclePorts) -> None:
        self.s = state
        self.config = config
        self.ports = ports
        self._handlers: dict[AuthState, Callable[[], Awaitable[None]]] = {
            S.RECEIVED: self._received,
            S.CHECKING_COVERAGE: self._checking_coverage,
            S.CHECKING_AUTH_RULES: self._checking_auth_rules,
            S.AGENT_REVIEW: self._agent_review,
            S.VERIFYING: self._verifying,
            S.SUBMITTING: self._submitting,
            S.AWAITING_DECISION: self._awaiting_decision,
            S.PAYER_RESPONSE_REVIEW: self._payer_response_review,
            S.NEEDS_HUMAN: self._needs_human,
        }

    @classmethod
    def new(cls, message: FeedMessage, config: WorkflowConfig, ports: LifecyclePorts) -> "CaseEngine":
        state = CaseState(case_id=case_id_for(message.order.order_id), order=message.order,
                          seen_message_ids=[message.message_id])
        return cls(state, config, ports)

    # ================================================================== time

    def sim_now(self) -> datetime:
        return sim_now(self.ports.real_now(), self.s.real_anchor, self.s.sim_anchor, self.config.day_seconds)

    def days_to_deadline(self) -> float:
        if not self.s.auth_deadline:
            return 0.0
        return days_between(self.sim_now(), parse_dt(self.s.auth_deadline).date())

    async def _sleep_days(self, days: float) -> None:
        await self.ports.sleep(max(days, 0.01) * self.config.day_seconds)

    # ================================================================== main loop

    async def run(self) -> CaseStatus:
        if not self.s.real_anchor:  # first run (not a continue-as-new)
            self.s.real_anchor = self.ports.real_now().isoformat()
            self.s.sim_anchor = self.config.kit_today
            self.s.auth_deadline = _deadline_or_blank(self.s.order.appointment_at)  # bad dates: caught by validation
            await self._audit(Actor.SYSTEM, "case_opened",
                              f"Order {self.s.order.order_id} received; authorization needed by {self.s.auth_deadline}",
                              {"order": self.s.order.order_id, "appointment_at": self.s.order.appointment_at})
            self.ports.publish(self.s)

        while self.s.state not in TERMINAL:
            self.ports.checkpoint(self.s)
            if len(self.s.transitions) > MAX_TRANSITIONS:
                await self._force_escalate("loop guard: too many transitions")
                break
            await self._apply_updates()
            if self.s.state in TERMINAL:
                break
            try:
                await self._handlers[self.s.state]()
            except StepFailed as e:
                if self.s.state is S.NEEDS_HUMAN:
                    await self._force_escalate(f"failure while paused for a person: {e}")
                else:
                    await self._to_human("system_error", f"{e.step} failed after retries: {e.message}",
                                         resume_to=self.s.state, actor=Actor.SYSTEM)
        return self.status()

    # ================================================================== handlers

    async def _received(self) -> None:
        result = await self.ports.validate_order(self.s.order)
        if not result.ok:
            await self._to_human("invalid_order", "Order failed validation: " + "; ".join(result.problems),
                                 resume_to=S.RECEIVED, actor=Actor.RULES)
            return
        await self._goto(S.CHECKING_COVERAGE, Actor.RULES, "order is complete and well-formed")

    async def _checking_coverage(self) -> None:
        coverage = await self.ports.check_coverage(self.s.order)
        self.s.coverage = coverage
        if not coverage.active:
            await self._to_human(
                "no_coverage",
                f"No active coverage on the appointment date: {coverage.reason}. "
                "A member without coverage never reaches the insurer's reviewer; the front desk must "
                "confirm new coverage or self-pay.",
                resume_to=S.CHECKING_COVERAGE, actor=Actor.RULES,
            )
            return
        await self._goto(S.CHECKING_AUTH_RULES, Actor.RULES, f"coverage {coverage.reason} ({coverage.plan})")

    async def _checking_auth_rules(self) -> None:
        rule = await self.ports.check_auth_rules(self.s.order)
        self.s.auth_rule = rule
        if rule.required is False:
            await self._goto(S.NOT_REQUIRED, Actor.RULES, rule.rule)
            return
        if not self.s.documents:
            self.s.documents = await self.ports.load_documents(self.s.order)
        self.s.agent_mode = AgentMode.INITIAL_REVIEW
        await self._goto(S.AGENT_REVIEW, Actor.RULES, rule.rule)

    async def _agent_review(self) -> None:
        await self._run_agent(AgentMode.INITIAL_REVIEW)

    async def _payer_response_review(self) -> None:
        await self._run_agent(AgentMode.PAYER_RESPONSE)

    async def _run_agent(self, mode: AgentMode) -> None:
        s = self.s
        s.agent_mode = mode
        s.agent_runs += 1
        task = AgentTask(
            case_id=s.case_id, mode=mode, order=s.order, documents=s.documents,
            max_steps=self.config.max_agent_steps,
            payer_response=s.payer_decision if mode is AgentMode.PAYER_RESPONSE else None,
            prior_assessment=s.draft, guardrail_feedback=list(s.guardrail_feedback),
            reviewer_notes=list(s.reviewer_notes),
        )
        result = await self.ports.run_agent(task, s.agent_runs)
        s.last_agent_reason = result.reason
        a = result.assessment
        await self._audit(Actor.AGENT, "agent_result", f"route {result.route.value}: {result.reason}", {
            "mode": mode.value,
            "route": result.route.value,
            "confidence": a.confidence if a else None,
            "criteria": [{"criterion": c.criterion, "status": c.status,
                          "evidence": [f"{e.source_id}: {e.quote}" for e in c.evidence]} for c in (a.criteria if a else [])],
            "justification": [st.statement for st in (a.justification if a else [])],
            "missing_information": a.missing_information if a else [],
            "concerns": a.concerns if a else [],
            "steps": [f"{r.step}. {r.kind} {r.name}: {r.detail}" for r in result.steps],
            "llm_calls": result.llm_calls, "tool_calls": result.tool_calls, "tokens": result.tokens,
        })
        route = result.route
        back = S.AGENT_REVIEW if mode is AgentMode.INITIAL_REVIEW else S.PAYER_RESPONSE_REVIEW

        if mode is AgentMode.INITIAL_REVIEW:
            if route is Route.READY_TO_SUBMIT and a is not None:
                s.draft = a
                if a.confidence < self.config.confidence_threshold:
                    await self._to_human("low_confidence", f"Agent is only {a.confidence:.0%} confident: {a.summary}",
                                         resume_to=back)
                    return
                s.guardrail_feedback = []
                await self._goto(S.VERIFYING, Actor.AGENT, a.summary)
            elif route is Route.NOT_REQUIRED:
                if s.auth_rule is not None and s.auth_rule.required is True:
                    await self._to_human("agent_rules_conflict",
                                         f"Agent says not required, but {s.auth_rule.rule}", resume_to=back)
                    return
                await self._goto(S.NOT_REQUIRED, Actor.AGENT, result.reason)
            elif route is Route.MISSING_EVIDENCE and a is not None:
                s.draft = a
                await self._to_human("missing_evidence",
                                     "Missing evidence: " + "; ".join(a.missing_information or [a.summary]),
                                     resume_to=back)
            elif route is Route.CRITERIA_NOT_MET and a is not None:
                s.draft = a
                if self.config.submit_when_criteria_not_met:
                    await self._goto(S.VERIFYING, Actor.AGENT, "criteria not met; policy says submit anyway")
                    return
                await self._to_human("criteria_not_met",
                                     "Criteria not met, so a request would be denied: " + " ".join(a.concerns or [a.summary]),
                                     resume_to=back)
            else:
                await self._to_human("agent_needs_human", result.reason, resume_to=back)
            return

        # Responding to the insurer
        decision = s.payer_decision
        status = decision.status if decision else ""
        if route is Route.RESUBMIT_WITH_INFO and status == "PENDED" and a is not None:
            s.draft = a
            s.responding_to_pend = list(decision.missing_information or decision.unsupported_statements)
            await self._goto(S.VERIFYING, Actor.AGENT, a.summary)
        elif route is Route.ACCEPT_DENIAL and status == "DENIED":
            await self._goto(S.DENIED, Actor.AGENT, f"{decision.reason_code}: {decision.reason_text}")
        elif route is Route.REQUEST_PEER_TO_PEER and status == "DENIED":
            await self._to_human("peer_to_peer",
                                 f"Denied, but the record appears to meet the criteria. The ordering physician can "
                                 f"request a peer-to-peer call until {decision.peer_to_peer_until}.",
                                 resume_to=back, due_by=decision.peer_to_peer_until)
        elif route is Route.MISSING_EVIDENCE and status == "PENDED":
            await self._to_human("pend_needs_info",
                                 "Insurer pended for: " + "; ".join(decision.missing_information or ["more information"])
                                 + f". Respond by {decision.respond_by} or it closes as denied.",
                                 resume_to=back, due_by=decision.respond_by)
        else:
            await self._to_human("agent_needs_human", f"After {status}: {result.reason}", resume_to=back)

    async def _verifying(self) -> None:
        s = self.s
        back = S.AGENT_REVIEW if s.agent_mode is AgentMode.INITIAL_REVIEW else S.PAYER_RESPONSE_REVIEW
        if s.draft is None:
            await self._to_human("system_error", "nothing to verify", resume_to=S.AGENT_REVIEW)
            return
        result = await self.ports.verify(VerifyRequest(assessment=s.draft, documents=s.documents))
        await self._audit(Actor.GUARDRAIL, "verification", "passed" if result.ok else f"failed: {result.problems}", {
            "ok": result.ok, "problems": result.problems,
            "statements_checked": result.statements_checked, "citations_checked": result.citations_checked,
        })
        if result.ok:
            s.guardrail_feedback = []
            await self._goto(S.SUBMITTING, Actor.GUARDRAIL,
                             f"{result.statements_checked} statements and {result.citations_checked} citations verified")
            return
        s.redrafts += 1
        s.guardrail_feedback = result.problems
        if s.redrafts > self.config.max_redrafts:
            await self._to_human("guardrail_failed", "Draft still fails checks: " + "; ".join(result.problems),
                                 resume_to=back, actor=Actor.GUARDRAIL)
            return
        await self._goto(back, Actor.GUARDRAIL, f"draft failed {len(result.problems)} check(s); agent redrafts")

    async def _submitting(self) -> None:
        s = self.s
        if s.submissions >= self.config.max_submissions:
            await self._to_human("too_many_submissions", f"{s.submissions} submissions already made",
                                 resume_to=S.AGENT_REVIEW, actor=Actor.SYSTEM)
            return
        assert s.draft is not None
        s.submissions += 1  # incremented before the call, so a retry reuses the same idempotency key
        request = SubmissionRequest(
            case_id=s.case_id, payer_id=s.order.payer_id,
            idempotency_key=f"{s.case_id}-sub{s.submissions}",
            order=s.order, clinical_justification=render_justification(s.draft),
            attachments=list(s.documents), sim_now=self.sim_now().isoformat(),
            responding_to_pend=s.responding_to_pend,
        )
        receipt = await self.ports.submit(request)
        if not receipt.accepted:
            await self._to_human("submission_rejected", receipt.rejected_reason, resume_to=S.AGENT_REVIEW,
                                 actor=Actor.PAYER)
            return
        s.tracking_id = receipt.tracking_id
        s.payer_decision = None
        await self._audit(Actor.PAYER, "submitted", f"accepted as {receipt.tracking_id}", {
            "idempotency_key": request.idempotency_key, "responding_to_pend": request.responding_to_pend,
            "justification": request.clinical_justification, "attachments": [d.doc_id for d in request.attachments],
        })
        await self._goto(S.AWAITING_DECISION, Actor.SYSTEM, f"submitted as {receipt.tracking_id}")

    async def _awaiting_decision(self) -> None:
        s = self.s
        interval = self.config.poll_initial_days
        while True:
            await self._sleep_days(min(interval, max(self.days_to_deadline(), 0.05)))
            await self._apply_updates()
            if s.state is not S.AWAITING_DECISION:
                return  # an order update moved the case
            decision = await self.ports.poll(
                PollRequest(payer_id=s.order.payer_id, tracking_id=s.tracking_id, sim_now=self.sim_now().isoformat()))
            if decision.is_final:
                break
            left = self.days_to_deadline()
            if left <= self.config.at_risk_days and not s.at_risk:
                await self._mark_at_risk(f"{decision.status} with {max(left, 0):.1f} days to the deadline")
            if left <= 0:
                await self._to_human(
                    "deadline_passed",
                    f"No decision yet and the authorization deadline ({s.auth_deadline}) has passed. "
                    "Reschedule the scan or call the insurer; never scan without authorization.",
                    resume_to=S.AWAITING_DECISION, actor=Actor.SYSTEM)
                return
            interval = min(interval * 1.5, self.config.poll_max_days)
            self.ports.checkpoint(s)

        s.payer_decision = decision
        await self._audit(Actor.PAYER, "decision", f"{decision.status} ({decision.reason_code}): {decision.reason_text}", {
            "status": decision.status, "reason_code": decision.reason_code, "criteria": decision.criteria,
            "missing_information": decision.missing_information,
            "unsupported_statements": decision.unsupported_statements,
            "auth_number": decision.auth_number, "validation_problems": decision.validation_problems,
        })
        if decision.validation_problems:
            await self._to_human("reviewer_inconsistent",
                                 "The insurer's answer failed our checks: " + "; ".join(decision.validation_problems),
                                 resume_to=S.AWAITING_DECISION, actor=Actor.PAYER)
            return
        if decision.status == "APPROVED":
            problems = self._check_approval(decision.auth_number, decision.valid_until)
            if problems:
                await self._to_human("reviewer_inconsistent", "; ".join(problems), resume_to=S.AWAITING_DECISION,
                                     actor=Actor.PAYER)
                return
            s.auth_number = decision.auth_number
            s.at_risk = False
            await self._goto(S.AUTHORIZED, Actor.PAYER,
                             f"approved: {decision.auth_number}, valid until {decision.valid_until}")
            return
        await self._goto(S.PAYER_RESPONSE_REVIEW, Actor.PAYER, f"{decision.status}: {decision.reason_text}")

    def _check_approval(self, auth_number: str, valid_until: str) -> list[str]:
        problems = []
        if not auth_number:
            problems.append("approved without an authorization number")
        appointment = parse_dt(self.s.order.appointment_at).date()
        if valid_until and parse_dt(valid_until).date() < appointment:
            problems.append(f"authorization expires {valid_until}, before the appointment {appointment}")
        return problems

    async def _needs_human(self) -> None:
        s = self.s
        task = s.pending_review
        if task is None:  # defensive: should never happen
            task = s.pending_review = ReviewTask(kind="system_error", reason="paused without a task",
                                                 allowed_actions=KIND_ACTIONS["system_error"],
                                                 resume_to=S.RECEIVED, opened_at=self.sim_now().isoformat())
        while True:
            wait_days = self.config.review_reminder_days
            if task.due_by:
                wait_days = min(wait_days, max(days_between(self.sim_now(), parse_dt(task.due_by).date()), 0.01))
            decision = await self.ports.wait_for_review(wait_days * self.config.day_seconds)
            if decision is not None:
                await self._apply_review(decision)
                return
            await self._apply_updates()
            if s.state is not S.NEEDS_HUMAN:
                return
            if not s.at_risk and self.days_to_deadline() <= self.config.at_risk_days:
                await self._mark_at_risk(f"waiting for a person ({task.kind})")
            if task.due_by and self.sim_now().date() > parse_dt(task.due_by).date() and task.kind in CLOSES_AS_DENIED_WHEN_DUE:
                s.pending_review = None
                await self._goto(S.DENIED, Actor.SYSTEM, f"nobody acted on '{task.kind}' before {task.due_by}")
                return
            task.reminders_sent += 1
            if task.reminders_sent > self.config.max_review_reminders:
                s.pending_review = None
                await self._goto(S.ESCALATED, Actor.SYSTEM,
                                 f"no reviewer response after {self.config.max_review_reminders} reminders")
                return
            await self._notify("review_reminder", f"Reminder {task.reminders_sent}: {task.reason}")
            self.ports.checkpoint(s)

    async def _apply_review(self, d: ReviewDecision) -> None:
        s = self.s
        task = s.pending_review
        s.pending_review = None
        await self._audit(Actor.HUMAN, "review", f"{d.reviewer}: {d.action.value}" + (f" ({d.note})" if d.note else ""), {
            "reviewer": d.reviewer, "action": d.action.value, "note": d.note,
            "addendum": d.addendum_text, "task": task.kind if task else "",
        })
        if d.note:
            s.reviewer_notes.append(f"{d.reviewer}: {d.note}")
        if d.addendum_text:
            n = sum(1 for doc in s.documents if doc.kind == "addendum") + 1
            s.documents.append(SourceDocument(doc_id=f"addendum-{n}", kind="addendum", text=d.addendum_text,
                                              author=d.reviewer))
        resume_to = task.resume_to if task else S.AGENT_REVIEW
        if d.action is A.RESUME:
            s.redrafts = 0
            if resume_to is S.RECEIVED:
                s.documents = [doc for doc in s.documents if doc.kind == "addendum"]
            await self._goto(resume_to, Actor.HUMAN, d.note or "resumed by reviewer")
        elif d.action is A.SUBMIT_ANYWAY:
            s.override_submit = True
            await self._goto(S.VERIFYING, Actor.HUMAN, d.note or "reviewer chose to submit")
        elif d.action is A.ESCALATE:
            await self._goto(S.ESCALATED, Actor.HUMAN, d.note or "escalated by reviewer")
        elif d.action is A.CLOSE_DENIED:
            await self._goto(S.DENIED, Actor.HUMAN, d.note or "closed as denied by reviewer")
        elif d.action is A.MARK_NOT_REQUIRED:
            await self._goto(S.NOT_REQUIRED, Actor.HUMAN, d.note or "reviewer: authorization not required")
        elif d.action is A.RECORD_MANUAL_AUTH:
            s.auth_number = d.auth_number
            await self._goto(S.AUTHORIZED, Actor.HUMAN, f"manual authorization {d.auth_number}")

    # ================================================================== inbound messages and reviews

    def on_feed_message(self, message: FeedMessage) -> str:
        """Signal handler body: record the message; it is applied at the next safe point.
        Duplicate deliveries of the same message are ignored (exactly-once effect)."""
        s = self.s
        if message.message_id in s.seen_message_ids:
            s.duplicates_ignored += 1
            return "duplicate message ignored"
        s.seen_message_ids.append(message.message_id)
        if message.order.order_id != s.order.order_id:
            return "ignored: different order"
        s.pending_updates.append(message)
        return "queued"

    def validate_review(self, d: ReviewDecision) -> None:
        """Update validator: reject bad reviews before they reach workflow history."""
        s = self.s
        if s.state is not S.NEEDS_HUMAN or s.pending_review is None:
            raise ValueError(f"case is not waiting for a person (state: {s.state.value})")
        if d.action not in s.pending_review.allowed_actions:
            allowed = ", ".join(a.value for a in s.pending_review.allowed_actions)
            raise ValueError(f"{d.action.value} is not allowed here; choose one of: {allowed}")
        if not d.reviewer.strip():
            raise ValueError("reviewer name is required")
        if d.action is A.RECORD_MANUAL_AUTH and not d.auth_number.strip():
            raise ValueError("record_manual_auth needs the authorization number")
        if d.action is A.SUBMIT_ANYWAY and (s.draft is None or not s.draft.justification):
            raise ValueError("there is no drafted justification to submit")

    async def _apply_updates(self) -> None:
        s = self.s
        while s.pending_updates:
            message = s.pending_updates.pop(0)
            changed = changed_fields(s.order, message.order)
            if not changed:
                await self._audit(Actor.SYSTEM, "duplicate", f"{message.message_id} repeats the order; ignored")
                continue
            old = s.order
            s.order = replace(message.order, payer_id=message.order.payer_id or old.payer_id)
            if set(changed) <= LOGISTICS_FIELDS:
                old_deadline = s.auth_deadline
                s.auth_deadline = _deadline_or_blank(s.order.appointment_at)
                await self._audit(Actor.SYSTEM, "order_updated",
                                  f"{message.message_id}: {', '.join(changed)} changed "
                                  f"({old.appointment_at} -> {s.order.appointment_at}); deadline "
                                  f"{old_deadline} -> {s.auth_deadline}", {"changed": changed})
                self.ports.publish(s)
                continue
            if s.state in PRE_SUBMISSION:
                await self._audit(Actor.SYSTEM, "order_updated", f"{message.message_id}: {', '.join(changed)} changed; "
                                  "re-running intake", {"changed": changed})
                s.draft, s.redrafts = None, 0
                s.documents = [d for d in s.documents if d.kind == "addendum"]
                s.auth_deadline = _deadline_or_blank(s.order.appointment_at)
                if s.state is not S.RECEIVED:
                    await self._goto(S.RECEIVED, Actor.SYSTEM, "order changed before submission")
            elif s.state not in TERMINAL and s.state is not S.NEEDS_HUMAN:
                await self._to_human("order_changed",
                                     f"Order changed after submission ({', '.join(changed)}); the request on file no "
                                     "longer matches the order.", resume_to=S.AGENT_REVIEW, actor=Actor.SYSTEM)

    # ================================================================== helpers

    async def _goto(self, target: AuthState, actor: Actor, reason: str) -> None:
        s = self.s
        check_transition(s.state, target)
        at = self.sim_now().isoformat()
        s.transitions.append(Transition(from_state=s.state, to_state=target, actor=actor, reason=reason, sim_at=at))
        previous, s.state = s.state, target
        self.ports.log(f"{s.case_id}: {previous.value} -> {target.value} [{actor.value}] {reason}")
        await self._audit(actor, "transition", f"{previous.value} -> {target.value}: {reason}",
                          {"from": previous.value, "to": target.value})
        if target in TERMINAL:
            s.outcome_reason = reason
            s.at_risk = False
            await self._notify("outcome", f"{target.value}: {reason}")
        self.ports.publish(s)

    async def _to_human(self, kind: str, reason: str, resume_to: AuthState, actor: Actor = Actor.AGENT,
                        due_by: str = "") -> None:
        s = self.s
        s.pending_review = ReviewTask(kind=kind, reason=reason, allowed_actions=list(KIND_ACTIONS[kind]),
                                      resume_to=resume_to, opened_at=self.sim_now().isoformat(), due_by=due_by)
        await self._goto(S.NEEDS_HUMAN, actor, f"[{kind}] {reason}")
        await self._notify("review_needed", f"[{kind}] {reason}")

    async def _mark_at_risk(self, why: str) -> None:
        self.s.at_risk = True
        await self._audit(Actor.SYSTEM, "at_risk", f"appointment at risk: {why}")
        await self._notify("at_risk", f"Appointment {self.s.order.appointment_at} at risk: {why}")
        self.ports.publish(self.s)

    async def _force_escalate(self, reason: str) -> None:
        s = self.s
        s.transitions.append(Transition(s.state, S.ESCALATED, Actor.SYSTEM, reason, self.sim_now().isoformat()))
        s.state, s.outcome_reason, s.pending_review = S.ESCALATED, reason, None
        await self._audit(Actor.SYSTEM, "forced_escalation", reason)
        self.ports.publish(s)

    async def _audit(self, actor: Actor, kind: str, summary: str, data: Optional[dict] = None) -> None:
        s = self.s
        s.audit_seq += 1
        await self.ports.audit(AuditEvent(event_id=f"{s.case_id}:{s.audit_seq}", case_id=s.case_id,
                                          sim_at=self.sim_now().isoformat(), actor=actor, kind=kind,
                                          summary=summary, data=data or {}))

    async def _notify(self, kind: str, message: str) -> None:
        await self.ports.notify(Notification(case_id=self.s.case_id, sim_at=self.sim_now().isoformat(),
                                             kind=kind, message=message))

    def status(self) -> CaseStatus:
        s = self.s
        draft = s.draft
        return CaseStatus(
            case_id=s.case_id, order_id=s.order.order_id, patient_ref=s.order.patient_ref, cpt_code=s.order.cpt_code,
            procedure=s.order.procedure_description, state=s.state, terminal=s.state in TERMINAL, at_risk=s.at_risk,
            appointment_at=s.order.appointment_at, auth_deadline=s.auth_deadline,
            sim_now=self.sim_now().isoformat() if s.real_anchor else "",
            days_to_deadline=round(self.days_to_deadline(), 2) if s.real_anchor else 0.0,
            tracking_id=s.tracking_id, auth_number=s.auth_number, submissions=s.submissions, agent_runs=s.agent_runs,
            pending_review=s.pending_review, last_route=draft.route.value if draft else "",
            last_summary=draft.summary if draft else s.last_agent_reason, outcome_reason=s.outcome_reason,
            transitions=s.transitions[-30:],
        )


def _deadline_or_blank(appointment_at: str) -> str:
    try:
        return auth_deadline(appointment_at).isoformat()
    except (ValueError, TypeError):
        return ""


def render_justification(a: Assessment) -> str:
    """The text sent to the insurer: each statement followed by the exact words it rests on."""
    lines = [a.summary.strip(), ""] if a.summary else []
    for st in a.justification:
        cites = "; ".join(f'{c.source_id}: "{c.quote}"' for c in st.citations)
        lines.append(f"- {st.statement} [{cites}]")
    return "\n".join(lines).strip()
