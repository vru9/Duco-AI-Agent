"""Golden-like fakes for every stage the orchestrator calls."""
from __future__ import annotations

import dataclasses
import threading
import time
from datetime import date

import pytest
import yaml

from duco import briefing, cob, intake, knowledge, letters, validation
from duco.config import get_settings
from duco.contracts import (
    Briefing,
    Claim,
    ClaimCOBResult,
    COBResult,
    ExtractedDocument,
    ExtractedValue,
    Household,
    Knowledge,
    PlanAdjudication,
    PlanSchedule,
    PreAuthLetter,
    PreAuthRequirement,
    ServiceLine,
    VerificationReport,
)
from duco.pipeline import graph as G

SETTINGS = get_settings()


def _yaml(name: str) -> dict:
    return yaml.safe_load((SETTINGS.plans_dir / name).read_text())


class FakeGateway:
    def __init__(self, ledger, trace, settings):
        self.ledger, self.trace = ledger, trace

    def get_household(self) -> Household:
        return Household.model_validate(_yaml("household.yaml"))

    def get_plan(self, plan_id: str) -> PlanSchedule:
        return PlanSchedule.model_validate(_yaml(f"{plan_id}.yaml"))

    def preauth_requirements(self, plan_id, claim_id, cpts):
        return [PreAuthRequirement(plan_id=plan_id, insurer="Insurer1" if plan_id == "plan_a" else "Insurer2",
                                   claim_id=claim_id, cpt=c, required=c in ("29888", "29881"), reason="SOB 9.1")
                for c in cpts]


def make_docs() -> list[ExtractedDocument]:
    return [
        ExtractedDocument(doc_id="pt_invoice", file="priya_pt_invoice.png", doc_type="pt_invoice",
                          media_type="image/png", fields={"total": ExtractedValue(value=3000000)}),
        ExtractedDocument(doc_id="surgeon_estimate", file="surgeon_estimate.jpg", doc_type="surgical_estimate",
                          media_type="image/jpeg", fields={"total": ExtractedValue(value=45000000)}),
    ]


def make_claims() -> list[Claim]:
    return [
        Claim(claim_id="clm-priya-pt", patient_id="priya", claim_type="outpatient_reimbursement", provider="PT clinic",
              service_start=date(2026, 11, 3), service_end=date(2026, 11, 28), billed_total_paise=3000000,
              lines=[ServiceLine(line_id="l1", description="eval", cpt="97161", billed_paise=300000),
                     ServiceLine(line_id="l2", description="exercise", cpt="97110", billed_paise=2400000),
                     ServiceLine(line_id="l3", description="hot pack", cpt="97010", billed_paise=300000)]),
        Claim(claim_id="clm-aarav-acl", patient_id="aarav", claim_type="inpatient_planned", provider="Hospital",
              service_start=date(2026, 12, 15), service_end=date(2026, 12, 15), billed_total_paise=45000000,
              lines=[ServiceLine(line_id="l1", description="ACL", cpt="29888", billed_paise=35000000),
                     ServiceLine(line_id="l2", description="menisc", cpt="29881", billed_paise=10000000)]),
    ]


def _pa(plan_id, role, paid, eligible):
    return PlanAdjudication(plan_id=plan_id, insurer="Insurer1" if plan_id == "plan_a" else "Insurer2", role=role,
                            eligible_paise=eligible, deductible_applied_paise=0, coinsurance_member_paise=0,
                            normal_liability_paise=paid, paid_paise=paid)


def make_cob(mode="standard_cob") -> COBResult:
    return COBResult(mode=mode, household_oop_paise=420000, claims=[
        ClaimCOBResult(claim_id="clm-priya-pt", patient_id="priya", order=["plan_a", "plan_b"], order_rule="policyholder",
                       billed_paise=3000000, primary=_pa("plan_a", "primary", 1680000, 2700000),
                       secondary=_pa("plan_b", "secondary", 900000, 3000000), member_responsibility_paise=420000),
        ClaimCOBResult(claim_id="clm-aarav-acl", patient_id="aarav", order=["plan_b", "plan_a"], order_rule="policyholder",
                       billed_paise=45000000, primary=_pa("plan_b", "primary", 38700000, 45000000),
                       secondary=_pa("plan_a", "secondary", 6300000, 45000000), member_responsibility_paise=0),
    ])


VR = VerificationReport(passed=True, claims_checked=3)


@pytest.fixture
def calls():
    return {}


@pytest.fixture
def settings(tmp_path):
    return dataclasses.replace(SETTINGS, runs_dir=tmp_path / "runs", inputs_dir=SETTINGS.inputs_dir,
                               max_reextract_attempts=2)


@pytest.fixture
def fakes(monkeypatch, calls):
    def count(name):
        calls[name] = calls.get(name, 0) + 1

    def extract_all(inputs_dir, *, ledger, trace):
        count("extract_all")
        docs = make_docs()
        for d in docs:
            ledger.add(kind="document", source=d.file, quote="total")
        return docs

    def extract_document(path, *, ledger, trace):
        count("extract_document")
        return next(d for d in make_docs() if d.file == path.name)

    def reconcile(docs, *, ledger, trace, reread=None):
        count("reconcile")
        return docs, []

    def build_claims(docs, household, *, knowledge, ledger, trace):
        count("build_claims")
        return make_claims()

    def adjudicate(claims, household, plans, *, mode="standard_cob", ledger=None, trace=None, **_):
        count("adjudicate")
        assert set(plans) == {"plan_a", "plan_b"}
        return make_cob(mode)

    def generate_letters(ctx, *, gateway, ledger, trace, out_dir):
        count("letters")
        calls["letters_thread"] = threading.get_ident()
        calls["letters_window"] = (time.perf_counter(), time.sleep(0.4), time.perf_counter())
        return [PreAuthLetter(letter_id=f"L-{p}", plan_id=p, insurer="X", role="primary", patient_id="aarav",
                              claim_id="clm-aarav-acl", subject="pre-auth", html="<p/>", verification=VR,
                              status="ready") for p in ("plan_a", "plan_b")]

    def generate_briefings(ctx, *, ledger, trace, out_dir, languages=("en-IN", "hi-IN")):
        count("briefing")
        calls["briefing_thread"] = threading.get_ident()
        calls["briefing_window"] = (time.perf_counter(), time.sleep(0.4), time.perf_counter())
        return [Briefing(language="en-IN", script="hi", verification=VR, status="text_only")]

    monkeypatch.setattr(G, "start_insurer_services", lambda settings: None)
    monkeypatch.setattr(G, "make_gateway", lambda *, ledger, trace, settings: FakeGateway(ledger, trace, settings))
    monkeypatch.setattr(intake, "extract_all", extract_all)
    monkeypatch.setattr(intake, "extract_document", extract_document)
    monkeypatch.setattr(validation, "reconcile", reconcile)
    monkeypatch.setattr(validation, "build_claims", build_claims)
    monkeypatch.setattr(knowledge, "load", lambda: Knowledge())
    monkeypatch.setattr(cob, "adjudicate", adjudicate)
    monkeypatch.setattr(cob, "cost_flows", lambda result, claims: [])
    monkeypatch.setattr(letters, "generate_letters", generate_letters)
    monkeypatch.setattr(briefing, "generate_briefings", generate_briefings)
    return monkeypatch


def node_ends(run_dir) -> list[str]:
    import json

    evs = [json.loads(line) for line in (run_dir / "trace.jsonl").read_text().splitlines()]
    return [e["node"] for e in evs if e["kind"] == "node_end"]


