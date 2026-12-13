"""Confirmation button path through FastAPI, against the running Compose services.

Run inside Compose:  docker compose run --rm --no-deps api pytest tests/test_api_decisions.py
"""

from __future__ import annotations

import os

import httpx
import psycopg
import pytest

from app.identity import Identity
from tests.test_servers import _reachable, op, router_for

API = os.environ.get("API_URL", "http://api:8000")
DATABASE_URL = os.environ.get("DATABASE_URL", "")
ACCOUNTS = {"priya": ("cus_A7k2p9", "loan_full"), "arjun": ("cus_B3n8r5", "loan_cards"),
            "neha": ("cus_C9v4s2", "policy_only")}


def _api_up() -> bool:
    try:
        return _reachable() and httpx.get(f"{API}/api/healthz", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = pytest.mark.skipif(not _api_up(), reason="Compose services not running")


@pytest.fixture(scope="module", autouse=True)
def clean_disputes():
    customers = [c for c, _ in ACCOUNTS.values()]
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute("delete from service_requests where customer_id = any(%s)", (customers,))
        conn.execute("delete from proposals where customer_id = any(%s)", (customers,))
    yield


def signed_in(account: str) -> tuple[httpx.Client, Identity]:
    client = httpx.Client(base_url=API, timeout=10)
    client.post("/api/demo/login", json={"account": account}).raise_for_status()
    res = client.post("/api/sessions")
    if res.status_code == 503:
        pytest.skip("LiveKit not configured")
    res.raise_for_status()
    customer_id, profile = ACCOUNTS[account]
    return client, Identity(customer_id, res.json()["session_id"], profile)


async def prepare(who: Identity, reason_code: str) -> str:
    r = router_for(who)
    rows = (await op(r, "payment_mcp", "list_payments", status="failed", months=6))["data"]
    payment_id = next(p["payment_id"] for p in rows if p["reason_code"] == reason_code)
    result = await op(r, "service_mcp", "prepare_dispute", subject_type="loan_payment",
                      subject_id=payment_id, reason="I had enough balance that day")
    return result["data"]["proposal"]["proposal_id"]


async def test_button_confirmation_then_filing():
    client, priya = signed_in("priya")
    proposal_id = await prepare(priya, "R01")

    first = client.post(f"/api/proposals/{proposal_id}/decision", json={"decision": "confirm"})
    assert first.status_code == 200 and first.json()["status"] == "confirmed"
    again = client.post(f"/api/proposals/{proposal_id}/decision", json={"decision": "confirm"})
    assert again.status_code == 200 and again.json()["status"] == "confirmed"  # double click
    assert first.json()["changed"] is True
    assert again.json()["changed"] is False and again.json()["notified"] is False

    late_cancel = client.post(f"/api/proposals/{proposal_id}/decision", json={"decision": "cancel"})
    assert late_cancel.status_code == 409 and late_cancel.json()["detail"] == "proposal_confirmed"

    filed = await op(router_for(priya), "service_mcp", "submit_dispute", proposal_id=proposal_id)
    request_id = filed["data"]["request"]["request_id"]
    assert filed["data"]["created"] is True

    view = client.get(f"/api/requests/{request_id}")
    assert view.status_code == 200 and view.json()["status"] == "submitted"

    other, _ = signed_in("arjun")
    assert other.get(f"/api/requests/{request_id}").status_code == 404


async def test_cancel_files_nothing():
    client, priya = signed_in("priya")
    proposal_id = await prepare(priya, "R04")
    res = client.post(f"/api/proposals/{proposal_id}/decision", json={"decision": "cancel"})
    assert res.status_code == 200 and res.json()["status"] == "cancelled"
    blocked = await op(router_for(priya), "service_mcp", "submit_dispute", proposal_id=proposal_id)
    assert blocked["outcome"] == "server_error" and "proposal_cancelled" in blocked["detail"]


async def test_only_the_owning_session_can_decide():
    _, priya = signed_in("priya")
    proposal_id = await prepare(priya, "R04")

    arjun, _ = signed_in("arjun")
    assert arjun.post(f"/api/proposals/{proposal_id}/decision",
                      json={"decision": "confirm"}).status_code == 404

    # Same customer, different browser session: not this session's proposal.
    priya_elsewhere, _ = signed_in("priya")
    assert priya_elsewhere.post(f"/api/proposals/{proposal_id}/decision",
                                json={"decision": "confirm"}).status_code == 404


def test_restricted_profile_and_bad_input():
    neha, _ = signed_in("neha")
    assert neha.post("/api/proposals/prp_0123456789ab/decision",
                     json={"decision": "confirm"}).status_code == 403

    priya, _ = signed_in("priya")
    assert priya.post("/api/proposals/../../x/decision", json={"decision": "confirm"}).status_code == 404
    assert priya.post("/api/proposals/prp_nothex/decision", json={"decision": "confirm"}).status_code == 404
    assert priya.post("/api/proposals/prp_0123456789ab/decision",
                      json={"decision": "approve"}).status_code == 422
    assert priya.get("/api/requests/not-a-reference").status_code == 404

    anonymous = httpx.Client(base_url=API, timeout=10)
    assert anonymous.post("/api/proposals/prp_0123456789ab/decision",
                          json={"decision": "confirm"}).status_code == 401


def test_dashboard_overview_follows_the_profile():
    priya, _ = signed_in("priya")
    body = priya.get("/api/dashboard").json()
    overview = body["overview"]
    assert {l["product_id"] for l in overview["loans"]["items"]} == {"ln_P4x8q2", "ln_H2m6t1"}
    assert "cards" not in overview and overview["requests"]["status"] == "ok"

    arjun, _ = signed_in("arjun")
    overview = arjun.get("/api/dashboard").json()["overview"]
    assert overview["cards"]["items"][0]["product_label"] == "Platinum Card ••9012"
    assert {l["product_id"] for l in overview["loans"]["items"]} == {"ln_Q7w3e9"}

    neha, _ = signed_in("neha")
    body = neha.get("/api/dashboard").json()
    assert body["overview"] == {} and body["unavailable"]
