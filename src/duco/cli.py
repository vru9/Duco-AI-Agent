"""duco CLI: `duco run` (pipeline) and `duco serve` (dashboard). Owner: feature/orchestrator."""
from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    print("duco: pipeline not wired yet", file=sys.stderr)
    return 1
