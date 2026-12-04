"""Golden OutputContext built by hand from docs/golden_scenario.md (scenario S1)."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
import yaml

from duco.config import get_settings
from duco.context import OutputContext
from duco.contracts import (
    COBResult, CarryoverNote, Claim, ClaimCOBResult, Diagnosis, ExtractedDocument, ExtractedLineItem,
    ExtractedValue, Finding, Household, PlanAdjudication, PlanSchedule, PreAuthRequirement,
    PreAuthSubmission, ServiceLine,
)
from duco.money import rupees


def _v(value):
    return ExtractedValue(value=value, evidence_ids=["ev-0001"])


def _household() -> Household:
    data = yaml.safe_load((get_settings().plans_dir / "household.yaml").read_text())
    return Household(**data)


def _plans() -> dict[str, PlanSchedule]:
    out = {}
    for pid in ("plan_a", "plan_b"):
        data = yaml.safe_load((get_settings().plans_dir / f"{pid}.yaml").read_text())
        out[pid] = PlanSchedule(**data)
    return out


def _documents() -> list[ExtractedDocument]:
    mri = ExtractedDocument(
        doc_id="mri_report", file="aarav_mri_report.pdf", doc_type="radiology_report",
        media_type="application/pdf",
        fields={"report_date": _v("2026-11-21"), "facility": _v("Arcadia Imaging & Diagnostics"),
                "referral_date": _v("2026-11-10")},
        findings=[
            Finding(text="Complete (full-thickness) tear of the anterior cruciate ligament with empty-notch sign "
                         "and about 7 mm anterior tibial translation", laterality="right", evidence_ids=["ev-0002"]),
            Finding(text="Complex tear of the posterior horn and body of the medial meniscus, inner (white-white) "
                         "zone, not displaced", laterality="right", evidence_ids=["ev-0003"]),
            Finding(text="Kissing bone contusions of the lateral femoral condyle and posterolateral tibial plateau "
                         "(pivot-shift pattern)", evidence_ids=["ev-0004"]),
            Finding(text="Grade I MCL sprain", evidence_ids=["ev-0005"]),
            Finding(text="Fracture", negated=True, evidence_ids=["ev-0006"]),
            Finding(text="PCL tear", negated=True, evidence_ids=["ev-0007"]),
            Finding(text="Lachman test positive, grade 2, soft end-point", category="exam_sign",
                    evidence_ids=["ev-0008"]),
            Finding(text="Anterior drawer test positive", category="exam_sign", evidence_ids=["ev-0009"]),
            Finding(text="McMurray test positive (medial) with medial joint-line tenderness", category="exam_sign",
                    evidence_ids=["ev-0010"]),
            Finding(text="Effusion ++, range of motion 10-90 degrees and painful", category="exam_sign",
                    evidence_ids=["ev-0011"]),
            Finding(text="Non-contact twisting injury while playing football on 08-Nov-2026; heard a 'pop', "
                         "with pain, swelling and giving way", category="history", evidence_ids=["ev-0012"]),
            Finding(text="Advised knee brace, cryotherapy and Tab. Etoricoxib 90 mg OD x 5 days", category="other",
                    evidence_ids=["ev-0013"]),
        ],
    )
    est = ExtractedDocument(
        doc_id="surgeon_estimate", file="surgeon_estimate.jpg", doc_type="surgical_estimate",
        media_type="image/jpeg",
        fields={"estimate_number": _v("SOSH/EST/26/03317"), "estimate_date": _v("2026-11-24"),
                "valid_until": _v("2026-12-24"), "doa": _v("2026-12-14"), "dos": _v("2026-12-15"),
                "expected_los_days": _v(2), "room_category": _v("twin sharing"),
                "anaesthesia": _v("spinal + adductor canal block"),
                "graft": _v("ST-G (semitendinosus-gracilis) hamstring autograft, right"),
                "surgeon": _v("Dr. Vikram Deshpande, MS (Ortho)"),
                "hospital": _v("Suncrest Orthopaedic & Sports Injury Hospital, Powai, Mumbai")},
        line_items=[
            ExtractedLineItem(description="Arthroscopically aided ACL reconstruction", code_on_document="29888",
                              units_final=1, amount_final_paise=rupees(350000), laterality="right",
                              evidence_ids=["ev-0014"]),
            ExtractedLineItem(description="Arthroscopy, knee, with medial meniscectomy", code_on_document="29881",
                              units_final=1, amount_final_paise=rupees(100000), laterality="right",
                              evidence_ids=["ev-0015"]),
        ],
    )
    return [mri, est]


def _claims() -> list[Claim]:
    pt_dates = [date(2026, 11, d) for d in (5, 7, 10, 12, 14, 17, 21, 24, 26, 28)]
    priya = Claim(
        claim_id="clm-priya-pt", patient_id="priya", claim_type="outpatient_reimbursement",
        provider="Kinetiq Physiotherapy & Spine Rehab Centre",
        service_start=date(2026, 11, 3), service_end=date(2026, 11, 28),
        lines=[
            ServiceLine(line_id="pt-1", description="Physiotherapy evaluation", cpt="97161",
                        dates_of_service=[date(2026, 11, 3)], billed_paise=rupees(3000)),
            ServiceLine(line_id="pt-2", description="Therapeutic exercise", cpt="97110", cpt_units=30, sessions=10,
                        dates_of_service=pt_dates, billed_paise=rupees(24000)),
            ServiceLine(line_id="pt-3", description="Hot pack", cpt="97010", cpt_units=10, sessions=10,
                        dates_of_service=pt_dates, billed_paise=rupees(3000), flags=["bundled_modality"]),
        ],
        diagnoses=[Diagnosis(code="M54.50", description="Low back pain, unspecified", primary=True)],
        billed_total_paise=rupees(30000),
    )
    aarav = Claim(
        claim_id="clm-aarav-acl", patient_id="aarav", claim_type="inpatient_planned",
        provider="Suncrest Orthopaedic & Sports Injury Hospital",
        service_start=date(2026, 12, 15), service_end=date(2026, 12, 15),
        lines=[
            ServiceLine(line_id="acl-1", description="Arthroscopically aided ACL reconstruction", cpt="29888",
                        dates_of_service=[date(2026, 12, 15)], billed_paise=rupees(350000), laterality="right",
                        evidence_ids=["ev-0014"]),
            ServiceLine(line_id="acl-2", description="Arthroscopy, knee, with meniscectomy (medial)", cpt="29881",
                        dates_of_service=[date(2026, 12, 15)], billed_paise=rupees(100000), laterality="right",
                        evidence_ids=["ev-0015"]),
        ],
        diagnoses=[
            Diagnosis(code="S83.511A", description="Sprain of anterior cruciate ligament of right knee, initial "
                                                   "encounter", primary=True, evidence_ids=["ev-0002"]),
            Diagnosis(code="S83.231A", description="Complex tear of medial meniscus, current injury, right knee, "
                                                   "initial encounter", primary=True, evidence_ids=["ev-0003"]),
            Diagnosis(code="S80.01XA", description="Contusion of right knee, initial encounter",
                      evidence_ids=["ev-0004"]),
            Diagnosis(code="S83.411A", description="Sprain of medial collateral ligament of right knee, initial "
                                                   "encounter", evidence_ids=["ev-0005"]),
        ],
        billed_total_paise=rupees(450000),
        flags=["estimate_not_bill"],
    )
    return [priya, aarav]


def _adj(plan_id, insurer, role, eligible, ded, coins, normal, paid, credit=0):
    return PlanAdjudication(plan_id=plan_id, insurer=insurer, role=role, eligible_paise=rupees(eligible),
                            deductible_applied_paise=rupees(ded), deductible_credit_paise=rupees(credit),
                            coinsurance_member_paise=rupees(coins), normal_liability_paise=rupees(normal),
                            paid_paise=rupees(paid))


def _cob() -> COBResult:
    priya = ClaimCOBResult(
        claim_id="clm-priya-pt", patient_id="priya", order=["plan_a", "plan_b"],
        order_rule="Priya is the policyholder of Plan A; Plan B covers her as a dependent spouse.",
        order_rule_refs=["plan_a.sob.10.1"], billed_paise=rupees(30000),
        primary=_adj("plan_a", "Insurer1", "primary", 27000, 6000, 4200, 16800, 16800),
        secondary=_adj("plan_b", "Insurer2", "secondary", 30000, 20000, 1000, 9000, 9000),
        member_responsibility_paise=rupees(4200),
        member_breakdown={"deductible": 0, "coinsurance": rupees(4200), "not_covered": 0},
    )
    aarav = ClaimCOBResult(
        claim_id="clm-aarav-acl", patient_id="aarav", order=["plan_b", "plan_a"],
        order_rule="Aarav is the policyholder of Plan B; Plan A covers him as a dependent spouse.",
        order_rule_refs=["plan_b.sob.10.1", "plan_a.sob.10.1"], billed_paise=rupees(450000),
        primary=_adj("plan_b", "Insurer2", "primary", 450000, 20000, 43000, 387000, 387000),
        secondary=_adj("plan_a", "Insurer1", "secondary", 450000, 0, 60000, 390000, 63000, credit=10000),
        member_responsibility_paise=0,
        member_breakdown={"deductible": 0, "coinsurance": 0, "not_covered": 0},
    )
    return COBResult(
        mode="standard_cob", claims=[priya, aarav], household_oop_paise=rupees(4200),
        carryover=[CarryoverNote(person_id="priya", plan_id="plan_a", amount_paise=rupees(6000), next_plan_year="2027"),
                   CarryoverNote(person_id="aarav", plan_id="plan_a", amount_paise=rupees(10000),
                                 next_plan_year="2027")],
        non_claimable_costs=[{"item": "hinged knee brace", "amount_paise": rupees(8500), "claim_id": "clm-aarav-acl"}],
    )


def _requirements() -> list[PreAuthRequirement]:
    out = []
    for plan_id, insurer, clause in (("plan_b", "Insurer2", "plan_b.sob.8.2"), ("plan_a", "Insurer1", "plan_a.sob.9.1")):
        for cpt in ("29888", "29881"):
            out.append(PreAuthRequirement(plan_id=plan_id, insurer=insurer, claim_id="clm-aarav-acl", cpt=cpt,
                                          required=True, reason="Planned inpatient surgery", rule_refs=[clause]))
    for cpt in ("97161", "97110", "97010"):
        out.append(PreAuthRequirement(plan_id="plan_a", insurer="Insurer1", claim_id="clm-priya-pt", cpt=cpt,
                                      required=False, reason="Outpatient physiotherapy within visit limit"))
    return out


@pytest.fixture
def golden_ctx() -> OutputContext:
    return OutputContext(household=_household(), plans=_plans(), documents=_documents(), claims=_claims(),
                         cob=_cob(), preauth_requirements=_requirements())


class FakeGateway:
    def __init__(self, *, down: set[str] | None = None):
        self.down = down or set()
        self.calls: list[tuple[str, dict, str]] = []

    def submit_preauth(self, plan_id, payload, idempotency_key):
        self.calls.append((plan_id, payload, idempotency_key))
        if plan_id in self.down:
            return None
        return PreAuthSubmission(reference_id=f"PA-{plan_id}-{idempotency_key[:8]}", idempotency_key=idempotency_key,
                                 status="received", submitted_at=datetime.now(timezone.utc))


@pytest.fixture
def fake_gateway() -> FakeGateway:
    return FakeGateway()
