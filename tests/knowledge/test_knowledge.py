from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from duco.contracts import CodePairEdit, Knowledge
from duco.knowledge import load, map_description, map_descriptions

ROOT = Path(__file__).resolve().parents[2]
GROUND_TRUTH = ROOT / "data" / "ground_truth" / "inputs_ground_truth.json"

CODE_KEYS = {
    "cpt": "CPT",
    "inferred_cpt": "CPT",
    "cpt_alternatives": "CPT",
    "icd10_cm": "ICD-10-CM",
    "inferred_icd10_cm": "ICD-10-CM",
    "acceptable_icd10_cm": "ICD-10-CM",
    "icd10_who": "ICD-10-WHO",
}
CPT_IN_TEXT = re.compile(r"\b(29\d{3}|97\d{3})\b")


@pytest.fixture(scope="module")
def kb() -> Knowledge:
    return load()


def _ground_truth_codes(node, found: set[tuple[str, str]]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in CODE_KEYS and value is not None:
                for code in value if isinstance(value, list) else [value]:
                    found.add((CODE_KEYS[key], code))
            else:
                _ground_truth_codes(value, found)
    elif isinstance(node, list):
        for item in node:
            _ground_truth_codes(item, found)
    elif isinstance(node, str):
        for code in CPT_IN_TEXT.findall(node):
            found.add(("CPT", code))


def test_load_validates_and_is_cached(kb: Knowledge) -> None:
    assert isinstance(kb, Knowledge)
    assert load() is kb
    assert kb.codes and kb.code_pairs and kb.timed_units and kb.description_map and kb.regulations
    for key, entry in kb.codes.items():
        assert key == f"{entry.system}:{entry.code}"


def test_every_entry_is_sourced(kb: Knowledge) -> None:
    sourced = list(kb.codes.values()) + kb.code_pairs + kb.timed_units + list(kb.regulations.values())
    for item in sourced:
        assert item.url, f"missing url: {item}"
        no_edit_found = isinstance(item, CodePairEdit) and item.modifier_indicator is None and not item.excerpt
        if item.verified and no_edit_found:
            assert item.notes and "both orders" in item.notes, f"absence finding must say what was searched: {item}"
        elif item.verified:
            assert item.excerpt, f"verified entry needs an excerpt: {item}"
            assert len(item.excerpt.split()) <= 30, f"excerpt too long: {item}"
        elif "notes" in type(item).model_fields:
            assert item.notes, f"unverified entry must explain why: {item}"


def test_ground_truth_codes_exist(kb: Knowledge) -> None:
    found: set[tuple[str, str]] = set()
    _ground_truth_codes(json.loads(GROUND_TRUTH.read_text(encoding="utf-8")), found)
    assert ("CPT", "29888") in found and ("ICD-10-CM", "S83.511A") in found
    missing = sorted(f"{s}:{c}" for s, c in found if kb.code(s, c) is None)
    assert not missing, f"codes in ground truth but not in codes.yaml: {missing}"


def test_cpt_descriptors_are_short_paraphrases(kb: Knowledge) -> None:
    for entry in kb.codes.values():
        if entry.system == "CPT":
            assert len(entry.descriptor.split()) <= 12, entry.descriptor


@pytest.mark.parametrize(
    ("text", "system", "code"),
    [
        ("Physiotherapy Evaluation — initial assessment", "CPT", "97161"),
        ("Initial assessment", "CPT", "97161"),
        ("Therapeutic Exercise — supervised, 45 min", "CPT", "97110"),
        ("Moist Heat Pack — lumbar, 15 min", "CPT", "97010"),
        ("Hot pack", "CPT", "97010"),
        ("Arthroscopically aided anterior cruciate ligament (ACL) reconstruction", "CPT", "29888"),
        ("ACL reconstruction, right knee", "CPT", "29888"),
        ("Arthroscopy, knee, surgical; with meniscectomy (medial)", "CPT", "29881"),
        ("Arthroscopic meniscectomy, medial and lateral", "CPT", "29880"),
        ("Arthroscopic meniscus repair, medial", "CPT", "29882"),
        ("Complete tear of the anterior cruciate ligament, right knee", "ICD-10-CM", "S83.511A"),
        ("ACL complete tear right knee", "ICD-10-CM", "S83.511A"),
        ("Complex tear of posterior horn of medial meniscus, right knee", "ICD-10-CM", "S83.231A"),
        ("Grade I MCL sprain, right knee", "ICD-10-CM", "S83.411A"),
        ("Bone contusion, lateral femoral condyle, right knee", "ICD-10-CM", "S80.01XA"),
        ("complex medial meniscus tear right", "ICD-10-CM", "S83.231A"),
        ("MCL sprain right", "ICD-10-CM", "S83.411A"),
        ("bone contusion knee right", "ICD-10-CM", "S80.01XA"),
        ("low back pain", "ICD-10-CM", "M54.50"),
        ("Chronic low back pain (mechanical), about 6 months", "ICD-10-CM", "M54.50"),
    ],
)
def test_description_map_examples(kb: Knowledge, text: str, system: str, code: str) -> None:
    entry = map_description(text, system, kb)
    assert entry is not None and entry.code == code, (text, entry)


def test_ground_truth_findings_map_when_laterality_is_appended(kb: Knowledge) -> None:
    gt = json.loads(GROUND_TRUTH.read_text(encoding="utf-8"))
    findings = [f for f in gt["aarav_mri_report.pdf"]["positive_findings"] if f["icd10_cm"]]
    assert findings
    for f in findings:
        entry = map_description(f"{f['finding']}, right knee", "ICD-10-CM", kb)
        assert entry is not None and entry.code == f["icd10_cm"], (f["finding"], entry)
    for item in gt["priya_pt_invoice.png"]["line_items"]:
        entry = map_description(item["description"], "CPT", kb)
        assert entry is not None and entry.code == item["inferred_cpt"], item["description"]
    for item in gt["surgeon_estimate.jpg"]["line_items"]:
        entry = map_description(item["description"], "CPT", kb)
        assert entry is not None and entry.code == item["cpt"], item["description"]


def test_description_map_needs_laterality_and_system(kb: Knowledge) -> None:
    assert map_description("Complete ACL tear", "ICD-10-CM", kb) is None
    assert map_description("Complete ACL tear, right knee", "CPT", kb) is None
    assert map_description("", "CPT", kb) is None
    codes = {e.code for e in map_descriptions(
        "Complete ACL tear with complex medial meniscus tear — right knee", "ICD-10-CM", kb)}
    assert codes == {"S83.511A", "S83.231A"}


def test_timed_unit_rule_for_97110(kb: Knowledge) -> None:
    rule = next(r for r in kb.timed_units if r.code == "97110")
    assert rule.minutes_per_unit == 15
    assert "38" in rule.rule and "52" in rule.rule


def test_ncci_pairs(kb: Knowledge) -> None:
    pairs = {(p.column1, p.column2): p for p in kb.code_pairs}
    assert pairs[("29888", "29881")].separately_reportable is True
    assert pairs[("97110", "97010")].separately_reportable is True
    assert "status B" in (kb.code("CPT", "97010").notes or "")


def test_irdai_multiple_policies_regulation(kb: Knowledge) -> None:
    reg = kb.regulations["irdai.hlt.2024.multiple_policies"]
    assert reg.authority == "IRDAI"
    assert reg.reference == "IRDAI/HLT/CIR/PRO/84/5/2024"
    assert reg.verified and reg.clause and "18(a)" in reg.clause
    assert "naic.model120.nondependent_dependent" in kb.regulations
