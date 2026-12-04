from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path

import pytest

from duco.contracts import Finding
from duco.money import rupees
from duco.validation import build_claims, reconcile

EVIDENCE_PACK = Path(__file__).resolve().parents[2].parent / "agent-ac57566bc5712a8a6"
LOADER = EVIDENCE_PACK / "src/duco/knowledge/__init__.py"
DATA = EVIDENCE_PACK / "data/knowledge"

pytestmark = pytest.mark.skipif(not (LOADER.exists() and DATA.is_dir()), reason="evidence-pack worktree not present")


@pytest.fixture
def real_knowledge():
    spec = importlib.util.spec_from_file_location("evidence_pack_knowledge", LOADER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.load(DATA)


def test_real_knowledge_builds_golden_claims(docs, household, real_knowledge, ledger, trace):
    issues = []
    out, _ = reconcile(docs, ledger=ledger, trace=trace)
    claims = build_claims(out, household, knowledge=real_knowledge, ledger=ledger, trace=trace, issues=issues)
    by_id = {c.claim_id: c for c in claims}
    assert list(by_id) == ["clm-priya-pt", "clm-aarav-acl"]

    pt = by_id["clm-priya-pt"]
    assert [(ln.cpt, ln.billed_paise, ln.sessions, ln.cpt_units) for ln in pt.lines] == [
        ("97161", rupees(3000), 1, 1), ("97110", rupees(24000), 10, 30), ("97010", rupees(3000), 10, 10)]
    assert pt.lines[0].dates_of_service == [date(2026, 11, 3)]
    assert {"inferred_code", "bundled_modality"} <= set(pt.lines[2].flags)
    assert "bundled_modality" not in pt.lines[1].flags
    assert all("inferred_code" in ln.flags for ln in pt.lines)
    assert pt.billed_total_paise == rupees(30000)
    assert [(d.code, d.primary) for d in pt.diagnoses] == [("M54.50", True)]

    acl = by_id["clm-aarav-acl"]
    assert [(ln.cpt, ln.billed_paise) for ln in acl.lines] == [("29888", rupees(350000)), ("29881", rupees(100000))]
    assert acl.service_start == date(2026, 12, 15)
    assert {d.code: d.primary for d in acl.diagnoses} == {
        "S83.511A": True, "S83.231A": True, "S83.411A": False, "S80.01XA": False}
    assert [d.code for d in acl.diagnoses[:2]] == ["S83.511A", "S83.231A"]
    assert [i for i in issues if i.severity != "info"] == []


def test_negated_finding_text_is_dropped_before_mapping(docs, household, real_knowledge, ledger, trace):
    mri = next(d for d in docs if d.doc_id == "mri_report")
    mri.findings = [Finding(text="No ACL tear", laterality="right", category="imaging"),
                    Finding(text="Grade I MCL sprain", laterality="right", category="imaging")]
    out, _ = reconcile(docs, ledger=ledger, trace=trace)
    acl = {c.claim_id: c for c in build_claims(out, household, knowledge=real_knowledge, ledger=ledger,
                                               trace=trace, issues=[])}["clm-aarav-acl"]
    assert [d.code for d in acl.diagnoses] == ["S83.411A"]
