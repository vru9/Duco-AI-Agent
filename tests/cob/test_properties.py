from __future__ import annotations

from datetime import date, timedelta

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from duco.cob import adjudicate, cost_flows
from duco.contracts import Accumulator, Claim, Coverage, Household, Person, PlanSchedule, PlanYear, ServiceLine

CPTS = ["97161", "97110", "97010", "29888", "29881", "99999"]


@st.composite
def plan_st(draw, plan_id, insurer):
    return PlanSchedule(
        plan_id=plan_id, insurer=insurer, name=plan_id, version="t", policyholder="priya",
        plan_year=draw(st.sampled_from([PlanYear(type="calendar", start_month=1, start_day=1),
                                        PlanYear(type="financial", start_month=4, start_day=1)])),
        sum_insured={"type": draw(st.sampled_from(["family_floater", "individual"])),
                     "amount_inr": draw(st.integers(0, 600_000))},
        deductible={"individual_inr": draw(st.integers(0, 50_000))},
        coinsurance={"insurer_pct": draw(st.integers(0, 100))},
        oop_max={"individual_inr": draw(st.integers(0, 100_000))},
        cob={"method": "standard", "credits_primary_deductible": draw(st.booleans())},
        deductible_carryover_q4=draw(st.booleans()),
        outpatient_physiotherapy={"covered": draw(st.booleans()),
                                  "annual_benefit_limit_inr": draw(st.integers(0, 40_000)),
                                  "visit_limit": draw(st.integers(0, 25))},
        bundled_codes=[{"cpt": c, "clause": f"{plan_id}.sob.7.3"}
                       for c in draw(st.lists(st.sampled_from(CPTS), max_size=3, unique=True))],
    )


@st.composite
def claim_st(draw, idx):
    start = date(2026, 1, 1) + timedelta(days=draw(st.integers(0, 500)))
    lines = []
    for j in range(draw(st.integers(1, 4))):
        n_dates = draw(st.integers(0, 6))
        lines.append(ServiceLine(
            line_id=f"l{j}", description="x", cpt=draw(st.sampled_from(CPTS)),
            sessions=draw(st.integers(1, 12)),
            dates_of_service=[start + timedelta(days=draw(st.integers(0, 20))) for _ in range(n_dates)],
            billed_paise=draw(st.integers(0, 60_000_000)),
        ))
    return Claim(
        claim_id=f"clm-{idx}", patient_id=draw(st.sampled_from(["priya", "aarav"])),
        claim_type=draw(st.sampled_from(["outpatient_reimbursement", "inpatient_planned"])),
        provider="p", service_start=start, service_end=start + timedelta(days=20), lines=lines,
        billed_total_paise=sum(line.billed_paise for line in lines),
    )


@st.composite
def household_st(draw):
    accs = [
        Accumulator(person_id=p, plan_id=pl, plan_year=yr,
                    deductible_met_paise=draw(st.integers(0, 3_000_000)),
                    oop_met_paise=draw(st.integers(0, 8_000_000)),
                    sum_insured_used_paise=draw(st.integers(0, 50_000_000)),
                    physio_visits_used=draw(st.integers(0, 25)),
                    physio_paid_paise=draw(st.integers(0, 3_000_000)))
        for p in ("priya", "aarav") for pl, yr in (("plan_a", "2026"), ("plan_b", "FY2026-27"))
    ]
    return Household(
        people=[Person(id="priya", name="P", sex="F"), Person(id="aarav", name="A", sex="M")],
        coverages=[
            Coverage(person_id="priya", plan_id="plan_a", insurer="Insurer1", member_id="1",
                     relationship="self", policyholder_id="priya"),
            Coverage(person_id="aarav", plan_id="plan_a", insurer="Insurer1", member_id="2",
                     relationship="spouse", policyholder_id="priya"),
            Coverage(person_id="aarav", plan_id="plan_b", insurer="Insurer2", member_id="3",
                     relationship="self", policyholder_id="aarav"),
            Coverage(person_id="priya", plan_id="plan_b", insurer="Insurer2", member_id="4",
                     relationship="spouse", policyholder_id="aarav"),
        ],
        accumulators=accs,
    )


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    plan_a=plan_st("plan_a", "Insurer1"),
    plan_b=plan_st("plan_b", "Insurer2"),
    household=household_st(),
    claims=st.integers(1, 3).flatmap(lambda n: st.tuples(*[claim_st(i) for i in range(n)])),
    mode=st.sampled_from(["standard_cob", "irdai_choice"]),
)
def test_invariants_hold(plan_a, plan_b, household, claims, mode):
    plans = {"plan_a": plan_a, "plan_b": plan_b}
    cob = adjudicate(list(claims), household, plans, mode=mode)

    assert len(cob.scenarios) == 2 ** len(claims)
    assert sum(sc.recommended for sc in cob.scenarios) == 1
    best = min(sc.household_oop_paise for sc in cob.scenarios)
    assert next(sc for sc in cob.scenarios if sc.recommended).household_oop_paise == best
    if mode == "irdai_choice":
        assert cob.household_oop_paise == best

    for c in cob.claims:
        p, s = c.primary, c.secondary
        assert all(c.invariants.values())
        assert p.paid_paise + s.paid_paise + c.member_responsibility_paise == c.billed_paise
        assert min(p.paid_paise, s.paid_paise, c.member_responsibility_paise) >= 0
        assert s.paid_paise <= s.normal_liability_paise
        assert sum(c.member_breakdown.values()) == c.member_responsibility_paise
        assert min(c.member_breakdown.values()) >= 0
        for adj in (p, s):
            assert all(isinstance(v, int) for v in (adj.paid_paise, adj.normal_liability_paise))
            assert adj.normal_liability_paise <= adj.eligible_paise

    for a in cob.accumulators_after:
        assert min(a.deductible_met_in_q4_paise, a.sum_insured_used_paise, a.oop_met_paise) >= 0
    for note in cob.carryover:
        assert 0 < note.amount_paise <= plans[note.plan_id].deductible["individual_inr"] * 100

    for flow, c in zip(cost_flows(cob, list(claims)), cob.claims):
        assert sum(link.value_paise for link in flow.links if link.source.startswith("bill:")) == c.billed_paise
