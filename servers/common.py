"""Shared plumbing for the six thin FastMCP adapters.

Each server exposes a small operation catalog over Streamable HTTP. Operations forward
the caller's scoped identity header unchanged to the mock enterprise API, which verifies
it and enforces ownership. No operation accepts a customer identifier as an argument.

Every operation returns the same envelope so the router can distinguish a successful
empty result from an error without guessing:
    {"data": ..., "empty": bool, "evidence": [{"source", "id", "version", "as_of"}]}
"""

from __future__ import annotations

import os
from typing import Any

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers

from app.identity import IDENTITY_HEADER

MOCK_API_URL = os.environ.get("MOCK_API_URL", "http://mock-api:8200")
BACKEND_TIMEOUT_S = float(os.environ.get("BACKEND_TIMEOUT_S", "10"))

_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(base_url=MOCK_API_URL, timeout=BACKEND_TIMEOUT_S)
    return _client


def _forwarded_headers() -> dict[str, str]:
    headers = get_http_headers(include={IDENTITY_HEADER, "x-finserve-turn"})
    token = headers.get(IDENTITY_HEADER)
    if not token:
        raise ToolError("unauthenticated: missing caller identity")
    return {IDENTITY_HEADER: token, "x-finserve-turn": headers.get("x-finserve-turn", "")}


async def backend(method: str, path: str, *, params: dict[str, Any] | None = None,
                  json: dict[str, Any] | None = None) -> Any:
    """Call the mock enterprise API as the current caller and map failures to ToolError."""
    params = {k: v for k, v in (params or {}).items() if v is not None}
    try:
        resp = await _http().request(method, path, params=params, json=json,
                                     headers=_forwarded_headers())
    except httpx.TimeoutException as exc:
        raise ToolError("upstream_timeout: the backend system did not respond") from exc
    except httpx.HTTPError as exc:
        raise ToolError("upstream_unavailable: the backend system could not be reached") from exc

    if resp.status_code == 200:
        return resp.json()
    code = _error_code(resp)
    if resp.status_code == 404:
        raise ToolError(f"not_found: {code}")
    if resp.status_code in (401, 403):
        raise ToolError(f"not_authorized: {code}")
    if resp.status_code in (400, 409, 422):
        raise ToolError(f"rejected: {code}")
    raise ToolError(f"upstream_error: status {resp.status_code}")


def _error_code(resp: httpx.Response) -> str:
    try:
        detail = resp.json().get("detail")
    except ValueError:
        return "error"
    return str(detail)[:200] if detail else "error"


def envelope(data: Any, evidence: list[dict[str, Any]] | None = None,
             empty: bool | None = None) -> dict[str, Any]:
    if empty is None:
        empty = data is None or (isinstance(data, (list, dict)) and len(data) == 0)
    return {"data": data, "empty": empty, "evidence": evidence or []}


def run(server: FastMCP, port_env: str, default_port: int) -> None:
    port = int(os.environ.get(port_env, default_port))
    host = os.environ.get("MCP_HOST", "0.0.0.0")
    server.run(transport="streamable-http", host=host, port=port)
