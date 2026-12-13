"""FastAPI: demo identity, room credentials, session state and customer views.

Reached by the browser only through the Next.js server (same-origin /api rewrite); the
API port itself is not published on the host.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Annotated, Any, Literal

import httpx
import jwt
from fastapi import Cookie, Depends, FastAPI, HTTPException, Response
from livekit import api as lkapi
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from .config import settings
from .decisions import record_decision
from .identity import IDENTITY_HEADER, Identity, issue_internal_token
from .registry import PROFILES, allowed_grants, unavailable_capabilities

log = logging.getLogger("finserve.api")

COOKIE = "fs_session"
SESSION_TTL = timedelta(hours=8)
ROOM_TOKEN_TTL = timedelta(minutes=15)
TOPIC_DECISION = "finserve.decision"
REQUEST_ID_RE = re.compile(r"^SR-\d{4}-[0-9A-F]{6}$")

# Server-defined demo accounts. The browser picks a key; the server decides identity and
# profile. Disabled unless DEMO_MODE=true.
DEMO_ACCOUNTS: dict[str, dict[str, str]] = {
    "priya": {"customer_id": "cus_A7k2p9", "profile": "loan_full"},
    "arjun": {"customer_id": "cus_B3n8r5", "profile": "loan_cards"},
    "neha": {"customer_id": "cus_C9v4s2", "profile": "policy_only"},
}

pool = AsyncConnectionPool(settings().database_url, min_size=1, max_size=10, open=False,
                           kwargs={"row_factory": dict_row})


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await pool.open()
    yield
    await pool.close()


app = FastAPI(title="FinServe API", lifespan=lifespan)


class WebSession(BaseModel):
    customer_id: str
    profile: str
    session_id: str


def _encode(ws: WebSession) -> str:
    cfg = settings()
    now = int(time.time())
    return jwt.encode(
        {**ws.model_dump(), "iat": now, "exp": now + int(SESSION_TTL.total_seconds())},
        cfg.session_secret, algorithm="HS256",
    )


def current(fs_session: Annotated[str | None, Cookie()] = None) -> WebSession:
    if not fs_session:
        raise HTTPException(401, "not signed in")
    try:
        claims = jwt.decode(fs_session, settings().session_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "session expired") from exc
    return WebSession(**{k: claims[k] for k in ("customer_id", "profile", "session_id")})


async def fetch_all(sql: str, *params: Any) -> list[dict[str, Any]]:
    async with pool.connection() as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchall()


# -- demo identity -----------------------------------------------------------------------

class LoginBody(BaseModel):
    account: Literal["priya", "arjun", "neha"]


@app.post("/api/demo/login")
async def demo_login(body: LoginBody, response: Response) -> dict[str, Any]:
    if not settings().demo_mode:
        raise HTTPException(404)
    account = DEMO_ACCOUNTS[body.account]
    if account["profile"] not in PROFILES:
        raise HTTPException(500, "demo profile misconfigured")
    ws = WebSession(customer_id=account["customer_id"], profile=account["profile"],
                    session_id=f"ses_{secrets.token_hex(8)}")
    response.set_cookie(COOKIE, _encode(ws), httponly=True, samesite="lax",
                        max_age=int(SESSION_TTL.total_seconds()))
    return {"profile": ws.profile}


@app.post("/api/logout")
async def logout(response: Response) -> dict[str, bool]:
    response.delete_cookie(COOKIE)
    return {"ok": True}


# -- sessions and room credentials -------------------------------------------------------

@app.post("/api/sessions")
async def create_session(ws: Annotated[WebSession, Depends(current)]) -> dict[str, Any]:
    """Create or resume this browser session's private room and return connection details."""
    cfg = settings()
    if not (cfg.livekit_url and cfg.livekit_api_key and cfg.livekit_api_secret):
        raise HTTPException(503, "LiveKit is not configured")

    rows = await fetch_all("select room_name from sessions where id = %s and customer_id = %s",
                           ws.session_id, ws.customer_id)
    if rows:
        room_name = rows[0]["room_name"]
        await fetch_all("update sessions set updated_at = now() where id = %s returning id",
                        ws.session_id)
    else:
        room_name = f"fs_{secrets.token_hex(10)}"  # opaque: no customer data in room names
        await fetch_all(
            "insert into sessions (id, customer_id, profile, room_name) values (%s, %s, %s, %s) "
            "returning id",
            ws.session_id, ws.customer_id, ws.profile, room_name,
        )

    participant_identity = f"web_{ws.session_id[-12:]}"
    dispatch_metadata = json.dumps({
        "session_id": ws.session_id,
        "customer_id": ws.customer_id,
        "profile": ws.profile,
        "participant_identity": participant_identity,
    })
    token = (
        lkapi.AccessToken(cfg.livekit_api_key, cfg.livekit_api_secret)
        .with_identity(participant_identity)
        .with_name("Customer")
        .with_ttl(ROOM_TOKEN_TTL)
        .with_grants(lkapi.VideoGrants(
            room_join=True, room=room_name, can_publish=True, can_subscribe=True,
            can_publish_data=True, can_publish_sources=["microphone"],
            can_update_own_metadata=False,
        ))
        .with_room_config(lkapi.RoomConfiguration(
            agents=[lkapi.RoomAgentDispatch(agent_name=cfg.agent_name, metadata=dispatch_metadata)],
        ))
        .to_jwt()
    )
    return {
        "server_url": cfg.livekit_url,
        "participant_token": token,
        "room_name": room_name,
        "session_id": ws.session_id,
    }


# -- authorized actions ------------------------------------------------------------------

class DecisionBody(BaseModel):
    decision: Literal["confirm", "cancel"]


def _identity(ws: WebSession) -> Identity:
    return Identity(customer_id=ws.customer_id, session_id=ws.session_id, profile=ws.profile)


@app.post("/api/proposals/{proposal_id}/decision")
async def decide_proposal(proposal_id: str, body: DecisionBody,
                          ws: Annotated[WebSession, Depends(current)]) -> dict[str, Any]:
    """Record the signed-in customer's button decision, then notify the agent worker.

    The decision is stored by the Service Operations system against this customer and
    session; submission checks it there. The notification only tells the worker to follow
    up, so a lost notification never files anything by itself.
    """
    grants = {g.spec.name: g.operations for g in allowed_grants(ws.profile)}
    if "submit_dispute" not in grants.get("service_mcp", set()):
        raise HTTPException(403, "this session is not permitted to file requests")
    result = await record_decision(_identity(ws), proposal_id, body.decision, "button")
    if not result.ok:
        raise HTTPException(result.http_status, result.error)
    # A repeated click records nothing new, so the worker is not asked to follow up twice.
    notified = result.changed and await _notify_worker(
        ws, {"proposal_id": proposal_id, "status": result.status, "session_id": ws.session_id})
    return {"proposal_id": proposal_id, "status": result.status, "notified": notified,
            "changed": result.changed}


async def _notify_worker(ws: WebSession, payload: dict[str, Any]) -> bool:
    cfg = settings()
    rows = await fetch_all("select room_name from sessions where id = %s and customer_id = %s",
                           ws.session_id, ws.customer_id)
    if not rows or not cfg.livekit_url:
        return False
    try:
        async with lkapi.LiveKitAPI(cfg.livekit_url, cfg.livekit_api_key, cfg.livekit_api_secret) as lk:
            await lk.room.send_data(lkapi.SendDataRequest(
                room=rows[0]["room_name"], data=json.dumps(payload).encode(),
                kind=lkapi.DataPacket.Kind.RELIABLE, topic=TOPIC_DECISION))
        return True
    except Exception:  # the decision is stored; the customer can still ask the agent to file
        log.warning("could not notify the agent worker", exc_info=True)
        return False


@app.get("/api/requests/{request_id}")
async def get_request(request_id: str, ws: Annotated[WebSession, Depends(current)]) -> dict[str, Any]:
    """Read one of the signed-in customer's service requests."""
    if not REQUEST_ID_RE.fullmatch(request_id):
        raise HTTPException(404, "request not found")
    cfg = settings()
    headers = {IDENTITY_HEADER: issue_internal_token(_identity(ws), cfg.internal_token_secret)}
    try:
        async with httpx.AsyncClient(base_url=cfg.mock_api_url, timeout=5) as client:
            res = await client.get(f"/service/requests/{request_id}", headers=headers)
    except httpx.HTTPError as exc:
        raise HTTPException(503, "service operations unavailable") from exc
    if res.status_code == 404:
        raise HTTPException(404, "request not found")
    if res.status_code != 200:
        raise HTTPException(503, "service operations unavailable")
    return res.json()["request"]


# -- customer views ----------------------------------------------------------------------

@app.get("/api/dashboard")
async def dashboard(ws: Annotated[WebSession, Depends(current)]) -> dict[str, Any]:
    customer = await fetch_all(
        "select display_name, email_masked, phone_masked, city from customers where id = %s",
        ws.customer_id,
    )
    if not customer:
        raise HTTPException(404)
    products = await fetch_all(
        "select id, product_type, display_label, status from products where customer_id = %s "
        "order by product_type, id",
        ws.customer_id,
    )
    return {"customer": customer[0], "products": products, "profile": ws.profile,
            "overview": await _overview(ws),
            "unavailable": unavailable_capabilities(ws.profile)}


# Account overview sections: (router, operation that grants it, mock API path, result key).
OVERVIEW_SECTIONS = {
    "loans": ("loan_mcp", "get_loan", "/loans", "loans"),
    "cards": ("card_mcp", "get_card", "/cards", "cards"),
    "requests": ("service_mcp", "get_request", "/service/requests", "requests"),
}


async def _overview(ws: WebSession) -> dict[str, Any]:
    """The same systems and permissions the assistant uses, read in parallel.

    A section appears only when the profile grants it. A failing system marks its own
    section unavailable; the rest of the page still loads.
    """
    cfg = settings()
    grants = {g.spec.name: g.operations for g in allowed_grants(ws.profile)}
    wanted = {name: spec for name, spec in OVERVIEW_SECTIONS.items()
              if spec[1] in grants.get(spec[0], set())}
    headers = {IDENTITY_HEADER: issue_internal_token(_identity(ws), cfg.internal_token_secret)}
    async with httpx.AsyncClient(base_url=cfg.mock_api_url, headers=headers, timeout=4) as client:
        responses = await asyncio.gather(*(client.get(spec[2]) for spec in wanted.values()),
                                         return_exceptions=True)
    overview: dict[str, Any] = {}
    for (name, spec), res in zip(wanted.items(), responses):
        if isinstance(res, httpx.Response) and res.status_code == 200:
            body = res.json()
            overview[name] = {"status": "ok", "items": body[spec[3]],
                              "evidence": body.get("evidence", [])}
        else:
            overview[name] = {"status": "unavailable", "items": [], "evidence": []}
    return overview


@app.get("/api/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
