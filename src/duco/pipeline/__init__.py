"""LangGraph orchestration (owner: feature/orchestrator).

Contract:
    run_pipeline(inputs_dir=None, *, mode="standard_cob", run_id=None, on_event=None) -> RunResult
    Writes out/runs/<run_id>/run.json, trace.jsonl and artifacts; out/runs/latest -> that run.
"""
