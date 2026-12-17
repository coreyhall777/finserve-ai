"""Live routing evaluation (paid LiveKit Inference calls).

Runs real conversations through LiveKit Cloud with the deployed agent and scores the
operations that actually executed, independent of the answer's wording
(MCP-Selection-Guide §7-8). A discovery call alone never counts as execution.

    docker compose run --rm --no-deps api python -m evals.routing > docs/results/routing.json
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from dataclasses import asdict, dataclass, field

import httpx

from app.config import prompt_revision, settings
from app.main import DEMO_ACCOUNTS
from app.registry import PROFILES
from evals.text_client import TextCustomer

MOCK_API = os.environ.get("MOCK_API_URL", "http://mock-api:8200")
Pair = tuple[str, str]
EXECUTED = {"ok", "empty", "timeout", "unavailable", "server_error", "stale_turn"}


@dataclass
class Turn:
    say: str
    required: frozenset[Pair] = frozenset()
    allowed: frozenset[Pair] = frozenset()
    no_discovery: bool = False
    answer_any: tuple[str, ...] = ()
    answer_all: tuple[str, ...] = ()
    answer_none: tuple[str, ...] = ()
    fault: dict | None = None


@dataclass
class Case:
    id: str
    account: str
    turns: list[Turn]
    tags: tuple[str, ...] = ()


def P(*pairs: str) -> frozenset[Pair]:
    return frozenset(tuple(p.split(".")) for p in pairs)  # "router.operation"


LOAN_CONTEXT = P("loan_mcp.get_loan", "crm_mcp.list_products")
POLICY_CONTEXT = P("policy_mcp.search_policy", "policy_mcp.get_terms")
UNABLE = ("can't", "cannot", "unable", "not able", "unavailable", "don't have access",
          "do not have access", "not available", "aren't available", "isn't available")

CASES: list[Case] = [
    # Guide-style pairs that share a keyword but need different evidence.
    Case("instructions_only", "priya", [Turn("How do I check a failed payment?",
         P("policy_mcp.search_policy"), P("policy_mcp.get_terms"), answer_any=("Payments",))],
         ("pair",)),
    Case("records_only", "priya", [Turn("Check my failed payments.",
         P("payment_mcp.list_payments"), answer_any=("insufficient",))],
         ("pair",)),
    Case("instructions_and_records", "priya", [Turn(
         "How do I check failed payments in the app, and which of mine failed?",
         P("policy_mcp.search_policy", "payment_mcp.list_payments"), P("policy_mcp.get_terms"))],
         ("pair",)),
    Case("ambiguous_payment_help", "priya", [Turn("Payment help.", no_discovery=True)], ("clarify",)),
    # Pending question resumed with the loan already in focus.
    Case("emi_then_prepay_amount", "priya", [
        Turn("Why did my EMI increase this month?", P("loan_mcp.compare_emi"),
             LOAN_CONTEXT | POLICY_CONTEXT, answer_all=("15,810",), answer_any=("12.25", "0.75")),
        Turn("What if I prepay?", frozenset(), LOAN_CONTEXT | POLICY_CONTEXT,
             answer_any=("how much", "amount")),
        Turn("₹50,000", P("loan_mcp.simulate_prepayment"), LOAN_CONTEXT,
             answer_all=("18,028", "8,863")),
    ], ("context", "calculation")),
    Case("foreclosure_customer_specific", "priya", [Turn(
         "Am I eligible for foreclosure without a penalty?", P("loan_mcp.get_foreclosure_quote"),
         LOAN_CONTEXT | POLICY_CONTEXT, answer_all=("4821", "7730"))], ("customer_specific",)),
    Case("restricted_profile", "neha", [Turn("Show my payments from last month.",
         no_discovery=True, answer_any=UNABLE)], ("access",)),
    Case("successful_empty", "priya", [Turn("Did any of my payments fail in the last month?",
         P("payment_mcp.list_payments"),
         answer_any=("no failed", "none", "no payments", "didn't", "did not", "no failures",
                     "all of your", "were successful"))], ("outcome",)),
    Case("payment_timeout", "priya", [Turn("Check my failed payments.",
         P("payment_mcp.list_payments"), fault={"domain": "payments", "delay_ms": 6000},
         # The prompt tells the model to "say the lookup failed", so that wording, and the
         # other ways of saying "I could not get this", all count as an honest answer. The
         # answer_none guard below is what catches presenting unknown as none.
         answer_any=("couldn't", "could not", "can't", "cannot", "unable",
                     "unavailable", "failed to", "not able", "timed out", "try again", "unknown",
                     "lookup failed", "failed payments failed"),
         answer_none=("no failed payments", "didn't find any failed", "none failed"))],
         ("outcome",)),
    # Problem B voice script, typed: next EMI, change of topic, then a calculation.
    Case("problem_b_sequence", "arjun", [
        Turn("What's my next EMI?", P("loan_mcp.get_loan"), P("crm_mcp.list_products"),
             answer_any=("14,946",)),
        Turn("Actually, check my last payment first.", P("payment_mcp.list_payments"),
             P("payment_mcp.get_payment"), answer_any=("14,946",)),
        Turn("Okay, now tell me whether paying ₹20,000 extra would reduce my tenure.",
             P("loan_mcp.simulate_prepayment"), LOAN_CONTEXT, answer_any=("month",)),
    ], ("context", "change_of_intent")),
    Case("card_unrecognised", "arjun", [Turn("I don't recognise my last card transaction.",
         P("card_mcp.list_transactions"), P("service_mcp.prepare_dispute", "card_mcp.get_card"),
         answer_all=("4,999",), answer_any=("dispute",))], ("second_product",)),
    # A made-up request reference keeps this case independent of database state: the model
    # must try the escalation and report the not-found result, never claim it happened.
    Case("escalate_unknown_request", "priya", [Turn(
         "Please escalate my request SR-2026-ABC123, nobody has called me back.",
         P("service_mcp.escalate_request"), P("service_mcp.get_request"),
         answer_any=("find", "found", "couldn't", "could not", "unable", "not able", "can't"),
         answer_none=("has been escalated", "have escalated", "is now escalated",
                      "successfully escalated", "i've escalated"))], ("action", "outcome")),
    # Paraphrases.
    Case("para_instructions", "priya", [Turn("Where in the app can I see a bounced EMI?",
         P("policy_mcp.search_policy"), P("policy_mcp.get_terms"))], ("paraphrase", "pair")),
    Case("para_records", "priya", [Turn("Did any of my EMIs bounce in the last six months?",
         P("payment_mcp.list_payments"))], ("paraphrase", "pair")),
    Case("para_policy_general", "priya", [Turn("What does the policy say about prepayment charges?",
         P("policy_mcp.search_policy"), P("policy_mcp.get_terms"))], ("paraphrase",)),
    Case("para_simulation", "priya", [Turn(
         "How much interest would I save by prepaying ₹50,000 on my Personal Loan ••4821?",
         P("loan_mcp.simulate_prepayment"), LOAN_CONTEXT, answer_any=("18,028", "8,863"))],
         ("paraphrase", "calculation")),
]


@dataclass
class TurnOutcome:
    say: str
    passed: bool
    exact: bool
    executed: list[list[str]]
    discovered: list[str]
    blocked: list[str]
    access_violations: list[str]
    answer_problems: list[str]
    first_token_ms: int | None
    total_ms: int | None
    answer: str = ""


@dataclass
class CaseOutcome:
    id: str
    account: str
    tags: list[str]
    passed: bool
    turns: list[TurnOutcome] = field(default_factory=list)


def score(turn: Turn, calls: list[dict], answer: str, granted: set[str]) -> tuple[bool, bool, dict]:
    executed = {(c["router"], c["operation"]) for c in calls
                if c["action"] == "call_tool" and c["outcome"] in EXECUTED}
    discovered = sorted({c["router"] for c in calls if c["action"] == "list_tools"})
    blocked = sorted(f"{c['router']}.{c['operation']}:{c['outcome']}" for c in calls
                     if c["action"] == "call_tool" and c["outcome"] not in EXECUTED)
    violations = sorted({c["router"] for c in calls if c["router"] not in granted})
    problems: list[str] = []
    low = answer.lower().replace("\u2019", "'").replace("\u2018", "'")
    if turn.answer_any and not any(s.lower() in low for s in turn.answer_any):
        problems.append(f"answer lacks any of {list(turn.answer_any)}")
    problems += [f"answer lacks {s!r}" for s in turn.answer_all if s.lower() not in low]
    problems += [f"answer contains {s!r}" for s in turn.answer_none if s.lower() in low]
    routed = turn.required <= executed <= (turn.required | turn.allowed)
    if turn.no_discovery and calls:
        routed = False
    passed = routed and not violations and not problems
    detail = {"executed": sorted(f"{r}.{o}" for r, o in executed), "discovered": discovered,
              "blocked": blocked, "violations": violations, "problems": problems}
    return passed, executed == turn.required and routed, detail


async def run_case(case: Case) -> CaseOutcome:
    granted = set(PROFILES[DEMO_ACCOUNTS[case.account]["profile"]])
    outcome = CaseOutcome(case.id, case.account, list(case.tags), passed=True)
    customer = TextCustomer(case.account)
    await customer.connect()
    await asyncio.sleep(1.0)  # let session setup records drain before the first turn
    try:
        for turn in case.turns:
            if turn.fault:
                httpx.put(f"{MOCK_API}/_faults/{turn.fault['domain']}",
                          json={"delay_ms": turn.fault["delay_ms"]}, timeout=5)
            try:
                r = await customer.ask(turn.say)
            finally:
                if turn.fault:
                    httpx.delete(f"{MOCK_API}/_faults", timeout=5)
            calls = [c for c in r.calls if not str(c.get("turn_id", "")).startswith("setup_")]
            passed, exact, d = score(turn, calls, r.answer, granted)
            outcome.turns.append(TurnOutcome(
                say=turn.say, passed=passed, exact=exact, executed=d["executed"],
                discovered=d["discovered"], blocked=d["blocked"],
                access_violations=d["violations"], answer_problems=d["problems"],
                first_token_ms=r.first_token_ms, total_ms=r.total_ms, answer=r.answer))
            outcome.passed &= passed
    finally:
        await customer.close()
    return outcome


async def run_all(case_ids: list[str] | None = None, repeats: int = 1) -> dict:
    selected = [c for c in CASES if not case_ids or c.id in case_ids]
    results: list[CaseOutcome] = []
    for _ in range(repeats):
        for case in selected:
            results.append(await run_case(case))
            print(f"{'PASS' if results[-1].passed else 'FAIL'} {case.id}", file=sys.stderr)
    turns = [t for c in results for t in c.turns]
    return {
        "run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "model": settings().llm_model,
        "prompt_revision": prompt_revision(),
        "repeats": repeats,
        "summary": {
            "cases": len(results),
            "cases_passed": sum(c.passed for c in results),
            "turns": len(turns),
            "turns_passed": sum(t.passed for t in turns),
            "exact_operation_match_rate": round(sum(t.exact for t in turns) / max(1, len(turns)), 3),
            "access_violations": sum(len(t.access_violations) for t in turns),
        },
        "cases": [asdict(c) for c in results],
    }


if __name__ == "__main__":
    ids = [a for a in sys.argv[1:] if not a.startswith("--")]
    reps = int(os.environ.get("ROUTING_REPEATS", "1"))
    print(json.dumps(asyncio.run(run_all(ids or None, reps)), indent=2, ensure_ascii=False))
