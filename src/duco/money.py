"""Money helpers. All amounts are integer paise; formatting uses Indian digit grouping."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

PAISE_PER_RUPEE = 100


def rupees(amount: int | str | Decimal) -> int:
    """₹ -> paise. ``rupees(450000) == 45_000_000``."""
    return int((Decimal(str(amount)) * PAISE_PER_RUPEE).to_integral_value(ROUND_HALF_UP))


def pct_of(paise: int, pct: int | Decimal) -> int:
    """``pct`` percent of ``paise``, rounded half-up to the nearest paisa."""
    return int((Decimal(paise) * Decimal(pct) / Decimal(100)).to_integral_value(ROUND_HALF_UP))


def _group_indian(n: int) -> str:
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


def format_inr(paise: int, *, symbol: bool = True, decimals: bool = False) -> str:
    """45_000_000 -> '₹4,50,000' (Indian grouping). Negative values keep a leading minus."""
    sign = "-" if paise < 0 else ""
    paise = abs(paise)
    rupee, p = divmod(paise, PAISE_PER_RUPEE)
    body = _group_indian(rupee) + (f".{p:02d}" if decimals or p else "")
    return f"{sign}{'₹' if symbol else ''}{body}"


_NUM = re.compile(r"(?:₹|rs\.?|inr)?\s*([0-9][0-9,]*)(?:\.(\d{1,2}))?", re.I)


def parse_inr(text: str) -> int | None:
    """'₹4,50,000.00' / 'Rs. 30,000/-' / '3,50,000' -> paise. None if no number."""
    m = _NUM.search(text.replace(" ", " "))
    if not m:
        return None
    whole = int(m.group(1).replace(",", ""))
    frac = int((m.group(2) or "0").ljust(2, "0"))
    return whole * PAISE_PER_RUPEE + frac
