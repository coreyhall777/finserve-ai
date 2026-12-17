"""Direct MCP and router tests against the running Compose services. No model credentials.

Run inside Compose:  docker compose run --rm --no-deps api pytest tests/test_servers.py
Skipped when the services are not reachable.
"""

from __future__ import annotations

import dataclasses
import os
from decimal import Decimal

import httpx
import psycopg
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from app.config import settings
from app.identity import IDENTITY_HEADER, Identity, issue_internal_token
from app.registry import ROUTERS, Grant, allowed_grants
from app.router import SessionRouter

MOCK_API = os.environ.get("MOCK_API_URL", "http://mock-api:8200")
DATABASE_URL = os.environ.get("DATABASE_URL", "")
PRIYA = Identity(customer_id="cus_A7k2p9", session_id="ses_test_priya", profile="loan_full")
ARJUN = Identity(customer_id="cus_B3n8r5", session_id="ses_test_arjun", profile="loan_cards")
NEHA = Identity(customer_id="cus_C9v4s2", session_id="ses_test_neha", profile="policy_only")


def _reachable() -> bool:
    if not os.environ.get("PAYMENT_MCP_URL"):
        return False
    try:
        httpx.get(f"{MOCK_API}/healthz", timeout=2)
        return True
    except httpx.HTTPError:
        return False


pytestmark = pytest.mark.skipif(not _reachable(), reason="Compose services not running")


@pytest.fixture(scope="module", autouse=True)
def test_sessions():
    """Proposals reference sessions, as they do for real conversations."""
    customers = [w.customer_id for w in (PRIYA, ARJUN, NEHA)]
    with psycopg.connect(DATABASE_URL) as conn:
        # Disputes are state; start each run clean for these customers (demo reset does too).
        conn.execute("delete from service_requests where customer_id = any(%s)", (customers,))
        conn.execute("delete from proposals where customer_id = any(%s)", (customers,))
        for who in (PRIYA, ARJUN, NEHA):
            conn.execute(
                "insert into sessions (id, customer_id, profile, room_name) values (%s, %s, %s, %s) "
                "on conflict (id) do nothing",
                (who.session_id, who.customer_id, who.profile, f"test_{who.session_id}"))
    yield


@pytest.fixture(autouse=True)
def no_latency():
    for domain in ("crm", "loans", "payments", "policy", "service", "cards"):
        httpx.put(f"{MOCK_API}/_faults/{domain}", json={"delay_ms": 0}, timeout=5)
    yield
    httpx.delete(f"{MOCK_API}/_faults", timeout=5)


def router_for(identity: Identity, timeout_s: float | None = None) -> SessionRouter:
    grants = allowed_grants(identity.profile)
    if timeout_s is not None:
        grants = [Grant(dataclasses.replace(g.spec, timeout_s=timeout_s), g.operations) for g in grants]
    r = SessionRouter(identity, grants, token_secret=settings().internal_token_secret,
                      turn_deadline_s=8.0)
    r.begin_turn()
    return r


async def op(r: SessionRouter, router: str, operation: str, **arguments) -> dict:
    """Discover then call, as the model must."""
    if router not in r.current.discovered:
        found = await r.handle(router, {"action": "list_tools"})
        assert found["outcome"] == "ok", found
    return await r.handle(router, {"action": "call_tool", "tool_name": operation,
                                   "arguments": arguments})


def token(who: Identity) -> dict[str, str]:
    return {IDENTITY_HEADER: issue_internal_token(who, settings().internal_token_secret)}


# -- catalogs --------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(ROUTERS))
async def test_each_server_exposes_exactly_its_catalog(name):
    async with Client(StreamableHttpTransport(ROUTERS[name].url)) as client:
        tools = await client.list_tools()
    assert {t.name for t in tools} == set(ROUTERS[name].operations)
    for t in tools:
        assert t.description and len(t.description) > 40
        assert "customer_id" not in t.inputSchema.get("properties", {})


# -- payments ----------------------------------------------------------------------------

async def test_failed_payments_last_six_months():
    result = await op(router_for(PRIYA), "payment_mcp", "list_payments", status="failed", months=6)
    assert result["outcome"] == "ok"
    assert sorted(p["reason_code"] for p in result["data"]) == ["R01", "R04"]
    by_code = {p["reason_code"]: p for p in result["data"]}
    assert by_code["R01"]["retry"]["status"] == "success"
    assert by_code["R01"]["retry"]["attempted_at"].startswith("2026-09-12")
    assert by_code["R01"]["bounce_charge"]["applies"] is True
    assert by_code["R01"]["bounce_charge"]["total"] == "590.00"
    assert by_code["R04"]["retry"]["attempted_at"].startswith("2026-10-13")
    assert by_code["R04"]["bounce_charge"]["applies"] is False


async def test_successful_empty_period():
    result = await op(router_for(PRIYA), "payment_mcp", "list_payments", status="failed", months=1)
    assert result["outcome"] == "empty" and result["data"] == []


# -- loans -------------------------------------------------------------------------------

async def test_get_loans_lists_both_loans():
    result = await op(router_for(PRIYA), "loan_mcp", "get_loan")
    loans = {l["product_id"]: l for l in result["data"]}
    assert set(loans) == {"ln_P4x8q2", "ln_H2m6t1"}
    assert loans["ln_P4x8q2"]["emi"] == "15810.24"
    assert loans["ln_P4x8q2"]["next_due_date"] == "2027-01-05"


async def test_compare_emi_returns_documented_rate_reset():
    result = await op(router_for(PRIYA), "loan_mcp", "compare_emi", product_id="ln_P4x8q2")
    c = result["data"][0]
    assert (c["previous"]["scheduled_emi"], c["current"]["scheduled_emi"]) == ("15653.41", "15810.24")
    assert c["difference"] == "156.83"
    assert c["cause"]["event_type"] == "rate_reset"
    assert (c["cause"]["old_rate"], c["cause"]["new_rate"]) == ("11.50", "12.25")
    assert c["policy"]["id"] == "POL-RATE-RESET"
    assert {e["source"] for e in result["evidence"]} == {"loans", "policy"}


async def test_compare_emi_without_change_has_no_cause():
    result = await op(router_for(PRIYA), "loan_mcp", "compare_emi", product_id="ln_H2m6t1")
    assert result["data"][0]["difference"] == "0.00" and result["data"][0]["cause"] is None


async def test_compare_emi_all_loans_puts_changed_first():
    data = (await op(router_for(PRIYA), "loan_mcp", "compare_emi"))["data"]
    assert [c["product_id"] for c in data] == ["ln_P4x8q2", "ln_H2m6t1"]
    assert data[0]["cause"]["event_type"] == "rate_reset"


async def test_prepayment_simulation_floating_loan():
    result = await op(router_for(PRIYA), "loan_mcp", "simulate_prepayment",
                      product_id="ln_P4x8q2", amount=50000)
    s = result["data"]
    assert s["eligible"] and s["charges"]["total_charges"] == "0.00"
    assert s["reduce_emi"]["gross_interest_saved"] == "8863.05"
    assert s["reduce_tenure"]["months_saved"] == 4
    assert s["checks"] == {"principal_reconciles": True, "closes_at_zero": True}
    assert any(e["id"] == "POL-PREPAY" and e["version"] == 2 for e in result["evidence"])


async def test_prepayment_on_fixed_loan_deducts_policy_charge():
    s = (await op(router_for(PRIYA), "loan_mcp", "simulate_prepayment",
                  product_id="ln_H2m6t1", amount=20000))["data"]
    assert s["charges"]["total_charges"] == "472.00"  # 2% of 20,000 + 18% GST
    gross = Decimal(s["reduce_tenure"]["gross_interest_saved"])
    assert Decimal(s["reduce_tenure"]["net_savings"]) == gross - Decimal("472.00")


async def test_prepayment_full_balance_is_redirected_to_foreclosure():
    result = await op(router_for(PRIYA), "loan_mcp", "simulate_prepayment",
                      product_id="ln_P4x8q2", amount=500000)
    assert result["outcome"] == "server_error" and "payoff_required" in result["detail"]


async def test_foreclosure_quotes_for_all_loans():
    quotes = (await op(router_for(PRIYA), "loan_mcp", "get_foreclosure_quote"))["data"]
    by_loan = {q["product_id"]: q["charge_free"] for q in quotes}
    assert by_loan == {"ln_P4x8q2": True, "ln_H2m6t1": False}


async def test_foreclosure_quotes():
    r = router_for(PRIYA)
    floating = (await op(r, "loan_mcp", "get_foreclosure_quote", product_id="ln_P4x8q2"))["data"][0]
    assert floating["eligible"] and floating["charge_free"]
    assert Decimal(floating["total_payoff"]) == (Decimal(floating["outstanding_principal"])
                                                 + Decimal(floating["accrued_interest"]))
    fixed = (await op(r, "loan_mcp", "get_foreclosure_quote", product_id="ln_H2m6t1"))["data"][0]
    assert fixed["eligible"] and not fixed["charge_free"]
    assert fixed["installments_until_charge_free"] == 14


# -- policy ------------------------------------------------------------------------------

async def test_policy_search_finds_instructions_not_records():
    result = await op(router_for(PRIYA), "policy_mcp", "search_policy",
                      query="how do I check a failed payment")
    assert result["data"][0]["policy_id"] == "POL-PAY-HELP"


async def test_policy_search_returns_only_effective_versions():
    result = await op(router_for(PRIYA), "policy_mcp", "search_policy",
                      query="part-prepayment charges", product_type="personal_loan")
    prepay = [c for c in result["data"] if c["policy_id"] == "POL-PREPAY"]
    assert [c["version"] for c in prepay] == [2]


async def test_get_terms_effective_and_historical():
    r = router_for(PRIYA)
    current = (await op(r, "policy_mcp", "get_terms", policy_id="POL-FORECLOSE"))["data"]
    old = (await op(r, "policy_mcp", "get_terms", policy_id="POL-FORECLOSE", version=1))["data"]
    assert (current["version"], old["version"]) == (2, 1)


# -- crm and cards -----------------------------------------------------------------------

async def test_crm_profile_and_products():
    r = router_for(ARJUN)
    profile = (await op(r, "crm_mcp", "get_profile"))["data"]
    products = (await op(r, "crm_mcp", "list_products"))["data"]
    assert profile["display_name"] == "Arjun Mehta" and "balance" not in profile
    assert {p["product_type"] for p in products} == {"personal_loan", "credit_card"}


async def test_card_balance_and_latest_transaction():
    r = router_for(ARJUN)
    card = (await op(r, "card_mcp", "get_card"))["data"][0]
    assert card["available_credit"] == "161357.50"
    tx = (await op(r, "card_mcp", "list_transactions", days=30, limit=1))["data"]
    assert tx[0]["merchant"] == "QPY*DIGISTREAM SVCS" and tx[0]["amount"] == "4999.00"


# -- isolation ---------------------------------------------------------------------------

@pytest.mark.parametrize("router, operation, arguments", [
    ("loan_mcp", "get_loan", {"product_id": "ln_Q7w3e9"}),
    ("loan_mcp", "compare_emi", {"product_id": "ln_Q7w3e9"}),
    ("loan_mcp", "simulate_prepayment", {"product_id": "ln_Q7w3e9", "amount": 10000}),
    ("payment_mcp", "list_payments", {"product_id": "ln_Q7w3e9"}),
    ("service_mcp", "prepare_dispute", {"subject_type": "card_transaction",
                                        "subject_id": "ctx_n1p9h2", "reason": "not mine"}),
])
async def test_other_customers_resources_are_not_found(router, operation, arguments):
    result = await op(router_for(PRIYA), router, operation, **arguments)
    assert result["outcome"] == "server_error" and "not_found" in result["detail"]


async def test_call_without_identity_is_refused():
    async with Client(StreamableHttpTransport(ROUTERS["loan_mcp"].url)) as client:
        res = await client.call_tool("get_loan", {}, raise_on_error=False)
    assert res.is_error


async def test_forged_identity_is_refused():
    forged = {IDENTITY_HEADER: issue_internal_token(PRIYA, "not-the-real-secret-0123456789abcdef")}
    async with Client(StreamableHttpTransport(ROUTERS["payment_mcp"].url, headers=forged)) as client:
        res = await client.call_tool("list_payments", {}, raise_on_error=False)
    assert res.is_error


async def test_policy_only_profile_has_no_route_to_records():
    r = router_for(NEHA)
    assert set(r.grants) == {"policy_mcp"}
    result = await r.handle("payment_mcp", {"action": "list_tools"})
    assert result["outcome"] == "not_permitted"


# -- disputes (shared across products) ---------------------------------------------------

async def _failed_september_payment(r: SessionRouter) -> str:
    rows = (await op(r, "payment_mcp", "list_payments", status="failed", months=6))["data"]
    return next(p["payment_id"] for p in rows if p["reason_code"] == "R01")


async def _decide(who: Identity, proposal_id: str, decision: str = "confirm") -> httpx.Response:
    return httpx.post(f"{MOCK_API}/service/proposals/{proposal_id}/decision",
                      json={"decision": decision, "source": "button"}, headers=token(who), timeout=5)


async def test_loan_dispute_requires_confirmation_and_is_repeat_safe():
    r = router_for(PRIYA)
    payment_id = await _failed_september_payment(r)
    prepared = await op(r, "service_mcp", "prepare_dispute", subject_type="loan_payment",
                        subject_id=payment_id, reason="My account had enough balance that day")
    proposal = prepared["data"]["proposal"]
    # An insufficient-funds failure was collected on retry: the bounce charge is contested.
    assert proposal["requires_confirmation"] and proposal["contested"] == "bounce_charge"
    assert proposal["amount"] == "590.00" and proposal["item_amount"] == "15653.41"
    assert proposal["description"] == "Bounce charge for the failed debit of 5 Sep 2026 (insufficient funds)"

    blocked = await op(r, "service_mcp", "submit_dispute", proposal_id=proposal["proposal_id"])
    assert blocked["outcome"] == "server_error" and "not_confirmed" in blocked["detail"]

    assert (await _decide(PRIYA, proposal["proposal_id"])).status_code == 200
    assert (await _decide(PRIYA, proposal["proposal_id"])).status_code == 200  # double click

    first = await op(r, "service_mcp", "submit_dispute", proposal_id=proposal["proposal_id"])
    again = await op(r, "service_mcp", "submit_dispute", proposal_id=proposal["proposal_id"])
    assert first["data"]["created"] is True and again["data"]["created"] is False
    filed_request = first["data"]["request"]
    assert filed_request["request_type"] == "bounce_charge_dispute"
    assert filed_request["amount"] == "590.00" and filed_request["opened_on"] == "2026-12-10"
    assert first["data"]["request"]["request_id"] == again["data"]["request"]["request_id"]

    status = await op(r, "service_mcp", "get_request",
                      request_id=first["data"]["request"]["request_id"])
    assert status["data"]["status"] == "submitted"

    # Disputing the same payment again returns the open request instead of a duplicate.
    repeat = await op(r, "service_mcp", "prepare_dispute", subject_type="loan_payment",
                      subject_id=payment_id, reason="again")
    assert repeat["data"]["proposal"] is None
    assert repeat["data"]["existing_request"]["request_id"] == first["data"]["request"]["request_id"]

    with psycopg.connect(DATABASE_URL) as conn:
        count = conn.execute("select count(*) from service_requests where subject_id = %s",
                             (payment_id,)).fetchone()[0]
    assert count == 1


async def test_dispute_outside_policy_window_is_rejected():
    from datetime import date
    from db.seed import _pid
    april_failure = _pid("ln_H2m6t1", date(2026, 4, 10), "orig")  # 244 days old, window is 120
    result = await op(router_for(PRIYA), "service_mcp", "prepare_dispute",
                      subject_type="loan_payment", subject_id=april_failure, reason="old debit")
    assert result["outcome"] == "server_error" and "outside_window" in result["detail"]


async def test_new_target_supersedes_pending_proposal():
    r = router_for(PRIYA)
    rows = (await op(r, "payment_mcp", "list_payments", status="failed", months=6))["data"]
    october = next(p["payment_id"] for p in rows if p["reason_code"] == "R04")
    first = (await op(r, "service_mcp", "prepare_dispute", subject_type="loan_payment",
                      subject_id=october, reason="bank error"))["data"]["proposal"]
    r.begin_turn()
    second = (await op(r, "service_mcp", "prepare_dispute", subject_type="loan_payment",
                       subject_id=october, reason="bank error, amount question"))["data"]["proposal"]
    resp = await _decide(PRIYA, first["proposal_id"])
    assert resp.status_code == 409 and "expired" in resp.text
    assert (await _decide(PRIYA, second["proposal_id"], "cancel")).status_code == 200


async def test_card_dispute_reuses_the_same_service():
    r = router_for(ARJUN)
    tx = (await op(r, "card_mcp", "list_transactions", limit=1))["data"][0]
    prepared = (await op(r, "service_mcp", "prepare_dispute", subject_type="card_transaction",
                         subject_id=tx["transaction_id"], reason="I don't recognise this"))["data"]
    proposal = prepared["proposal"]
    assert proposal["product_label"] == "Platinum Card ••9012" and proposal["amount"] == "4999.00"
    assert "temporary credit" in proposal["resolution"]
    assert (await _decide(ARJUN, proposal["proposal_id"])).status_code == 200
    filed = await op(r, "service_mcp", "submit_dispute", proposal_id=proposal["proposal_id"])
    assert filed["data"]["request"]["request_type"] == "card_transaction_dispute"


async def test_read_only_profile_cannot_prepare_disputes():
    who = dataclasses.replace(PRIYA, profile="read_only")
    r = router_for(who)
    catalog = await r.handle("service_mcp", {"action": "list_tools"})
    assert [o["name"] for o in catalog["operations"]] == ["get_request"]
    result = await r.handle("service_mcp", {"action": "call_tool", "tool_name": "prepare_dispute",
                                            "arguments": {}})
    assert result["outcome"] == "not_permitted"


# -- escalation ------------------------------------------------------------------------

async def _open_request(r: SessionRouter, who: Identity) -> dict:
    """An open dispute for Priya's October failure (no other test files that one)."""
    rows = (await op(r, "payment_mcp", "list_payments", status="failed", months=6))["data"]
    october = next(p["payment_id"] for p in rows if p["reason_code"] == "R04")
    prepared = (await op(r, "service_mcp", "prepare_dispute", subject_type="loan_payment",
                         subject_id=october, reason="The bank timed out, not me"))["data"]
    if prepared["existing_request"]:
        return prepared["existing_request"]
    proposal_id = prepared["proposal"]["proposal_id"]
    assert (await _decide(who, proposal_id)).status_code == 200
    filed = await op(r, "service_mcp", "submit_dispute", proposal_id=proposal_id)
    return filed["data"]["request"]


async def test_escalation_flags_an_open_request_and_is_repeat_safe():
    r = router_for(PRIYA)
    request = await _open_request(r, PRIYA)
    request_id = request["request_id"]
    assert request["status"] in ("submitted", "escalated")

    first = await op(r, "service_mcp", "escalate_request", request_id=request_id,
                     reason="Nobody has contacted me")
    assert first["outcome"] == "ok" and first["data"]["request"]["status"] == "escalated"
    assert first["data"]["request"]["escalated_on"] == "2026-12-10"
    assert "2 working days" in first["data"]["resolution"]
    assert {e["source"] for e in first["evidence"]} == {"service", "policy"}

    again = await op(r, "service_mcp", "escalate_request", request_id=request_id,
                     reason="A second, different reason")
    assert again["data"]["request"]["status"] == "escalated"
    assert again["data"]["escalated"] is False  # nothing changed the second time

    assert (await op(r, "service_mcp", "get_request", request_id=request_id))["data"]["status"] == "escalated"

    # An escalated request is still open: the same item cannot be disputed twice.
    repeat = await op(r, "service_mcp", "prepare_dispute", subject_type="loan_payment",
                      subject_id=request["subject_id"], reason="again")
    assert repeat["data"]["proposal"] is None
    assert repeat["data"]["existing_request"]["request_id"] == request_id

    with psycopg.connect(DATABASE_URL) as conn:
        reason = conn.execute("select escalation_reason from service_requests where id = %s",
                              (request_id,)).fetchone()[0]
    assert reason == "Nobody has contacted me"  # the first reason is kept


async def test_other_customer_cannot_escalate_a_request():
    request = await _open_request(router_for(PRIYA), PRIYA)
    result = await op(router_for(ARJUN), "service_mcp", "escalate_request",
                      request_id=request["request_id"], reason="hostile attempt")
    assert result["outcome"] == "server_error" and "not_found" in result["detail"]
    missing = await op(router_for(PRIYA), "service_mcp", "escalate_request",
                       request_id="SR-2026-FFFFFF", reason="no such request")
    assert missing["outcome"] == "server_error" and "not_found" in missing["detail"]
    with psycopg.connect(DATABASE_URL) as conn:
        reason = conn.execute("select escalation_reason from service_requests where id = %s",
                              (request["request_id"],)).fetchone()[0]
    assert reason != "hostile attempt"


async def test_escalation_needs_a_reason_and_a_granting_profile():
    r = router_for(PRIYA)
    short = await op(r, "service_mcp", "escalate_request", request_id="SR-2026-ABCDEF", reason="no")
    assert short["outcome"] == "invalid_arguments"

    read_only = router_for(dataclasses.replace(PRIYA, profile="read_only"))
    result = await read_only.handle("service_mcp", {"action": "call_tool", "tool_name": "escalate_request",
                                                    "arguments": {}})
    assert result["outcome"] == "not_permitted"


async def test_other_customer_cannot_confirm_or_submit():
    r = router_for(PRIYA)
    payment_id = (await op(r, "payment_mcp", "list_payments", status="all", months=1))["data"][0]["payment_id"]
    proposal = (await op(r, "service_mcp", "prepare_dispute", subject_type="loan_payment",
                         subject_id=payment_id, reason="check"))["data"]["proposal"]
    assert (await _decide(ARJUN, proposal["proposal_id"])).status_code == 404
    other = router_for(ARJUN)
    result = await op(other, "service_mcp", "submit_dispute", proposal_id=proposal["proposal_id"])
    assert "not_found" in result["detail"]


# -- faults ------------------------------------------------------------------------------

async def test_slow_backend_times_out_and_is_not_reported_as_empty():
    httpx.put(f"{MOCK_API}/_faults/payments", json={"delay_ms": 4000}, timeout=5)
    result = await op(router_for(PRIYA, timeout_s=1.0), "payment_mcp", "list_payments", status="failed")
    assert result["outcome"] == "timeout" and "data" not in result


async def test_failing_backend_is_a_server_error():
    httpx.put(f"{MOCK_API}/_faults/loans", json={"error_rate": 1.0}, timeout=5)
    result = await op(router_for(PRIYA), "loan_mcp", "get_loan")
    assert result["outcome"] == "server_error" and "upstream_error" in result["detail"]
