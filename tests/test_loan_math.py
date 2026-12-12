"""Calculator correctness: invariants, edge cases and the two prepayment scenarios."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from domains.loan_math import (CalculationError, accrued_interest, add_months, emi, schedule,
                               simulate_prepayment, total_interest)

D = Decimal


def test_emi_matches_standard_formula():
    # ₹6,00,000 at 11.5% for 48 months: textbook EMI ≈ ₹15,653.41
    assert emi(D("600000"), D("11.50"), 48) == D("15653.41")


@pytest.mark.parametrize("principal, rate, months", [
    ("600000", "11.50", 48), ("300000", "10.75", 42), ("125000", "18.00", 12),
    ("999999.99", "8.25", 240), ("50000", "0", 10), ("10000", "36.00", 6),
])
def test_schedule_invariants(principal, rate, months):
    p = D(principal)
    rows = schedule(p, D(rate), emi(p, D(rate), months), date(2026, 1, 5), term=months)
    assert len(rows) == months
    assert sum(r.principal for r in rows) == p
    assert rows[-1].closing_balance == 0
    assert all(r.payment == r.principal + r.interest for r in rows)
    assert rows[1].due_date == date(2026, 2, 5)


def test_zero_interest_loan():
    rows = schedule(D("50000"), D("0"), emi(D("50000"), D("0"), 10), date(2026, 1, 1), term=10)
    assert total_interest(rows) == 0
    assert rows[0].payment == D("5000.00")


def test_installment_that_cannot_cover_interest_is_explicit():
    with pytest.raises(CalculationError) as exc:
        schedule(D("100000"), D("12"), D("900"), date(2026, 1, 1))  # interest is ₹1,000
    assert exc.value.code == "not_amortizing"


def test_add_months_clamps_month_end():
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2026, 11, 30), 3) == date(2027, 2, 28)


def _sim(amount: str, fee: str = "0"):
    outstanding = D("429749.80")
    return simulate_prepayment(outstanding=outstanding, annual_pct=D("12.25"),
                               current_emi=D("15810.24"), remaining_months=32,
                               next_due=date(2027, 1, 5), amount=D(amount), fee=D(fee))


def test_prepayment_scenarios_are_consistent():
    r = _sim("50000")
    base = D(r["baseline"]["total_interest"])
    lower, shorter = r["reduce_emi"], r["reduce_tenure"]
    assert lower["months"] == 32 and D(lower["monthly_installment"]) < D("15810.24")
    assert shorter["months"] < 32 and shorter["months_saved"] == 32 - shorter["months"]
    assert D(lower["gross_interest_saved"]) == base - D(lower["total_interest"])
    assert D(shorter["gross_interest_saved"]) > D(lower["gross_interest_saved"]) > 0
    assert r["outstanding_after"] == "379749.80"


def test_fee_is_deducted_once_from_each_scenario():
    r = _sim("50000", fee="1180")
    for key in ("reduce_emi", "reduce_tenure"):
        assert D(r[key]["net_savings"]) == D(r[key]["gross_interest_saved"]) - D("1180")


@pytest.mark.parametrize("amount, code", [("0", "invalid_amount"), ("-5", "invalid_amount"),
                                          ("429749.80", "payoff_required"),
                                          ("500000", "payoff_required")])
def test_prepayment_rejections(amount, code):
    with pytest.raises(CalculationError) as exc:
        _sim(amount)
    assert exc.value.code == code


def test_accrued_interest_actual_365():
    assert accrued_interest(D("365000"), D("10"), date(2026, 12, 5), date(2026, 12, 10)) == D("500.00")
    assert accrued_interest(D("365000"), D("10"), date(2026, 12, 10), date(2026, 12, 5)) == D("0.00")
