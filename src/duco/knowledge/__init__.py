"""Verified reference knowledge with sources (owner: feature/evidence-pack).

Contract:
    load() -> Knowledge   # codes (CPT/ICD-10-CM), NCCI pairs, timed-unit rules, regulations; each with url + excerpt
"""
from __future__ import annotations


def load():
    raise NotImplementedError
