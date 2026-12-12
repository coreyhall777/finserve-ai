"""Mock enterprise APIs: independent simulated systems that own their data and enforce access.

Every request carries the scoped identity issued from the trusted session. Resources are
filtered by that customer, and anything not owned is reported as not found.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from mock_api import cards, crm, loans, payments, policy, service
from mock_api.common import pool
from mock_api.faults import FAULTS, Fault


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await pool.open()
    yield
    await pool.close()


app = FastAPI(title="FinServe mock enterprise systems", lifespan=lifespan)
for module in (crm, loans, payments, policy, service, cards):
    app.include_router(module.router)


# -- internal controls (Compose network only; never published on the host) ---------------

@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/_faults")
async def get_faults() -> dict[str, dict]:
    return FAULTS.snapshot()


@app.put("/_faults/{domain}")
async def put_fault(domain: str, fault: dict[str, float]) -> dict[str, dict]:
    FAULTS.set(domain, Fault(delay_ms=int(fault.get("delay_ms", 0)),
                             jitter_ms=int(fault.get("jitter_ms", 0)),
                             error_rate=float(fault.get("error_rate", 0.0))))
    return FAULTS.snapshot()


@app.delete("/_faults")
async def reset_faults() -> dict[str, dict]:
    FAULTS.reset()
    return FAULTS.snapshot()
