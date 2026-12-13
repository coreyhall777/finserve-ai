"""Voice timing derived from session state events (no audio needed)."""

from __future__ import annotations

from types import SimpleNamespace

from app.agent import VoiceMetrics


def user(old, new, at):
    return SimpleNamespace(old_state=old, new_state=new, speech_timestamp=at, created_at=at + 0.05)


def agent(old, new, at):
    return SimpleNamespace(old_state=old, new_state=new, created_at=at)


def recorder():
    seen: list[tuple[str, int]] = []
    m = VoiceMetrics(lambda name, ms: seen.append((name, round(ms))))
    m.voice = True
    return m, seen


def test_end_of_speech_to_first_audio():
    m, seen = recorder()
    m.on_user_state(user("listening", "speaking", 10.0))
    m.on_user_state(user("speaking", "listening", 12.0))
    m.on_agent_state(agent("listening", "thinking", 12.4))
    m.on_agent_state(agent("thinking", "speaking", 13.1))
    assert seen == [("voice_first_audio", 1100)]


def test_acknowledgement_reported_separately_from_answer():
    m, seen = recorder()
    m.on_user_state(user("speaking", "listening", 20.0))
    m.on_agent_state(agent("listening", "thinking", 20.3))
    m.spoken_ack("turn_1")
    m.on_agent_state(agent("thinking", "speaking", 21.2))   # "One moment…"
    m.on_agent_state(agent("speaking", "thinking", 22.0))
    m.on_agent_state(agent("thinking", "speaking", 23.5))   # the answer
    assert seen == [("voice_ack", 1200), ("voice_answer", 3500)]


def test_interruption_stop_time():
    m, seen = recorder()
    m.on_agent_state(agent("thinking", "speaking", 30.0))
    m.on_user_state(user("listening", "speaking", 31.0))
    m.on_agent_state(agent("speaking", "listening", 31.4))
    assert ("interruption_stop", 400) in seen


def test_text_mode_records_nothing():
    m, seen = recorder()
    m.voice = False
    m.on_user_state(user("speaking", "listening", 1.0))
    m.on_agent_state(agent("thinking", "speaking", 2.0))
    assert seen == []
