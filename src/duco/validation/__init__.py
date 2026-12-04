"""Validation loop, reconciliation and clinical coding (owner: feature/validation-loop).

Contract:
    reconcile(docs, *, ledger, trace, reread) -> tuple[list[ExtractedDocument], list[Issue]]
        reread: callable(doc_id, page, question, bbox) -> ExtractedValue  (wraps intake.reread_region)
    build_claims(docs, household, *, knowledge, ledger, trace, issues=None) -> list[Claim]
        issues: optional list that collects coding issues; otherwise they are appended to the source doc's issues.
    excluded_costs(docs) -> list[dict]   # handwritten excluded amounts for COBResult.non_claimable_costs
"""
from __future__ import annotations

from .claims import build_claims
from .reconcile import MAX_REREADS, excluded_costs, reconcile

__all__ = ["MAX_REREADS", "build_claims", "excluded_costs", "reconcile"]
