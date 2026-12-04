"""Fixture documents built from data/ground_truth/inputs_ground_truth.json, plus a fixture knowledge base."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from duco.contracts import (CodeEntry, DescriptionMapping, ExtractedDocument, ExtractedLineItem, ExtractedValue,
                            Finding, Household, Knowledge, TimedUnitRule)
from duco.evidence import EvidenceLedger
from duco.money import rupees
from duco.trace import TraceRecorder

ROOT = Path(__file__).resolve().parents[2]
GT = json.loads((ROOT / "data/ground_truth/inputs_ground_truth.json").read_text())


@pytest.fixture
def ledger() -> EvidenceLedger:
    return EvidenceLedger()


@pytest.fixture
def trace() -> TraceRecorder:
    return TraceRecorder()


@pytest.fixture
def household() -> Household:
    return Household.model_validate(yaml.safe_load((ROOT / "data/plans/household.yaml").read_text()))


class DocBuilder:
    def __init__(self, ledger: EvidenceLedger, file: str):
        self.ledger, self.file = ledger, file

    def ev(self, quote, page=1) -> list[str]:
        return [self.ledger.add(kind="document", source=self.file, page=page, quote=str(quote),
                                bbox=(0.1, 0.1, 0.9, 0.2), method="fixture", confidence=0.95)]

    def fields(self, **values) -> dict[str, ExtractedValue]:
        return {k: ExtractedValue(value=v, evidence_ids=self.ev(v)) for k, v in values.items()}


@pytest.fixture
def invoice(ledger) -> ExtractedDocument:
    g = GT["priya_pt_invoice.png"]
    b = DocBuilder(ledger, "priya_pt_invoice.png")
    dates = g["dates_of_service"]
    items = []
    for li in g["line_items"]:
        printed = li.get("sessions_printed", li["sessions"])
        items.append(ExtractedLineItem(
            description=li["description"], units_printed=printed, units_final=li["sessions"],
            rate_paise=rupees(li["unit_rate"]), amount_printed_paise=rupees(li.get("amount_printed", li["amount"])),
            amount_final_paise=rupees(li["amount"]), corrected_by_hand=printed != li["sessions"],
            evidence_ids=b.ev(li["description"])))
    return ExtractedDocument(
        doc_id="pt_invoice", file="priya_pt_invoice.png", doc_type="pt_invoice", media_type="image/png",
        fields=b.fields(
            patient_name=g["patient"]["name"], invoice_number=g["invoice"]["number"],
            invoice_date=g["invoice"]["date"], provider_name=g["provider"]["name"],
            treating_therapist=g["provider"]["treating_therapist"],
            referring_physician=g["provider"]["referring_physician"],
            insurer_written=g["insurance_as_written"]["insurer"],
            member_id_written=g["insurance_as_written"]["member_id"], payment_status="PAYMENT PENDING",
            total_printed_paise=rupees(g["totals"]["printed_total"]),
            total_final_paise=rupees(g["totals"]["corrected_total"]),
            amount_received_paise=rupees(g["totals"]["amount_received"]),
            period_start="2026-11-03", period_end="2026-11-28",
            dates_of_service=",".join(dates["evaluation"] + dates["therapy_sessions_charged"]),
            cancelled_dates=",".join(dates["cancelled_not_charged"]),
            chief_complaint="Low back pain x 6 months, mechanical",
            diagnosis_text="Dx for claim: chronic low back pain (mech.) ~6 mths"),
        line_items=items,
        handwritten_notes=[ExtractedValue(value=n, evidence_ids=b.ev(n)) for n in g["handwritten_notes"]])


@pytest.fixture
def mri(ledger) -> ExtractedDocument:
    g = GT["aarav_mri_report.pdf"]
    b = DocBuilder(ledger, "aarav_mri_report.pdf")
    findings = [Finding(text=f["finding"], laterality="right", category="imaging", evidence_ids=b.ev(f["finding"]))
                for f in g["positive_findings"]]
    findings += [Finding(text=f"No {t}", negated=True, laterality="right", category="imaging",
                         evidence_ids=b.ev(f"No {t}")) for t in g["negated_findings"]]
    exam = g["clinical_exam_from_referral"]
    findings += [
        Finding(text=f"Lachman {exam['lachman']}", laterality="right", category="exam_sign",
                evidence_ids=b.ev(exam["lachman"], page=3)),
        Finding(text=exam["complaints"], laterality="right", category="history",
                evidence_ids=b.ev(exam["complaints"], page=3)),
    ]
    s = g["study"]
    return ExtractedDocument(
        doc_id="mri_report", file="aarav_mri_report.pdf", doc_type="radiology_report", media_type="application/pdf",
        fields=b.fields(
            patient_name=g["patient"]["name"], dob=g["patient"]["dob"], uhid=g["patient"]["uhid"],
            accession=s["accession"], study_date=s["study_datetime"], report_date=s["report_datetime"],
            modality=s["modality"], body_part=s["body_part"], laterality=s["laterality"], contrast=s["contrast"],
            referring_physician=g["referring_physician"]["name"], radiologist=g["radiologist"]["name"],
            date_of_injury=s["date_of_injury"], mechanism=s["mechanism"],
            impression="Complete ACL tear; complex medial meniscus tear", referral_date=exam["date"]),
        findings=findings)


@pytest.fixture
def estimate(ledger) -> ExtractedDocument:
    g = GT["surgeon_estimate.jpg"]
    b = DocBuilder(ledger, "surgeon_estimate.jpg")
    items = [ExtractedLineItem(description=li["description"], code_on_document=li["cpt"], units_final=1,
                               amount_final_paise=rupees(li["amount"]), laterality=li["laterality"],
                               evidence_ids=b.ev(f"{li['cpt']} {li['amount']}")) for li in g["line_items"]]
    a = g["admission"]
    return ExtractedDocument(
        doc_id="surgeon_estimate", file="surgeon_estimate.jpg", doc_type="surgical_estimate", media_type="image/jpeg",
        fields=b.fields(
            patient_name=g["patient"]["name"], hospital=g["provider"]["hospital"], surgeon=g["provider"]["surgeon"],
            estimate_number=g["estimate"]["number"], estimate_date=g["estimate"]["date"], proposed_doa=a["doa"],
            proposed_dos=a["dos"], expected_los_days=a["expected_los_days"], room_category=a["room_category"],
            anaesthesia=a["anaesthesia"], diagnosis_text=g["diagnosis_text"],
            procedure_text="Arthroscopic ACL reconstruction + partial medial meniscectomy, right knee",
            graft=g["graft"], total_paise=rupees(g["total"]), validity_days=30),
        line_items=items,
        handwritten_notes=[ExtractedValue(value=n, evidence_ids=b.ev(n)) for n in g["handwritten_notes"]])


@pytest.fixture
def user_query(ledger) -> ExtractedDocument:
    b = DocBuilder(ledger, "user_query.txt")
    g = GT["user_query.txt"]
    return ExtractedDocument(doc_id="user_query", file="user_query.txt", doc_type="user_query",
                             media_type="text/plain",
                             fields=b.fields(speaker=g["speaker"], intents=",".join(g["intents"]),
                                             insurers_mentioned="Insurer1,Insurer2"))


@pytest.fixture
def docs(invoice, mri, estimate, user_query) -> list[ExtractedDocument]:
    return [invoice, mri, estimate, user_query]


def _code(system, code, descriptor, verified=True, notes=None):
    return CodeEntry(system=system, code=code, descriptor=descriptor, verified=verified, notes=notes,
                     url="https://example.test/codes", excerpt=descriptor)


@pytest.fixture
def knowledge() -> Knowledge:
    entries = [
        _code("CPT", "97161", "PT evaluation, low complexity"),
        _code("CPT", "97110", "Therapeutic exercise, each 15 minutes"),
        _code("CPT", "97010", "Hot or cold packs", notes="Bundled status for many payers"),
        _code("CPT", "29888", "Arthroscopically aided ACL repair/augmentation or reconstruction"),
        _code("CPT", "29881", "Knee arthroscopy with meniscectomy (medial OR lateral)"),
        _code("ICD-10-CM", "M54.50", "Low back pain, unspecified"),
        _code("ICD-10-CM", "S83.511A", "Sprain of ACL of right knee, initial encounter"),
        _code("ICD-10-CM", "S83.231A", "Complex tear of medial meniscus, current injury, right knee, initial"),
        _code("ICD-10-CM", "S83.411A", "Sprain of MCL of right knee, initial encounter"),
        _code("ICD-10-CM", "S80.01XA", "Contusion of right knee, initial encounter"),
    ]
    maps = [
        DescriptionMapping(pattern=r"evaluation|initial assessment", system="CPT", code="97161"),
        DescriptionMapping(pattern=r"therapeutic exercise", system="CPT", code="97110"),
        DescriptionMapping(pattern=r"moist heat|hot pack|heat pack", system="CPT", code="97010"),
        DescriptionMapping(pattern=r"low back pain", system="ICD-10-CM", code="M54.50"),
        DescriptionMapping(pattern=r"(anterior cruciate|\bACL\b).*(tear|rupture)|(tear|rupture).*(anterior cruciate|\bACL\b)",
                           system="ICD-10-CM", code="S83.511A"),
        DescriptionMapping(pattern=r"tear.*medial meniscus|medial meniscus.*tear", system="ICD-10-CM", code="S83.231A"),
        DescriptionMapping(pattern=r"\bMCL\b|medial collateral", system="ICD-10-CM", code="S83.411A"),
        DescriptionMapping(pattern=r"contusion|bone bruise", system="ICD-10-CM", code="S80.01XA"),
    ]
    return Knowledge(codes={f"{e.system}:{e.code}": e for e in entries}, description_map=maps,
                     timed_units=[TimedUnitRule(code="97110", minutes_per_unit=15, rule="CMS 8-minute rule")])
