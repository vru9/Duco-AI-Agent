"""YAML loaders for plan schedules and the household (tests and offline fallback)."""

from __future__ import annotations

from pathlib import Path

import yaml

from ..contracts import Household, PlanSchedule


def load_plan_yaml(path: str | Path) -> PlanSchedule:
    with open(path, encoding="utf-8") as fh:
        return PlanSchedule.model_validate(yaml.safe_load(fh))


def load_household_yaml(path: str | Path) -> Household:
    with open(path, encoding="utf-8") as fh:
        return Household.model_validate(yaml.safe_load(fh))


def load_plans_dir(directory: str | Path) -> dict[str, PlanSchedule]:
    """Load every ``plan_*.yaml`` in ``directory`` keyed by plan_id."""
    out: dict[str, PlanSchedule] = {}
    for p in sorted(Path(directory).glob("plan_*.yaml")):
        plan = load_plan_yaml(p)
        out[plan.plan_id] = plan
    return out
