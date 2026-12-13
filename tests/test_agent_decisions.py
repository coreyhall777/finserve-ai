"""The agent applies a short yes or no to the proposal it just showed, and files it itself."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from app import agent as agent_mod
from app.decisions import DecisionResult
from app.grounding import CustomerStatements
from app.identity import Identity
from app.session_state import SessionReferences

PROPOSAL = {"proposal_id": "prp_0123456789ab", "requires_confirmation": True,
            "subject_id": "pay_1", "description": "Loan debit of ₹15,653.41 on 2026-09-05",
            "resolution": "Loan disputes are resolved within 7 working days."}


class StubRouter:
    identity = Identity("cus_A7k2p9", "ses_x", "loan_full")
    current_turn_id = "turn_1"

    def __init__(self, outcomes: list[str]) -> None:
        self.outcomes = outcomes
        self.calls: list[tuple[str, str, dict]] = []

    def tools(self) -> list:
        return []

    def begin_turn(self):
        class T:
            turn_id = "turn_1"
        return T()

    async def app_call(self, router: str, op: str, args: dict) -> dict[str, Any]:
        self.calls.append((router, op, args))
        outcome = self.outcomes.pop(0)
        if outcome != "ok":
            return {"outcome": outcome}
        return {"outcome": "ok", "data": {"created": True, "request": {
            "request_id": "SR-2026-ABC123", "status": "submitted", "amount": "15653.41"}}}


class StubPublisher:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict]] = []

    def send(self, topic: str, payload: dict) -> None:
        self.sent.append((topic, payload))


def make(outcomes: list[str], decided: list) -> tuple[Any, StubRouter, StubPublisher, SessionReferences]:
    refs = SessionReferences(date(2026, 12, 10))
    refs.turn_seq = 1
    refs.observe("service_mcp", "prepare_dispute", {}, {"proposal": PROPOSAL})
    refs.turn_seq = 2  # the customer's reply turn
    router, ui = StubRouter(outcomes), StubPublisher()
    a = agent_mod.FinServeAgent(router, ui, refs, CustomerStatements())  # type: ignore[arg-type]
    return a, router, ui, refs


@pytest.fixture
def decided(monkeypatch):
    calls: list = []

    async def fake_record(identity, proposal_id, decision, source, **_):
        calls.append((proposal_id, decision, source))
        return DecisionResult(True, "confirmed" if decision == "confirm" else "cancelled")

    monkeypatch.setattr(agent_mod, "record_decision", fake_record)
    return calls


async def test_spoken_yes_records_and_files(decided):
    a, router, ui, refs = make(["ok"], decided)
    note = await a._spoken_decision("Yes, go ahead.", "voice")
    assert decided == [("prp_0123456789ab", "confirm", "voice")]
    assert router.calls == [("service_mcp", "submit_dispute", {"proposal_id": "prp_0123456789ab"})]
    assert "SR-2026-ABC123" in note and "filed" in note
    assert ("finserve.card", {"type": "proposal_status", "proposal_id": "prp_0123456789ab",
                              "status": "confirmed", "turn_id": "turn_1"}) in ui.sent


async def test_write_retried_once_after_timeout(decided):
    a, router, _, _ = make(["timeout", "ok"], decided)
    note = await a._spoken_decision("confirm", "text")
    assert len(router.calls) == 2 and "SR-2026-ABC123" in note
    assert decided == [("prp_0123456789ab", "confirm", "text")]


async def test_unfinished_filing_is_not_reported_as_filed(decided):
    a, _, _, _ = make(["timeout", "timeout"], decided)
    note = await a._spoken_decision("yes", "voice")
    assert "Do not say a request exists" in note


async def test_no_cancels_without_filing(decided):
    a, router, _, refs = make([], decided)
    note = await a._spoken_decision("No, cancel it", "voice")
    assert decided == [("prp_0123456789ab", "cancel", "voice")]
    assert router.calls == [] and "Nothing was filed" in note and refs.pending is None


@pytest.mark.parametrize("text", ["Yes, but the October one", "What's my EMI?"])
async def test_unclear_reply_is_left_to_the_model(decided, text):
    a, router, _, _ = make([], decided)
    assert await a._spoken_decision(text, "voice") is None
    assert decided == [] and router.calls == []


async def test_yes_two_turns_later_is_not_a_decision(decided):
    a, router, _, refs = make([], decided)
    refs.turn_seq = 3
    assert await a._spoken_decision("yes", "voice") is None
    assert decided == []
