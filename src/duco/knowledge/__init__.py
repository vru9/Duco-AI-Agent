"""Verified reference knowledge (codes, NCCI pairs, timed units, regulations) loaded from data/knowledge."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml

from duco.config import get_settings
from duco.contracts import (
    CodeEntry,
    CodePairEdit,
    DescriptionMapping,
    Knowledge,
    RegulationEntry,
    TimedUnitRule,
)

__all__ = ["load", "map_description", "map_descriptions"]


def _read(directory: Path, name: str) -> list[dict]:
    file = directory / name
    if not file.exists():
        return []
    data = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
    key = name.removesuffix(".yaml")
    items = data.get(key, []) if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError(f"{file}: expected a list under '{key}'")
    return items


@lru_cache(maxsize=8)
def _load(directory: str) -> Knowledge:
    base = Path(directory)
    codes: dict[str, CodeEntry] = {}
    for raw in _read(base, "codes.yaml"):
        entry = CodeEntry.model_validate(raw)
        key = f"{entry.system}:{entry.code}"
        if key in codes:
            raise ValueError(f"duplicate code entry {key}")
        codes[key] = entry

    regulations: dict[str, RegulationEntry] = {}
    for raw in _read(base, "regulations.yaml"):
        reg = RegulationEntry.model_validate(raw)
        if reg.id in regulations:
            raise ValueError(f"duplicate regulation {reg.id}")
        regulations[reg.id] = reg

    kb = Knowledge(
        codes=codes,
        code_pairs=[CodePairEdit.model_validate(r) for r in _read(base, "code_pairs.yaml")],
        timed_units=[TimedUnitRule.model_validate(r) for r in _read(base, "timed_units.yaml")],
        description_map=[DescriptionMapping.model_validate(r) for r in _read(base, "description_map.yaml")],
        regulations=regulations,
    )
    for m in kb.description_map:
        re.compile(m.pattern)
        if kb.code(m.system, m.code) is None:
            raise ValueError(f"description_map points to unknown code {m.system}:{m.code}")
    return kb


def load(path: str | Path | None = None) -> Knowledge:
    directory = Path(path) if path is not None else get_settings().knowledge_dir
    return _load(str(directory.resolve()))


@lru_cache(maxsize=256)
def _compiled(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE | re.DOTALL)


def map_descriptions(text: str, system: str, kb: Knowledge | None = None) -> list[CodeEntry]:
    kb = kb or load()
    found: list[CodeEntry] = []
    for m in kb.description_map:
        if m.system != system or not _compiled(m.pattern).search(text or ""):
            continue
        entry = kb.code(m.system, m.code)
        if entry is not None and entry not in found:
            found.append(entry)
    return found


def map_description(text: str, system: str, kb: Knowledge | None = None) -> CodeEntry | None:
    """First matching code in description_map order (more specific patterns are listed first)."""
    found = map_descriptions(text, system, kb)
    return found[0] if found else None
