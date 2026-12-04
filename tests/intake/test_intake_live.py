import json
from pathlib import Path

import pytest

from duco.evidence import EvidenceLedger
from duco.intake import extract_all, reread_region
from duco.trace import TraceRecorder

ROOT = Path(__file__).resolve().parents[2]
GT = json.loads((ROOT / "data" / "ground_truth" / "inputs_ground_truth.json").read_text())
FIXTURES = Path(__file__).parent / "fixtures"


def _paise(rupees: int) -> int:
    return rupees * 100


@pytest.fixture(scope="module")
def run():
    ledger, trace = EvidenceLedger(), TraceRecorder()
    docs = extract_all(ROOT / "data" / "inputs", ledger=ledger, trace=trace)
    FIXTURES.mkdir(exist_ok=True)
    (FIXTURES / "live_extraction.json").write_text(
        json.dumps([d.model_dump(mode="json") for d in docs], indent=1, ensure_ascii=False))
    (FIXTURES / "live_evidence.json").write_text(
        json.dumps([e.model_dump(mode="json") for e in ledger.items], indent=1, ensure_ascii=False))
    return {d.doc_id: d for d in docs}, ledger, trace


@pytest.mark.live
def test_no_degradation_and_evidence_resolves(run):
    docs, ledger, trace = run
    assert list(docs) == ["pt_invoice", "mri_report", "surgeon_estimate", "user_query"]
    assert "degraded" not in [e.kind for e in trace.events]
    for d in docs.values():
        for v in list(d.fields.values()) + d.handwritten_notes:
            assert all(ledger.get(e) for e in v.evidence_ids)


@pytest.mark.live
def test_pt_invoice_corrections(run):
    gt = GT["priya_pt_invoice.png"]
    pt = run[0]["pt_invoice"]
    f = pt.fields
    assert f["total_printed_paise"].value == _paise(gt["totals"]["printed_total"]) == 3_270_000
    assert f["total_final_paise"].value == _paise(gt["totals"]["corrected_total"]) == 3_000_000
    assert f["payment_status"].value == "unpaid"
    assert f["invoice_date"].value == gt["invoice"]["date"]
    charged = gt["dates_of_service"]["evaluation"] + gt["dates_of_service"]["therapy_sessions_charged"]
    assert set(f["dates_of_service"].value.split(",")) == set(charged)
    assert "2026-11-19" in f["cancelled_dates"].value
    ex = next(li for li in pt.line_items if "exercise" in li.description.lower())
    assert (ex.units_printed, ex.units_final) == (11, 10)
    assert ex.amount_final_paise == 2_400_000 and ex.corrected_by_hand
    assert all(li.code_on_document is None for li in pt.line_items)


@pytest.mark.live
def test_surgeon_estimate(run):
    est = run[0]["surgeon_estimate"]
    lines = {li.code_on_document: li.amount_final_paise for li in est.line_items}
    assert lines == {"29888": 35_000_000, "29881": 10_000_000}
    assert est.fields["total_paise"].value == 45_000_000
    assert est.fields["proposed_doa"].value == "2026-12-14"
    assert est.fields["proposed_dos"].value == "2026-12-15"
    assert any("8,500" in str(n.value) for n in est.handwritten_notes)
    assert all(li.laterality == "right" for li in est.line_items)


@pytest.mark.live
def test_mri_findings(run):
    mri = run[0]["mri_report"]
    assert [p.kind for p in mri.pages] == ["text", "text", "image"]
    assert mri.fields["laterality"].value == "right" and mri.fields["contrast"].value is False
    acl = [x for x in mri.findings if x.category == "imaging"
           and ("acl" in x.text.lower() or "anterior cruciate" in x.text.lower()) and "tear" in x.text.lower()]
    assert acl and not any(x.negated for x in acl)
    fractures = [x for x in mri.findings if x.category == "imaging" and "fracture" in x.text.lower()]
    assert fractures and all(x.negated for x in fractures)
    signs = " ".join(x.text.lower() for x in mri.findings if x.category == "exam_sign")
    assert "lachman" in signs and "drawer" in signs and "mcmurray" in signs
    assert mri.fields["referral_date"].value == "2026-11-10"


@pytest.mark.live
def test_user_query(run):
    q = run[0]["user_query"]
    assert set(GT["user_query.txt"]["intents"]) <= set(q.fields["intents"].value.split(","))
    assert "Insurer1" in q.fields["insurers_mentioned"].value and "Insurer2" in q.fields["insurers_mentioned"].value
    assert q.fields["speaker"].value == "Aarav Sen"


@pytest.mark.live
def test_reread_region_image_and_pdf_page(run):
    ledger, trace = run[1], run[2]
    total = reread_region(ROOT / "data" / "inputs" / "surgeon_estimate.jpg", page=1,
                          question="What is the TOTAL ESTIMATED COST amount? Report it exactly as written.",
                          bbox=(0.55, 0.40, 0.92, 0.46), ledger=ledger, trace=trace)
    assert "45000000" in "".join(c for c in str(total.value) if c.isdigit())
    assert ledger.get(total.evidence_ids[0]).method.startswith("vision-reread")
    lachman = reread_region(ROOT / "data" / "inputs" / "aarav_mri_report.pdf", page=3,
                            question="What does the handwritten note say about the Lachman test?",
                            ledger=ledger, trace=trace)
    assert "+" in str(lachman.value) or "pos" in str(lachman.value).lower()
