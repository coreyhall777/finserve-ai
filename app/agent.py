"""LiveKit agent worker: one AgentSession per room, serving both text and voice.

Run inside Compose:  python -m app.agent start
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from livekit import rtc
from livekit.agents import Agent, AgentServer, AgentSession, JobContext, cli, inference, llm, room_io

from .config import SYSTEM_PROMPT_PATH, settings
from .grounding import CustomerStatements
from .identity import Identity
from .registry import allowed_grants, unavailable_capabilities
from .router import CallRecord, SessionRouter
from .session_state import SessionReferences
from .telemetry import setup_telemetry

log = logging.getLogger("finserve.agent")

TOPIC_CALLS = "finserve.calls"
TOPIC_TURN = "finserve.turn"
RPC_SET_MODE = "finserve.set_mode"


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

    def _compose_instructions(self, refs: SessionReferences) -> str:
        return f"{self._base_instructions}\n\n# Session context\n\n{refs.render()}"

    async def _start_turn(self, channel: str, text: str) -> str:
        """Begin a new turn: invalidate the old one and drop earlier tool traffic.

        Removing earlier list_tools/call_tool items keeps the model from reusing stale
        discovery (the router would reject it anyway) and keeps the context small.
        """
        self._statements.observe(text)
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
        await self._start_turn("voice", new_message.text_content or "")
        turn_ctx.items[:] = self.chat_ctx.copy(exclude_function_call=True).items

    async def on_text_input(self, session: AgentSession, ev: room_io.TextInputEvent) -> None:
        # Text path: a typed message replaces whatever the agent is doing.
        claim = getattr(session, "_claim_user_turn", None)
        if claim is not None:
            async with claim():
                await session.interrupt()
                await self._start_turn("text", ev.text)
                session.generate_reply(user_input=ev.text)
        else:  # pragma: no cover - fallback if the private API changes
            await session.interrupt()
            await self._start_turn("text", ev.text)
            session.generate_reply(user_input=ev.text)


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
    router = SessionRouter(
        identity,
        allowed_grants(identity.profile),
        token_secret=cfg.internal_token_secret,
        turn_deadline_s=cfg.turn_deadline_s,
        on_record=publisher.record,
        on_result=refs.observe,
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


if __name__ == "__main__":
    cli.run_app(server)
