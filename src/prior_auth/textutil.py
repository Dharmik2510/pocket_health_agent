"""Small text helpers shared by the guardrails and the offline heuristics."""

import re

_QUOTES = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "–": "-", "—": "-"})
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")


def normalize(text: str) -> str:
    """Lowercase, unify quotes/dashes, collapse whitespace. Used for verbatim-quote checks,
    so line wraps in the note never make a genuine quote fail."""
    text = text.translate(_QUOTES).lower()
    return re.sub(r"\s+", " ", text).strip()


def collapse(text: str) -> str:
    """Collapse whitespace but keep case: what the offline heuristics quote from."""
    return re.sub(r"\s+", " ", text.translate(_QUOTES)).strip()


def numbers(text: str) -> set[str]:
    return set(_NUMBER_RE.findall(text))


def sentences(text: str) -> list[str]:
    """Split a note into sentence-ish pieces (good enough for quoting)."""
    flat = collapse(text)
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z>#-])|\s+-\s+(?=[A-Z][a-z]+:)", flat)
    return [p.strip() for p in parts if len(p.strip()) >= 4]
