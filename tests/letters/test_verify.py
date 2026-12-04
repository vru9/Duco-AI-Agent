from __future__ import annotations

from datetime import date

import pytest

from duco.verify import FactSet, verify_text


@pytest.fixture
def facts(golden_ctx) -> FactSet:
    return FactSet.from_context(golden_ctx)


def test_facts_collect_golden_numbers(facts):
    for rupee in (450000, 350000, 100000, 387000, 63000, 390000, 16800, 9000, 4200, 30000, 13200, 8500,
                  10000, 20000, 60000, 75000, 500000, 400000, 6000):
        assert rupee * 100 in facts.amounts_paise, rupee
    assert {"29888", "29881", "S83.511A", "M54.50"} <= facts.codes
    assert {date(2026, 12, 15), date(2026, 12, 14), date(2026, 11, 21)} <= facts.dates
    assert {80, 20, 90, 10} <= facts.percents
    assert {"insurer1", "insurer2", "plan a", "plan b", "aarav sen"} <= facts.names
    assert "INS2-CHP-771093-01" in facts.other


def test_correct_text_passes(facts):
    text = ("Aarav Sen (INS2-CHP-771093-01) is scheduled for CPT 29888 and 29881 on 15-Dec-2026 for "
            "S83.511A and S83.231A. Estimated cost ₹4,50,000 (₹3,50,000 + Rs. 1,00,000/-). Insurer2 (Plan B) "
            "pays 90%, i.e. INR 387000, leaving ₹63,000.00 for Insurer1 under Plan A. Admission 14/12/2026, "
            "MRI on 21 November 2026.")
    report = verify_text(text, facts)
    assert report.passed, report.unsupported
    assert report.claims_checked >= 15


@pytest.mark.parametrize("bad, kind", [
    ("The estimated cost is ₹4,60,000.", "amount"),
    ("We plan to perform CPT 29882 (meniscus repair).", "code"),
    ("Surgery is scheduled for 16-Dec-2026.", "date"),
    ("Insurer2 pays 85% after the deductible.", "percent"),
    ("Diagnosis S83.512A confirmed.", "code"),
    ("Member id INS2-CHP-771093-09.", "other"),
    ("Insurer3 is primary.", "name"),
])
def test_planted_errors_are_caught(facts, bad, kind):
    report = verify_text(bad, facts)
    assert not report.passed
    assert any(u.kind == kind for u in report.unsupported), report.unsupported


@pytest.mark.parametrize("text", [
    "Total of 4.5 lakh rupees",
    "four lakh fifty thousand rupees",
    "Rs. Thirty thousand only",
    "chaar lakh pachaas hazaar",
    "कुल ₹४,५०,००० का अनुमान, यानी 4.5 लाख",
    "Plan B pays ₹3.87 lakh",
    "INR 450000",
])
def test_indian_money_forms_pass(facts, text):
    report = verify_text(text, facts)
    assert report.passed, report.unsupported
    assert report.claims_checked >= 1


@pytest.mark.parametrize("text", ["4.6 lakh", "four lakh sixty thousand rupees", "Rs. 4,60,000/-", "पांच लाख दस हज़ार"])
def test_indian_money_forms_wrong_value_fail(facts, text):
    assert not verify_text(text, facts).passed


def test_non_claims_are_ignored(facts):
    report = verify_text("ROM 10-90 degrees, about 7 mm translation, 2 days stay, 36-year-old, accession "
                         "MR26-118294, ref SOSH/EST/26/03317, Mumbai 400058.", facts)
    assert report.passed, report.unsupported
