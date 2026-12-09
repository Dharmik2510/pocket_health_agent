"""The prior-authorization lifecycle as an explicit state machine.

The engine may only move a case along an edge listed in ``ALLOWED``. Anything else is a
bug, and ``check_transition`` raises loudly instead of letting a case drift into a state
nobody designed. Every non-terminal state can reach NEEDS_HUMAN, so a case can always be
handed to a person rather than getting stuck.

    received -> checking_coverage -> checking_auth_rules -> agent_review -> verifying
             -> submitting -> awaiting_decision -> authorized
                                                -> payer_response_review -> verifying (resubmit)
                                                                         -> denied
    any non-terminal state -> needs_human -> (resume to the right step) | escalated | denied | ...
"""

from prior_auth.domain.models import AuthState as S

TERMINAL: frozenset[S] = frozenset({S.AUTHORIZED, S.NOT_REQUIRED, S.DENIED, S.ESCALATED})

ALLOWED: dict[S, frozenset[S]] = {
    S.RECEIVED: frozenset({S.CHECKING_COVERAGE}),
    S.CHECKING_COVERAGE: frozenset({S.CHECKING_AUTH_RULES}),
    S.CHECKING_AUTH_RULES: frozenset({S.NOT_REQUIRED, S.AGENT_REVIEW}),
    S.AGENT_REVIEW: frozenset({S.VERIFYING, S.NOT_REQUIRED}),
    S.VERIFYING: frozenset({S.SUBMITTING, S.AGENT_REVIEW, S.PAYER_RESPONSE_REVIEW}),
    S.SUBMITTING: frozenset({S.AWAITING_DECISION}),
    S.AWAITING_DECISION: frozenset({S.AUTHORIZED, S.PAYER_RESPONSE_REVIEW}),
    S.PAYER_RESPONSE_REVIEW: frozenset({S.VERIFYING, S.DENIED}),
    # A person can send the case back to any working step, or end it.
    S.NEEDS_HUMAN: frozenset(
        {
            S.RECEIVED,
            S.CHECKING_COVERAGE,
            S.AGENT_REVIEW,
            S.VERIFYING,
            S.AWAITING_DECISION,
            S.PAYER_RESPONSE_REVIEW,
            S.AUTHORIZED,
            S.NOT_REQUIRED,
            S.DENIED,
            S.ESCALATED,
        }
    ),
}

# Every working state may pause for a person; amendments may restart intake before submission.
for _state in list(ALLOWED):
    if _state is not S.NEEDS_HUMAN:
        ALLOWED[_state] = ALLOWED[_state] | {S.NEEDS_HUMAN}
for _state in (S.CHECKING_COVERAGE, S.CHECKING_AUTH_RULES, S.AGENT_REVIEW, S.VERIFYING):
    ALLOWED[_state] = ALLOWED[_state] | {S.RECEIVED}

# States before anything has been sent to the insurer (an amended order can restart here).
PRE_SUBMISSION: frozenset[S] = frozenset(
    {S.RECEIVED, S.CHECKING_COVERAGE, S.CHECKING_AUTH_RULES, S.AGENT_REVIEW, S.VERIFYING}
)


class IllegalTransition(RuntimeError):
    """Raised when code tries to move a case along an edge that does not exist."""


def check_transition(current: S, target: S) -> None:
    if current in TERMINAL:
        raise IllegalTransition(f"case is already terminal ({current.value})")
    if target not in ALLOWED.get(current, frozenset()):
        raise IllegalTransition(f"{current.value} -> {target.value} is not an allowed transition")
