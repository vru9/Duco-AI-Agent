"""Second-opinion checks: quotes against the PDF text layer, numbers against OCR tokens."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .media import OcrToken

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−"), "-")
_RUN = re.compile(r"\d[\d,.:/\-]*\d|\d")


def normalise(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").translate(_DASHES)
    s = s.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip().lower()


def _alnum(s: str) -> str:
    return re.sub(r"[^0-9a-z]", "", normalise(s))


def quote_in_text(quote: str, text: str) -> bool:
    q, t = normalise(quote), normalise(text)
    if not q:
        return False
    if q in t:
        return True
    qa = _alnum(quote)
    return len(qa) >= 4 and qa in _alnum(text)


def digits(s: str | None) -> str:
    return re.sub(r"\D", "", str(s or ""))


def numeric_runs(s: str, min_digits: int = 3) -> list[str]:
    return [d for d in (digits(r) for r in _RUN.findall(s or "")) if len(d) >= min_digits]


def _near(a: str, b: str) -> bool:
    return len(a) == len(b) and 0 < sum(x != y for x, y in zip(a, b)) <= 2


def _overlaps(bbox, tok: OcrToken, pad: float = 0.04) -> bool:
    x0, y0, x1, y1 = bbox
    tx0, ty0, tx1, ty1 = tok.bbox
    return not (tx1 < x0 - pad or tx0 > x1 + pad or ty1 < y0 - pad or ty0 > y1 + pad)


@dataclass
class OcrCheck:
    status: str
    token: OcrToken | None = None
    expected: str = ""
    observed: str = ""


def ocr_check(quote: str, tokens: list[OcrToken], bbox=None) -> OcrCheck:
    """Status is match, conflict (same-length near-miss inside the bbox), absent or na."""
    runs = numeric_runs(quote)
    if not runs:
        if not quote or len(_alnum(quote)) < 4:
            return OcrCheck("na")
        full = _alnum(" ".join(t.text for t in tokens))
        return OcrCheck("match" if _alnum(quote) in full else "absent")
    tok_runs = [(t, numeric_runs(t.text)) for t in tokens]
    matched_tok = None
    for r in runs:
        hit = next((t for t, tr in tok_runs if r in tr or (len(r) >= 5 and r in digits(t.text))), None)
        if hit is None:
            if bbox is not None:
                for t, tr in tok_runs:
                    if _overlaps(bbox, t):
                        near = next((x for x in tr if _near(r, x)), None)
                        if near:
                            return OcrCheck("conflict", t, expected=r, observed=near)
            return OcrCheck("absent", expected=r)
        matched_tok = matched_tok or hit
    return OcrCheck("match", matched_tok, expected=runs[0])


def clean_bbox(b) -> tuple[float, float, float, float] | None:
    if not b or len(b) != 4:
        return None
    try:
        x0, y0, x1, y1 = (min(1.0, max(0.0, float(v))) for v in b)
    except (TypeError, ValueError):
        return None
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)
