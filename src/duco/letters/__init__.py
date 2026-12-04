"""Pre-auth letters + claim verifier (owner: feature/preauth-letters).

Contract:
    generate_letters(ctx: OutputContext, *, gateway, ledger, trace, out_dir) -> list[PreAuthLetter]
    duco.verify.FactSet.from_context(ctx) / duco.verify.verify_text(text, facts) -> VerificationReport
"""
from __future__ import annotations


def generate_letters(ctx, *, gateway, ledger, trace, out_dir):
    raise NotImplementedError
