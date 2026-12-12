"""Shared helpers for the simulated enterprise systems."""

from __future__ import annotations

import calendar
import os
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any

import jwt
from fastapi import Header, HTTPException
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.identity import Identity, verify_internal_token
from mock_api.faults import FAULTS

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://finserve:finserve@localhost:5432/finserve")
TOKEN_SECRET = os.environ.get("INTERNAL_TOKEN_SECRET", "dev-internal-secret-change-me-0123456789")
DEMO_DATE = date.fromisoformat(os.environ.get("DEMO_DATE", "2026-12-10"))

pool = AsyncConnectionPool(DATABASE_URL, min_size=1, max_size=20, open=False,
                           kwargs={"row_factory": dict_row})


def caller(x_finserve_identity: Annotated[str | None, Header()] = None) -> Identity:
    """Verify the scoped identity issued from the trusted session."""
    if not x_finserve_identity:
        raise HTTPException(401, "missing identity")
    try:
        return verify_internal_token(x_finserve_identity, TOKEN_SECRET)
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "invalid identity") from exc


def system(domain: str):
    """Dependency applying the domain's simulated latency and failure rate."""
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
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    return value


def months_back(day: date, months: int) -> date:
    month_index = day.year * 12 + (day.month - 1) - months
    year, month0 = divmod(month_index, 12)
    last_day = calendar.monthrange(year, month0 + 1)[1]
    return date(year, month0 + 1, min(day.day, last_day))


def evidence(source: str, ref: str, version: int | None = None, as_of: date | None = None) -> dict:
    return {"source": source, "id": ref, "version": version,
            "as_of": (as_of or DEMO_DATE).isoformat()}


async def fetch_all(sql: str, *params: Any) -> list[dict[str, Any]]:
    async with pool.connection() as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchall()


async def fetch_one(sql: str, *params: Any) -> dict[str, Any] | None:
    rows = await fetch_all(sql, *params)
    return rows[0] if rows else None


async def require_product(customer_id: str, product_id: str, product_type: str | None = None) -> dict:
    """Ownership check. A product that is not the caller's is reported as not found."""
    row = await fetch_one(
        "select id, product_type, display_label from products "
        "where id = %s and customer_id = %s and (%s::text is null or product_type = %s)",
        product_id, customer_id, product_type, product_type,
    )
    if row is None:
        raise HTTPException(404, "product not found")
    return row


async def effective_policy(policy_id: str, on: date | None = None) -> dict[str, Any]:
    on = on or DEMO_DATE
    row = await fetch_one(
        "select id, version, product_type, rate_type, section, title, clause, rule_params, "
        "valid_from, valid_to from policies where id = %s and valid_from <= %s "
        "and (valid_to is null or valid_to >= %s) order by version desc limit 1",
        policy_id, on, on,
    )
    if row is None:
        raise HTTPException(404, f"no effective policy {policy_id}")
    return row
