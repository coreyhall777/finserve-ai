from __future__ import annotations

from decimal import Decimal

from db.seed import POLICIES
from domains.policy_rules import (bounce_charge, foreclosure_charge, next_charge_free_point,
                                  part_prepayment_charge)

D = Decimal
PREPAY_V2 = next(p[7] for p in POLICIES if p[0] == "POL-PREPAY" and p[1] == 2)
FORECLOSE_V2 = next(p[7] for p in POLICIES if p[0] == "POL-FORECLOSE" and p[1] == 2)


def prepay(rate_type, amount, emis):
    return part_prepayment_charge(PREPAY_V2, policy_id="POL-PREPAY", version=2,
                                  rate_type=rate_type, amount=D(amount), emis_paid=emis)


def foreclose(rate_type, emis, outstanding="100000"):
    return foreclosure_charge(FORECLOSE_V2, policy_id="POL-FORECLOSE", version=2,
                              rate_type=rate_type, outstanding=D(outstanding), emis_paid=emis)


def test_floating_prepayment_is_free():
    r = prepay("floating", "50000", 16)
    assert r.eligible and r.total == 0


def test_fixed_prepayment_charges_two_percent_plus_gst():
    r = prepay("fixed", "50000", 22)
    assert r.fee == D("1000.00") and r.tax == D("180.00") and r.total == D("1180.00")


def test_prepayment_minimums():
    assert not prepay("floating", "5000", 16).eligible
    assert not prepay("floating", "50000", 3).eligible


def test_foreclosure_tiers():
    assert foreclose("floating", 16).total == 0
    fixed = foreclose("fixed", 22)
    assert fixed.eligible and fixed.fee == D("3000.00") and fixed.tax == D("540.00")
    assert foreclose("fixed", 36).total == 0
    assert not foreclose("fixed", 8).eligible
    assert next_charge_free_point(FORECLOSE_V2, "fixed", 22) == 14


def test_bounce_charge_only_for_insufficient_funds():
    _, version, *_rest, params, _from, _to = next(p for p in POLICIES if p[0] == "POL-BOUNCE")
    funds = bounce_charge(params, policy_id="POL-BOUNCE", version=version, reason_code="R01")
    assert funds.eligible and (funds.fee, funds.tax, funds.total) == (
        Decimal("500.00"), Decimal("90.00"), Decimal("590.00"))
    bank = bounce_charge(params, policy_id="POL-BOUNCE", version=version, reason_code="R04")
    assert not bank.eligible and bank.total == 0
