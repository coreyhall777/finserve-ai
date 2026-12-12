"""Loan management adapter: terms, schedules, rate events, simulations and quotes."""

from __future__ import annotations

from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from servers.common import backend, envelope, run

server = FastMCP("Loans")

ProductId = Annotated[str, Field(description="Loan reference, for example ln_P4x8q2.")]


@server.tool
async def get_loan(
    product_id: Annotated[str | None, Field(description="Loan reference. Omit to list all loans.")] = None,
) -> dict:
    """Get the customer's loans: outstanding principal, interest rate and rate type, current
    EMI, next due date, installments paid and remaining, and the snapshot date."""
    body = await backend("GET", "/loans", params={"product_id": product_id})
    return envelope(body["loans"], body.get("evidence"))


@server.tool
async def compare_emi(
    product_id: Annotated[str | None, Field(description="Loan reference. Omit to compare every "
                                                        "loan the customer holds.")] = None,
) -> dict:
    """Explain a change in scheduled EMI: compares the previous and current scheduled
    installments and returns the documented cause, such as a rate reset, with the policy
    clause applied. Omit product_id to check all of the customer's loans; loans whose EMI
    changed come first. Covers scheduled amounts only, not actual debits."""
    if product_id:
        body = await backend("GET", f"/loans/{product_id}/emi-comparison")
        return envelope([body["comparison"]], body.get("evidence"), empty=False)
    body = await backend("GET", "/loans/emi-comparisons")
    return envelope(body["comparisons"], body.get("evidence"))


@server.tool
async def simulate_prepayment(
    product_id: ProductId,
    amount: Annotated[float, Field(description="Part-prepayment amount in rupees.", gt=0)],
) -> dict:
    """Calculate a part-prepayment on one loan: compares a lower EMI with the same tenure
    against the same EMI with a shorter tenure, including charges under the applicable policy,
    interest saved and net savings. An informational quote; it does not make a payment."""
    body = await backend("POST", f"/loans/{product_id}/prepayment-simulation",
                         json={"amount": str(amount)})
    return envelope(body["simulation"], body.get("evidence"), empty=False)


@server.tool
async def get_foreclosure_quote(
    product_id: Annotated[str | None, Field(description="Loan reference. Omit to quote every "
                                                        "loan the customer holds.")] = None,
) -> dict:
    """Check eligibility and charges for closing a loan in full today: whether foreclosure
    is allowed and charge-free, the foreclosure charge, accrued interest and total payoff
    under the applicable policy. Omit product_id to answer for all of the customer's loans.
    An informational quote; it does not make a payment."""
    if product_id:
        body = await backend("GET", f"/loans/{product_id}/foreclosure-quote")
        return envelope([body["quote"]], body.get("evidence"), empty=False)
    body = await backend("GET", "/loans/foreclosure-quotes")
    return envelope(body["quotes"], body.get("evidence"))


if __name__ == "__main__":
    run(server, "LOAN_MCP_PORT", 8102)
