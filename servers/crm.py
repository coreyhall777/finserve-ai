"""Customer CRM adapter: verified profile and linked products."""

from __future__ import annotations

from fastmcp import FastMCP

from servers.common import backend, envelope, run

server = FastMCP("CRM")


@server.tool
async def get_profile() -> dict:
    """Get the signed-in customer's verified profile: name, masked contact details, city,
    customer-since date, KYC status and preferred language. Contains no balances."""
    body = await backend("GET", "/crm/profile")
    return envelope(body["profile"], body.get("evidence"), empty=False)


@server.tool
async def list_products() -> dict:
    """List the customer's products (loans and cards) with their references, masked labels
    and status. Use the references with other systems; this returns no balances."""
    body = await backend("GET", "/crm/products")
    return envelope(body["products"], body.get("evidence"))


if __name__ == "__main__":
    run(server, "CRM_MCP_PORT", 8101)
