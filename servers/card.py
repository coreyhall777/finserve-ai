"""Card system adapter: card balance and posted transactions."""

from __future__ import annotations

from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from servers.common import backend, envelope, run

server = FastMCP("Cards")


@server.tool
async def get_card(
    product_id: Annotated[str | None, Field(description="Card reference. Omit for all cards.")] = None,
) -> dict:
    """Get the customer's credit cards: limit, current balance, available credit, statement
    balance and payment due date."""
    body = await backend("GET", "/cards", params={"product_id": product_id})
    return envelope(body["cards"], body.get("evidence"))


@server.tool
async def list_transactions(
    days: Annotated[int, Field(description="How many days back to include, 1 to 90.", ge=1, le=90)] = 30,
    product_id: Annotated[str | None, Field(description="Card reference to restrict to.")] = None,
    limit: Annotated[int, Field(description="Maximum transactions to return.", ge=1, le=50)] = 20,
) -> dict:
    """List posted card transactions, newest first, with merchant, category, amount and the
    transaction reference needed to dispute one."""
    body = await backend("GET", "/cards/transactions",
                         params={"days": days, "product_id": product_id, "limit": limit})
    return envelope(body["transactions"], body.get("evidence"))


if __name__ == "__main__":
    run(server, "CARD_MCP_PORT", 8106)
