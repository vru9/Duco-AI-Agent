"""Reflection loop over extracted documents: arithmetic, cross-document and process checks."""

from __future__ import annotations

import difflib
import re
from datetime import timedelta
from typing import Any, Callable

from ..contracts import ExtractedDocument, ExtractedLineItem, ExtractedValue, Issue
from ..money import format_inr, parse_inr
from ._common import (add_evidence, as_int, emit, fev, find_doc, first_location, fval, new_issue,
                      norm_name, parse_date, parse_date_list, uniq)

MAX_REREADS = 2

Reread = Callable[[str, int, str, Any], ExtractedValue]

_EXCLUDED_NOTE = re.compile(r"\b(extra|excluded?|not included|exclusive of|outside (?:the )?package)\b", re.I)
_NEG_START = re.compile(r"^\s*(no|not|without|absent|negative for|free of)\b", re.I)
_NEG_END = re.compile(r"\b(intact|normal|unremarkable|preserved|not seen)\W*$", re.I)
_LAT_WORD = re.compile(r"\b(right|left|bilateral|rt|lt)\b|\((R|L)\)", re.I)
_UNPAID = re.compile(r"unpaid|pending|due|credit|not paid", re.I)


def reconcile(docs: list[ExtractedDocument], *, ledger, trace,
              reread: Reread | None = None) -> tuple[list[ExtractedDocument], list[Issue]]:
    docs = [d.model_copy(deep=True) for d in docs]
    issues: list[Issue] = []
    ctx = _Ctx(ledger, trace, reread, issues)

    invoice = find_doc(docs, "pt_invoice")
    mri = find_doc(docs, "mri_report", "radiology_report")
    estimate = find_doc(docs, "surgeon_estimate", "surgical_estimate")

    if invoice is not None:
        _check_invoice_lines(ctx, invoice)
        _check_invoice_total(ctx, invoice)
        _check_printed_vs_corrected(ctx, invoice)
        _check_invoice_dates(ctx, invoice)
        _check_process(ctx, invoice)
    if estimate is not None:
        excluded = _excluded_amounts(estimate)
        _remove_decoy_lines(ctx, estimate, excluded)
        _check_estimate_total(ctx, estimate)
        _note_excluded_costs(ctx, estimate, excluded)
    _check_names(ctx, [d for d in (mri, estimate) if d is not None])
    _check_laterality(ctx, mri, estimate)
    _check_chronology(ctx, mri, estimate)
    if mri is not None:
        _check_negation(ctx, mri)

    emit(trace, "decision", "Validation loop finished", issues=len(issues),
         blockers=sum(1 for i in issues if i.severity == "blocker"))
    return docs, issues


class _Ctx:
    def __init__(self, ledger, trace, reread, issues):
        self.ledger, self.trace, self.reread, self.issues = ledger, trace, reread, issues

    def issue(self, *a, **kw) -> Issue:
        iss = new_issue(*a, **kw)
        self.issues.append(iss)
        if iss.severity != "info":
            emit(self.trace, "validation_fail", f"{iss.code}: {iss.message}", issue_id=iss.id,
                 severity=iss.severity, needs_user=iss.needs_user)
        return iss

    def calc(self, source: str, **detail) -> list[str]:
        return add_evidence(self.ledger, kind="calculation", source=source, method="validation", detail=detail)

    def ask(self, doc: ExtractedDocument, field: str, question: str, evidence_ids: list[str],
            accept: Callable[[Any], Any]) -> tuple[Any, list[str]]:
        if self.reread is None:
            return None, []
        page, bbox = first_location(self.ledger, evidence_ids)
        for attempt in range(1, MAX_REREADS + 1):
            emit(self.trace, "reextract", f"Re-reading {doc.doc_id}:{field} (attempt {attempt})",
                 doc_id=doc.doc_id, field=field, page=page, question=question, attempt=attempt)
            try:
                ev = self.reread(doc.doc_id, page, question, bbox)
            except Exception as exc:  # noqa: BLE001
                emit(self.trace, "error", f"Re-read failed: {exc}", doc_id=doc.doc_id, field=field)
                continue
            parsed = accept(ev.value)
            if parsed is not None:
                emit(self.trace, "decision", f"Re-read of {doc.doc_id}:{field} resolved the conflict",
                     field=field, value=parsed, attempt=attempt)
                return parsed, list(ev.evidence_ids)
            emit(self.trace, "validation_fail", f"Re-read of {doc.doc_id}:{field} still inconsistent",
                 field=field, value=ev.value, attempt=attempt)
        return None, []


def _amount_candidates(v: Any) -> list[int]:
    if v is None or isinstance(v, bool):
        return []
    if isinstance(v, (int, float)):
        return [int(round(v)), int(round(v * 100))]
    out = [parse_inr(str(v)), as_int(v)]
    return [c for c in out if c is not None]


def _accept_amount(expected: int) -> Callable[[Any], int | None]:
    return lambda v: expected if expected in _amount_candidates(v) else None


def _check_invoice_lines(ctx: _Ctx, doc: ExtractedDocument) -> None:
    bad = 0
    for i, li in enumerate(doc.line_items, start=1):
        if li.rate_paise is None:
            continue
        expected = li.units_final * li.rate_paise
        if expected == li.amount_final_paise:
            continue
        emit(ctx.trace, "validation_fail",
             f"Invoice line {i}: {li.units_final} x {format_inr(li.rate_paise)} = {format_inr(expected)} "
             f"but amount reads {format_inr(li.amount_final_paise)}", line=i)
        amount, ev_ids = ctx.ask(
            doc, f"line_items[{i}].amount_final_paise",
            f"Invoice line {i} ('{li.description}'): what is the FINAL amount charged after any handwritten "
            f"correction? Ignore struck-through printed figures (printed amount "
            f"{format_inr(li.amount_printed_paise or 0)}). The final sessions read as {li.units_final} at "
            f"{format_inr(li.rate_paise)} each. Reply with the amount in paise as an integer (Rs 1 = 100 paise).",
            li.evidence_ids, _accept_amount(expected))
        if amount is not None:
            _fix_line(ctx, doc, i, li, amount_final_paise=amount, evidence_ids=ev_ids,
                      what=f"amount {format_inr(li.amount_final_paise)} -> {format_inr(amount)}")
            continue
        units, ev_ids = ctx.ask(
            doc, f"line_items[{i}].units_final",
            f"Invoice line {i} ('{li.description}'): how many sessions/units are FINALLY charged after any "
            f"handwritten correction? Ignore struck-through printed figures. Reply with an integer.",
            li.evidence_ids,
            lambda v, li=li: (u if (u := as_int(v)) and u * li.rate_paise == li.amount_final_paise else None))
        if units is not None:
            _fix_line(ctx, doc, i, li, units_final=units, evidence_ids=ev_ids,
                      what=f"units {li.units_final} -> {units}")
            continue
        bad += 1
        ctx.issue("blocker", "LINE_ARITHMETIC_MISMATCH",
                  f"Invoice line {i} ('{li.description}'): {li.units_final} x {format_inr(li.rate_paise)} = "
                  f"{format_inr(expected)}, but the amount reads {format_inr(li.amount_final_paise)}.",
                  evidence_ids=li.evidence_ids, needs_user=True,
                  question=f"On the invoice, line {i} '{li.description}' shows {li.units_final} sessions at "
                           f"{format_inr(li.rate_paise)} ({format_inr(expected)}) but the amount column reads "
                           f"{format_inr(li.amount_final_paise)}. What is the correct final amount for this line?")
    if bad == 0:
        emit(ctx.trace, "decision", "Invoice line arithmetic consistent (units x rate = amount)",
             lines=len(doc.line_items))


def _fix_line(ctx: _Ctx, doc: ExtractedDocument, i: int, li: ExtractedLineItem, *, evidence_ids: list[str],
              what: str, **changes) -> None:
    calc = ctx.calc("invoice.line_arithmetic", line=i, **changes)
    doc.line_items[i - 1] = li.model_copy(update={**changes, "evidence_ids": uniq(li.evidence_ids + evidence_ids + calc)})
    ctx.issue("info", "LINE_REREAD_RESOLVED", f"Invoice line {i} ('{li.description}') failed units x rate = amount.",
              evidence_ids=evidence_ids + calc,
              resolution=f"Targeted re-read of the line corrected {what}; the line is now arithmetically consistent.")


def _check_invoice_total(ctx: _Ctx, doc: ExtractedDocument) -> None:
    total = as_int(fval(doc, "total_final_paise"))
    line_sum = sum(li.amount_final_paise for li in doc.line_items)
    if total is None:
        ctx.issue("warning", "TOTAL_MISSING", "The invoice's final total could not be read.",
                  evidence_ids=fev(doc, "total_printed_paise"), needs_user=True,
                  question=f"What is the final amount due on the invoice? The line items add up to {format_inr(line_sum)}.")
        return
    if total == line_sum:
        emit(ctx.trace, "decision", f"Invoice line items sum to the final total {format_inr(total)}",
             total=total, line_sum=line_sum)
        return
    emit(ctx.trace, "validation_fail",
         f"Invoice line items sum to {format_inr(line_sum)} but final total reads {format_inr(total)}")
    new, ev_ids = ctx.ask(doc, "total_final_paise",
                          "What is the FINAL total / balance due on this invoice after any handwritten correction? "
                          "Ignore struck-through printed totals. Reply with the amount in paise as an integer.",
                          fev(doc, "total_final_paise"), _accept_amount(line_sum))
    if new is not None:
        _set_field(doc, "total_final_paise", new, ev_ids)
        ctx.issue("info", "TOTAL_REREAD_RESOLVED", "Invoice final total did not match the line items.",
                  evidence_ids=ev_ids, resolution=f"Re-read gave {format_inr(new)}, equal to the line-item sum.")
        return
    ctx.issue("blocker", "INVOICE_TOTAL_MISMATCH",
              f"Invoice line items sum to {format_inr(line_sum)} but the final total reads {format_inr(total)}.",
              evidence_ids=fev(doc, "total_final_paise"), needs_user=True,
              question=f"The invoice line items add up to {format_inr(line_sum)}, but the total reads "
                       f"{format_inr(total)}. Which amount is the correct final bill?")


def _set_field(doc: ExtractedDocument, name: str, value: Any, evidence_ids: list[str]) -> None:
    old = doc.fields.get(name) or ExtractedValue(value=None)
    doc.fields[name] = old.model_copy(update={"value": value, "status": "verified",
                                              "evidence_ids": uniq(old.evidence_ids + evidence_ids)})


def _check_printed_vs_corrected(ctx: _Ctx, doc: ExtractedDocument) -> None:
    printed = as_int(fval(doc, "total_printed_paise"))
    final = as_int(fval(doc, "total_final_paise"))
    if printed is None or final is None or printed == final:
        return
    line_sum = sum(li.amount_final_paise for li in doc.line_items)
    corrected = [i for i, li in enumerate(doc.line_items, 1) if li.corrected_by_hand]
    parts = " + ".join(format_inr(li.amount_final_paise) for li in doc.line_items)
    consistent = line_sum == final
    calc = ctx.calc("invoice.total_corrected", printed=printed, final=final, line_sum=line_sum)
    resolution = (f"Used the handwritten corrected total {format_inr(final)} instead of the struck-through printed "
                  f"{format_inr(printed)}; ")
    resolution += (f"it equals the sum of the corrected line items ({parts} = {format_inr(line_sum)})."
                   if consistent else f"WARNING: it does not equal the line-item sum {format_inr(line_sum)}.")
    if corrected:
        resolution += f" Lines corrected by hand: {', '.join(map(str, corrected))}."
    ctx.issue("info", "TOTAL_CORRECTED",
              f"Printed total {format_inr(printed)} was corrected by hand to {format_inr(final)}.",
              evidence_ids=fev(doc, "total_printed_paise", "total_final_paise") + calc, resolution=resolution)
    emit(ctx.trace, "decision", f"Using corrected total {format_inr(final)} (printed {format_inr(printed)})",
         printed=printed, final=final, consistent=consistent)


def _check_invoice_dates(ctx: _Ctx, doc: ExtractedDocument) -> None:
    dos = parse_date_list(fval(doc, "dates_of_service"))
    cancelled = set(parse_date_list(fval(doc, "cancelled_dates")))
    if cancelled & set(dos):
        kept = [d for d in dos if d not in cancelled]
        _set_field(doc, "dates_of_service", ",".join(d.isoformat() for d in kept), [])
        ctx.issue("info", "CANCELLED_DATE_REMOVED",
                  f"Cancelled date(s) {', '.join(sorted(d.isoformat() for d in cancelled & set(dos)))} "
                  "appeared among the dates of service.",
                  evidence_ids=fev(doc, "dates_of_service", "cancelled_dates"),
                  resolution="Removed: the clinic marked the session as cancelled and not charged.")
        dos = kept
    if not dos:
        return
    multi = max((li.units_final for li in doc.line_items), default=0)
    if multi and multi not in (len(dos), len(dos) - 1):
        ctx.issue("warning", "SESSIONS_DATES_MISMATCH",
                  f"Invoice charges {multi} sessions but lists {len(dos)} dates of service.",
                  evidence_ids=fev(doc, "dates_of_service"), needs_user=True,
                  question="Please confirm the dates on which therapy sessions were actually attended.")
    start, end = parse_date(fval(doc, "period_start")), parse_date(fval(doc, "period_end"))
    inv_date = parse_date(fval(doc, "invoice_date"))
    problems = []
    if start and min(dos) < start:
        problems.append(f"first date of service {min(dos)} is before the billing period start {start}")
    if end and max(dos) > end:
        problems.append(f"last date of service {max(dos)} is after the billing period end {end}")
    if inv_date and max(dos) > inv_date:
        problems.append(f"last date of service {max(dos)} is after the invoice date {inv_date}")
    if problems:
        ctx.issue("warning", "INVOICE_DATE_INCONSISTENT", "; ".join(problems).capitalize() + ".",
                  evidence_ids=fev(doc, "dates_of_service", "period_start", "period_end", "invoice_date"))
    else:
        emit(ctx.trace, "decision", "Invoice dates of service fall within the billing period",
             first=min(dos).isoformat(), last=max(dos).isoformat())


def _check_process(ctx: _Ctx, doc: ExtractedDocument) -> None:
    status = str(fval(doc, "payment_status") or "")
    received = as_int(fval(doc, "amount_received_paise"))
    total = as_int(fval(doc, "total_final_paise")) or 0
    if _UNPAID.search(status) or (received == 0 and total > 0):
        ctx.issue("warning", "BILL_UNPAID",
                  f"The physiotherapy bill is unpaid (status '{status or 'n/a'}', received "
                  f"{format_inr(received or 0)}). Reimbursement normally needs a paid, receipted bill.",
                  evidence_ids=fev(doc, "payment_status", "amount_received_paise"),
                  resolution="Claim prepared; pay the clinic and obtain a receipt before filing, "
                             "or ask the insurer/TPA about direct settlement.")
    ctx.issue("info", "OPD_COVERAGE_CHECK",
              "Outpatient physiotherapy is excluded by many group health policies unless OPD cover applies.",
              evidence_ids=fev(doc, "provider_name"),
              resolution="Coverage is checked against each plan's outpatient physiotherapy benefit in the COB stage.")


def _excluded_amounts(doc: ExtractedDocument) -> list[tuple[int, str, list[str]]]:
    out = []
    for note in doc.handwritten_notes:
        text = str(note.value or "")
        if _EXCLUDED_NOTE.search(text):
            amt = parse_inr(text)
            if amt:
                out.append((amt, text, list(note.evidence_ids)))
    return out


def _remove_decoy_lines(ctx: _Ctx, doc: ExtractedDocument, excluded: list[tuple[int, str, list[str]]]) -> None:
    amounts = {a for a, _, _ in excluded}
    total = as_int(fval(doc, "total_paise"))
    line_sum = sum(li.amount_final_paise for li in doc.line_items)
    keep = []
    for li in doc.line_items:
        reconciles_total = total is not None and line_sum != total and line_sum - li.amount_final_paise == total
        if li.code_on_document is None and (li.amount_final_paise in amounts or reconciles_total):
            line_sum -= li.amount_final_paise
            ctx.issue("warning", "DECOY_LINE_REMOVED",
                      f"Estimate line '{li.description}' ({format_inr(li.amount_final_paise)}) has no procedure code "
                      "and is an amount noted as extra/excluded, or one that is not part of the printed total.",
                      evidence_ids=li.evidence_ids,
                      resolution="Removed from the estimate lines; it is never added to the claim.")
            continue
        keep.append(li)
    doc.line_items = keep


def _check_estimate_total(ctx: _Ctx, doc: ExtractedDocument) -> None:
    total = as_int(fval(doc, "total_paise"))
    line_sum = sum(li.amount_final_paise for li in doc.line_items)
    if total is None:
        return
    if total == line_sum:
        emit(ctx.trace, "decision", f"Estimate lines sum to the total {format_inr(total)}", total=total)
        return
    emit(ctx.trace, "validation_fail",
         f"Estimate lines sum to {format_inr(line_sum)} but total reads {format_inr(total)}")
    new, ev_ids = ctx.ask(doc, "total_paise",
                          "What is the TOTAL estimated amount printed on this estimate? Reply with the amount in "
                          "paise as an integer (Indian grouping: 4,50,000 = Rs 450000).",
                          fev(doc, "total_paise"), _accept_amount(line_sum))
    if new is not None:
        _set_field(doc, "total_paise", new, ev_ids)
        ctx.issue("info", "TOTAL_REREAD_RESOLVED", "Estimate total did not match its lines.", evidence_ids=ev_ids,
                  resolution=f"Re-read gave {format_inr(new)}, equal to the line sum.")
        return
    ctx.issue("blocker", "ESTIMATE_TOTAL_MISMATCH",
              f"Estimate lines sum to {format_inr(line_sum)} but the total reads {format_inr(total)}.",
              evidence_ids=fev(doc, "total_paise"), needs_user=True,
              question=f"The surgeon's estimate lines add up to {format_inr(line_sum)} but the total reads "
                       f"{format_inr(total)}. Which is the correct estimated amount?")


def _note_excluded_costs(ctx: _Ctx, doc: ExtractedDocument, excluded: list[tuple[int, str, list[str]]]) -> None:
    for amt, text, ev in excluded:
        ctx.issue("info", "EXCLUDED_COST_NOTED",
                  f"Handwritten note '{text}': about {format_inr(amt)} outside the hospital package.",
                  evidence_ids=ev,
                  resolution="Not added to the claim; reported as a likely extra out-of-pocket cost.")
        emit(ctx.trace, "decision", f"Excluded cost {format_inr(amt)} kept out of the claim", amount=amt, note=text)


def excluded_costs(docs: list[ExtractedDocument]) -> list[dict[str, Any]]:
    """Handwritten excluded amounts, for COBResult.non_claimable_costs."""
    out = []
    for d in docs:
        if d.doc_type == "surgical_estimate":
            out += [{"doc_id": d.doc_id, "note": t, "amount_paise": a, "evidence_ids": ev}
                    for a, t, ev in _excluded_amounts(d)]
    return out


def _check_names(ctx: _Ctx, docs: list[ExtractedDocument]) -> None:
    named = [(d, fval(d, "patient_name")) for d in docs if fval(d, "patient_name")]
    for (d1, n1), (d2, n2) in zip(named, named[1:]):
        a, b = norm_name(n1), norm_name(n2)
        ev = fev(d1, "patient_name") + fev(d2, "patient_name")
        if a == b:
            emit(ctx.trace, "decision", f"Patient name consistent across {d1.doc_id} and {d2.doc_id}", name=n1)
        elif difflib.SequenceMatcher(None, a, b).ratio() >= 0.8:
            ctx.issue("warning", "NAME_VARIANT", f"Patient name '{n1}' ({d1.doc_id}) vs '{n2}' ({d2.doc_id}).",
                      evidence_ids=ev, resolution="Treated as the same person (minor spelling variant).")
        else:
            ctx.issue("blocker", "NAME_MISMATCH", f"Patient name '{n1}' ({d1.doc_id}) differs from '{n2}' ({d2.doc_id}).",
                      evidence_ids=ev, needs_user=True,
                      question=f"Are '{n1}' and '{n2}' the same patient? The {d1.doc_id} and {d2.doc_id} should "
                               "be for the same person.")


def _lat(v: Any) -> str | None:
    if not v:
        return None
    m = _LAT_WORD.search(str(v))
    if not m:
        return None
    w = (m.group(1) or m.group(2)).lower()
    return {"r": "right", "rt": "right", "l": "left", "lt": "left"}.get(w, w)


def _check_laterality(ctx: _Ctx, mri: ExtractedDocument | None, est: ExtractedDocument | None) -> None:
    seen: list[tuple[str, str, list[str]]] = []
    if mri is not None:
        if lat := _lat(fval(mri, "laterality")):
            seen.append(("MRI study", lat, fev(mri, "laterality")))
        for f in mri.findings:
            if f.laterality and not f.negated:
                src = "referral" if f.category in ("exam_sign", "history") else "MRI finding"
                seen.append((f"{src} '{f.text[:40]}'", f.laterality, f.evidence_ids))
    if est is not None:
        for li in est.line_items:
            if li.laterality:
                seen.append((f"estimate line {li.code_on_document or li.description[:30]}", li.laterality, li.evidence_ids))
        for name in ("diagnosis_text", "procedure_text"):
            if lat := _lat(fval(est, name)):
                seen.append((f"estimate {name}", lat, fev(est, name)))
    sides = {s for _, s, _ in seen}
    if len(sides) <= 1:
        if sides:
            emit(ctx.trace, "decision", f"Laterality consistent: {next(iter(sides))}", sources=len(seen))
        return
    majority = max(sides, key=lambda s: sum(1 for _, x, _ in seen if x == s))
    odd = [f"{src} says {s}" for src, s, _ in seen if s != majority]
    ctx.issue("blocker", "LATERALITY_MISMATCH",
              f"Laterality conflict: most sources say {majority}, but " + "; ".join(odd) + ".",
              evidence_ids=[e for _, _, ev in seen for e in ev], needs_user=True,
              question=f"The documents disagree on the side: {majority} vs " + ", ".join(sorted(sides - {majority}))
                       + ". Which knee is being treated?")


def _check_chronology(ctx: _Ctx, mri: ExtractedDocument | None, est: ExtractedDocument | None) -> None:
    chain = [("injury", mri, "date_of_injury"), ("referral", mri, "referral_date"), ("MRI study", mri, "study_date"),
             ("estimate", est, "estimate_date"), ("proposed admission", est, "proposed_doa"),
             ("proposed surgery", est, "proposed_dos")]
    points = [(label, d, fev(doc, f)) for label, doc, f in chain if (d := parse_date(fval(doc, f)))]
    bad = False
    for (l1, d1, e1), (l2, d2, e2) in zip(points, points[1:]):
        if d1 > d2:
            bad = True
            ctx.issue("blocker", "CHRONOLOGY_VIOLATION", f"The {l1} date {d1} is after the {l2} date {d2}.",
                      evidence_ids=e1 + e2, needs_user=True,
                      question=f"Please confirm the dates: {l1} {d1} and {l2} {d2} cannot both be right.")
    if points and not bad:
        emit(ctx.trace, "decision", "Chronology consistent: " + " <= ".join(f"{l} {d}" for l, d, _ in points))

    est_date = parse_date(fval(est, "estimate_date"))
    dos = parse_date(fval(est, "proposed_dos"))
    validity = as_int(fval(est, "validity_days"))
    if est_date and dos and validity is not None:
        valid_until = est_date + timedelta(days=validity)
        if valid_until >= dos:
            emit(ctx.trace, "decision", f"Estimate valid until {valid_until}, covers surgery on {dos}",
                 valid_until=valid_until.isoformat())
        else:
            ctx.issue("warning", "ESTIMATE_EXPIRED",
                      f"The estimate is valid until {valid_until}, before the proposed surgery date {dos}.",
                      evidence_ids=fev(est, "estimate_date", "validity_days", "proposed_dos"), needs_user=True,
                      question="The surgeon's estimate expires before the surgery date. Can you get a refreshed estimate?")


def _check_negation(ctx: _Ctx, doc: ExtractedDocument) -> None:
    for i, f in enumerate(doc.findings):
        if not f.negated and (_NEG_START.search(f.text) or _NEG_END.search(f.text)):
            doc.findings[i] = f.model_copy(update={"negated": True})
            ctx.issue("warning", "NEGATION_CORRECTED", f"Finding '{f.text}' reads as negative but was marked positive.",
                      evidence_ids=f.evidence_ids, resolution="Marked as negated; it will not be coded as a diagnosis.")
    negated = [f.text for f in doc.findings if f.negated]
    emit(ctx.trace, "decision", f"{len(negated)} negated finding(s) excluded from diagnosis coding", negated=negated)
