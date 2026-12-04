"""LangGraph orchestration: run_pipeline() writes out/runs/<run_id>/{run.json,trace.jsonl,checkpoint.sqlite}."""

from __future__ import annotations

import dataclasses
import json
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from langgraph.checkpoint.sqlite import SqliteSaver

from ..config import Settings, get_settings
from ..contracts import RunResult, TraceEvent
from ..evidence import EvidenceLedger
from ..trace import TraceRecorder
from . import graph as G

__all__ = ["run_pipeline", "new_run_id", "write_run", "build_result", "pending_questions"]


def new_run_id() -> str:
    return f"run-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"


def _jsonl_sink(path: Path, on_event: Callable[[TraceEvent], None] | None):
    lock = threading.Lock()

    def sink(ev: TraceEvent) -> None:
        with lock, path.open("a", encoding="utf-8") as fh:
            fh.write(ev.model_dump_json() + "\n")
            fh.flush()
        if on_event is not None:
            try:
                on_event(ev)
            except Exception:
                pass

    return sink


def _load_trace(path: Path) -> list[TraceEvent]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(TraceEvent.model_validate_json(line))
            except ValueError:
                continue
    return out


def _created_at(run_dir: Path) -> datetime:
    try:
        return datetime.fromisoformat(json.loads((run_dir / "run.json").read_text())["created_at"])
    except Exception:
        return datetime.now(timezone.utc)


def build_result(ctx: G.RunContext, state: dict, status: str) -> RunResult:
    return RunResult(
        run_id=ctx.run_id,
        created_at=ctx.extras.get("created_at") or datetime.now(timezone.utc),
        status=status,
        mode=state.get("mode", "standard_cob"),
        household=G.household_of(state),
        documents=G.docs_of(state),
        claims=G.claims_of(state),
        cob=G.cob_of(state),
        cost_flows=[G.CostFlow.model_validate(c) for c in state.get("cost_flows") or []],
        preauth_requirements=G.preauth_of(state),
        letters=[G.PreAuthLetter.model_validate(x) for x in state.get("letters") or []],
        briefings=[G.Briefing.model_validate(x) for x in state.get("briefings") or []],
        issues=G.issues_of(state),
        assumptions=ctx.ledger.assumptions,
        evidence=ctx.ledger.items,
        trace=ctx.trace.events,
        degradations=list(state.get("degradations") or []),
    )


def write_run(ctx: G.RunContext, state: dict, status: str | None = None) -> RunResult:
    result = build_result(ctx, state, status or state.get("status") or "running")
    tmp = ctx.run_dir / "run.json.tmp"
    tmp.write_text(result.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(ctx.run_dir / "run.json")
    pq = state.get("pending_questions") or []
    (ctx.run_dir / "pending_questions.json").write_text(json.dumps(pq, indent=2), encoding="utf-8")
    return result


def _point_latest(runs_dir: Path, run_id: str) -> None:
    (runs_dir / "latest.txt").write_text(run_id + "\n")
    link = runs_dir / "latest"
    try:
        if link.is_symlink() or link.exists():
            link.unlink()
        os.symlink(run_id, link)
    except OSError:
        pass


def pending_questions(run_id: str, settings: Settings | None = None) -> list[dict]:
    p = (settings or get_settings()).runs_dir / run_id / "pending_questions.json"
    return json.loads(p.read_text()) if p.exists() else []


def run_pipeline(inputs_dir: Path | str | None = None, *, mode: str = "standard_cob", run_id: str | None = None,
                 on_event: Callable[[TraceEvent], None] | None = None, resume: str | None = None,
                 answers: dict[str, str] | None = None, interactive: bool = False,
                 settings: Settings | None = None) -> RunResult:
    settings = settings or get_settings()
    if inputs_dir is not None:
        settings = dataclasses.replace(settings, inputs_dir=Path(inputs_dir))
    run_id = resume or run_id or new_run_id()
    run_dir = settings.runs_dir / run_id
    if resume and not (run_dir / "checkpoint.sqlite").exists():
        raise FileNotFoundError(f"no checkpoint for run {resume} in {run_dir}")
    run_dir.mkdir(parents=True, exist_ok=True)

    trace_path = run_dir / "trace.jsonl"
    trace = TraceRecorder(sink=_jsonl_sink(trace_path, on_event))
    ledger: EvidenceLedger = EvidenceLedger()
    if resume:
        trace._events = _load_trace(trace_path)
        ledger = G.restore_ledger(run_dir)
    ctx = G.register(G.RunContext(run_id=run_id, settings=settings, run_dir=run_dir, ledger=ledger, trace=trace,
                                  interactive=interactive))
    ctx.extras["created_at"] = _created_at(run_dir) if resume else datetime.now(timezone.utc)
    _point_latest(settings.runs_dir, run_id)

    conn = sqlite3.connect(run_dir / "checkpoint.sqlite", check_same_thread=False)
    app = G.compile_graph(SqliteSaver(conn), interactive=interactive)
    config = {"configurable": {"thread_id": run_id}, "recursion_limit": 60}
    state: dict = {}
    try:
        if resume:
            snap = app.get_state(config)
            state = dict(snap.values)
            if not snap.next and state.get("status") not in (None, "running"):
                return write_run(ctx, state, state["status"])
            trace.emit("pipeline", "decision", f"resuming {run_id} before {list(snap.next) or 'end'}",
                       next=list(snap.next))
            if answers:
                app.update_state(config, {"user_answers": {**(state.get("user_answers") or {}), **answers}})
            if snap.next and "start_services" not in snap.next:
                try:
                    ctx.services = G.start_insurer_services(settings)
                except Exception as e:
                    trace.emit("pipeline", "degraded", f"insurer mock servers not restarted: {e}")
            write_run(ctx, state, "running")
            inp = None
        else:
            inp = {"run_id": run_id, "mode": mode, "documents": [], "issues": [], "claims": [],
                   "household": None, "plans": {}, "preauth_requirements": [], "cob": None, "cost_flows": [],
                   "letters": [], "briefings": [], "degradations": [], "attempts": {"validate": 0, "reextract": 0},
                   "pending_questions": [], "user_answers": dict(answers or {}), "status": "running"}
            trace.emit("pipeline", "decision", f"run {run_id} started", mode=mode,
                       inputs_dir=str(settings.inputs_dir), fault_profile=settings.fault_profile)
            write_run(ctx, inp, "running")
        app.invoke(inp, config)
        snap = app.get_state(config)
        state = dict(snap.values)
        if snap.next:
            trace.emit("pipeline", "user_question", f"paused before {list(snap.next)}; awaiting user input",
                       next=list(snap.next))
            return write_run(ctx, state, "running")
        return write_run(ctx, state, state.get("status") or G.compute_status(state))
    except Exception as e:
        try:
            state = dict(app.get_state(config).values) or state
        except Exception:
            pass
        trace.emit("pipeline", "error", f"run failed: {type(e).__name__}: {e}", exception=type(e).__name__)
        return write_run(ctx, state or {"run_id": run_id, "mode": mode}, "failed")
    finally:
        for res, meth in ((ctx.gateway, "close"), (ctx.services, "stop")):
            if res is not None and hasattr(res, meth):
                try:
                    getattr(res, meth)()
                except Exception:
                    pass
        conn.close()
        G.unregister(run_id)
