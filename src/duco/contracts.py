"""Shared data contracts for every DuCO-Agent stage.

Rules that every module follows:
* Money is always an integer number of **paise** (₹1 = 100 paise). Never float.
* Every fact that can reach an output carries ``evidence_ids`` pointing into the run's
  EvidenceLedger, or is backed by an ``Assumption``. Unsupported facts are not emitted.
* Stages communicate only through these models; the RunResult is what the dashboard reads.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

Paise = int
PersonId = Literal["priya", "aarav"]
PlanId = Literal["plan_a", "plan_b"]


class Evidence(BaseModel):
    """One piece of support for a fact. IDs look like ``ev-0001``."""

    id: str
    kind: Literal["document", "api", "rule", "regulation", "calculation", "assumption", "user"]
    source: str
    page: int | None = None
    quote: str | None = None
    bbox: tuple[float, float, float, float] | None = None  # normalised x0,y0,x1,y1 in [0,1]
    method: str | None = None
    confidence: float | None = None
    url: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class Assumption(BaseModel):
    id: str
    category: Literal["mock_data", "definition", "coding", "process", "regulatory"]
    text: str


class Issue(BaseModel):
    id: str
    severity: Literal["info", "warning", "blocker"]
    code: str
    message: str
    evidence_ids: list[str] = Field(default_factory=list)
    resolution: str | None = None
    needs_user: bool = False
    question: str | None = None


class TraceEvent(BaseModel):
    seq: int
    ts: datetime
    node: str
    kind: Literal[
        "node_start", "node_end", "tool_call", "llm_call", "retry", "circuit_open", "circuit_close",
        "fallback", "validation_fail", "reextract", "verifier_fail", "verifier_pass",
        "user_question", "decision", "degraded", "error",
    ]
    message: str
    data: dict[str, Any] = Field(default_factory=dict)


class ExtractedValue(BaseModel):
    value: str | int | float | bool | None
    evidence_ids: list[str] = Field(default_factory=list)
    confidence: float = 1.0
    status: Literal["verified", "single_source", "conflict", "needs_confirmation"] = "single_source"


class ExtractedLineItem(BaseModel):
    description: str
    code_on_document: str | None = None
    units_printed: int | None = None
    units_final: int
    rate_paise: Paise | None = None
    amount_printed_paise: Paise | None = None
    amount_final_paise: Paise
    corrected_by_hand: bool = False
    laterality: Literal["right", "left", "bilateral"] | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    confidence: float = 1.0


class Finding(BaseModel):
    text: str
    negated: bool = False
    laterality: Literal["right", "left", "bilateral"] | None = None
    category: Literal["diagnosis", "exam_sign", "history", "imaging", "other"] = "imaging"
    evidence_ids: list[str] = Field(default_factory=list)


class PageInfo(BaseModel):
    page: int
    kind: Literal["text", "image"]
    chars: int = 0


class ExtractedDocument(BaseModel):
    doc_id: str
    file: str
    doc_type: Literal["pt_invoice", "radiology_report", "surgical_estimate", "user_query", "unknown"]
    media_type: str
    pages: list[PageInfo] = Field(default_factory=list)
    fields: dict[str, ExtractedValue] = Field(default_factory=dict)
    line_items: list[ExtractedLineItem] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    handwritten_notes: list[ExtractedValue] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    methods_used: list[str] = Field(default_factory=list)


class Person(BaseModel):
    id: PersonId
    name: str
    sex: Literal["F", "M"]
    dob: date | None = None


class Coverage(BaseModel):
    person_id: PersonId
    plan_id: PlanId
    insurer: str
    member_id: str
    relationship: Literal["self", "spouse"]
    policyholder_id: PersonId


class Accumulator(BaseModel):
    person_id: PersonId
    plan_id: PlanId
    plan_year: str
    deductible_met_paise: Paise = 0
    deductible_met_in_q4_paise: Paise = 0
    oop_met_paise: Paise = 0
    sum_insured_used_paise: Paise = 0
    physio_visits_used: int = 0
    physio_paid_paise: Paise = 0


class Household(BaseModel):
    people: list[Person]
    coverages: list[Coverage]
    accumulators: list[Accumulator]


class Diagnosis(BaseModel):
    code: str
    description: str
    primary: bool = False
    evidence_ids: list[str] = Field(default_factory=list)


class ServiceLine(BaseModel):
    line_id: str
    description: str
    cpt: str | None
    cpt_units: int = 1
    sessions: int = 1
    dates_of_service: list[date] = Field(default_factory=list)
    billed_paise: Paise
    laterality: Literal["right", "left", "bilateral"] | None = None
    flags: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class Claim(BaseModel):
    claim_id: str
    patient_id: PersonId
    claim_type: Literal["outpatient_reimbursement", "inpatient_planned"]
    provider: str
    service_start: date
    service_end: date
    lines: list[ServiceLine]
    diagnoses: list[Diagnosis] = Field(default_factory=list)
    billed_total_paise: Paise
    flags: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class AdjudicationStep(BaseModel):
    step: int
    label: str
    formula: str
    inputs: dict[str, int | str] = Field(default_factory=dict)
    result_paise: Paise
    rule_refs: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class LineAdjudication(BaseModel):
    line_id: str
    billed_paise: Paise
    eligible_paise: Paise
    not_covered_paise: Paise
    reason: str | None = None


class PlanAdjudication(BaseModel):
    plan_id: PlanId
    insurer: str
    role: Literal["primary", "secondary"]
    lines: list[LineAdjudication] = Field(default_factory=list)
    eligible_paise: Paise
    deductible_applied_paise: Paise
    deductible_credit_paise: Paise = 0
    coinsurance_member_paise: Paise
    limit_reductions_paise: Paise = 0
    normal_liability_paise: Paise  # what this plan pays as if it were primary
    paid_paise: Paise
    steps: list[AdjudicationStep] = Field(default_factory=list)


class ClaimCOBResult(BaseModel):
    claim_id: str
    patient_id: PersonId
    order: list[PlanId]
    order_rule: str
    order_rule_refs: list[str] = Field(default_factory=list)
    billed_paise: Paise
    primary: PlanAdjudication
    secondary: PlanAdjudication
    member_responsibility_paise: Paise
    member_breakdown: dict[str, Paise] = Field(default_factory=dict)
    invariants: dict[str, bool] = Field(default_factory=dict)


class ScenarioComparison(BaseModel):
    label: str
    mode: Literal["standard_cob", "irdai_choice"]
    claim_orders: dict[str, list[PlanId]]
    household_oop_paise: Paise
    floater_remaining_paise: dict[str, Paise] = Field(default_factory=dict)
    recommended: bool = False
    rationale: str = ""


class CarryoverNote(BaseModel):
    person_id: PersonId
    plan_id: PlanId
    amount_paise: Paise
    next_plan_year: str
    rule_refs: list[str] = Field(default_factory=list)


class COBResult(BaseModel):
    mode: Literal["standard_cob", "irdai_choice"]
    claims: list[ClaimCOBResult]
    household_oop_paise: Paise
    scenarios: list[ScenarioComparison] = Field(default_factory=list)
    accumulators_after: list[Accumulator] = Field(default_factory=list)
    carryover: list[CarryoverNote] = Field(default_factory=list)
    non_claimable_costs: list[dict[str, Any]] = Field(default_factory=list)


class FlowNode(BaseModel):
    id: str
    label: str
    kind: Literal["bill", "insurer", "member", "not_covered", "category"]


class FlowLink(BaseModel):
    source: str
    target: str
    value_paise: Paise
    label: str = ""


class CostFlow(BaseModel):
    claim_id: str
    nodes: list[FlowNode]
    links: list[FlowLink]


class PreAuthRequirement(BaseModel):
    plan_id: PlanId
    insurer: str
    claim_id: str
    cpt: str
    required: bool
    reason: str
    rule_refs: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class UnsupportedClaim(BaseModel):
    text: str
    kind: Literal["amount", "code", "date", "name", "percent", "other"]
    value: str


class VerificationReport(BaseModel):
    passed: bool
    claims_checked: int
    unsupported: list[UnsupportedClaim] = Field(default_factory=list)
    attempts: int = 1


class PreAuthSubmission(BaseModel):
    reference_id: str
    idempotency_key: str
    status: Literal["received", "approved", "pended", "denied"]
    submitted_at: datetime


class PreAuthLetter(BaseModel):
    letter_id: str
    plan_id: PlanId
    insurer: str
    role: Literal["primary", "secondary"]
    patient_id: PersonId
    claim_id: str
    subject: str
    html: str
    pdf_path: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    verification: VerificationReport
    status: Literal["ready", "submitted", "draft_not_submitted", "blocked"]
    submission: PreAuthSubmission | None = None


class Briefing(BaseModel):
    language: str
    script: str
    audio_path: str | None = None
    duration_s: float | None = None
    verification: VerificationReport
    status: Literal["ready", "text_only", "blocked"]


class RunResult(BaseModel):
    run_id: str
    created_at: datetime
    status: Literal["running", "completed", "completed_with_warnings", "failed"]
    mode: Literal["standard_cob", "irdai_choice"] = "standard_cob"
    household: Household | None = None
    documents: list[ExtractedDocument] = Field(default_factory=list)
    claims: list[Claim] = Field(default_factory=list)
    cob: COBResult | None = None
    cost_flows: list[CostFlow] = Field(default_factory=list)
    preauth_requirements: list[PreAuthRequirement] = Field(default_factory=list)
    letters: list[PreAuthLetter] = Field(default_factory=list)
    briefings: list[Briefing] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    assumptions: list[Assumption] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    trace: list[TraceEvent] = Field(default_factory=list)
    degradations: list[str] = Field(default_factory=list)


class PlanYear(BaseModel):
    type: Literal["calendar", "financial"]
    start_month: int
    start_day: int


class PlanSchedule(BaseModel):
    """A plan's Schedule of Benefits (mock). Amount fields ending in _inr are whole rupees."""

    plan_id: PlanId
    insurer: str
    name: str
    version: str
    policyholder: PersonId
    plan_year: PlanYear
    sum_insured: dict[str, Any]
    deductible: dict[str, int]
    coinsurance: dict[str, int]
    oop_max: dict[str, int]
    cob: dict[str, Any]
    deductible_carryover_q4: bool
    outpatient_physiotherapy: dict[str, Any]
    bundled_codes: list[dict[str, str]] = Field(default_factory=list)
    preauth: list[dict[str, Any]] = Field(default_factory=list)
    clauses: dict[str, str] = Field(default_factory=dict)


class CodeEntry(BaseModel):
    system: Literal["CPT", "ICD-10-CM", "ICD-10-WHO"]
    code: str
    descriptor: str  # CPT: short paraphrase (AMA text is copyrighted)
    url: str | None = None
    excerpt: str | None = None
    verified: bool = False
    notes: str | None = None


class CodePairEdit(BaseModel):
    """NCCI procedure-to-procedure relationship between two CPT codes."""

    column1: str
    column2: str
    modifier_indicator: Literal["0", "1", "9"] | None = None
    separately_reportable: bool | None = None  # None = unknown / not verified
    url: str | None = None
    excerpt: str | None = None
    verified: bool = False
    notes: str | None = None


class TimedUnitRule(BaseModel):
    code: str
    minutes_per_unit: int
    rule: str
    url: str | None = None
    excerpt: str | None = None
    verified: bool = False


class DescriptionMapping(BaseModel):
    """Maps free-text service descriptions to a code, used when documents print no code."""

    pattern: str
    system: Literal["CPT", "ICD-10-CM"]
    code: str
    note: str | None = None


class RegulationEntry(BaseModel):
    id: str
    authority: str
    title: str
    reference: str | None = None
    date: str | None = None
    clause: str | None = None
    excerpt: str | None = None
    summary: str
    url: str | None = None
    verified: bool = False


class Knowledge(BaseModel):
    codes: dict[str, CodeEntry] = Field(default_factory=dict)
    code_pairs: list[CodePairEdit] = Field(default_factory=list)
    timed_units: list[TimedUnitRule] = Field(default_factory=list)
    description_map: list[DescriptionMapping] = Field(default_factory=list)
    regulations: dict[str, RegulationEntry] = Field(default_factory=dict)

    def code(self, system: str, code: str) -> CodeEntry | None:
        return self.codes.get(f"{system}:{code}")
