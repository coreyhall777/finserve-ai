"""Policy knowledge adapter: effective product terms and how-to instructions."""

from __future__ import annotations

from typing import Annotated, Literal

from fastmcp import FastMCP
from pydantic import Field

from servers.common import backend, envelope, run

server = FastMCP("Policy")


@server.tool
async def search_policy(
    query: Annotated[str, Field(description="What the customer wants to know, in plain words.",
                                min_length=2, max_length=300)],
    product_type: Annotated[Literal["personal_loan", "credit_card"] | None,
                            Field(description="Restrict to one product type.")] = None,
    rate_type: Annotated[Literal["floating", "fixed"] | None,
                         Field(description="Restrict to clauses for one loan rate type.")] = None,
) -> dict:
    """Search the policies in effect today: product terms, fees, eligibility rules and
    step-by-step instructions customers can follow themselves. Returns matching clauses with
    policy id, version, section and effective dates. Contains no personal account data."""
    body = await backend("GET", "/policies/search",
                         params={"q": query, "product_type": product_type, "rate_type": rate_type})
    return envelope(body["clauses"], body.get("evidence"))


@server.tool
async def get_terms(
    policy_id: Annotated[str, Field(description="Policy id from search_policy, e.g. POL-PREPAY.")],
    version: Annotated[int | None, Field(description="Specific version; omit for the one in effect.", ge=1)] = None,
) -> dict:
    """Get the full text and rule parameters of one policy clause, by default the version in
    effect today."""
    body = await backend("GET", f"/policies/{policy_id}", params={"version": version})
    return envelope(body["policy"], body.get("evidence"), empty=False)


if __name__ == "__main__":
    run(server, "POLICY_MCP_PORT", 8103)
