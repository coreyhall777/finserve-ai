"""Policy knowledge: versioned product terms and how-to instructions. No personal data.

Search filters by product, rate type and effective date first, then ranks matching
clauses with PostgreSQL text search. No embedding service is needed for this corpus.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from app.identity import Identity
from mock_api.common import DEMO_DATE, caller, evidence, fetch_all, fetch_one, jsonable, system

router = APIRouter(prefix="/policies", dependencies=[Depends(system("policy"))])

EFFECTIVE = "valid_from <= %s and (valid_to is null or valid_to >= %s)"


@router.get("/search")
async def search(
    who: Annotated[Identity, Depends(caller)],
    q: Annotated[str, Query(min_length=2, max_length=300)],
    product_type: Literal["personal_loan", "credit_card"] | None = None,
    rate_type: Literal["floating", "fixed"] | None = None,
    limit: Annotated[int, Query(ge=1, le=5)] = 3,
) -> dict[str, Any]:
    rows = await fetch_all(
        "with query as (select replace(plainto_tsquery('english', %s)::text, '&', '|') as t) "
        "select id as policy_id, version, product_type, rate_type, section, title, clause, "
        "valid_from, valid_to, ts_rank(tsv, (select t from query)::tsquery) as score "
        f"from policies where {EFFECTIVE} "
        "and (%s::text is null or product_type in (%s, 'all')) "
        "and (%s::text is null or rate_type is null or rate_type = %s) "
        "and (select t from query) <> '' and tsv @@ (select t from query)::tsquery "
        "order by score desc, id limit %s",
        q, DEMO_DATE, DEMO_DATE, product_type, product_type, rate_type, rate_type, limit,
    )
    for r in rows:
        r["score"] = round(float(r["score"]), 4)
    return {
        "clauses": jsonable(rows),
        "evidence": [evidence("policy", r["policy_id"], r["version"], r["valid_from"]) for r in rows],
    }


@router.get("/{policy_id}")
async def get_terms(policy_id: str, who: Annotated[Identity, Depends(caller)],
                    version: int | None = None) -> dict[str, Any]:
    if version is None:
        row = await fetch_one(
            "select id as policy_id, version, product_type, rate_type, section, title, clause, "
            f"rule_params, valid_from, valid_to from policies where id = %s and {EFFECTIVE} "
            "order by version desc limit 1", policy_id, DEMO_DATE, DEMO_DATE)
    else:
        row = await fetch_one(
            "select id as policy_id, version, product_type, rate_type, section, title, clause, "
            "rule_params, valid_from, valid_to from policies where id = %s and version = %s",
            policy_id, version)
    if row is None:
        raise HTTPException(404, "policy not found")
    return {"policy": jsonable(row),
            "evidence": [evidence("policy", row["policy_id"], row["version"], row["valid_from"])]}
