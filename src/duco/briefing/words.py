"""Spoken-number helpers for TTS (Indian numbering: thousand, lakh, crore)."""
from __future__ import annotations

from datetime import date

from ..money import format_inr

_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
         "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_ORDINAL_ONES = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth",
                 "nine": "ninth", "twelve": "twelfth"}
_MONTHS_HI = ["जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर",
              "नवंबर", "दिसंबर"]


def _below_100(n: int) -> str:
    if n < 20:
        return _ONES[n]
    tens, ones = divmod(n, 10)
    return _TENS[tens] + (f"-{_ONES[ones]}" if ones else "")


def _below_1000(n: int) -> str:
    hundreds, rest = divmod(n, 100)
    parts = []
    if hundreds:
        parts.append(f"{_ONES[hundreds]} hundred")
    if rest:
        parts.append(_below_100(rest))
    return " ".join(parts)


def number_in_words_indian(n: int) -> str:
    """12_34_567 -> 'twelve lakh thirty-four thousand five hundred sixty-seven'."""
    if n == 0:
        return "zero"
    if n < 0:
        return "minus " + number_in_words_indian(-n)
    crore, n = divmod(n, 10_000_000)
    lakh, n = divmod(n, 100_000)
    thousand, n = divmod(n, 1000)
    parts = []
    if crore:
        parts.append(f"{number_in_words_indian(crore)} crore")
    if lakh:
        parts.append(f"{_below_100(lakh)} lakh")
    if thousand:
        parts.append(f"{_below_100(thousand)} thousand")
    if n:
        parts.append(_below_1000(n))
    return " ".join(parts)


def rupees_in_words_indian(paise: int) -> str:
    """38_700_000 -> 'three lakh eighty-seven thousand rupees'."""
    sign = "minus " if paise < 0 else ""
    rupee, p = divmod(abs(paise), 100)
    unit = "rupee" if rupee == 1 else "rupees"
    text = f"{sign}{number_in_words_indian(rupee)} {unit}"
    if p:
        text += f" and {number_in_words_indian(p)} paise"
    return text


def rupees_hindi(paise: int) -> str:
    """Digits with Indian grouping plus 'रुपये'; Sarvam reads these naturally in hi-IN."""
    return f"{format_inr(paise, symbol=False)} रुपये"


def ordinal_in_words(n: int) -> str:
    words = number_in_words_indian(n)
    head, _, last = words.rpartition("-") if "-" in words else ("", "", words)
    if last in _ORDINAL_ONES:
        last = _ORDINAL_ONES[last]
    elif last.endswith("y"):
        last = last[:-1] + "ieth"
    else:
        last += "th"
    return f"{head}-{last}" if head else last


def date_display(d: date) -> str:
    return d.strftime("%d %b %Y").lstrip("0")


def date_spoken(d: date) -> str:
    return f"the {ordinal_in_words(d.day)} of {d.strftime('%B')}"


def date_hindi(d: date) -> str:
    return f"{d.day} {_MONTHS_HI[d.month - 1]}"


def year_spoken(year: int) -> str:
    if 2000 <= year < 2100 and year % 100:
        return f"twenty {_below_100(year % 100)}"
    return number_in_words_indian(year)
