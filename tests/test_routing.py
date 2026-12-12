"""Live routing evaluation as pytest cases (paid). Run: pytest -m live tests/test_routing.py"""

from __future__ import annotations

import pytest

from evals.routing import CASES, run_case

pytestmark = pytest.mark.live


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
async def test_routing_case(case):
    outcome = await run_case(case)
    for turn in outcome.turns:
        assert not turn.access_violations, f"access violation: {turn.access_violations}"
    failures = [(t.say, t.executed, t.answer_problems, t.answer[:300]) for t in outcome.turns if not t.passed]
    assert not failures, failures
