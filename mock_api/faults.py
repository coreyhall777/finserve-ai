"""Configurable latency and failure injection for the simulated enterprise systems.

Defaults give each system a different response time. FAULTS overrides them at startup,
for example:  FAULTS="payments:delay_ms=1500;loans:error_rate=0.2"
Tests and demo rehearsals can change faults at runtime through the internal /_faults API.
"""

from __future__ import annotations

import asyncio
import os
import random
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Fault:
    delay_ms: int = 0
    jitter_ms: int = 0
    error_rate: float = 0.0


DEFAULTS: dict[str, Fault] = {
    "crm": Fault(delay_ms=60, jitter_ms=40),
    "loans": Fault(delay_ms=140, jitter_ms=80),
    "payments": Fault(delay_ms=320, jitter_ms=180),
    "policy": Fault(delay_ms=110, jitter_ms=60),
    "service": Fault(delay_ms=220, jitter_ms=120),
    "cards": Fault(delay_ms=180, jitter_ms=100),
}


def _parse(spec: str) -> dict[str, Fault]:
    faults: dict[str, Fault] = {}
    for part in filter(None, (p.strip() for p in spec.split(";"))):
        domain, _, settings = part.partition(":")
        fault = DEFAULTS.get(domain.strip(), Fault())
        for item in filter(None, (s.strip() for s in settings.split(","))):
            key, _, value = item.partition("=")
            key = key.strip()
            if key in ("delay_ms", "jitter_ms"):
                fault = replace(fault, **{key: int(value)})
            elif key == "error_rate":
                fault = replace(fault, error_rate=float(value))
        faults[domain.strip()] = fault
    return faults


class FaultTable:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._faults = {**DEFAULTS, **_parse(os.environ.get("FAULTS", ""))}
        if os.environ.get("MOCK_LATENCY", "on") == "off":
            self._faults = {k: Fault() for k in self._faults}

    def get(self, domain: str) -> Fault:
        return self._faults.get(domain, Fault())

    def set(self, domain: str, fault: Fault) -> None:
        self._faults[domain] = fault

    def snapshot(self) -> dict[str, dict]:
        return {k: vars(v) for k, v in self._faults.items()}

    async def apply(self, domain: str) -> bool:
        """Sleep for the configured latency; return True if this call should fail."""
        fault = self.get(domain)
        delay = fault.delay_ms + (random.randint(0, fault.jitter_ms) if fault.jitter_ms else 0)
        if delay:
            await asyncio.sleep(delay / 1000)
        return fault.error_rate > 0 and random.random() < fault.error_rate


FAULTS = FaultTable()
