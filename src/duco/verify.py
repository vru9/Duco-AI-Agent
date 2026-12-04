"""Claim verifier: blocks any output sentence that states a fact the run cannot support.

Owner of the implementation: feature/preauth-letters. Briefing and dashboard only import it.

Contract:
    FactSet.from_context(ctx: OutputContext) -> FactSet
    verify_text(text: str, facts: FactSet) -> VerificationReport
        extracts amounts (₹ / Rs / INR, Indian grouping, "four lakh fifty thousand"), CPT/ICD codes,
        dates, percentages and person names; every one must be in `facts`.
"""
from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field

from .contracts import VerificationReport


class FactSet(BaseModel):
    amounts_paise: set[int] = Field(default_factory=set)
    codes: set[str] = Field(default_factory=set)
    dates: set[date] = Field(default_factory=set)
    percents: set[int] = Field(default_factory=set)
    names: set[str] = Field(default_factory=set)
    other: set[str] = Field(default_factory=set)

    @classmethod
    def from_context(cls, ctx) -> "FactSet":
        raise NotImplementedError


def verify_text(text: str, facts: FactSet) -> VerificationReport:
    raise NotImplementedError
