"""Loan management: terms, schedules, rate events, simulations and foreclosure quotes.

Quotes and simulations are informational; nothing here initiates a payment.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.identity import Identity
from domains.loan_math import CalculationError, accrued_interest, money, simulate_prepayment
from domains.policy_rules import foreclosure_charge, next_charge_free_point, part_prepayment_charge
from mock_api.common import (DEMO_DATE, caller, effective_policy, evidence, fetch_all, fetch_one,
                             jsonable, require_product, system)

router = APIRouter(prefix="/loans", dependencies=[Depends(system("loans"))])

LOAN_COLUMNS = """
    l.product_id, p.display_label as product_label, l.principal, l.outstanding_principal,
    l.annual_rate, l.rate_type, l.tenure_months, l.remaining_months,
    (l.tenure_months - l.remaining_months) as installments_paid, l.emi, l.disbursed_on,
    l.next_due_date, l.schedule_version, l.snapshot_as_of
"""


async def load_loan(customer_id: str, product_id: str) -> dict[str, Any]:
    await require_product(customer_id, product_id, "personal_loan")
    row = await fetch_one(
        f"select {LOAN_COLUMNS} from loans l join products p on p.id = l.product_id "
        "where l.product_id = %s and p.customer_id = %s", product_id, customer_id)
    if row is None:
        raise HTTPException(404, "loan not found")
    return row


def loan_evidence(loan: dict[str, Any]) -> dict:
    return evidence("loans", f"{loan['product_id']}-schedule-v{loan['schedule_version']}",
                    loan["schedule_version"], loan["snapshot_as_of"])


@router.get("")
async def list_loans(who: Annotated[Identity, Depends(caller)],
                     product_id: str | None = None) -> dict[str, Any]:
    if product_id is not None:
        rows = [await load_loan(who.customer_id, product_id)]
    else:
        rows = await fetch_all(
            f"select {LOAN_COLUMNS} from loans l join products p on p.id = l.product_id "
            "where p.customer_id = %s order by l.product_id", who.customer_id)
    return {"loans": jsonable(rows), "evidence": [loan_evidence(r) for r in rows]}


async def effective_installments(product_id: str, version: int) -> list[dict[str, Any]]:
    """The schedule in force: for each installment, the latest version that defines it."""
    return await fetch_all(
        "select distinct on (installment_no) installment_no, schedule_version, due_date, emi, "
        "principal_component, interest_component, closing_balance from installments "
        "where product_id = %s and schedule_version <= %s "
        "order by installment_no, schedule_version desc", product_id, version)


@router.get("/emi-comparisons")
async def emi_comparisons(who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    """Comparisons for every loan the customer holds, changed loans first."""
    loans = await fetch_all(
        "select l.product_id from loans l join products p on p.id = l.product_id "
        "where p.customer_id = %s order by l.product_id", who.customer_id)
    comparisons, ev = [], []
    for row in loans:
        one = await emi_comparison(row["product_id"], who)
        comparisons.append(one["comparison"])
        ev.extend(one["evidence"])
    comparisons.sort(key=lambda c: c["difference"] == "0.00")
    return {"comparisons": comparisons, "evidence": ev}


@router.get("/{product_id}/emi-comparison")
async def emi_comparison(product_id: str, who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    """Previous vs current scheduled installment, with the documented cause if any."""
    loan = await load_loan(who.customer_id, product_id)
    rows = await effective_installments(product_id, loan["schedule_version"])
    due = [r for r in rows if r["due_date"] <= DEMO_DATE]
    if len(due) < 2:
        raise HTTPException(422, "not enough installments to compare")
    previous, current = due[-2], due[-1]
    difference = current["emi"] - previous["emi"]

    event = None
    if difference != 0:
        event = await fetch_one(
            "select id, event_type, effective_date, old_rate, new_rate, old_emi, new_emi, "
            "old_schedule_version, new_schedule_version, reason, policy_id from loan_events "
            "where product_id = %s and new_schedule_version = %s and old_emi = %s and new_emi = %s",
            product_id, current["schedule_version"], previous["emi"], current["emi"])

    ev = [loan_evidence(loan)]
    policy = None
    if event and event["policy_id"]:
        pol = await effective_policy(event["policy_id"], event["effective_date"])
        policy = {"id": pol["id"], "version": pol["version"], "section": pol["section"],
                  "title": pol["title"], "clause": pol["clause"]}
        ev.append(evidence("policy", pol["id"], pol["version"], pol["valid_from"]))

    result = {
        "product_id": product_id,
        "product_label": loan["product_label"],
        "previous": {"installment_no": previous["installment_no"], "due_date": previous["due_date"],
                     "scheduled_emi": previous["emi"], "schedule_version": previous["schedule_version"]},
        "current": {"installment_no": current["installment_no"], "due_date": current["due_date"],
                    "scheduled_emi": current["emi"], "schedule_version": current["schedule_version"]},
        "difference": difference,
        "cause": event,
        "policy": policy,
        "note": ("Figures are scheduled installments. Actual debits, retries and charges are in "
                 "the payments system."),
    }
    if difference != 0 and event is None:
        result["missing_evidence"] = ("The scheduled EMI changed but no documented loan event "
                                      "explains it; this needs review.")
    return {"comparison": jsonable(result), "evidence": ev}


class PrepaymentBody(BaseModel):
    amount: Decimal = Field(gt=0)


@router.post("/{product_id}/prepayment-simulation")
async def prepayment_simulation(product_id: str, body: PrepaymentBody,
                                who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    loan = await load_loan(who.customer_id, product_id)
    pol = await effective_policy("POL-PREPAY")
    charge = part_prepayment_charge(
        pol["rule_params"], policy_id=pol["id"], version=pol["version"],
        rate_type=loan["rate_type"], amount=money(body.amount),
        emis_paid=loan["installments_paid"])
    ev = [loan_evidence(loan), evidence("policy", pol["id"], pol["version"], pol["valid_from"])]
    base = {"product_id": product_id, "product_label": loan["product_label"],
            "snapshot_as_of": loan["snapshot_as_of"], "annual_rate": loan["annual_rate"],
            "rate_type": loan["rate_type"], "charges": charge.as_dict()}
    if not charge.eligible:
        return {"simulation": jsonable({**base, "eligible": False}), "evidence": ev}
    try:
        sim = simulate_prepayment(
            outstanding=loan["outstanding_principal"], annual_pct=loan["annual_rate"],
            current_emi=loan["emi"], remaining_months=loan["remaining_months"],
            next_due=loan["next_due_date"], amount=money(body.amount), fee=charge.total)
    except CalculationError as exc:
        raise HTTPException(422, f"{exc.code}: {exc}") from exc
    return {"simulation": jsonable({**base, "eligible": True, **sim}), "evidence": ev}


@router.get("/foreclosure-quotes")
async def foreclosure_quotes(who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    """Quotes for every loan the customer holds (customer-level eligibility questions)."""
    loans = await fetch_all(
        "select l.product_id from loans l join products p on p.id = l.product_id "
        "where p.customer_id = %s order by l.product_id", who.customer_id)
    quotes, ev = [], []
    for row in loans:
        one = await foreclosure_quote(row["product_id"], who)
        quotes.append(one["quote"])
        ev.extend(one["evidence"])
    return {"quotes": quotes, "evidence": ev}


@router.get("/{product_id}/foreclosure-quote")
async def foreclosure_quote(product_id: str, who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    loan = await load_loan(who.customer_id, product_id)
    pol = await effective_policy("POL-FORECLOSE")
    params = pol["rule_params"]
    outstanding = loan["outstanding_principal"]
    charge = foreclosure_charge(params, policy_id=pol["id"], version=pol["version"],
                                rate_type=loan["rate_type"], outstanding=outstanding,
                                emis_paid=loan["installments_paid"])
    last_paid = await fetch_one(
        "select max(due_date) as d from installments where product_id = %s and due_date <= %s",
        product_id, DEMO_DATE)
    since = last_paid["d"] if last_paid and last_paid["d"] else loan["disbursed_on"]
    accrued = accrued_interest(outstanding, loan["annual_rate"], since, DEMO_DATE)
    quote: dict[str, Any] = {
        "product_id": product_id,
        "product_label": loan["product_label"],
        "rate_type": loan["rate_type"],
        "installments_paid": loan["installments_paid"],
        "eligible": charge.eligible,
        "charge_free": charge.eligible and charge.total == 0,
        "reason": charge.reason,
        "policy": {"id": pol["id"], "version": pol["version"], "section": pol["section"]},
        "valid_on": DEMO_DATE,
    }
    if charge.eligible:
        quote |= {
            "outstanding_principal": outstanding,
            "accrued_interest": accrued,
            "accrued_since": since,
            "foreclosure_fee": charge.fee,
            "tax_on_fee": charge.tax,
            "total_payoff": outstanding + accrued + charge.total,
        }
        if charge.total > 0:
            quote["installments_until_charge_free"] = next_charge_free_point(
                params, loan["rate_type"], loan["installments_paid"])
    return {"quote": jsonable(quote),
            "evidence": [loan_evidence(loan), evidence("policy", pol["id"], pol["version"], pol["valid_from"])]}
