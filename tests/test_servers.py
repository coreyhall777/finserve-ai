"""Direct MCP and router tests against the running Compose services. No model credentials.

Run inside Compose:  docker compose run --rm --no-deps api pytest tests/test_servers.py
Skipped when the MCP servers are not reachable.
"""

from __future__ import annotations

import dataclasses
import os

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from app.config import settings
from app.identity import IDENTITY_HEADER, Identity, issue_internal_token
from app.registry import ROUTERS, allowed_grants, Grant
from app.router import SessionRouter

PAYMENT_URL = os.environ.get("PAYMENT_MCP_URL", "")
MOCK_API = os.environ.get("MOCK_API_URL", "http://mock-api:8200")
PRIYA = Identity(customer_id="cus_A7k2p9", session_id="ses_test_a", profile="loan_full")
ARJUN = Identity(customer_id="cus_B3n8r5", session_id="ses_test_b", profile="loan_full")


def _reachable() -> bool:
    if not PAYMENT_URL:
        return False
    try:
        httpx.get(f"{MOCK_API}/healthz", timeout=2)
        return True
    except httpx.HTTPError:
        return False


pytestmark = pytest.mark.skipif(not _reachable(), reason="Compose services not running")


def router_for(identity: Identity, timeout_s: float | None = None) -> SessionRouter:
    grants = allowed_grants(identity.profile)
    if timeout_s is not None:
        grants = [Grant(dataclasses.replace(g.spec, timeout_s=timeout_s), g.operations) for g in grants]
    r = SessionRouter(identity, grants, token_secret=settings().internal_token_secret,
                      turn_deadline_s=6.0)
    r.begin_turn()
    return r


@pytest.fixture(autouse=True)
def reset_faults():
    httpx.put(f"{MOCK_API}/_faults/payments", json={"delay_ms": 0}, timeout=5)
    yield
    httpx.delete(f"{MOCK_API}/_faults", timeout=5)


async def test_payment_server_exposes_only_its_own_operations():
    async with Client(StreamableHttpTransport(PAYMENT_URL)) as client:
        names = {t.name for t in await client.list_tools()}
    assert names == set(ROUTERS["payment_mcp"].operations)


async def test_failed_payments_last_six_months():
    r = router_for(PRIYA)
    await r.handle("payment_mcp", {"action": "list_tools"})
    result = await r.handle("payment_mcp", {"action": "call_tool", "tool_name": "list_payments",
                                            "arguments": {"status": "failed", "months": 6}})
    assert result["outcome"] == "ok"
    reasons = sorted(p["reason_code"] for p in result["data"])
    assert reasons == ["R01", "R04"]  # September and October; April is outside the window
    assert all(p["amount"].count(".") == 1 for p in result["data"])  # exact money strings
    assert result["evidence"][0]["source"] == "payments"


async def test_successful_empty_period():
    r = router_for(PRIYA)
    await r.handle("payment_mcp", {"action": "list_tools"})
    result = await r.handle("payment_mcp", {"action": "call_tool", "tool_name": "list_payments",
                                            "arguments": {"status": "failed", "months": 1}})
    assert result["outcome"] == "empty"
    assert result["data"] == []


async def test_other_customers_payment_is_not_visible():
    r = router_for(PRIYA)
    await r.handle("payment_mcp", {"action": "list_tools"})
    listed = await r.handle("payment_mcp", {"action": "call_tool", "tool_name": "list_payments",
                                            "arguments": {"status": "failed"}})
    priya_payment = listed["data"][0]["payment_id"]

    other = router_for(ARJUN)
    await other.handle("payment_mcp", {"action": "list_tools"})
    result = await other.handle("payment_mcp", {"action": "call_tool", "tool_name": "get_payment",
                                                "arguments": {"payment_id": priya_payment}})
    assert result["outcome"] == "server_error"
    assert "not_found" in result["detail"]


async def test_call_without_identity_is_refused():
    async with Client(StreamableHttpTransport(PAYMENT_URL)) as client:
        res = await client.call_tool("list_payments", {"status": "failed"}, raise_on_error=False)
    assert res.is_error


async def test_forged_identity_is_refused():
    forged = issue_internal_token(PRIYA, "not-the-real-secret-0123456789abcdef")
    async with Client(StreamableHttpTransport(PAYMENT_URL, headers={IDENTITY_HEADER: forged})) as client:
        res = await client.call_tool("list_payments", {}, raise_on_error=False)
    assert res.is_error


async def test_slow_backend_times_out_and_is_not_reported_as_empty():
    httpx.put(f"{MOCK_API}/_faults/payments", json={"delay_ms": 4000}, timeout=5)
    r = router_for(PRIYA, timeout_s=1.0)
    await r.handle("payment_mcp", {"action": "list_tools"})
    result = await r.handle("payment_mcp", {"action": "call_tool", "tool_name": "list_payments",
                                            "arguments": {"status": "failed"}})
    assert result["outcome"] == "timeout"
    assert "data" not in result


async def test_failing_backend_is_a_server_error():
    httpx.put(f"{MOCK_API}/_faults/payments", json={"error_rate": 1.0}, timeout=5)
    r = router_for(PRIYA)
    await r.handle("payment_mcp", {"action": "list_tools"})
    result = await r.handle("payment_mcp", {"action": "call_tool", "tool_name": "list_payments",
                                            "arguments": {}})
    assert result["outcome"] == "server_error"
