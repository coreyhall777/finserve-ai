# FinServe AI

Loan servicing assistant for the Blue Machines FDE assessment: one LiveKit conversation
across text and voice, with evidence gathered from simulated enterprise systems through
permissioned MCP routers. All data is fictional and no money moves.

Design: see the architecture document supplied with the assessment. Build status: steps 1-3
(live integration, enterprise fixtures, routing) complete; see `docs/results/` for the
live routing evaluation.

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
| api | Demo sign-in, room tokens with signed agent dispatch, customer views |
| agent | LiveKit AgentSession; STT, LLM and TTS through LiveKit Inference |
| mcp-crm, -loan, -policy, -payment, -service, -card | Six FastMCP adapters (Streamable HTTP, private network) |
| mock-api | Simulated enterprise systems with latency and failure injection |
| db / db-init | PostgreSQL with synthetic fixtures, reloaded on every start |

Fault injection for rehearsals (from inside the network):
`docker compose exec api python -c "import httpx; print(httpx.put('http://mock-api:8200/_faults/payments', json={'delay_ms': 1500}).json())"`
