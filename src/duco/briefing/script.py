"""Placeholder scripts: template, LLM writer, digit/number guard, translation and filling."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter

from pydantic import BaseModel

from .facts import GLOBAL, BriefingFacts

PLACEHOLDER = re.compile(r"\{\{\s*([A-Z0-9_]+)\s*\}\}")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?।])\s+")
_NUMBER_WORDS = (
    "zero|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|"
    "seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|"
    "lakh|lakhs|crore|crores|million|percent|per cent|half|nothing|free"
)
_MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
_WEEKDAYS = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
_FORBIDDEN_WORDS = re.compile(rf"\b(?:{_NUMBER_WORDS}|{_MONTHS}|{_WEEKDAYS})\b", re.I)
_HINDI_NUMBER_WORDS = {unicodedata.normalize("NFC", w) for w in (
    "शून्य दो तीन चार पाँच पांच छह छः सात आठ नौ दस ग्यारह बारह पंद्रह बीस तीस चालीस पचास साठ सत्तर अस्सी नब्बे "
    "सौ आधा आधी प्रतिशत फ़ीसदी फीसदी जनवरी फ़रवरी फरवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर "
    "दिसंबर सोमवार मंगलवार बुधवार गुरुवार शुक्रवार शनिवार रविवार").split()}
_HINDI_MAGNITUDES = tuple(unicodedata.normalize("NFC", w) for w in ("लाख", "हज़ार", "हजार", "करोड़", "करोड"))
_TOKEN_STRIP = ".,;:!?।\"'()-–—"


class ScriptOut(BaseModel):
    script: str


def placeholders(text: str) -> list[str]:
    return PLACEHOLDER.findall(text)


def normalise(text: str) -> str:
    return PLACEHOLDER.sub(lambda m: "{{" + m.group(1) + "}}", text)


def fill(text: str, bf: BriefingFacts, style: str) -> str:
    out = PLACEHOLDER.sub(lambda m: bf.facts[m.group(1)].value(style), text)
    if "{{" in out or "}}" in out:
        raise ValueError("unfilled placeholder remains")
    return out


def guard(text: str, bf: BriefingFacts, *, check_words: bool = True, required: bool = True) -> list[str]:
    """Return the problems that make a placeholder script unsafe; empty means safe."""
    problems: list[str] = []
    names = placeholders(text)
    unknown = sorted({n for n in names if n not in bf.facts})
    if unknown:
        problems.append(f"unknown placeholders: {unknown}")
    bare = PLACEHOLDER.sub(" ", text)
    if "{" in bare or "}" in bare:
        problems.append("malformed placeholder braces")
    digits = re.findall(r"\d+", bare)
    if digits:
        problems.append(f"literal digits outside placeholders: {digits[:5]}")
    if check_words:
        words = sorted({w.lower() for w in _FORBIDDEN_WORDS.findall(bare)})
        if words:
            problems.append(f"number, month or day words must be placeholders: {words}")
        literals = sorted({t for t in bf.literal_terms if re.search(rf"\b{re.escape(t)}\b", bare, re.I)})
        if literals:
            problems.append(f"names and plan names must be placeholders: {literals}")
    if required:
        missing = sorted(bf.required - set(names))
        if missing:
            problems.append(f"missing required placeholders: {missing}")
    for sentence in _SENTENCE_SPLIT.split(text):
        groups = {bf.facts[n].group for n in placeholders(sentence) if n in bf.facts} - {GLOBAL}
        if len(groups) > 1:
            problems.append(f"one sentence mixes facts from different claims: {sorted(groups)}")
            break
    return problems


def template_script(bf: BriefingFacts) -> str:
    s = ["Hello. Here is a simple summary of your health insurance claims.",
         "When you are covered by more than one plan, one plan pays first. It is called the primary plan. "
         "The other plan, the secondary plan, then pays some or all of what is left."]
    for k in bf.claim_keys:
        s.append(f"For {{{{{k}_PATIENT}}}}'s {{{{{k}_SERVICE}}}}, the bill is {{{{{k}_BILL}}}}.")
        s.append(f"{{{{{k}_FIRST_PLAN}}}} pays first, and pays {{{{{k}_FIRST_PAYS}}}}.")
        s.append(f"{{{{{k}_SECOND_PLAN}}}} pays second, and pays {{{{{k}_SECOND_PAYS}}}}.")
        s.append(f"So {{{{{k}_PATIENT}}}} pays {{{{{k}_MEMBER_PAYS}}}}.")
    s.append("In total, your family pays {{HOUSEHOLD_PAYS}}.")
    if bf.has_saving:
        for k in bf.switched_keys:
            s.append(f"Indian rules let you choose which policy to claim first. If you claim {{{{{k}_PATIENT}}}}'s "
                     f"{{{{{k}_SERVICE}}}} from {{{{{k}_REC_FIRST_PLAN}}}} first, it works out better.")
        s.append("Then your family pays {{REC_HOUSEHOLD_PAYS}}. That saves you {{SAVING}}.")
    s.append("Here is what to do next.")
    for k in bf.preauth_keys:
        s.append(f"{{{{{k}_PATIENT}}}}'s {{{{{k}_SERVICE}}}} is on {{{{{k}_DATE}}}}. Ask {{{{{k}_PREAUTH_PLANS}}}} "
                 f"to approve it in advance, as early as you can, and before {{{{{k}_DATE}}}}.")
    for k in bf.receipt_keys:
        if k in bf.unpaid_keys:
            s.append(f"Please pay the {{{{{k}_SERVICE}}}} bill for {{{{{k}_PATIENT}}}} and keep the receipt. "
                     "The insurers need it to pay you back.")
        else:
            s.append(f"Keep the receipt for {{{{{k}_PATIENT}}}}'s {{{{{k}_SERVICE}}}}. "
                     "The insurers need it to pay you back.")
    for g in bf.nonclaim_groups:
        s.append(f"The {{{{{g}_ITEM}}}} is not covered by insurance. Plan to pay {{{{{g}_COST}}}} for it yourself.")
    for g in bf.carryover_groups:
        tail = " in {{CARRYOVER_YEAR}}" if "CARRYOVER_YEAR" in bf.facts else " next year"
        s.append(f"Good news: {{{{{g}_AMOUNT}}}} of deductible that {{{{{g}_NAME}}}} paid on {{{{{g}_PLAN}}}} "
                 f"this quarter also counts toward the deductible{tail}.")
    s.append("Take care, and call your insurer if you have any questions.")
    return " ".join(s)


_SYSTEM = """You write short spoken audio briefings for Indian patients about their health insurance.
Rules you must follow exactly:
- Warm, calm, plain language. Grade-6 reading level. Short sentences. About 200 to 230 words.
- Explain "primary" and "secondary" plan in one simple line, or avoid the words.
- Every number, amount, date, year, code, person name and plan name MUST be written as a {{PLACEHOLDER}} from the
  fact table. Never write digits, number words (two, thousand, lakh, percent, nothing, zero, half, free),
  month or day names, person names, insurer names or "Plan A"/"Plan B" yourself.
- Use every REQUIRED placeholder at least once. Use placeholders exactly as written, with double braces.
- Never put facts from two different groups in the same sentence.
- Do not add any fact, promise, percentage or advice that is not in the fact table or the next steps.
- Output only the spoken words, no headings, lists or markdown."""


def _prompt(bf: BriefingFacts, base: str, feedback: list[str]) -> str:
    rows = "\n".join(f"{{{{{f.name}}}}} | group {f.group} | {f.description} | e.g. \"{f.spoken}\""
                     for f in bf.facts.values())
    req = ", ".join("{{" + n + "}}" for n in sorted(bf.required))
    msg = (f"FACT TABLE (placeholder | group | meaning | example value, never write it):\n{rows}\n\n"
           f"REQUIRED: {req}\n\n"
           f"A correct but stiff draft with the right facts and next steps. Rewrite it to be warmer and clearer, "
           f"keeping every fact attached to the same person, plan and claim:\n{base}")
    if feedback:
        msg += "\n\nYour previous attempt was rejected for: " + "; ".join(feedback) + ". Fix these."
    return msg


def llm_script(bf: BriefingFacts, *, trace=None, max_retries: int = 2) -> tuple[str, int]:
    """Ask Claude for a warmer placeholder script; raises if no safe script after retries."""
    from .. import llm

    base = template_script(bf)
    feedback: list[str] = []
    for attempt in range(1, max_retries + 2):
        out = llm.parse(ScriptOut, _prompt(bf, base, feedback), system=_SYSTEM, trace=trace, node="briefing",
                        purpose=f"briefing script attempt {attempt}", effort="low", max_tokens=4000)
        script = normalise(out.script.strip())
        feedback = guard(script, bf)
        words = len(script.split())
        if not 150 <= words <= 240:
            feedback.append(f"script has {words} words; aim for 200 to 230")
        if not feedback:
            return script, attempt
        if trace:
            trace.emit("briefing", "validation_fail", f"script attempt {attempt} rejected", problems=feedback)
    raise ValueError("LLM script failed the guard: " + "; ".join(feedback))


def check_translation(source: str, translated: str, bf: BriefingFacts) -> list[str]:
    problems = []
    if Counter(placeholders(source)) != Counter(placeholders(translated)):
        problems.append("placeholders changed in translation")
    problems += guard(translated, bf, check_words=False, required=False)
    hindi = hindi_number_words(PLACEHOLDER.sub(" ", translated))
    if hindi:
        problems.append(f"Hindi number, month or day words outside placeholders: {hindi}")
    return problems


def hindi_number_words(text: str) -> list[str]:
    # Token match, not \b: Devanagari vowel signs are not \w, so \b would split words like विचार.
    found = []
    for raw in unicodedata.normalize("NFC", text).split():
        tok = raw.strip(_TOKEN_STRIP)
        if tok in _HINDI_NUMBER_WORDS or tok.startswith(_HINDI_MAGNITUDES):
            found.append(tok)
    return sorted(set(found))


_TRANSLATE_SYSTEM = ("Translate the user's English text into simple, warm spoken Hindi (Devanagari). "
                     "Keep every {{...}} token exactly as written, unchanged and untranslated, the same number of "
                     "times. Do not write any digits. Output only the translation.")


def translation_system(bf: BriefingFacts | None = None) -> str:
    if not bf or not bf.person_placeholders:
        return _TRANSLATE_SYSTEM
    people = "; ".join(f"{{{{{k}}}}} is {v}" for k, v in bf.person_placeholders.items())
    return (f"{_TRANSLATE_SYSTEM} Use correct Hindi gender agreement for verbs and pronouns: {people}. "
            "Never spell out numbers in Hindi words.")


def translate_with_claude(text: str, bf: BriefingFacts | None = None, *, trace=None) -> str:
    from .. import llm

    out = llm.parse(ScriptOut, text, system=translation_system(bf), trace=trace, node="briefing",
                    purpose="translate briefing to hi-IN", effort="low", max_tokens=4000)
    return normalise(out.script.strip())
