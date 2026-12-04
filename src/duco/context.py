"""OutputContext: everything output generators (letters, briefing, dashboard) may state facts from."""
from __future__ import annotations

from pydantic import BaseModel, Field

from .contracts import COBResult, Claim, ExtractedDocument, Household, PlanSchedule, PreAuthRequirement


class OutputContext(BaseModel):
    household: Household
    plans: dict[str, PlanSchedule]
    documents: list[ExtractedDocument] = Field(default_factory=list)
    claims: list[Claim]
    cob: COBResult
    preauth_requirements: list[PreAuthRequirement] = Field(default_factory=list)
