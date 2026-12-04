"""Shared helpers for the validation loop: field access, date parsing, issues, trace."""

from __future__ import annotations

import itertools
import re
from datetime import date, datetime
from typing import Any, Iterable

from ..contracts import ExtractedDocument, ExtractedValue, Issue

NODE = "validate"

_issue_counter = itertools.count(1)


def new_issue(severity: str, code: str, message: str, *, evidence_ids: Iterable[str] = (),
              resolution: str | None = None, needs_user: bool = False,
              question: str | None = None) -> Issue:
    return Issue(id=f"val-{next(_issue_counter):04d}", severity=severity, code=code,  # type: ignore[arg-type]
                 message=message, evidence_ids=_uniq(evidence_ids), resolution=resolution,
                 needs_user=needs_user, question=question)


def emit(trace, kind: str, message: str, **data: Any) -> None:
    if trace is not None:
        trace.emit(NODE, kind, message, **data)


def add_evidence(ledger, **kwargs) -> list[str]:
    if ledger is None:
        return []
    return [ledger.add(**kwargs)]


def _uniq(ids: Iterable[str]) -> list[str]:
    seen: dict[str, None] = {}
    for i in ids:
        if i:
            seen.setdefault(i, None)
    return list(seen)


uniq = _uniq


def find_doc(docs: list[ExtractedDocument], *names: str) -> ExtractedDocument | None:
    for d in docs:
        if d.doc_id in names or d.doc_type in names:
            return d
    return None


def fval(doc: ExtractedDocument | None, name: str) -> Any:
    if doc is None:
        return None
    ev = doc.fields.get(name)
    return None if ev is None else ev.value


def fev(doc: ExtractedDocument | None, *names: str) -> list[str]:
    if doc is None:
        return []
    out: list[str] = []
    for n in names:
        ev = doc.fields.get(n)
        if ev is not None:
            out.extend(ev.evidence_ids)
    return _uniq(out)


def as_int(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(round(v))
    s = str(v).strip().replace(",", "")
    m = re.search(r"-?\d+", s)
    return int(m.group()) if m else None


_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d-%b-%Y", "%d %b %Y",
                 "%d-%B-%Y", "%d %B %Y", "%b %d, %Y", "%d/%m/%y")


def parse_date(v: Any) -> date | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if not s:
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        try:
            return date.fromisoformat(m.group(1))
        except ValueError:
            return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def parse_date_list(v: Any) -> list[date]:
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        parts = list(v)
    else:
        parts = re.split(r"[,;\n]+", str(v))
    out = []
    for p in parts:
        d = parse_date(p.strip() if isinstance(p, str) else p)
        if d is not None:
            out.append(d)
    return out


def first_location(ledger, evidence_ids: list[str]) -> tuple[int, tuple | None]:
    if ledger is not None:
        for eid in evidence_ids:
            ev = ledger.get(eid)
            if ev is not None and ev.page:
                return ev.page, ev.bbox
    return 1, None


def norm_name(name: Any) -> str:
    s = str(name or "").lower()
    s = re.sub(r"[^a-z\s]", " ", s)
    toks = [t for t in s.split() if t not in {"mr", "mrs", "ms", "miss", "master", "dr", "smt", "shri"}]
    return " ".join(toks)


def value_of(ev: ExtractedValue | None) -> Any:
    return None if ev is None else ev.value
