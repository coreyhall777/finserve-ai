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
            name="payment_mcp",
            url_env="PAYMENT_MCP_URL",
            description=(
                "Read this customer's actual loan debits: amounts, dates, status and "
                "failure reasons for a period. Use when the customer wants you to look up "
                "their payments, including failed ones. Cannot explain how payments or "
                "mandates work and cannot file disputes. " + DISCOVERY_RULE
            ),
            operations=frozenset({"list_payments", "get_payment"}),
            timeout_s=3.0,
        ),
    ]
}


PROFILES: dict[str, dict[str, frozenset[str]]] = {
    # Customer A: loan servicing.
    "loan_full": {
        "payment_mcp": frozenset({"list_payments", "get_payment"}),
    },
    # Restricted profile used to prove that an absent capability is never reached.
    "policy_only": {},
}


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
