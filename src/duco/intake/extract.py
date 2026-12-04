"""Evidence-grounded multi-modal extraction with an OCR / text-layer cross-check and targeted re-reads."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import cv2
import yaml

from .. import llm
from ..config import get_settings
from ..contracts import ExtractedDocument, ExtractedLineItem, ExtractedValue, Finding, Issue, PageInfo
from ..money import parse_inr
from . import media
from .grounding import OcrCheck, clean_bbox, digits, ocr_check, quote_in_text
from .schemas import DOC_MODELS, KEYS, QueryOut, RereadOut

NODE = "intake"
DOC_TYPE = {"pt_invoice": "pt_invoice", "mri_report": "radiology_report",
            "surgeon_estimate": "surgical_estimate", "user_query": "user_query"}
ORDER = list(DOC_TYPE)
LIST_KEYS = {"dates_of_service", "cancelled_dates", "intents", "insurers_mentioned"}

SYSTEM = """You extract data from Indian health-insurance documents for a coordination-of-benefits engine.
Your output is cross-checked against OCR and the PDF text layer, so be literal.

Rules:
- quote: copy the SHORTEST verbatim span that contains the value, character for character (keep ₹, commas,
  '/-', abbreviations and the printed date format). Never paraphrase a quote.
- page: 1-indexed page number.
- bbox_hint: normalised [x0, y0, x1, y1] (0..1, origin top-left) around the quoted text on the FIRST image
  shown for that page (the original, not the enhanced copy). Use null for text-layer pages.
- Handwriting: read handwritten ink separately from print. Set handwritten=true for values read from
  handwriting, and list every handwritten annotation verbatim in handwritten_notes.
- Corrections: when a printed value is struck through and a handwritten value replaces it, the struck printed
  value is the *printed* value and the handwritten correction is the *final* value. Report both. Never
  recompute or sum anything yourself.
- Negation: 'No fracture', 'PCL intact', 'lateral meniscus normal', 'no loose body' are NEGATED findings:
  negated=true with the entity as text (e.g. 'fracture'). Only affirmed findings get negated=false.
- Codes: put a code in code_on_document only if it is printed on the document. Never infer CPT/ICD codes.
- Money: give amounts exactly as printed in rupees (e.g. '3,50,000.00', '24,000/-'), Indian digit grouping.
  Do NOT convert to paise even when the key ends in _paise.
- Dates: value in ISO YYYY-MM-DD (dd/mm without a year takes the document's year); quote keeps the printed form.
- Omit a field that is not on the document. Never guess. confidence is 0..1.
"""

GUIDE = {
    "pt_invoice": """Document: physiotherapy invoice, a scanned image (first image original, second enhanced).
Field keys:
patient_name; invoice_number; invoice_date; provider_name (clinic); treating_therapist; referring_physician;
insurer_written (insurer / plan as written); member_id_written; payment_status: 'unpaid' or 'paid' (from stamps,
amount received, balance due); total_printed_paise: the printed total / balance before correction (even if
struck through); total_final_paise: the valid total after the handwritten correction (circled / initialled), or the
printed total if uncorrected; amount_received_paise; period_start; period_end; dates_of_service: comma-separated
ISO dates actually charged (evaluation date plus therapy sessions, excluding struck-through or cancelled dates);
cancelled_dates: comma-separated ISO dates struck out / not charged; chief_complaint (printed);
diagnosis_text (diagnosis for the claim; prefer a handwritten 'Dx for claim').
line_items: one per printed service row: description (the bold line), units_printed (sessions as printed),
units_final (after handwritten correction, else same), rate, amount_printed, amount_final, corrected_by_hand.
quote = the description text; bbox_hint around the whole row.
handwritten_notes: every handwritten annotation, each as its own note.""",
    "mri_report": """Document: MRI radiology report PDF (text-layer pages arrive with their text; image-only pages
as images).
Field keys: patient_name; dob; uhid; accession; study_date; report_date; modality (e.g. 'MRI 3.0T'); body_part
(e.g. 'knee'); laterality ('right'/'left'/'bilateral'); contrast ('true' or 'false'); referring_physician;
radiologist; date_of_injury; mechanism; impression (concise verbatim impression); referral_date (date on a
handwritten referral slip).
findings: one per structure from FINDINGS / IMPRESSION, category 'imaging'; include every explicitly
normal / absent structure as a negated finding. Handwritten referral exam
signs (Lachman, anterior drawer, pivot shift, McMurray, joint-line tenderness, effusion, ROM) are category
'exam_sign' with text like 'Lachman positive, grade 2'; history items (mechanism, giving way, 'pop', prior X-ray)
are category 'history'. Keep finding text short; set laterality.
handwritten_notes: handwritten text on a referral page, verbatim.""",
    "surgeon_estimate": """Document: pre-operative surgical cost estimate, a phone photo (first image original,
second flattened and enhanced).
Field keys: patient_name; hospital; surgeon; estimate_number; estimate_date; proposed_doa; proposed_dos;
expected_los_days (integer days); room_category; anaesthesia; diagnosis_text; procedure_text; graft (handwritten
graft note); total_paise (printed total estimated cost); validity_days (integer, from the notes).
line_items: one per procedure row: description (bold line), code_on_document (CPT printed in the row),
laterality, amount_final (as printed), units_final 1. quote = the row's description; bbox_hint around the row.
handwritten_notes: every handwritten annotation verbatim. A handwritten extra-cost remark (e.g. a brace amount)
is a NOTE only: never a line item and never part of the total.""",
}

QUERY_SYSTEM = """You read a household member's voice-to-text request to a health-insurance coordination-of-benefits
assistant. Household members: {people}. Return the speaker's name only if it is stated or unambiguous from the
household (otherwise null), whether the speaker is the person having surgery, verbatim quotes, the intents from the
allowed labels (the speaker's knee surgery and Priya's physiotherapy bills are separate COB questions) and every
insurer / plan mentioned as written (e.g. 'Insurer1 (Plan A)')."""

REREAD_SYSTEM = """You are re-reading one cropped, 2x-upscaled region of a medical / billing document to settle a
disagreement between two readers. Answer only about what is visible in the crop. value: the value exactly as written
(for money keep the printed form). If a printed value is struck through and a handwritten value replaces it, follow
the question's wording about which one to report. legible=false if you cannot read it."""


@dataclass
class Ctx:
    path: Path
    doc_id: str
    ledger: object
    trace: object
    routes: dict[int, media.PageRoute] = field(default_factory=dict)
    ocr: dict[int, list[media.OcrToken]] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)

    @property
    def vision(self) -> str:
        return f"vision:{get_settings().model}"

    def method(self, m: str) -> None:
        if m not in self.methods:
            self.methods.append(m)

    def issue(self, severity: str, code: str, message: str, **kw) -> Issue:
        iss = Issue(id=f"{self.doc_id}-{len(self.issues) + 1:02d}", severity=severity, code=code, message=message, **kw)
        self.issues.append(iss)
        return iss


def classify(path: Path, media_type: str, sample: str) -> str:
    if media_type == "text/plain":
        return "user_query"
    s = f"{sample} {path.name}".lower()
    if "estimate of charges" in s or "pre-operative" in s or "estimate" in path.name.lower():
        return "surgeon_estimate"
    if "radiolog" in s or "mri of" in s or "mri" in path.name.lower() or "accession" in s:
        return "mri_report"
    if "invoice" in s or "physiotherapy" in s or "bill of supply" in s:
        return "pt_invoice"
    return "unknown"


def _ev(ctx: Ctx, page, quote, bbox, conf, method, **detail) -> str:
    return ctx.ledger.add(kind="document", source=ctx.path.name, page=page, quote=quote, bbox=clean_bbox(bbox),
                          method=method, confidence=round(float(conf), 3) if conf is not None else None,
                          detail=detail)


def _ground(ctx: Ctx, page: int, quote: str, bbox, label: str) -> tuple[str, list[str], OcrCheck | None]:
    r = ctx.routes.get(page)
    if r is None or not quote:
        return "single_source", [], None
    if r.kind == "text":
        if quote_in_text(quote, r.text):
            return "verified", [_ev(ctx, page, quote, None, 1.0, "pdf-text", check="quote_substring", target=label)], None
        ctx.trace.emit(NODE, "validation_fail", f"{ctx.path.name} p{page} {label}: quote not in text layer",
                       quote=quote[:160])
        return "single_source", [], None
    chk = ocr_check(quote, ctx.ocr.get(page, []), clean_bbox(bbox))
    if chk.status == "match":
        t = chk.token
        eid = _ev(ctx, page, t.text if t else quote, t.bbox if t else None, t.conf if t else 0.8, "ocr:rapidocr",
                  check="ocr_digits" if chk.expected else "ocr_text", target=label, agrees=True)
        return "verified", [eid], chk
    if chk.status == "conflict":
        t = chk.token
        eid = _ev(ctx, page, t.text, t.bbox, t.conf, "ocr:rapidocr", check="ocr_digits", target=label, agrees=False,
                  expected=chk.expected, observed=chk.observed)
        ctx.trace.emit(NODE, "validation_fail",
                       f"{ctx.path.name} p{page} {label}: vision read {chk.expected}, OCR read {chk.observed}",
                       expected=chk.expected, observed=chk.observed)
        return "conflict", [eid], chk
    return "single_source", [], chk


def _resolve(ctx: Ctx, label: str, question: str, page: int, bbox, chk: OcrCheck) -> tuple[str, str | None, list[str]]:
    eids: list[str] = []
    attempts = get_settings().max_reextract_attempts
    for attempt in range(1, attempts + 1):
        ctx.trace.emit(NODE, "reextract", f"re-read {label} on p{page} (attempt {attempt}/{attempts})",
                       file=ctx.path.name, page=page, bbox=list(clean_bbox(bbox) or []))
        try:
            rv = reread_region(ctx.path, page=page, question=question, bbox=bbox, ledger=ctx.ledger, trace=ctx.trace)
        except Exception as e:  # noqa: BLE001
            ctx.trace.emit(NODE, "error", f"re-read failed: {type(e).__name__}")
            break
        eids += rv.evidence_ids
        rd = digits(rv.value)
        if chk.expected and chk.expected in rd and chk.observed not in rd:
            ctx.trace.emit(NODE, "decision", f"{label}: focused re-read confirms vision value {chk.expected}; "
                           f"OCR token '{chk.observed}' treated as misread", attempt=attempt)
            return "verified", None, eids
        if chk.observed and chk.observed in rd and chk.expected not in rd:
            ctx.trace.emit(NODE, "decision", f"{label}: focused re-read agrees with OCR {chk.observed}; "
                           f"replacing first vision read {chk.expected}", attempt=attempt)
            return "verified", rv.value, eids
    ctx.trace.emit(NODE, "decision", f"{label}: unresolved after re-reads; asking the user",
                   expected=chk.expected, observed=chk.observed)
    ctx.issue("warning", "OCR_VISION_MISMATCH",
              f"{ctx.path.name} page {page}: {label} read as {chk.expected} by vision and {chk.observed} by OCR",
              evidence_ids=eids, needs_user=True,
              question=f"On {ctx.path.name} page {page}, is the {label.replace('_', ' ')} "
                       f"'{chk.expected}' or '{chk.observed}'? Please check the original document.")
    return "needs_confirmation", None, eids


_TRUE = {"true", "yes", "y", "with contrast", "contrast", "post-contrast"}


def _convert(key: str, value: str | None, quote: str):
    if key.endswith("_paise"):
        src = value if value and re.search(r"\d", value) else quote
        return parse_inr(src) if src else None
    if value is None:
        return None
    if key == "contrast":
        v = value.strip().lower()
        return v in _TRUE
    if key in ("expected_los_days", "validity_days"):
        m = re.search(r"\d+", value)
        return int(m.group()) if m else None
    if key == "payment_status":
        return "paid" if value.strip().lower() == "paid" else "unpaid"
    if key == "patient_name":
        name = re.sub(r"^(mr|mrs|ms|miss|master)\.?\s+", "", value.strip(), flags=re.I)
        return name.title() if name.isupper() else name
    return value.strip()


def _merge_fields(outputs: list) -> dict:
    merged: dict = {}
    for out in outputs:
        for f in out.fields:
            if f.key in merged:
                prev = merged[f.key]
                if f.key in LIST_KEYS and f.value:
                    vals = [v.strip() for v in f"{prev.value or ''},{f.value}".split(",") if v.strip()]
                    prev.value = ",".join(dict.fromkeys(vals))
                elif prev.value is None and f.value is not None:
                    merged[f.key] = f
                continue
            merged[f.key] = f.model_copy()
    return merged


def _category(ctx: Ctx, fo) -> str:
    if ctx.doc_id != "mri_report":
        return fo.category
    r = ctx.routes.get(fo.page)
    if r is not None and r.kind == "image":
        return "exam_sign" if fo.category == "exam_sign" else "history"
    return fo.category if fo.category in ("history", "exam_sign") else "imaging"


def _label(key: str) -> str:
    return key.removesuffix("_paise").replace("_", " ")


def _build(ctx: Ctx, outputs: list) -> tuple[dict, list, list, list]:
    fields: dict[str, ExtractedValue] = {}
    for key, f in _merge_fields(outputs).items():
        eids = [_ev(ctx, f.page, f.quote, f.bbox_hint, f.confidence, ctx.vision, field=key, handwritten=f.handwritten)]
        status, more, chk = _ground(ctx, f.page, f.quote, f.bbox_hint, key)
        eids += more
        raw = f.value
        conf = f.confidence
        if status == "conflict":
            q = (f"What is the {_label(key)} written in this region? Report it exactly as written."
                 + (" If a printed value is struck through, report the struck printed value." if "printed" in key else "")
                 + (" If a printed value is struck through, report the handwritten replacement." if "final" in key else ""))
            status, new, e3 = _resolve(ctx, key, q, f.page, f.bbox_hint, chk)
            eids += e3
            if new:
                raw = new
            if status == "needs_confirmation":
                conf = min(conf, 0.5)
        fields[key] = ExtractedValue(value=_convert(key, raw, f.quote), evidence_ids=eids, confidence=conf,
                                     status=status)
    for key in KEYS.get(ctx.doc_id, ()):
        fields.setdefault(key, ExtractedValue(value=None, confidence=0.0, status="needs_confirmation"))

    lines: list[ExtractedLineItem] = []
    for out in outputs:
        for lo in out.line_items:
            eids = [_ev(ctx, lo.page, lo.quote, lo.bbox_hint, lo.confidence, ctx.vision, line=lo.description)]
            conf = lo.confidence
            final_text, code = lo.amount_final, lo.code_on_document
            for part, txt in (("amount_final", lo.amount_final), ("code_on_document", lo.code_on_document),
                              ("amount_printed", lo.amount_printed)):
                if not txt:
                    continue
                label = f"{lo.description[:40]} / {part}"
                status, more, chk = _ground(ctx, lo.page, txt, lo.bbox_hint, label)
                eids += more
                if status == "conflict":
                    q = (f"In the row '{lo.description}', what is the {part.replace('_', ' ')}? Report it exactly as "
                         "written" + (" (the handwritten replacement if the printed one is struck through)."
                                      if part == "amount_final" else "."))
                    status, new, e3 = _resolve(ctx, label, q, lo.page, lo.bbox_hint, chk)
                    eids += e3
                    if new and part == "amount_final":
                        final_text = new
                    if new and part == "code_on_document":
                        code = digits(new) or code
                    if status == "needs_confirmation":
                        conf = min(conf, 0.5)
                elif part == "code_on_document" and status == "single_source":
                    conf = min(conf, 0.7)
            printed = parse_inr(lo.amount_printed) if lo.amount_printed else None
            final = parse_inr(final_text) if final_text else None
            lines.append(ExtractedLineItem(
                description=lo.description, code_on_document=code, units_printed=lo.units_printed,
                units_final=lo.units_final or lo.units_printed or 1,
                rate_paise=parse_inr(lo.rate) if lo.rate else None, amount_printed_paise=printed,
                amount_final_paise=final if final is not None else (printed or 0),
                corrected_by_hand=lo.corrected_by_hand, laterality=lo.laterality, evidence_ids=eids, confidence=conf))

    findings: list[Finding] = []
    notes: list[ExtractedValue] = []
    for out in outputs:
        for fo in out.findings:
            eids = [_ev(ctx, fo.page, fo.quote, fo.bbox_hint, fo.confidence, ctx.vision, finding=fo.text,
                        negated=fo.negated)]
            eids += _ground(ctx, fo.page, fo.quote, fo.bbox_hint, f"finding {fo.text[:30]}")[1]
            findings.append(Finding(text=fo.text, negated=fo.negated, laterality=fo.laterality,
                                    category=_category(ctx, fo), evidence_ids=eids))
        for no in out.handwritten_notes:
            eids = [_ev(ctx, no.page, no.quote, no.bbox_hint, no.confidence, ctx.vision, handwritten=True)]
            status, more, _ = _ground(ctx, no.page, no.quote, no.bbox_hint, "handwritten note")
            notes.append(ExtractedValue(value=no.text, evidence_ids=eids + more, confidence=no.confidence,
                                        status="verified" if status == "verified" else "single_source"))
    return fields, lines, findings, notes


def _content_for(ctx: Ctx, group: list[media.PageRoute], pre: dict, total_pages: int) -> list[dict]:
    blocks: list[dict] = []
    if group[0].kind == "text":
        nums = [r.page for r in group]
        blocks.append(llm.pdf_block(ctx.path))
        txt = "\n\n".join(f"=== Page {r.page} text layer ===\n{r.text}" for r in group)
        blocks.append({"type": "text", "text": f"The PDF has {total_pages} pages. Extract ONLY from pages {nums} "
                       f"(text layer below); other pages are handled separately.\n\n{txt}"})
        return blocks
    r = group[0]
    blocks.append({"type": "text", "text": f"Page {r.page} of {total_pages}. Image 1: original. "
                   "Image 2: the same page flattened / deskewed and contrast-enhanced."})
    blocks.append(llm.image_block(ctx.path, data=media.encode_jpeg(r.image), media_type="image/jpeg"))
    blocks.append(llm.image_block(ctx.path, data=media.encode_jpeg(pre[r.page]), media_type="image/jpeg"))
    if total_pages > 1:
        blocks.append({"type": "text", "text": f"Extract ONLY from page {r.page}; set page={r.page}. Fields that are "
                       "not on this page must be omitted."})
    return blocks


def _extract_visual(path: Path, media_type: str, ledger, trace) -> ExtractedDocument:
    ctx = Ctx(path=path, doc_id="unknown", ledger=ledger, trace=trace)
    ctx.method(f"magic:{media_type}")
    routes = media.route(path, media_type)
    ctx.routes = {r.page: r for r in routes}
    pre: dict = {}
    for r in routes:
        if r.kind == "text":
            ctx.method("pdf-text")
            continue
        ctx.ocr[r.page] = media.ocr(r.image)
        trace.emit(NODE, "tool_call", f"rapidocr {path.name} p{r.page}: {len(ctx.ocr[r.page])} tokens", page=r.page)
        pre[r.page], steps = media.preprocess(r.image)
        trace.emit(NODE, "tool_call", f"preprocess {path.name} p{r.page}: {', '.join(steps)}", page=r.page)
        for s in steps:
            ctx.method(s.split("(")[0])
        ctx.method("ocr:rapidocr")
    sample = " ".join(r.text for r in routes) + " " + " ".join(t.text for ts in ctx.ocr.values() for t in ts)
    ctx.doc_id = classify(path, media_type, sample)
    pages = [PageInfo(page=r.page, kind=r.kind, chars=r.chars) for r in routes]
    doc = ExtractedDocument(doc_id=ctx.doc_id if ctx.doc_id != "unknown" else path.stem, file=path.name,
                            doc_type=DOC_TYPE.get(ctx.doc_id, "unknown"), media_type=media_type, pages=pages)
    if ctx.doc_id not in DOC_MODELS:
        ctx.issue("warning", "UNKNOWN_DOCUMENT", f"Could not classify {path.name}")
        doc.issues, doc.methods_used = ctx.issues, ctx.methods
        return doc

    text_pages = [r for r in routes if r.kind == "text"]
    groups = ([text_pages] if text_pages else []) + [[r] for r in routes if r.kind == "image"]
    model = DOC_MODELS[ctx.doc_id]
    system = SYSTEM + "\n" + GUIDE[ctx.doc_id]

    def run(group):
        return llm.parse(model, _content_for(ctx, group, pre, len(routes)), system=system, trace=trace, node=NODE,
                         purpose=f"extract {ctx.doc_id} pages {[r.page for r in group]}", effort="medium",
                         max_tokens=16000)

    try:
        with ThreadPoolExecutor(max_workers=len(groups)) as ex:
            outputs = list(ex.map(run, groups))
    except Exception as e:  # noqa: BLE001
        _degrade(ctx, doc, f"{type(e).__name__}: {str(e)[:200]}")
        return doc
    ctx.method(ctx.vision)
    doc.fields, doc.line_items, doc.findings, doc.handwritten_notes = _build(ctx, outputs)
    doc.issues, doc.methods_used = ctx.issues, ctx.methods
    return doc


_AMOUNT = re.compile(r"(?:₹|rs\.?)\s*[0-9][0-9,]*(?:\.\d{1,2})?|\b\d{1,3}(?:,\d{2,3})+(?:\.\d{2})?|\b\d+\.\d{2}\b", re.I)
_CODE = re.compile(r"(?<![\w/\-.,])\d{5}(?![\w/\-.,])")
_DATE = re.compile(r"\b(\d{1,2})[/\-.\s]([A-Za-z]{3}|\d{1,2})[/\-.\s](\d{4})\b")
_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def _iso(m: re.Match) -> str | None:
    d, mo, y = m.groups()
    mo_n = _MONTHS.get(mo.lower()[:3]) if mo.isalpha() else int(mo)
    try:
        return datetime(int(y), mo_n, int(d)).date().isoformat() if mo_n else None
    except ValueError:
        return None


def _degrade(ctx: Ctx, doc: ExtractedDocument, reason: str) -> None:
    ctx.trace.emit(NODE, "degraded", f"{ctx.path.name}: vision unavailable ({reason}); OCR/regex-only extraction")
    ctx.method("regex-fallback")
    lines: list[tuple[int, str, tuple | None, float, str]] = []
    for p, r in ctx.routes.items():
        if r.kind == "text":
            lines += [(p, ln, None, 0.5, "pdf-text") for ln in r.text.splitlines() if ln.strip()]
        else:
            lines += [(p, t.text, t.bbox, min(0.5, t.conf), "ocr:rapidocr") for t in ctx.ocr.get(p, [])]

    def ev(p, txt, bbox, conf, method, what):
        return _ev(ctx, p, txt, bbox, conf, method, degraded=True, regex=what)

    amounts, codes, dates = [], [], []
    for p, txt, bbox, conf, method in lines:
        for m in _AMOUNT.finditer(txt):
            v = parse_inr(m.group())
            if v:
                amounts.append((v, ev(p, txt, bbox, conf, method, "amount"), p, bbox))
        for m in _CODE.finditer(txt):
            codes.append((m.group(), ev(p, txt, bbox, conf, method, "cpt"), p, bbox))
        for m in _DATE.finditer(txt):
            iso = _iso(m)
            if iso:
                dates.append((iso, ev(p, txt, bbox, conf, method, "date")))

    def val(v, eids, conf=0.4):
        return ExtractedValue(value=v, evidence_ids=eids, confidence=conf, status="needs_confirmation")

    fields = {k: val(None, [], 0.0) for k in KEYS.get(ctx.doc_id, ())}
    if amounts:
        top = max(amounts, key=lambda a: a[0])
        total_key = {"pt_invoice": "total_printed_paise", "surgeon_estimate": "total_paise"}.get(ctx.doc_id)
        if total_key:
            fields[total_key] = val(top[0], [top[1]])
        fields["ocr_amounts_paise"] = val(",".join(str(a[0]) for a in amounts), [a[1] for a in amounts])
    if dates:
        date_key = {"pt_invoice": "invoice_date", "surgeon_estimate": "estimate_date",
                    "mri_report": "study_date"}.get(ctx.doc_id)
        if date_key:
            fields[date_key] = val(dates[0][0], [dates[0][1]])
        fields["ocr_dates"] = val(",".join(dict.fromkeys(d[0] for d in dates)), [d[1] for d in dates])
    if codes:
        fields["ocr_codes"] = val(",".join(dict.fromkeys(c[0] for c in codes)), [c[1] for c in codes])
    def dy(a, bbox):
        return abs((a[3][1] + a[3][3]) / 2 - (bbox[1] + bbox[3]) / 2)

    total_rows = [(p, b) for p, txt, b, _, _ in lines if b and "total" in txt.lower()]
    line_amounts = [a for a in amounts if not (a[3] and any(p == a[2] and dy(a, b) < 0.015 for p, b in total_rows))]
    for code, eid, p, bbox in codes:
        row = [a for a in line_amounts if a[2] == p and bbox and a[3] and dy(a, bbox) < 0.03]
        amt = min(row, key=lambda a: dy(a, bbox)) if row else None
        doc.line_items.append(ExtractedLineItem(
            description=f"CPT {code} (OCR row)", code_on_document=code, units_final=1,
            amount_final_paise=amt[0] if amt else 0, evidence_ids=[eid] + ([amt[1]] if amt else []), confidence=0.4))
    doc.fields = fields
    ctx.issue("warning", "LLM_DEGRADED", f"{ctx.path.name}: vision model unavailable; values read by OCR/regex only",
              needs_user=True, question=f"Vision extraction was unavailable for {ctx.path.name}. Please confirm the "
                                        "amounts, codes and dates read by OCR.")
    doc.issues, doc.methods_used = ctx.issues, ctx.methods


def _household_people() -> list[str]:
    try:
        data = yaml.safe_load((get_settings().plans_dir / "household.yaml").read_text())
        return [p["name"] for p in data.get("people", [])]
    except Exception:  # noqa: BLE001
        return []


_INTENT_RULES = [
    (r"pays? first|primary|secondary", "determine_primary_secondary"),
    (r"out of (?:our|my) (?:own )?pocket|how much", "estimate_out_of_pocket"),
    (r"pre-?auth", "generate_preauth_letters_both_insurers"),
    (r"reject", "avoid_claim_rejection"),
]


def _extract_query(path: Path, ledger, trace) -> ExtractedDocument:
    text = path.read_text(encoding="utf-8")
    ctx = Ctx(path=path, doc_id="user_query", ledger=ledger, trace=trace, methods=["magic:text/plain"])
    ctx.routes = {1: media.PageRoute(page=1, kind="text", chars=len(text), text=text)}
    doc = ExtractedDocument(doc_id="user_query", file=path.name, doc_type="user_query", media_type="text/plain",
                            pages=[PageInfo(page=1, kind="text", chars=len(text))])

    def grounded(value, quote, conf, key):
        eids = [_ev(ctx, 1, quote, None, conf, ctx.vision if "regex" not in ctx.methods else "regex", field=key)]
        status, more, _ = _ground(ctx, 1, quote, None, key)
        return ExtractedValue(value=value, evidence_ids=eids + more, confidence=conf, status=status)

    try:
        people = ", ".join(_household_people()) or "unknown"
        q = llm.parse(QueryOut, [{"type": "text", "text": f"Transcript:\n{text}"}],
                      system=QUERY_SYSTEM.format(people=people), trace=trace, node=NODE,
                      purpose="extract user_query intents", effort="low", max_tokens=4000)
        ctx.method(ctx.vision)
        doc.fields = {
            "speaker": grounded(q.speaker, q.speaker_quote, 0.7 if q.speaker else 0.0, "speaker"),
            "speaker_role": grounded("surgical_patient" if q.speaker_is_surgical_patient else "other",
                                     q.speaker_quote, 0.9, "speaker_role"),
            "intents": grounded(",".join(dict.fromkeys(q.intents)), (q.intent_quotes or [text[:80]])[0], 0.9,
                                "intents"),
            "insurers_mentioned": grounded(",".join(q.insurers_mentioned), q.insurers_quote, 0.95,
                                           "insurers_mentioned"),
        }
        for qt in q.intent_quotes[1:]:
            doc.fields["intents"].evidence_ids.append(_ev(ctx, 1, qt, None, 0.9, ctx.vision, field="intents"))
        sp = doc.fields["speaker"]
        if sp.value and not quote_in_text(str(sp.value), text):
            sp.status = "single_source"
            trace.emit(NODE, "decision", f"speaker '{sp.value}' inferred from household context, not stated")
    except Exception as e:  # noqa: BLE001
        trace.emit(NODE, "degraded", f"{path.name}: LLM unavailable ({type(e).__name__}); keyword intents")
        ctx.method("regex")
        intents = [lab for pat, lab in _INTENT_RULES if re.search(pat, text, re.I)]
        insurers = re.findall(r"Insurer\d\s*(?:\(Plan [A-Z]\))?", text)
        doc.fields = {
            "speaker": ExtractedValue(value=None, confidence=0.0, status="needs_confirmation"),
            "intents": ExtractedValue(value=",".join(intents), confidence=0.5, status="needs_confirmation",
                                      evidence_ids=[_ev(ctx, 1, text[:200], None, 0.5, "regex", field="intents")]),
            "insurers_mentioned": ExtractedValue(value=",".join(insurers), confidence=0.5,
                                                 status="needs_confirmation"),
        }
    doc.issues, doc.methods_used = ctx.issues, ctx.methods
    return doc


def _link_speaker(docs: dict[str, ExtractedDocument], trace) -> None:
    q, est = docs.get("user_query"), docs.get("surgeon_estimate")
    if not q or not est:
        return
    sp, role = q.fields.get("speaker"), q.fields.get("speaker_role")
    patient = est.fields.get("patient_name")
    if sp and sp.value is None and role and role.value == "surgical_patient" and patient and patient.value:
        name = re.sub(r"^(mr|mrs|ms|dr)\.?\s+", "", str(patient.value), flags=re.I).strip()
        q.fields["speaker"] = ExtractedValue(value=name, evidence_ids=sp.evidence_ids + patient.evidence_ids,
                                             confidence=0.8, status="single_source")
        trace.emit(NODE, "decision", f"speaker linked to surgical-estimate patient '{name}' (speaker is having surgery)")


def extract_document(path: Path, *, ledger, trace) -> ExtractedDocument:
    path = Path(path)
    media_type = media.sniff(path)
    trace.emit(NODE, "node_start", f"extract {path.name}", file=path.name, media_type=media_type)
    if media_type == "text/plain":
        doc = _extract_query(path, ledger, trace)
    else:
        doc = _extract_visual(path, media_type, ledger, trace)
    trace.emit(NODE, "node_end", f"extracted {path.name} as {doc.doc_type}", doc_id=doc.doc_id,
               fields=len(doc.fields), line_items=len(doc.line_items), findings=len(doc.findings),
               issues=len(doc.issues))
    return doc


def extract_all(inputs_dir: Path, *, ledger, trace) -> list[ExtractedDocument]:
    files = sorted(p for p in Path(inputs_dir).iterdir() if p.is_file() and not p.name.startswith("."))
    with ThreadPoolExecutor(max_workers=max(1, len(files))) as ex:
        docs = list(ex.map(lambda p: extract_document(p, ledger=ledger, trace=trace), files))
    by_id = {d.doc_id: d for d in docs}
    _link_speaker(by_id, trace)
    return sorted(docs, key=lambda d: ORDER.index(d.doc_id) if d.doc_id in ORDER else len(ORDER))


def reread_region(path: Path, *, page: int, question: str, bbox=None, ledger, trace) -> ExtractedValue:
    path = Path(path)
    img = media.page_image(path, page)
    box = clean_bbox(bbox)
    if box:
        h, w = img.shape[:2]
        pad = 0.08
        bw, bh = box[2] - box[0], box[3] - box[1]
        x0, y0 = max(0, int((box[0] - pad * max(bw, 0.1)) * w)), max(0, int((box[1] - pad * max(bh, 0.1)) * h))
        x1, y1 = min(w, int((box[2] + pad * max(bw, 0.1)) * w)), min(h, int((box[3] + pad * max(bh, 0.1)) * h))
        if x1 - x0 > 8 and y1 - y0 > 8:
            img = img[y0:y1, x0:x1]
    img = cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    out = llm.parse(RereadOut, [llm.image_block(path, data=media.encode_jpeg(img), media_type="image/jpeg"),
                                {"type": "text", "text": question}],
                    system=REREAD_SYSTEM, trace=trace, node=NODE, purpose=f"re-read p{page}: {question[:60]}",
                    effort="medium", max_tokens=4000)
    eid = ledger.add(kind="document", source=path.name, page=page, quote=out.quote, bbox=box,
                     method=f"vision-reread:{get_settings().model}", confidence=out.confidence,
                     detail={"question": question, "legible": out.legible})
    return ExtractedValue(value=out.value, evidence_ids=[eid], confidence=out.confidence,
                          status="single_source" if out.legible else "needs_confirmation")
