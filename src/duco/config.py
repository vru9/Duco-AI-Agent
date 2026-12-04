"""Runtime settings. Secrets come from the project's .env (never committed)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env", override=False)


@dataclass(frozen=True)
class Settings:
    root: Path = ROOT
    inputs_dir: Path = ROOT / "data" / "inputs"
    plans_dir: Path = ROOT / "data" / "plans"
    knowledge_dir: Path = ROOT / "data" / "knowledge"
    runs_dir: Path = ROOT / "out" / "runs"
    model: str = "claude-opus-5-5"
    # .env uses CLAUDE_API / SARVAM_API; standard names are accepted too.
    anthropic_api_key: str | None = field(
        default_factory=lambda: os.getenv("CLAUDE_API") or os.getenv("ANTHROPIC_API_KEY"))
    sarvam_api_key: str | None = field(
        default_factory=lambda: os.getenv("SARVAM_API") or os.getenv("SARVAM_API_KEY"))
    insurer1_url: str = os.getenv("DUCO_INSURER1_URL", "http://127.0.0.1:8101")
    insurer2_url: str = os.getenv("DUCO_INSURER2_URL", "http://127.0.0.1:8102")
    # Fault injection profile for the mock insurer APIs: "off" | "demo" | "chaos"
    fault_profile: str = os.getenv("DUCO_FAULT_PROFILE", "demo")
    max_reextract_attempts: int = 2
    max_verifier_attempts: int = 2


def get_settings() -> Settings:
    return Settings()
