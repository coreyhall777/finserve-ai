"""Payments system adapter: loan debits, their status and failure reasons."""

from __future__ import annotations

from typing import Annotated, Literal

from fastmcp import FastMCP
from pydantic import Field

from servers.common import backend, envelope, run

server = FastMCP("Payments")


@server.tool
async def list_payments(
    status: Annotated[
        Literal["all", "failed", "success", "pending"],
        Field(description="Filter by payment status. Use 'failed' for failed or bounced debits."),
    ] = "all",
    months: Annotated[
        int,
        Field(description="How many months back from today to include, 1 to 24.", ge=1, le=24),
    ] = 6,
    product_id: Annotated[
        str | None,
        Field(description="Optional loan reference to restrict results to one loan."),
    ] = None,
) -> dict:
    """List the customer's loan payment attempts in a recent period, newest first.

    Each record has the payment reference, loan reference, due date, attempt time, amount,
    status and, for failures, the bank's reason, the retry that followed (null if none) and
    whether a bounce charge applies under the current policy. A successful empty list means
    no payments matched the filter in that period.
    """
    body = await backend(
        "GET", "/payments", params={"status": status, "months": months, "product_id": product_id}
    )
    return envelope(body["payments"], body.get("evidence"))


@server.tool
async def get_payment(
    payment_id: Annotated[str, Field(description="Payment reference, for example pay_9k2m4x.")],
) -> dict:
    """Get one payment attempt with its status, failure reason and retry information."""
    body = await backend("GET", f"/payments/{payment_id}")
    return envelope(body["payment"], body.get("evidence"), empty=False)


if __name__ == "__main__":
    run(server, "PAYMENT_MCP_PORT", 8104)
