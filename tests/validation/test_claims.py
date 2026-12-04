from __future__ import annotations

from datetime import date

from duco.contracts import ExtractedLineItem, ExtractedValue, Finding
from duco.money import rupees
from duco.validation import build_claims, reconcile

THERAPY = [date(2026, 11, d) for d in (5, 7, 10, 12, 14, 17, 21, 24, 26, 28)]


def run(docs, household, knowledge, ledger, trace, issues=None):
    out, _ = reconcile(docs, ledger=ledger, trace=trace)
    return {c.claim_id: c for c in build_claims(out, household, knowledge=knowledge, ledger=ledger, trace=trace,
                                                 issues=issues)}


def test_golden_priya_pt_claim(docs, household, knowledge, ledger, trace):
    issues = []
    c = run(docs, household, knowledge, ledger, trace, issues)["clm-priya-pt"]
    assert c.patient_id == "priya" and c.claim_type == "outpatient_reimbursement"
    assert c.billed_total_paise == rupees(30000)
    assert c.service_start == date(2026, 11, 3) and c.service_end == date(2026, 11, 28)
    assert c.flags == ["bill_unpaid"]
    ev, tx, heat = c.lines
    assert (ev.cpt, ev.cpt_units, ev.sessions, ev.billed_paise) == ("97161", 1, 1, rupees(3000))
    assert ev.dates_of_service == [date(2026, 11, 3)]
    assert "inferred_code" in ev.flags
    assert (tx.cpt, tx.cpt_units, tx.sessions, tx.billed_paise) == ("97110", 30, 10, rupees(24000))
    assert tx.dates_of_service == THERAPY
    assert date(2026, 11, 19) not in tx.dates_of_service
    assert (heat.cpt, heat.sessions, heat.billed_paise) == ("97010", 10, rupees(3000))
    assert {"inferred_code", "bundled_modality"} <= set(heat.flags)
    assert "bundled_modality" not in tx.flags
    assert [(d.code, d.primary) for d in c.diagnoses] == [("M54.50", True)]
    assert [i for i in issues if i.severity != "info"] == []


def test_golden_aarav_acl_claim(docs, household, knowledge, ledger, trace):
    c = run(docs, household, knowledge, ledger, trace)["clm-aarav-acl"]
    assert c.patient_id == "aarav" and c.claim_type == "inpatient_planned"
    assert c.service_start == date(2026, 12, 15)
    assert c.billed_total_paise == rupees(450000)
    assert c.flags == ["estimate_not_bill"]
    assert [(ln.cpt, ln.billed_paise, ln.laterality) for ln in c.lines] == [
        ("29888", rupees(350000), "right"), ("29881", rupees(100000), "right")]
    assert all(ln.dates_of_service == [date(2026, 12, 15)] for ln in c.lines)
    dx = {d.code: d.primary for d in c.diagnoses}
    assert dx == {"S83.511A": True, "S83.231A": True, "S83.411A": False, "S80.01XA": False}
    assert [d.code for d in c.diagnoses[:2]] == ["S83.511A", "S83.231A"]


def test_claims_in_date_of_service_order(docs, household, knowledge, ledger, trace):
    out, _ = reconcile(docs, ledger=ledger, trace=trace)
    claims = build_claims(out, household, knowledge=knowledge, ledger=ledger, trace=trace)
    assert [c.claim_id for c in claims] == ["clm-priya-pt", "clm-aarav-acl"]


def test_every_line_and_diagnosis_has_document_evidence(docs, household, knowledge, ledger, trace):
    for c in run(docs, household, knowledge, ledger, trace).values():
        for item in [*c.lines, *c.diagnoses]:
            kinds = {ledger.get(e).kind for e in item.evidence_ids}
            assert "document" in kinds, item
        assert c.evidence_ids


def test_unit_calculation_recorded(docs, household, knowledge, ledger, trace):
    tx = run(docs, household, knowledge, ledger, trace)["clm-priya-pt"].lines[1]
    calc = [ledger.get(e) for e in tx.evidence_ids if ledger.get(e).kind == "calculation"]
    assert calc and calc[0].detail["units"] == 30 and calc[0].detail["units_per_session"] == 3


def test_dates_without_evaluation_date_use_period_start(invoice, docs, household, knowledge, ledger, trace):
    invoice.fields["dates_of_service"] = ExtractedValue(value=",".join(d.isoformat() for d in THERAPY))
    c = run(docs, household, knowledge, ledger, trace)["clm-priya-pt"]
    assert c.lines[0].dates_of_service == [date(2026, 11, 3)]
    assert c.lines[1].dates_of_service == THERAPY


def test_negated_findings_never_become_diagnoses(mri, docs, household, knowledge, ledger, trace):
    mri.findings = [f for f in mri.findings if "anterior cruciate" not in f.text]
    mri.findings.append(Finding(text="No tear of the anterior cruciate ligament", negated=False, category="imaging"))
    mri.findings.append(Finding(text="No MCL injury", negated=True, category="imaging"))
    mri.findings = [f for f in mri.findings if "MCL sprain" not in f.text]
    c = run(docs, household, knowledge, ledger, trace)["clm-aarav-acl"]
    codes = {d.code for d in c.diagnoses}
    assert "S83.511A" not in codes and "S83.411A" not in codes
    assert "S83.231A" in codes


def test_exam_signs_and_uncertain_findings_not_coded(mri, docs, household, knowledge, ledger, trace):
    mri.findings = [Finding(text="? ACL tear (R)", category="imaging"),
                    Finding(text="ACL tear suspected clinically", category="exam_sign")]
    issues = []
    c = run(docs, household, knowledge, ledger, trace, issues)["clm-aarav-acl"]
    assert c.diagnoses == []
    assert any(i.code == "DIAGNOSIS_UNMAPPED" for i in issues)


def test_unmapped_description_gets_no_code(invoice, docs, household, knowledge, ledger, trace):
    invoice.line_items.append(ExtractedLineItem(description="Dry needling", units_final=1, rate_paise=0,
                                                amount_final_paise=0))
    issues = []
    c = run(docs, household, knowledge, ledger, trace, issues)["clm-priya-pt"]
    assert c.lines[-1].cpt is None
    iss = [i for i in issues if i.code == "CODE_UNMAPPED"]
    assert iss and iss[0].severity == "blocker" and iss[0].needs_user


def test_unverified_code_is_used_with_warning(docs, household, knowledge, ledger, trace):
    knowledge.codes["CPT:97110"] = knowledge.codes["CPT:97110"].model_copy(update={"verified": False})
    issues = []
    c = run(docs, household, knowledge, ledger, trace, issues)["clm-priya-pt"]
    assert c.lines[1].cpt == "97110" and "code_unverified" in c.lines[1].flags
    assert any(i.code == "CODE_UNVERIFIED" and i.severity == "warning" for i in issues)


def test_mapped_code_missing_from_table_is_not_used(docs, household, knowledge, ledger, trace):
    del knowledge.codes["CPT:97161"]
    issues = []
    c = run(docs, household, knowledge, ledger, trace, issues)["clm-priya-pt"]
    assert c.lines[0].cpt is None
    assert any(i.code == "CODE_UNMAPPED" for i in issues)


def test_printed_code_not_in_knowledge_warns(docs, household, knowledge, ledger, trace):
    del knowledge.codes["CPT:29881"]
    issues = []
    c = run(docs, household, knowledge, ledger, trace, issues)["clm-aarav-acl"]
    assert c.lines[1].cpt == "29881" and "code_unverified" in c.lines[1].flags
    assert any(i.code == "CODE_UNVERIFIED" for i in issues)


def test_brace_line_never_reaches_claim(estimate, docs, household, knowledge, ledger, trace):
    estimate.line_items.append(ExtractedLineItem(description="Hinged knee brace", units_final=1,
                                                 amount_final_paise=rupees(8500)))
    c = run(docs, household, knowledge, ledger, trace)["clm-aarav-acl"]
    assert c.billed_total_paise == rupees(450000) and len(c.lines) == 2
    claims = build_claims(docs, household, knowledge=knowledge, ledger=ledger, trace=trace)
    assert sum(ln.billed_paise for ln in claims[-1].lines) == rupees(450000)


def test_issues_default_to_source_document(invoice, docs, household, knowledge, ledger, trace):
    del knowledge.codes["CPT:97161"]
    build_claims(docs, household, knowledge=knowledge, ledger=ledger, trace=trace)
    assert any(i.code == "CODE_UNMAPPED" for i in invoice.issues)


def test_missing_knowledge_degrades_without_inventing_codes(docs, household, ledger, trace, monkeypatch):
    import duco.knowledge

    def unavailable(*a, **k):
        raise FileNotFoundError("data/knowledge")

    monkeypatch.setattr(duco.knowledge, "load", unavailable)
    issues = []
    claims = {c.claim_id: c for c in build_claims(docs, household, knowledge=None, ledger=ledger, trace=trace,
                                                   issues=issues)}
    assert all(ln.cpt is None for ln in claims["clm-priya-pt"].lines)
    assert [ln.cpt for ln in claims["clm-aarav-acl"].lines] == ["29888", "29881"]
    assert any(i.code == "CODE_UNMAPPED" for i in issues)
    assert any(e.kind == "degraded" for e in trace.events)
