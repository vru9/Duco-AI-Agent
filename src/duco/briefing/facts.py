"""Deterministic fact table for the patient briefing; every value comes from the OutputContext."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..money import format_inr
from .words import date_display, date_hindi, date_spoken, rupees_hindi, rupees_in_words_indian, year_spoken

GLOBAL = "GLOBAL"
_HINDI_NAMES = {"priya": "प्रिया", "aarav": "आरव"}
_HINDI_LETTERS = {"A": "ए", "B": "बी", "C": "सी", "D": "डी"}


@dataclass
class Fact:
    name: str
    display: str
    spoken: str
    hindi: str
    description: str
    group: str = GLOBAL
    paise: int | None = None
    evidence_id: str | None = None
    display_hi: str = ""

    def value(self, style: str) -> str:
        return {"display": self.display, "spoken": self.spoken, "hindi": self.hindi,
                "display_hi": self.display_hi or self.hindi}[style]


@dataclass
class BriefingFacts:
    facts: dict[str, Fact] = field(default_factory=dict)
    claim_keys: list[str] = field(default_factory=list)
    switched_keys: list[str] = field(default_factory=list)
    has_saving: bool = False
    preauth_keys: list[str] = field(default_factory=list)
    unpaid_keys: list[str] = field(default_factory=list)
    receipt_keys: list[str] = field(default_factory=list)
    nonclaim_groups: list[str] = field(default_factory=list)
    carryover_groups: list[str] = field(default_factory=list)
    literal_terms: list[str] = field(default_factory=list)
    person_placeholders: dict[str, str] = field(default_factory=dict)

    def add(self, name: str, display: str, spoken: str, hindi: str, description: str, *,
            group: str = GLOBAL, paise: int | None = None) -> None:
        self.facts[name] = Fact(name, display, spoken, hindi, description, group, paise)

    def add_money(self, name: str, paise: int, description: str, *, group: str = GLOBAL,
                  prefix: str = "", hindi_prefix: str = "") -> None:
        self.add(name, f"{prefix}{format_inr(paise)}", f"{prefix}{rupees_in_words_indian(paise)}",
                 f"{hindi_prefix}{rupees_hindi(paise)}", description, group=group, paise=paise)
        self.facts[name].display_hi = f"{hindi_prefix}{format_inr(paise)}"

    @property
    def required(self) -> set[str]:
        req = {"HOUSEHOLD_PAYS"}
        for k in self.claim_keys:
            req |= {f"{k}_FIRST_PLAN", f"{k}_FIRST_PAYS", f"{k}_SECOND_PLAN", f"{k}_SECOND_PAYS", f"{k}_MEMBER_PAYS"}
        for k in self.switched_keys:
            req.add(f"{k}_REC_FIRST_PLAN")
        if self.has_saving:
            req |= {"SAVING", "REC_HOUSEHOLD_PAYS"}
        for k in self.preauth_keys:
            req |= {f"{k}_PREAUTH_PLANS", f"{k}_DATE"}
        for g in self.nonclaim_groups:
            req |= {f"{g}_ITEM", f"{g}_COST"}
        for g in self.carryover_groups:
            req.add(f"{g}_AMOUNT")
        return req


def claim_key(claim_id: str) -> str:
    slug = claim_id.removeprefix("clm-").removeprefix("clm_")
    return re.sub(r"[^A-Za-z0-9]+", "_", slug).strip("_").upper()


def plan_label(plan_id: str) -> tuple[str, str]:
    letter = plan_id.split("_")[-1].upper()
    return f"Plan {letter}", f"प्लान {_HINDI_LETTERS.get(letter, letter)}"


def _first_name(ctx, person_id: str) -> tuple[str, str]:
    person = next((p for p in ctx.household.people if p.id == person_id), None)
    name = person.name.split()[0] if person else person_id.title()
    return name, _HINDI_NAMES.get(person_id, name)


def _person_note(ctx, person_id: str) -> str:
    person = next((p for p in ctx.household.people if p.id == person_id), None)
    name = person.name.split()[0] if person else person_id.title()
    sex = {"F": "female", "M": "male"}.get(person.sex if person else "", "unknown gender")
    return f"{name}, {sex}"


def _service(claim) -> tuple[str, str]:
    text = " ".join(line.description.lower() for line in claim.lines) if claim else ""
    if claim is not None and claim.claim_type == "inpatient_planned":
        if any(w in text for w in ("knee", "acl", "menisc", "cruciate")):
            return "knee surgery", "घुटने की सर्जरी"
        return "planned surgery", "सर्जरी"
    if claim is not None and claim.lines and all((line.cpt or "").startswith("97") for line in claim.lines):
        return "physiotherapy", "फिज़ियोथेरेपी"
    return "treatment", "इलाज"


def _get(d: dict[str, Any], *keys: str) -> Any:
    return next((d[k] for k in keys if d.get(k) is not None), None)


def _plans_text(plan_ids: list[str]) -> tuple[str, str]:
    en = [plan_label(p)[0] for p in plan_ids]
    hi = [plan_label(p)[1] for p in plan_ids]
    if len(en) == 1:
        return en[0], hi[0]
    return ", ".join(en[:-1]) + " and " + en[-1], ", ".join(hi[:-1]) + " और " + hi[-1]


def build_facts(ctx) -> BriefingFacts:
    bf = BriefingFacts()
    claims = {c.claim_id: c for c in ctx.claims}
    cob = ctx.cob
    for person in ctx.household.people:
        bf.literal_terms.append(person.name.split()[0])
        bf.literal_terms.append(person.name)
    for plan_id, plan in ctx.plans.items():
        bf.literal_terms.append(plan.insurer)
        bf.literal_terms.append(plan_label(plan_id)[0])

    for res in cob.claims:
        k = claim_key(res.claim_id)
        claim = claims.get(res.claim_id)
        bf.claim_keys.append(k)
        name, name_hi = _first_name(ctx, res.patient_id)
        svc, svc_hi = _service(claim)
        bf.add(f"{k}_PATIENT", name, name, name_hi, f"patient for claim {res.claim_id}", group=k)
        bf.person_placeholders[f"{k}_PATIENT"] = _person_note(ctx, res.patient_id)
        bf.add(f"{k}_SERVICE", svc, svc, svc_hi, f"plain-language service for claim {res.claim_id}", group=k)
        bf.add_money(f"{k}_BILL", res.billed_paise, f"total bill for {name}'s {svc}", group=k)
        for role, adj in (("FIRST", res.primary), ("SECOND", res.secondary)):
            en, hi = plan_label(adj.plan_id)
            bf.add(f"{k}_{role}_PLAN", en, en, hi, f"plan that pays {role.lower()} ({adj.role}) for {name}'s {svc}",
                   group=k)
            bf.add_money(f"{k}_{role}_PAYS", adj.paid_paise, f"what {en} pays for {name}'s {svc}", group=k)
        bf.add_money(f"{k}_MEMBER_PAYS", res.member_responsibility_paise, f"what {name} pays for the {svc}", group=k)
        if claim is not None and claim.claim_type == "inpatient_planned":
            d = claim.service_start
            bf.add(f"{k}_DATE", date_display(d), date_spoken(d), date_hindi(d), f"date of {name}'s {svc}", group=k)
        if claim is not None and claim.claim_type == "outpatient_reimbursement":
            bf.receipt_keys.append(k)
            if "bill_unpaid" in claim.flags:
                bf.unpaid_keys.append(k)

    bf.add_money("HOUSEHOLD_PAYS", cob.household_oop_paise, "total the family pays across all claims")

    current = {c.claim_id: list(c.order) for c in cob.claims}
    rec = next((s for s in cob.scenarios if s.recommended), None)
    if rec is not None:
        switched = [cid for cid, order in rec.claim_orders.items()
                    if cid in current and list(order) != current[cid]]
        saving = cob.household_oop_paise - rec.household_oop_paise
        if switched and saving > 0:
            bf.has_saving = True
            bf.add_money("REC_HOUSEHOLD_PAYS", rec.household_oop_paise,
                         "family total if the recommended claim order is used")
            bf.add_money("SAVING", saving, "money saved by using the recommended claim order")
            for cid in switched:
                k = claim_key(cid)
                en, hi = plan_label(rec.claim_orders[cid][0])
                bf.switched_keys.append(k)
                bf.add(f"{k}_REC_FIRST_PLAN", en, en, hi, f"plan to claim first under the recommended order",
                       group=k)

    preauth: dict[str, list[str]] = {}
    for req in ctx.preauth_requirements:
        if req.required and req.plan_id not in preauth.setdefault(req.claim_id, []):
            preauth[req.claim_id].append(req.plan_id)
    if not ctx.preauth_requirements:
        for cid, claim in claims.items():
            cpts = {line.cpt for line in claim.lines if line.cpt}
            for plan_id, plan in ctx.plans.items():
                if any(p.get("required") and str(p.get("cpt")) in cpts for p in plan.preauth):
                    if plan_id not in preauth.setdefault(cid, []):
                        preauth[cid].append(plan_id)
    for cid, plan_ids in preauth.items():
        k = claim_key(cid)
        if plan_ids and f"{k}_DATE" in bf.facts:
            en, hi = _plans_text(sorted(plan_ids))
            bf.add(f"{k}_PREAUTH_PLANS", en, en, hi, "plans that must approve the surgery in advance", group=k)
            bf.preauth_keys.append(k)

    for i, item in enumerate(cob.non_claimable_costs, start=1):
        amount = _get(item, "amount_paise", "estimated_paise", "estimate_paise", "paise")
        if amount is None:
            continue
        g = f"NONCLAIM_{i}"
        desc = str(_get(item, "description", "item", "label", "name") or "an extra item")
        approx = bool(_get(item, "approximate", "estimate", "is_estimate", "approx")) or "~" in desc
        desc = desc.replace("~", "").strip()
        hi_desc = "घुटने का ब्रेस" if "brace" in desc.lower() else desc
        bf.add(f"{g}_ITEM", desc.lower(), desc.lower(), hi_desc, "item that insurance does not cover", group=g)
        bf.add_money(f"{g}_COST", int(amount), "expected cost of the item that is not covered", group=g,
                     prefix="about " if approx else "", hindi_prefix="लगभग " if approx else "")
        bf.nonclaim_groups.append(g)

    years = set()
    for note in cob.carryover:
        if note.amount_paise <= 0:
            continue
        g = f"CARRYOVER_{note.person_id.upper()}_{note.plan_id.upper()}"
        name, name_hi = _first_name(ctx, note.person_id)
        en, hi = plan_label(note.plan_id)
        bf.add(f"{g}_NAME", name, name, name_hi, "person whose deductible carries over", group=g)
        bf.person_placeholders[f"{g}_NAME"] = _person_note(ctx, note.person_id)
        bf.add(f"{g}_PLAN", en, en, hi, "plan whose deductible carries over", group=g)
        bf.add_money(f"{g}_AMOUNT", note.amount_paise, f"deductible {name} paid this quarter that also counts next year",
                     group=g)
        bf.carryover_groups.append(g)
        years.add(note.next_plan_year)
    if len(years) == 1:
        y = years.pop()
        spoken = year_spoken(int(y)) if y.isdigit() else y
        bf.add("CARRYOVER_YEAR", y, spoken, y, "next plan year the deductible carries into")
    return bf


def record_evidence(bf: BriefingFacts, ledger) -> None:
    for fact in bf.facts.values():
        fact.evidence_id = ledger.add(kind="calculation", source=f"briefing:fact:{fact.name}", quote=fact.display,
                                      method="deterministic", detail={"paise": fact.paise, "spoken": fact.spoken,
                                                                      "description": fact.description})
