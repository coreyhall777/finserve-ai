"""Customer CRM: verified profile and linked products. Never reports balances."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from app.identity import Identity
from mock_api.common import caller, evidence, fetch_all, fetch_one, jsonable, system

router = APIRouter(prefix="/crm", dependencies=[Depends(system("crm"))])


@router.get("/profile")
async def profile(who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    row = await fetch_one(
        "select display_name, email_masked, phone_masked, city, created_at::date as customer_since "
        "from customers where id = %s", who.customer_id)
    if row is None:
        raise HTTPException(404, "customer not found")
    row["kyc_status"] = "verified"
    row["preferred_language"] = "English"
    return {"profile": jsonable(row), "evidence": [evidence("crm", "customer-profile")]}


@router.get("/products")
async def products(who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    rows = await fetch_all(
        "select id as product_id, product_type, display_label, status from products "
        "where customer_id = %s order by product_type, id", who.customer_id)
    return {"products": jsonable(rows), "evidence": [evidence("crm", "product-links")]}
