"""Card system: card balance and posted transactions. Disputes go through Service Operations."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from app.identity import Identity
from mock_api.common import (DEMO_DATE, caller, evidence, fetch_all, jsonable, require_product,
                             system)

router = APIRouter(prefix="/cards", dependencies=[Depends(system("cards"))])


@router.get("")
async def list_cards(who: Annotated[Identity, Depends(caller)],
                     product_id: str | None = None) -> dict[str, Any]:
    if product_id is not None:
        await require_product(who.customer_id, product_id, "credit_card")
    rows = await fetch_all(
        "select c.product_id, p.display_label as product_label, c.credit_limit, c.current_balance, "
        "c.credit_limit - c.current_balance as available_credit, c.statement_balance, "
        "c.payment_due_date, c.snapshot_as_of from cards c join products p on p.id = c.product_id "
        "where p.customer_id = %s and (%s::text is null or c.product_id = %s) order by c.product_id",
        who.customer_id, product_id, product_id)
    return {"cards": jsonable(rows),
            "evidence": [evidence("cards", f"{r['product_id']}-account", None, r["snapshot_as_of"])
                         for r in rows]}


@router.get("/transactions")
async def list_transactions(
    who: Annotated[Identity, Depends(caller)],
    days: Annotated[int, Query(ge=1, le=90)] = 30,
    product_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> dict[str, Any]:
    if product_id is not None:
        await require_product(who.customer_id, product_id, "credit_card")
    since = DEMO_DATE - timedelta(days=days)
    rows = await fetch_all(
        "select t.id as transaction_id, t.product_id, p.display_label as product_label, "
        "t.posted_at, t.merchant, t.category, t.amount, t.status from card_transactions t "
        "join products p on p.id = t.product_id where t.customer_id = %s "
        "and t.posted_at::date > %s and t.posted_at::date <= %s "
        "and (%s::text is null or t.product_id = %s) order by t.posted_at desc limit %s",
        who.customer_id, since, DEMO_DATE, product_id, product_id, limit)
    return {"transactions": jsonable(rows),
            "period": {"from": since.isoformat(), "to": DEMO_DATE.isoformat()},
            "evidence": [evidence("cards", "card-ledger")]}
