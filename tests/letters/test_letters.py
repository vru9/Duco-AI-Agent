from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from duco import letters, llm
from duco.evidence import EvidenceLedger
from duco.letters import Narrative, NarrativeSentence, idempotency_key
from duco.trace import TraceRecorder

from .conftest import FakeGateway

GOOD = [
    NarrativeSentence(section="clinical_summary", evidence_ids=["hx-1", "mri-1"],
                      text="Mr Sen sustained a non-contact twisting injury to the right knee, and MRI confirms a "
                           "complete tear of the anterior cruciate ligament."),
    NarrativeSentence(section="medical_necessity", evidence_ids=["exam-1", "exam-2", "mri-2"],
                      text="Objective instability on Lachman and anterior drawer testing, with a complex inner-zone "
                           "medial meniscus tear, supports reconstruction with partial meniscectomy."),
    NarrativeSentence(section="conservative_management", evidence_ids=["tx-1"],
                      text="He was managed with a knee brace, cryotherapy and a short course of anti-inflammatories."),
]
WRONG_AMOUNT = NarrativeSentence(section="medical_necessity", evidence_ids=["est-1"],
                                 text="The package is estimated at ₹4,60,000 including the graft.")
OUT_OF_WHITELIST = NarrativeSentence(section="clinical_summary", evidence_ids=["ev-9999"],
                                     text="The patient also has a history of diabetes.")


@pytest.fixture
def run(golden_ctx, tmp_path, monkeypatch):
    def _run(narratives=None, gateway=None, available=True):
        calls = []

        def fake_parse(model, content, **kw):
            calls.append(content)
            if narratives is None:
                raise llm.LLMUnavailable("offline")
            return Narrative(sentences=list(narratives[min(len(calls), len(narratives)) - 1]))

        monkeypatch.setattr(llm, "available", lambda: available)
        monkeypatch.setattr(llm, "parse", fake_parse)
        trace = TraceRecorder()
        gw = gateway or FakeGateway()
        out = letters.generate_letters(golden_ctx, gateway=gw, ledger=EvidenceLedger(), trace=trace, out_dir=tmp_path)
        return out, trace, gw, calls
    return _run


def test_two_letters_primary_then_secondary(run):
    out, trace, gw, _ = run([GOOD])
    assert [(l.plan_id, l.insurer, l.role) for l in out] == [("plan_b", "Insurer2", "primary"),
                                                               ("plan_a", "Insurer1", "secondary")]
    for l in out:
        assert l.claim_id == "clm-aarav-acl" and l.patient_id == "aarav"
        assert l.verification.passed and l.status == "submitted" and l.submission is not None
        for s in ("29888", "29881", "S83.511A", "S83.231A", "₹3,50,000", "₹1,00,000", "₹4,50,000", "14-Dec-2026",
                  "15-Dec-2026", "Twin sharing", "Spinal + adductor canal block", "Aarav Sen"):
            assert s in l.html, s
    primary, secondary = out
    assert "INS2-CHP-771093-01" in primary.html and "INS1-GMC-448812-02" in primary.html
    assert "Self (policyholder)" in primary.html
    assert "Spouse (dependent)" in secondary.html and "Priya Sen" in secondary.html
    assert "COB notification" in secondary.html and "₹3,87,000" in secondary.html and "₹63,000" in secondary.html
    assert "Medical necessity" in primary.html and "Clinical findings" not in primary.html
    kinds = [e.kind for e in trace.events]
    assert kinds.count("verifier_pass") == 2 and "verifier_fail" not in kinds
    assert len(gw.calls) == 2


def test_out_of_whitelist_sentence_rejected(run):
    out, trace, _, _ = run([GOOD + [OUT_OF_WHITELIST]])
    assert all("diabetes" not in l.html for l in out)
    assert any(e.kind == "validation_fail" for e in trace.events)


def test_wrong_amount_regenerates_then_passes(run):
    out, trace, _, calls = run([GOOD + [WRONG_AMOUNT], GOOD])
    assert all(l.verification.passed and "4,60,000" not in l.html for l in out)
    assert any("₹4,60,000" in c for c in calls[1:])
    kinds = [e.kind for e in trace.events]
    assert "verifier_fail" in kinds and "verifier_pass" in kinds
    assert out[0].verification.attempts == 2


def test_wrong_amount_persisting_is_dropped(run):
    out, trace, _, calls = run([GOOD + [WRONG_AMOUNT]])
    assert len(calls) == 2 * 3
    for l in out:
        assert l.verification.passed and l.status == "submitted"
        assert "4,60,000" not in l.html and "complete tear of the anterior cruciate ligament" in l.html
    dropped = [e for e in trace.events if e.kind == "verifier_fail" and e.data.get("dropped")]
    assert dropped and "4,60,000" in dropped[0].data["dropped"][0]["text"]


def test_llm_unavailable_degrades_to_verbatim_findings(run):
    out, trace, _, _ = run(None)
    for l in out:
        assert l.verification.passed and l.status == "submitted"
        assert "Clinical findings" in l.html and "Lachman test positive, grade 2" in l.html
        assert "Medical necessity" not in l.html
        assert "Fracture" not in l.html.split("Clinical findings")[1]
    assert any(e.kind == "degraded" for e in trace.events)


def test_insurer_down_keeps_draft(run):
    out, trace, _, _ = run([GOOD], gateway=FakeGateway(down={"plan_a"}))
    status = {l.plan_id: l.status for l in out}
    assert status == {"plan_b": "submitted", "plan_a": "draft_not_submitted"}


def test_unverified_letter_is_blocked_and_not_submitted(golden_ctx, run):
    golden_ctx.claims[1].lines[0].description = "ACL reconstruction (quoted ₹3,75,000)"
    gw = FakeGateway()
    out, _, _, _ = run([GOOD], gateway=gw)
    assert all(l.status == "blocked" and not l.verification.passed for l in out)
    assert gw.calls == []


def test_idempotency_key_stable(run):
    k1 = idempotency_key("plan_b", "INS2-CHP-771093-01", ["29888", "29881"], date(2026, 12, 15))
    assert k1 == idempotency_key("plan_b", "INS2-CHP-771093-01", ["29881", "29888"], "2026-12-15")
    assert k1 != idempotency_key("plan_a", "INS2-CHP-771093-01", ["29881", "29888"], "2026-12-15")
    out1, _, gw1, _ = run([GOOD])
    out2, _, gw2, _ = run([GOOD])
    assert [c[2] for c in gw1.calls] == [c[2] for c in gw2.calls]
    assert gw1.calls[0][2] == k1


def test_pdf_and_html_written(run, tmp_path):
    out, trace, _, _ = run([GOOD])
    for l in out:
        assert (tmp_path / "letters" / f"{l.letter_id}.html").exists()
    if any(e.kind == "degraded" and "PDF" in e.message for e in trace.events):
        pytest.skip("No Chrome/Chromium available for PDF rendering")
    for l in out:
        assert l.pdf_path and Path(l.pdf_path).stat().st_size > 5000
        assert Path(l.pdf_path).read_bytes()[:4] == b"%PDF"
