from __future__ import annotations

from duco.contracts import ExtractedLineItem, ExtractedValue, Finding
from duco.money import rupees
from duco.validation import excluded_costs, reconcile


def codes(issues):
    return {i.code for i in issues}


def by_code(issues, code):
    return [i for i in issues if i.code == code]


def blockers(issues):
    return [i for i in issues if i.severity == "blocker"]


class FakeReread:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, doc_id, page, question, bbox):
        self.calls.append((doc_id, page, question, bbox))
        value = self.answers.pop(0) if self.answers else None
        return ExtractedValue(value=value, evidence_ids=[], status="verified")


def test_clean_documents_have_no_blockers(docs, ledger, trace):
    out, issues = reconcile(docs, ledger=ledger, trace=trace)
    assert blockers(issues) == []
    assert {"TOTAL_CORRECTED", "EXCLUDED_COST_NOTED", "BILL_UNPAID", "OPD_COVERAGE_CHECK"} <= codes(issues)
    assert by_code(issues, "BILL_UNPAID")[0].severity == "warning"
    assert by_code(issues, "OPD_COVERAGE_CHECK")[0].severity == "info"
    assert "LATERALITY_MISMATCH" not in codes(issues)
    assert "CHRONOLOGY_VIOLATION" not in codes(issues)
    assert len(out) == len(docs)
    assert all(e.node == "validate" for e in trace.events)
    assert any(e.kind == "decision" for e in trace.events)


def test_reconcile_does_not_mutate_inputs(docs, ledger, trace):
    docs[0].line_items[1] = docs[0].line_items[1].model_copy(update={"amount_final_paise": rupees(26400)})
    reconcile(docs, ledger=ledger, trace=trace, reread=FakeReread(rupees(24000)))
    assert docs[0].line_items[1].amount_final_paise == rupees(26400)


def test_total_corrected_explains_handwritten_total(docs, ledger, trace):
    _, issues = reconcile(docs, ledger=ledger, trace=trace)
    iss = by_code(issues, "TOTAL_CORRECTED")[0]
    assert iss.severity == "info"
    assert "₹30,000" in iss.resolution and "₹32,700" in iss.resolution
    assert "equals the sum of the corrected line items" in iss.resolution
    assert iss.evidence_ids


def test_line_amount_left_uncorrected_is_blocker_without_reread(invoice, ledger, trace):
    invoice.line_items[1] = invoice.line_items[1].model_copy(update={"amount_final_paise": rupees(26400)})
    _, issues = reconcile([invoice], ledger=ledger, trace=trace)
    iss = by_code(issues, "LINE_ARITHMETIC_MISMATCH")[0]
    assert iss.severity == "blocker" and iss.needs_user
    assert "₹26,400" in iss.question and "₹24,000" in iss.question
    assert any(e.kind == "validation_fail" for e in trace.events)


def test_reread_resolves_line_amount(invoice, ledger, trace):
    invoice.line_items[1] = invoice.line_items[1].model_copy(update={"amount_final_paise": rupees(26400)})
    reread = FakeReread(rupees(24000))
    out, issues = reconcile([invoice], ledger=ledger, trace=trace, reread=reread)
    assert len(reread.calls) == 1
    doc_id, page, question, bbox = reread.calls[0]
    assert doc_id == "pt_invoice" and page == 1 and bbox is not None
    assert "Therapeutic Exercise" in question
    assert out[0].line_items[1].amount_final_paise == rupees(24000)
    assert blockers(issues) == []
    assert by_code(issues, "LINE_REREAD_RESOLVED")
    assert any(e.kind == "reextract" for e in trace.events)


def test_reread_accepts_rupee_string(invoice, ledger, trace):
    invoice.line_items[1] = invoice.line_items[1].model_copy(update={"amount_final_paise": rupees(26400)})
    out, issues = reconcile([invoice], ledger=ledger, trace=trace, reread=FakeReread("₹24,000/-"))
    assert out[0].line_items[1].amount_final_paise == rupees(24000)
    assert blockers(issues) == []


def test_reread_resolves_units(invoice, ledger, trace):
    invoice.line_items[2] = invoice.line_items[2].model_copy(update={"units_final": 11})
    reread = FakeReread(rupees(3000), rupees(3000), 10)
    out, issues = reconcile([invoice], ledger=ledger, trace=trace, reread=reread)
    assert out[0].line_items[2].units_final == 10
    assert len(reread.calls) == 3
    assert blockers(issues) == []


def test_reread_is_capped_at_two_per_field(invoice, ledger, trace):
    invoice.line_items[1] = invoice.line_items[1].model_copy(update={"amount_final_paise": rupees(26400)})
    reread = FakeReread(*[rupees(26400)] * 10)
    _, issues = reconcile([invoice], ledger=ledger, trace=trace, reread=reread)
    line_calls = [c for c in reread.calls if "line 2" in c[2]]
    assert len(line_calls) == 4
    assert by_code(issues, "LINE_ARITHMETIC_MISMATCH")


def test_reread_exception_counts_as_failed_attempt(invoice, ledger, trace):
    invoice.line_items[1] = invoice.line_items[1].model_copy(update={"amount_final_paise": rupees(26400)})

    def boom(*_):
        raise RuntimeError("vision down")

    _, issues = reconcile([invoice], ledger=ledger, trace=trace, reread=boom)
    assert by_code(issues, "LINE_ARITHMETIC_MISMATCH")
    assert any(e.kind == "error" for e in trace.events)


def test_invoice_total_mismatch(invoice, ledger, trace):
    invoice.fields["total_final_paise"] = ExtractedValue(value=rupees(31000))
    _, issues = reconcile([invoice], ledger=ledger, trace=trace)
    assert by_code(issues, "INVOICE_TOTAL_MISMATCH")[0].needs_user
    out, issues = reconcile([invoice], ledger=ledger, trace=trace, reread=FakeReread(rupees(30000)))
    assert out[0].fields["total_final_paise"].value == rupees(30000)
    assert "INVOICE_TOTAL_MISMATCH" not in codes(issues)


def test_estimate_arithmetic(estimate, ledger, trace):
    _, issues = reconcile([estimate], ledger=ledger, trace=trace)
    assert "ESTIMATE_TOTAL_MISMATCH" not in codes(issues)
    estimate.fields["total_paise"] = ExtractedValue(value=rupees(460000))
    _, issues = reconcile([estimate], ledger=ledger, trace=trace)
    assert by_code(issues, "ESTIMATE_TOTAL_MISMATCH")[0].severity == "blocker"
    out, issues = reconcile([estimate], ledger=ledger, trace=trace, reread=FakeReread(rupees(450000)))
    assert out[0].fields["total_paise"].value == rupees(450000)
    assert "ESTIMATE_TOTAL_MISMATCH" not in codes(issues)


def test_left_laterality_in_estimate_is_blocker(docs, estimate, ledger, trace):
    estimate.line_items[0] = estimate.line_items[0].model_copy(update={"laterality": "left"})
    _, issues = reconcile(docs, ledger=ledger, trace=trace)
    iss = by_code(issues, "LATERALITY_MISMATCH")[0]
    assert iss.severity == "blocker" and iss.needs_user and "left" in iss.message


def test_brace_added_as_line_is_removed(docs, estimate, ledger, trace):
    estimate.line_items.append(ExtractedLineItem(description="Hinged knee brace", units_final=1,
                                                 amount_final_paise=rupees(8500)))
    out, issues = reconcile(docs, ledger=ledger, trace=trace)
    est = next(d for d in out if d.doc_id == "surgeon_estimate")
    assert [li.code_on_document for li in est.line_items] == ["29888", "29881"]
    assert by_code(issues, "DECOY_LINE_REMOVED")
    assert "ESTIMATE_TOTAL_MISMATCH" not in codes(issues)


def test_excluded_brace_noted_not_claimed(docs, ledger, trace):
    _, issues = reconcile(docs, ledger=ledger, trace=trace)
    iss = by_code(issues, "EXCLUDED_COST_NOTED")
    assert len(iss) == 1 and iss[0].severity == "info" and "₹8,500" in iss[0].message
    assert excluded_costs(docs)[0]["amount_paise"] == rupees(8500)


def test_chronology_and_validity(estimate, mri, ledger, trace):
    _, issues = reconcile([mri, estimate], ledger=ledger, trace=trace)
    assert not {"CHRONOLOGY_VIOLATION", "ESTIMATE_EXPIRED"} & codes(issues)
    estimate.fields["validity_days"] = ExtractedValue(value=10)
    estimate.fields["proposed_dos"] = ExtractedValue(value="2026-11-20")
    _, issues = reconcile([mri, estimate], ledger=ledger, trace=trace)
    assert by_code(issues, "CHRONOLOGY_VIOLATION")
    estimate.fields["proposed_dos"] = ExtractedValue(value="2026-12-15")
    _, issues = reconcile([mri, estimate], ledger=ledger, trace=trace)
    assert by_code(issues, "ESTIMATE_EXPIRED")[0].needs_user


def test_patient_name_consistency(mri, estimate, ledger, trace):
    estimate.fields["patient_name"] = ExtractedValue(value="Mr. Arav Sen")
    _, issues = reconcile([mri, estimate], ledger=ledger, trace=trace)
    assert by_code(issues, "NAME_VARIANT")
    estimate.fields["patient_name"] = ExtractedValue(value="Rohan Mehta")
    _, issues = reconcile([mri, estimate], ledger=ledger, trace=trace)
    assert by_code(issues, "NAME_MISMATCH")[0].severity == "blocker"


def test_negation_sanity(mri, ledger, trace):
    mri.findings.append(Finding(text="PCL intact", negated=False, category="imaging"))
    out, issues = reconcile([mri], ledger=ledger, trace=trace)
    assert by_code(issues, "NEGATION_CORRECTED")
    assert next(f for f in out[0].findings if f.text == "PCL intact").negated
    assert not next(f for f in out[0].findings if f.text.startswith("Complex tear")).negated


def test_cancelled_date_removed_from_dates_of_service(invoice, ledger, trace):
    invoice.fields["dates_of_service"] = ExtractedValue(
        value=invoice.fields["dates_of_service"].value + ",2026-11-19")
    out, issues = reconcile([invoice], ledger=ledger, trace=trace)
    assert "2026-11-19" not in out[0].fields["dates_of_service"].value
    assert by_code(issues, "CANCELLED_DATE_REMOVED")


def test_uncoded_line_outside_printed_total_is_removed(estimate, ledger, trace):
    estimate.handwritten_notes = []
    estimate.line_items.append(ExtractedLineItem(description="Cryo-cuff", units_final=1,
                                                 amount_final_paise=rupees(6000)))
    out, issues = reconcile([estimate], ledger=ledger, trace=trace)
    assert len(out[0].line_items) == 2
    assert by_code(issues, "DECOY_LINE_REMOVED")
    assert "ESTIMATE_TOTAL_MISMATCH" not in codes(issues)


def test_abbreviated_laterality_is_understood(mri, estimate, ledger, trace):
    mri.fields["laterality"] = ExtractedValue(value="RT")
    _, issues = reconcile([mri, estimate], ledger=ledger, trace=trace)
    assert "LATERALITY_MISMATCH" not in codes(issues)
    mri.fields["laterality"] = ExtractedValue(value="Lt knee")
    _, issues = reconcile([mri, estimate], ledger=ledger, trace=trace)
    assert by_code(issues, "LATERALITY_MISMATCH")
