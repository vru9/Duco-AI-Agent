"""Patient audio briefing via Sarvam AI TTS: generate_briefings(ctx, *, ledger, trace, out_dir, languages)."""
from __future__ import annotations

from pathlib import Path

from ..config import get_settings
from ..contracts import Briefing, VerificationReport
from .facts import BriefingFacts, build_facts, record_evidence
from .sarvam import SarvamClient
from .script import (check_translation, fill, guard, llm_script, placeholders, template_script,
                     translate_with_claude)
from .words import rupees_in_words_indian

NODE = "briefing"
__all__ = ["generate_briefings", "rupees_in_words_indian"]


def _verify(script: str, bf: BriefingFacts, ctx, own_problems: list[str], attempts: int, trace,
            style: str = "display") -> VerificationReport:
    display = fill(script, bf, style)
    report = VerificationReport(passed=not own_problems, claims_checked=len(placeholders(script)),
                                attempts=attempts)
    try:
        from ..verify import FactSet, verify_text

        external = verify_text(display, FactSet.from_context(ctx))
    except NotImplementedError:
        return report
    except Exception as e:
        trace.emit(NODE, "error", f"verify_text failed: {type(e).__name__}: {e}")
        return report
    external.attempts = attempts
    external.passed = external.passed and report.passed
    return external


def _english_script(bf: BriefingFacts, use_llm: bool, trace) -> tuple[str, int, str]:
    from .. import llm

    if use_llm and llm.available():
        try:
            script, attempts = llm_script(bf, trace=trace)
            trace.emit(NODE, "decision", "LLM script passed the placeholder guard", attempts=attempts)
            return script, attempts, "llm"
        except Exception as e:
            trace.emit(NODE, "fallback", f"using deterministic template script: {type(e).__name__}: {str(e)[:200]}")
    else:
        trace.emit(NODE, "fallback", "LLM unavailable; using deterministic template script")
    return template_script(bf), 1, "template"


def _translate(script: str, language: str, bf: BriefingFacts, sarvam: SarvamClient | None, use_llm: bool,
               trace) -> str | None:
    from .. import llm

    attempts = []
    if sarvam is not None:
        attempts.append(("sarvam", lambda: sarvam.translate(script, "en-IN", language)))
    if use_llm and llm.available():
        attempts.append(("claude", lambda: translate_with_claude(script, bf, trace=trace)))
    for name, fn in attempts:
        try:
            translated = fn()
        except Exception as e:
            trace.emit(NODE, "fallback", f"{name} translation to {language} failed: {type(e).__name__}")
            continue
        problems = check_translation(script, translated, bf)
        if not problems:
            trace.emit(NODE, "decision", f"{language} translation by {name} kept every placeholder")
            return translated
        trace.emit(NODE, "validation_fail", f"{name} translation to {language} rejected", problems=problems)
    return None


def _make_sarvam(trace) -> SarvamClient | None:
    key = get_settings().sarvam_api_key
    if not key:
        trace.emit(NODE, "degraded", "No Sarvam API key; briefings will be text only")
        return None
    return SarvamClient(key, trace=trace)


def generate_briefings(ctx, *, ledger, trace, out_dir, languages=("en-IN", "hi-IN"), sarvam=None,
                       use_llm: bool = True) -> list[Briefing]:
    trace.emit(NODE, "node_start", "Generating patient briefings", languages=list(languages))
    out = Path(out_dir) / "briefing"
    out.mkdir(parents=True, exist_ok=True)
    bf = build_facts(ctx)
    record_evidence(bf, ledger)
    trace.emit(NODE, "decision", f"Built fact table with {len(bf.facts)} facts", facts=sorted(bf.facts))

    english, attempts, source = _english_script(bf, use_llm, trace)
    report = _verify(english, bf, ctx, guard(english, bf), attempts, trace)
    if not report.passed and source == "llm":
        trace.emit(NODE, "verifier_fail", "LLM script failed verification; retrying with template",
                   unsupported=[u.model_dump() for u in report.unsupported])
        english, source = template_script(bf), "template"
        report = _verify(english, bf, ctx, guard(english, bf), attempts + 1, trace)

    own_client = sarvam is None
    if own_client:
        sarvam = _make_sarvam(trace)
    briefings = []
    for language in languages:
        placeholder_script, style, display_style, lang_report = english, "spoken", "display", report
        if not language.startswith("en"):
            translated = _translate(english, language, bf, sarvam, use_llm, trace)
            if translated is None:
                trace.emit(NODE, "degraded", f"{language} translation lost placeholders; using English for it")
                language_tts = "en-IN"
            else:
                placeholder_script, style, display_style = translated, "hindi", "display_hi"
                language_tts = language
                lang_report = _verify(translated, bf, ctx, [], attempts, trace, "display_hi")
        else:
            language_tts = language
        display = fill(placeholder_script, bf, display_style)
        spoken = fill(placeholder_script, bf, style)
        (out / f"briefing_{language}.txt").write_text(display, encoding="utf-8")
        if not lang_report.passed:
            trace.emit(NODE, "verifier_fail", f"{language} briefing blocked by verifier",
                       unsupported=[u.model_dump() for u in lang_report.unsupported])
            briefings.append(Briefing(language=language, script=display, verification=lang_report, status="blocked"))
            continue
        trace.emit(NODE, "verifier_pass", f"{language} briefing verified", claims_checked=lang_report.claims_checked,
                   script_source=source)
        audio_path, duration, status = None, None, "text_only"
        if sarvam is not None:
            path = out / f"briefing_{language}.wav"
            try:
                duration, chunks = sarvam.synthesize(spoken, language_tts, path)
                audio_path, status = str(path), "ready"
                trace.emit(NODE, "decision", f"{language} audio ready", path=str(path), duration_s=duration,
                           chunks=chunks)
            except Exception as e:
                trace.emit(NODE, "degraded", f"Sarvam TTS failed for {language}; text only: {type(e).__name__}",
                           error=str(e)[:200])
        briefings.append(Briefing(language=language, script=display, audio_path=audio_path, duration_s=duration,
                                  verification=lang_report, status=status))
    if own_client and sarvam is not None:
        sarvam.close()
    trace.emit(NODE, "node_end", "Briefings done", statuses={b.language: b.status for b in briefings})
    return briefings
