"""LiveKit agent worker: one AgentSession per room, serving both text and voice.

Run inside Compose:  python -m app.agent start
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from typing import Any

from livekit import rtc
from livekit.agents import (NOT_GIVEN, Agent, AgentServer, AgentSession, JobContext, cli,
                            inference, llm, room_io)

from .config import SYSTEM_PROMPT_PATH, settings
from .confirmation import classify
from .decisions import DecisionResult, record_decision
from .grounding import CustomerStatements
from .identity import Identity
from .registry import allowed_grants, unavailable_capabilities
from .router import CallRecord, SessionRouter
from .session_state import SessionReferences
from .telemetry import setup_telemetry

log = logging.getLogger("finserve.agent")
logging.getLogger("finserve").setLevel(logging.INFO)

TOPIC_CALLS = "finserve.calls"
TOPIC_TURN = "finserve.turn"
TOPIC_CARD = "finserve.card"
TOPIC_DECISION = "finserve.decision"  # sent by FastAPI through the LiveKit server API
TOPIC_METRIC = "finserve.metric"
metric_log = logging.getLogger("finserve.metric")

# Results shown as cards beside the conversational reply, with their source references.
RESULT_CARDS = {
    "compare_emi": "emi_change",
    "simulate_prepayment": "prepayment",
    "get_foreclosure_quote": "foreclosure",
    "list_payments": "payments",
    "get_payment": "payments",
    "get_loan": "loans",
    "get_card": "card_account",
    "list_transactions": "card_transactions",
    "search_policy": "policy",
    "get_terms": "policy",
}
RPC_SET_MODE = "finserve.set_mode"
RETRY_WRITE_OUTCOMES = {"timeout", "unavailable"}


class FinServeAgent(Agent):
    """Loan servicing agent. Tools are the routers granted to the session's profile."""

    def __init__(self, router: SessionRouter, publisher: "UiPublisher",
                 refs: SessionReferences, statements: CustomerStatements) -> None:
        self._base_instructions = SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")
        super().__init__(instructions=self._compose_instructions(refs), tools=router.tools())
        self._router = router
        self._ui = publisher
        self._refs = refs
        self._statements = statements
        self._decision_lock = asyncio.Lock()

    def _compose_instructions(self, refs: SessionReferences) -> str:
        return f"{self._base_instructions}\n\n# Session context\n\n{refs.render()}"

    async def _start_turn(self, channel: str, text: str) -> str:
        """Begin a new turn: invalidate the old one and drop earlier tool traffic.

        Removing earlier list_tools/call_tool items keeps the model from reusing stale
        discovery (the router would reject it anyway) and keeps the context small.
        """
        self._statements.observe(text)
        self._refs.turn_seq += 1
        turn = self._router.begin_turn()
        await self.update_instructions(self._compose_instructions(self._refs))
        await self.update_chat_ctx(self.chat_ctx.copy(exclude_function_call=True))
        self._ui.send(TOPIC_TURN, {"turn_id": turn.turn_id, "channel": channel})
        return turn.turn_id

    async def on_user_turn_completed(
        self, turn_ctx: llm.ChatContext, new_message: llm.ChatMessage
    ) -> None:
        # Voice path. turn_ctx is this generation's copy of the context, taken before the
        # hook; replace it with the refreshed instructions and trimmed history.
        text = new_message.text_content or ""
        await self._start_turn("voice", text)
        note = await self._spoken_decision(text, "voice")
        turn_ctx.items[:] = self.chat_ctx.copy(exclude_function_call=True).items
        if note:
            turn_ctx.add_message(role="system", content=note)

    async def on_text_input(self, session: AgentSession, ev: room_io.TextInputEvent) -> None:
        # Text path: a typed message replaces whatever the agent is doing.
        claim = getattr(session, "_claim_user_turn", None)
        if claim is not None:
            async with claim():
                await self._text_turn(session, ev.text)
        else:  # pragma: no cover - fallback if the private API changes
            await self._text_turn(session, ev.text)

    async def _text_turn(self, session: AgentSession, text: str) -> None:
        started = time.perf_counter()
        await session.interrupt()
        await self._start_turn("text", text)
        note = await self._spoken_decision(text, "text")
        session.generate_reply(user_input=text, instructions=note or NOT_GIVEN)
        metric_log.info("finserve.turn_setup", extra={
            "finserve_turn_id": self._router.current_turn_id,
            "finserve_setup_ms": round((time.perf_counter() - started) * 1000)})

    # -- decisions on a pending proposal --------------------------------------------------

    async def _spoken_decision(self, text: str, channel: str) -> str | None:
        """Apply an unambiguous yes or no to the proposal shown in the previous turn.

        The application records the decision and submits; the model only reports the
        result it is given. Anything less clear is left to the model, which asks again.
        """
        pending = self._refs.awaiting_decision()
        decision = classify(text) if pending else None
        if pending is None or decision is None:
            return None
        source = "voice" if channel == "voice" else "text"
        recorded = await record_decision(self._router.identity, pending["proposal_id"],
                                         decision, source)
        return await self._after_decision(pending, decision, recorded, source)

    async def on_button_decision(self, session: AgentSession, proposal_id: str, status: str) -> None:
        """FastAPI recorded a button decision; run the follow-up as its own turn."""
        pending = self._refs.pending or {}
        if pending.get("proposal_id") != proposal_id:
            pending = {"proposal_id": proposal_id}
        decision = "confirm" if status == "confirmed" else "cancel"
        claim = getattr(session, "_claim_user_turn", None)
        async with (claim() if claim is not None else _null_context()):
            await session.interrupt()
            await self._start_turn("button", "")
            note = await self._after_decision(pending, decision, DecisionResult(True, status), "button")
            session.generate_reply(instructions=note)

    async def _after_decision(self, pending: dict[str, Any], decision: str,
                              recorded: DecisionResult, source: str) -> str:
        proposal_id = pending["proposal_id"]
        what = pending.get("description") or "the item"
        async with self._decision_lock:
            if not recorded.ok:
                self._ui.send(TOPIC_CARD, {"type": "proposal_status", "proposal_id": proposal_id,
                                           "status": recorded.error, "turn_id": self._router.current_turn_id})
                if recorded.error in ("proposal_expired", "proposal_cancelled"):
                    self._refs.clear_proposal()
                    return (f"System note: the customer's reply could not be applied because the "
                            f"proposal is no longer active ({recorded.error}). Nothing was filed. "
                            "Say so briefly and offer to prepare the dispute again.")
                return ("System note: the customer's decision could not be recorded right now "
                        f"({recorded.error}). Nothing was filed. Say so and ask them to try again "
                        "or use the on-screen button.")

            self._ui.send(TOPIC_CARD, {"type": "proposal_status", "proposal_id": proposal_id,
                                       "status": recorded.status, "turn_id": self._router.current_turn_id})
            if decision == "cancel":
                self._refs.clear_proposal()
                return (f"System note: the customer cancelled the dispute of {what} ({source}). "
                        "Nothing was filed. Acknowledge in one short sentence.")

            result = await self._router.app_call("service_mcp", "submit_dispute",
                                                 {"proposal_id": proposal_id})
            if result is not None and result["outcome"] in RETRY_WRITE_OUTCOMES:
                # Submission is idempotent per proposal: a repeat returns the request the
                # first attempt created, if it did.
                result = await self._router.app_call("service_mcp", "submit_dispute",
                                                     {"proposal_id": proposal_id})
            if result is None:
                return ("System note: this session is not permitted to file disputes. Nothing "
                        "was filed. Say so briefly.")
            if result["outcome"] != "ok":
                return (f"System note: the customer confirmed ({source}), but filing did not "
                        f"complete ({result['outcome']}). The confirmation is saved. Do not say a "
                        "request exists; say filing is not confirmed yet and offer to check again.")
            request = result["data"]["request"]
            created = result["data"]["created"]
            resolution = pending.get("resolution", "")
            return (
                f"System note (verified result of submit_dispute in this turn): the customer "
                f"confirmed by {source}. Dispute of {what} "
                f"{'filed' if created else 'was already filed'}: reference "
                f"{request['request_id']}, status {request['status']}, amount ₹{request['amount']}. "
                f"Policy: {resolution} Tell the customer the reference and what happens next, "
                "stating the policy timeline exactly as written. Be brief. For voice, say the "
                "reference once."
            )


class UiPublisher:
    """Sends small structured events to the customer's browser over text streams."""

    def __init__(self, room: rtc.Room, customer_identity: str) -> None:
        self._room = room
        self._dest = [customer_identity]
        self._tasks: set[asyncio.Task[Any]] = set()

    def send(self, topic: str, payload: dict[str, Any]) -> None:
        task = asyncio.create_task(self._send(topic, payload))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _send(self, topic: str, payload: dict[str, Any]) -> None:
        try:
            await self._room.local_participant.send_text(
                json.dumps(payload, default=str), topic=topic, destination_identities=self._dest
            )
        except Exception:
            log.warning("failed to publish %s event", topic, exc_info=True)

    def record(self, record: CallRecord) -> None:
        self.send(TOPIC_CALLS, record.public())

    def metric(self, name: str, value_ms: float, **fields: Any) -> None:
        """One measurement: shown in the browser and logged for the latency report."""
        event = {"metric": name, "value_ms": round(value_ms), **fields}
        # The worker logs JSON lines; these two fields are what evals/latency_report.py reads.
        metric_log.info("finserve.metric", extra={"finserve_metric": name,
                                                   "finserve_value_ms": event["value_ms"]})
        self.send(TOPIC_METRIC, event)

    def card_for(self, operation: str, arguments: dict[str, Any], data: Any,
                 evidence: list[dict[str, Any]], turn_id: str | None) -> None:
        """Structured cards for results the customer reads, acts on or keeps."""
        kind = RESULT_CARDS.get(operation)
        if kind is not None:
            items = data if isinstance(data, list) else [data] if data else []
            if items:
                self.send(TOPIC_CARD, {"type": kind, "turn_id": turn_id, "items": items,
                                       "arguments": arguments, "evidence": evidence})
            return
        if not isinstance(data, dict):
            return
        if operation == "prepare_dispute":
            if data.get("proposal"):
                self.send(TOPIC_CARD, {"type": "dispute_proposal", "turn_id": turn_id,
                                       "proposal": data["proposal"]})
            elif data.get("existing_request"):
                self.send(TOPIC_CARD, {"type": "service_request", "turn_id": turn_id,
                                       "request": data["existing_request"], "created": False})
        elif operation == "submit_dispute" and data.get("request"):
            self.send(TOPIC_CARD, {"type": "service_request", "turn_id": turn_id,
                                   "request": data["request"], "created": data.get("created")})
        elif operation == "get_request" and data.get("request_id"):
            self.send(TOPIC_CARD, {"type": "service_request", "turn_id": turn_id,
                                   "request": data, "created": None})
        elif operation == "escalate_request" and data.get("request"):
            # Same card id as the filed request, so the existing card updates in place.
            self.send(TOPIC_CARD, {"type": "service_request", "turn_id": turn_id,
                                   "request": data["request"], "created": None})


class VoiceMetrics:
    """Voice timing from session events, reported per turn (voice mode only).

    * voice_first_audio: end of customer speech to the first audible reply. When a slow
      lookup triggered the spoken acknowledgement, that first audio is the acknowledgement
      (voice_ack) and the substantive answer is reported separately (voice_answer).
    * interruption_stop: customer speech onset while the agent speaks, to the agent's
      playback stopping.
    """

    MAX_INTERRUPTION_S = 3.0

    def __init__(self, publish: Callable[..., None]) -> None:
        self._publish = publish
        self.voice = False
        self._agent_state = "initializing"
        self._speech_end: float | None = None
        self._ack_pending = False
        self._ack_played = False
        self._interrupt_at: float | None = None

    def spoken_ack(self, _turn_id: str) -> None:
        if self._speech_end is not None:
            self._ack_pending = True

    def on_user_state(self, ev: Any) -> None:
        if not self.voice:
            return
        at = ev.speech_timestamp or ev.created_at
        if ev.new_state == "speaking":
            if self._agent_state == "speaking":
                self._interrupt_at = at
            self._speech_end = None
        elif ev.old_state == "speaking":
            self._speech_end = at
            self._ack_pending = self._ack_played = False

    def on_agent_state(self, ev: Any) -> None:
        at = ev.created_at
        if self.voice and ev.new_state == "speaking" and self._speech_end is not None:
            delay_ms = (at - self._speech_end) * 1000
            if self._ack_pending and not self._ack_played:
                self._ack_played = True
                self._publish("voice_ack", delay_ms)
            else:
                self._publish("voice_answer" if self._ack_played else "voice_first_audio", delay_ms)
                self._speech_end = None
        if ev.old_state == "speaking" and ev.new_state != "speaking" and self._interrupt_at is not None:
            stop_s = at - self._interrupt_at
            if 0 <= stop_s <= self.MAX_INTERRUPTION_S:
                self._publish("interruption_stop", stop_s * 1000)
            self._interrupt_at = None
        self._agent_state = ev.new_state


class _null_context:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> None:
        return None


server = AgentServer()


@server.rtc_session(agent_name=settings().agent_name)
async def entrypoint(ctx: JobContext) -> None:
    cfg = settings()
    # Dispatch metadata is set by FastAPI inside the signed room token, never by the browser.
    meta = json.loads(ctx.job.metadata or "{}")
    identity = Identity(
        customer_id=meta["customer_id"], session_id=meta["session_id"], profile=meta["profile"]
    )
    customer_identity = meta["participant_identity"]
    setup_telemetry(cfg, session_id=identity.session_id)

    await ctx.connect()
    publisher = UiPublisher(ctx.room, customer_identity)
    refs = SessionReferences(cfg.demo_date, unavailable_capabilities(identity.profile))
    statements = CustomerStatements()

    def on_result(router_name: str, operation: str, arguments: dict[str, Any], data: Any,
                  evidence: list[dict[str, Any]]) -> None:
        refs.observe(router_name, operation, arguments, data, evidence)
        publisher.card_for(operation, arguments, data, evidence, router.current_turn_id)

    def on_slow(turn_id: str, router_name: str) -> None:
        # Shown in the browser ("Still checking…") in either mode; voice also gets the
        # spoken acknowledgement through LiveKit's filler scheduler.
        publisher.send(TOPIC_METRIC, {"metric": "slow_lookup", "turn_id": turn_id,
                                      "router": router_name, "value_ms": router.slow_after_s * 1000})

    router = SessionRouter(
        identity,
        allowed_grants(identity.profile),
        token_secret=cfg.internal_token_secret,
        turn_deadline_s=cfg.turn_deadline_s,
        on_record=publisher.record,
        on_result=on_result,
        on_slow=on_slow,
        statements=statements,
    )
    voice_metrics = VoiceMetrics(
        lambda name, ms: publisher.metric(name, ms, turn_id=router.current_turn_id))
    router.on_spoken_ack = voice_metrics.spoken_ack
    # Session setup: the customer's product list, like the dashboard header. Done by the
    # application through the same permissioned router; skipped if CRM is not granted.
    await router.prefetch("crm_mcp", "list_products")
    agent = FinServeAgent(router, publisher, refs, statements)

    model = inference.LLM(cfg.llm_model)

    def on_llm_metrics(m: Any) -> None:
        # One line per model round trip: where a turn's time goes (see docs/results/latency.md).
        metric_log.info("finserve.llm_step", extra={
            "finserve_turn_id": router.current_turn_id,
            "finserve_ttft_ms": round(m.ttft * 1000), "finserve_duration_ms": round(m.duration * 1000),
            "finserve_prompt_tokens": m.prompt_tokens, "finserve_cached_tokens": m.prompt_cached_tokens,
            "finserve_completion_tokens": m.completion_tokens,
            "finserve_reasoning_tokens": getattr(m, "reasoning_tokens", 0)})

    model.on("metrics_collected", on_llm_metrics)

    session: AgentSession = AgentSession(
        stt=inference.STT(cfg.stt_model, language="en"),
        llm=model,
        tts=inference.TTS(cfg.tts_model, voice=cfg.tts_voice),
        vad=inference.VAD(),
        # Preemptive generation would start tool calls before on_user_turn_completed
        # begins the turn, breaking per-turn discovery. Disabled; latency cost measured.
        # A shorter minimum interruption makes barge-in stop playback sooner; false
        # interruptions (noise) resume the reply. Measured as interruption_stop.
        turn_handling={"preemptive_generation": {"enabled": False},
                       "interruption": {"min_duration": 0.3}},
        max_tool_steps=6,
    )

    await session.start(
        agent=agent,
        room=ctx.room,
        record=False,  # no audio or transcript upload
        room_options=room_io.RoomOptions(
            participant_identity=customer_identity,
            text_input=room_io.TextInputOptions(text_input_cb=agent.on_text_input),
        ),
    )
    # Every session starts in text mode: no microphone input, no speech output.
    session.input.set_audio_enabled(False)
    session.output.set_audio_enabled(False)
    session.on("user_state_changed", voice_metrics.on_user_state)
    session.on("agent_state_changed", voice_metrics.on_agent_state)

    @ctx.room.local_participant.register_rpc_method(RPC_SET_MODE)
    async def set_mode(data: rtc.RpcInvocationData) -> str:
        if data.caller_identity != customer_identity:
            raise rtc.RpcError(rtc.RpcError.ErrorCode.APPLICATION_ERROR, "not allowed")
        voice = bool(json.loads(data.payload or "{}").get("voice"))
        session.input.set_audio_enabled(voice)
        session.output.set_audio_enabled(voice)
        router.voice_acknowledgements = voice
        voice_metrics.voice = voice
        if not voice:
            session.interrupt()
        log.info("mode changed voice=%s", voice)
        return json.dumps({"voice": voice})

    decision_tasks: set[asyncio.Task[None]] = set()

    def on_data(packet: rtc.DataPacket) -> None:
        # Only the server SDK (FastAPI, after recording an authenticated button decision)
        # may send this; packets from room participants carry a participant and are ignored.
        if packet.topic != TOPIC_DECISION or packet.participant is not None:
            return
        try:
            ev = json.loads(packet.data)
        except ValueError:
            return
        if ev.get("session_id") != identity.session_id or ev.get("status") not in ("confirmed", "cancelled"):
            return
        task = asyncio.create_task(agent.on_button_decision(session, str(ev["proposal_id"]), ev["status"]))
        decision_tasks.add(task)
        task.add_done_callback(decision_tasks.discard)

    ctx.room.on("data_received", on_data)


if __name__ == "__main__":
    cli.run_app(server)
