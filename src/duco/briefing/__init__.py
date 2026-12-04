"""Patient audio briefing via Sarvam AI TTS (owner: feature/multi-modal-outputs).

Contract:
    generate_briefings(ctx: OutputContext, *, ledger, trace, out_dir, languages=("en-IN", "hi-IN")) -> list[Briefing]
"""
from __future__ import annotations


def generate_briefings(ctx, *, ledger, trace, out_dir, languages=("en-IN", "hi-IN")):
    raise NotImplementedError
