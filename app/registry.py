"""Router definitions and profile permissions.

Python controls access: a profile grants routers and, within each router, operations.
The model only ever sees the routers granted to the authenticated profile. Mentioning a
router in system.md does not register it or grant access.

Description template (MCP-Selection-Guide §2): what the router uniquely returns, the
inputs it requires, its nearest competing router, and the discovery rule.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

DISCOVERY_RULE = "First use list_tools, then call_tool with a discovered operation."


class UnknownProfile(ValueError):
    pass


@dataclass(frozen=True)
class RouterSpec:
    name: str
    url_env: str
    description: str
    operations: frozenset[str]
    writes: frozenset[str] = field(default_factory=frozenset)
    timeout_s: float = 3.0
    capability: str = ""

    @property
    def url(self) -> str:
        url = os.environ.get(self.url_env)
        if not url:
            raise RuntimeError(f"{self.url_env} is not configured")
        return url

    def is_write(self, operation: str) -> bool:
        return operation in self.writes


@dataclass(frozen=True)
class Grant:
    """A router plus the operations one profile may use on it."""

    spec: RouterSpec
    operations: frozenset[str]

    @property
    def name(self) -> str:
        return self.spec.name


ROUTERS: dict[str, RouterSpec] = {
    spec.name: spec
    for spec in [
        RouterSpec(
            name="crm_mcp",
            capability="the customer profile and product list",
            url_env="CRM_MCP_URL",
            description=(
                "Read the signed-in customer's verified profile and the list of products they "
                "hold, with product references and masked labels. Use to identify which loan or "
                "card the customer means. Cannot report balances, loan terms or payments (use "
                "loan_mcp, card_mcp or payment_mcp). " + DISCOVERY_RULE
            ),
            operations=frozenset({"get_profile", "list_products"}),
            timeout_s=2.0,
        ),
        RouterSpec(
            name="loan_mcp",
            capability="loan balances, EMIs, quotes and simulations",
            url_env="LOAN_MCP_URL",
            description=(
                "Read this customer's loan terms and calculate loan figures: outstanding "
                "principal, rate, EMI, next due date, why a scheduled EMI changed, part-"
                "prepayment simulations, and foreclosure quotes that say whether this customer "
                "is eligible to foreclose and whether a charge applies. Use for any "
                "customer-specific loan figure, eligibility or what-if calculation. Needs a loan reference "
                "and, for simulations, an amount. Does not list actual debits (use payment_mcp) "
                "and quotes never make a payment. " + DISCOVERY_RULE
            ),
            operations=frozenset({"get_loan", "compare_emi", "simulate_prepayment",
                                  "get_foreclosure_quote"}),
            timeout_s=3.0,
        ),
        RouterSpec(
            name="policy_mcp",
            capability="product policies and how-to instructions",
            url_env="POLICY_MCP_URL",
            description=(
                "Search the product policies in effect: terms, fees, eligibility rules, and "
                "instructions customers can follow themselves. Use when the customer asks how "
                "something works, what a rule says or how to do something on their own, for "
                "example 'how do I check a failed payment'. Has no personal account data and "
                "cannot say whether a rule applies to this customer's own loan or calculate "
                "their figures; loan_mcp applies the policy to their loan. " + DISCOVERY_RULE
            ),
            operations=frozenset({"search_policy", "get_terms"}),
            timeout_s=2.5,
        ),
        RouterSpec(
            name="payment_mcp",
            capability="payment records and failed debits",
            url_env="PAYMENT_MCP_URL",
            description=(
                "Read this customer's actual loan debits: amounts, dates, status and failure "
                "reasons for a period. Use when the customer wants you to look up their "
                "payments, including failed ones. Cannot explain how payments or mandates work "
                "(use policy_mcp) and cannot file disputes (use service_mcp). " + DISCOVERY_RULE
            ),
            operations=frozenset({"list_payments", "get_payment"}),
            timeout_s=3.0,
        ),
        RouterSpec(
            name="service_mcp",
            capability="disputes and service requests",
            url_env="SERVICE_MCP_URL",
            description=(
                "Raise and track service requests for any product: prepare a dispute for a loan "
                "payment or card transaction, file it after the customer confirms, check request "
                "status, and escalate an open request to a senior case handler. Needs a payment "
                "or transaction reference from a lookup to raise a dispute, and a request "
                "reference to check or escalate one. Filing requires the customer's recorded "
                "confirmation. Does not look up payments or transactions itself (use payment_mcp "
                "or card_mcp first). " + DISCOVERY_RULE
            ),
            operations=frozenset({"prepare_dispute", "submit_dispute", "get_request",
                                  "escalate_request"}),
            writes=frozenset({"prepare_dispute", "submit_dispute", "escalate_request"}),
            timeout_s=4.0,
        ),
        RouterSpec(
            name="card_mcp",
            capability="credit card balances and transactions",
            url_env="CARD_MCP_URL",
            description=(
                "Read this customer's credit card balance, limit, due date and posted card "
                "transactions with their references. Use for card questions and to find a card "
                "transaction to dispute. Does not cover loan debits (use payment_mcp); disputes "
                "are filed through service_mcp. " + DISCOVERY_RULE
            ),
            operations=frozenset({"get_card", "list_transactions"}),
            timeout_s=3.0,
        ),
    ]
}

_LOAN_SERVICING: dict[str, frozenset[str]] = {
    "crm_mcp": ROUTERS["crm_mcp"].operations,
    "loan_mcp": ROUTERS["loan_mcp"].operations,
    "policy_mcp": ROUTERS["policy_mcp"].operations,
    "payment_mcp": ROUTERS["payment_mcp"].operations,
    "service_mcp": ROUTERS["service_mcp"].operations,
}

PROFILES: dict[str, dict[str, frozenset[str]]] = {
    # Customer A: loan servicing.
    "loan_full": dict(_LOAN_SERVICING),
    # Customer B: loan servicing plus the card product (second workflow, same platform).
    "loan_cards": {**_LOAN_SERVICING, "card_mcp": ROUTERS["card_mcp"].operations},
    # Restricted: product policy only. Proves an absent capability is never reached.
    "policy_only": {"policy_mcp": ROUTERS["policy_mcp"].operations},
    # Read-only servicing: every lookup, no dispute writes. Operation-level restriction.
    "read_only": {**_LOAN_SERVICING, "service_mcp": frozenset({"get_request"})},
}


def unavailable_capabilities(profile: str) -> list[str]:
    """Plain-language capabilities this profile lacks, stated so the model can say so."""
    granted = PROFILES[profile]
    missing = [spec.capability for name, spec in ROUTERS.items() if name not in granted]
    for name, ops in granted.items():
        absent = ROUTERS[name].operations - ops
        if name == "service_mcp":
            if {"prepare_dispute", "submit_dispute"} <= absent:
                missing.append("raising disputes")
            if "escalate_request" in absent:
                missing.append("escalating requests")
    return missing


def allowed_grants(profile: str) -> list[Grant]:
    """Resolve the routers and operations a profile may use. Unknown profiles are rejected."""
    if profile not in PROFILES:
        raise UnknownProfile(profile)
    grants: list[Grant] = []
    for router_name, operations in PROFILES[profile].items():
        spec = ROUTERS[router_name]
        unknown = operations - spec.operations
        if unknown:
            raise ValueError(f"profile {profile} grants unknown operations {sorted(unknown)}")
        grants.append(Grant(spec=spec, operations=operations))
    return grants
