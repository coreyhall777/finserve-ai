from __future__ import annotations

import asyncio
import os
from collections import Counter

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from app.identity import Identity
from app.registry import Grant, RouterSpec
from app.router import SessionRouter

os.environ.setdefault("TEST_MCP_URL", "http://unused.invalid/mcp")


class FakePaymentsServer:
    """In-memory MCP server whose behavior each test can steer. Counts every request."""

    def __init__(self) -> None:
        self.requests: Counter[str] = Counter()
        self.delay_s = 0.0
        # list_payments raises this ToolError for the next `fail_times` calls, then recovers.
        self.fail_times = 0
        self.fail_message = "upstream_error: status 503"
        self.records: list[dict] = [
            {"payment_id": "pay_a1b2c3d4", "status": "failed", "amount": "15400.00"}
        ]
        server = FastMCP("FakePayments")

        @server.tool
        async def list_payments(status: str = "all", months: int = 6) -> dict:
            """List payments."""
            self.requests["list_payments"] += 1
            if self.delay_s:
                await asyncio.sleep(self.delay_s)
            if self.fail_times > 0:
                self.fail_times -= 1
                raise ToolError(self.fail_message)
            data = [r for r in self.records if status in ("all", r["status"])]
            return {"data": data, "empty": not data, "evidence": [{"source": "payments"}]}

        @server.tool
        async def get_payment(payment_id: str) -> dict:
            """Get one payment."""
            self.requests["get_payment"] += 1
            raise ToolError("not_found: payment not found")

        @server.tool
        async def hidden_admin_op(reason: str = "") -> dict:
            """An operation the profile is never granted."""
            self.requests["hidden_admin_op"] += 1
            return {"data": {"ok": True}, "empty": False, "evidence": []}

        self.server = server

    def factory(self, spec, headers):
        self.requests["connect"] += 1
        return Client(self.server)


SPEC = RouterSpec(
    name="payment_mcp",
    url_env="TEST_MCP_URL",
    description="test payments router",
    operations=frozenset({"list_payments", "get_payment", "hidden_admin_op"}),
    timeout_s=0.5,
)
IDENTITY = Identity(customer_id="cus_A7k2p9", session_id="ses_test", profile="loan_full")


@pytest.fixture
def fake() -> FakePaymentsServer:
    return FakePaymentsServer()


@pytest.fixture
def router(fake: FakePaymentsServer) -> SessionRouter:
    grant = Grant(spec=SPEC, operations=frozenset({"list_payments", "get_payment"}))
    r = SessionRouter(IDENTITY, [grant], token_secret="test-secret-0123456789abcdef0123456789",
                      client_factory=fake.factory, turn_deadline_s=3.0)
    r.begin_turn()
    return r
