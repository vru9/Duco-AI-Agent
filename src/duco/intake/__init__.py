"""Intake & multi-modal extraction (owner: feature/intake-agent).

Contract:
    extract_all(inputs_dir, *, ledger, trace) -> list[ExtractedDocument]
    extract_document(path, *, ledger, trace) -> ExtractedDocument
    reread_region(path, *, page, question, bbox=None, ledger, trace) -> ExtractedValue
"""
from __future__ import annotations
from pathlib import Path
from ..contracts import ExtractedDocument, ExtractedValue


def extract_all(inputs_dir: Path, *, ledger, trace) -> list[ExtractedDocument]:
    raise NotImplementedError


def extract_document(path: Path, *, ledger, trace) -> ExtractedDocument:
    raise NotImplementedError


def reread_region(path: Path, *, page: int, question: str, bbox=None, ledger, trace) -> ExtractedValue:
    raise NotImplementedError
