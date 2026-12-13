"""Summarise voice measurements from the agent's log (standard library only).

The agent logs one JSON line per measurement while voice is on (fields finserve_metric
and finserve_value_ms). After a
voice session in the browser, run on the host:

    docker compose logs agent --no-log-prefix | python3 evals/latency_report.py

Metrics: voice_first_audio (end of speech to first audible reply), voice_ack (to the
spoken acknowledgement, slow lookups only), voice_answer (to the answer after an
acknowledgement), interruption_stop (speech onset while the agent talks to playback stop).
"""

from __future__ import annotations

import json
import math
import sys
from collections import defaultdict

TARGETS = {"voice_first_audio": 1200, "interruption_stop": 250}


def pct(values: list[float], p: float) -> int:
    ordered = sorted(values)
    return int(ordered[min(len(ordered) - 1, max(0, math.ceil(p / 100 * len(ordered)) - 1))])


def main() -> None:
    samples: dict[str, list[float]] = defaultdict(list)
    for line in sys.stdin:
        start = line.find("{")
        if start < 0 or "finserve_metric" not in line:
            continue
        try:
            record = json.loads(line[start:])
        except ValueError:
            continue
        samples[record["finserve_metric"]].append(float(record["finserve_value_ms"]))
    if not samples:
        print("No voice measurements found. Use voice in the browser first.")
        return
    print(f"{'metric':<22}{'n':>4}{'p50':>8}{'p95':>8}{'target':>9}")
    for name in ("voice_first_audio", "voice_ack", "voice_answer", "interruption_stop"):
        values = samples.get(name, [])
        if values:
            target = TARGETS.get(name)
            print(f"{name:<22}{len(values):>4}{pct(values, 50):>8}{pct(values, 95):>8}"
                  f"{(str(target) if target else '-'):>9}")


if __name__ == "__main__":
    main()
