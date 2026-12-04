"""Structured-output schemas the vision model fills, one field-key vocabulary per document type."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, create_model

PT_KEYS = (
    "patient_name", "invoice_number", "invoice_date", "provider_name", "treating_therapist",
    "referring_physician", "insurer_written", "member_id_written", "payment_status", "total_printed_paise",
    "total_final_paise", "amount_received_paise", "period_start", "period_end", "dates_of_service",
    "cancelled_dates", "chief_complaint", "diagnosis_text",
)
MRI_KEYS = (
    "patient_name", "dob", "uhid", "accession", "study_date", "report_date", "modality", "body_part",
    "laterality", "contrast", "referring_physician", "radiologist", "date_of_injury", "mechanism",
    "impression", "referral_date",
)
EST_KEYS = (
    "patient_name", "hospital", "surgeon", "estimate_number", "estimate_date", "proposed_doa", "proposed_dos",
    "expected_los_days", "room_category", "anaesthesia", "diagnosis_text", "procedure_text", "graft",
    "total_paise", "validity_days",
)
QUERY_KEYS = ("speaker", "intents", "insurers_mentioned")

KEYS = {"pt_invoice": PT_KEYS, "mri_report": MRI_KEYS, "surgeon_estimate": EST_KEYS, "user_query": QUERY_KEYS}

Laterality = Literal["right", "left", "bilateral"]


class LineOut(BaseModel):
    description: str
    code_on_document: str | None = None
    units_printed: int | None = None
    units_final: int | None = None
    rate: str | None = None
    amount_printed: str | None = None
    amount_final: str | None = None
    corrected_by_hand: bool = False
    laterality: Laterality | None = None
    quote: str
    page: int = 1
    bbox_hint: list[float] | None = None
    confidence: float = 0.9


class FindingOut(BaseModel):
    text: str
    negated: bool
    laterality: Laterality | None = None
    category: Literal["diagnosis", "exam_sign", "history", "imaging", "other"]
    quote: str
    page: int = 1
    bbox_hint: list[float] | None = None
    confidence: float = 0.9


class NoteOut(BaseModel):
    text: str
    quote: str
    page: int = 1
    bbox_hint: list[float] | None = None
    confidence: float = 0.8


class RereadOut(BaseModel):
    value: str | None
    quote: str
    legible: bool
    confidence: float


INTENTS = (
    "determine_primary_secondary_for_aarav_surgery", "determine_primary_secondary_for_priya_pt",
    "determine_primary_secondary", "estimate_out_of_pocket", "generate_preauth_letters_both_insurers",
    "avoid_claim_rejection", "other",
)


class QueryOut(BaseModel):
    speaker: str | None
    speaker_is_surgical_patient: bool
    speaker_quote: str
    intents: list[Literal[INTENTS]]  # type: ignore[valid-type]
    intent_quotes: list[str]
    insurers_mentioned: list[str]
    insurers_quote: str
    people_mentioned: list[str]


def _field_model(doc_id: str) -> type[BaseModel]:
    return create_model(
        f"Field_{doc_id}",
        key=(Literal[KEYS[doc_id]], ...),  # type: ignore[valid-type]
        value=(str | None, ...),
        quote=(str, ...),
        page=(int, 1),
        bbox_hint=(list[float] | None, None),
        handwritten=(bool, False),
        confidence=(float, 0.9),
    )


def doc_model(doc_id: str) -> type[BaseModel]:
    return create_model(
        f"Doc_{doc_id}",
        fields=(list[_field_model(doc_id)], ...),
        line_items=(list[LineOut], []),
        findings=(list[FindingOut], []),
        handwritten_notes=(list[NoteOut], []),
    )


DOC_MODELS = {k: doc_model(k) for k in ("pt_invoice", "mri_report", "surgeon_estimate")}
