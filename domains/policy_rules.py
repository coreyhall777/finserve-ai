"""Evaluate versioned policy parameters for prepayment and foreclosure.

Rule parameters live in the `policies.rule_params` column so a policy revision changes the
outcome without a code change. Every result names the clause and version it applied.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from domains.loan_math import money


@dataclass(frozen=True)
class ChargeResult:
    eligible: bool
    reason: str
    fee: Decimal
    tax: Decimal
    policy_id: str
    policy_version: int

    @property
    def total(self) -> Decimal:
        return self.fee + self.tax

    def as_dict(self) -> dict[str, Any]:
        return {
            "eligible": self.eligible,
            "reason": self.reason,
            "fee": str(self.fee),
            "tax": str(self.tax),
            "total_charges": str(self.total),
            "policy": {"id": self.policy_id, "version": self.policy_version},
        }


def _tax(fee: Decimal, params: dict[str, Any]) -> Decimal:
    return money(fee * Decimal(str(params.get("gst_pct", 0))) / 100)


def part_prepayment_charge(
    params: dict[str, Any], *, policy_id: str, version: int, rate_type: str,
    amount: Decimal, emis_paid: int,
) -> ChargeResult:
    """Charge for a part-prepayment of `amount` under the given clause parameters."""
    min_emis = int(params.get("min_emis_paid", 0))
    min_amount = Decimal(str(params.get("min_amount", 0)))
    if emis_paid < min_emis:
        return ChargeResult(False, f"part-prepayment is allowed after {min_emis} paid installments",
                            Decimal(0), Decimal(0), policy_id, version)
    if amount < min_amount:
        return ChargeResult(False, f"the minimum part-prepayment is ₹{min_amount:,.0f}",
                            Decimal(0), Decimal(0), policy_id, version)
    fee_pct = Decimal(str(params.get("fee_pct", {}).get(rate_type, 0)))
    fee = money(amount * fee_pct / 100)
    reason = (f"{rate_type} rate: no prepayment charge" if fee == 0
              else f"{rate_type} rate: {fee_pct}% of the prepaid amount plus GST")
    return ChargeResult(True, reason, fee, _tax(fee, params), policy_id, version)


def foreclosure_charge(
    params: dict[str, Any], *, policy_id: str, version: int, rate_type: str,
    outstanding: Decimal, emis_paid: int,
) -> ChargeResult:
    """Eligibility and charge for closing the loan in full."""
    min_emis = int(params.get("min_emis_paid", {}).get(rate_type, 0))
    if emis_paid < min_emis:
        return ChargeResult(False, f"foreclosure is allowed after {min_emis} paid installments",
                            Decimal(0), Decimal(0), policy_id, version)
    tiers = params.get("fee_tiers", {}).get(rate_type, [])
    fee_pct = Decimal(0)
    for tier in tiers:
        lo = int(tier.get("min_emis", 0))
        hi = tier.get("max_emis")
        if emis_paid >= lo and (hi is None or emis_paid <= int(hi)):
            fee_pct = Decimal(str(tier["fee_pct"]))
            break
    fee = money(outstanding * fee_pct / 100)
    if fee == 0:
        reason = f"{rate_type} rate with {emis_paid} installments paid: no foreclosure charge"
    else:
        reason = (f"{rate_type} rate with {emis_paid} installments paid: {fee_pct}% of the "
                  "outstanding principal plus GST")
    return ChargeResult(True, reason, fee, _tax(fee, params), policy_id, version)


def next_charge_free_point(params: dict[str, Any], rate_type: str, emis_paid: int) -> int | None:
    """Installments still to pay before foreclosure becomes free of charge, if ever."""
    for tier in params.get("fee_tiers", {}).get(rate_type, []):
        if Decimal(str(tier["fee_pct"])) == 0:
            return max(0, int(tier.get("min_emis", 0)) - emis_paid)
    return None


def bounce_charge(
    params: dict[str, Any], *, policy_id: str, version: int, reason_code: str | None,
) -> ChargeResult:
    """Charge for one failed installment debit with the bank's `reason_code`."""
    if reason_code not in params.get("chargeable_reason_codes", []):
        return ChargeResult(False, "bank or mandate error: no bounce charge",
                            Decimal(0), Decimal(0), policy_id, version)
    fee = money(Decimal(str(params.get("bounce_fee", 0))))
    return ChargeResult(True, "insufficient funds: bounce charge plus GST",
                        fee, _tax(fee, params), policy_id, version)
