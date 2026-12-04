"""Golden OutputContext (S1 numbers, S2 recommended) and stubs that keep tests offline."""
from __future__ import annotations

import base64
import io
import json
import wave
from datetime import date
from pathlib import Path

import httpx
import pytest
import yaml

from duco.context import OutputContext
from duco.contracts import (COBResult, CarryoverNote, Claim, ClaimCOBResult, Coverage, Household, Person,
                            PlanAdjudication, PlanSchedule, PreAuthRequirement, ScenarioComparison, ServiceLine)
from duco.evidence import EvidenceLedger
from duco.trace import TraceRecorder

ROOT = Path(__file__).resolve().parents[2]


def r(inr: int) -> int:
    return inr * 100


def _adj(plan_id, insurer, role, paid, normal) -> PlanAdjudication:
    return PlanAdjudication(plan_id=plan_id, insurer=insurer, role=role, eligible_paise=0, deductible_applied_paise=0,
                            coinsurance_member_paise=0, normal_liability_paise=r(normal), paid_paise=r(paid))


@pytest.fixture
def golden_ctx() -> OutputContext:
    plans = {p: PlanSchedule(**yaml.safe_load((ROOT / "data" / "plans" / f"{p}.yaml").read_text()))
             for p in ("plan_a", "plan_b")}
    household = Household(
        people=[Person(id="priya", name="Priya Sen", sex="F"),
                Person(id="aarav", name="Aarav Sen", sex="M", dob=date(1990, 3, 14))],
        coverages=[Coverage(person_id="priya", plan_id="plan_a", insurer="Insurer1", member_id="INS1-01",
                            relationship="self", policyholder_id="priya"),
                   Coverage(person_id="aarav", plan_id="plan_b", insurer="Insurer2", member_id="INS2-01",
                            relationship="self", policyholder_id="aarav")],
        accumulators=[])
    pt = Claim(claim_id="clm-priya-pt", patient_id="priya", claim_type="outpatient_reimbursement",
               provider="PT clinic", service_start=date(2026, 11, 3), service_end=date(2026, 11, 28),
               lines=[ServiceLine(line_id="l1", description="PT evaluation", cpt="97161", billed_paise=r(3000)),
                      ServiceLine(line_id="l2", description="Therapeutic exercise", cpt="97110", billed_paise=r(24000)),
                      ServiceLine(line_id="l3", description="Hot pack", cpt="97010", billed_paise=r(3000))],
               billed_total_paise=r(30000), flags=["bill_unpaid"])
    acl = Claim(claim_id="clm-aarav-acl", patient_id="aarav", claim_type="inpatient_planned", provider="Hospital",
                service_start=date(2026, 12, 15), service_end=date(2026, 12, 15),
                lines=[ServiceLine(line_id="s1", description="Arthroscopic ACL reconstruction, right knee",
                                   cpt="29888", billed_paise=r(350000)),
                       ServiceLine(line_id="s2", description="Arthroscopic meniscectomy", cpt="29881",
                                   billed_paise=r(100000))],
                billed_total_paise=r(450000), flags=["estimate_not_bill"])
    cob = COBResult(
        mode="standard_cob",
        claims=[ClaimCOBResult(claim_id="clm-priya-pt", patient_id="priya", order=["plan_a", "plan_b"],
                               order_rule="Priya is the policyholder on Plan A", billed_paise=r(30000),
                               primary=_adj("plan_a", "Insurer1", "primary", 16800, 16800),
                               secondary=_adj("plan_b", "Insurer2", "secondary", 9000, 9000),
                               member_responsibility_paise=r(4200)),
                ClaimCOBResult(claim_id="clm-aarav-acl", patient_id="aarav", order=["plan_b", "plan_a"],
                               order_rule="Aarav is the policyholder on Plan B", billed_paise=r(450000),
                               primary=_adj("plan_b", "Insurer2", "primary", 387000, 387000),
                               secondary=_adj("plan_a", "Insurer1", "secondary", 63000, 390000),
                               member_responsibility_paise=0)],
        household_oop_paise=r(4200),
        scenarios=[ScenarioComparison(label="S1 standard", mode="standard_cob",
                                      claim_orders={"clm-priya-pt": ["plan_a", "plan_b"],
                                                    "clm-aarav-acl": ["plan_b", "plan_a"]},
                                      household_oop_paise=r(4200)),
                   ScenarioComparison(label="S2 IRDAI: Plan B first for Priya", mode="irdai_choice",
                                      claim_orders={"clm-priya-pt": ["plan_b", "plan_a"],
                                                    "clm-aarav-acl": ["plan_b", "plan_a"]},
                                      household_oop_paise=0, recommended=True)],
        carryover=[CarryoverNote(person_id="priya", plan_id="plan_a", amount_paise=r(6000), next_plan_year="2027"),
                   CarryoverNote(person_id="aarav", plan_id="plan_a", amount_paise=r(10000), next_plan_year="2027")],
        non_claimable_costs=[{"description": "Hinged knee brace", "amount_paise": r(8500), "approximate": True}])
    preauth = [PreAuthRequirement(plan_id=p, insurer=plans[p].insurer, claim_id="clm-aarav-acl", cpt=c, required=True,
                                  reason="planned surgery") for p in ("plan_a", "plan_b") for c in ("29888", "29881")]
    return OutputContext(household=household, plans=plans, claims=[pt, acl], cob=cob, preauth_requirements=preauth)


@pytest.fixture
def ledger() -> EvidenceLedger:
    return EvidenceLedger()


@pytest.fixture
def trace() -> TraceRecorder:
    return TraceRecorder()


def make_wav(frames: int = 2205, rate: int = 22050) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


def sarvam_handler(responses: list[int] | None = None, translate=None):
    """MockTransport handler: pops status codes from ``responses`` (default 200) and records requests."""
    calls: list[httpx.Request] = []
    queue = list(responses or [])

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        status = queue.pop(0) if queue else 200
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "mock", "code": status}})
        if request.url.path == "/translate":
            body = json.loads(request.content)
            text = translate(body["input"]) if translate else body["input"]
            return httpx.Response(200, json={"request_id": "t", "translated_text": text})
        return httpx.Response(200, json={"request_id": "x", "audios": [base64.b64encode(make_wav()).decode()]})

    return handler, calls


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    import duco.briefing as briefing
    import duco.llm as llm

    monkeypatch.setattr(llm, "available", lambda: False)
    monkeypatch.setattr(briefing, "_make_sarvam", lambda trace: None)
