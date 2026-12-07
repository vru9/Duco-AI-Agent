"""Deterministic, fully traced Coordination-of-Benefits engine (integer paise, no LLM)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import date
from typing import Any, Literal

from ..contracts import (
    Accumulator,
    AdjudicationStep,
    CarryoverNote,
    Claim,
    ClaimCOBResult,
    COBResult,
    Household,
    LineAdjudication,
    PlanAdjudication,
    PlanSchedule,
    ScenarioComparison,
)
from ..money import format_inr, pct_of, rupees

Mode = Literal["standard_cob", "irdai_choice"]
EVALUATION_CPTS = {"97161", "97162", "97163", "97164"}
BREAKDOWN_KEYS = ("deductible", "coinsurance", "not_covered")
ALLOCATION_ORDER = ("not_covered", "deductible", "coinsurance")
MEMBER_BREAKDOWN_RULE = ("The secondary payment is applied to the primary's not-covered amount first, then its "
                         "deductible, then its coinsurance; the remainder is what the member pays.")

ASSUMPTIONS: tuple[tuple[str, str, str], ...] = (
    ("A-MOCK-PLANS", "mock_data", "Plan schedules, household coverages and accumulators are synthetic mock data "
     "(data/plans/*.yaml), served by the mock insurer APIs."),
    ("A-COB-ORDER", "definition", "The plan covering a person as the employee/policyholder is primary; the plan "
     "covering them as a dependent spouse is secondary (plan_*.sob.10.1)."),
    ("A-COB-STANDARD", "definition", "A secondary plan pays the lesser of its normal liability (what it would pay "
     "as primary) and the remaining allowable balance after the primary (plan_*.sob.6.1)."),
    ("A-DED-CREDIT", "definition", "Cross-plan deductible: where the secondary plan allows it, deductible the member "
     "paid under the primary for the same expense counts toward the secondary's deductible, up to what remains "
     "(plan_a.sob.6.2). Plan B gives no credit (plan_b.sob.6.3): a deliberate mock-plan choice that "
     "showcases this rule and drives the 4,200 to 0 difference between claim orders."),
    ("A-DED-ROLLOVER", "definition", "Deductible rollover is a Q4 carryover: on plans that allow it, deductible "
     "satisfied in the last three months of the plan year also counts toward next year's deductible, capped at "
     "that deductible (plan_a.sob.3.4)."),
    ("A-OOP", "definition", "The member's deductible plus coinsurance under a plan is capped at oop_max minus "
     "oop_met; amounts the plan does not cover do not count toward it."),
    ("A-LIMITS", "definition", "Physiotherapy benefit limits cap the plan payment; visit limits count sessions "
     "(evaluation plus therapy); a family floater is shared across members."),
    ("A-SECONDARY-ACC", "definition", "Secondary processing adds the deductible it applied to the secondary plan's "
     "deductible accumulator but does not update its out-of-pocket accumulator."),
    ("A-PREAUTH", "process", "Pre-authorisation for the planned procedures is obtained from both insurers before "
     "the date of service."),
    ("A-IRDAI-CHOICE", "regulatory", "Under the IRDAI Master Circular on Health Insurance Business (2024), Chapter I "
     "para 18(a), the policyholder may choose the policy to claim under first; every claim order is evaluated and "
     "the lowest household out-of-pocket is recommended, ties broken by most family floater remaining."),
    ("A-MEMBER-BREAKDOWN", "definition", MEMBER_BREAKDOWN_RULE),
)

_CLAUSE_PATTERNS = {
    "order": r"COB order",
    "cob": r"when this plan is secondary",
    "credit": r"credited toward this plan's deductible",
    "carryover": r"next \w+ year's deductible",
    "deductible": r"individual deductible",
    "coinsurance": r"plan pays \d+%",
    "oop": r"out-of-pocket maximum",
    "physio": r"physiotherapy is covered",
    "sum_insured": r"sum insured",
}


def clause_refs(plan: PlanSchedule, concept: str) -> list[str]:
    pattern = re.compile(_CLAUSE_PATTERNS[concept], re.I)
    for key, text in plan.clauses.items():
        if pattern.search(text):
            return [key]
    return []


def plan_label(plan_id: str) -> str:
    return plan_id.replace("_", " ").title()


def _start_year(plan: PlanSchedule, d: date) -> int:
    return d.year if d.month >= plan.plan_year.start_month else d.year - 1


def _year_label(plan: PlanSchedule, start_year: int) -> str:
    if plan.plan_year.type == "financial":
        return f"FY{start_year}-{(start_year + 1) % 100:02d}"
    return str(start_year)


def plan_year_label(plan: PlanSchedule, d: date) -> str:
    return _year_label(plan, _start_year(plan, d))


def next_plan_year_label(plan: PlanSchedule, label: str) -> str:
    return _year_label(plan, int(re.search(r"\d{4}", label).group(0)) + 1)


def in_q4(plan: PlanSchedule, d: date) -> bool:
    return (d.month - plan.plan_year.start_month) % 12 >= 9


def is_floater(plan: PlanSchedule) -> bool:
    return plan.sum_insured.get("type") == "family_floater"


def count_visits(claim: Claim) -> int:
    """Distinct dates of service; without dates, evaluations plus the longest series of sessions."""
    dates = {d for line in claim.lines for d in line.dates_of_service}
    if dates:
        return len(dates)
    evals = sum(line.sessions for line in claim.lines if line.cpt in EVALUATION_CPTS)
    others = max((line.sessions for line in claim.lines if line.cpt not in EVALUATION_CPTS), default=0)
    return evals + others


class _Steps:
    def __init__(self) -> None:
        self.items: list[AdjudicationStep] = []

    def add(self, label: str, formula: str, result: int, refs: list[str] | None = None, **inputs: Any) -> None:
        self.items.append(AdjudicationStep(step=len(self.items) + 1, label=label, formula=formula,
                                           inputs=inputs, result_paise=result, rule_refs=refs or []))


def normal_liability(
    claim: Claim,
    plan: PlanSchedule,
    acc: Accumulator,
    *,
    role: Literal["primary", "secondary"],
    sum_insured_remaining: int,
    deductible_paid_under_primary: int = 0,
) -> PlanAdjudication:
    """What ``plan`` pays for ``claim`` as if it were primary, given its accumulators. Pure."""
    s = _Steps()
    outpatient = claim.claim_type == "outpatient_reimbursement"
    physio = plan.outpatient_physiotherapy
    bundled = {b["cpt"]: b.get("clause", "") for b in plan.bundled_codes}

    lines: list[LineAdjudication] = []
    excluded_refs: list[str] = []
    for line in claim.lines:
        reason = None
        if outpatient and not physio.get("covered", False):
            reason = "outpatient physiotherapy not covered"
            excluded_refs += clause_refs(plan, "physio")
        elif line.cpt in bundled:
            reason = f"CPT {line.cpt} bundled, not separately payable"
            if bundled[line.cpt]:
                excluded_refs.append(bundled[line.cpt])
        eligible_line = 0 if reason else line.billed_paise
        lines.append(LineAdjudication(line_id=line.line_id, billed_paise=line.billed_paise,
                                      eligible_paise=eligible_line,
                                      not_covered_paise=line.billed_paise - eligible_line, reason=reason))
    billed = sum(line.billed_paise for line in claim.lines)
    eligible = sum(la.eligible_paise for la in lines)
    s.add("Eligible", "billed − not covered lines", eligible, sorted(set(excluded_refs)),
          billed=billed, not_covered=billed - eligible)

    deductible = rupees(plan.deductible["individual_inr"])
    remaining = max(0, deductible - acc.deductible_met_paise)
    credit = 0
    if role == "secondary":
        if plan.cob.get("credits_primary_deductible", False):
            credit = min(deductible_paid_under_primary, remaining)
            s.add("Deductible credit from primary", "min(deductible paid under primary, deductible remaining)",
                  credit, clause_refs(plan, "credit"),
                  paid_under_primary=deductible_paid_under_primary, deductible_remaining=remaining)
        elif deductible_paid_under_primary:
            s.add("No deductible credit", "plan does not credit deductible paid under another plan", 0,
                  clause_refs(plan, "credit"), paid_under_primary=deductible_paid_under_primary)
    applied = min(eligible, remaining - credit)
    s.add("Deductible applied", "min(eligible, deductible − met − credit)", applied, clause_refs(plan, "deductible"),
          eligible=eligible, deductible=deductible, met=acc.deductible_met_paise, credit=credit)

    base = eligible - applied
    pct = plan.coinsurance["insurer_pct"]
    plan_share = pct_of(base, pct)
    coins = base - plan_share
    s.add("Coinsurance base", "eligible − deductible applied", base, eligible=eligible, deductible_applied=applied)
    s.add(f"Plan share {pct}%", f"base × {pct}%", plan_share, clause_refs(plan, "coinsurance"), base=base)
    s.add(f"Member coinsurance {100 - pct}%", "base − plan share", coins, base=base, plan_share=plan_share)

    oop_max = rupees(plan.oop_max["individual_inr"])
    oop_room = max(0, oop_max - acc.oop_met_paise)
    excess = max(0, applied + coins - oop_room)
    if excess:
        from_coins = min(excess, coins)
        coins -= from_coins
        applied -= excess - from_coins
        plan_share += excess
    s.add("OOP cap", "member (deductible + coinsurance) ≤ oop_max − oop_met; excess shifts to plan", plan_share,
          clause_refs(plan, "oop"), oop_max=oop_max, oop_met=acc.oop_met_paise, excess_shifted=excess,
          member_share=applied + coins)

    reductions = 0
    if outpatient and physio.get("covered", False):
        visits = count_visits(claim)
        visit_limit = int(physio.get("visit_limit", 0))
        visits_left = max(0, visit_limit - acc.physio_visits_used)
        if visits > visits_left:
            allowed = plan_share * visits_left // visits
            reductions += plan_share - allowed
            plan_share = allowed
        s.add("Physio visit limit", "plan share × min(1, visits left ÷ visits)", plan_share, clause_refs(plan, "physio"),
              visits=visits, visit_limit=visit_limit, visits_used=acc.physio_visits_used)
        benefit_limit = rupees(physio.get("annual_benefit_limit_inr", 0))
        benefit_left = max(0, benefit_limit - acc.physio_paid_paise)
        if plan_share > benefit_left:
            reductions += plan_share - benefit_left
            plan_share = benefit_left
        s.add("Physio benefit limit", "min(plan share, benefit limit − physio paid)", plan_share,
              clause_refs(plan, "physio"), benefit_limit=benefit_limit, physio_paid=acc.physio_paid_paise)

    if plan_share > sum_insured_remaining:
        reductions += plan_share - sum_insured_remaining
        plan_share = sum_insured_remaining
    s.add("Family floater" if is_floater(plan) else "Sum insured", "min(plan share, sum insured remaining)",
          plan_share, clause_refs(plan, "sum_insured"), sum_insured_remaining=sum_insured_remaining)
    s.add("Normal liability", "plan share after all caps", plan_share)

    return PlanAdjudication(
        plan_id=plan.plan_id, insurer=plan.insurer, role=role, lines=lines, eligible_paise=eligible,
        deductible_applied_paise=applied, deductible_credit_paise=credit, coinsurance_member_paise=coins,
        limit_reductions_paise=reductions, normal_liability_paise=plan_share, paid_paise=plan_share, steps=s.items,
    )


class _State:
    def __init__(self, household: Household, plans: Mapping[str, PlanSchedule]) -> None:
        self.plans = plans
        self.acc: dict[tuple[str, str, str], Accumulator] = {
            (a.person_id, a.plan_id, a.plan_year): a.model_copy(deep=True) for a in household.accumulators
        }
        self.floater_used: dict[tuple[str, str], int] = {}
        for a in household.accumulators:
            plan = plans.get(a.plan_id)
            if plan is not None and is_floater(plan):
                key = (a.plan_id, a.plan_year)
                self.floater_used[key] = max(self.floater_used.get(key, 0), a.sum_insured_used_paise)

    def get(self, person: str, plan: PlanSchedule, d: date) -> Accumulator:
        year = plan_year_label(plan, d)
        key = (person, plan.plan_id, year)
        if key not in self.acc:
            self.acc[key] = Accumulator(person_id=person, plan_id=plan.plan_id, plan_year=year)
        return self.acc[key]

    def si_remaining(self, person: str, plan: PlanSchedule, d: date) -> int:
        amount = rupees(plan.sum_insured["amount_inr"])
        if is_floater(plan):
            used = self.floater_used.get((plan.plan_id, plan_year_label(plan, d)), 0)
        else:
            used = self.get(person, plan, d).sum_insured_used_paise
        return max(0, amount - used)

    def add_si(self, person: str, plan: PlanSchedule, d: date, paid: int) -> None:
        if is_floater(plan):
            key = (plan.plan_id, plan_year_label(plan, d))
            self.floater_used[key] = self.floater_used.get(key, 0) + paid
        else:
            self.get(person, plan, d).sum_insured_used_paise += paid

    def accumulators(self) -> list[Accumulator]:
        for (_, plan_id, year), a in self.acc.items():
            if (plan_id, year) in self.floater_used:
                a.sum_insured_used_paise = self.floater_used[(plan_id, year)]
        return [a.model_copy() for a in self.acc.values()]

    def floater_remaining(self) -> dict[str, int]:
        out: dict[str, int] = {}
        years: dict[str, int] = {}
        for plan_id, _ in self.floater_used:
            years[plan_id] = years.get(plan_id, 0) + 1
        for (plan_id, year), used in sorted(self.floater_used.items()):
            key = plan_id if years[plan_id] == 1 else f"{plan_id}:{year}"
            out[key] = max(0, rupees(self.plans[plan_id].sum_insured["amount_inr"]) - used)
        return out

    def individual_remaining(self) -> int:
        total = 0
        for a in self.acc.values():
            plan = self.plans.get(a.plan_id)
            if plan is not None and not is_floater(plan):
                total += max(0, rupees(plan.sum_insured["amount_inr"]) - a.sum_insured_used_paise)
        return total


def standard_order(claim: Claim, household: Household) -> tuple[list[str], str, list[str]]:
    covs = [c for c in household.coverages if c.person_id == claim.patient_id]
    selfs = [c for c in covs if c.relationship == "self"]
    spouses = [c for c in covs if c.relationship == "spouse"]
    if len(selfs) != 1 or len(spouses) != 1:
        raise ValueError(f"{claim.claim_id}: expected one 'self' and one 'spouse' coverage for {claim.patient_id}")
    p, s = selfs[0], spouses[0]
    rule = (f"{plan_label(p.plan_id)} ({p.insurer}) covers {claim.patient_id} as the policyholder and is primary; "
            f"{plan_label(s.plan_id)} ({s.insurer}) covers {claim.patient_id} as a dependent spouse and is secondary.")
    return [p.plan_id, s.plan_id], rule, [f"{p.plan_id}.sob.10.1", f"{s.plan_id}.sob.10.1"]


def _allocate(total: int, amounts: dict[str, int]) -> dict[str, int]:
    out = {}
    for key in ALLOCATION_ORDER:
        out[key] = min(total, amounts[key])
        total -= out[key]
    return out


def _process_claim(claim: Claim, household: Household, plans: Mapping[str, PlanSchedule],
                   state: _State, flipped: bool) -> ClaimCOBResult:
    order, rule, refs = standard_order(claim, household)
    if flipped:
        order = order[::-1]
        rule = (f"IRDAI choice: the policyholder claims {plan_label(order[0])} first and "
                f"{plan_label(order[1])} second (standard order is reversed). Standard rule: {rule}")
    d = claim.service_start
    p_plan, s_plan = plans[order[0]], plans[order[1]]
    p_acc = state.get(claim.patient_id, p_plan, d)
    s_acc = state.get(claim.patient_id, s_plan, d)

    primary = normal_liability(claim, p_plan, p_acc, role="primary",
                               sum_insured_remaining=state.si_remaining(claim.patient_id, p_plan, d))
    secondary = normal_liability(claim, s_plan, s_acc, role="secondary",
                                 sum_insured_remaining=state.si_remaining(claim.patient_id, s_plan, d),
                                 deductible_paid_under_primary=primary.deductible_applied_paise)

    billed = claim.billed_total_paise
    if sum(line.billed_paise for line in claim.lines) != billed:
        raise AssertionError(f"{claim.claim_id}: service lines do not sum to billed_total_paise")
    allowable = sum(line.billed_paise for line, pl, sl in zip(claim.lines, primary.lines, secondary.lines)
                    if pl.eligible_paise or sl.eligible_paise)
    balance = max(0, allowable - primary.paid_paise)
    secondary.paid_paise = min(secondary.normal_liability_paise, balance)
    n = len(secondary.steps)
    secondary.steps.append(AdjudicationStep(
        step=n + 1, label="Allowable balance after primary", formula="allowable − primary paid",
        inputs={"allowable": allowable, "primary_paid": primary.paid_paise}, result_paise=balance))
    secondary.steps.append(AdjudicationStep(
        step=n + 2, label="COB payment", formula="min(normal liability, balance after primary)",
        inputs={"normal_liability": secondary.normal_liability_paise, "balance": balance},
        result_paise=secondary.paid_paise, rule_refs=clause_refs(s_plan, "cob")))

    member = billed - primary.paid_paise - secondary.paid_paise
    invariants = {
        "primary_plus_secondary_plus_member_equals_billed":
            primary.paid_paise + secondary.paid_paise + member == billed,
        "all_amounts_non_negative": min(primary.paid_paise, secondary.paid_paise, member,
                                        secondary.normal_liability_paise, balance) >= 0,
        "secondary_le_normal_liability": secondary.paid_paise <= secondary.normal_liability_paise,
        "secondary_le_balance": secondary.paid_paise <= balance,
        "primary_le_eligible": primary.paid_paise <= primary.eligible_paise,
    }
    failed = [k for k, ok in invariants.items() if not ok]
    if failed:
        raise AssertionError(f"COB invariant(s) failed for {claim.claim_id}: {failed}")

    primary_breakdown = {
        "deductible": primary.deductible_applied_paise,
        "coinsurance": primary.coinsurance_member_paise,
        "not_covered": billed - primary.eligible_paise + primary.limit_reductions_paise,
    }
    covered = _allocate(secondary.paid_paise, primary_breakdown)
    breakdown = {k: primary_breakdown[k] - covered[k] for k in BREAKDOWN_KEYS}
    if sum(breakdown.values()) != member:
        raise AssertionError(f"member breakdown does not sum to member responsibility for {claim.claim_id}")
    secondary.steps.append(AdjudicationStep(
        step=len(secondary.steps) + 1, label="Member breakdown", formula=MEMBER_BREAKDOWN_RULE,
        inputs={f"secondary_covers_{k}": covered[k] for k in ALLOCATION_ORDER}
        | {f"member_{k}": breakdown[k] for k in ALLOCATION_ORDER},
        result_paise=member))

    q4_p, q4_s = in_q4(p_plan, d), in_q4(s_plan, d)
    outpatient = claim.claim_type == "outpatient_reimbursement"
    visits = count_visits(claim) if outpatient else 0

    p_acc.deductible_met_paise += primary.deductible_applied_paise
    p_acc.deductible_met_in_q4_paise += primary.deductible_applied_paise if q4_p else 0
    p_acc.oop_met_paise += primary.deductible_applied_paise + primary.coinsurance_member_paise
    state.add_si(claim.patient_id, p_plan, d, primary.paid_paise)

    s_ded = secondary.deductible_applied_paise + secondary.deductible_credit_paise
    s_acc.deductible_met_paise += s_ded
    s_acc.deductible_met_in_q4_paise += s_ded if q4_s else 0
    state.add_si(claim.patient_id, s_plan, d, secondary.paid_paise)

    for plan, acc, adj in ((p_plan, p_acc, primary), (s_plan, s_acc, secondary)):
        if outpatient and plan.outpatient_physiotherapy.get("covered", False):
            acc.physio_visits_used += visits
            acc.physio_paid_paise += adj.paid_paise

    return ClaimCOBResult(
        claim_id=claim.claim_id, patient_id=claim.patient_id, order=order, order_rule=rule, order_rule_refs=refs,
        billed_paise=billed, primary=primary, secondary=secondary, member_responsibility_paise=member,
        member_breakdown=breakdown, invariants=invariants,
    )


def _carryover(state: _State, plans: Mapping[str, PlanSchedule]) -> list[CarryoverNote]:
    notes = []
    for a in state.acc.values():
        plan = plans.get(a.plan_id)
        if plan is None or not plan.deductible_carryover_q4 or a.deductible_met_in_q4_paise <= 0:
            continue
        notes.append(CarryoverNote(
            person_id=a.person_id, plan_id=a.plan_id,
            amount_paise=min(a.deductible_met_in_q4_paise, rupees(plan.deductible["individual_inr"])),
            next_plan_year=next_plan_year_label(plan, a.plan_year), rule_refs=clause_refs(plan, "carryover"),
        ))
    return notes


def _simulate(claims: list[Claim], household: Household, plans: Mapping[str, PlanSchedule],
              mask: int) -> tuple[list[ClaimCOBResult], _State]:
    state = _State(household, plans)
    results = [_process_claim(c, household, plans, state, bool((mask >> j) & 1)) for j, c in enumerate(claims)]
    return results, state


def _normalize_plans(plans: Mapping[str, PlanSchedule] | Iterable[PlanSchedule]) -> dict[str, PlanSchedule]:
    if isinstance(plans, Mapping):
        return {p.plan_id: p for p in plans.values()}
    return {p.plan_id: p for p in plans}


def adjudicate(
    claims: list[Claim],
    household: Household,
    plans: Mapping[str, PlanSchedule] | Iterable[PlanSchedule],
    *,
    mode: Mode = "standard_cob",
    ledger=None,
    trace=None,
    non_claimable_costs: list[dict[str, Any]] | None = None,
) -> COBResult:
    """Adjudicate ``claims`` chronologically under every claim-order combination and return one run."""
    plan_map = _normalize_plans(plans)
    ordered = sorted(claims, key=lambda c: (c.service_start, c.service_end, c.claim_id))

    runs = []
    for mask in range(2 ** len(ordered)):
        results, state = _simulate(ordered, household, plan_map, mask)
        runs.append((mask, results, state))

    def sort_key(run):
        mask, results, state = run
        oop = sum(r.member_responsibility_paise for r in results)
        floaters = tuple(-v for _, v in sorted(state.floater_remaining().items()))
        return (oop, floaters, -state.individual_remaining(), mask)

    best_mask = min(runs, key=sort_key)[0]
    scenarios: list[ScenarioComparison] = []
    for mask, results, state in runs:
        sid = f"S{mask + 1}"
        orders = {r.claim_id: list(r.order) for r in results}
        desc = "standard COB order" if mask == 0 else ", ".join(
            f"{r.claim_id} {plan_label(r.order[0])} → {plan_label(r.order[1])}"
            for j, r in enumerate(results) if (mask >> j) & 1)
        oop = sum(r.member_responsibility_paise for r in results)
        floater = state.floater_remaining()
        scenarios.append(ScenarioComparison(
            label=f"{sid}: {desc}", mode="standard_cob" if mask == 0 else "irdai_choice", claim_orders=orders,
            household_oop_paise=oop, floater_remaining_paise=floater, recommended=mask == best_mask,
        ))

    best = scenarios[best_mask]
    others = [sc for sc in scenarios if sc is not best]
    floater_txt = ", ".join(f"{plan_label(k)} floater left {format_inr(v)}" for k, v in best.floater_remaining_paise.items())
    best.rationale = (f"Lowest household out-of-pocket ({format_inr(best.household_oop_paise)}) of "
                      f"{len(scenarios)} claim-order combinations; ties broken by most family floater remaining"
                      + (f" ({floater_txt})." if floater_txt else "."))
    for sc in others:
        if sc.household_oop_paise > best.household_oop_paise:
            sc.rationale = f"Household pays {format_inr(sc.household_oop_paise - best.household_oop_paise)} more."
        else:
            sc.rationale = "Same out-of-pocket; ranked lower on remaining sum insured or order."

    chosen_mask = best_mask if mode == "irdai_choice" else 0
    _, results, state = runs[chosen_mask]
    chosen_id = f"S{chosen_mask + 1}"

    if ledger is not None:
        for aid, category, text in ASSUMPTIONS:
            ledger.assume(aid, category, text)
        for r in results:
            eid = ledger.add(kind="calculation", source=f"cob:{r.claim_id}:{chosen_id}", method="cob-engine",
                             detail={"order": r.order, "billed_paise": r.billed_paise,
                                     "primary_paid_paise": r.primary.paid_paise,
                                     "secondary_paid_paise": r.secondary.paid_paise,
                                     "secondary_normal_liability_paise": r.secondary.normal_liability_paise,
                                     "member_paise": r.member_responsibility_paise})
            for step in r.primary.steps + r.secondary.steps:
                step.evidence_ids.append(eid)
        for mask, sc in enumerate(scenarios):
            ledger.add(kind="calculation", source=f"cob:scenario:S{mask + 1}", method="cob-engine",
                       detail={"label": sc.label, "claim_orders": sc.claim_orders,
                               "household_oop_paise": sc.household_oop_paise,
                               "floater_remaining_paise": sc.floater_remaining_paise,
                               "recommended": sc.recommended})

    if trace is not None:
        for r in results:
            trace.emit("cob", "decision", f"{r.claim_id}: {plan_label(r.order[0])} primary, "
                       f"{plan_label(r.order[1])} secondary", claim_id=r.claim_id, order=r.order,
                       rule_refs=r.order_rule_refs)
            trace.emit("cob", "decision", f"{r.claim_id}: primary pays {format_inr(r.primary.paid_paise)}, "
                       f"secondary pays {format_inr(r.secondary.paid_paise)}, member pays "
                       f"{format_inr(r.member_responsibility_paise)}", claim_id=r.claim_id,
                       primary_paid_paise=r.primary.paid_paise, secondary_paid_paise=r.secondary.paid_paise,
                       member_paise=r.member_responsibility_paise)
        trace.emit("cob", "decision", f"Recommended {best.label} ({mode} returns {chosen_id})",
                   recommended=best.label, mode=mode, returned=chosen_id)

    return COBResult(
        mode=mode, claims=results, household_oop_paise=sum(r.member_responsibility_paise for r in results),
        scenarios=scenarios, accumulators_after=state.accumulators(), carryover=_carryover(state, plan_map),
        non_claimable_costs=list(non_claimable_costs or []),
    )
