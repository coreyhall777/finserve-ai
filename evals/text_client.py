"""Scripted text customer: signs in through the API, joins the room and runs typed turns.

Used for the step 1 live check, live routing evaluations and the text latency harness.

    docker compose run --rm --no-deps api python -m evals.text_client \
        --account priya "Show my failed payments from the last six months"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from dataclasses import dataclass, field

import httpx
from livekit import rtc

API = os.environ.get("API_URL", "http://api:8000")


@dataclass
class TurnResult:
    message: str
    answer: str = ""
    first_token_ms: int | None = None
    total_ms: int | None = None
    card_ms: int | None = None
    calls: list[dict] = field(default_factory=list)
    cards: list[dict] = field(default_factory=list)


class TextCustomer:
    def __init__(self, account: str) -> None:
        self.account = account
        self.room = rtc.Room()
        self._agent_ready = asyncio.Event()
        self._calls: list[dict] = []
        self._segments: dict[str, str] = {}
        self._first_token_at: float | None = None
        self._last_final_at: float | None = None
        self._final = asyncio.Event()
        self._cookies: dict[str, str] = {}
        self.cards: list[dict] = []
        self._turn_cards: list[dict] = []
        self._first_card_at: float | None = None

    async def connect(self) -> None:
        async with httpx.AsyncClient(base_url=API, timeout=10) as http:
            (await http.post("/api/demo/login", json={"account": self.account})).raise_for_status()
            resp = await http.post("/api/sessions")
            resp.raise_for_status()
            session = resp.json()
            self._cookies = dict(http.cookies)

        self.room.on("participant_connected", self._on_participant)
        self.room.register_text_stream_handler("lk.transcription", self._on_transcription)
        self.room.register_text_stream_handler("finserve.calls", self._on_call)
        self.room.register_text_stream_handler("finserve.card", self._on_card)
        await self.room.connect(session["server_url"], session["participant_token"])
        for p in self.room.remote_participants.values():
            self._on_participant(p)
        await asyncio.wait_for(self._agent_ready.wait(), timeout=30)

    def _on_participant(self, p: rtc.RemoteParticipant) -> None:
        if p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
            self._agent_ready.set()

    def _on_transcription(self, reader: rtc.TextStreamReader, identity: str) -> None:
        if identity == self.room.local_participant.identity:
            return  # our own voice transcripts
        asyncio.ensure_future(self._read(reader))

    async def _read(self, reader: rtc.TextStreamReader) -> None:
        attrs = reader.info.attributes or {}
        seg = attrs.get("lk.segment_id", reader.info.stream_id)
        text = ""
        async for chunk in reader:
            if chunk and self._first_token_at is None:
                self._first_token_at = time.perf_counter()
            text += chunk
            self._segments[seg] = text
        self._last_final_at = time.perf_counter()
        self._final.set()

    def _on_call(self, reader: rtc.TextStreamReader, identity: str) -> None:
        async def read() -> None:
            self._calls.append(json.loads(await reader.read_all()))
        asyncio.ensure_future(read())

    def _on_card(self, reader: rtc.TextStreamReader, identity: str) -> None:
        async def read() -> None:
            card = json.loads(await reader.read_all())
            self.cards.append(card)
            self._turn_cards.append(card)
            if self._first_card_at is None and card.get("type") not in ("proposal_status",):
                self._first_card_at = time.perf_counter()
        asyncio.ensure_future(read())

    async def press(self, proposal_id: str, decision: str = "confirm") -> tuple[dict, TurnResult]:
        """Press the confirmation card's button, then collect the agent's follow-up."""
        self._reset()
        sent = time.perf_counter()
        async with httpx.AsyncClient(base_url=API, timeout=10, cookies=self._cookies) as http:
            resp = await http.post(f"/api/proposals/{proposal_id}/decision", json={"decision": decision})
        return resp.json(), await self._collect(f"[button:{decision}]", sent, 2.5, 45)

    def _reset(self) -> None:
        self._segments.clear()
        self._calls.clear()
        self._first_token_at = None
        self._first_card_at = None
        self._turn_cards = []
        self._final.clear()

    async def ask(self, message: str, settle_s: float = 2.5, timeout_s: float = 45) -> TurnResult:
        self._reset()
        sent = time.perf_counter()
        await self.room.local_participant.send_text(message, topic="lk.chat")
        return await self._collect(message, sent, settle_s, timeout_s)

    async def _collect(self, message: str, sent: float, settle_s: float, timeout_s: float) -> TurnResult:
        # Wait for the first final segment, then for a quiet period (tool steps may follow).
        await asyncio.wait_for(self._final.wait(), timeout=timeout_s)
        while True:
            self._final.clear()
            try:
                await asyncio.wait_for(self._final.wait(), timeout=settle_s)
            except TimeoutError:
                break
        result = TurnResult(message=message, answer="\n".join(self._segments.values()).strip(),
                            calls=list(self._calls))
        if self._first_token_at:
            result.first_token_ms = int((self._first_token_at - sent) * 1000)
        if self._last_final_at:
            result.total_ms = int((self._last_final_at - sent) * 1000)
        if self._first_card_at:
            result.card_ms = int((self._first_card_at - sent) * 1000)
        result.cards = list(self._turn_cards)
        return result

    async def close(self) -> None:
        await self.room.disconnect()


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", default="priya")
    parser.add_argument("messages", nargs="+")
    args = parser.parse_args()

    customer = TextCustomer(args.account)
    await customer.connect()
    try:
        for message in args.messages:
            r = await customer.ask(message)
            print(f"\n> {r.message}")
            print(f"< {r.answer}")
            print(f"  first token {r.first_token_ms} ms, final {r.total_ms} ms")
            for c in r.calls:
                print(f"  {c['router']}.{c['operation'] or c['action']} -> {c['outcome']} "
                      f"({c['duration_ms']} ms, attempt {c['attempt']})")
    finally:
        await customer.close()


if __name__ == "__main__":
    asyncio.run(main())
