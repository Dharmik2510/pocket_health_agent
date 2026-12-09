"""Offline stand-in for judgment on Northlake's criteria.

USED ONLY WHEN NO MODEL IS AVAILABLE (offline mode, tests, or after the shared key expires).
It plays two roles so the whole system can run end to end without network access:

* the agent's brain (agent/offline.py), and
* Northlake's reviewer (payers/reviewer.py, offline).

It is deliberately simple pattern matching over the clinical note, written from Northlake's
guide. The real system uses the LLM agent; this keeps demos and tests deterministic.
Every quote it produces is copied from the documents, so it passes the same guardrails.
"""

import re
from datetime import date
from typing import Optional

from prior_auth.domain.models import (
    AgentMode,
    Assessment,
    Citation,
    CriterionAssessment,
    JustificationStatement,
    Order,
    PayerDecision,
    Route,
    SourceDocument,
)
from prior_auth.textutil import sentences

NEGATION = re.compile(r"\b(no|not|without|denies|normal)\b", re.I)

GROUPS = {
    "spine": {"72141", "72148"},
    "brain": {"70551", "70553"},
    "joint": {"73221", "73721"},
    "pet": {"78815"},
    "lung": {"71271"},
}


def _group(cpt: str) -> str:
    for name, codes in GROUPS.items():
        if cpt in codes:
            return name
    return ""


class _Docs:
    """Sentence index over all documents, so every quote is real text with its source."""

    def __init__(self, documents: list[SourceDocument]) -> None:
        self.items = [(d.doc_id, s) for d in documents for s in sentences(d.text)]

    def find(self, pattern: str, positive: bool = True) -> Optional[Citation]:
        rx = re.compile(pattern, re.I)
        for doc_id, sentence in self.items:
            for clause in re.split(r",|;", sentence):
                if rx.search(clause):
                    negated = bool(NEGATION.search(clause[: rx.search(clause).start()] or "")) or bool(
                        re.match(r"\s*(no|not)\b", clause, re.I)
                    )
                    if negated != positive:
                        return Citation(source_id=doc_id, quote=sentence)
        return None

    def match(self, pattern: str) -> Optional[tuple[Citation, re.Match]]:
        rx = re.compile(pattern, re.I)
        for doc_id, sentence in self.items:
            m = rx.search(sentence)
            if m:
                return Citation(source_id=doc_id, quote=sentence), m
        return None


def _crit(text: str, cite: Optional[Citation], met: Optional[bool], note: str = "") -> CriterionAssessment:
    status = "unknown" if met is None else ("met" if met else "not_met")
    return CriterionAssessment(criterion=text, status=status, evidence=[cite] if cite else [], note=note)


def _justify(criteria: list[CriterionAssessment]) -> list[JustificationStatement]:
    """One factual statement per cited criterion, met or not: the insurer gets the record as it is."""
    out = []
    for c in criteria:
        if c.evidence:
            out.append(JustificationStatement(statement=f"The record documents: {c.evidence[0].quote}", citations=c.evidence))
    return out


def assess(
    order: Order,
    documents: list[SourceDocument],
    today: date,
    mode: AgentMode = AgentMode.INITIAL_REVIEW,
    payer_response: Optional[PayerDecision] = None,
) -> Assessment:
    initial = _initial(order, documents, today)
    if mode is AgentMode.INITIAL_REVIEW or payer_response is None:
        return initial
    return _react(initial, payer_response)


def _initial(order: Order, documents: list[SourceDocument], today: date) -> Assessment:
    docs = _Docs(documents)
    group = _group(order.cpt_code)
    concerns: list[str] = []
    missing: list[str] = []

    if group == "spine":
        weeks = docs.match(r"(physiotherapy|physical therapy|naproxen|ibuprofen|medication)[^.]*?(\d+)\s*weeks")
        dated = weeks is not None and re.search(r"\d{4}-\d{2}-\d{2}", weeks[0].quote) is not None
        conservative = weeks is not None and int(weeks[1].group(2)) >= 6 and dated
        persist = docs.find(r"(symptoms unchanged|not improving|persist|no improvement)", positive=True) or docs.match(
            r"(symptoms unchanged|not improving)"
        )
        persist_cite = persist[0] if isinstance(persist, tuple) else persist
        red_flag = docs.find(r"(progressive weakness|bowel|bladder|history of cancer|infection|trauma)")
        absent = docs.find(r"(bowel|bladder|history of cancer)", positive=False)
        criteria = [
            _crit("At least 6 weeks of documented conservative treatment in the last 6 months, with dates",
                  weeks[0] if weeks else None, conservative),
            _crit("Symptoms persist despite treatment", persist_cite, persist_cite is not None),
            _crit("A red flag (progressive weakness, bowel or bladder loss, cancer, infection, trauma)",
                  red_flag or absent, red_flag is not None),
        ]
        ok = (conservative and persist_cite is not None) or red_flag is not None
        route = Route.READY_TO_SUBMIT if ok else Route.MISSING_EVIDENCE
        if not ok:
            missing.append("Dated conservative treatment of at least 6 weeks, or a documented red flag")

    elif group == "brain":
        positive = docs.find(
            r"(neurological deficit|new seizure|demyelinat|tumou?r under|sudden severe|worse lying down|"
            r"changing pattern|pattern has changed)"
        )
        against = [c for c in (
            docs.find(r"pattern has not changed|has not changed", positive=True) or docs.match(r"Pattern has not changed"),
            docs.match(r"Normal neurological examination"),
            docs.match(r"Assessment:[^.]*headache"),
        ) if c]
        cites = [c[0] if isinstance(c, tuple) else c for c in against]
        criteria = [
            _crit("New deficit, new seizure, demyelinating disease, known tumour, or headache with a red flag",
                  positive or (cites[0] if cites else None), positive is not None),
        ]
        route = Route.READY_TO_SUBMIT if positive else Route.CRITERIA_NOT_MET
        if not positive:
            concerns.append("Headache alone does not qualify, and the note documents no red flag or deficit.")
            extra = [CriterionAssessment(criterion="Supporting detail", status="not_met", evidence=cites[1:])] if len(cites) > 1 else []
            criteria += extra

    elif group == "joint":
        xray = docs.match(r"x-?ray[^.]*?(\d{4}-\d{2}-\d{2})")
        recent = False
        if xray:
            recent = (today - date.fromisoformat(xray[1].group(1))).days <= 60
        weeks = docs.match(r"(physiotherapy|physical therapy)[^.]*?(\d+)\s*weeks")
        conservative = weeks is not None and int(weeks[1].group(2)) >= 4
        criteria = [
            _crit("X-ray of the joint in the last 60 days", xray[0] if xray else None, recent),
            _crit("At least 4 weeks of conservative treatment", weeks[0] if weeks else None, conservative),
        ]
        ok = recent and conservative
        route = Route.READY_TO_SUBMIT if ok else Route.MISSING_EVIDENCE
        if not ok:
            missing.append("Recent joint X-ray (date and result) and at least 4 weeks of conservative treatment")

    elif group == "lung":
        age = docs.match(r"\b(\d{2}) years\b")
        age_ok = age is not None and 50 <= int(age[1].group(1)) <= 80
        packs = docs.match(r"(\d+)\s*pack[- ]?years?")
        packs_ok = packs is not None and int(packs[1].group(1)) >= 20
        quit_ = docs.match(r"quit (?:in )?(\d{4})")
        current = docs.find(r"currently smok|current smoker")
        quit_ok = current is not None or (quit_ is not None and today.year - int(quit_[1].group(1)) <= 15)
        no_symptoms = docs.match(r"No cough")
        discussion = docs.match(r"(talked about|discussed|discussion)[^.]*screening")
        vague = docs.match(r"pack a day")
        criteria = [
            _crit("Age 50 to 80", age[0] if age else None, age_ok),
            _crit("At least 20 pack-years of smoking, stated as a number",
                  packs[0] if packs else (vague[0] if vague else None), True if packs_ok else None,
                  "" if packs_ok else "The note describes smoking but gives no pack-year number."),
            _crit("Currently smoking or quit within the last 15 years",
                  current or (quit_[0] if quit_ else None), quit_ok),
            _crit("No symptoms of lung cancer", no_symptoms[0] if no_symptoms else None, no_symptoms is not None),
            _crit("Documented screening discussion", discussion[0] if discussion else None, discussion is not None),
        ]
        ok = all(c.status == "met" for c in criteria)
        if ok:
            route = Route.READY_TO_SUBMIT
        elif not packs_ok and all(c.status == "met" for c in criteria if "pack-years" not in c.criterion):
            route = Route.MISSING_EVIDENCE
            missing.append("Smoking history as a number of pack-years (at least 20)")
        else:
            route = Route.CRITERIA_NOT_MET

    elif group == "pet":
        pathology = docs.match(r"pathology report|biopsy[^.]*confirm")
        criteria = [_crit("Biopsy-confirmed cancer with the pathology report attached",
                          pathology[0] if pathology else None, pathology is not None)]
        route = Route.READY_TO_SUBMIT if pathology else Route.MISSING_EVIDENCE
        if not pathology:
            missing.append("Pathology report confirming the cancer diagnosis")

    else:
        return Assessment(route=Route.NEEDS_HUMAN, summary=f"No criteria known for CPT {order.cpt_code}.",
                          confidence=0.3)

    met = sum(1 for c in criteria if c.status == "met")
    summary = f"{order.procedure_description}: {met} of {len(criteria)} criteria met; route {route.value}."
    return Assessment(
        route=route,
        summary=summary,
        criteria=criteria,
        justification=_justify(criteria),
        missing_information=missing,
        concerns=concerns,
        confidence=0.85 if route is Route.READY_TO_SUBMIT else 0.8,
        recommended_next_step={
            Route.READY_TO_SUBMIT: "Submit to the insurer.",
            Route.MISSING_EVIDENCE: "Ask the ordering provider's office for the missing items.",
            Route.CRITERIA_NOT_MET: "Do not submit; discuss with the ordering provider.",
        }.get(route, "Ask a person."),
    )


def _react(initial: Assessment, response: PayerDecision) -> Assessment:
    """Choose the next step after a pend or a denial."""
    if response.status == "PENDED":
        if initial.route is Route.READY_TO_SUBMIT:
            initial.route = Route.RESUBMIT_WITH_INFO
            initial.summary = "The requested information is now in the record; resubmit with it attached."
            initial.recommended_next_step = "Resubmit, responding to the pend."
        else:
            initial.route = Route.MISSING_EVIDENCE
            initial.summary = "The insurer asked for information the record does not contain."
            initial.missing_information = response.missing_information or initial.missing_information
            initial.recommended_next_step = "Get the missing items from the provider's office before the pend clock runs out."
        return initial
    # Denied
    if initial.route is Route.READY_TO_SUBMIT:
        initial.route = Route.REQUEST_PEER_TO_PEER
        initial.summary = "The record meets the criteria; the denial looks contestable."
        initial.recommended_next_step = "Ask the ordering physician to request a peer-to-peer call."
    else:
        initial.route = Route.ACCEPT_DENIAL
        initial.summary = "The denial matches the record; there are no grounds to contest it."
        initial.recommended_next_step = "Tell the ordering provider and the patient; offer alternatives."
    return initial
