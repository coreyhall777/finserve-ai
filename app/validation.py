"""Argument validation for call_tool, applied after discovery and before execution.

Two layers:
1. The JSON Schema the selected server returned during discovery, with unknown keys rejected.
2. Domain rules: real ISO dates, positive bounded money amounts, bounded month ranges,
   no identity or URL overrides.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from jsonschema import Draft202012Validator

# Arguments the model may never supply: identity is bound from the trusted session and
# server addresses come from the registry.
FORBIDDEN_KEYS = frozenset(
    {
        "customer_id",
        "customer",
        "user_id",
        "account_owner",
        "identity",
        "token",
        "session_id",
        "url",
        "server_url",
        "endpoint",
        "base_url",
    }
)
_URL_RE = re.compile(r"[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_ID_RE = re.compile(r"^[A-Za-z]{2,5}[_-][A-Za-z0-9_-]{3,40}$")
MAX_AMOUNT = Decimal("100000000")  # ₹10 crore: far above any fixture, blocks absurd input


class InvalidArguments(ValueError):
    pass


def _check_date(key: str, value: Any) -> None:
    if not isinstance(value, str):
        raise InvalidArguments(f"{key} must be a date in YYYY-MM-DD format")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise InvalidArguments(f"{key} is not a valid calendar date: {value!r}") from exc
    # fromisoformat also accepts compact and week forms; require the canonical form.
    if parsed.isoformat() != value:
        raise InvalidArguments(f"{key} must use YYYY-MM-DD format")


def _check_amount(key: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise InvalidArguments(f"{key} must be a number")
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise InvalidArguments(f"{key} must be a number") from exc
    if not amount.is_finite() or amount <= 0:
        raise InvalidArguments(f"{key} must be greater than zero")
    if amount > MAX_AMOUNT:
        raise InvalidArguments(f"{key} exceeds the supported maximum")
    if amount.as_tuple().exponent < -2:  # type: ignore[operator]
        raise InvalidArguments(f"{key} may have at most two decimal places")


def _check_months(key: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 24:
        raise InvalidArguments(f"{key} must be a whole number of months from 1 to 24")


def _check_id(key: str, value: Any) -> None:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise InvalidArguments(f"{key} is not a valid reference")


def _domain_rule(key: str):
    if key == "date" or key.endswith("_date") or key in {"from", "to"}:
        return _check_date
    if key == "amount" or key.endswith("_amount"):
        return _check_amount
    if key == "months":
        return _check_months
    if key.endswith("_id"):
        return _check_id
    return None


def validate_arguments(schema: dict[str, Any], arguments: Any) -> dict[str, Any]:
    """Validate model-supplied arguments against a discovered input schema and domain rules.

    Returns the arguments unchanged when valid; raises InvalidArguments otherwise.
    """
    if not isinstance(arguments, dict):
        raise InvalidArguments("arguments must be an object")

    forbidden = FORBIDDEN_KEYS.intersection(k.lower() for k in arguments)
    if forbidden:
        raise InvalidArguments(f"arguments may not include {sorted(forbidden)}")

    properties = schema.get("properties") or {}
    unknown = set(arguments) - set(properties)
    if unknown:
        raise InvalidArguments(f"unknown arguments {sorted(unknown)}")

    errors = sorted(Draft202012Validator(schema).iter_errors(arguments), key=lambda e: e.path)
    if errors:
        first = errors[0]
        where = ".".join(str(p) for p in first.path) or "arguments"
        raise InvalidArguments(f"{where}: {first.message}")

    for key, value in arguments.items():
        if isinstance(value, str) and _URL_RE.search(value):
            raise InvalidArguments(f"{key} may not contain a URL")
        if value is None:
            continue
        rule = _domain_rule(key)
        if rule is not None:
            rule(key, value)
    return arguments
