# Measured results

Conditions: 13 Dec 2026, Docker Compose on a MacBook (Colima), LiveKit Cloud and LiveKit
Inference over the public internet, model `google/gemini-2.5-flash`, prompt revision
`3f83ddb56c`. Mock systems at their default simulated latencies (CRM 60 ms, policy 110 ms,
loans 140 ms, cards 180 ms, service 220 ms, payments 320 ms, each plus jitter). Each case
ran in a fresh conversation, three repeats, through the same LiveKit text path the browser
uses. Raw data: [latency-text.json](latency-text.json).

## Text responsiveness

| Turn type | n | Model round trips | First token p50 / p95 (ms) | Answer card p50 / p95 (ms) | Full answer p50 (ms) |
|---|---:|---:|---:|---:|---:|
| No lookup (clarifying question) | 3 | 1 | 1,080 / 1,088 | – | 1,138 |
| One-system lookup (policy, payments, card) | 9 | 3 | 2,601 / 3,956 | 2,163 / 3,430 | 2,857 |
| Complex (EMI change, prepayment, foreclosure) | 9 | 3 | 2,499 / 3,184 | 2,042 / 2,753 | 2,844 |

Errors: 0 of 21 turns.

Against the design targets:

- **Text first token, target under 800 ms for simple turns: not met (1.08 s).** A turn with
  no lookup is one model step (about 0.55 s to first token at p50) plus about 0.4 s for
  the message to travel through LiveKit to the agent and back.
- **Complex lookup to verified answer card, target under 3 s: met at p50 (2.04 s) and p95
  (2.75 s).**
- Every lookup turn takes three model steps: discovery, call, answer. The card arrives
  after the call step, before the written answer.

## Where a turn's time goes

The agent logs each model step (`finserve.llm_step`) and its own turn setup
(`finserve.turn_setup`). Over this run's 156 model steps:

| Part of a turn | Time |
|---|---|
| Agent turn setup (history trim, instructions, decision check) | about 1 ms |
| One model step, time to first token | p50 572 ms, p95 1,602 ms |
| One model step, complete | p50 654 ms |
| Discovery (list_tools) | 51–68 ms |
| Operation (router call, including simulated system latency) | 201–441 ms |
| LiveKit transport, browser to agent and back | about 0.4 s |

Reasoning tokens were zero on every step, and most of the prompt (about 2.2k of 2.6k
tokens) was served from the provider's prompt cache, so neither is a lever.

## Model choice

The same checks ran on three models on the same day and LiveKit project, with the same
prompt (revision `39a89f9063`): the routing evaluation, the latency run above, the
assessment's example questions, and the three dispute flows.

| | gpt-5.4-mini (original) | gemini-2.5-flash (chosen) | gpt-4o-mini |
|---|---|---|---|
| Routing evaluation | 15/15 | 15/15 | 14/15 |
| First token, no lookup, p50 | 1,250 ms | 1,052 ms | 1,417 ms |
| First token, one-system lookup, p50 / p95 | 3,534 / 4,459 ms | 2,680 / 4,327 ms | 3,974 / 4,197 ms |
| First token, complex, p50 / p95 | 3,201 / 6,011 ms | 2,370 / 2,909 ms | 4,553 / 6,706 ms |
| One model step, time to first token, p50 | 938 ms | 554 ms | 1,057 ms |
| Answer errors on the example questions | none | none | 1 (EMI question answered for the wrong loan) |
| Dispute flows (typed yes, button, cancel) | all correct | all correct | all correct |

Gemini 2.5 Flash also answered "what are my options" and the foreclosure question for both
loans, where GPT-5.4 mini answered only for the loan in focus. It asked "which loan?" for
a prepayment where the EMI result had already singled one out; a prompt rule now covers
that (revision `3f83ddb56c`), and the final run above confirms it. Also measured in a
round-trip benchmark with the real prompt and tools, and not chosen: the Responses API
and the priority tier (no faster), gpt-4.1-mini and gpt-4.1 (no faster), gpt-5.4-nano,
gemini-3.1-flash-lite and gpt-5.6-luna (slower), grok-4-1-fast (much slower).
gemini-2.5-flash-lite was the fastest per step (about 0.45 s) but was not evaluated for
accuracy.

## Backend time per operation (router call, including simulated system latency)

| Operation | n | p50 (ms) | p95 (ms) |
|---|---:|---:|---:|
| list_tools (discovery, any server) | 18 | 51–68 | 66–77 |
| policy_mcp.search_policy | 3 | 201 | 212 |
| loan_mcp.compare_emi | 3 | 261 | 268 |
| loan_mcp.get_foreclosure_quote | 3 | 263 | 271 |
| loan_mcp.simulate_prepayment | 3 | 269 | 290 |
| card_mcp.get_card | 3 | 314 | 323 |
| payment_mcp.list_payments | 3 | 441 | 441 |

The backend accounts for at most about 0.6 s of a turn. A lookup of more than 800 ms
(tested by slowing payments to 2 s) triggers "Still checking…" on screen and, in voice, one
spoken acknowledgement.

## Voice

Voice timing is measured by the agent from LiveKit session events and appears in the
dashboard's Responsiveness panel. To collect a cohort, use voice in the browser, then run:

```bash
docker compose logs agent --no-log-prefix | python3 evals/latency_report.py
```

| Metric | Boundary | Target |
|---|---|---|
| voice_first_audio | end of customer speech (VAD) to first assistant audio | under 1.2 s, simple turns |
| voice_ack / voice_answer | the same, when a slow lookup triggered the acknowledgement | reported separately |
| interruption_stop | customer speech onset while the assistant speaks, to playback stopping | under 250 ms |

Not yet measured: this run had no live microphone. Expect voice first audio to be about
the text first-token time plus speech-to-text endpointing and text-to-speech time to
first byte. Interruption needs at least 0.3 s of speech (the configured minimum), so the
250 ms target is not reachable without lowering that threshold.

## Correctness and safety

| Check | Result |
|---|---|
| Live routing evaluation (expected vs executed operations) | 15/15 cases, 19/19 turns, exact match 1.0, 0 access violations ([routing.json](routing.json)), prompt revision `3f83ddb56c` |
| Same, after adding escalation and the 5xx retry (17 Dec 2026, prompt revision `00505a1f4e`, 16th case added) | 16/16 cases, 20/20 turns, exact match 1.0, 0 access violations ([routing-escalation.json](routing-escalation.json)) |
| Deterministic tests (router contract, validation, MCP servers, API, disputes, voice metrics) | 172 passed when the latency figures above were recorded; 186 passed on 17 Dec 2026 after escalation and the 5xx retry |
| Duplicate requests after repeat confirmation or retry | 0 (unique key per customer and idempotency key; repeat-click and retry tests) |
