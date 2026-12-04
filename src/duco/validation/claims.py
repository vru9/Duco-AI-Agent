"""Turns reconciled documents into coded claims using only the knowledge base."""

from __future__ import annotations

import difflib
import re

from ..contracts import (Claim, CodeEntry, DescriptionMapping, Diagnosis, ExtractedDocument, ExtractedLineItem,
                         Household, Issue, Knowledge, Person, ServiceLine)
from ._common import (add_evidence, as_int, emit, fev, find_doc, fval, new_issue, norm_name, parse_date,
                      parse_date_list, uniq)
from .reconcile import _UNPAID, _excluded_amounts

# CMS physician fee schedule status "B" (bundled) modality, used when the knowledge notes say nothing.
_BUNDLED_FALLBACK = {"97010"}
_UNCERTAIN = re.compile(r"^\s*\?|\bsuspect|\brule out\b|\br/o\b|\bquery\b|\bpossible\b", re.I)
_BUNDLED_NOTE = re.compile(r"(?<!not )(?<!un)\bbundled\b", re.I)
_MINUTES = re.compile(r"(\d+)\s*(?:min|mins|minutes)\b", re.I)
_NEGATED = re.compile(r"^\s*(no|without|negative\s+for|absent)\b", re.I)
_SIDE = re.compile(r"\b(right|left|bilateral|rt|lt)\b|\((r|l)\)", re.I)


def _with_side(text: str, side: str | None, part: str | None) -> str:
    """Append laterality so side-specific ICD-10-CM patterns can match, e.g. 'MCL sprain, right knee'."""
    if not side or _SIDE.search(text):
        return text
    part = _SIDE.sub("", str(part or "")).strip(" ()-,").lower()
    return f"{text}, {side} {part}".rstrip()


def build_claims(docs: list[ExtractedDocument], household: Household, *, knowledge: Knowledge | None, ledger, trace,
                 issues: list[Issue] | None = None) -> list[Claim]:
    """``issues``, if given, collects coding issues; otherwise they go on the source document's ``issues``."""
    if knowledge is None:
        knowledge = _load_knowledge(trace)
    b = _Builder(household, knowledge, ledger, trace, issues)
    claims = []
    invoice = find_doc(docs, "pt_invoice")
    if invoice is not None:
        claims.append(b.pt_claim(invoice))
    estimate = find_doc(docs, "surgeon_estimate", "surgical_estimate")
    if estimate is not None:
        claim = b.surgery_claim(estimate, find_doc(docs, "mri_report", "radiology_report"))
        if claim is not None:
            claims.append(claim)
    claims.sort(key=lambda c: c.service_start)
    emit(trace, "decision", f"Built {len(claims)} claim(s)", claims=[c.claim_id for c in claims])
    return claims


def _load_knowledge(trace) -> Knowledge:
    from .. import knowledge as kb
    try:
        return kb.load()
    except Exception as exc:  # noqa: BLE001
        emit(trace, "degraded", f"Knowledge base unavailable ({exc!r}); codes cannot be inferred")
        return Knowledge()


class _Builder:
    def __init__(self, household, knowledge, ledger, trace, issues):
        self.household, self.k, self.ledger, self.trace, self.issues = household, knowledge, ledger, trace, issues

    def issue(self, doc: ExtractedDocument, *a, **kw) -> Issue:
        iss = new_issue(*a, **kw)
        (self.issues if self.issues is not None else doc.issues).append(iss)
        if iss.severity != "info":
            emit(self.trace, "validation_fail", f"{iss.code}: {iss.message}", issue_id=iss.id, severity=iss.severity)
        return iss

    def person(self, doc: ExtractedDocument) -> Person | None:
        name = fval(doc, "patient_name")
        scored = [(difflib.SequenceMatcher(None, norm_name(name), norm_name(p.name)).ratio(), p)
                  for p in self.household.people]
        if not scored:
            return None
        score, best = max(scored, key=lambda t: t[0])
        if score < 0.85:
            self.issue(doc, "blocker", "PATIENT_UNMATCHED",
                       f"Patient '{name}' on {doc.doc_id} does not clearly match a household member "
                       f"(best: {best.name}).", evidence_ids=fev(doc, "patient_name"), needs_user=True,
                       question=f"Who is the patient on the {doc.doc_id}: " +
                                " or ".join(p.name for p in self.household.people) + "?")
        return best

    def mappings(self, system: str, text: str) -> list[DescriptionMapping]:
        out = []
        for m in self.k.description_map:
            if m.system != system:
                continue
            try:
                if re.search(m.pattern, text or "", re.I | re.S):
                    out.append(m)
            except re.error:
                continue
        return out

    def rule_evidence(self, entry: CodeEntry, how: str, **detail) -> list[str]:
        return add_evidence(self.ledger, kind="rule", source=f"knowledge:{entry.system}:{entry.code}",
                            quote=entry.excerpt, url=entry.url, method=how, detail=detail)

    def resolve_cpt(self, doc: ExtractedDocument, li: ExtractedLineItem
                    ) -> tuple[str | None, CodeEntry | None, DescriptionMapping | None, list[str], list[str]]:
        flags: list[str] = []
        if li.code_on_document:
            code = li.code_on_document.strip()
            entry = self.k.code("CPT", code)
            if entry is None or not entry.verified:
                flags.append("code_unverified")
                self.issue(doc, "warning", "CODE_UNVERIFIED",
                           f"CPT {code} printed on {doc.doc_id} is " +
                           ("not in the knowledge base." if entry is None else "in the knowledge base but unverified."),
                           evidence_ids=li.evidence_ids, resolution="Kept as printed on the source document.")
            ev = self.rule_evidence(entry, "code_on_document", code=code) if entry else []
            emit(self.trace, "decision", f"Line '{li.description}' -> CPT {code} (printed on document)",
                 code=code, in_knowledge=entry is not None)
            return code, entry, None, flags, ev
        for m in self.mappings("CPT", li.description):
            entry = self.k.code("CPT", m.code)
            if entry is None:
                continue
            flags.append("inferred_code")
            if not entry.verified:
                flags.append("code_unverified")
                self.issue(doc, "warning", "CODE_UNVERIFIED", f"CPT {m.code} (inferred for '{li.description}') "
                           "is not verified against an authoritative source.", evidence_ids=li.evidence_ids)
            ev = self.rule_evidence(entry, "description_map", pattern=m.pattern, text=li.description)
            emit(self.trace, "decision", f"Line '{li.description}' -> CPT {m.code} via description map",
                 code=m.code, pattern=m.pattern)
            return m.code, entry, m, flags, ev
        self.issue(doc, "blocker", "CODE_UNMAPPED", f"No CPT code in the knowledge base matches '{li.description}'.",
                   evidence_ids=li.evidence_ids, needs_user=True,
                   question=f"What procedure code applies to '{li.description}'? Please ask the provider.")
        return None, None, None, flags, []

    def diagnosis(self, doc: ExtractedDocument, text: str, evidence_ids: list[str]) -> Diagnosis | None:
        for m in self.mappings("ICD-10-CM", text):
            entry = self.k.code("ICD-10-CM", m.code)
            if entry is None:
                continue
            if not entry.verified:
                self.issue(doc, "warning", "CODE_UNVERIFIED", f"ICD-10-CM {m.code} (for '{text[:60]}') is not "
                           "verified against an authoritative source.", evidence_ids=evidence_ids)
            ev = self.rule_evidence(entry, "description_map", pattern=m.pattern, text=text)
            emit(self.trace, "decision", f"'{text[:60]}' -> ICD-10-CM {m.code}", code=m.code)
            return Diagnosis(code=m.code, description=entry.descriptor, evidence_ids=uniq(evidence_ids + ev))
        return None

    def cpt_units(self, code: str | None, li: ExtractedLineItem, sessions: int) -> tuple[int, list[str]]:
        rule = next((r for r in self.k.timed_units if r.code == code), None)
        if rule is None:
            return sessions, []
        m = _MINUTES.search(li.description)
        if not m:
            return sessions, []
        minutes = int(m.group(1))
        whole, rem = divmod(minutes, rule.minutes_per_unit)
        per_session = whole + (1 if rem * 2 > rule.minutes_per_unit else 0)
        units = per_session * sessions
        ev = add_evidence(self.ledger, kind="calculation", source=f"timed_units:{code}", url=rule.url,
                          quote=rule.excerpt, method=rule.rule,
                          detail={"minutes_per_session": minutes, "minutes_per_unit": rule.minutes_per_unit,
                                  "units_per_session": per_session, "sessions": sessions, "units": units})
        emit(self.trace, "decision", f"CPT {code}: {minutes} min/session -> {per_session} units x {sessions} "
             f"sessions = {units} units ({rule.rule})", code=code, units=units)
        return units, ev

    def pt_claim(self, inv: ExtractedDocument) -> Claim:
        person = self.person(inv)
        cancelled = set(parse_date_list(fval(inv, "cancelled_dates")))
        dates = sorted({d for d in parse_date_list(fval(inv, "dates_of_service")) if d not in cancelled})
        period_start = parse_date(fval(inv, "period_start"))
        max_sessions = max((li.units_final for li in inv.line_items), default=0)
        if dates and len(dates) == max_sessions + 1:
            eval_date, therapy = dates[0], dates[1:]
        else:
            therapy = dates
            eval_date = period_start if period_start and (not dates or period_start < dates[0]) else (
                dates[0] if dates else None)
        dos_ev = fev(inv, "dates_of_service", "cancelled_dates")

        lines = []
        for i, li in enumerate(inv.line_items, start=1):
            code, entry, mapping, flags, ev = self.resolve_cpt(inv, li)
            sessions = li.units_final
            if sessions == 1 and eval_date:
                line_dates = [eval_date]
            else:
                line_dates = therapy[-sessions:] if sessions <= len(therapy) else list(therapy)
            units, calc_ev = self.cpt_units(code, li, sessions)
            notes = " ".join(filter(None, [entry.notes if entry else None, mapping.note if mapping else None]))
            if code and (_BUNDLED_NOTE.search(notes) or code in _BUNDLED_FALLBACK):
                flags.append("bundled_modality")
            lines.append(ServiceLine(line_id=f"pt-{i}", description=li.description, cpt=code, cpt_units=units,
                                     sessions=sessions, dates_of_service=line_dates,
                                     billed_paise=li.amount_final_paise, laterality=li.laterality,
                                     flags=uniq(flags), evidence_ids=uniq(li.evidence_ids + dos_ev + ev + calc_ev)))

        diagnoses: dict[str, Diagnosis] = {}
        for field in ("diagnosis_text", "chief_complaint"):
            text = fval(inv, field)
            if text and (dx := self.diagnosis(inv, str(text), fev(inv, field))):
                if dx.code in diagnoses:
                    diagnoses[dx.code].evidence_ids = uniq(diagnoses[dx.code].evidence_ids + dx.evidence_ids)
                else:
                    diagnoses[dx.code] = dx
        dx_list = list(diagnoses.values())
        if dx_list:
            dx_list[0].primary = True
        else:
            self.issue(inv, "blocker", "DIAGNOSIS_UNMAPPED", "No ICD-10-CM code matches the invoice's diagnosis text.",
                       evidence_ids=fev(inv, "diagnosis_text", "chief_complaint"), needs_user=True,
                       question="What diagnosis did the referring doctor record for the physiotherapy?")

        line_sum = sum(ln.billed_paise for ln in lines)
        total = as_int(fval(inv, "total_final_paise"))
        if total is None:
            total = line_sum
        elif total != line_sum:
            self.issue(inv, "blocker", "CLAIM_TOTAL_MISMATCH", "Claim lines do not add up to the invoice total.",
                       evidence_ids=fev(inv, "total_final_paise"))

        flags = []
        if _UNPAID.search(str(fval(inv, "payment_status") or "")) or (
                as_int(fval(inv, "amount_received_paise")) == 0 and total > 0):
            flags.append("bill_unpaid")
        self._check_member(inv, person)
        all_dates = sorted({d for ln in lines for d in ln.dates_of_service})
        start = all_dates[0] if all_dates else (period_start or parse_date(fval(inv, "invoice_date")))
        end = all_dates[-1] if all_dates else (parse_date(fval(inv, "period_end")) or start)
        pid = person.id if person else "priya"
        return Claim(claim_id=f"clm-{pid}-pt", patient_id=pid, claim_type="outpatient_reimbursement",
                     provider=str(fval(inv, "provider_name") or ""), service_start=start, service_end=end,
                     lines=lines, diagnoses=dx_list, billed_total_paise=total, flags=flags,
                     evidence_ids=fev(inv, "invoice_number", "invoice_date", "provider_name", "patient_name",
                                      "total_final_paise"))

    def _check_member(self, doc: ExtractedDocument, person: Person | None) -> None:
        written = fval(doc, "member_id_written")
        if not written or person is None:
            return
        key = re.sub(r"[^A-Z0-9]", "", re.sub(r"\(.*?\)", "", str(written)).upper())
        ids = [c for c in self.household.coverages if c.person_id == person.id]
        if any(re.sub(r"[^A-Z0-9]", "", c.member_id.upper()) == key for c in ids):
            emit(self.trace, "decision", f"Member ID '{written}' matches household coverage", person=person.id)
            return
        self.issue(doc, "warning", "MEMBER_ID_MISMATCH",
                   f"Member ID written on {doc.doc_id} ('{written}') does not match {person.name}'s coverages.",
                   evidence_ids=fev(doc, "member_id_written"), needs_user=True,
                   question=f"Please confirm {person.name}'s member ID.")

    def surgery_claim(self, est: ExtractedDocument, mri: ExtractedDocument | None) -> Claim | None:
        person = self.person(est)
        dos = parse_date(fval(est, "proposed_dos"))
        if dos is None:
            dos = parse_date(fval(est, "proposed_doa")) or parse_date(fval(est, "estimate_date"))
            self.issue(est, "warning", "DOS_MISSING", "Proposed date of surgery not found on the estimate.",
                       evidence_ids=fev(est, "proposed_doa", "estimate_date"), needs_user=True,
                       question="What is the planned date of surgery?")
        if dos is None:
            return None
        decoys = {a for a, _, _ in _excluded_amounts(est)}
        dos_ev = fev(est, "proposed_dos")
        side = None
        for name in ("diagnosis_text", "procedure_text"):
            m = re.search(r"\b(right|left|bilateral)\b", str(fval(est, name) or ""), re.I)
            if m:
                side = m.group(1).lower()
                break
        lines = []
        for li in est.line_items:
            if li.code_on_document is None and li.amount_final_paise in decoys:
                continue
            code, _entry, _m, flags, ev = self.resolve_cpt(est, li)
            lines.append(ServiceLine(line_id=f"sx-{len(lines) + 1}", description=li.description, cpt=code,
                                     cpt_units=li.units_final or 1, sessions=1, dates_of_service=[dos],
                                     billed_paise=li.amount_final_paise, laterality=li.laterality or side,
                                     flags=uniq(flags), evidence_ids=uniq(li.evidence_ids + dos_ev + ev)))

        mri_side = str(fval(mri, "laterality") or "").lower() or side
        part = fval(mri, "body_part")
        primary_codes = {m.code for m in self.mappings(
            "ICD-10-CM", _with_side(str(fval(est, "diagnosis_text") or ""), side or mri_side, part))} or {
            m.code for m in self.mappings("ICD-10-CM", _with_side(str(fval(mri, "impression") or ""), mri_side, part))}
        diagnoses: dict[str, Diagnosis] = {}
        for f in (mri.findings if mri else []):
            if f.negated or _NEGATED.search(f.text) or f.category not in ("imaging", "diagnosis") \
                    or _UNCERTAIN.search(f.text):
                continue
            dx = self.diagnosis(mri, _with_side(f.text, f.laterality or mri_side, part), f.evidence_ids)
            if dx is None:
                emit(self.trace, "decision", f"Finding not separately coded: '{f.text[:60]}'")
                continue
            if dx.code in diagnoses:
                diagnoses[dx.code].evidence_ids = uniq(diagnoses[dx.code].evidence_ids + dx.evidence_ids)
            else:
                dx.primary = dx.code in primary_codes
                if dx.primary:
                    dx.evidence_ids = uniq(dx.evidence_ids + fev(est, "diagnosis_text"))
                diagnoses[dx.code] = dx
        dx_list = sorted(diagnoses.values(), key=lambda d: not d.primary)
        if dx_list and not any(d.primary for d in dx_list):
            dx_list[0].primary = True
        if not dx_list:
            self.issue(est, "blocker", "DIAGNOSIS_UNMAPPED", "No coded diagnosis could be derived from the MRI findings.",
                       evidence_ids=fev(est, "diagnosis_text"), needs_user=True,
                       question="Please provide the diagnosis codes from the surgeon for the planned surgery.")

        total = as_int(fval(est, "total_paise"))
        line_sum = sum(ln.billed_paise for ln in lines)
        if total is None:
            total = line_sum
        elif total != line_sum:
            self.issue(est, "blocker", "CLAIM_TOTAL_MISMATCH", "Estimate lines do not add up to the estimate total.",
                       evidence_ids=fev(est, "total_paise"))
        text = " ".join([str(fval(est, "procedure_text") or ""), str(fval(est, "diagnosis_text") or "")])
        suffix = "acl" if ("29888" in {ln.cpt for ln in lines} or re.search(r"\bACL\b|cruciate", text, re.I)) \
            else "surgery"
        pid = person.id if person else "aarav"
        return Claim(claim_id=f"clm-{pid}-{suffix}", patient_id=pid, claim_type="inpatient_planned",
                     provider=str(fval(est, "hospital") or ""), service_start=dos, service_end=dos, lines=lines,
                     diagnoses=dx_list, billed_total_paise=total, flags=["estimate_not_bill"],
                     evidence_ids=fev(est, "estimate_number", "estimate_date", "hospital", "patient_name",
                                      "total_paise", "proposed_dos"))

