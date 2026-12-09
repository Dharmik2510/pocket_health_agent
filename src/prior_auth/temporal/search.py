"""Custom search attributes: what makes "which appointments are at risk?" a single query.

    temporal workflow list --query "AtRisk = true AND ExecutionStatus = 'Running'"
    temporal workflow list --query "AuthState = 'needs_human'"

They must be registered on the namespace first (`make temporal` does it for the dev server,
`prior-auth setup` does it for any server). Workflows only write them when told they exist,
so an unregistered namespace never breaks a workflow.
"""

from temporalio.common import SearchAttributeKey

AUTH_STATE = SearchAttributeKey.for_keyword("AuthState")
AT_RISK = SearchAttributeKey.for_bool("AtRisk")
ORDER_ID = SearchAttributeKey.for_keyword("OrderId")
PAYER_ID = SearchAttributeKey.for_keyword("PayerId")
AUTH_DEADLINE = SearchAttributeKey.for_keyword("AuthDeadline")

ALL = {
    "AuthState": "Keyword",
    "AtRisk": "Bool",
    "OrderId": "Keyword",
    "PayerId": "Keyword",
    "AuthDeadline": "Keyword",
}
