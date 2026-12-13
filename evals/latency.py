"""Text responsiveness and backend latency, measured against the running stack.

Each case runs in a fresh session (a fresh conversation), REPEATS times. Paid LiveKit
Inference calls. Run inside Compose:

    docker compose run -T --rm --no-deps -e LATENCY_REPEATS=3 api python -m evals.latency \
        > docs/results/latency-text.json

Progress goes to stderr; the JSON report goes to stdout.

Boundaries, as the design defines them:
  first_token  send -> first answer token received by the client (text responsiveness)
  answer_card  send -> first verified result card (complex lookup)
  total        send -> last answer segment
  backend      per MCP operation, router call duration (includes the mock system's latency)
Model round trips per turn are counted from the call trail: one per tool step plus the
final answer, so discovery's extra step is visible.
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone

from app.config import prompt_revision, settings

from .text_client import TextCustomer

REPEATS = int(os.environ.get("LATENCY_REPEATS", "3"))

# (label, account, kind, message). "simple" needs no lookup; "lookup" needs one system;
# "complex" needs a calculation or several sources.
CASES = [
    ("clarify", "priya", "simple", "Payment help."),
    ("policy", "priya", "lookup", "What is the bounce charge policy?"),
    ("failed_payments", "priya", "lookup", "Show me the payments that failed in the last six months."),
    ("emi_change", "priya", "complex", "Why was my previous EMI different from my current one?"),
    ("prepayment", "priya", "complex", "What happens if I prepay ₹50,000 on my personal loan?"),
    ("foreclosure", "priya", "complex", "Am I eligible for foreclosure without a penalty?"),
    ("card_balance", "arjun", "lookup", "What's my card balance?"),
]


def pct(values: list[float], p: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = min(len(ordered) - 1, max(0, -(-p * len(ordered) // 100) - 1))
    return int(ordered[int(rank)])


def model_steps(calls: list[dict]) -> int:
    """Model round trips: each run of same-action calls is one tool step (parallel calls in
    a step share it), plus the final answer. Retries do not add a step."""
    steps, previous = 0, None
    for c in calls:
        if c.get("attempt", 1) > 1:
            continue
        if c.get("action") != previous:
            steps += 1
            previous = c.get("action")
    return steps + 1


async def run_case(label: str, account: str, message: str) -> dict:
    c = TextCustomer(account)
    await c.connect()
    await asyncio.sleep(1.5)  # let the session's setup lookup finish
    try:
        r = await c.ask(message)
    finally:
        await c.close()
    return {
        "case": label,
        "first_token_ms": r.first_token_ms,
        "answer_card_ms": r.card_ms,
        "total_ms": r.total_ms,
        "model_round_trips": model_steps(r.calls),
        "calls": [{k: x.get(k) for k in ("router", "action", "operation", "outcome", "duration_ms", "attempt")}
                  for x in r.calls],
    }


async def main() -> None:
    runs: list[dict] = []
    for rep in range(REPEATS):
        for label, account, kind, message in CASES:
            try:
                result = await run_case(label, account, message)
                result.update(kind=kind, repeat=rep)
            except Exception as exc:  # a failed turn is a result, not a crash
                result = {"case": label, "kind": kind, "repeat": rep, "error": type(exc).__name__}
            runs.append(result)
            print(json.dumps({k: result.get(k) for k in ("case", "first_token_ms", "answer_card_ms",
                                                          "total_ms", "model_round_trips", "error")}),
                  file=sys.stderr, flush=True)

    summary: dict[str, dict] = {}
    for kind in ("simple", "lookup", "complex"):
        rows = [r for r in runs if r.get("kind") == kind and "error" not in r]
        summary[kind] = {
            "n": len(rows),
            "first_token_p50": pct([r["first_token_ms"] for r in rows if r["first_token_ms"]], 50),
            "first_token_p95": pct([r["first_token_ms"] for r in rows if r["first_token_ms"]], 95),
            "answer_card_p50": pct([r["answer_card_ms"] for r in rows if r["answer_card_ms"]], 50),
            "answer_card_p95": pct([r["answer_card_ms"] for r in rows if r["answer_card_ms"]], 95),
            "total_p50": pct([r["total_ms"] for r in rows if r["total_ms"]], 50),
            "model_round_trips_median": statistics.median([r["model_round_trips"] for r in rows]) if rows else None,
        }
    backend: dict[str, list[int]] = defaultdict(list)
    for r in runs:
        for c in r.get("calls", []):
            if c["outcome"] in ("ok", "empty"):
                key = f"{c['router']}.{c['operation'] or c['action']}"
                backend[key].append(c["duration_ms"])
    backend_summary = {k: {"n": len(v), "p50": pct(v, 50), "p95": pct(v, 95)} for k, v in sorted(backend.items())}

    report = {
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": settings().llm_model,
        "prompt_revision": prompt_revision(),
        "repeats": REPEATS,
        "errors": sum(1 for r in runs if "error" in r),
        "summary": summary,
        "backend": backend_summary,
        "runs": runs,
    }
    print(json.dumps({"summary": summary, "backend": backend_summary}, indent=2), file=sys.stderr)
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
