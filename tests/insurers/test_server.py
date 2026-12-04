from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from duco.contracts import Accumulator, PlanSchedule
from duco.insurers.server import create_app


@pytest.fixture
def c1() -> TestClient:
    return TestClient(create_app("insurer1", profile="off"))


@pytest.fixture
def c2() -> TestClient:
    return TestClient(create_app("insurer2", profile="off"))


def test_health(c1, c2):
    assert c1.get("/health").json()["plan_id"] == "plan_a"
    assert c2.get("/health").json()["plan_id"] == "plan_b"


def test_plan_endpoint_serves_yaml_schedule(c1, c2):
    body = c2.get("/v1/plans/plan_b").json()
    assert body["response_id"] and body["served_at"]
    plan = PlanSchedule.model_validate(body)
    assert plan.deductible == {"individual_inr": 20000}
    assert c1.get("/v1/plans/plan_b").status_code == 404


def test_eligibility_and_accumulators(c1, c2):
    elig = c1.get("/v1/members/INS1-GMC-448812-02/eligibility").json()
    assert elig["active"] is True and elig["relationship"] == "spouse"
    assert elig["coverage"]["person_id"] == "aarav"
    acc = c1.get("/v1/members/INS1-GMC-448812-01/accumulators").json()
    assert Accumulator.model_validate(acc).deductible_met_paise == 400000
    assert c2.get("/v1/members/INS1-GMC-448812-01/eligibility").status_code == 404


def test_preauth_requirements_cite_clauses(c2):
    body = c2.post("/v1/preauth/requirements", json={"claim_id": "clm-aarav-acl", "cpts": ["29888", "97110", "12345"]}).json()
    rows = {r["cpt"]: r for r in body["requirements"]}
    assert rows["29888"]["required"] is True and rows["29888"]["clause_id"] == "plan_b.sob.8.2"
    assert "pre-authorisation" in rows["29888"]["clause_text"]
    assert rows["97110"]["required"] is False
    assert body["not_listed"] == ["12345"]


def test_preauth_requires_idempotency_key_and_dedupes(c1):
    payload = {"claim_id": "clm-aarav-acl", "cpts": ["29888"]}
    assert c1.post("/v1/preauth", json=payload).status_code == 400
    first = c1.post("/v1/preauth", json=payload, headers={"Idempotency-Key": "k-1"}).json()
    again = c1.post("/v1/preauth", json=payload, headers={"Idempotency-Key": "k-1"}).json()
    assert first["status"] == "received"
    assert again["reference_id"] == first["reference_id"] and again["replayed"] is True
    assert c1.post("/v1/preauth", json={"claim_id": "other", "cpts": ["1"]},
                   headers={"Idempotency-Key": "k-1"}).status_code == 409
    assert c1.get(f"/v1/preauth/{first['reference_id']}").json()["reference_id"] == first["reference_id"]
    assert c1.get("/v1/preauth/nope").status_code == 404
    pended = c1.post("/v1/preauth", json={"note": "x"}, headers={"Idempotency-Key": "k-2"}).json()
    assert pended["status"] == "pended"


def test_demo_profile_faults_fire_once():
    c1 = TestClient(create_app("insurer1", profile="demo"))
    c2 = TestClient(create_app("insurer2", profile="demo"))
    assert c2.get("/v1/plans/plan_b").status_code == 503
    assert c2.get("/v1/plans/plan_b").status_code == 200
    req = {"claim_id": "c", "cpts": ["29888"]}
    r = c1.post("/v1/preauth/requirements", json=req)
    assert r.status_code == 429 and r.headers["Retry-After"] == "1"
    assert c1.post("/v1/preauth/requirements", json=req).status_code == 200
    bad = c1.get("/v1/members/INS1-GMC-448812-01/accumulators")
    with pytest.raises(ValueError):
        bad.json()
    assert c1.get("/v1/members/INS1-GMC-448812-01/accumulators").json()["plan_id"] == "plan_a"
    assert c1.post("/admin/faults/reset").json()["reset"] is True
    assert c1.post("/v1/preauth/requirements", json=req).status_code == 429


def test_chaos_profile_is_seeded():
    def statuses(seed: int) -> list[int]:
        c = TestClient(create_app("insurer1", profile="chaos", seed=seed))
        c.app.state.faults.latency_s = lambda: 0.0
        return [c.get("/v1/plans/plan_a").status_code for _ in range(30)]

    a, b = statuses(3), statuses(3)
    assert a == b
    assert any(s in (429, 503) for s in a) and 200 in a
