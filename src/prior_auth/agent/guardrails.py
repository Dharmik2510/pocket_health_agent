"""Deterministic checks on the agent's output. Nothing reaches the insurer without passing.

This is the "checker" in a maker-checker pattern: the agent makes the case, code checks it.

1. Every justification statement cites at least one document.
2. Every citation names a real document and its quote appears word for word in it
   (after whitespace/case normalisation, so line wraps don't matter).
3. Every number in a statement appears in its quotes or in a criterion's text
   ("8 weeks" must come from the note, not from the model's imagination).
4. Every criterion marked "met" has at least one valid citation.
5. A submission has a non-empty justification.
"""

from prior_auth.domain.models import Assessment, Citation, Route, SourceDocument, VerificationResult
from prior_auth.textutil import normalize, numbers

MIN_QUOTE_CHARS = 8
SUBMITTABLE = {Route.READY_TO_SUBMIT, Route.RESUBMIT_WITH_INFO, Route.CRITERIA_NOT_MET}


def _check_citation(c: Citation, docs: dict[str, str]) -> str | None:
    text = docs.get(c.source_id)
    if text is None:
        return f"cites unknown document {c.source_id!r}"
    quote = normalize(c.quote).strip(" .\"'")
    if len(quote) < MIN_QUOTE_CHARS:
        return f"quote too short to verify: {c.quote!r}"
    if quote not in text:
        return f"quote not found in {c.source_id}: {c.quote[:80]!r}"
    return None


def verify(assessment: Assessment, documents: list[SourceDocument]) -> VerificationResult:
    docs = {d.doc_id: normalize(d.text) for d in documents}
    problems: list[str] = []
    statements = citations = 0
    criteria_numbers = set().union(*(numbers(c.criterion) for c in assessment.criteria)) if assessment.criteria else set()

    if assessment.route in SUBMITTABLE and not assessment.justification:
        problems.append("no clinical justification to send")

    for i, st in enumerate(assessment.justification, start=1):
        statements += 1
        if not st.citations:
            problems.append(f"statement {i} has no citation: {st.statement[:80]!r}")
            continue
        quote_numbers: set[str] = set()
        for c in st.citations:
            citations += 1
            err = _check_citation(c, docs)
            if err:
                problems.append(f"statement {i} {err}")
            else:
                quote_numbers |= numbers(c.quote)
        stray = numbers(st.statement) - quote_numbers - criteria_numbers
        if stray:
            problems.append(f"statement {i} states numbers not in its quotes: {sorted(stray)}")

    for crit in assessment.criteria:
        if crit.status != "met":
            continue
        valid = [c for c in crit.evidence if _check_citation(c, docs) is None]
        citations += len(crit.evidence)
        if not valid:
            problems.append(f"criterion marked met without valid evidence: {crit.criterion[:80]!r}")

    return VerificationResult(ok=not problems, problems=problems, statements_checked=statements,
                              citations_checked=citations)
