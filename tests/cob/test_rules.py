from __future__ import annotations

from datetime import date

from duco.cob import count_visits, normal_liability, plan_year_label
from duco.contracts import Accumulator
from duco.money import rupees as r

from .conftest import golden_claims


def _pt():
    return next(c for c in golden_claims() if c.claim_id == "clm-priya-pt")


def _acl():
    return next(c for c in golden_claims() if c.claim_id == "clm-aarav-acl")


def test_visits_count_distinct_dates():
    pt = _pt()
    assert count_visits(pt) == 11
    for line in pt.lines:
        line.dates_of_service = []
    assert count_visits(pt) == 11


def test_plan_year_and_q4_labels(plans):
    assert plan_year_label(plans["plan_a"], date(2026, 12, 15)) == "2026"
    assert plan_year_label(plans["plan_b"], date(2026, 12, 15)) == "FY2026-27"
    assert plan_year_label(plans["plan_b"], date(2027, 2, 1)) == "FY2026-27"


def test_plan_b_normal_liability_for_priya(plans):
    acc = Accumulator(person_id="priya", plan_id="plan_b", plan_year="FY2026-27")
    adj = normal_liability(_pt(), plans["plan_b"], acc, role="secondary", sum_insured_remaining=r(400000),
                           deductible_paid_under_primary=r(6000))
    assert adj.deductible_credit_paise == 0
    assert adj.normal_liability_paise == r(9000)
    assert "plan_b.sob.6.3" in next(s for s in adj.steps if s.label == "No deductible credit").rule_refs


def test_visit_limit_prorates_plan_share(plans):
    acc = Accumulator(person_id="priya", plan_id="plan_b", plan_year="FY2026-27", physio_visits_used=6)
    adj = normal_liability(_pt(), plans["plan_b"], acc, role="primary", sum_insured_remaining=r(400000))
    assert adj.normal_liability_paise == r(9000) * 6 // 11
    assert adj.limit_reductions_paise == r(9000) - adj.normal_liability_paise


def test_physio_benefit_limit_caps_plan(plans):
    acc = Accumulator(person_id="priya", plan_id="plan_a", plan_year="2026", deductible_met_paise=r(10000),
                      physio_paid_paise=r(20000))
    adj = normal_liability(_pt(), plans["plan_a"], acc, role="primary", sum_insured_remaining=r(500000))
    assert adj.normal_liability_paise == r(5000)
    assert adj.limit_reductions_paise == r(21600) - r(5000)


def test_oop_cap_shifts_deductible_when_room_is_small(plans):
    acc = Accumulator(person_id="aarav", plan_id="plan_a", plan_year="2026", oop_met_paise=r(55000))
    adj = normal_liability(_acl(), plans["plan_a"], acc, role="primary", sum_insured_remaining=r(500000))
    assert adj.deductible_applied_paise + adj.coinsurance_member_paise == r(5000)
    assert adj.normal_liability_paise == r(445000)


def test_floater_caps_plan(plans):
    acc = Accumulator(person_id="aarav", plan_id="plan_a", plan_year="2026")
    adj = normal_liability(_acl(), plans["plan_a"], acc, role="primary", sum_insured_remaining=r(93200))
    assert adj.normal_liability_paise == r(93200)
    assert adj.limit_reductions_paise == r(390000) - r(93200)
