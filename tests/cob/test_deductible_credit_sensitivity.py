"""Sensitivity of the golden result to Plan B's cross-plan deductible credit (plan_b.sob.6.3)."""

from __future__ import annotations

from duco.cob import adjudicate
from duco.money import rupees as r


def _claim(cob, claim_id):
    return next(c for c in cob.claims if c.claim_id == claim_id)


def _with_plan_b_credit(plans, credits: bool):
    plans["plan_b"].cob = {**plans["plan_b"].cob, "credits_primary_deductible": credits}
    return plans


def test_shipped_plan_b_does_not_credit_the_primary_deductible(plans):
    assert plans["plan_a"].cob["credits_primary_deductible"] is True
    assert plans["plan_b"].cob["credits_primary_deductible"] is False


def test_default_plan_b_gives_the_4200_standard_result(claims, household, plans):
    cob = adjudicate(claims, household, plans)
    priya = _claim(cob, "clm-priya-pt")
    assert priya.secondary.deductible_credit_paise == 0
    assert priya.secondary.deductible_applied_paise == r(20000)
    assert priya.secondary.normal_liability_paise == r(9000)
    assert priya.member_responsibility_paise == r(4200)
    assert cob.household_oop_paise == r(4200)


def test_crediting_plan_b_removes_the_4200_and_the_order_stops_mattering(claims, household, plans):
    cob = adjudicate(claims, household, _with_plan_b_credit(plans, True))
    priya = _claim(cob, "clm-priya-pt")
    b = priya.secondary
    assert priya.order == ["plan_a", "plan_b"]
    assert priya.primary.deductible_applied_paise == r(6000)
    assert b.deductible_credit_paise == r(6000)
    assert b.deductible_applied_paise == r(20000) - r(6000)
    assert b.normal_liability_paise == r(14400)
    assert b.paid_paise == min(r(14400), r(30000) - priya.primary.paid_paise) == r(13200)
    assert priya.member_responsibility_paise == 0
    assert cob.household_oop_paise == 0
    assert {s.household_oop_paise for s in cob.scenarios} == {0}
    recommended = next(s for s in cob.scenarios if s.recommended)
    assert recommended.mode == "standard_cob" and recommended.label.startswith("S1")


def test_credit_is_the_only_difference_between_4200_and_zero(claims, household, plans):
    base = adjudicate(claims, household, plans)
    flipped = adjudicate(claims, household, _with_plan_b_credit(plans, True))
    assert base.household_oop_paise - flipped.household_oop_paise == r(4200)
    assert _claim(base, "clm-aarav-acl").member_responsibility_paise == 0
    assert _claim(flipped, "clm-aarav-acl").member_responsibility_paise == 0
