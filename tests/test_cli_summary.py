"""The `duco run` summary leads with the cheaper claim order when there is one."""

from __future__ import annotations

from duco.cli import _summary
from duco.contracts import RunResult
from duco.web.app import EXAMPLE_DIR


def _golden() -> RunResult:
    return RunResult.model_validate_json((EXAMPLE_DIR / "run.json").read_text(encoding="utf-8"))


def test_summary_shows_recommendation_when_a_cheaper_order_exists():
    text = _summary(_golden(), pending=0)
    assert ">> Recommendation: claim clm-priya-pt (Priya) from plan_b (Insurer2) first. Household pays ₹0 instead of ₹4,200." in text


def test_summary_omits_recommendation_when_already_optimal():
    run = _golden()
    best = next(s for s in run.cob.scenarios if s.recommended)
    for claim in run.cob.claims:
        claim.order = best.claim_orders[claim.claim_id]
    run.cob.household_oop_paise = best.household_oop_paise
    assert "Recommendation" not in _summary(run, pending=0)
