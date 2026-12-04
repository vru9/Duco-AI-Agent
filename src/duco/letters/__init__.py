"""Pre-authorisation letters: template facts, evidence-cited narrative, verifier gate, PDF and submission."""
from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import BaseModel, Field

from .. import llm
from ..config import get_settings
from ..contracts import Claim, Coverage, PreAuthLetter, VerificationReport
from ..money import format_inr
from ..verify import FactSet, verify_text

NODE = "letters"
SECTIONS = {
    "clinical_summary": "Clinical summary",
    "medical_necessity": "Medical necessity",
    "conservative_management": "Conservative management to date",
}

_env = Environment(loader=FileSystemLoader(Path(__file__).parent), autoescape=select_autoescape(["html", "j2"]),
                   trim_blocks=True, lstrip_blocks=True)


class NarrativeSentence(BaseModel):
    section: Literal["clinical_summary", "medical_necessity", "conservative_management"]
    text: str
    evidence_ids: list[str] = Field(default_factory=list, description="Whitelist ids that support this sentence")


class Narrative(BaseModel):
    sentences: list[NarrativeSentence]


@dataclass
class EvidenceItem:
    id: str
    text: str
    kind: str
    evidence_ids: list[str] = field(default_factory=list)


def idempotency_key(plan_id: str, member_id: str, cpts: list[str], dos: date | str) -> str:
    dos_s = dos.isoformat() if isinstance(dos, date) else str(dos)
    return hashlib.sha256(f"{plan_id}|{member_id}|{','.join(sorted(cpts))}|{dos_s}".encode()).hexdigest()


def _fmt_date(d: date | None) -> str:
    return d.strftime("%d-%b-%Y") if d else "Not stated"


def _parse_date(v: Any) -> date | None:
    if isinstance(v, date):
        return v
    if isinstance(v, str):
        try:
            return date.fromisoformat(v.strip()[:10])
        except ValueError:
            return None
    return None


def _doc(ctx, doc_type: str, patient_name: str):
    for d in ctx.documents:
        if d.doc_type != doc_type:
            continue
        pn = d.fields.get("patient_name")
        if pn and isinstance(pn.value, str) and pn.value.strip().lower() != patient_name.lower():
            continue
        return d
    return None


def _field(doc, *keys: str) -> Any:
    if doc is None:
        return None
    for k in keys:
        ev = doc.fields.get(k)
        if ev is not None and ev.value not in (None, ""):
            return ev.value
    return None


def build_whitelist(ctx, claim: Claim, patient_name: str) -> list[EvidenceItem]:
    items: list[EvidenceItem] = []
    counts: dict[str, int] = {}

    def add(prefix: str, text: str, kind: str, ev: list[str]) -> None:
        counts[prefix] = counts.get(prefix, 0) + 1
        items.append(EvidenceItem(f"{prefix}-{counts[prefix]}", text.strip(), kind, list(ev)))

    mri = _doc(ctx, "radiology_report", patient_name)
    if mri is not None:
        kinds = {"imaging": ("mri", "imaging"), "diagnosis": ("mri", "imaging"), "exam_sign": ("exam", "exam_sign"),
                 "history": ("hx", "history"), "other": ("tx", "management")}
        for f in mri.findings:
            if f.negated:
                continue
            prefix, kind = kinds.get(f.category, ("mri", "imaging"))
            add(prefix, f.text, kind, f.evidence_ids)
    est = _doc(ctx, "surgical_estimate", patient_name)
    if est is not None:
        graft = est.fields.get("graft")
        if graft is not None and graft.value:
            add("est", f"Graft: {graft.value}", "estimate", graft.evidence_ids)
        for li in est.line_items:
            add("est", li.description + (f" ({li.laterality})" if li.laterality else ""), "estimate", li.evidence_ids)
    if not any(i.kind == "imaging" for i in items):
        for dx in claim.diagnoses:
            add("mri", dx.description, "imaging", dx.evidence_ids)
    if not any(i.kind == "estimate" for i in items):
        for ln in claim.lines:
            add("est", ln.description + (f" ({ln.laterality})" if ln.laterality else ""), "estimate", ln.evidence_ids)
    return items


_SYSTEM = """You draft the narrative sections of a pre-authorisation / medical-necessity letter written by a treating
orthopaedic surgeon to an Indian health insurer's pre-authorisation desk.

Rules:
- Write only from the EVIDENCE list. Every sentence must cite one or more evidence ids from that list in evidence_ids.
- Never state amounts, dates, percentages, member or policy numbers, CPT codes or ICD codes; the letter template
  already prints them. Do not mention insurers or plans.
- Do not add diagnoses, test results or treatments that are not in the evidence. Negated findings are excluded.
- Sections: clinical_summary (2-4 sentences), medical_necessity (2-4 sentences explaining why surgery is needed now),
  conservative_management (1-3 sentences, only what the evidence shows was advised or tried).
- Formal, concise, clinical British/Indian English."""


def _ask_narrative(*, letter_id: str, claim: Claim, patient: str, whitelist: list[EvidenceItem],
                   feedback: list[str], trace) -> Narrative:
    payload = {
        "patient": patient,
        "procedures": [ln.description + (f" ({ln.laterality})" if ln.laterality else "") for ln in claim.lines],
        "evidence": [{"id": i.id, "kind": i.kind, "text": i.text} for i in whitelist],
    }
    content = "EVIDENCE AND CASE (JSON):\n" + json.dumps(payload, indent=1, ensure_ascii=False)
    if feedback:
        content += ("\n\nYour previous draft was rejected by the fact checker. These items are not supported by the "
                    "claim file and must not appear again:\n- " + "\n- ".join(feedback))
    return llm.parse(Narrative, content, system=_SYSTEM, trace=trace, node=NODE,
                     purpose=f"letter narrative {letter_id}", effort="medium", max_tokens=6000)


def _cited_only(narrative: Narrative, allowed: set[str], trace, letter_id: str) -> list[NarrativeSentence]:
    kept, rejected = [], []
    for s in narrative.sentences:
        if s.evidence_ids and set(s.evidence_ids) <= allowed and s.text.strip():
            kept.append(s)
        else:
            rejected.append({"text": s.text, "evidence_ids": s.evidence_ids})
    if rejected and trace:
        trace.emit(NODE, "validation_fail", f"{letter_id}: rejected {len(rejected)} sentence(s) citing ids outside "
                   "the evidence whitelist", letter_id=letter_id, rejected=rejected)
    return kept


def _body_text(html: str) -> str:
    m = re.search(r"<body[^>]*>(.*)</body>", html, re.S | re.I)
    body = m.group(1) if m else html
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", body, flags=re.S | re.I)
    body = re.sub(r"<(br|/p|/div|/tr|/li|/h\d)[^>]*>", "\n", body, flags=re.I)
    body = re.sub(r"</t[dh]>", " | ", body, flags=re.I)
    return html_lib.unescape(re.sub(r"<[^>]+>", " ", body))


class _LetterBuilder:
    def __init__(self, ctx, claim: Claim, cov: Coverage, role: str, letter_date: date):
        self.ctx, self.claim, self.cov, self.role, self.letter_date = ctx, claim, cov, role, letter_date
        people = {p.id: p for p in ctx.household.people}
        self.patient = people[claim.patient_id]
        self.policyholder = people.get(cov.policyholder_id)
        self.plan = ctx.plans.get(cov.plan_id)
        self.cob_claim = next((c for c in ctx.cob.claims if c.claim_id == claim.claim_id), None) if ctx.cob else None
        self.other_cov = next((c for c in ctx.household.coverages
                               if c.person_id == claim.patient_id and c.plan_id != cov.plan_id), None)
        self.est = _doc(ctx, "surgical_estimate", self.patient.name)
        self.letter_id = f"pa-{claim.claim_id}-{cov.plan_id}"
        self.cpts = [ln.cpt for ln in claim.lines if ln.cpt]
        self.dos = _parse_date(_field(self.est, "dos", "date_of_surgery", "planned_dos")) or claim.service_start
        self.doa = _parse_date(_field(self.est, "doa", "date_of_admission", "planned_doa"))

    @property
    def plan_name(self) -> str:
        return self.plan.name if self.plan else self.cov.plan_id

    @property
    def subject(self) -> str:
        proc = " and ".join(ln.description for ln in self.claim.lines)
        kind = "Pre-authorisation request" if self.role == "primary" else "Secondary (COB) pre-authorisation request"
        return f"{kind}: {proc} for {self.patient.name}, Member ID {self.cov.member_id}"

    def _cob_lines(self) -> list[str]:
        lines = []
        oc = self.other_cov
        if oc:
            other_plan = self.ctx.plans.get(oc.plan_id)
            rel = "as policyholder" if oc.relationship == "self" else "as dependent spouse"
            lines.append(f"Other coverage: {oc.insurer}, {other_plan.name if other_plan else oc.plan_id}, "
                         f"Member ID {oc.member_id} ({rel}).")
        else:
            lines.append("Other coverage: none declared.")
        cc = self.cob_claim
        if cc:
            lines.append(f"Order of benefits: {cc.primary.insurer} is primary; {cc.secondary.insurer} is secondary.")
            rule = cc.order_rule + (f" ({', '.join(cc.order_rule_refs)})" if cc.order_rule_refs else "")
            lines.append(f"Rule applied: {rule}")
            if self.role == "primary":
                lines.append(f"This request is for primary benefits. The balance will be submitted to "
                             f"{cc.secondary.insurer} as secondary payer.")
            else:
                balance = cc.billed_paise - cc.primary.paid_paise
                lines.append(f"COB notification: {cc.primary.insurer} has been asked to pre-authorise as primary "
                             f"(estimated primary payment {format_inr(cc.primary.paid_paise)}). We request your "
                             f"secondary benefit on the remaining balance of {format_inr(balance)}.")
        return lines

    def _procedures(self) -> list[dict]:
        req = {(r.plan_id, r.cpt): r for r in self.ctx.preauth_requirements if r.claim_id == self.claim.claim_id}
        rows = []
        for ln in self.claim.lines:
            r = req.get((self.cov.plan_id, ln.cpt))
            pre = ("Required" + (f" ({', '.join(r.rule_refs)})" if r.rule_refs else "")) if r and r.required else (
                "Not required" if r else "Not stated")
            rows.append({"cpt": ln.cpt or "-", "description": ln.description,
                         "laterality": (ln.laterality or "-").capitalize(), "preauth": pre,
                         "amount": format_inr(ln.billed_paise)})
        return rows

    def _admission(self) -> list[tuple[str, str]]:
        los = _field(self.est, "expected_los_days", "los_days", "los")
        rows = [("Planned date of admission", _fmt_date(self.doa)),
                ("Planned date of surgery", _fmt_date(self.dos)),
                ("Expected length of stay", f"{los} days" if los not in (None, "") else "Not stated"),
                ("Room category", str(_field(self.est, "room_category", "room") or "Not stated").capitalize()),
                ("Anaesthesia", str(_field(self.est, "anaesthesia", "anesthesia") or "Not stated").capitalize()),
                ("Admission type", "Planned / elective")]
        return rows

    def _attachments(self) -> list[str]:
        out = []
        for d in self.ctx.documents:
            if d.doc_type == "radiology_report":
                out.append(f"MRI report with referral and clinical examination note ({d.file})")
            elif d.doc_type == "surgical_estimate":
                out.append(f"Pre-operative cost estimate from the treating hospital ({d.file})")
        out.append(f"Copy of {self.cov.insurer} member card ({self.cov.member_id})")
        if self.other_cov:
            out.append(f"Copy of {self.other_cov.insurer} member card ({self.other_cov.member_id})")
        if self.role == "secondary" and self.cob_claim:
            out.append(f"{self.cob_claim.primary.insurer} pre-authorisation decision (to follow on receipt)")
        out.append("Patient identity proof and signed consent")
        return out

    def render(self, sentences: list[NarrativeSentence] | None, findings: list[EvidenceItem] | None) -> str:
        surgeon = _field(self.est, "surgeon", "treating_surgeon") or "Treating Surgeon"
        hospital = _field(self.est, "hospital", "provider") or self.claim.provider
        rel = "Self (policyholder)" if self.cov.relationship == "self" else "Spouse (dependent)"
        narrative = []
        for key, title in SECTIONS.items():
            ss = [s for s in (sentences or []) if s.section == key]
            if ss:
                narrative.append({"title": title, "sentences": ss})
        proc = " and ".join(ln.description.lower() for ln in self.claim.lines)
        opening = (f"We request {'pre-authorisation' if self.role == 'primary' else 'secondary pre-authorisation'} "
                   f"for planned {proc} for our patient {self.patient.name}, insured under your {self.plan_name}.")
        return _env.get_template("letter.html.j2").render(
            subject=self.subject, letter_id=self.letter_id, reference=f"PA/{self.claim.claim_id}/{self.cov.plan_id}",
            letter_date=_fmt_date(self.letter_date), role_label=f"{self.role.capitalize()} payer",
            insurer=self.cov.insurer, plan_name=self.plan_name, hospital=hospital, surgeon=surgeon,
            department="Arthroscopy & Sports Medicine", opening=opening,
            patient_name=self.patient.name, patient_sex={"M": "Male", "F": "Female"}.get(self.patient.sex),
            member_id=self.cov.member_id,
            policyholder_name=self.policyholder.name if self.policyholder else self.cov.policyholder_id,
            relationship=rel, cob_lines=self._cob_lines(),
            diagnoses=self.claim.diagnoses, procedures=self._procedures(),
            total=format_inr(self.claim.billed_total_paise), admission=self._admission(),
            narrative=narrative, findings=findings, attachments=self._attachments(),
            closing="We confirm the above is accurate to the best of our knowledge and request an early decision "
                    "so that surgery can proceed as planned.",
        )

    def payload(self, html: str) -> dict:
        return {
            "letter_id": self.letter_id, "claim_id": self.claim.claim_id, "role": self.role,
            "patient_name": self.patient.name, "member_id": self.cov.member_id, "plan_id": self.cov.plan_id,
            "cpts": self.cpts, "icd10": [d.code for d in self.claim.diagnoses],
            "doa": self.doa.isoformat() if self.doa else None, "dos": self.dos.isoformat(),
            "estimated_amount_paise": self.claim.billed_total_paise,
            "other_coverage": ({"insurer": self.other_cov.insurer, "member_id": self.other_cov.member_id}
                               if self.other_cov else None),
            "subject": self.subject, "letter_html": html,
        }


def _role(ctx, claim: Claim, cov: Coverage) -> str:
    cc = next((c for c in ctx.cob.claims if c.claim_id == claim.claim_id), None) if ctx.cob else None
    if cc:
        return "primary" if cc.primary.plan_id == cov.plan_id else "secondary"
    return "primary" if cov.relationship == "self" else "secondary"


def _emit(trace, kind: str, msg: str, **data) -> None:
    if trace:
        trace.emit(NODE, kind, msg, **data)


def _compose(b: _LetterBuilder, whitelist: list[EvidenceItem], facts: FactSet, trace,
             settings) -> tuple[str, VerificationReport, list[str]]:
    allowed = {i.id for i in whitelist}
    attempts, feedback, sentences, report = 0, [], None, None
    degraded = not llm.available()
    if degraded:
        _emit(trace, "degraded", f"{b.letter_id}: LLM unavailable, deterministic letter with verbatim findings")
    while not degraded and attempts < 1 + settings.max_verifier_attempts:
        attempts += 1
        try:
            narrative = _ask_narrative(letter_id=b.letter_id, claim=b.claim, patient=b.patient.name,
                                       whitelist=whitelist, feedback=feedback, trace=trace)
        except Exception as e:
            degraded = True
            _emit(trace, "degraded", f"{b.letter_id}: narrative unavailable ({type(e).__name__}); "
                  "using deterministic letter with verbatim findings")
            break
        sentences = _cited_only(narrative, allowed, trace, b.letter_id)
        report = verify_text(_body_text(b.render(sentences, None)), facts)
        if report.passed:
            _emit(trace, "verifier_pass", f"{b.letter_id}: all {report.claims_checked} facts supported",
                  letter_id=b.letter_id, attempt=attempts, claims_checked=report.claims_checked)
            break
        feedback = sorted({f"{u.kind}: {u.value}" for u in report.unsupported})
        _emit(trace, "verifier_fail", f"{b.letter_id}: {len(report.unsupported)} unsupported claim(s) on attempt "
              f"{attempts}", letter_id=b.letter_id, attempt=attempts,
              unsupported=[u.model_dump() for u in report.unsupported])

    findings = None
    if degraded:
        sentences = None
        findings = []
        for item in whitelist:
            if verify_text(item.text, facts).passed:
                findings.append(item)
            else:
                _emit(trace, "verifier_fail", f"{b.letter_id}: dropped unverifiable finding {item.id}",
                      letter_id=b.letter_id, dropped=item.text)
    elif report is not None and not report.passed and sentences:
        dropped = [s for s in sentences if not verify_text(s.text, facts).passed]
        sentences = [s for s in sentences if s not in dropped]
        _emit(trace, "verifier_fail", f"{b.letter_id}: dropped {len(dropped)} sentence(s) after "
              f"{attempts} attempt(s)", letter_id=b.letter_id,
              dropped=[{"section": s.section, "text": s.text} for s in dropped])

    html = b.render(sentences, findings)
    final = verify_text(_body_text(html), facts)
    if final.passed and (report is None or not report.passed):
        _emit(trace, "verifier_pass", f"{b.letter_id}: all {final.claims_checked} facts supported",
              letter_id=b.letter_id, attempt=max(attempts, 1), claims_checked=final.claims_checked)
    elif not final.passed:
        _emit(trace, "verifier_fail", f"{b.letter_id}: letter blocked, unsupported facts remain",
              letter_id=b.letter_id, unsupported=[u.model_dump() for u in final.unsupported])
    final.attempts = max(attempts, 1)
    cited = sorted({ev for s in (sentences or []) for i in whitelist if i.id in s.evidence_ids for ev in i.evidence_ids}
                   | {ev for i in (findings or []) for ev in i.evidence_ids})
    return html, final, cited


def generate_letters(ctx, *, gateway, ledger, trace, out_dir) -> list[PreAuthLetter]:
    settings = get_settings()
    out = Path(out_dir) / "letters"
    out.mkdir(parents=True, exist_ok=True)
    letter_date = date.today()
    facts = FactSet.from_context(ctx)
    facts.dates.add(letter_date)

    letters: list[PreAuthLetter] = []
    builders: list[_LetterBuilder] = []
    for claim in ctx.claims:
        if not any(r.required and r.claim_id == claim.claim_id for r in ctx.preauth_requirements):
            continue
        covs = [c for c in ctx.household.coverages if c.person_id == claim.patient_id]
        covs.sort(key=lambda c: _role(ctx, claim, c) != "primary")
        people = {p.id: p.name for p in ctx.household.people}
        for cov in covs:
            b = _LetterBuilder(ctx, claim, cov, _role(ctx, claim, cov), letter_date)
            whitelist = build_whitelist(ctx, claim, people[claim.patient_id])
            html, report, cited = _compose(b, whitelist, facts, trace, settings)
            (out / f"{b.letter_id}.html").write_text(html, encoding="utf-8")
            evidence = sorted(set(claim.evidence_ids) | {e for d in claim.diagnoses for e in d.evidence_ids}
                              | {e for ln in claim.lines for e in ln.evidence_ids} | set(cited)
                              | {e for r in ctx.preauth_requirements
                                 if r.claim_id == claim.claim_id and r.plan_id == cov.plan_id for e in r.evidence_ids})
            letters.append(PreAuthLetter(
                letter_id=b.letter_id, plan_id=cov.plan_id, insurer=cov.insurer, role=b.role,  # type: ignore[arg-type]
                patient_id=claim.patient_id, claim_id=claim.claim_id, subject=b.subject, html=html,
                evidence_ids=evidence, verification=report, status="ready" if report.passed else "blocked"))
            builders.append(b)

    try:
        from .pdf import html_to_pdf
        done = set(html_to_pdf([(out / f"{l.letter_id}.html", out / f"{l.letter_id}.pdf") for l in letters]))
        for l in letters:
            p = out / f"{l.letter_id}.pdf"
            l.pdf_path = str(p) if p in done else None
    except Exception as e:
        _emit(trace, "degraded", f"PDF rendering unavailable ({type(e).__name__}: {e}); HTML letters only")

    for letter, b in zip(letters, builders):
        if letter.status != "ready" or gateway is None:
            continue
        key = idempotency_key(b.cov.plan_id, b.cov.member_id, b.cpts, b.dos)
        try:
            sub = gateway.submit_preauth(b.cov.plan_id, b.payload(letter.html), key)
        except Exception as e:
            _emit(trace, "error", f"{letter.letter_id}: submission failed ({type(e).__name__})", letter_id=letter.letter_id)
            sub = None
        if sub is None:
            letter.status = "draft_not_submitted"
            _emit(trace, "fallback", f"{letter.letter_id}: insurer unavailable, kept as draft", letter_id=letter.letter_id)
            continue
        letter.status = "submitted"
        letter.submission = sub
        if ledger is not None:
            letter.evidence_ids.append(ledger.add(kind="api", source=f"{b.cov.insurer} submit_preauth",
                                                  quote=f"reference {sub.reference_id}", method="api",
                                                  detail={"idempotency_key": key, "status": sub.status}))
        _emit(trace, "tool_call", f"{letter.letter_id}: submitted to {b.cov.insurer} ({sub.reference_id})",
              letter_id=letter.letter_id, reference_id=sub.reference_id, idempotency_key=key)
    return letters


__all__ = ["generate_letters", "idempotency_key", "build_whitelist", "Narrative", "NarrativeSentence"]
