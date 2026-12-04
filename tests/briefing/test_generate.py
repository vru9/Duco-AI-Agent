import json

import httpx
from tenacity import wait_none

import duco.briefing.script as script_mod
import duco.llm as llm
from duco.briefing import generate_briefings
from duco.briefing.sarvam import SarvamClient
from duco.briefing.facts import build_facts
from duco.briefing.script import ScriptOut

from .conftest import sarvam_handler

def to_hindi(text: str) -> str:
    return text.replace("pays", "भुगतान करता है").replace("Hello", "नमस्ते")


def sarvam(handler, trace):
    return SarvamClient("k", transport=httpx.MockTransport(handler), wait=wait_none(), max_attempts=2, trace=trace)


def test_template_path_with_audio(golden_ctx, ledger, trace, tmp_path):
    handler, calls = sarvam_handler(translate=to_hindi)
    out = generate_briefings(golden_ctx, ledger=ledger, trace=trace, out_dir=tmp_path,
                             sarvam=sarvam(handler, trace))
    assert [b.language for b in out] == ["en-IN", "hi-IN"]
    assert all(b.status == "ready" and b.duration_s and b.duration_s > 0 for b in out)
    en, hi = out
    assert "₹3,87,000" in en.script and "₹4,200" in en.script
    assert (tmp_path / "briefing" / "briefing_en-IN.wav").exists()
    assert (tmp_path / "briefing" / "briefing_hi-IN.wav").exists()
    assert "₹3,87,000" in hi.script and "नमस्ते" in hi.script
    assert "प्लान ए और प्लान बी" in hi.script and "लगभग ₹8,500" in hi.script and "Priya" not in hi.script
    assert en.verification.passed and en.verification.claims_checked > 10
    tts_texts = [json.loads(c.content)["text"] for c in calls if c.url.path == "/text-to-speech"]
    assert any("three lakh eighty-seven thousand rupees" in t for t in tts_texts)
    assert any("3,87,000 रुपये" in t for t in tts_texts)
    assert any(e.source == "briefing:fact:AARAV_ACL_FIRST_PAYS" for e in ledger.items)
    assert all(e.node == "briefing" for e in trace.events)


def test_tts_failure_gives_text_only(golden_ctx, ledger, trace, tmp_path):
    handler, _ = sarvam_handler([500] * 50)
    out = generate_briefings(golden_ctx, ledger=ledger, trace=trace, out_dir=tmp_path, languages=("en-IN",),
                             sarvam=sarvam(handler, trace))
    assert out[0].status == "text_only" and out[0].audio_path is None
    assert "₹3,87,000" in out[0].script
    assert any(e.kind == "degraded" for e in trace.events)


def test_no_sarvam_key_text_only(golden_ctx, ledger, trace, tmp_path):
    out = generate_briefings(golden_ctx, ledger=ledger, trace=trace, out_dir=tmp_path)
    assert [b.status for b in out] == ["text_only", "text_only"]
    assert any(e.kind == "degraded" and "translation" in e.message for e in trace.events)
    assert out[1].script == out[0].script


def test_translation_losing_placeholders_falls_back(golden_ctx, ledger, trace, tmp_path):
    handler, _ = sarvam_handler(translate=lambda s: "अनुवाद।")
    out = generate_briefings(golden_ctx, ledger=ledger, trace=trace, out_dir=tmp_path,
                             sarvam=sarvam(handler, trace))
    assert out[1].script == out[0].script and out[1].status == "ready"
    assert any(e.kind == "validation_fail" for e in trace.events)


def test_llm_script_with_digits_retries_then_uses_valid(golden_ctx, ledger, trace, tmp_path, monkeypatch):
    good = script_mod.template_script(build_facts(golden_ctx)).replace("Hello.", "Namaste, and hello.")
    replies = iter(["Aarav pays 0 rupees.", good])
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "parse", lambda model, content, **kw: ScriptOut(script=next(replies)))
    out = generate_briefings(golden_ctx, ledger=ledger, trace=trace, out_dir=tmp_path, languages=("en-IN",))
    assert out[0].verification.attempts == 2
    assert out[0].script.startswith("Namaste")
    assert any(e.kind == "validation_fail" for e in trace.events)
    assert "₹3,87,000" in out[0].script


def test_llm_always_bad_falls_back_to_template(golden_ctx, ledger, trace, tmp_path, monkeypatch):
    calls = []

    def fake_parse(model, content, **kw):
        calls.append(1)
        return ScriptOut(script="You will pay 4200 rupees in December.")

    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "parse", fake_parse)
    out = generate_briefings(golden_ctx, ledger=ledger, trace=trace, out_dir=tmp_path, languages=("en-IN",))
    assert len(calls) == 3
    assert any(e.kind == "fallback" for e in trace.events)
    assert "₹3,87,000" in out[0].script and "4200" not in out[0].script


def test_verifier_failure_blocks(golden_ctx, ledger, trace, tmp_path, monkeypatch):
    import duco.verify as verify
    from duco.contracts import UnsupportedClaim, VerificationReport

    monkeypatch.setattr(verify.FactSet, "from_context", classmethod(lambda cls, ctx: cls()))
    monkeypatch.setattr(verify, "verify_text", lambda text, facts: VerificationReport(
        passed=False, claims_checked=1, unsupported=[UnsupportedClaim(text="₹4,200", kind="amount", value="4200")]))
    out = generate_briefings(golden_ctx, ledger=ledger, trace=trace, out_dir=tmp_path, languages=("en-IN",))
    assert out[0].status == "blocked" and out[0].audio_path is None
    assert any(e.kind == "verifier_fail" for e in trace.events)


def test_verifier_pass_is_used(golden_ctx, ledger, trace, tmp_path, monkeypatch):
    import duco.verify as verify
    from duco.contracts import VerificationReport

    seen = []
    monkeypatch.setattr(verify.FactSet, "from_context", classmethod(lambda cls, ctx: cls()))
    monkeypatch.setattr(verify, "verify_text",
                        lambda text, facts: seen.append(text) or VerificationReport(passed=True, claims_checked=7))
    out = generate_briefings(golden_ctx, ledger=ledger, trace=trace, out_dir=tmp_path, languages=("en-IN",))
    assert out[0].status == "text_only" and out[0].verification.claims_checked == 7
    assert "₹3,87,000" in seen[0]
