from __future__ import annotations

import json

import pytest

from duco import cob, intake, validation
from duco.contracts import Issue, RunResult
from duco.llm import LLMUnavailable
from duco.pipeline import graph as G
from duco.pipeline import run_pipeline

from .conftest import make_cob, node_ends

HAPPY_ORDER = ["start_services", "load_household", "intake", "validate", "build_claims", "fetch_plans",
               "fetch_plans", "preauth_check", "cob", "outputs", "finalize"]


def test_happy_path_runs_all_nodes_and_writes_artifacts(fakes, settings, calls):
    seen = []
    r = run_pipeline(settings=settings, on_event=seen.append)
    run_dir = settings.runs_dir / r.run_id

    assert r.status == "completed", r.degradations
    assert node_ends(run_dir) == HAPPY_ORDER
    saved = RunResult.model_validate_json((run_dir / "run.json").read_text())
    assert saved.status == "completed"
    assert [c.claim_id for c in saved.cob.claims] == ["clm-priya-pt", "clm-aarav-acl"]
    assert set(saved.cob.claims[0].order) == {"plan_a", "plan_b"}
    assert len(saved.letters) == 2 and saved.briefings[0].status == "text_only"
    assert {p.cpt for p in saved.preauth_requirements if p.required} == {"29888", "29881"}
    lines = (run_dir / "trace.jsonl").read_text().splitlines()
    assert len(lines) == len(saved.trace) == len(seen)
    assert sorted(json.loads(ln)["seq"] for ln in lines) == list(range(1, len(lines) + 1))
    ends = [e for e in saved.trace if e.kind == "node_end"]
    assert all("duration_ms" in e.data for e in ends)
    assert (settings.runs_dir / "latest.txt").read_text().strip() == r.run_id
    assert (settings.runs_dir / "latest").resolve() == run_dir.resolve()
    assert (run_dir / "checkpoint.sqlite").exists()
    assert r.run_id.startswith("run-") and len(r.run_id.split("-")[-1]) == 4


def test_validate_blocker_loops_reextract_up_to_max_then_human_review(fakes, settings, calls):
    blocker = Issue(id="iss-1", severity="blocker", code="TOTAL_MISMATCH", message="totals disagree",
                    needs_user=True, question="Is the PT invoice total ₹30,000?")

    def reconcile(docs, *, ledger, trace, reread=None):
        calls["reconcile"] = calls.get("reconcile", 0) + 1
        assert callable(reread)
        docs[0].issues = [blocker]
        return docs, [blocker]

    fakes.setattr(validation, "reconcile", reconcile)
    r = run_pipeline(settings=settings)
    order = node_ends(settings.runs_dir / r.run_id)

    assert calls["reconcile"] == settings.max_reextract_attempts + 1
    assert order.count("reextract") == settings.max_reextract_attempts
    assert calls["extract_document"] == settings.max_reextract_attempts
    assert order[2:9] == ["intake", "validate", "reextract", "validate", "reextract", "validate", "human_review"]
    assert order[9] == "build_claims"
    pending = json.loads((settings.runs_dir / r.run_id / "pending_questions.json").read_text())
    assert [q["issue_id"] for q in pending] == ["iss-1"]
    assert any(e.kind == "user_question" for e in r.trace)
    assert r.status == "completed_with_warnings"


def test_blocker_without_user_question_proceeds_flagged(fakes, settings, calls):
    blocker = Issue(id="iss-2", severity="blocker", code="OCR_VISION_MISMATCH", message="x")
    fakes.setattr(validation, "reconcile", lambda docs, *, ledger, trace, reread=None: (docs, [blocker]))
    r = run_pipeline(settings=settings)
    order = node_ends(settings.runs_dir / r.run_id)
    assert "human_review" not in order and order.count("reextract") == 2
    assert r.status == "completed_with_warnings"


def test_intake_llm_unavailable_degrades_without_fabricating(fakes, settings, calls):
    def extract_all(inputs_dir, *, ledger, trace):
        raise LLMUnavailable("no key")

    fakes.setattr(intake, "extract_all", extract_all)
    r = run_pipeline(settings=settings)

    assert any(d.startswith("intake") and "LLMUnavailable" in d for d in r.degradations)
    assert r.claims == [] and r.cob is None and r.letters == [] and r.briefings == []
    assert "build_claims" not in calls and "adjudicate" not in calls and "letters" not in calls
    assert r.status in ("failed", "completed_with_warnings")
    assert node_ends(settings.runs_dir / r.run_id) == ["start_services", "load_household", "intake", "finalize"]
    assert any(e.kind == "degraded" and e.node == "intake" for e in r.trace)


def test_unimplemented_outputs_degrade_but_cob_survives(fakes, settings, calls):
    from duco import briefing

    def boom(*a, **k):
        raise NotImplementedError

    fakes.setattr(briefing, "generate_briefings", boom)
    r = run_pipeline(settings=settings)
    assert r.cob is not None and len(r.letters) == 2 and r.briefings == []
    assert r.status == "completed_with_warnings"
    assert any("briefings unavailable" in d for d in r.degradations)


def test_gateway_missing_falls_back_to_local_plan_files(fakes, settings, calls):
    def no_gateway(**kw):
        raise ImportError("insurers not built")

    fakes.setattr(G, "make_gateway", no_gateway)
    r = run_pipeline(settings=settings)
    assert r.cob is not None
    assert any("household.yaml" in d for d in r.degradations)
    assert any(e.kind == "fallback" and e.node == "fetch_plans" for e in r.trace)
    assert r.status == "completed_with_warnings"


def test_crash_then_resume_continues_from_checkpoint(fakes, settings, calls):
    def crash(*a, **k):
        raise RuntimeError("engine exploded")

    fakes.setattr(cob, "adjudicate", crash)
    r1 = run_pipeline(settings=settings)
    run_dir = settings.runs_dir / r1.run_id
    assert r1.status == "failed"
    assert json.loads((run_dir / "run.json").read_text())["status"] == "failed"
    assert any(e.kind == "error" and e.node == "cob" for e in r1.trace)
    assert calls["extract_all"] == 1 and calls["build_claims"] == 1

    fakes.setattr(cob, "adjudicate", lambda claims, household, plans, *, mode, ledger, trace, **_: make_cob(mode))
    r2 = run_pipeline(settings=settings, resume=r1.run_id)

    assert r2.run_id == r1.run_id and r2.status == "completed"
    assert calls["extract_all"] == 1 and calls["build_claims"] == 1 and calls["reconcile"] == 1
    order = node_ends(run_dir)
    assert order.count("intake") == 1 and order.count("cob") == 2 and order[-2:] == ["outputs", "finalize"]
    seqs = [json.loads(ln)["seq"] for ln in (run_dir / "trace.jsonl").read_text().splitlines()]
    assert sorted(seqs) == list(range(1, len(seqs) + 1))
    assert r2.cob is not None and len(r2.evidence) >= 2

    r3 = run_pipeline(settings=settings, resume=r1.run_id)
    assert r3.status == "completed"
    assert node_ends(run_dir) == order


def test_fanout_node_end_events_carry_plan_id(fakes, settings, calls):
    r = run_pipeline(settings=settings)
    ends = [e for e in r.trace if e.node == "fetch_plans" and e.kind == "node_end"]
    assert sorted(e.data["plan_id"] for e in ends) == ["plan_a", "plan_b"]


def test_gateway_issues_merged_into_run(fakes, settings, calls):
    from .conftest import FakeGateway

    class GW(FakeGateway):
        issues = [Issue(id="gw-1", severity="info", code="INSURER_RETRY", message="retried plan_b once")]

    fakes.setattr(G, "make_gateway", lambda *, ledger, trace, settings: GW(ledger, trace, settings))
    r = run_pipeline(settings=settings)
    assert any(i.id == "gw-1" for i in r.issues) and r.status == "completed"


def test_outputs_run_letters_and_briefing_concurrently(fakes, settings, calls):
    r = run_pipeline(settings=settings)
    assert r.status == "completed"
    assert calls["letters_thread"] != calls["briefing_thread"]
    l0, _, l1 = calls["letters_window"]
    b0, _, b1 = calls["briefing_window"]
    assert l0 < b1 and b0 < l1, "letters and briefing windows must overlap"


def test_interactive_pauses_at_human_review_and_resumes_with_answer(fakes, settings, calls):
    blocker = Issue(id="iss-9", severity="blocker", code="BILL_UNPAID", message="unpaid", needs_user=True,
                    question="Has the PT invoice been paid?")

    def reconcile(docs, *, ledger, trace, reread=None):
        return docs, [blocker]

    fakes.setattr(validation, "reconcile", reconcile)
    r1 = run_pipeline(settings=settings, interactive=True)
    assert r1.status == "running" and r1.cob is None
    r2 = run_pipeline(settings=settings, resume=r1.run_id, answers={"iss-9": "Yes, paid on 29 Nov"})
    assert r2.status in ("completed", "completed_with_warnings")
    issue = next(i for i in r2.issues if i.id == "iss-9")
    assert issue.resolution and "paid" in issue.resolution
    assert any(e.kind == "user" for e in r2.evidence)


def test_mermaid_export_contains_loop_and_fanout():
    text = G.export_mermaid()
    assert "reextract --> validate" in text
    assert "validate -.-> human_review" in text
    assert "build_claims -.-> fetch_plans" in text


@pytest.mark.parametrize("argv", [["run", "--mode", "irdai_choice", "--fault-profile", "off"]])
def test_cli_run_prints_summary(fakes, settings, monkeypatch, capsys, argv):
    from duco import cli

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert "finalize" in out and "Household out-of-pocket: ₹4,200" in out
    assert "plan_a ₹16,800" in out and "Pending questions: 0" in out
