from __future__ import annotations

from decimal import Decimal

import pytest
from fastmcp import Client, FastMCP

from app.grounding import CustomerStatements, extract_amounts
from app.registry import Grant, RouterSpec
from app.router import SessionRouter
from tests.conftest import IDENTITY

D = Decimal


@pytest.mark.parametrize("text, expected", [
    ("₹50,000", {D("50000")}),
    ("What if I prepay 50000?", {D("50000")}),
    ("paying ₹20,000 extra", {D("20000")}),
    ("prepay 50k", {D("50000")}),
    ("about 1.5 lakh", {D("150000")}),
    ("Rs. 1,25,000", {D("125000")}),
    ("fifty thousand rupees", {D("50000")}),
    ("one lakh", {D("100000")}),
    ("twenty five thousand", {D("25000")}),
    ("What if I prepay?", set()),
])
def test_extract_amounts(text, expected):
    assert {a for a in extract_amounts(text) if a >= 100} == {e.normalize() for e in expected}


def test_amount_stated_matches_numeric_forms():
    s = CustomerStatements()
    s.observe("₹50,000")
    assert s.amount_stated(50000) and s.amount_stated("50000.00") and s.amount_stated(50000.0)
    assert not s.amount_stated(100000)


async def test_router_rejects_amount_the_customer_never_stated():
    server = FastMCP("Quotes")
    calls = []

    @server.tool
    async def simulate(amount: float) -> dict:
        """Quote."""
        calls.append(amount)
        return {"data": {"amount": amount}, "empty": False, "evidence": []}

    spec = RouterSpec(name="loan_mcp", url_env="TEST_MCP_URL", description="t",
                      operations=frozenset({"simulate"}))
    statements = CustomerStatements()
    r = SessionRouter(IDENTITY, [Grant(spec, spec.operations)],
                      token_secret="test-secret-0123456789abcdef0123456789",
                      client_factory=lambda s, h: Client(server), statements=statements)
    r.begin_turn()
    await r.handle("loan_mcp", {"action": "list_tools"})
    invented = await r.handle("loan_mcp", {"action": "call_tool", "tool_name": "simulate",
                                           "arguments": {"amount": 100000}})
    assert invented["outcome"] == "invalid_arguments" and "Ask them" in invented["detail"]
    assert calls == []

    statements.observe("ok, ₹50,000 then")
    stated = await r.handle("loan_mcp", {"action": "call_tool", "tool_name": "simulate",
                                         "arguments": {"amount": 50000}})
    assert stated["outcome"] == "ok" and calls == [50000]
