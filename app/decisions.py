"""Record a customer's decision on a pending proposal with the Service Operations system.

Used by FastAPI for the confirmation button and by the agent worker for an unambiguous
spoken or typed reply. In both cases the application, not the model, records the decision,
under the signed-in customer's identity and session. Submission later checks it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

import httpx

from .config import settings
from .identity import IDENTITY_HEADER, Identity, issue_internal_token

PROPOSAL_ID_RE = re.compile(r"^prp_[0-9a-f]{12}$")
Source = Literal["button", "voice", "text"]


@dataclass(frozen=True)
class DecisionResult:
    ok: bool
    status: str | None = None       # confirmed | cancelled when ok
    changed: bool = True            # False when the same decision was already recorded
    error: str | None = None        # proposal_expired, proposal_submitted, not_found, unavailable
    http_status: int = 200


async def record_decision(identity: Identity, proposal_id: str, decision: Literal["confirm", "cancel"],
                          source: Source, *, timeout_s: float = 5.0) -> DecisionResult:
    if not PROPOSAL_ID_RE.fullmatch(proposal_id):
        return DecisionResult(False, error="not_found", http_status=404)
    cfg = settings()
    headers = {IDENTITY_HEADER: issue_internal_token(identity, cfg.internal_token_secret)}
    try:
        async with httpx.AsyncClient(base_url=cfg.mock_api_url, timeout=timeout_s) as client:
            res = await client.post(f"/service/proposals/{proposal_id}/decision",
                                    json={"decision": decision, "source": source}, headers=headers)
    except httpx.HTTPError:
        return DecisionResult(False, error="unavailable", http_status=503)
    if res.status_code == 200:
        body = res.json()
        return DecisionResult(True, status=body["status"], changed=body.get("changed", True))
    detail = res.json().get("detail", "") if res.headers.get("content-type", "").startswith(
        "application/json") else ""
    if res.status_code == 404:
        return DecisionResult(False, error="not_found", http_status=404)
    if res.status_code == 409:
        return DecisionResult(False, error=str(detail) or "conflict", http_status=409)
    return DecisionResult(False, error="unavailable", http_status=503)
