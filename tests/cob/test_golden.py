from __future__ import annotations

import pytest

from duco.cob import adjudicate, cost_flows
from duco.evidence import EvidenceLedger
from duco.money import rupees as r
from duco.trace import TraceRecorder


def _by_id(cob):
    return {c.claim_id: c for c in cob.claims}


def _acc(cob, person, plan):
    (a,) = [a for a in cob.accumulators_after if a.person_id == person and a.plan_id == plan]
    return a


def _step(adj, label):
    (s,) = [s for s in adj.steps if s.label.startswith(label)]
    return s.result_paise


def test_s1_priya_pt(claims, household, plans):
    pt = _by_id(adjudicate(claims, household, plans))["clm-priya-pt"]
    assert pt.order == ["plan_a", "plan_b"]
    assert "plan_a.sob.10.1" in pt.order_rule_refs and "policyholder" in pt.order_rule
    a, b = pt.primary, pt.secondary
    assert a.eligible_paise == r(27000)
    assert a.deductible_applied_paise == r(6000)
    assert _step(a, "Coinsurance base") == r(21000)
    assert a.coinsurance_member_paise == r(4200)
    assert a.limit_reductions_paise == 0
    assert a.paid_paise == a.normal_liability_paise == r(16800)
    assert "plan_a.sob.7.3" in a.steps[0].rule_refs
    assert b.eligible_paise == r(30000)
    assert b.deductible_credit_paise == 0
    assert b.deductible_applied_paise == r(20000)
    assert b.normal_liability_paise == r(9000)
    assert _step(b, "Allowable balance") == r(13200)
    assert b.paid_paise == r(9000)
    assert pt.member_responsibility_paise == r(4200)
    assert a.paid_paise + b.paid_paise + pt.member_responsibility_paise == r(30000)
    assert pt.member_breakdown == {"deductible": 0, "coinsurance": r(4200), "not_covered": 0}
    assert b.steps[-1].label == "Member breakdown" and "not-covered amount first" in b.steps[-1].formula
    assert all(pt.invariants.values())


def test_s1_aarav_acl(claims, household, plans):
    acl = _by_id(adjudicate(claims, household, plans))["clm-aarav-acl"]
    assert acl.order == ["plan_b", "plan_a"]
    b, a = acl.primary, acl.secondary
    assert b.eligible_paise == r(450000)
    assert b.deductible_applied_paise == r(20000)
    assert b.coinsurance_member_paise == r(43000)
    assert b.paid_paise == r(387000)
    assert a.deductible_credit_paise == r(10000)
    assert a.deductible_applied_paise == 0
    assert _step(a, "Plan share 80%") == r(360000)
    assert _step(a, "OOP cap") == r(390000)
    assert a.coinsurance_member_paise == r(60000)
    assert a.normal_liability_paise == r(390000)
    assert _step(a, "Allowable balance") == r(63000)
    assert a.paid_paise == r(63000)
    assert acl.member_responsibility_paise == 0
    assert acl.member_breakdown == {"deductible": 0, "coinsurance": 0, "not_covered": 0}
    assert all(acl.invariants.values())


def test_s1_totals_accumulators_carryover(claims, household, plans):
    cob = adjudicate(claims, household, plans)
    assert [c.claim_id for c in cob.claims] == ["clm-priya-pt", "clm-aarav-acl"]
    paid = {"plan_a": 0, "plan_b": 0}
    for c in cob.claims:
        paid[c.primary.plan_id] += c.primary.paid_paise
        paid[c.secondary.plan_id] += c.secondary.paid_paise
    assert paid == {"plan_a": r(79800), "plan_b": r(396000)}
    assert cob.household_oop_paise == r(4200)

    for person in ("priya", "aarav"):
        assert _acc(cob, person, "plan_a").sum_insured_used_paise == r(79800)
    pa = _acc(cob, "priya", "plan_a")
    assert (pa.deductible_met_paise, pa.deductible_met_in_q4_paise) == (r(10000), r(6000))
    assert pa.oop_met_paise == r(14200)
    assert (pa.physio_visits_used, pa.physio_paid_paise) == (11, r(16800))
    aa = _acc(cob, "aarav", "plan_a")
    assert (aa.deductible_met_paise, aa.deductible_met_in_q4_paise, aa.oop_met_paise) == (r(10000), r(10000), 0)
    ab = _acc(cob, "aarav", "plan_b")
    assert (ab.deductible_met_paise, ab.oop_met_paise, ab.sum_insured_used_paise) == (r(20000), r(63000), r(387000))
    assert ab.deductible_met_in_q4_paise == 0
    pb = _acc(cob, "priya", "plan_b")
    assert (pb.deductible_met_paise, pb.physio_visits_used, pb.oop_met_paise) == (r(20000), 11, 0)
    assert pb.deductible_met_in_q4_paise == 0

    carry = {(n.person_id, n.plan_id): n for n in cob.carryover}
    assert set(carry) == {("priya", "plan_a"), ("aarav", "plan_a")}
    assert carry[("priya", "plan_a")].amount_paise == r(6000)
    assert carry[("aarav", "plan_a")].amount_paise == r(10000)
    assert carry[("priya", "plan_a")].next_plan_year == "2027"
    assert "plan_a.sob.3.4" in carry[("aarav", "plan_a")].rule_refs


GOLDEN_TABLE = {
    "S1": ({"clm-priya-pt": ["plan_a", "plan_b"], "clm-aarav-acl": ["plan_b", "plan_a"]}, 4200, 420200),
    "S2": ({"clm-priya-pt": ["plan_b", "plan_a"], "clm-aarav-acl": ["plan_b", "plan_a"]}, 0, 416000),
    "S3": ({"clm-priya-pt": ["plan_a", "plan_b"], "clm-aarav-acl": ["plan_a", "plan_b"]}, 4200, 93200),
    "S4": ({"clm-priya-pt": ["plan_b", "plan_a"], "clm-aarav-acl": ["plan_a", "plan_b"]}, 0, 89000),
}


@pytest.mark.parametrize("mode", ["standard_cob", "irdai_choice"])
def test_scenario_table(claims, household, plans, mode):
    cob = adjudicate(claims, household, plans, mode=mode)
    assert len(cob.scenarios) == 4
    for sc in cob.scenarios:
        sid = sc.label.split(":")[0]
        orders, oop, floater = GOLDEN_TABLE[sid]
        assert sc.claim_orders == orders, sid
        assert sc.household_oop_paise == r(oop), sid
        assert sc.floater_remaining_paise == {"plan_a": r(floater)}, sid
        assert sc.recommended == (sid == "S2"), sid
    assert cob.scenarios[0].label.startswith("S1") and cob.scenarios[0].mode == "standard_cob"
    assert cob.scenarios[1].rationale


def test_irdai_choice_returns_s2(claims, household, plans):
    cob = adjudicate(claims, household, plans, mode="irdai_choice")
    assert cob.mode == "irdai_choice"
    assert cob.household_oop_paise == 0
    pt, acl = _by_id(cob)["clm-priya-pt"], _by_id(cob)["clm-aarav-acl"]
    assert pt.order == ["plan_b", "plan_a"]
    assert pt.primary.paid_paise == r(9000)
    assert pt.secondary.deductible_credit_paise == r(6000)
    assert pt.secondary.normal_liability_paise == r(21600)
    assert pt.secondary.paid_paise == r(21000)
    assert pt.member_responsibility_paise == 0
    assert acl.secondary.normal_liability_paise == r(390000)
    assert acl.secondary.paid_paise == r(63000)
    assert _acc(cob, "priya", "plan_a").sum_insured_used_paise == r(84000)
    carry = {(n.person_id, n.plan_id): n.amount_paise for n in cob.carryover}
    assert carry == {("priya", "plan_a"): r(6000), ("aarav", "plan_a"): r(10000)}


def test_household_not_mutated(claims, household, plans):
    before = household.model_dump()
    adjudicate(claims, household, plans, mode="irdai_choice")
    assert household.model_dump() == before


def test_plans_as_list(claims, household, plans):
    assert adjudicate(claims, household, list(plans.values())).household_oop_paise == r(4200)


def test_ledger_and_trace(claims, household, plans):
    ledger, trace = EvidenceLedger(), TraceRecorder()
    cob = adjudicate(claims, household, plans, ledger=ledger, trace=trace,
                     non_claimable_costs=[{"item": "hinged knee brace", "amount_paise": r(8500)}])
    sources = [e.source for e in ledger.items]
    assert "cob:clm-aarav-acl:S1" in sources and "cob:clm-priya-pt:S1" in sources
    assert sum(s.startswith("cob:scenario:") for s in sources) == 4
    assert all(e.kind == "calculation" for e in ledger.items)
    assert all(s.evidence_ids for c in cob.claims for s in c.primary.steps + c.secondary.steps)
    assert trace.events and all(e.kind == "decision" for e in trace.events)
    assert cob.non_claimable_costs[0]["amount_paise"] == r(8500)
    ids = [a.id for a in ledger.assumptions]
    assert {"A-MEMBER-BREAKDOWN", "A-COB-ORDER", "A-DED-CREDIT", "A-DED-ROLLOVER", "A-IRDAI-CHOICE"} <= set(ids)
    assert len(ids) == len(set(ids))


def test_cost_flows(claims, household, plans):
    cob = adjudicate(claims, household, plans)
    flows = cost_flows(cob, claims)
    assert [f.claim_id for f in flows] == ["clm-priya-pt", "clm-aarav-acl", "household"]
    for f, c in zip(flows, cob.claims):
        out_of_bill = sum(link.value_paise for link in f.links if link.source.startswith("bill:"))
        assert out_of_bill == c.billed_paise
        into_member = sum(link.value_paise for link in f.links if link.target == "member")
        assert into_member == c.member_responsibility_paise
    hh = flows[-1]
    by_target = {}
    for link in hh.links:
        if link.source.startswith("bill:"):
            by_target[link.target] = by_target.get(link.target, 0) + link.value_paise
    assert by_target["plan_a"] == r(79800) and by_target["plan_b"] == r(396000)
    assert sum(link.value_paise for link in hh.links if link.target == "member") == r(4200)
    assert {(link.source, link.target): link.value_paise for link in hh.links}[("member:coinsurance", "member")] == r(4200)
