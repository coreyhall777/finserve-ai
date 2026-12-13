"""LiveKit agent worker: one AgentSession per room, serving both text and voice.

Run inside Compose:  python -m app.agent start
"""

from __future__ import annotations

import asyncio
import json
import logging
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

TOPIC_CALLS = "finserve.calls"
TOPIC_TURN = "finserve.turn"
TOPIC_CARD = "finserve.card"
TOPIC_DECISION = "finserve.decision"  # sent by FastAPI through the LiveKit server API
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
        await session.interrupt()
        await self._start_turn("text", text)
        note = await self._spoken_decision(text, "text")
        session.generate_reply(user_input=text, instructions=note or NOT_GIVEN)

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

    def card_for(self, operation: str, data: Any, turn_id: str | None) -> None:
        """Structured cards for results the customer acts on or keeps."""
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

    def on_result(router_name: str, operation: str, arguments: dict[str, Any], data: Any) -> None:
        refs.observe(router_name, operation, arguments, data)
        publisher.card_for(operation, data, router.current_turn_id)

    router = SessionRouter(
        identity,
        allowed_grants(identity.profile),
        token_secret=cfg.internal_token_secret,
        turn_deadline_s=cfg.turn_deadline_s,
        on_record=publisher.record,
        on_result=on_result,
        statements=statements,
    )
    # Session setup: the customer's product list, like the dashboard header. Done by the
    # application through the same permissioned router; skipped if CRM is not granted.
    await router.prefetch("crm_mcp", "list_products")
    agent = FinServeAgent(router, publisher, refs, statements)

    session: AgentSession = AgentSession(
        stt=inference.STT(cfg.stt_model, language="en"),
        llm=inference.LLM(cfg.llm_model),
        tts=inference.TTS(cfg.tts_model, voice=cfg.tts_voice),
        vad=inference.VAD(),
        # Preemptive generation would start tool calls before on_user_turn_completed
        # begins the turn, breaking per-turn discovery. Disabled; latency cost measured.
        turn_handling={"preemptive_generation": {"enabled": False}},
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

    @ctx.room.local_participant.register_rpc_method(RPC_SET_MODE)
    async def set_mode(data: rtc.RpcInvocationData) -> str:
        if data.caller_identity != customer_identity:
            raise rtc.RpcError(rtc.RpcError.ErrorCode.APPLICATION_ERROR, "not allowed")
        voice = bool(json.loads(data.payload or "{}").get("voice"))
        session.input.set_audio_enabled(voice)
        session.output.set_audio_enabled(voice)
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
