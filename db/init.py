"""Apply the schema and reload synthetic fixtures. Safe to run repeatedly.

Usage: python -m db.init
"""

from __future__ import annotations

import os
from pathlib import Path

import psycopg

from db import seed

SCHEMA = Path(__file__).with_name("schema.sql")

# Every fixture, session and request table is cleared so each demo starts identically.
TABLES = [
    "service_requests", "proposals", "turns", "sessions", "card_transactions", "cards",
    "payments", "installments", "loan_events", "loans", "policies", "products", "customers",
]


def main() -> None:
    url = os.environ.get("DATABASE_URL", "postgresql://finserve:finserve@localhost:5432/finserve")
    built = [seed.build_loan(spec) for spec in seed.LOANS]
    pays = seed.payments(built)
    with psycopg.connect(url) as conn, conn.cursor() as cur:
        cur.execute(SCHEMA.read_text())
        cur.execute("truncate " + ", ".join(TABLES) + " cascade")
        cur.executemany(
            "insert into customers (id, display_name, email_masked, phone_masked, city) "
            "values (%s, %s, %s, %s, %s)", seed.CUSTOMERS)
        cur.executemany(
            "insert into products (id, customer_id, product_type, display_label) "
            "values (%s, %s, %s, %s)", seed.PRODUCTS)
        cur.executemany(
            "insert into loans (product_id, principal, outstanding_principal, annual_rate, "
            "rate_type, tenure_months, remaining_months, emi, disbursed_on, next_due_date, "
            "schedule_version, snapshot_as_of) values "
            "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [seed.loan_snapshot(b) for b in built])
        cur.executemany(
            "insert into installments (product_id, schedule_version, installment_no, due_date, "
            "emi, principal_component, interest_component, closing_balance) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s)", seed.installments(built))
        cur.executemany(
            "insert into loan_events (id, product_id, event_type, effective_date, old_rate, "
            "new_rate, old_emi, new_emi, old_schedule_version, new_schedule_version, reason, "
            "policy_id) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            seed.loan_events(built))
        cur.executemany(
            "insert into payments (id, customer_id, product_id, due_date, attempted_at, amount, "
            "status, reason_code, reason_text, channel, retry_of) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", pays)
        cur.executemany(
            "insert into policies (id, version, product_type, rate_type, section, title, clause, "
            "rule_params, valid_from, valid_to) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [(*p[:7], seed.as_json(p[7]), *p[8:]) for p in seed.POLICIES])
        cur.executemany(
            "insert into cards (product_id, credit_limit, current_balance, statement_balance, "
            "payment_due_date, snapshot_as_of) values (%s, %s, %s, %s, %s, %s)", seed.CARDS)
        cur.executemany(
            "insert into card_transactions (id, customer_id, product_id, posted_at, merchant, "
            "category, amount, status) values (%s, %s, %s, %s, %s, %s, %s, %s)",
            seed.CARD_TRANSACTIONS)
        conn.commit()
    print(f"seeded {len(seed.CUSTOMERS)} customers, {len(built)} loans, {len(pays)} payments, "
          f"{len(seed.POLICIES)} policy versions, {len(seed.CARD_TRANSACTIONS)} card transactions")


if __name__ == "__main__":
    main()
