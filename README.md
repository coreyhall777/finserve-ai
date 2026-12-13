# FinServe AI

Loan servicing assistant for the Blue Machines FDE assessment: one LiveKit conversation
across text and voice, with evidence gathered from simulated enterprise systems through
permissioned MCP routers. All data is fictional and no money moves.

Design: see the architecture document supplied with the assessment. Build status: steps 1-4
(live integration, enterprise fixtures, routing, loan logic and confirmed disputes)
complete; see `docs/results/` for the live routing evaluation.

## Run

Everything runs in Docker Compose. Only the web app publishes a host port (3000).

```bash
cp .env.example .env        # add LiveKit Cloud keys; generate the two internal secrets
docker compose up -d --build
open http://localhost:3000
```

Without LiveKit keys, every service except the agent worker starts and the deterministic
tests pass; starting a conversation returns "LiveKit is not configured".

## Test

```bash
# Deterministic: router contract, validation, MCP servers, identity, faults. No model calls.
docker compose run --rm --no-deps api pytest -q

# Live routing evaluation (paid LiveKit Inference calls through LiveKit Cloud).
docker compose run --rm --no-deps api pytest -m live
docker compose run --rm --no-deps -e ROUTING_REPEATS=2 api python -m evals.routing > docs/results/routing.json
```

## Services

| Service | Role |
|---|---|
| frontend | Next.js customer app; proxies `/api` to FastAPI on the private network |
| api | Demo sign-in, room tokens with signed agent dispatch, customer views, dispute decisions |
| agent | LiveKit AgentSession; STT, LLM and TTS through LiveKit Inference |
| mcp-crm, -loan, -policy, -payment, -service, -card | Six FastMCP adapters (Streamable HTTP, private network) |
| mock-api | Simulated enterprise systems with latency and failure injection |
| db / db-init | PostgreSQL with synthetic fixtures, reloaded on every start |

Fault injection for rehearsals (from inside the network):
`docker compose exec api python -c "import httpx; print(httpx.put('http://mock-api:8200/_faults/payments', json={'delay_ms': 1500}).json())"`

## Disputes: confirm before filing

One dispute flow serves loan debits and card transactions.

1. The model calls `service_mcp.prepare_dispute`. The service stores a pending proposal
   (customer, session, item, amount, reason, 10-minute expiry, server-generated idempotency
   key) and files nothing. The browser shows a confirmation card.
2. The customer decides, by one of:
   - **Button.** `POST /api/proposals/{id}/decision` records the decision for the signed-in
     customer and session, then notifies the agent worker through the LiveKit server API.
   - **Voice or typed reply.** A short, unambiguous yes or no to the proposal shown in the
     previous turn (`app/confirmation.py`) is recorded by the worker. Anything less clear
     goes to the model, which asks again.
3. The worker files the dispute itself through the same router path (`submit_dispute`).
   Submission checks the stored decision and revalidates ownership. It creates the request
   once per idempotency key, so a repeat or retry returns the existing request. The model
   only reports the verified reference it is given.

`GET /api/requests/{id}` reads one of the signed-in customer's requests.

