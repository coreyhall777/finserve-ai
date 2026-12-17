"""Which card the UI publisher sends for a verified result."""

from __future__ import annotations

from typing import Any

import pytest

from app import agent as agent_mod

REQUEST = {"request_id": "SR-2026-ABC123", "status": "escalated", "request_type": "bounce_charge_dispute",
           "subject_id": "pay_1", "amount": "590.00", "escalated_on": "2026-12-10"}


@pytest.fixture
def sent(monkeypatch) -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(agent_mod.UiPublisher, "send", lambda self, topic, payload: out.append((topic, payload)))
    return out


def publisher() -> agent_mod.UiPublisher:
    return agent_mod.UiPublisher(None, "web_test")  # type: ignore[arg-type]


def test_escalation_updates_the_request_card(sent):
    data = {"request": REQUEST, "escalated": True, "resolution": "A senior case handler contacts you."}
    publisher().card_for("escalate_request", {"request_id": "SR-2026-ABC123"}, data, [], "turn_1")
    assert sent == [(agent_mod.TOPIC_CARD, {"type": "service_request", "turn_id": "turn_1",
                                            "request": REQUEST, "created": None})]


def test_repeated_escalation_still_shows_the_request(sent):
    data = {"request": REQUEST, "escalated": False, "resolution": "..."}
    publisher().card_for("escalate_request", {}, data, [], "turn_2")
    assert [p["type"] for _, p in sent] == ["service_request"]


def test_escalation_without_a_request_sends_nothing(sent):
    publisher().card_for("escalate_request", {}, {"escalated": False}, [], "turn_1")
    assert sent == []
