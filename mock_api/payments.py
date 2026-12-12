"""Payments system: loan debit attempts, their status and failure reasons."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from app.identity import Identity
from mock_api.common import (DEMO_DATE, caller, evidence, fetch_all, fetch_one, jsonable,
                             months_back, require_product, system)

router = APIRouter(prefix="/payments", dependencies=[Depends(system("payments"))])

COLUMNS = """
    p.id as payment_id, p.product_id, pr.display_label as product_label, p.due_date,
    p.attempted_at, p.amount, p.status, p.reason_code, p.reason_text, p.channel, p.retry_of
"""


@router.get("")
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
        f"select {COLUMNS} from payments p join products pr on pr.id = p.product_id "
        "where p.customer_id = %s and p.attempted_at::date >= %s and p.attempted_at::date <= %s "
        "and (%s = 'all' or p.status = %s) and (%s::text is null or p.product_id = %s) "
        "order by p.attempted_at desc",
        who.customer_id, since, DEMO_DATE, status, status, product_id, product_id,
    )
    return {
        "payments": jsonable(rows),
        "period": {"from": since.isoformat(), "to": DEMO_DATE.isoformat()},
        "evidence": [evidence("payments", "payment-ledger")],
    }


@router.get("/{payment_id}")
async def get_payment(payment_id: str, who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    row = await fetch_one(
        f"select {COLUMNS} from payments p join products pr on pr.id = p.product_id "
        "where p.id = %s and p.customer_id = %s", payment_id, who.customer_id)
    if row is None:
        raise HTTPException(404, "payment not found")
    row["retry"] = await fetch_one(
        "select id as payment_id, attempted_at, status, channel from payments "
        "where retry_of = %s and customer_id = %s", payment_id, who.customer_id)
    return {"payment": jsonable(row), "evidence": [evidence("payments", payment_id)]}
