"""Local MCP routers: discovery, validation, execution and call recording.

Contract (MCP-Routing-Test-Project §4, kept intact):
  * One local tool per allowed router, all sharing the RouterInput schema.
  * list_tools returns only the operations this profile may use and records them as
    discovered for the current turn.
  * call_tool requires the operation to be both allowed and discovered on this router,
    validates arguments, then calls the fixed server URL bound to the router.
  * Every attempt is recorded as {router, action, operation, outcome}.

FinServe adaptations (approved): state is scoped per conversation turn rather than per
HTTP request, identity travels as a signed header, and outcomes distinguish an empty
result from a timeout, an unreachable service and a server-reported error.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from livekit.agents import RunContext, function_tool
from livekit.agents.llm import RawFunctionTool
from opentelemetry import trace
from pydantic import BaseModel, Field, ValidationError

from .grounding import CustomerStatements
from .identity import IDENTITY_HEADER, Identity, issue_internal_token
from .registry import Grant, RouterSpec
from .validation import InvalidArguments, validate_arguments

log = logging.getLogger("finserve.router")
tracer = trace.get_tracer("finserve.router")

Outcome = Literal[
    "ok",
    "empty",
    "not_permitted",
    "unknown_operation",
    "not_discovered",
    "invalid_arguments",
    "timeout",
    "unavailable",
    "server_error",
    "stale_turn",
]
RETRYABLE: frozenset[str] = frozenset({"timeout", "unavailable"})
# The MCP servers turn a backend that timed out, could not be reached or answered with a
# non-client error (5xx, 429) into a ToolError whose text starts with one of these codes
# (servers/common.py: backend). Those are transient, so a read may retry them. Everything
# else a server reports (not_found, not_authorized, rejected) is a definite answer.
TRANSIENT_BACKEND_ERRORS: tuple[str, ...] = ("upstream_timeout", "upstream_unavailable", "upstream_error")


def is_transient(result: dict[str, Any]) -> bool:
    """Whether a call result is worth one more attempt (reads only; the caller checks)."""
    if result.get("outcome") in RETRYABLE:
        return True
    return (result.get("outcome") == "server_error"
            and str(result.get("detail", "")).startswith(TRANSIENT_BACKEND_ERRORS))


class RouterInput(BaseModel):
    """The guide's router input schema, shared by every router."""

    action: Literal["list_tools", "call_tool"]
    tool_name: str = ""
    arguments: dict[str, Any] = Field(default_factory=dict)


ROUTER_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": ["list_tools", "call_tool"],
            "description": "list_tools to discover this router's operations for this turn; "
            "call_tool to run one discovered operation.",
        },
        "tool_name": {
            "type": "string",
            "description": "For call_tool: an operation name returned by list_tools.",
        },
        "arguments": {
            "type": "object",
            "description": "For call_tool: arguments matching the operation's input schema.",
        },
    },
    "required": ["action"],
}

GUIDANCE: dict[str, str] = {
    "empty": "The lookup succeeded and found no matching records. Say so plainly.",
    "timeout": "The lookup timed out. This information is unknown; do not guess it.",
    "unavailable": "The service could not be reached. This information is unknown; do not guess it.",
    "server_error": "The service reported an error. Explain the limitation; do not guess.",
    "not_discovered": "Call list_tools on this router in this turn before call_tool.",
    "not_permitted": "This operation is not available to this customer. Explain that it is unavailable.",
    "unknown_operation": "No such operation on this router. Use a name returned by list_tools.",
    "invalid_arguments": "Arguments were rejected. Correct them, or ask the customer for the missing detail.",
    "stale_turn": "This request belongs to an earlier turn the customer replaced. Ignore it.",
}


@dataclass
class CallRecord:
    turn_id: str
    router: str
    action: str
    operation: str | None
    outcome: str
    duration_ms: int
    attempt: int = 1
    arg_keys: list[str] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TurnState:
    turn_id: str
    deadline_s: float
    started_at: float = field(default_factory=time.monotonic)
    discovered: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    calls: list[CallRecord] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    active: bool = True
    acknowledged: bool = False      # a lookup ran past the threshold (shown on screen)
    spoken_ack: bool = False        # the one spoken acknowledgement was played
    inflight: set[asyncio.Future[Any]] = field(default_factory=set)

    def remaining(self) -> float:
        return self.deadline_s - (time.monotonic() - self.started_at)


ClientFactory = Callable[[RouterSpec, dict[str, str]], Client]


def http_client_factory(spec: RouterSpec, headers: dict[str, str]) -> Client:
    """Default factory: Streamable HTTP to the URL fixed in configuration."""
    return Client(StreamableHttpTransport(spec.url, headers=headers))


class SessionRouter:
    """Router state for one authenticated conversation.

    Discovery and call records live on a TurnState. Starting a new turn deactivates the
    previous one, so discovery never carries into a later turn and late results from a
    superseded turn are reported as stale instead of reaching the customer.
    """

    def __init__(
        self,
        identity: Identity,
        grants: list[Grant],
        *,
        token_secret: str,
        client_factory: ClientFactory = http_client_factory,
        turn_deadline_s: float = 8.0,
        on_record: Callable[[CallRecord], None] | None = None,
        on_result: Callable[[str, str, dict[str, Any], Any, list[dict[str, Any]]], None] | None = None,
        on_slow: Callable[[str, str], None] | None = None,
        slow_after_s: float = 0.8,
        statements: CustomerStatements | None = None,
    ) -> None:
        self.identity = identity
        self.grants = {g.name: g for g in grants}
        self._token_secret = token_secret
        self._client_factory = client_factory
        self._turn_deadline_s = turn_deadline_s
        self._on_record = on_record
        self._on_result = on_result
        self._on_slow = on_slow
        self.slow_after_s = slow_after_s
        # Set by the agent while voice is on: slow lookups get one spoken acknowledgement.
        self.voice_acknowledgements = False
        self.on_spoken_ack: Callable[[str], None] | None = None
        self._statements = statements
        self._current: TurnState | None = None

    # -- turns -------------------------------------------------------------------------

    @property
    def current(self) -> TurnState | None:
        return self._current

    def begin_turn(self, turn_id: str | None = None) -> TurnState:
        if self._current is not None:
            self._current.active = False
            # Reads still running for the replaced turn are no longer wanted. Writes are
            # never registered here: a submitted write completes and is reconciled later.
            for call in list(self._current.inflight):
                call.cancel()
        self._current = TurnState(
            turn_id=turn_id or f"turn_{uuid.uuid4().hex[:12]}",
            deadline_s=self._turn_deadline_s,
        )
        return self._current

    def _turn(self) -> TurnState:
        # A tool call outside a user turn (for example a greeting) gets its own turn.
        return self._current if self._current is not None else self.begin_turn()

    def _is_live(self, turn: TurnState) -> bool:
        return turn.active and turn is self._current

    async def prefetch(self, router_name: str, operation: str,
                       arguments: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Session setup lookup made by the application, not the model.

        Uses the same permission, discovery, validation and recording path as model calls,
        under its own turn. Skipped when the profile does not grant the operation.
        """
        grant = self.grants.get(router_name)
        if grant is None or operation not in grant.operations:
            return None
        self.begin_turn(f"setup_{uuid.uuid4().hex[:8]}")
        return await self.app_call(router_name, operation, arguments)

    async def app_call(self, router_name: str, operation: str,
                       arguments: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """A call made by the application, not the model, within the current turn.

        Same permission, discovery, validation and recording path as model calls. Returns
        None when the profile does not grant the operation.
        """
        grant = self.grants.get(router_name)
        if grant is None or operation not in grant.operations:
            return None
        await self.handle(router_name, {"action": "list_tools"})
        return await self.handle(router_name, {"action": "call_tool", "tool_name": operation,
                                               "arguments": arguments or {}})

    def acknowledgement_source(self, router_name: str) -> Callable[[int], str | None] | None:
        """Phrase source for LiveKit's filler scheduler, or None when not in voice mode."""
        if not self.voice_acknowledgements:
            return None
        turn = self._turn()

        def source(_step: int) -> str | None:
            if turn.spoken_ack or not self._is_live(turn):
                return None
            turn.spoken_ack = True
            if self.on_spoken_ack is not None:
                try:
                    self.on_spoken_ack(turn.turn_id)
                except Exception:
                    log.exception("spoken acknowledgement listener failed")
            return ACK_PHRASES.get(router_name, ACK_DEFAULT)

        return source

    @property
    def current_turn_id(self) -> str | None:
        return self._current.turn_id if self._current is not None else None

    # -- tools ---------------------------------------------------------------------------

    def tools(self) -> list[RawFunctionTool]:
        return [build_router_tool(grant, self) for grant in self.grants.values()]

    async def handle(self, router_name: str, raw_arguments: dict[str, Any]) -> dict[str, Any]:
        grant = self.grants.get(router_name)
        turn = self._turn()
        if grant is None:  # defensive: the model only sees granted routers
            return self._finish(turn, router_name, "call_tool", None, "not_permitted", 0.0, [])

        args = dict(raw_arguments)
        if isinstance(args.get("arguments"), str):
            try:
                args["arguments"] = json.loads(args["arguments"] or "{}")
            except json.JSONDecodeError:
                pass
        try:
            inp = RouterInput.model_validate(args)
        except ValidationError as exc:
            return self._finish(
                turn, grant.name, str(args.get("action")), None, "invalid_arguments", 0.0, [],
                detail=exc.errors()[0]["msg"],
            )

        if inp.action == "list_tools":
            return await self._discover(grant, turn)
        return await self._execute(grant, turn, inp)

    # -- discovery -----------------------------------------------------------------------

    async def _discover(self, grant: Grant, turn: TurnState) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            tools = await asyncio.wait_for(
                self._list_tools(grant, turn), timeout=self._timeout(grant, turn)
            )
        except TimeoutError:
            return self._finish(turn, grant.name, "list_tools", None, "timeout", started, [])
        except Exception as exc:  # connection refused, protocol errors
            log.warning("discovery failed router=%s error=%s", grant.name, type(exc).__name__)
            return self._finish(turn, grant.name, "list_tools", None, "unavailable", started, [])

        if not self._is_live(turn):
            return self._finish(turn, grant.name, "list_tools", None, "stale_turn", started, [])

        allowed = [t for t in tools if t.name in grant.operations]
        turn.discovered[grant.name] = {t.name: t.inputSchema for t in allowed}
        catalog = [
            {"name": t.name, "description": t.description or "", "input_schema": t.inputSchema}
            for t in allowed
        ]
        result = self._finish(turn, grant.name, "list_tools", None, "ok", started, [])
        result["operations"] = catalog
        return result

    async def _list_tools(self, grant: Grant, turn: TurnState) -> list[Any]:
        async with self._client_factory(grant.spec, self._headers(turn)) as client:
            return await client.list_tools()

    # -- execution -----------------------------------------------------------------------

    async def _execute(self, grant: Grant, turn: TurnState, inp: RouterInput) -> dict[str, Any]:
        op = inp.tool_name
        keys = sorted(inp.arguments)
        if op not in grant.spec.operations:
            return self._finish(turn, grant.name, "call_tool", op or None, "unknown_operation", 0.0, keys)
        if op not in grant.operations:
            return self._finish(turn, grant.name, "call_tool", op, "not_permitted", 0.0, keys)
        schema = turn.discovered.get(grant.name, {}).get(op)
        if schema is None:
            return self._finish(turn, grant.name, "call_tool", op, "not_discovered", 0.0, keys)
        try:
            arguments = validate_arguments(schema, inp.arguments)
        except InvalidArguments as exc:
            return self._finish(
                turn, grant.name, "call_tool", op, "invalid_arguments", 0.0, keys, detail=str(exc)
            )
        if ungrounded := self._ungrounded_amounts(arguments):
            return self._finish(
                turn, grant.name, "call_tool", op, "invalid_arguments", 0.0, keys,
                detail=f"{', '.join(ungrounded)}: the customer has not stated this amount in "
                "this conversation. Ask them for the amount instead of assuming one.",
            )

        # Reads get at most one bounded retry inside the turn deadline, for a timeout, an
        # unreachable server or a transient backend error. Writes are never retried blindly:
        # the service layer resolves them by idempotency key.
        max_attempts = 1 if grant.spec.is_write(op) else 2
        result: dict[str, Any] = {}
        ack = self._schedule_acknowledgement(turn, grant.name)
        try:
            for attempt in range(1, max_attempts + 1):
                result = await self._call_once(grant, turn, op, arguments, keys, attempt)
                retry = (
                    is_transient(result)
                    and attempt < max_attempts
                    and turn.remaining() > grant.spec.timeout_s / 2
                    and self._is_live(turn)
                )
                if not retry:
                    break
        finally:
            if ack is not None:
                ack.cancel()
        return result

    def _schedule_acknowledgement(self, turn: TurnState, router_name: str) -> asyncio.Task[None] | None:
        """At most one short acknowledgement per turn, when a lookup runs past the threshold."""
        if self._on_slow is None or turn.acknowledged:
            return None

        async def fire() -> None:
            await asyncio.sleep(self.slow_after_s)
            if self._is_live(turn) and not turn.acknowledged:
                turn.acknowledged = True
                try:
                    self._on_slow(turn.turn_id, router_name)
                except Exception:
                    log.exception("acknowledgement listener failed")

        return asyncio.ensure_future(fire())

    async def _call_once(
        self,
        grant: Grant,
        turn: TurnState,
        op: str,
        arguments: dict[str, Any],
        keys: list[str],
        attempt: int,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        call = asyncio.ensure_future(self._call_tool(grant, turn, op, arguments))
        if not grant.spec.is_write(op):
            turn.inflight.add(call)
        try:
            res = await asyncio.wait_for(call, timeout=self._timeout(grant, turn))
        except TimeoutError:
            return self._finish(turn, grant.name, "call_tool", op, "timeout", started, keys, attempt=attempt)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if call.cancelled() and not turn.active and (task is None or task.cancelling() == 0):
                # Cancelled because the customer moved on to a new turn.
                return self._finish(turn, grant.name, "call_tool", op, "stale_turn", started, keys,
                                    attempt=attempt)
            raise
        except Exception as exc:
            log.warning("call failed router=%s op=%s error=%s", grant.name, op, type(exc).__name__)
            return self._finish(turn, grant.name, "call_tool", op, "unavailable", started, keys, attempt=attempt)
        finally:
            turn.inflight.discard(call)

        if res.is_error:
            detail = _content_text(res.content)[:300] or "error"
            return self._finish(
                turn, grant.name, "call_tool", op, "server_error", started, keys, attempt=attempt, detail=detail
            )

        envelope = res.structured_content
        if not isinstance(envelope, dict) or "data" not in envelope:
            return self._finish(
                turn, grant.name, "call_tool", op, "server_error", started, keys,
                attempt=attempt, detail="malformed result",
            )

        if not self._is_live(turn):
            # A committed write may still have happened; the record keeps it reconcilable.
            return self._finish(turn, grant.name, "call_tool", op, "stale_turn", started, keys, attempt=attempt)

        evidence = list(envelope.get("evidence") or [])
        turn.evidence.extend(evidence)
        outcome: Outcome = "empty" if envelope.get("empty") else "ok"
        result = self._finish(turn, grant.name, "call_tool", op, outcome, started, keys, attempt=attempt)
        result["data"] = envelope["data"]
        result["evidence"] = evidence
        if self._on_result is not None:
            try:
                self._on_result(grant.name, op, arguments, envelope["data"], evidence)
            except Exception:
                log.exception("result listener failed")
        return result

    async def _call_tool(self, grant: Grant, turn: TurnState, op: str, arguments: dict[str, Any]):
        async with self._client_factory(grant.spec, self._headers(turn)) as client:
            return await client.call_tool(op, arguments, raise_on_error=False)

    # -- helpers -------------------------------------------------------------------------

    def _ungrounded_amounts(self, arguments: dict[str, Any]) -> list[str]:
        if self._statements is None:
            return []
        return [k for k, v in arguments.items()
                if (k == "amount" or k.endswith("_amount")) and v is not None
                and not self._statements.amount_stated(v)]

    def _headers(self, turn: TurnState) -> dict[str, str]:
        token = issue_internal_token(self.identity, self._token_secret)
        return {IDENTITY_HEADER: token, "x-finserve-turn": turn.turn_id}

    def _timeout(self, grant: Grant, turn: TurnState) -> float:
        return max(0.1, min(grant.spec.timeout_s, turn.remaining()))

    def _finish(
        self,
        turn: TurnState,
        router: str,
        action: str,
        operation: str | None,
        outcome: str,
        started: float,
        arg_keys: list[str],
        *,
        attempt: int = 1,
        detail: str | None = None,
    ) -> dict[str, Any]:
        duration_ms = int((time.perf_counter() - started) * 1000) if started else 0
        record = CallRecord(
            turn_id=turn.turn_id,
            router=router,
            action=action,
            operation=operation,
            outcome=outcome,
            duration_ms=duration_ms,
            attempt=attempt,
            arg_keys=arg_keys,
        )
        turn.calls.append(record)
        _emit_span(record, self.identity.session_id)
        if self._on_record is not None:
            try:
                self._on_record(record)
            except Exception:  # recording must never break a customer turn
                log.exception("call record listener failed")

        result: dict[str, Any] = {"router": router, "action": action, "outcome": outcome}
        if operation:
            result["operation"] = operation
        if outcome in GUIDANCE:
            result["guidance"] = GUIDANCE[outcome]
        if detail:
            result["detail"] = detail
        return result


ACK_DEFAULT = "One moment, I'm checking that."
ACK_PHRASES = {
    "crm_mcp": "One moment, I'm pulling up your details.",
    "loan_mcp": "One moment, I'm checking your loan.",
    "policy_mcp": "One moment, I'm checking the policy.",
    "payment_mcp": "One moment, I'm checking your payments.",
    "service_mcp": "One moment, I'm working on your request.",
    "card_mcp": "One moment, I'm checking your card.",
}


def build_router_tool(grant: Grant, router: SessionRouter) -> RawFunctionTool:
    """Factory binding one granted router to a LiveKit raw function tool.

    The server URL is bound through the grant's spec; the model only supplies RouterInput.
    """

    async def invoke(raw_arguments: dict[str, object], context: RunContext) -> str:
        source = (router.acknowledgement_source(grant.name)
                  if raw_arguments.get("action") == "call_tool" and context is not None else None)
        if source is None:
            result = await router.handle(grant.name, dict(raw_arguments))
        else:
            # LiveKit plays the phrase only after the session has been idle for the
            # threshold, so a fast lookup is never acknowledged.
            async with context.with_filler(source, delay=router.slow_after_s, max_steps=1):
                result = await router.handle(grant.name, dict(raw_arguments))
        return json.dumps(result, default=str, ensure_ascii=False)

    return function_tool(
        invoke,
        raw_schema={
            "name": grant.name,
            "description": grant.spec.description,
            "parameters": ROUTER_PARAMETERS,
        },
    )


def _content_text(content: list[Any]) -> str:
    return " ".join(getattr(block, "text", "") for block in content or []).strip()


def _emit_span(record: CallRecord, session_id: str) -> None:
    # Allowlisted, non-content attributes only. Argument values and user text are excluded.
    end_ns = time.time_ns()
    span = tracer.start_span(
        f"mcp.{record.action}",
        start_time=end_ns - record.duration_ms * 1_000_000,
        attributes={
            "finserve.session_id": session_id,
            "finserve.turn_id": record.turn_id,
            "finserve.router": record.router,
            "finserve.action": record.action,
            "finserve.operation": record.operation or "",
            "finserve.outcome": record.outcome,
            "finserve.attempt": record.attempt,
            "finserve.duration_ms": record.duration_ms,
            "finserve.arg_keys": ",".join(record.arg_keys),
        },
    )
    span.end(end_time=end_ns)
