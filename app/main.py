"""FastAPI: demo identity, room credentials, session state and customer views.

Reached by the browser only through the Next.js server (same-origin /api rewrite); the
API port itself is not published on the host.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Annotated, Any, Literal

import jwt
from fastapi import Cookie, Depends, FastAPI, HTTPException, Response
from livekit import api as lkapi
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from .config import settings
from .registry import PROFILES

COOKIE = "fs_session"
SESSION_TTL = timedelta(hours=8)
ROOM_TOKEN_TTL = timedelta(minutes=15)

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
    return {"customer": customer[0], "products": products, "profile": ws.profile}


@app.get("/api/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
