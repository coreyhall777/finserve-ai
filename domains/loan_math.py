"""Reducing-balance loan arithmetic in Decimal. The backend supplies every displayed figure.

Conventions (shown to the customer as assumptions):
  * Monthly reducing balance; monthly rate = annual rate / 12.
  * Interest is posted to the paisa each month (ROUND_HALF_UP); the final installment is
    adjusted so the balance closes at exactly zero.
  * A prepayment is applied immediately after an installment, so no interest has accrued
    at that instant, and the rate is assumed unchanged for the rest of the loan.
"""

from __future__ import annotations

import calendar
from dataclasses import asdict, dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")
MAX_MONTHS = 600

PREPAYMENT_ASSUMPTIONS = [
    "Monthly reducing-balance loan; interest posted to the paisa each month.",
    "Prepayment is applied right after your latest installment, so no interest has accrued yet.",
    "Your current interest rate stays the same for the rest of the loan.",
    "The final installment is adjusted so the balance closes at zero.",
]


class CalculationError(ValueError):
    """The request cannot be calculated as asked (explicit, never a silent wrong figure)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def money(x: Decimal | int | str) -> Decimal:
    return Decimal(str(x)).quantize(CENT, rounding=ROUND_HALF_UP)


def monthly_rate(annual_pct: Decimal) -> Decimal:
    return Decimal(annual_pct) / Decimal(1200)


def add_months(d: date, months: int) -> date:
    idx = d.year * 12 + (d.month - 1) + months
    year, month0 = divmod(idx, 12)
    day = min(d.day, calendar.monthrange(year, month0 + 1)[1])
    return date(year, month0 + 1, day)


def emi(principal: Decimal, annual_pct: Decimal, months: int) -> Decimal:
    if months <= 0:
        raise CalculationError("invalid_term", "the loan term must be at least one month")
    if principal <= 0:
        raise CalculationError("invalid_principal", "the principal must be positive")
    r = monthly_rate(annual_pct)
    if r == 0:
        return money(principal / months)
    factor = (1 + r) ** months
    return money(principal * r * factor / (factor - 1))


@dataclass(frozen=True)
class Installment:
    number: int
    due_date: date
    payment: Decimal
    principal: Decimal
    interest: Decimal
    closing_balance: Decimal


def schedule(
    principal: Decimal,
    annual_pct: Decimal,
    installment: Decimal,
    first_due: date,
    *,
    term: int | None = None,
    start_number: int = 1,
) -> list[Installment]:
    """Amortize `principal` with a fixed installment.

    With `term`, the term-th installment clears the balance (equal-tenure schedules). Without
    it, installments continue until the balance reaches zero (equal-EMI schedules).
    """
    principal = money(principal)
    installment = money(installment)
    r = monthly_rate(annual_pct)
    balance = principal
    rows: list[Installment] = []
    n = 0
    while balance > 0:
        n += 1
        if n > MAX_MONTHS or (term is not None and n > term):
            raise CalculationError("not_amortizing", "the installment cannot repay this balance")
        interest = money(balance * r)
        if installment <= interest:
            raise CalculationError(
                "not_amortizing", "the installment does not cover the monthly interest"
            )
        principal_part = installment - interest
        if principal_part >= balance or (term is not None and n == term):
            principal_part = balance
        payment = principal_part + interest
        balance = balance - principal_part
        rows.append(
            Installment(
                number=start_number + n - 1,
                due_date=add_months(first_due, n - 1),
                payment=payment,
                principal=principal_part,
                interest=interest,
                closing_balance=balance,
            )
        )
    verify_schedule(principal, rows)
    return rows


def verify_schedule(opening: Decimal, rows: list[Installment]) -> None:
    """Invariants: principal sums to the opening balance and the loan closes at zero."""
    if sum((row.principal for row in rows), Decimal(0)) != money(opening):
        raise CalculationError("check_failed", "scheduled principal does not equal the balance")
    if rows and rows[-1].closing_balance != 0:
        raise CalculationError("check_failed", "the schedule does not close at zero")


def total_interest(rows: list[Installment]) -> Decimal:
    return sum((row.interest for row in rows), Decimal(0))


def _summary(rows: list[Installment]) -> dict:
    return {
        "monthly_installment": str(rows[0].payment) if rows else "0.00",
        "final_installment": str(rows[-1].payment) if rows else "0.00",
        "months": len(rows),
        "total_interest": str(total_interest(rows)),
        "last_due_date": rows[-1].due_date.isoformat() if rows else None,
    }


def simulate_prepayment(
    *,
    outstanding: Decimal,
    annual_pct: Decimal,
    current_emi: Decimal,
    remaining_months: int,
    next_due: date,
    amount: Decimal,
    fee: Decimal,
) -> dict:
    """Compare a lower EMI (same tenure) with a shorter tenure (same EMI) after prepaying.

    `fee` is the total charge for this prepayment (including tax), deducted once.
    """
    outstanding, amount, fee = money(outstanding), money(amount), money(fee)
    if amount <= 0:
        raise CalculationError("invalid_amount", "the prepayment amount must be positive")
    if amount >= outstanding:
        raise CalculationError(
            "payoff_required",
            "this amount repays the whole loan; ask for a foreclosure quote instead",
        )

    baseline = schedule(outstanding, annual_pct, current_emi, next_due, term=remaining_months)
    reduced = outstanding - amount
    lower_emi_rows = schedule(
        reduced, annual_pct, emi(reduced, annual_pct, remaining_months), next_due,
        term=remaining_months,
    )
    shorter_rows = schedule(reduced, annual_pct, current_emi, next_due)

    base_interest = total_interest(baseline)

    def scenario(rows: list[Installment]) -> dict:
        gross = base_interest - total_interest(rows)
        return {**_summary(rows), "gross_interest_saved": str(gross),
                "net_savings": str(gross - fee)}

    lower = scenario(lower_emi_rows)
    lower["emi_reduction"] = str(money(current_emi) - lower_emi_rows[0].payment)
    shorter = scenario(shorter_rows)
    shorter["months_saved"] = len(baseline) - len(shorter_rows)

    return {
        "prepayment_amount": str(amount),
        "outstanding_before": str(outstanding),
        "outstanding_after": str(reduced),
        "fee_total": str(fee),
        "baseline": _summary(baseline),
        "reduce_emi": lower,
        "reduce_tenure": shorter,
        "assumptions": PREPAYMENT_ASSUMPTIONS,
        "checks": {"principal_reconciles": True, "closes_at_zero": True},
    }


def accrued_interest(outstanding: Decimal, annual_pct: Decimal, since: date, until: date) -> Decimal:
    """Simple daily accrual (actual/365) since the last installment."""
    days = max(0, (until - since).days)
    return money(Decimal(outstanding) * Decimal(annual_pct) / 100 * days / 365)


def installment_dict(row: Installment) -> dict:
    d = asdict(row)
    return {k: (v.isoformat() if isinstance(v, date) else str(v) if isinstance(v, Decimal) else v)
            for k, v in d.items()}
