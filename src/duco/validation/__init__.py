"""Validation loop, reconciliation and clinical coding (owner: feature/validation-loop).

Contract:
    reconcile(docs, *, ledger, trace, reread) -> tuple[list[ExtractedDocument], list[Issue]]
        reread: callable(doc_id, page, question, bbox) -> ExtractedValue  (wraps intake.reread_region)
    build_claims(docs, household, *, knowledge, ledger, trace) -> list[Claim]
"""
from __future__ import annotations
from ..contracts import Claim, ExtractedDocument, Household, Issue


def reconcile(docs: list[ExtractedDocument], *, ledger, trace, reread=None) -> tuple[list[ExtractedDocument], list[Issue]]:
    raise NotImplementedError


def build_claims(docs: list[ExtractedDocument], household: Household, *, knowledge, ledger, trace) -> list[Claim]:
    raise NotImplementedError
