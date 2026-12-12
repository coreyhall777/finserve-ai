"""Scoped identity passed from the trusted session to internal services.

The model never supplies identity. The router attaches a short-lived signed token as an
HTTP header on every MCP request; MCP servers forward it unchanged to the mock enterprise
APIs, which verify it and enforce resource ownership.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import jwt

IDENTITY_HEADER = "x-finserve-identity"
_AUDIENCE = "finserve-internal"
_ALGORITHM = "HS256"


@dataclass(frozen=True)
class Identity:
    customer_id: str
    session_id: str
    profile: str


def issue_internal_token(identity: Identity, secret: str, ttl_s: int = 120) -> str:
    now = int(time.time())
    claims = {
        "sub": identity.customer_id,
        "sid": identity.session_id,
        "prf": identity.profile,
        "aud": _AUDIENCE,
        "iat": now,
        "exp": now + ttl_s,
    }
    return jwt.encode(claims, secret, algorithm=_ALGORITHM)


def verify_internal_token(token: str, secret: str) -> Identity:
    claims = jwt.decode(token, secret, algorithms=[_ALGORITHM], audience=_AUDIENCE)
    return Identity(customer_id=claims["sub"], session_id=claims["sid"], profile=claims["prf"])
