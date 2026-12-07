"""Dashboard API tests."""

from __future__ import annotations

import json
import sys
import threading
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from duco.contracts import RunResult
from duco.web.app import EXAMPLE_DIR, create_app, safe_join


@pytest.fixture(autouse=True)
def _no_password(monkeypatch):
    monkeypatch.delenv("DUCO_PASSWORD", raising=False)


@pytest.fixture
def dirs(tmp_path):
    runs = tmp_path / "runs"
    inputs = tmp_path / "inputs"
    runs.mkdir()
    inputs.mkdir()
    (inputs / "user_query.txt").write_text("hello", encoding="utf-8")
    return runs, inputs


@pytest.fixture
def client(dirs):
    runs, inputs = dirs
    return TestClient(create_app(runs_dir=runs, inputs_dir=inputs))


def _write_run(runs, run_id, status="completed"):
    d = runs / run_id
    d.mkdir()
    (d / "run.json").write_text(json.dumps({"run_id": run_id, "created_at": "2026-12-04T11:00:00Z",
                                            "status": status, "mode": "standard_cob"}), encoding="utf-8")
    (d / "letter.html").write_text("<p>letter</p>", encoding="utf-8")
    return d


def test_latest_falls_back_to_sample(client):
    r = client.get("/api/runs/latest")
    assert r.status_code == 200
    assert r.json()["run_id"] == "sample"
    assert r.json()["cob"]["household_oop_paise"] == 420000
    runs = client.get("/api/runs").json()
    assert [x["id"] for x in runs] == ["sample"] and runs[0]["sample"] is True


def test_latest_prefers_real_run_and_lists_example_last(client, dirs):
    _write_run(dirs[0], "run-1")
    assert client.get("/api/runs/latest").json()["run_id"] == "run-1"
    runs = client.get("/api/runs").json()
    assert [x["id"] for x in runs] == ["run-1", "sample"]
    assert [x["sample"] for x in runs] == [False, True]
    assert client.get("/api/runs/sample").json()["cob"]["household_oop_paise"] == 420000


def test_latest_symlink_not_double_counted(client, dirs):
    d = _write_run(dirs[0], "run-1")
    (dirs[0] / "latest").symlink_to(d, target_is_directory=True)
    assert [x["id"] for x in client.get("/api/runs").json()] == ["run-1", "sample"]


def test_sample_events_stream_terminates(client):
    with client.stream("GET", "/api/runs/sample/events") as r:
        body = "".join(r.iter_text())
    assert "event: trace" in body and body.rstrip().endswith("}") and "event: done" in body


def test_artifact_served_and_traversal_rejected(client, dirs, tmp_path):
    _write_run(dirs[0], "run-1")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    assert client.get("/api/runs/run-1/artifacts/letter.html").text == "<p>letter</p>"
    for bad in ("..%2f..%2fsecret.txt", "%2e%2e/%2e%2e/secret.txt", "..%2F..%2F..%2Fsecret.txt"):
        r = client.get(f"/api/runs/run-1/artifacts/{bad}")
        assert r.status_code in (400, 404), bad
        assert "nope" not in r.text
    assert client.get("/api/runs/..%2f/artifacts/x").status_code in (400, 404)


def test_safe_join_unit(tmp_path):
    base = tmp_path / "run"
    base.mkdir()
    assert safe_join(base, "../secret.txt") is None
    assert safe_join(base, "/etc/passwd") is None
    assert safe_join(base, "a/../../x") is None
    assert safe_join(base, "letters/a.pdf") == (base / "letters/a.pdf").resolve()


def test_inputs_served_and_traversal_rejected(client):
    assert client.get("/api/inputs/user_query.txt").text == "hello"
    assert client.get("/api/inputs/..%2fsecret.txt").status_code in (400, 404)


def test_index_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "<!DOCTYPE html>" in r.text and "DuCO" in r.text


def test_post_run_501_when_pipeline_missing(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "duco.pipeline", types.ModuleType("duco.pipeline"))
    r = client.post("/api/runs", json={"mode": "standard_cob"})
    assert r.status_code == 501
    assert "not wired" in r.json()["detail"]


def test_post_run_501_when_pipeline_not_implemented(client, monkeypatch):
    mod = types.ModuleType("duco.pipeline")

    def run_pipeline(**kwargs):
        raise NotImplementedError("orchestrator pending")

    mod.run_pipeline = run_pipeline
    monkeypatch.setitem(sys.modules, "duco.pipeline", mod)
    r = client.post("/api/runs", json={"mode": "irdai_choice"})
    assert r.status_code == 501
    assert "not implemented" in r.json()["detail"]


def test_post_run_rejects_bad_mode(client):
    assert client.post("/api/runs", json={"mode": "bogus"}).status_code == 422


def test_golden_example_is_valid_and_balanced():
    run = RunResult.model_validate_json((EXAMPLE_DIR / "run.json").read_text(encoding="utf-8"))
    assert run.status == "completed" and run.cob is not None
    for c in run.cob.claims:
        assert c.primary.paid_paise + c.secondary.paid_paise + c.member_responsibility_paise == c.billed_paise
    assert run.cob.household_oop_paise == 420000
    assert sum(1 for s in run.cob.scenarios if s.recommended) == 1
    for flow in run.cost_flows:
        sources = {link.source for link in flow.links}
        targets = {link.target for link in flow.links}
        for node in sources & targets:
            inflow = sum(link.value_paise for link in flow.links if link.target == node)
            outflow = sum(link.value_paise for link in flow.links if link.source == node)
            assert inflow == outflow, (flow.claim_id, node)
    assert len(run.letters) == 2 and {b.status for b in run.briefings} == {"ready"}
    for b in run.briefings:
        assert (EXAMPLE_DIR / b.audio_path).is_file()
    for letter in run.letters:
        assert (EXAMPLE_DIR / letter.pdf_path).is_file()


def test_golden_example_has_no_absolute_local_paths():
    forbidden = (str(Path.home()), "/Users/", "/home/")
    for path in EXAMPLE_DIR.rglob("*"):
        if path.is_file() and path.suffix in {".json", ".jsonl", ".html", ".txt", ".svg"}:
            text = path.read_text(encoding="utf-8")
            assert not any(f in text for f in forbidden), path


def test_example_artifacts_served_for_sample(client):
    wav = client.get("/api/runs/sample/artifacts/briefing/briefing_en-IN.wav")
    assert wav.status_code == 200 and wav.content[:4] == b"RIFF"
    pdf = client.get("/api/runs/sample/artifacts/letters/pa-clm-aarav-acl-plan_b.pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    assert client.get("/api/runs/sample/artifacts/missing.txt").status_code == 404
    for bad in ("..%2f..%2fREADME.md", "%2e%2e/%2e%2e/pyproject.toml", "..%2Frun.json/../../x"):
        r = client.get(f"/api/runs/sample/artifacts/{bad}")
        assert r.status_code in (400, 404), bad
        assert "[project]" not in r.text


def test_example_stays_reachable_once_a_real_run_exists(client, dirs):
    _write_run(dirs[0], "run-1", status="running")
    assert client.get("/api/runs/sample/artifacts/briefing/briefing_en-IN.wav").status_code == 200
    with client.stream("GET", "/api/runs/sample/events") as r:
        assert "event: done" in "".join(r.iter_text())


def test_real_run_dir_named_sample_cannot_shadow_example(client, dirs):
    _write_run(dirs[0], "sample")
    assert [x["id"] for x in client.get("/api/runs").json()] == ["sample"]
    assert client.get("/api/runs/sample").json()["cob"]["household_oop_paise"] == 420000


def test_missing_example_dir_yields_empty_list(dirs, tmp_path):
    runs, inputs = dirs
    c = TestClient(create_app(runs_dir=runs, inputs_dir=inputs, example_dir=tmp_path / "none"))
    assert c.get("/api/runs").json() == []
    assert c.get("/api/runs/latest").status_code == 404


def test_pdf_inputs_render_page_previews_inline(dirs):
    import pymupdf

    runs, inputs = dirs
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "MRI report")
        pdf.new_page()
        pdf.save(inputs / "report.pdf")
    client = TestClient(create_app(runs_dir=runs, inputs_dir=inputs))

    r = client.get("/api/inputs/report.pdf")
    assert r.status_code == 200 and r.headers["content-disposition"].startswith("inline")
    page = client.get("/api/inputs/report.pdf/pages/2.png")
    assert page.status_code == 200 and page.headers["content-type"] == "image/png"
    assert page.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert client.get("/api/inputs/report.pdf/pages/3.png").status_code == 404
    assert client.get("/api/inputs/user_query.txt/pages/1.png").status_code == 400


def test_password_protects_everything_but_healthz(dirs):
    runs, inputs = dirs
    client = TestClient(create_app(runs_dir=runs, inputs_dir=inputs, password="s3cret"))
    assert client.get("/healthz").json() == {"ok": True}
    r = client.get("/api/runs/latest")
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Basic")
    assert client.get("/api/runs/latest", auth=("reviewer", "wrong")).status_code == 401
    assert client.get("/api/runs/latest", headers={"Authorization": "Basic !!!"}).status_code == 401
    assert client.get("/api/runs/latest", auth=("reviewer", "s3cret")).status_code == 200


def test_only_one_run_at_a_time(client, monkeypatch):
    release = threading.Event()
    mod = types.ModuleType("duco.pipeline")
    mod.run_pipeline = lambda **kwargs: release.wait(5)
    monkeypatch.setitem(sys.modules, "duco.pipeline", mod)
    try:
        assert client.post("/api/runs", json={"mode": "standard_cob"}).status_code == 202
        r = client.post("/api/runs", json={"mode": "irdai_choice"})
        assert r.status_code == 409 and "already running" in r.json()["detail"]
    finally:
        release.set()
