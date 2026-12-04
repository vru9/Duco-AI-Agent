import pytest

from duco.briefing.facts import build_facts, record_evidence
from duco.briefing.script import check_translation, fill, guard, placeholders, template_script


def test_golden_fact_table(golden_ctx, ledger):
    bf = build_facts(golden_ctx)
    f = bf.facts
    assert f["AARAV_ACL_FIRST_PLAN"].display == "Plan B"
    assert f["AARAV_ACL_FIRST_PAYS"].display == "₹3,87,000"
    assert f["AARAV_ACL_FIRST_PAYS"].spoken == "three lakh eighty-seven thousand rupees"
    assert f["AARAV_ACL_SECOND_PAYS"].display == "₹63,000"
    assert f["AARAV_ACL_MEMBER_PAYS"].spoken == "zero rupees"
    assert f["PRIYA_PT_FIRST_PLAN"].display == "Plan A"
    assert f["PRIYA_PT_FIRST_PAYS"].display == "₹16,800"
    assert f["PRIYA_PT_SECOND_PAYS"].display == "₹9,000"
    assert f["PRIYA_PT_MEMBER_PAYS"].display == "₹4,200"
    assert f["HOUSEHOLD_PAYS"].display == "₹4,200"
    assert f["SAVING"].spoken == "four thousand two hundred rupees"
    assert f["REC_HOUSEHOLD_PAYS"].display == "₹0"
    assert f["PRIYA_PT_REC_FIRST_PLAN"].display == "Plan B"
    assert bf.switched_keys == ["PRIYA_PT"]
    assert f["AARAV_ACL_DATE"].display == "15 Dec 2026"
    assert f["AARAV_ACL_PREAUTH_PLANS"].display == "Plan A and Plan B"
    assert f["NONCLAIM_1_COST"].spoken == "about eight thousand five hundred rupees"
    assert f["CARRYOVER_PRIYA_PLAN_A_AMOUNT"].display == "₹6,000"
    assert f["CARRYOVER_AARAV_PLAN_A_AMOUNT"].display == "₹10,000"
    assert bf.unpaid_keys == ["PRIYA_PT"]
    record_evidence(bf, ledger)
    sources = {e.source for e in ledger.items}
    assert "briefing:fact:SAVING" in sources
    assert all(e.kind == "calculation" for e in ledger.items)


def test_no_saving_when_recommended_matches(golden_ctx):
    golden_ctx.cob.scenarios[1].claim_orders["clm-priya-pt"] = ["plan_a", "plan_b"]
    bf = build_facts(golden_ctx)
    assert not bf.has_saving and "SAVING" not in bf.facts


def test_template_is_safe_and_fills(golden_ctx):
    bf = build_facts(golden_ctx)
    script = template_script(bf)
    assert guard(script, bf) == []
    display = fill(script, bf, "display")
    spoken = fill(script, bf, "spoken")
    assert "{{" not in display
    assert "₹3,87,000" in display and "₹4,200" in display and "15 Dec 2026" in display
    assert "three lakh eighty-seven thousand rupees" in spoken
    assert "₹" not in spoken
    assert "the fifteenth of December" in spoken


@pytest.mark.parametrize("bad,problem", [
    ("Plan B pays 3,87,000 rupees.", "literal digits"),
    ("{{AARAV_ACL_FIRST_PLAN}} pays four lakh.", "number, month or day words"),
    ("Surgery is in December.", "number, month or day words"),
    ("Priya pays {{PRIYA_PT_MEMBER_PAYS}}.", "names and plan names"),
    ("Plan B pays {{AARAV_ACL_FIRST_PAYS}}.", "names and plan names"),
    ("You pay {{MADE_UP}}.", "unknown placeholders"),
    ("You pay {{PRIYA_PT_MEMBER_PAYS}.", "malformed"),
    ("{{PRIYA_PT_PATIENT}} pays {{AARAV_ACL_MEMBER_PAYS}}.", "mixes facts"),
    ("Hello.", "missing required"),
])
def test_guard_rejects(golden_ctx, bad, problem):
    bf = build_facts(golden_ctx)
    assert any(problem in p for p in guard(bad, bf))


def test_fill_rejects_unknown(golden_ctx):
    bf = build_facts(golden_ctx)
    with pytest.raises(KeyError):
        fill("{{NOPE}}", bf, "display")


def test_translation_placeholder_preservation(golden_ctx):
    bf = build_facts(golden_ctx)
    src = "{{AARAV_ACL_FIRST_PLAN}} pays {{AARAV_ACL_FIRST_PAYS}}. Keep the receipt."
    ok = "{{AARAV_ACL_FIRST_PLAN}} {{ AARAV_ACL_FIRST_PAYS }} का भुगतान करता है। रसीद संभाल कर रखें।"
    assert check_translation(src, ok, bf) == []
    dropped = "{{AARAV_ACL_FIRST_PLAN}} भुगतान करता है।"
    assert any("placeholders changed" in p for p in check_translation(src, dropped, bf))
    numbered = "{{AARAV_ACL_FIRST_PLAN}} 3,87,000 {{AARAV_ACL_FIRST_PAYS}}"
    assert any("digits" in p for p in check_translation(src, numbered, bf))
    devanagari_digits = "{{AARAV_ACL_FIRST_PLAN}} ३८७ {{AARAV_ACL_FIRST_PAYS}}"
    assert any("digits" in p for p in check_translation(src, devanagari_digits, bf))
    assert placeholders(ok) == ["AARAV_ACL_FIRST_PLAN", "AARAV_ACL_FIRST_PAYS"]


@pytest.mark.parametrize("hindi,bad", [
    ("{{AARAV_ACL_FIRST_PLAN}} तीन लाख {{AARAV_ACL_FIRST_PAYS}}", True),
    ("{{AARAV_ACL_FIRST_PLAN}} {{AARAV_ACL_FIRST_PAYS}} हज़ारों", True),
    ("{{AARAV_ACL_FIRST_PLAN}} {{AARAV_ACL_FIRST_PAYS}}, दिसंबर में।", True),
    ("{{AARAV_ACL_FIRST_PLAN}} {{AARAV_ACL_FIRST_PAYS}} देता है। एक से अधिक विचार।", False),
])
def test_translation_rejects_hindi_number_words(golden_ctx, hindi, bad):
    bf = build_facts(golden_ctx)
    src = "{{AARAV_ACL_FIRST_PLAN}} pays {{AARAV_ACL_FIRST_PAYS}}."
    problems = check_translation(src, hindi, bf)
    assert any("Hindi number" in p for p in problems) is bad


def test_translation_prompt_has_gender_hint(golden_ctx):
    from duco.briefing.script import translation_system

    system = translation_system(build_facts(golden_ctx))
    assert "{{PRIYA_PT_PATIENT}} is Priya, female" in system
    assert "{{AARAV_ACL_PATIENT}} is Aarav, male" in system
    assert "{{CARRYOVER_PRIYA_PLAN_A_NAME}} is Priya, female" in system
