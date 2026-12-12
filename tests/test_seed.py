"""Fixture consistency: schedules, snapshots and debits reconcile."""

from __future__ import annotations

from datetime import date

from db import seed

BUILT = {b.spec.product_id: b for b in (seed.build_loan(s) for s in seed.LOANS)}


def test_payment_amounts_equal_scheduled_installments():
    for pid, _, product, due, _, amount, *_ in seed.payments(list(BUILT.values())):
        row = next(r for r in BUILT[product].effective if r.due_date == due)
        assert amount == row.payment, pid


def test_snapshot_outstanding_matches_schedule():
    for b in BUILT.values():
        snap = seed.loan_snapshot(b)
        paid = [r for r in b.effective if r.due_date <= seed.DEMO_DATE]
        assert snap[2] == paid[-1].closing_balance
        assert snap[5] - snap[6] == len(paid)


def test_rate_reset_raised_december_emi():
    b = BUILT["ln_P4x8q2"]
    nov = next(r for r in b.effective if r.due_date == date(2026, 11, 5))
    dec = next(r for r in b.effective if r.due_date == date(2026, 12, 5))
    assert dec.payment > nov.payment
    assert b.event["old_emi"] == nov.payment and b.event["new_emi"] == dec.payment


def test_failures_inside_and_outside_six_month_window():
    rows = seed.payments(list(BUILT.values()))
    failed = sorted(r[3] for r in rows if r[6] == "failed")
    assert failed == [date(2026, 4, 10), date(2026, 9, 5), date(2026, 10, 10)]


def test_latest_card_transaction_is_the_dispute_candidate():
    latest = max(seed.CARD_TRANSACTIONS, key=lambda t: t[3])
    assert latest[4] == "QPY*DIGISTREAM SVCS"
