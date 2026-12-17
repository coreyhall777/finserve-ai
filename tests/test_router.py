"""Router contract: permission, discovery, validation, outcomes and recording."""

from __future__ import annotations

import asyncio
import dataclasses
import json

import pytest

from app.registry import allowed_grants, UnknownProfile
from app.router import SessionRouter, is_transient
from app.registry import Grant
from tests.conftest import IDENTITY, SPEC

LIST = {"action": "list_tools"}


def call(op: str, **arguments) -> dict:
    return {"action": "call_tool", "tool_name": op, "arguments": arguments}


def outcomes(router: SessionRouter) -> list[tuple]:
    return [(c.router, c.action, c.operation, c.outcome) for c in router.current.calls]


async def test_discovery_returns_only_granted_operations(router, fake):
    result = await router.handle("payment_mcp", LIST)
    assert result["outcome"] == "ok"
    names = {op["name"] for op in result["operations"]}
    assert names == {"list_payments", "get_payment"}  # hidden_admin_op filtered out
    assert outcomes(router) == [("payment_mcp", "list_tools", None, "ok")]


async def test_list_then_call_matches_guide_trace(router, fake):
    await router.handle("payment_mcp", LIST)
    result = await router.handle("payment_mcp", call("list_payments", status="failed", months=6))
    assert result["outcome"] == "ok"
    assert result["data"][0]["payment_id"] == "pay_a1b2c3d4"
    assert result["evidence"] == [{"source": "payments"}]
    assert outcomes(router) == [
        ("payment_mcp", "list_tools", None, "ok"),
        ("payment_mcp", "call_tool", "list_payments", "ok"),
    ]


async def test_call_without_discovery_is_rejected_before_any_request(router, fake):
    result = await router.handle("payment_mcp", call("list_payments", status="failed"))
    assert result["outcome"] == "not_discovered"
    assert fake.requests["list_payments"] == 0
    assert fake.requests["connect"] == 0


async def test_discovery_does_not_carry_into_next_turn(router, fake):
    await router.handle("payment_mcp", LIST)
    router.begin_turn()
    result = await router.handle("payment_mcp", call("list_payments"))
    assert result["outcome"] == "not_discovered"
    assert fake.requests["list_payments"] == 0


async def test_ungranted_operation_is_not_permitted(router, fake):
    await router.handle("payment_mcp", LIST)
    result = await router.handle("payment_mcp", call("hidden_admin_op"))
    assert result["outcome"] == "not_permitted"
    assert fake.requests["hidden_admin_op"] == 0


async def test_unknown_operation_is_rejected(router, fake):
    await router.handle("payment_mcp", LIST)
    result = await router.handle("payment_mcp", call("delete_everything"))
    assert result["outcome"] == "unknown_operation"


async def test_router_not_granted_is_not_permitted(router, fake):
    result = await router.handle("card_mcp", LIST)
    assert result["outcome"] == "not_permitted"
    assert fake.requests["connect"] == 0


@pytest.mark.parametrize(
    "arguments, fragment",
    [
        ({"status": "failed", "customer_id": "cus_B3n8r5"}, "may not include"),
        ({"months": 0}, "months"),
        ({"months": "six"}, "months"),
        ({"bogus": 1}, "unknown arguments"),
        ({"status": "https://evil.example/x"}, "URL"),
    ],
)
async def test_invalid_arguments_never_reach_the_server(router, fake, arguments, fragment):
    await router.handle("payment_mcp", LIST)
    result = await router.handle("payment_mcp", call("list_payments", **arguments))
    assert result["outcome"] == "invalid_arguments"
    assert fragment in result["detail"]
    assert fake.requests["list_payments"] == 0


async def test_empty_result_is_distinct_from_failure(router, fake):
    fake.records = []
    await router.handle("payment_mcp", LIST)
    result = await router.handle("payment_mcp", call("list_payments", status="failed"))
    assert result["outcome"] == "empty"
    assert result["data"] == []


async def test_server_error_is_reported(router, fake):
    await router.handle("payment_mcp", LIST)
    result = await router.handle("payment_mcp", call("get_payment", payment_id="pay_zzzz9999"))
    assert result["outcome"] == "server_error"
    assert "not_found" in result["detail"]


async def test_timeout_is_retried_once_and_both_attempts_recorded(router, fake):
    await router.handle("payment_mcp", LIST)
    fake.delay_s = 2.0
    result = await router.handle("payment_mcp", call("list_payments"))
    assert result["outcome"] == "timeout"
    attempts = [(c.outcome, c.attempt) for c in router.current.calls if c.action == "call_tool"]
    assert attempts == [("timeout", 1), ("timeout", 2)]


async def test_transient_backend_error_is_retried_once(router, fake):
    fake.fail_times = 1  # one 503 from the backend, then it recovers
    await router.handle("payment_mcp", LIST)
    result = await router.handle("payment_mcp", call("list_payments"))
    assert result["outcome"] == "ok"
    attempts = [(c.outcome, c.attempt) for c in router.current.calls if c.action == "call_tool"]
    assert attempts == [("server_error", 1), ("ok", 2)]
    assert fake.requests["list_payments"] == 2


async def test_persistent_backend_error_stops_after_one_retry(router, fake):
    fake.fail_times = 5
    await router.handle("payment_mcp", LIST)
    result = await router.handle("payment_mcp", call("list_payments"))
    assert result["outcome"] == "server_error" and result["detail"].startswith("upstream_error")
    assert fake.requests["list_payments"] == 2  # never a third attempt


@pytest.mark.parametrize("message", [
    "not_found: payment not found",
    "not_authorized: not your payment",
    "rejected: outside_window",
])
async def test_definite_backend_answers_are_not_retried(router, fake, message):
    fake.fail_times, fake.fail_message = 5, message
    await router.handle("payment_mcp", LIST)
    result = await router.handle("payment_mcp", call("list_payments"))
    assert result["outcome"] == "server_error"
    assert fake.requests["list_payments"] == 1


async def test_write_is_not_retried_on_a_backend_error(fake):
    spec = dataclasses.replace(SPEC, writes=frozenset({"list_payments"}))
    grant = Grant(spec=spec, operations=frozenset({"list_payments"}))
    r = SessionRouter(IDENTITY, [grant], token_secret="test-secret-0123456789abcdef0123456789",
                      client_factory=fake.factory, turn_deadline_s=3.0)
    r.begin_turn()
    fake.fail_times = 1
    await r.handle("payment_mcp", LIST)
    result = await r.handle("payment_mcp", call("list_payments"))
    assert result["outcome"] == "server_error"
    assert fake.requests["list_payments"] == 1


def test_only_transient_failures_are_retryable():
    assert is_transient({"outcome": "timeout"}) and is_transient({"outcome": "unavailable"})
    assert is_transient({"outcome": "server_error", "detail": "upstream_timeout: slow"})
    assert is_transient({"outcome": "server_error", "detail": "upstream_unavailable: down"})
    assert not is_transient({"outcome": "server_error", "detail": "rejected: not_confirmed"})
    assert not is_transient({"outcome": "server_error"})
    assert not is_transient({"outcome": "ok"}) and not is_transient({"outcome": "empty"})


async def test_unreachable_server_is_unavailable(fake):
    from tests.conftest import IDENTITY, SPEC
    from app.registry import Grant

    def broken_factory(spec, headers):
        raise ConnectionError("refused")

    r = SessionRouter(IDENTITY, [Grant(SPEC, frozenset({"list_payments"}))],
                      token_secret="test-secret-0123456789abcdef0123456789", client_factory=broken_factory)
    r.begin_turn()
    result = await r.handle("payment_mcp", LIST)
    assert result["outcome"] == "unavailable"


async def test_result_from_superseded_turn_is_stale(router, fake):
    await router.handle("payment_mcp", LIST)
    fake.delay_s = 0.3
    pending = asyncio.create_task(router.handle("payment_mcp", call("list_payments")))
    await asyncio.sleep(0.05)
    old_turn = router.current
    router.begin_turn()  # the customer interrupts with a new question
    result = await pending
    assert result["outcome"] == "stale_turn"
    assert "data" not in result
    assert old_turn.calls[-1].outcome == "stale_turn"


async def test_arguments_sent_as_json_string_are_accepted(router, fake):
    await router.handle("payment_mcp", LIST)
    raw = {"action": "call_tool", "tool_name": "list_payments",
           "arguments": json.dumps({"status": "failed"})}
    result = await router.handle("payment_mcp", raw)
    assert result["outcome"] == "ok"


async def test_records_exclude_argument_values(router, fake):
    await router.handle("payment_mcp", LIST)
    await router.handle("payment_mcp", call("list_payments", status="failed", months=3))
    record = router.current.calls[-1].public()
    assert record["arg_keys"] == ["months", "status"]
    assert "failed" not in json.dumps(record)


def test_profiles_resolve_grants():
    assert {g.name for g in allowed_grants("loan_full")} == {
        "crm_mcp", "loan_mcp", "policy_mcp", "payment_mcp", "service_mcp"}
    assert {g.name for g in allowed_grants("loan_cards")} == {
        "crm_mcp", "loan_mcp", "policy_mcp", "payment_mcp", "service_mcp", "card_mcp"}
    assert [g.name for g in allowed_grants("policy_only")] == ["policy_mcp"]
    read_only = {g.name: g.operations for g in allowed_grants("read_only")}
    assert read_only["service_mcp"] == {"get_request"}
    with pytest.raises(UnknownProfile):
        allowed_grants("superuser")


def test_unavailable_capabilities_are_stated():
    from app.registry import unavailable_capabilities
    assert unavailable_capabilities("loan_cards") == []
    assert "payment records and failed debits" in unavailable_capabilities("policy_only")
    assert "raising disputes" in unavailable_capabilities("read_only")
    assert "escalating requests" in unavailable_capabilities("read_only")
    assert "escalating requests" not in unavailable_capabilities("loan_full")


def test_escalation_is_a_write_granted_to_servicing_profiles_only():
    from app.registry import ROUTERS
    assert ROUTERS["service_mcp"].is_write("escalate_request")
    for profile in ("loan_full", "loan_cards"):
        ops = {g.name: g.operations for g in allowed_grants(profile)}
        assert "escalate_request" in ops["service_mcp"], profile
    read_only = {g.name: g.operations for g in allowed_grants("read_only")}
    assert "escalate_request" not in read_only["service_mcp"]
    assert "service_mcp" not in {g.name for g in allowed_grants("policy_only")}


def test_tools_are_one_per_granted_router(router):
    tools = router.tools()
    assert [t.info.name for t in tools] == ["payment_mcp"]
    schema = tools[0].info.raw_schema
    assert schema["parameters"]["properties"]["action"]["enum"] == ["list_tools", "call_tool"]
    assert "url" not in json.dumps(schema["parameters"]).lower()


# -- step 6: slow lookups and interruption -----------------------------------------------

async def test_new_turn_cancels_inflight_read(router, fake):
    fake.delay_s = 0.4
    await router.handle("payment_mcp", {"action": "list_tools"})
    call = asyncio.ensure_future(router.handle(
        "payment_mcp", {"action": "call_tool", "tool_name": "list_payments", "arguments": {}}))
    await asyncio.sleep(0.1)
    router.begin_turn()  # the customer interrupted with a new question
    result = await asyncio.wait_for(call, timeout=0.3)  # returns at once, not after the delay
    assert result["outcome"] == "stale_turn"


async def test_one_acknowledgement_per_turn_for_slow_lookups(fake):
    acks: list[str] = []
    grant = Grant(spec=SPEC, operations=frozenset({"list_payments", "get_payment"}))
    r = SessionRouter(IDENTITY, [grant], token_secret="test-secret-0123456789abcdef0123456789",
                      client_factory=fake.factory, turn_deadline_s=3.0,
                      on_slow=lambda turn_id, _router: acks.append(turn_id), slow_after_s=0.05)
    turn = r.begin_turn()
    fake.delay_s = 0.15
    await r.handle("payment_mcp", {"action": "list_tools"})
    for _ in range(2):
        await r.handle("payment_mcp", {"action": "call_tool", "tool_name": "list_payments",
                                       "arguments": {}})
    assert acks == [turn.turn_id]

    r.begin_turn()
    fake.delay_s = 0.0
    await r.handle("payment_mcp", {"action": "list_tools"})
    await r.handle("payment_mcp", {"action": "call_tool", "tool_name": "list_payments", "arguments": {}})
    assert acks == [turn.turn_id]  # a fast turn is not acknowledged
