from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from duco.cob import load_household_yaml, load_plans_dir
from duco.contracts import Claim, ServiceLine
from duco.money import rupees

ROOT = Path(__file__).resolve().parents[2]
PT_THERAPY_DATES = [date(2026, 11, d) for d in (5, 7, 10, 12, 14, 17, 21, 24, 26, 28)]


def golden_claims() -> list[Claim]:
    pt = Claim(
        claim_id="clm-priya-pt", patient_id="priya", claim_type="outpatient_reimbursement",
        provider="Physio clinic", service_start=date(2026, 11, 3), service_end=date(2026, 11, 28),
        lines=[
            ServiceLine(line_id="pt-1", description="PT evaluation", cpt="97161", cpt_units=1, sessions=1,
                        dates_of_service=[date(2026, 11, 3)], billed_paise=rupees(3000)),
            ServiceLine(line_id="pt-2", description="Therapeutic exercise", cpt="97110", cpt_units=30, sessions=10,
                        dates_of_service=PT_THERAPY_DATES, billed_paise=rupees(24000)),
            ServiceLine(line_id="pt-3", description="Hot pack", cpt="97010", cpt_units=10, sessions=10,
                        dates_of_service=PT_THERAPY_DATES, billed_paise=rupees(3000)),
        ],
        billed_total_paise=rupees(30000),
    )
    acl = Claim(
        claim_id="clm-aarav-acl", patient_id="aarav", claim_type="inpatient_planned",
        provider="Hospital", service_start=date(2026, 12, 15), service_end=date(2026, 12, 15),
        lines=[
            ServiceLine(line_id="acl-1", description="ACL reconstruction", cpt="29888",
                        dates_of_service=[date(2026, 12, 15)], billed_paise=rupees(350000)),
            ServiceLine(line_id="acl-2", description="Meniscectomy", cpt="29881",
                        dates_of_service=[date(2026, 12, 15)], billed_paise=rupees(100000)),
        ],
        billed_total_paise=rupees(450000),
    )
    return [acl, pt]


@pytest.fixture
def claims() -> list[Claim]:
    return golden_claims()


@pytest.fixture
def household():
    return load_household_yaml(ROOT / "data/plans/household.yaml")


@pytest.fixture
def plans():
    return load_plans_dir(ROOT / "data/plans")
