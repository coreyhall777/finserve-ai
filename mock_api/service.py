"""Service Operations: one dispute workflow shared by every product.

Flow: prepare (resolve the subject and its ownership, store a pending proposal with a
server-generated idempotency key) -> customer decision (recorded separately from any model
arguments) -> submit (checks the stored decision, revalidates ownership, creates the request
atomically or returns the existing one).

Products plug in through SUBJECT_RESOLVERS. Adding the card workflow meant adding one
resolver; the proposal, confirmation, idempotency and status handling are shared.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.identity import Identity
from domains.policy_rules import bounce_charge
from mock_api.common import (DEMO_DATE, caller, effective_policy, evidence, fetch_all, fetch_one,
                             jsonable, pool, system)

router = APIRouter(prefix="/service", dependencies=[Depends(system("service"))])

PROPOSAL_TTL_MINUTES = 10
# An escalated request is still open: it blocks a duplicate dispute for the same item.
OPEN_STATUSES = ("submitted", "under_review", "escalated")


@dataclass(frozen=True)
class Subject:
    subject_type: str
    subject_id: str
    product_id: str
    product_label: str
    amount: Decimal              # the amount actually contested
    occurred_on: date
    description: str             # what is contested, without figures (shown beside them)
    policy_id: str
    contested: str               # debit | bounce_charge | card_transaction
    item_amount: Decimal         # the underlying debit or transaction


def human_date(d: date) -> str:
    return f"{d.day} {d.strftime('%b %Y')}"


REQUEST_TYPES = {
    "debit": "loan_payment_dispute",
    "bounce_charge": "bounce_charge_dispute",
    "card_transaction": "card_transaction_dispute",
}


async def _loan_payment(customer_id: str, subject_id: str) -> Subject | None:
    row = await fetch_one(
        "select p.id, p.product_id, pr.display_label, p.amount, p.attempted_at::date as d, "
        "p.status, p.reason_code, p.reason_text from payments p "
        "join products pr on pr.id = p.product_id "
        "where p.id = %s and p.customer_id = %s", subject_id, customer_id)
    if row is None:
        return None
    when = human_date(row["d"])
    if row["status"] == "failed":
        pol = await effective_policy("POL-BOUNCE")
        charge = bounce_charge(pol["rule_params"], policy_id=pol["id"], version=pol["version"],
                               reason_code=row["reason_code"])
        reason = (row["reason_text"] or "failed").split(": ")[-1]
        if charge.eligible:
            # The installment was collected on retry; what the customer contests is the
            # charge levied for the failure.
            return Subject("loan_payment", row["id"], row["product_id"], row["display_label"],
                           charge.total, row["d"],
                           f"Bounce charge for the failed debit of {when} ({reason})",
                           "POL-DISPUTE", "bounce_charge", row["amount"])
        desc = f"Failed loan debit of {when} ({reason})"
    else:
        desc = f"Loan debit of {when}"
    return Subject("loan_payment", row["id"], row["product_id"], row["display_label"],
                   row["amount"], row["d"], desc, "POL-DISPUTE", "debit", row["amount"])


async def _card_transaction(customer_id: str, subject_id: str) -> Subject | None:
    row = await fetch_one(
        "select t.id, t.product_id, pr.display_label, t.amount, t.posted_at::date as d, t.merchant "
        "from card_transactions t join products pr on pr.id = t.product_id "
        "where t.id = %s and t.customer_id = %s", subject_id, customer_id)
    if row is None:
        return None
    desc = f"Card transaction at {row['merchant']} on {human_date(row['d'])}"
    return Subject("card_transaction", row["id"], row["product_id"], row["display_label"],
                   row["amount"], row["d"], desc, "POL-CARD-DISPUTE", "card_transaction",
                   row["amount"])


SUBJECT_RESOLVERS: dict[str, Callable[[str, str], Awaitable[Subject | None]]] = {
    "loan_payment": _loan_payment,
    "card_transaction": _card_transaction,
}
SubjectType = Literal["loan_payment", "card_transaction"]


async def resolve(customer_id: str, subject_type: str, subject_id: str) -> Subject:
    resolver = SUBJECT_RESOLVERS.get(subject_type)
    subject = await resolver(customer_id, subject_id) if resolver else None
    if subject is None:
        raise HTTPException(404, "subject not found")
    return subject


def _request_view(row: dict[str, Any]) -> dict[str, Any]:
    # opened_on is the business date of the demo world; created_at stays the real audit time.
    return jsonable({
        "request_id": row["id"], "request_type": row["request_type"], "status": row["status"],
        "product_id": row["product_id"], "subject_type": row["subject_type"],
        "subject_id": row["subject_id"], "amount": row["amount"], "opened_on": DEMO_DATE,
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "escalated_on": DEMO_DATE if row.get("escalated_at") else None,
    })


class PrepareBody(BaseModel):
    subject_type: SubjectType
    subject_id: str = Field(min_length=4, max_length=64)
    reason: str = Field(min_length=3, max_length=300)


@router.post("/disputes/prepare")
async def prepare_dispute(body: PrepareBody, who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    subject = await resolve(who.customer_id, body.subject_type, body.subject_id)
    policy = await effective_policy(subject.policy_id)
    window = int(policy["rule_params"].get("window_days", 60))
    age = (DEMO_DATE - subject.occurred_on).days
    if age > window:
        raise HTTPException(422, f"outside_window: disputes must be raised within {window} days")

    existing = await fetch_one(
        "select * from service_requests where customer_id = %s and subject_type = %s and "
        "subject_id = %s and status = any(%s) order by created_at desc limit 1",
        who.customer_id, subject.subject_type, subject.subject_id, list(OPEN_STATUSES))
    ev = [evidence(subject.subject_type, subject.subject_id),
          evidence("policy", policy["id"], policy["version"], policy["valid_from"])]
    if existing:
        return {"proposal": None, "existing_request": _request_view(existing), "evidence": ev}

    proposal_id = f"prp_{secrets.token_hex(6)}"
    async with pool.connection() as conn, conn.transaction():
        # One active proposal per session: a new target supersedes any earlier one.
        await conn.execute(
            "update proposals set status = 'expired' where session_id = %s and status = 'pending'",
            (who.session_id,))
        cur = await conn.execute(
            "insert into proposals (id, customer_id, session_id, product_id, subject_type, "
            "subject_id, reason, amount, status, idempotency_key, expires_at) values "
            "(%s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s, "
            f"now() + interval '{PROPOSAL_TTL_MINUTES} minutes') returning expires_at",
            (proposal_id, who.customer_id, who.session_id, subject.product_id,
             subject.subject_type, subject.subject_id, body.reason, subject.amount,
             uuid.uuid4().hex))
        expires_at = (await cur.fetchone())["expires_at"]

    return {
        "proposal": jsonable({
            "proposal_id": proposal_id, "status": "pending", "requires_confirmation": True,
            "subject_type": subject.subject_type, "subject_id": subject.subject_id,
            "product_label": subject.product_label, "amount": subject.amount,
            "contested": subject.contested, "item_amount": subject.item_amount,
            "occurred_on": subject.occurred_on, "description": subject.description,
            "reason": body.reason, "expires_at": expires_at,
            "resolution": policy["clause"],
        }),
        "existing_request": None,
        "evidence": ev,
    }


class DecisionBody(BaseModel):
    decision: Literal["confirm", "cancel"]
    source: Literal["button", "voice", "text"]


@router.post("/proposals/{proposal_id}/decision")
async def record_decision(proposal_id: str, body: DecisionBody,
                          who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    """Record the customer's decision. Called by the API on an authenticated customer action."""
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "select status, expires_at < now() as expired from proposals where id = %s and "
            "customer_id = %s and session_id = %s for update",
            (proposal_id, who.customer_id, who.session_id))
        row = await cur.fetchone()
        if row is None:
            raise HTTPException(404, "proposal not found")
        target = "confirmed" if body.decision == "confirm" else "cancelled"
        if row["status"] == target:  # repeat click is harmless
            return {"proposal_id": proposal_id, "status": target, "changed": False}
        if row["status"] != "pending":
            raise HTTPException(409, f"proposal_{row['status']}")
        if row["expired"]:
            await conn.execute("update proposals set status = 'expired' where id = %s", (proposal_id,))
            raise HTTPException(409, "proposal_expired")
        await conn.execute(
            "update proposals set status = %s, decision_source = %s, decided_at = now() where id = %s",
            (target, body.source, proposal_id))
    return {"proposal_id": proposal_id, "status": target, "changed": True}


@router.post("/disputes/{proposal_id}/submit")
async def submit_dispute(proposal_id: str, who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "select * from proposals where id = %s and customer_id = %s for update",
            (proposal_id, who.customer_id))
        prop = await cur.fetchone()
        if prop is None:
            raise HTTPException(404, "proposal not found")
        if prop["status"] == "submitted":
            cur = await conn.execute("select * from service_requests where proposal_id = %s",
                                     (proposal_id,))
            return {"request": _request_view(await cur.fetchone()), "created": False,
                    "evidence": [evidence("service", "service-requests")]}
        if prop["status"] != "confirmed":
            raise HTTPException(409, "not_confirmed: the customer has not confirmed this request"
                                if prop["status"] == "pending" else f"proposal_{prop['status']}")

        # Revalidate ownership at submission time.
        subject = await resolve(who.customer_id, prop["subject_type"], prop["subject_id"])
        request_type = REQUEST_TYPES[subject.contested]
        cur = await conn.execute(
            "insert into service_requests (id, customer_id, proposal_id, request_type, product_id, "
            "subject_type, subject_id, amount, status, idempotency_key) values "
            "(%s, %s, %s, %s, %s, %s, %s, %s, 'submitted', %s) "
            "on conflict (customer_id, idempotency_key) do nothing returning *",
            (f"SR-{DEMO_DATE.year}-{secrets.token_hex(3).upper()}", who.customer_id, proposal_id,
             request_type, prop["product_id"], prop["subject_type"], prop["subject_id"],
             prop["amount"], prop["idempotency_key"]))
        row = await cur.fetchone()
        created = row is not None
        if row is None:
            cur = await conn.execute(
                "select * from service_requests where customer_id = %s and idempotency_key = %s",
                (who.customer_id, prop["idempotency_key"]))
            row = await cur.fetchone()
        await conn.execute("update proposals set status = 'submitted' where id = %s", (proposal_id,))
    return {"request": _request_view(row), "created": created,
            "evidence": [evidence("service", row["id"])]}


@router.get("/requests")
async def list_requests(who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    rows = await fetch_all(
        "select * from service_requests where customer_id = %s order by created_at desc limit 20",
        who.customer_id)
    return {"requests": [_request_view(r) for r in rows],
            "evidence": [evidence("service", "service-requests")]}


class EscalateBody(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@router.post("/requests/{request_id}/escalate")
async def escalate_request(request_id: str, body: EscalateBody,
                           who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    """Flag one of the caller's open requests for a senior case handler.

    Needs no proposal: it changes no money and files nothing new, only the status of a
    request the customer already owns. Ownership is checked here, the update runs under a
    row lock, and repeating it returns the request unchanged (escalated: false).
    """
    pol = await effective_policy("POL-ESCALATE")
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "select * from service_requests where id = %s and customer_id = %s for update",
            (request_id, who.customer_id))
        row = await cur.fetchone()
        if row is None:
            raise HTTPException(404, "request not found")
        escalated = row["status"] != "escalated"
        if escalated:
            if row["status"] not in OPEN_STATUSES:
                raise HTTPException(409, f"request_{row['status']}: only open requests can be escalated")
            cur = await conn.execute(
                "update service_requests set status = 'escalated', escalated_at = now(), "
                "escalation_reason = %s, updated_at = now() where id = %s returning *",
                (body.reason, request_id))
            row = await cur.fetchone()
    return {
        "request": _request_view(row),
        "escalated": escalated,
        "resolution": pol["clause"],
        "evidence": [evidence("service", request_id),
                     evidence("policy", pol["id"], pol["version"], pol["valid_from"])],
    }


@router.get("/requests/{request_id}")
async def get_request(request_id: str, who: Annotated[Identity, Depends(caller)]) -> dict[str, Any]:
    row = await fetch_one("select * from service_requests where id = %s and customer_id = %s",
                          request_id, who.customer_id)
    if row is None:
        raise HTTPException(404, "request not found")
    return {"request": _request_view(row), "evidence": [evidence("service", request_id)]}
