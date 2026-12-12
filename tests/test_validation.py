from __future__ import annotations

import pytest

from app.validation import InvalidArguments, validate_arguments

SCHEMA = {
    "type": "object",
    "properties": {
        "from_date": {"type": "string"},
        "amount": {"type": "number"},
        "months": {"type": "integer"},
        "payment_id": {"type": "string"},
        "note": {"type": "string"},
    },
}


@pytest.mark.parametrize(
    "args",
    [
        {"from_date": "2026-09-05"},
        {"amount": 50000},
        {"months": 6},
        {"payment_id": "pay_a1b2c3d4"},
        {},
    ],
)
def test_valid(args):
    assert validate_arguments(SCHEMA, args) == args


@pytest.mark.parametrize(
    "args",
    [
        {"from_date": "2026-02-30"},       # not a real date
        {"from_date": "20260905"},         # non-canonical form
        {"amount": 0},
        {"amount": -100},
        {"amount": 10.555},                # sub-paise precision
        {"amount": True},
        {"months": 25},
        {"payment_id": "../../etc"},
        {"note": "see http://example.com"},
        {"customer_id": "cus_X"},
        {"Server_URL": "x"},
    ],
)
def test_invalid(args):
    with pytest.raises(InvalidArguments):
        validate_arguments(SCHEMA, args)


def test_non_object_rejected():
    with pytest.raises(InvalidArguments):
        validate_arguments(SCHEMA, ["a"])
