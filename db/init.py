"""Apply the schema and reload synthetic fixtures. Safe to run repeatedly.

Usage: python -m db.init
"""

from __future__ import annotations

import os
from pathlib import Path

import psycopg

from db import seed

SCHEMA = Path(__file__).with_name("schema.sql")

# Fixture tables reloaded on every run, children first. Session and request tables are
# cleared too so every demo starts from the same state.
RELOAD_ORDER = [
    "service_requests",
    "proposals",
    "turns",
    "sessions",
    "card_transactions",
    "cards",
    "payments",
    "installments",
    "loan_events",
    "loans",
    "policies",
    "products",
    "customers",
]


def main() -> None:
    url = os.environ.get("DATABASE_URL", "postgresql://finserve:finserve@localhost:5432/finserve")
    with psycopg.connect(url, autocommit=False) as conn:
        conn.execute(SCHEMA.read_text())
        conn.execute("truncate " + ", ".join(RELOAD_ORDER) + " cascade")
        with conn.cursor() as cur:
            cur.executemany(
                "insert into customers (id, display_name, email_masked, phone_masked, city) "
                "values (%s, %s, %s, %s, %s)",
                seed.CUSTOMERS,
            )
            cur.executemany(
                "insert into products (id, customer_id, product_type, display_label) "
                "values (%s, %s, %s, %s)",
                seed.PRODUCTS,
            )
            # Insert originals before retries so retry_of references resolve.
            rows = sorted(seed.payments(), key=lambda r: r[10] is not None)
            cur.executemany(
                "insert into payments (id, customer_id, product_id, due_date, attempted_at, amount, "
                "status, reason_code, reason_text, channel, retry_of) "
                "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                rows,
            )
        conn.commit()
    print(f"seeded {len(seed.CUSTOMERS)} customers, {len(seed.payments())} payments")


if __name__ == "__main__":
    main()
