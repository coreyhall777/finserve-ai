# Demo script (about 12 minutes)

Open http://localhost:3000 in Chrome, Edge, Firefox or Safari (not an editor's built-in
preview), so the microphone works. The demo date is 10 Dec 2026. Reset data first:
`docker compose run --rm db-init`.

## 1. Precise, customer-specific answers (Priya, text), 4 min

| Say | Show |
|---|---|
| Why was my previous EMI different from my current one? | EMI card: ••4821 ₹15,653.41 → ₹15,810.24 after the 15 Nov rate reset (11.50% → 12.25%); ••7730 unchanged. Sources: schedule v2, policy POL-RATE-RESET v3 |
| What happens if I prepay ₹50,000? | Prepayment card for ••4821 (the loan under discussion): lower EMI ₹13,970.77 or 4 months sooner, saving ₹8,863.05 / ₹18,028.76, no charge; assumptions |
| And on the home improvement loan? | Amount reused. Charge ₹1,180; net saving ₹3,655.86 or ₹7,049.78 |
| Am I eligible for foreclosure without a penalty? | ••4821 yes (payoff ₹4,30,470.96); ••7730 no (3% + GST, payoff ₹1,62,425.83, charge-free after 14 more installments) |
| How much would I save if I prepay? | Asks for the amount; no system called |

Point at "Systems used this turn": discovery then call, outcome and time for each.

## 2. Failed payments and a dispute (Priya, text then button), 3 min

| Say | Show |
|---|---|
| Show me the payments that failed in the last six months. | Two failures with bank reason, retry and bounce charge; April excluded |
| Dispute the September one, I had enough balance that day. | Confirmation card: bounce charge ₹590 on the ₹15,653.41 installment; nothing filed yet |
| (press Confirm and file) | Request card with SR reference; Service requests panel updates |
| What's the status of my dispute? | Same reference, status submitted |
| Nobody has called me about it. Please escalate it. | `escalate_request` in the call trail; the request card turns to "Request escalated" (status escalated) and the assistant says a senior case handler contacts you within 2 working days |

## 3. Voice: follow-ups, interruption, change of intent (Priya), 3 min

Press **Start voice**.

1. "What's my next EMI?"
2. "Actually, check my last payment first."
3. "Okay, now tell me whether paying ₹20,000 extra would reduce my tenure." Expect: yes,
   by 1 month, saving ₹7,560.96, or a lower EMI of ₹15,074.45.
4. While it answers, start talking: "Wait, what's the foreclosure amount instead?"
   Playback stops and it answers the new question.
5. Press **Stop voice** and type a follow-up. The context carries over.

Slow-system rehearsal (in a terminal) before step 2:

```bash
docker compose exec mock-api python -c "import httpx;print(httpx.put('http://localhost:8200/_faults/payments',json={'delay_ms':2500}).text)"
```

Expect a spoken "One moment, I'm checking your payments." and "Still checking your
payments…" on screen. Reset with `httpx.delete('http://localhost:8200/_faults')`.

## 4. Second product on the same platform (Arjun), 1.5 min

| Say | Show |
|---|---|
| I don't recognise my latest card transaction. | QPY*DIGISTREAM SVCS ₹4,999 on 9 Dec, offer to dispute |
| Yes, dispute it. I never made that purchase. | The same confirmation card, now for a card transaction |
| Yes | Filed through the same service; reference and status |

Explain: card support was one MCP server, one registry entry and one resolver. The router,
agent, confirmation and request handling are unchanged.

## 5. Permissions and failures, 1 min

- Neha: "What's my loan balance?" Not available in this session; no lookups appear.
- Payments down:
  `docker compose exec mock-api python -c "import httpx;print(httpx.put('http://localhost:8200/_faults/payments',json={'error_rate':1}).text)"`.
  "Did any payments fail?" The lookup failed; the assistant does not say "none".

Close on the Responsiveness panel (this session's p50 and p95) and
[results/latency.md](results/latency.md).
