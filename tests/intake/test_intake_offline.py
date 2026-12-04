from pathlib import Path

import pytest

from duco import llm
from duco.evidence import EvidenceLedger
from duco.intake import extract_document, media
from duco.intake.grounding import OcrToken, clean_bbox, numeric_runs, ocr_check, quote_in_text
from duco.trace import TraceRecorder

INPUTS = Path(__file__).resolve().parents[2] / "data" / "inputs"


def test_sniff_uses_magic_bytes(tmp_path):
    assert media.sniff(INPUTS / "aarav_mri_report.pdf") == "application/pdf"
    assert media.sniff(INPUTS / "priya_pt_invoice.png") == "image/png"
    assert media.sniff(INPUTS / "surgeon_estimate.jpg") == "image/jpeg"
    assert media.sniff(INPUTS / "user_query.txt") == "text/plain"
    disguised = tmp_path / "scan.txt"
    disguised.write_bytes((INPUTS / "surgeon_estimate.jpg").read_bytes())
    assert media.sniff(disguised) == "image/jpeg"


def test_pdf_routes_per_page():
    routes = media.route_pdf(INPUTS / "aarav_mri_report.pdf")
    assert [r.kind for r in routes] == ["text", "text", "image"]
    assert routes[0].chars > 50 and "ACL" in routes[0].text.upper()
    assert routes[2].image is not None and routes[2].image.shape[0] > 1000


def test_preprocess_flattens_photo():
    img = media.load_image(INPUTS / "surgeon_estimate.jpg")
    assert media.find_document_quad(img) is not None
    out, steps = media.preprocess(img)
    assert "opencv:quad-warp" in steps and "opencv:clahe" in steps
    assert out.shape[0] > 1000


def test_quote_grounding_normalises_whitespace_case_and_dashes():
    page = "IMPRESSION\nComplete  tear of the anterior\ncruciate ligament.  No fracture – no loose body."
    assert quote_in_text("complete tear of the anterior cruciate ligament", page)
    assert quote_in_text("No fracture - no loose body", page)
    assert not quote_in_text("PCL tear", page)


def _tok(text, bbox=(0.7, 0.4, 0.9, 0.45)):
    return OcrToken(text=text, conf=0.95, bbox=bbox)


def test_ocr_digit_matching():
    tokens = [_tok("3,50,000.00"), _tok("29888", (0.1, 0.4, 0.2, 0.45)), _tok("Date:24-Nov-2026")]
    assert numeric_runs("₹ 3,50,000.00") == ["35000000"]
    assert ocr_check("3,50,000.00", tokens).status == "match"
    assert ocr_check("Rs 3,50,000/-", tokens).status == "match"
    assert ocr_check("29888", tokens).status == "match"
    assert ocr_check("24-Nov-2026", tokens).status == "match"
    assert ocr_check("1,00,000.00", tokens).status == "absent"
    assert ocr_check("Right", tokens).status == "absent"
    assert ocr_check("R", tokens).status == "na"


def test_ocr_near_miss_inside_bbox_is_conflict():
    tokens = [_tok("26,408.00")]
    near = ocr_check("26,400.00", tokens, bbox=(0.72, 0.41, 0.88, 0.44))
    assert near.status == "conflict" and near.expected == "2640000" and near.observed == "2640800"
    assert ocr_check("26,400.00", tokens).status == "absent"


def test_clean_bbox():
    assert clean_bbox([0.1, 0.2, 0.3, 0.4]) == (0.1, 0.2, 0.3, 0.4)
    assert clean_bbox([-0.1, 0.2, 1.3, 0.4]) == (0.0, 0.2, 1.0, 0.4)
    assert clean_bbox([0.5, 0.2, 0.3, 0.4]) is None
    assert clean_bbox(None) is None


@pytest.fixture
def no_llm(monkeypatch):
    def boom(*a, **k):
        raise llm.LLMUnavailable("offline test")

    monkeypatch.setattr(llm, "parse", boom)


def test_degraded_path_uses_ocr_and_regex(no_llm):
    trace, ledger = TraceRecorder(), EvidenceLedger()
    doc = extract_document(INPUTS / "surgeon_estimate.jpg", ledger=ledger, trace=trace)
    kinds = [e.kind for e in trace.events]
    assert "degraded" in kinds
    assert doc.doc_id == "surgeon_estimate" and doc.doc_type == "surgical_estimate"
    assert doc.fields["total_paise"].value == 45_000_000
    assert all(v.status == "needs_confirmation" and v.confidence <= 0.5 for v in doc.fields.values())
    lines = {li.code_on_document: li.amount_final_paise for li in doc.line_items}
    assert lines == {"29888": 35_000_000, "29881": 10_000_000}
    assert all(li.confidence <= 0.5 for li in doc.line_items)
    assert any(i.code == "LLM_DEGRADED" and i.needs_user for i in doc.issues)
    ev = ledger.get(doc.fields["total_paise"].evidence_ids[0])
    assert ev.kind == "document" and ev.method == "ocr:rapidocr" and ev.bbox is not None


def test_degraded_user_query(no_llm):
    trace = TraceRecorder()
    doc = extract_document(INPUTS / "user_query.txt", ledger=EvidenceLedger(), trace=trace)
    assert doc.doc_type == "user_query" and "degraded" in [e.kind for e in trace.events]
    intents = doc.fields["intents"].value.split(",")
    assert {"estimate_out_of_pocket", "generate_preauth_letters_both_insurers", "avoid_claim_rejection"} <= set(intents)
    assert "Insurer1" in doc.fields["insurers_mentioned"].value


def _conflict():
    from duco.intake.extract import Ctx
    from duco.intake.grounding import OcrCheck

    ctx = Ctx(path=INPUTS / "priya_pt_invoice.png", doc_id="pt_invoice", ledger=EvidenceLedger(), trace=TraceRecorder())
    return ctx, OcrCheck("conflict", _tok("26,408.00"), expected="2640000", observed="2640800")


def test_reread_loop_resolves_with_vision(monkeypatch):
    from duco.contracts import ExtractedValue
    from duco.intake import extract as ex

    monkeypatch.setattr(ex, "reread_region", lambda *a, **k: ExtractedValue(value="26,400.00", evidence_ids=["ev-x"]))
    ctx, chk = _conflict()
    status, new, eids = ex._resolve(ctx, "amount_printed", "q", 1, (0.7, 0.4, 0.9, 0.45), chk)
    assert (status, new, eids) == ("verified", None, ["ev-x"])
    assert [e.kind for e in ctx.trace.events] == ["reextract", "decision"]


def test_reread_loop_unresolved_asks_user(monkeypatch):
    from duco.contracts import ExtractedValue
    from duco.intake import extract as ex

    monkeypatch.setattr(ex, "reread_region", lambda *a, **k: ExtractedValue(value="illegible", evidence_ids=["ev-y"]))
    ctx, chk = _conflict()
    status, _, _ = ex._resolve(ctx, "amount_printed", "q", 1, None, chk)
    assert status == "needs_confirmation"
    assert [e.kind for e in ctx.trace.events].count("reextract") == 2
    assert ctx.issues and ctx.issues[0].needs_user and "2640800" in ctx.issues[0].question
