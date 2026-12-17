# FinServe AI: architecture, decisions and trade-offs

A loan servicing assistant that answers customer-specific questions from simulated
enterprise systems, over text and live voice in one conversation, and files disputes only
after the customer confirms. All data is fictional and no money moves.

Measured results: [results/latency.md](results/latency.md) and
[results/routing-step3.json](results/routing-step3.json). Demo:
[demo-script.md](demo-script.md).

## 1. Runtime

```mermaid
flowchart LR
    UI["Next.js dashboard"] -->|/api proxy| API["FastAPI"]
    API -->|room token + signed dispatch| LK["LiveKit Cloud room"]
    UI <-->|text, audio, cards, metrics| LK
    LK <--> W["Agent worker (LiveKit Agents)"]
    W <-->|STT · LLM · TTS| INF["LiveKit Inference"]
    W --> R["Session router + permission registry"]
    R --> M["Six FastMCP servers"]
    API --> S
    M --> S["Mock enterprise systems"]
    S --> DB[("PostgreSQL")]
    W -.->|OTel, allowlisted| LF["Langfuse"]
```

| Component | Responsibility |
|---|---|
| Next.js (`frontend/`) | Dashboard: account overview, chat with captions, answer cards with sources, dispute confirmation, request tracking, call trail, measured responsiveness |
| FastAPI (`app/main.py`) | Demo sign-in, room tokens with signed agent dispatch, account overview, button decisions, request reads |
| Agent worker (`app/agent.py`) | One session per room; turn lifecycle, text and voice, confirmations, cards, voice metrics |
| Router (`app/router.py`, `app/registry.py`) | Per-session permissioned access to MCP servers: discovery, validation, timeouts, retries, recording |
| FastMCP servers (`servers/`) | Six thin adapters (CRM, loans, policy, payments, service, cards) over Streamable HTTP |
| Mock systems (`mock_api/`) | Own the data, enforce customer access, inject latency and failures |
| Domain logic (`domains/`) | Decimal loan maths and versioned policy rules |

Everything runs in Docker Compose. Only the web app publishes a host port; the API, MCP
servers, mock systems and database stay on the private network.

Models, all through LiveKit Inference: Deepgram Nova-3 (speech-to-text), Gemini 2.5 Flash
(language and tool selection), Cartesia Sonic-3 (speech). The design started with GPT-5.4
mini; Gemini 2.5 Flash replaced it after a measured comparison (same routing evaluation,
answer checks and latency run): equal routing accuracy, about 40% shorter model steps.
See [results/latency.md](results/latency.md#model-choice). The model is one setting
(`LLM_MODEL`).

## 2. One conversation across text and voice

The browser joins one private room in text mode. "Start voice" turns on the microphone and
speech output in the same session: the conversation, references and pending actions carry
over. Each customer turn, typed or spoken:

1. starts a new router turn, which invalidates the previous one and cancels its reads
   still in flight;
2. refreshes the session context (date, unavailable capabilities, verified references
   such as the loan under discussion or the pending proposal);
3. drops earlier tool calls from the model context, so discovery cannot be reused across
   turns and the context stays small.

Answers stream as text. In voice, LiveKit plays them as speech, and live captions show
both sides. Verified results arrive as cards next to the reply. Cards from a superseded
turn are discarded.

## 3. Choosing evidence: the MCP router contract

The model sees one tool per granted router, each taking
`{action: list_tools | call_tool, tool_name, arguments}`.

- **Discovery before call, per turn.** `call_tool` is rejected unless the operation was
  discovered in this turn. Discovery returns only the operations the profile grants.
- **Allowlist and fixed addresses.** The registry maps profiles to routers and operations;
  server URLs come from configuration, never from the model.
- **Validation.** Arguments are checked against the discovered schema. Identity and URL
  keys are refused, and ID, date, amount and month formats are enforced.
- **Grounding guard.** An `amount` the customer did not state in the conversation is
  refused, so the model cannot invent a prepayment amount.
- **Outcomes, not exceptions.** Every call returns one of `ok`, `empty`, `not_permitted`,
  `unknown_operation`, `not_discovered`, `invalid_arguments`, `timeout`, `unavailable`,
  `server_error` or `stale_turn`. The prompt says how to handle each. `empty` (nothing
  found) and `unavailable` (unknown) are never confused.
- **Bounded retries.** A read gets at most one retry within the 8 s turn deadline, for a
  timeout, an unreachable server or a transient backend error (a 5xx or an upstream
  timeout reported by the MCP server; a not-found or rejection is a definite answer and is
  never retried). A write
  is never retried blindly.
- **Recording.** Each call produces `{router, action, operation, outcome, duration}`. The
  record goes to the UI call trail and to an allowlisted OpenTelemetry span (no argument
  values or customer text).
- **Identity.** The worker signs a short-lived internal token (customer, session,
  profile). Every MCP and mock-system request carries it, and the systems enforce
  ownership themselves.

The routing evaluation (`evals/routing.py`) runs 16 cases. They include similar questions
that need different evidence ("How do I check a failed payment?" against "Check my failed
payments"), restricted profiles, faults, grounding and an escalation of a request that does not exist. The last run
(17 December 2026, after escalation and the 5xx retry were added) passed every case with no access
violations.

## 4. Correctness and evidence

The model chooses and explains; the backend computes every figure.

- **Loan maths** (`domains/loan_math.py`): Decimal, monthly reducing balance, interest
  rounded to paise, final installment adjusted to close at zero. Each simulation checks
  that principal reconciles and the balance closes.
- **Policies** are versioned, with effective dates and structured rule parameters.
  Prepayment and foreclosure charges and the bounce charge are evaluated from those
  parameters, so changing a policy needs no code change.
- **EMI explanation** compares scheduled installments before and after a documented event
  (a rate reset), kept separate from actual debits and fees.
- **Evidence.** Each result carries its sources (loan schedule version and snapshot date,
  policy ID, version and effective date, payment ledger). Each card shows them.

## 5. Authorized actions

One dispute service covers loan debits and card transactions:

1. `prepare_dispute` checks the item and its ownership and applies the dispute window.
   It stores a pending proposal (customer, session, item, contested amount, reason,
   10-minute expiry, server-generated idempotency key) and files nothing. For a failed
   debit that was collected on retry, the contested amount is the bounce charge, not the
   installment.
2. The customer confirms with the card's button (FastAPI records the decision, then
   notifies the worker through the LiveKit server API). Or they say or type an
   unambiguous yes or no in the next turn, which the worker recognises by a strict whole-reply match
   (`app/confirmation.py`). Anything less clear goes back to the model, which asks again.
3. The application, not the model, submits. Submission checks the stored decision,
   revalidates ownership and inserts once per idempotency key, so a repeat or retry
   returns the existing request. The model reports the verified reference it is given.

**Escalation.** `escalate_request` flags one of the customer's own open requests for a
senior case handler and records the reason. It needs no proposal, because it files nothing
new and moves no money: only the status of a request the customer already owns changes.
It is still a write: the router never retries it, the Service Operations system checks
ownership and runs the update under a row lock, repeating it returns the request unchanged
(`escalated: false`), and an escalated request stays open, so the same item cannot be
disputed twice. The response carries the escalation policy (`POL-ESCALATE`) so the
assistant states the timeline as written.

## 6. Reusable platform capability

The reusable capability is the **permissioned routing and action layer**: registry,
session router, dispute and request service, and cards. A new product reuses it unchanged.

The second workflow (credit cards) was added with:

- one FastMCP server (`servers/card.py`) and its mock endpoints;
- one registry entry with its operations, and a profile granting it (`loan_cards`);
- one subject resolver in the dispute service (`SUBJECT_RESOLVERS["card_transaction"]`);
- fixtures and tests.

`router.py`, `agent.py`, the confirmation flow, the request service and the UI cards did
not change. Arjun's card dispute runs through the same proposal, confirmation,
idempotency and tracking path as Priya's loan dispute.

Adding an operation, for example a repayment-statement request:

1. Add the endpoint to the owning mock system and a tool to its FastMCP server.
2. Add the operation to the router's operations in `app/registry.py` (and to `writes` if
   it changes state), and grant it to the profiles that need it.
3. Add a server test and a routing case. If it creates a request, add a subject resolver
   to the service, and it inherits confirmation and idempotency.

## 7. Security controls

- **Identity:** set by the server. The browser picks a demo account key; FastAPI decides
  customer and profile, and puts them in a signed room-token dispatch the browser cannot
  alter.
- **Least privilege:** the model only sees granted routers and operations; the restricted
  profile (Neha) cannot reach loans, payments or the CRM.
- **Ownership:** every system checks it on every request, including at submission.
- **Writes:** filing a request needs a recorded customer decision tied to the session's
  active proposal (escalating one's own open request is the only write without a
  proposal; see section 5). The model cannot confirm.
- **Server-only notifications:** decision notifications are accepted only from the server
  SDK (packets from room participants are ignored).
- **Telemetry:** allowlisted attributes only, no transcripts, audio, names or tool
  payloads. Recording is off.
- **Secrets:** stay on the server; room names are opaque.

## 8. Failures

| Failure | Behaviour |
|---|---|
| Slow system | Independent reads continue; after about 800 ms the UI shows "Still checking…" and voice plays one short acknowledgement; the customer can interrupt |
| Transient read failure (timeout, unreachable server, 5xx from the system) | One bounded retry within the turn deadline; both attempts appear in the call trail |
| System unavailable | The answer says the lookup failed and never presents unknown as none; other parts of the answer still come through |
| Write response lost | Submission is repeated once (idempotent); if still unresolved, the assistant says filing is not confirmed |
| Customer interrupts | Playback stops; the old turn's reads are cancelled and late results and cards are dropped; a submitted write still completes and is reconciled by its key |
| Overview system down | That dashboard section shows unavailable; the rest loads |

Faults can be injected at runtime (`/_faults` on the mock systems); the README shows how.

## 9. Performance

See [results/latency.md](results/latency.md) for measured numbers and conditions. The
agent logs every model step (`finserve.llm_step`: time to first token, duration, prompt
and cached tokens) and its own turn setup (`finserve.turn_setup`), so a turn's time can be
split exactly. Most of it goes on model steps. A lookup turn takes three: discovery, call,
answer. Each step costs a fixed gateway and model time-to-first-token even when the model
only emits a short tool call; the agent's own work per turn is about 1 ms and backend
calls are 0.05 to 0.6 s.

What was done: choosing the model by measurement (see above). Reasoning is not a factor
(zero reasoning tokens), and the prompt prefix is already served from the provider's cache.

What was considered and not done:

- **Discovery by the application at turn start.** Saves one model step per lookup turn
  (about 0.5 s with Gemini 2.5 Flash), but the model would no longer choose which server
  to discover, every turn would fetch every granted catalog, and every new workflow would
  grow every prompt. The model-led pattern scales better to more workflows, so it stays.
- **A smaller model for routing only.** Smaller models tested slower or less accurate
  (gpt-4o-mini failed a routing case and answered an EMI question about the wrong loan).

## 10. Toward 1,000 concurrent conversations

FastAPI is stateless and scales horizontally. Agent workers are room-bound; LiveKit
dispatches rooms by worker load. Proposals, decisions and requests are durable in
PostgreSQL. The session's verified references are in worker memory, so a restarted worker
loses them and must look them up again; persisting them per session is the next step.
Before scaling:

- pool and bound concurrent requests per downstream system;
- check model and voice quotas;
- load-test the backend with synthetic text sessions, and media latency with a smaller
  real voice cohort, reported separately.

## 11. Known limitations

- Voice numbers come from the agent's session events while you use voice in the browser.
  The automated latency run is text only.
- With speech output off at session start, LiveKit disables transcript-to-audio
  synchronisation, so captions can run slightly ahead of speech.
- A short minimum interruption (0.3 s) makes barge-in responsive, but background noise
  can pause a reply (it resumes).
- The demo date is fixed at 10 Dec 2026, so relative periods are reproducible. Proposal
  expiry uses real time.
- Single region, single worker process; no load test was run.
