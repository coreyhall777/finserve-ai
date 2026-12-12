"""Grounded arguments: monetary amounts must come from the customer, not the model.

The agent records what the customer typed or said. Before a call that carries an amount,
the router checks that the customer stated that amount in this conversation. A model that
invents an amount ("let's assume ₹1,00,000") is rejected with invalid_arguments and asked
to get the figure from the customer instead.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

_SCALE = {
    "k": Decimal(1_000), "thousand": Decimal(1_000),
    "lakh": Decimal(100_000), "lakhs": Decimal(100_000), "lac": Decimal(100_000),
    "lacs": Decimal(100_000), "l": Decimal(100_000),
    "crore": Decimal(10_000_000), "crores": Decimal(10_000_000), "cr": Decimal(10_000_000),
}
_NUMBER = re.compile(
    r"(?:₹|rs\.?|inr)?\s*(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|lakhs?|lacs?|l|crores?|cr)?\b",
    re.IGNORECASE,
)
_UNITS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90, "a": 1, "half": Decimal("0.5"),
}
_WORDS = re.compile(
    r"\b((?:(?:" + "|".join(sorted(_UNITS, key=len, reverse=True)) + r")[\s-]*){1,3})"
    r"(thousand|lakhs?|lacs?|crores?)\b",
    re.IGNORECASE,
)


def extract_amounts(text: str) -> set[Decimal]:
    """Rupee amounts in free text: '₹50,000', '50k', '1.5 lakh', 'fifty thousand'."""
    found: set[Decimal] = set()
    for digits, scale in _NUMBER.findall(text):
        try:
            value = Decimal(digits.replace(",", ""))
        except InvalidOperation:
            continue
        if scale:
            value *= _SCALE[scale.lower()]
        found.add(value.normalize())
    for words, scale in _WORDS.findall(text):
        total = Decimal(0)
        for word in re.split(r"[\s-]+", words.strip().lower()):
            if word in _UNITS:
                total += Decimal(str(_UNITS[word]))
        if total:
            found.add((total * _SCALE[scale.lower()]).normalize())
    return found


class CustomerStatements:
    """What the customer has stated in this conversation."""

    def __init__(self) -> None:
        self.amounts: set[Decimal] = set()

    def observe(self, text: str) -> None:
        self.amounts |= extract_amounts(text or "")

    def amount_stated(self, value: object) -> bool:
        try:
            amount = Decimal(str(value)).normalize()
        except (InvalidOperation, ValueError):
            return False
        return amount in self.amounts
