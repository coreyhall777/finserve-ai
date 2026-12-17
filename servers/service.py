"""Service Operations adapter: disputes and service requests across products."""

from __future__ import annotations

from typing import Annotated, Literal

from fastmcp import FastMCP
from pydantic import Field

from servers.common import backend, envelope, run

server = FastMCP("ServiceOperations")


@server.tool
async def prepare_dispute(
    subject_type: Annotated[Literal["loan_payment", "card_transaction"],
                            Field(description="What is being disputed.")],
    subject_id: Annotated[str, Field(description="Payment reference (pay_...) or card "
                                                 "transaction reference (ctx_...) from a lookup.")],
    reason: Annotated[str, Field(description="The customer's reason in a short sentence.",
                                 min_length=3, max_length=300)],
) -> dict:
    """Prepare a dispute for one loan payment or card transaction the customer owns. Creates a
    pending proposal and returns the exact item and amount, which must be shown to the
    customer for confirmation. Files nothing. If the item is already disputed, returns the
    existing request instead."""
    body = await backend("POST", "/service/disputes/prepare",
                         json={"subject_type": subject_type, "subject_id": subject_id, "reason": reason})
    data = {"proposal": body["proposal"], "existing_request": body["existing_request"]}
    return envelope(data, body.get("evidence"), empty=False)


@server.tool
async def submit_dispute(
    proposal_id: Annotated[str, Field(description="Proposal reference from prepare_dispute.")],
) -> dict:
    """File a dispute the customer has already confirmed. Fails with not_confirmed when no
    confirmation is recorded. Safe to repeat: returns the existing request."""
    body = await backend("POST", f"/service/disputes/{proposal_id}/submit")
    return envelope({"request": body["request"], "created": body["created"]},
                    body.get("evidence"), empty=False)


@server.tool
async def escalate_request(
    request_id: Annotated[str, Field(description="Request reference, e.g. SR-2026-1A2B3C. Look it "
                                                 "up with get_request if the customer has not "
                                                 "given it.")],
    reason: Annotated[str, Field(description="Why the customer wants it escalated, in a short "
                                             "sentence.", min_length=3, max_length=300)],
) -> dict:
    """Escalate one of the customer's open service requests to a senior case handler. Changes
    only that request's status and records the reason; no money moves. Returns the updated
    request and the escalation policy's timeline, which must be stated as written. Safe to
    repeat: an already escalated request is returned unchanged with escalated false."""
    body = await backend("POST", f"/service/requests/{request_id}/escalate",
                         json={"reason": reason})
    return envelope({"request": body["request"], "escalated": body["escalated"],
                     "resolution": body["resolution"]}, body.get("evidence"), empty=False)


@server.tool
async def get_request(
    request_id: Annotated[str | None, Field(description="Request reference, e.g. SR-2026-1A2B3C. "
                                                        "Omit to list recent requests.")] = None,
) -> dict:
    """Get the status of one service request, or list the customer's recent requests."""
    if request_id:
        body = await backend("GET", f"/service/requests/{request_id}")
        return envelope(body["request"], body.get("evidence"), empty=False)
    body = await backend("GET", "/service/requests")
    return envelope(body["requests"], body.get("evidence"))


if __name__ == "__main__":
    run(server, "SERVICE_MCP_PORT", 8105)
