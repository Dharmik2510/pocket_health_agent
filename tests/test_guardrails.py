"""The citation verifier: nothing invented reaches the insurer."""

from prior_auth.agent.guardrails import verify
from prior_auth.domain.models import (
    Assessment,
    Citation,
    CriterionAssessment,
    JustificationStatement,
    Route,
    SourceDocument,
)

NOTE = SourceDocument(doc_id="note.md", kind="clinical_note", text=(
    "Treatment to date: Physiotherapy twice weekly from 2026-09-21 to 2026-11-16 (8 weeks, 15 sessions attended).\n"
    "Naproxen 500 mg twice daily since 2026-09-14. Home exercise program. Symptoms unchanged."))


def _assessment(statement: str, quote: str, source: str = "note.md") -> Assessment:
    return Assessment(route=Route.READY_TO_SUBMIT, summary="s", confidence=0.9,
                      justification=[JustificationStatement(statement, [Citation(source, quote)])])


def test_verbatim_quote_across_a_line_wrap_passes():
    quote = "(8 weeks, 15 sessions attended). Naproxen 500 mg twice daily"
    assert verify(_assessment("8 weeks of physiotherapy, then naproxen 500 mg.", quote), [NOTE]).ok


def test_invented_quote_fails():
    r = verify(_assessment("Patient had 12 weeks of therapy.", "12 weeks of supervised therapy"), [NOTE])
    assert not r.ok and any("not found" in p for p in r.problems)


def test_number_not_in_quote_fails():
    r = verify(_assessment("Patient completed 12 weeks of physiotherapy.", "Physiotherapy twice weekly"), [NOTE])
    assert not r.ok and any("numbers not in its quotes" in p for p in r.problems)


def test_numbers_from_the_criterion_text_are_allowed():
    a = _assessment("More than the 6 weeks required: 8 weeks documented.", "(8 weeks, 15 sessions attended)")
    a.criteria = [CriterionAssessment("At least 6 weeks of conservative treatment", "met",
                                      [Citation("note.md", "(8 weeks, 15 sessions attended)")])]
    assert verify(a, [NOTE]).ok


def test_unknown_document_fails():
    assert not verify(_assessment("Symptoms unchanged.", "Symptoms unchanged", source="other.md"), [NOTE]).ok


def test_met_criterion_needs_evidence():
    a = _assessment("Symptoms unchanged.", "Symptoms unchanged")
    a.criteria = [CriterionAssessment("Symptoms persist", "met", [])]
    r = verify(a, [NOTE])
    assert not r.ok and any("without valid evidence" in p for p in r.problems)


def test_submission_needs_a_justification():
    a = Assessment(route=Route.READY_TO_SUBMIT, summary="s", confidence=0.9)
    assert not verify(a, [NOTE]).ok
