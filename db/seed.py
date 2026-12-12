"""Synthetic fixtures. Everything here is fictional; no money moves.

Dates are fixed relative to DEMO_DATE (default 2026-12-10) so relative queries such as
"the last six months" are reproducible.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

IST = timezone(timedelta(hours=5, minutes=30))

CUSTOMERS = [
    # id, display name, masked email, masked phone, city
    ("cus_A7k2p9", "Priya Raman", "pr•••@example.com", "+91 ••••• ••214", "Bengaluru"),
    ("cus_B3n8r5", "Arjun Mehta", "ar•••@example.com", "+91 ••••• ••587", "Pune"),
    ("cus_C9v4s2", "Neha Iyer", "ne•••@example.com", "+91 ••••• ••903", "Chennai"),
]

PRODUCTS = [
    # id, customer, type, label
    ("ln_P4x8q2", "cus_A7k2p9", "personal_loan", "Personal Loan ••4821"),
    ("ln_H2m6t1", "cus_A7k2p9", "personal_loan", "Home Improvement Loan ••7730"),
    ("ln_Q7w3e9", "cus_B3n8r5", "personal_loan", "Personal Loan ••3356"),
    ("cc_K5j1d8", "cus_B3n8r5", "credit_card", "Platinum Card ••9012"),
    ("ln_N8c2v6", "cus_C9v4s2", "personal_loan", "Personal Loan ••6604"),
]


def _pid(*parts: object) -> str:
    digest = hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()
    return "pay_" + digest[:8]


def _at(day: date, hour: int = 7, minute: int = 30) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=IST)


def payments() -> list[tuple]:
    rows: list[tuple] = []

    def add(customer, product, due, amount, status="success", code=None, text=None,
            channel="nach_mandate", attempt_day=None, retry_of=None):
        pid = _pid(product, due, attempt_day or due, status)
        rows.append((pid, customer, product, due, _at(attempt_day or due), Decimal(amount),
                     status, code, text, channel, retry_of))
        return pid

    # Customer A, primary loan: EMI ₹15,400 until the November rate reset, then ₹16,050.
    for month in range(4, 13):
        due = date(2026, month, 5)
        amount = "15400.00" if month < 11 else "16050.00"
        if month == 9:
            failed = add("cus_A7k2p9", "ln_P4x8q2", due, amount, "failed", "R01",
                         "Mandate debit returned by the bank: insufficient funds")
            add("cus_A7k2p9", "ln_P4x8q2", due, amount, attempt_day=date(2026, 9, 12),
                channel="upi_autopay_retry", retry_of=failed)
        else:
            add("cus_A7k2p9", "ln_P4x8q2", due, amount)

    # Customer A, second loan: one failure inside the window and one outside it.
    for month in range(3, 13):
        due = date(2026, month, 10)
        if due > date(2026, 12, 10):
            continue
        if month == 4:
            add("cus_A7k2p9", "ln_H2m6t1", due, "8200.00", "failed", "R03",
                "Mandate not registered at the customer's bank")
            continue
        if month == 10:
            failed = add("cus_A7k2p9", "ln_H2m6t1", due, "8200.00", "failed", "R04",
                         "Bank system timeout while processing the mandate")
            add("cus_A7k2p9", "ln_H2m6t1", due, "8200.00", attempt_day=date(2026, 10, 13),
                channel="nach_mandate_retry", retry_of=failed)
            continue
        add("cus_A7k2p9", "ln_H2m6t1", due, "8200.00")

    # Customer B: clean payment history.
    for month in range(6, 13):
        add("cus_B3n8r5", "ln_Q7w3e9", date(2026, month, 2), "11300.00")

    # Customer C: restricted profile; data exists but no payment capability is granted.
    for month in range(9, 13):
        add("cus_C9v4s2", "ln_N8c2v6", date(2026, month, 15) if month < 12 else date(2026, 12, 1),
            "6900.00")
    return rows
