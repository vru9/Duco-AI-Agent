"""Deterministic Coordination-of-Benefits engine (owner: feature/cob-logic).

Contract:
    adjudicate(claims, household, plans, *, mode="standard_cob", ledger, trace) -> COBResult
    cost_flows(cob: COBResult, claims) -> list[CostFlow]
"""
from __future__ import annotations


def adjudicate(claims, household, plans, *, mode="standard_cob", ledger=None, trace=None):
    raise NotImplementedError


def cost_flows(cob, claims):
    raise NotImplementedError
