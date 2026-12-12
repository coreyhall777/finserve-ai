"""Mock enterprise APIs: independent systems that own domain data and enforce access.

Each router simulates one backend system with its own latency and failure profile. Every
request must carry the scoped identity issued from the trusted session; resources are
filtered by that customer, and anything not owned is reported as not found.
"""

from __future__ import annotations

import calendar
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

import jwt
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.identity import Identity, verify_internal_token
from mock_api.faults import FAULTS, Fault

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://finserve:finserve@localhost:5432/finserve")
TOKEN_SECRET = os.environ.get("INTERNAL_TOKEN_SECRET", "dev-internal-secret-change-me-0123456789")
DEMO_DATE = date.fromisoformat(os.environ.get("DEMO_DATE", "2026-12-10"))

pool = AsyncConnectionPool(DATABASE_URL, min_size=1, max_size=10, open=False,
                           kwargs={"row_factory": dict_row})


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await pool.open()
    yield
    await pool.close()


app = FastAPI(title="FinServe mock enterprise systems", lifespan=lifespan)


# -- shared dependencies -----------------------------------------------------------------

def caller(x_finserve_identity: Annotated[str | None, Header()] = None) -> Identity:
    if not x_finserve_identity:
        raise HTTPException(401, "missing identity")
    try:
        return verify_internal_token(x_finserve_identity, TOKEN_SECRET)
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "invalid identity") from exc


def system(domain: str):
    async def dependency() -> None:
        if await FAULTS.apply(domain):
            raise HTTPException(503, f"{domain} system temporarily unavailable")
    return dependency


def jsonable(value: Any) -> Any:
    """Keep money exact: Decimal becomes a two-place string, never a float."""
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [jsonable(v) for v in value]
    return value


def months_back(day: date, months: int) -> date:
    month_index = day.year * 12 + (day.month - 1) - months
    year, month0 = divmod(month_index, 12)
    last_day = calendar.monthrange(year, month0 + 1)[1]
    return date(year, month0 + 1, min(day.day, last_day))


async def fetch_all(sql: str, *params: Any) -> list[dict[str, Any]]:
    async with pool.connection() as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchall()


async def fetch_one(sql: str, *params: Any) -> dict[str, Any] | None:
    rows = await fetch_all(sql, *params)
    return rows[0] if rows else None


async def require_product(customer_id: str, product_id: str) -> dict[str, Any]:
    row = await fetch_one(
        "select id, product_type, display_label from products where id = %s and customer_id = %s",
        product_id, customer_id,
    )
    if row is None:
        raise HTTPException(404, "product not found")
    return row


# -- payments system ---------------------------------------------------------------------

payments = APIRouter(prefix="/payments", dependencies=[Depends(system("payments"))])

PAYMENT_COLUMNS = """
    p.id as payment_id, p.product_id, pr.display_label as product_label, p.due_date,
    p.attempted_at, p.amount, p.status, p.reason_code, p.reason_text, p.channel, p.retry_of
"""


@payments.get("")
async def list_payments(
    who: Annotated[Identity, Depends(caller)],
    status: Literal["all", "failed", "success", "pending"] = "all",
    months: Annotated[int, Query(ge=1, le=24)] = 6,
    product_id: str | None = None,
) -> dict[str, Any]:
    if product_id is not None:
        await require_product(who.customer_id, product_id)
    since = months_back(DEMO_DATE, months)
    rows = await fetch_all(
        f"select {PAYMENT_COLUMNS} from payments p join products pr on pr.id = p.product_id "
        "where p.customer_id = %s and p.attempted_at::date >= %s and p.attempted_at::date <= %s "
        "and (%s = 'all' or p.status = %s) and (%s::text is null or p.product_id = %s) "
        "order by p.attempted_at desc",
        who.customer_id, since, DEMO_DATE, status, status, product_id, product_id,
    )
    return {
        "payments": jsonable(rows),
        "period": {"from": since.isoformat(), "to": DEMO_DATE.isoformat()},
        "evidence": [{"source": "payments", "id": "payment-ledger", "version": None,
                      "as_of": DEMO_DATE.isoformat()}],
    }


@payments.get("/{payment_id}")
async def get_payment(payment_id: str, who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    row = await fetch_one(
        f"select {PAYMENT_COLUMNS} from payments p join products pr on pr.id = p.product_id "
        "where p.id = %s and p.customer_id = %s",
        payment_id, who.customer_id,
    )
    if row is None:
        raise HTTPException(404, "payment not found")
    retry = await fetch_one(
        "select id as payment_id, attempted_at, status from payments where retry_of = %s",
        payment_id,
    )
    row["retry"] = retry
    return {
        "payment": jsonable(row),
        "evidence": [{"source": "payments", "id": payment_id, "version": None,
                      "as_of": DEMO_DATE.isoformat()}],
    }


app.include_router(payments)


# -- internal controls (Compose network only) --------------------------------------------

@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/_faults")
async def get_faults() -> dict[str, dict]:
    return FAULTS.snapshot()


@app.put("/_faults/{domain}")
async def put_fault(domain: str, fault: dict[str, float]) -> dict[str, dict]:
    FAULTS.set(domain, Fault(delay_ms=int(fault.get("delay_ms", 0)),
                             jitter_ms=int(fault.get("jitter_ms", 0)),
                             error_rate=float(fault.get("error_rate", 0.0))))
    return FAULTS.snapshot()


@app.delete("/_faults")
async def reset_faults() -> dict[str, dict]:
    FAULTS.reset()
    return FAULTS.snapshot()
