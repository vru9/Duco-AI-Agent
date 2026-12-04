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


# --------------------------------------------------------------------------- evidence & audit

class Evidence(BaseModel):
    """One piece of support for a fact. IDs look like ``ev-0001``."""

    id: str
    kind: Literal["document", "api", "rule", "regulation", "calculation", "assumption", "user"]
    source: str                                   # file name, API endpoint, rule/clause id
    page: int | None = None                       # 1-indexed page for documents
    quote: str | None = None                      # exact text supporting the fact
    bbox: tuple[float, float, float, float] | None = None   # normalised x0,y0,x1,y1 in [0,1]
    method: str | None = None                     # "pdf-text", "vision:claude-opus-5-5", "ocr:rapidocr", ...
    confidence: float | None = None               # 0..1
    url: str | None = None                        # for regulations / code sets
    detail: dict[str, Any] = Field(default_factory=dict)


class Assumption(BaseModel):
    id: str                                       # "A-001"
    category: Literal["mock_data", "definition", "coding", "process", "regulatory"]
    text: str


class Issue(BaseModel):
    id: str
    severity: Literal["info", "warning", "blocker"]
    code: str                                     # e.g. TOTAL_CORRECTED, OCR_VISION_MISMATCH, BILL_UNPAID
    message: str
    evidence_ids: list[str] = Field(default_factory=list)
    resolution: str | None = None                 # how the agent resolved it, if it did
    needs_user: bool = False
    question: str | None = None                   # the exact question to ask the user


class TraceEvent(BaseModel):
    seq: int
    ts: datetime
    node: str                                     # graph node name
    kind: Literal[
        "node_start", "node_end", "tool_call", "llm_call", "retry", "circuit_open", "circuit_close",
        "fallback", "validation_fail", "reextract", "verifier_fail", "verifier_pass",
        "user_question", "decision", "degraded", "error",
    ]
    message: str
    data: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- extraction

class ExtractedValue(BaseModel):
    value: str | int | float | bool | None
    evidence_ids: list[str] = Field(default_factory=list)
    confidence: float = 1.0
    status: Literal["verified", "single_source", "conflict", "needs_confirmation"] = "single_source"


class ExtractedLineItem(BaseModel):
    description: str
    code_on_document: str | None = None           # CPT printed on the document, if any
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
    negated: bool = False                         # "No fracture" -> negated=True
    laterality: Literal["right", "left", "bilateral"] | None = None
    category: Literal["diagnosis", "exam_sign", "history", "imaging", "other"] = "imaging"
    evidence_ids: list[str] = Field(default_factory=list)


class PageInfo(BaseModel):
    page: int
    kind: Literal["text", "image"]
    chars: int = 0


class ExtractedDocument(BaseModel):
    doc_id: str                                   # "pt_invoice", "mri_report", "surgeon_estimate", "user_query"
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


# --------------------------------------------------------------------------- household & plans

class Person(BaseModel):
    id: PersonId
    name: str
    sex: Literal["F", "M"]
    dob: date | None = None


class Coverage(BaseModel):
    person_id: PersonId
    plan_id: PlanId
    insurer: str                                  # "Insurer1" / "Insurer2"
    member_id: str
    relationship: Literal["self", "spouse"]
    policyholder_id: PersonId


class Accumulator(BaseModel):
    person_id: PersonId
    plan_id: PlanId
    plan_year: str                                # "2026" or "FY2026-27"
    deductible_met_paise: Paise = 0
    deductible_met_in_q4_paise: Paise = 0          # portion applied in the last 3 months of the plan year
    oop_met_paise: Paise = 0
    sum_insured_used_paise: Paise = 0             # for floaters: family usage
    physio_visits_used: int = 0
    physio_paid_paise: Paise = 0


class Household(BaseModel):
    people: list[Person]
    coverages: list[Coverage]
    accumulators: list[Accumulator]


# --------------------------------------------------------------------------- claims & coding

class Diagnosis(BaseModel):
    code: str                                     # ICD-10-CM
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
    flags: list[str] = Field(default_factory=list)          # e.g. "bundled_modality", "inferred_code"
    evidence_ids: list[str] = Field(default_factory=list)


class Claim(BaseModel):
    claim_id: str                                 # "clm-priya-pt", "clm-aarav-acl"
    patient_id: PersonId
    claim_type: Literal["outpatient_reimbursement", "inpatient_planned"]
    provider: str
    service_start: date
    service_end: date
    lines: list[ServiceLine]
    diagnoses: list[Diagnosis] = Field(default_factory=list)
    billed_total_paise: Paise
    flags: list[str] = Field(default_factory=list)          # "bill_unpaid", "estimate_not_bill", ...
    evidence_ids: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- COB

class AdjudicationStep(BaseModel):
    step: int
    label: str                                    # "Apply remaining deductible"
    formula: str                                  # "min(eligible, deductible_remaining)"
    inputs: dict[str, int | str] = Field(default_factory=dict)
    result_paise: Paise
    rule_refs: list[str] = Field(default_factory=list)      # clause ids e.g. "plan_b.sob.4.2"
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
    deductible_credit_paise: Paise = 0            # credited from the other plan (cross-plan deductible)
    coinsurance_member_paise: Paise
    limit_reductions_paise: Paise = 0             # sub-limit / sum insured caps
    normal_liability_paise: Paise                 # what this plan pays as if it were primary
    paid_paise: Paise                             # actual payment after COB
    steps: list[AdjudicationStep] = Field(default_factory=list)


class ClaimCOBResult(BaseModel):
    claim_id: str
    patient_id: PersonId
    order: list[PlanId]                           # [primary, secondary]
    order_rule: str                               # human explanation
    order_rule_refs: list[str] = Field(default_factory=list)
    billed_paise: Paise
    primary: PlanAdjudication
    secondary: PlanAdjudication
    member_responsibility_paise: Paise
    member_breakdown: dict[str, Paise] = Field(default_factory=dict)   # deductible / coinsurance / not_covered
    invariants: dict[str, bool] = Field(default_factory=dict)


class ScenarioComparison(BaseModel):
    label: str                                    # "Standard COB order", "IRDAI: Plan B first for Priya"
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
    non_claimable_costs: list[dict[str, Any]] = Field(default_factory=list)   # e.g. brace ₹8,500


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
    claim_id: str                                 # or "household"
    nodes: list[FlowNode]
    links: list[FlowLink]


# --------------------------------------------------------------------------- outputs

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
    language: str                                 # BCP-47, e.g. "en-IN", "hi-IN"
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


# --------------------------------------------------------------------------- plan schedule (served by insurer APIs)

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
    sum_insured: dict[str, Any]                   # {type: family_floater|individual, amount_inr}
    deductible: dict[str, int]                    # {individual_inr}
    coinsurance: dict[str, int]                   # {insurer_pct}
    oop_max: dict[str, int]                       # {individual_inr}
    cob: dict[str, Any]                           # {method, credits_primary_deductible}
    deductible_carryover_q4: bool
    outpatient_physiotherapy: dict[str, Any]
    bundled_codes: list[dict[str, str]] = Field(default_factory=list)
    preauth: list[dict[str, Any]] = Field(default_factory=list)
    clauses: dict[str, str] = Field(default_factory=dict)


# --------------------------------------------------------------------------- reference knowledge (data/knowledge/*.yaml)

class CodeEntry(BaseModel):
    system: Literal["CPT", "ICD-10-CM", "ICD-10-WHO"]
    code: str
    descriptor: str                               # CPT: short paraphrase (AMA text is copyrighted)
    url: str | None = None
    excerpt: str | None = None                    # short quote from the source that supports the entry
    verified: bool = False                        # True only if checked against an authoritative source
    notes: str | None = None


class CodePairEdit(BaseModel):
    """NCCI procedure-to-procedure relationship between two CPT codes."""

    column1: str
    column2: str
    modifier_indicator: Literal["0", "1", "9"] | None = None
    separately_reportable: bool | None = None     # None = unknown / not verified
    url: str | None = None
    excerpt: str | None = None
    verified: bool = False
    notes: str | None = None


class TimedUnitRule(BaseModel):
    code: str
    minutes_per_unit: int
    rule: str                                     # e.g. CMS 8-minute rule table
    url: str | None = None
    excerpt: str | None = None
    verified: bool = False


class DescriptionMapping(BaseModel):
    """Maps free-text service descriptions to a code, used when documents print no code."""

    pattern: str                                  # case-insensitive regex
    system: Literal["CPT", "ICD-10-CM"]
    code: str
    note: str | None = None


class RegulationEntry(BaseModel):
    id: str                                       # "irdai.hlt.2024.multiple_policies"
    authority: str
    title: str
    reference: str | None = None                  # circular number
    date: str | None = None
    clause: str | None = None
    excerpt: str | None = None
    summary: str
    url: str | None = None
    verified: bool = False


class Knowledge(BaseModel):
    codes: dict[str, CodeEntry] = Field(default_factory=dict)        # key "CPT:29888", "ICD-10-CM:S83.511A"
    code_pairs: list[CodePairEdit] = Field(default_factory=list)
    timed_units: list[TimedUnitRule] = Field(default_factory=list)
    description_map: list[DescriptionMapping] = Field(default_factory=list)
    regulations: dict[str, RegulationEntry] = Field(default_factory=dict)

    def code(self, system: str, code: str) -> CodeEntry | None:
        return self.codes.get(f"{system}:{code}")
