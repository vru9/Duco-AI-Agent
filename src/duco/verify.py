"""Claim verifier: every amount, code, date, percentage, name and member id in a text must be a run fact."""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from pydantic import BaseModel, Field

from .contracts import UnsupportedClaim, VerificationReport


class FactSet(BaseModel):
    amounts_paise: set[int] = Field(default_factory=set)
    codes: set[str] = Field(default_factory=set)
    dates: set[date] = Field(default_factory=set)
    percents: set[int] = Field(default_factory=set)
    names: set[str] = Field(default_factory=set)
    other: set[str] = Field(default_factory=set)

    def add_amount(self, paise: Any) -> None:
        if isinstance(paise, bool):
            return
        if isinstance(paise, int):
            self.amounts_paise.add(paise)

    def add_rupees(self, inr: Any) -> None:
        if isinstance(inr, bool):
            return
        if isinstance(inr, (int, float)):
            self.amounts_paise.add(int(round(inr * 100)))

    def add_code(self, code: str | None) -> None:
        if code:
            self.codes.add(_norm_code(code))

    def add_name(self, name: str | None) -> None:
        if name:
            self.names.add(_norm_name(name))

    def supports_code(self, code: str) -> bool:
        c = _norm_code(code)
        if c in self.codes:
            return True
        if _ICD_RE.fullmatch(c):
            return any(f.startswith(c) for f in self.codes)
        return False

    @classmethod
    def from_context(cls, ctx) -> "FactSet":
        fs = cls()
        household = getattr(ctx, "household", None)
        plans = getattr(ctx, "plans", None) or {}
        documents = getattr(ctx, "documents", None) or []
        claims = getattr(ctx, "claims", None) or []
        cob = getattr(ctx, "cob", None)
        reqs = getattr(ctx, "preauth_requirements", None) or []

        if household is not None:
            for p in household.people:
                fs.add_name(p.name)
                for part in p.name.split():
                    fs.add_name(part)
                if p.dob:
                    fs.dates.add(p.dob)
            for c in household.coverages:
                fs.add_name(c.insurer)
                fs.add_name(_plan_label(c.plan_id))
                fs.other.add(_norm_id(c.member_id))
            for a in household.accumulators:
                _add_accumulator(fs, a)

        for pid, plan in (plans.items() if isinstance(plans, dict) else []):
            p = plan if isinstance(plan, dict) else plan.model_dump()
            fs.add_name(p.get("insurer"))
            fs.add_name(p.get("name"))
            fs.add_name(_plan_label(p.get("plan_id") or pid))
            pct = (p.get("coinsurance") or {}).get("insurer_pct")
            if isinstance(pct, int):
                fs.percents.update({pct, 100 - pct})
            fs.add_rupees((p.get("deductible") or {}).get("individual_inr"))
            fs.add_rupees((p.get("oop_max") or {}).get("individual_inr"))
            fs.add_rupees((p.get("sum_insured") or {}).get("amount_inr"))
            fs.add_rupees((p.get("outpatient_physiotherapy") or {}).get("annual_benefit_limit_inr"))

        for cl in claims:
            fs.add_amount(cl.billed_total_paise)
            fs.dates.update({cl.service_start, cl.service_end})
            fs.add_name(cl.provider)
            for ln in cl.lines:
                fs.add_amount(ln.billed_paise)
                fs.add_code(ln.cpt)
                fs.dates.update(ln.dates_of_service)
            for dx in cl.diagnoses:
                fs.add_code(dx.code)
        for r in reqs:
            fs.add_code(r.cpt)
            fs.add_name(r.insurer)

        if cob is not None:
            _add_cob(fs, cob)

        for doc in documents:
            for key, ev in (doc.fields or {}).items():
                v = ev.value
                if isinstance(v, str):
                    fs.dates.update(d for d, _ in _scan_dates(v)[0] if d is not None)
                    if key.endswith(("_name", "surgeon", "provider", "hospital", "facility")):
                        fs.add_name(v)
                elif isinstance(v, int) and key.endswith("_paise"):
                    fs.add_amount(v)
            for li in doc.line_items:
                fs.add_amount(li.amount_final_paise)
                fs.add_amount(li.rate_paise)
                fs.add_code(li.code_on_document)
            for f in doc.findings:
                fs.dates.update(d for d, _ in _scan_dates(f.text)[0] if d is not None)
        return fs


def _plan_label(plan_id: str | None) -> str | None:
    if not plan_id:
        return None
    m = re.fullmatch(r"plan_([a-z])", str(plan_id))
    return f"Plan {m.group(1).upper()}" if m else str(plan_id)


def _add_accumulator(fs: FactSet, a) -> None:
    for k, v in a.model_dump().items():
        if k.endswith("_paise"):
            fs.add_amount(v)


def _add_plan_adj(fs: FactSet, adj) -> None:
    for v in (adj.eligible_paise, adj.deductible_applied_paise, adj.deductible_credit_paise,
              adj.coinsurance_member_paise, adj.limit_reductions_paise, adj.normal_liability_paise,
              adj.paid_paise):
        fs.add_amount(v)
    fs.add_amount(adj.eligible_paise - adj.deductible_applied_paise)
    fs.add_amount(adj.deductible_applied_paise + adj.coinsurance_member_paise)
    fs.add_name(adj.insurer)
    fs.add_name(_plan_label(adj.plan_id))
    for ln in adj.lines:
        fs.add_amount(ln.billed_paise)
        fs.add_amount(ln.eligible_paise)
        fs.add_amount(ln.not_covered_paise)
    for st in adj.steps:
        fs.add_amount(st.result_paise)
        for v in st.inputs.values():
            if isinstance(v, int) and not isinstance(v, bool):
                fs.add_amount(v)


def _add_cob(fs: FactSet, cob) -> None:
    fs.add_amount(cob.household_oop_paise)
    per_plan: dict[str, int] = {}
    for c in cob.claims:
        fs.add_amount(c.billed_paise)
        fs.add_amount(c.member_responsibility_paise)
        for v in c.member_breakdown.values():
            fs.add_amount(v)
        for adj in (c.primary, c.secondary):
            _add_plan_adj(fs, adj)
            per_plan[adj.plan_id] = per_plan.get(adj.plan_id, 0) + adj.paid_paise
        fs.add_amount(c.billed_paise - c.primary.paid_paise)
        fs.add_amount(c.primary.paid_paise + c.secondary.paid_paise)
    for v in per_plan.values():
        fs.add_amount(v)
    if per_plan:
        fs.add_amount(sum(per_plan.values()))
    baseline = next((s.household_oop_paise for s in cob.scenarios if s.label.startswith("S1")), None)
    for s in cob.scenarios:
        fs.add_amount(s.household_oop_paise)
        if baseline is not None and baseline > s.household_oop_paise:
            fs.add_amount(baseline - s.household_oop_paise)
        for v in s.floater_remaining_paise.values():
            fs.add_amount(v)
    for a in cob.accumulators_after:
        _add_accumulator(fs, a)
    for co in cob.carryover:
        fs.add_amount(co.amount_paise)
    for item in cob.non_claimable_costs:
        for k, v in item.items():
            if isinstance(v, int) and not isinstance(v, bool) and ("paise" in k or k in {"amount", "approx"}):
                fs.add_amount(v)
            elif isinstance(v, str) and k in {"item", "label", "description", "name"}:
                fs.other.add(v.lower())


_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _norm_code(code: str) -> str:
    return code.strip().upper()


def _norm_name(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip()).lower()


def _norm_id(s: str) -> str:
    return re.sub(r"[\s/]+", "-", s.strip().upper())


def _normalise_text(text: str) -> str:
    return (text.translate(_DEVANAGARI_DIGITS)
            .replace(" ", " ").replace(" ", " ").replace(" ", " ")
            .replace("‑", "-").replace("–", "-").replace("—", "-"))


def _mask(text: str, spans: Iterable[tuple[int, int]]) -> str:
    chars = list(text)
    for s, e in spans:
        for i in range(s, e):
            chars[i] = " "
    return "".join(chars)


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DATE_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"), "ymd"),
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?[\s\-/.]*" + _MON + r"\.?[\s\-/.,]*(\d{4})\b", re.I), "dMy"),
    (re.compile(r"\b" + _MON + r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", re.I), "Mdy"),
    (re.compile(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})\b"), "dmy"),
]


def _scan_dates(text: str) -> tuple[list[tuple[date | None, str]], list[tuple[int, int]]]:
    found: list[tuple[date | None, str]] = []
    spans: list[tuple[int, int]] = []
    work = text
    for rx, kind in _DATE_PATTERNS:
        for m in rx.finditer(work):
            g = m.groups()
            try:
                if kind == "ymd":
                    d = date(int(g[0]), int(g[1]), int(g[2]))
                elif kind == "dMy":
                    d = date(int(g[2]), _MONTHS[g[1][:3].lower()], int(g[0]))
                elif kind == "Mdy":
                    d = date(int(g[2]), _MONTHS[g[0][:3].lower()], int(g[1]))
                else:
                    d = date(int(g[2]), int(g[1]), int(g[0]))
            except (ValueError, KeyError):
                d = None
            found.append((d, m.group(0)))
            spans.append(m.span())
        work = _mask(work, spans)
    return found, spans


_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
    "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    "ek": 1, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "chhe": 6, "saat": 7, "aath": 8,
    "nau": 9, "das": 10, "bees": 20, "tees": 30, "chaalis": 40, "pachaas": 50, "pachas": 50, "sattar": 70,
    "assi": 80, "nabbe": 90,
    "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5, "पाँच": 5, "छह": 6, "सात": 7, "आठ": 8, "नौ": 9,
    "दस": 10, "बीस": 20, "तीस": 30, "चालीस": 40, "पचास": 50, "साठ": 60, "सत्तर": 70, "अस्सी": 80, "नब्बे": 90,
}
_SCALES = {
    "hundred": 100, "thousand": 1000, "hazaar": 1000, "hazar": 1000, "hajar": 1000,
    "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000, "laakh": 100_000,
    "crore": 10_000_000, "crores": 10_000_000,
    "सौ": 100, "हज़ार": 1000, "हजार": 1000, "लाख": 100_000, "करोड़": 10_000_000, "करोड": 10_000_000,
}
_BIG = "|".join(sorted((re.escape(k) for k, v in _SCALES.items() if v >= 1000), key=len, reverse=True))
_WORD_ALT = "|".join(sorted(map(re.escape, list(_UNITS) + list(_SCALES)), key=len, reverse=True))
_END = r"(?![\wऀ-ॿ])"
_NUM_SCALE = rf"\d+(?:\.\d+)?\s*(?:{_BIG}){_END}"
_CUR_PREFIX = r"(?:₹|\bRs\.?|\bINR\b|\bRupees?\b)"
_CUR_TAIL = r"(?:\s*(?:rupees|rupaye|रुपये|only)\b)?"
_DIGIT_SEQ_RE = re.compile(
    rf"(?:{_CUR_PREFIX}\s*)?(?<![\w.,])({_NUM_SCALE}(?:\s+(?:and\s+)?\d+(?:\s*(?:{_BIG}|hundred){_END})?)*){_CUR_TAIL}",
    re.I)
_WORD_SEQ_RE = re.compile(
    rf"(?:{_CUR_PREFIX}\s*)?(?<![\wऀ-ॿ])((?:{_WORD_ALT}){_END}(?:[\s\-]+(?:and[\s\-]+)?(?:{_WORD_ALT}){_END})*){_CUR_TAIL}",
    re.I)
# A Devanagari word we cannot read in front of a scale word is still an amount claim (unverifiable).
_UNKNOWN_HINDI_RE = re.compile(rf"[ऀ-ॿ]+\s+(?:{_BIG}){_END}")
_CUR_NUM_RE = re.compile(rf"{_CUR_PREFIX}\s*(\d[\d,]*(?:\.\d{{1,2}})?)(?:\s*/-)?", re.I)
_SUFFIX_NUM_RE = re.compile(r"(?<![\w.,])(\d[\d,]*(?:\.\d{1,2})?)\s*(?:/-|rupees\b|\bINR\b)", re.I)
_GROUPED_RE = re.compile(r"(?<![\w.,/\-])(\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?)(?![\w,/])")


def _scale_of(token: str) -> int | None:
    return _SCALES.get(token.lower(), _SCALES.get(token))


def _words_to_rupees(seq: str) -> Decimal | None:
    tokens = [t for t in re.split(r"[\s\-]+", seq.strip()) if t and t.lower() != "and"]
    if not tokens or _scale_of(tokens[0]) is not None:
        return None
    total = Decimal(0)
    current = Decimal(0)
    seen_big = False
    for t in tokens:
        lt = t.lower()
        scale = _scale_of(t)
        if re.fullmatch(r"\d+(?:\.\d+)?", t):
            current += Decimal(t)
        elif lt in _UNITS or t in _UNITS:
            current += _UNITS.get(lt, _UNITS.get(t, 0))
        elif scale == 100:
            current = (current or 1) * 100
        elif scale:
            total += (current or 1) * scale
            current = Decimal(0)
            seen_big = True
        else:
            return None
    return total + current if seen_big else None


def _to_paise(rupees_str: str) -> int | None:
    try:
        return int((Decimal(rupees_str.replace(",", "")) * 100).to_integral_value())
    except InvalidOperation:
        return None


def _scan_money(text: str) -> tuple[list[tuple[int | None, str]], list[tuple[int, int]]]:
    found: list[tuple[int | None, str]] = []
    spans: list[tuple[int, int]] = []
    work = text
    for rx in (_DIGIT_SEQ_RE, _WORD_SEQ_RE):
        new: list[tuple[int, int]] = []
        for m in rx.finditer(work):
            val = _words_to_rupees(m.group(1))
            if val is None:
                continue
            found.append((int((val * 100).to_integral_value()), m.group(0).strip()))
            new.append(m.span())
        spans += new
        work = _mask(work, new)
    new = []
    for m in _UNKNOWN_HINDI_RE.finditer(work):
        found.append((None, m.group(0)))
        new.append(m.span())
    spans += new
    work = _mask(work, new)
    for rx in (_CUR_NUM_RE, _SUFFIX_NUM_RE, _GROUPED_RE):
        new = []
        for m in rx.finditer(work):
            found.append((_to_paise(m.group(1)), m.group(0).strip()))
            new.append(m.span())
        spans += new
        work = _mask(work, new)
    return found, spans


_ICD_RE = re.compile(r"[A-TV-Z]\d{2}(?:\.[0-9A-Z]{1,4})?")
_ICD_SCAN = re.compile(r"(?<![\w.\-/])([A-TV-Z]\d{2}(?:\.[0-9A-Z]{1,4})?)(?![\w\-/]|\.\w)")
_CPT_SCAN = re.compile(r"(?<![\w/#.,\-])(\d{5})(?![\d/%]|[.,]\d|-\d)")
_PCT_SCAN = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d+)?)\s*(?:%|percent\b|per\s+cent\b|प्रतिशत)", re.I)
_INSURER_SCAN = re.compile(r"\bInsurer\s?(\d+)\b")
_PLAN_SCAN = re.compile(r"\bPlan\s+([A-Z])\b")
_MEMBER_ID_SCAN = re.compile(r"\b[A-Z0-9]{2,}-[A-Z]{2,}-\d{4,}(?:\s*[-/]\s*\d{1,3})\b")


def _snippet(text: str, span: tuple[int, int], pad: int = 40) -> str:
    s, e = span
    return re.sub(r"\s+", " ", text[max(0, s - pad): min(len(text), e + pad)]).strip()


def extract_claims(text: str) -> list[tuple[str, str, Any, tuple[int, int]]]:
    """Return ``(kind, raw, normalised_value, span)`` for every checkable claim in ``text``."""
    t = _normalise_text(text)
    out: list[tuple[str, str, Any, tuple[int, int]]] = []

    mid_spans = []
    for m in _MEMBER_ID_SCAN.finditer(t):
        out.append(("other", m.group(0), _norm_id(re.sub(r"\s+", "", m.group(0))), m.span()))
        mid_spans.append(m.span())
    work = _mask(t, mid_spans)

    dates, dspans = _scan_dates(work)
    for (d, raw), sp in zip(dates, dspans):
        out.append(("date", raw, d, sp))
    work = _mask(work, dspans)

    pspans = []
    for m in _PCT_SCAN.finditer(work):
        out.append(("percent", m.group(0), m.group(1), m.span()))
        pspans.append(m.span())
    work = _mask(work, pspans)

    money, mspans = _scan_money(work)
    for (paise, raw), sp in zip(money, mspans):
        out.append(("amount", raw, paise, sp))
    work = _mask(work, mspans)

    for m in _ICD_SCAN.finditer(work):
        out.append(("code", m.group(1), m.group(1), m.span(1)))
    for m in _CPT_SCAN.finditer(work):
        out.append(("code", m.group(1), m.group(1), m.span(1)))

    for m in _INSURER_SCAN.finditer(t):
        out.append(("name", m.group(0), f"insurer{m.group(1)}", m.span()))
    for m in _PLAN_SCAN.finditer(t):
        out.append(("name", m.group(0), f"plan {m.group(1).lower()}", m.span()))
    return out


def _supported(kind: str, value: Any, facts: FactSet) -> bool:
    if value is None:
        return False
    if kind == "amount":
        return value in facts.amounts_paise
    if kind == "date":
        return value in facts.dates
    if kind == "code":
        return facts.supports_code(value)
    if kind == "percent":
        try:
            d = Decimal(value)
        except InvalidOperation:
            return False
        return d == d.to_integral_value() and int(d) in facts.percents
    if kind == "name":
        return value in facts.names
    if kind == "other":
        return value in facts.other
    return False


def verify_text(text: str, facts: FactSet) -> VerificationReport:
    claims = extract_claims(text or "")
    unsupported: list[UnsupportedClaim] = []
    norm = _normalise_text(text or "")
    for kind, raw, value, span in claims:
        if not _supported(kind, value, facts):
            unsupported.append(UnsupportedClaim(text=_snippet(norm, span), kind=kind, value=raw))  # type: ignore[arg-type]
    return VerificationReport(passed=not unsupported, claims_checked=len(claims), unsupported=unsupported)


__all__ = ["FactSet", "verify_text", "extract_claims"]
