"""duco CLI: `duco run` (pipeline) and `duco serve` (dashboard)."""
from __future__ import annotations

import argparse
import dataclasses
import os
import sys
from pathlib import Path

from .config import get_settings
from .contracts import RunResult, TraceEvent
from .money import format_inr


def _progress(ev: TraceEvent) -> None:
    if ev.kind == "node_end":
        ms = ev.data.get("duration_ms", 0)
        print(f"  [{ev.data.get('outcome', 'ok'):>8}] {ev.node:<15} {ms / 1000:6.2f}s", flush=True)
    elif ev.kind in ("degraded", "error", "fallback", "reextract", "user_question", "circuit_open"):
        print(f"             {ev.kind}: {ev.message}", flush=True)


def _recommendation(r: RunResult) -> list[str]:
    """One prominent line when another claim order would cost the household less."""
    best = next((s for s in r.cob.scenarios if s.recommended), None) if r.cob else None
    if best is None or best.household_oop_paise >= r.cob.household_oop_paise:
        return []
    people = {p.id: (p.name.split() or [p.id])[0] for p in r.household.people} if r.household else {}
    insurers = {c.plan_id: c.insurer for c in r.household.coverages} if r.household else {}

    def move(c) -> str:
        first = best.claim_orders[c.claim_id][0]
        who = f" ({people[c.patient_id]})" if c.patient_id in people else ""
        ins = f" ({insurers[first]})" if first in insurers else ""
        return f"{c.claim_id}{who} from {first}{ins} first"

    moves = [move(c) for c in r.cob.claims if best.claim_orders.get(c.claim_id, c.order) != c.order]
    if not moves:
        return []
    return [f">> Recommendation: claim {' and '.join(moves)}. Household pays "
            f"{format_inr(best.household_oop_paise)} instead of {format_inr(r.cob.household_oop_paise)}."]


def _summary(r: RunResult, pending: int) -> str:
    out = [f"\nRun {r.run_id}  status={r.status}  mode={r.mode}"]
    if r.cob:
        out.append(f"{'claim':<16}{'primary':>22}{'secondary':>22}{'member':>12}")
        for c in r.cob.claims:
            out.append(f"{c.claim_id:<16}"
                       f"{c.primary.plan_id + ' ' + format_inr(c.primary.paid_paise):>22}"
                       f"{c.secondary.plan_id + ' ' + format_inr(c.secondary.paid_paise):>22}"
                       f"{format_inr(c.member_responsibility_paise):>12}")
        out.append(f"Household out-of-pocket: {format_inr(r.cob.household_oop_paise)}")
        out.extend(_recommendation(r))
    else:
        out.append(f"No COB result ({len(r.claims)} claims built).")
    letters = ", ".join(f"{x.plan_id}:{x.status}" for x in r.letters) or "none"
    briefs = ", ".join(f"{b.language}:{b.status}" for b in r.briefings) or "none"
    out.append(f"Letters: {letters}")
    out.append(f"Briefings: {briefs}")
    out.append(f"Pending questions: {pending}   Issues: {len(r.issues)}   Degradations: {len(r.degradations)}")
    for d in r.degradations:
        out.append(f"  - {d}")
    return "\n".join(out)


def cmd_run(args: argparse.Namespace) -> int:
    from .pipeline import pending_questions, run_pipeline

    settings = get_settings()
    if args.fault_profile:
        settings = dataclasses.replace(settings, fault_profile=args.fault_profile)
    print(f"duco run  mode={args.mode}  fault_profile={settings.fault_profile}"
          + (f"  resume={args.resume}" if args.resume else ""), flush=True)
    result = run_pipeline(Path(args.inputs) if args.inputs else None, mode=args.mode, resume=args.resume,
                          on_event=_progress, settings=settings)
    print(_summary(result, len(pending_questions(result.run_id, settings))))
    print(f"Run folder: {settings.runs_dir / result.run_id}")
    return 1 if result.status == "failed" else 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .pipeline.graph import start_insurer_services

    settings = get_settings()
    handle = None
    try:
        handle = start_insurer_services(settings)
        print(f"insurer mock APIs started={getattr(handle, 'started', [])} reused={getattr(handle, 'reused', [])}",
              flush=True)
    except Exception as e:
        print(f"insurer mock APIs unavailable: {type(e).__name__}: {e}", file=sys.stderr)
    try:
        uvicorn.run("duco.web.app:create_app", factory=True, host=args.host, port=args.port)
    finally:
        if handle is not None and hasattr(handle, "stop"):
            handle.stop()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="duco", description="DuCO-Agent: coordination-of-benefits assistant")
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="run the agent pipeline on the input documents")
    r.add_argument("--mode", choices=["standard_cob", "irdai_choice"], default="standard_cob")
    r.add_argument("--fault-profile", choices=["off", "demo", "chaos"], default=None)
    r.add_argument("--resume", metavar="RUN_ID", default=None)
    r.add_argument("--inputs", metavar="DIR", default=None)
    r.set_defaults(func=cmd_run)
    s = sub.add_parser("serve", help="start insurer mocks and the dashboard")
    s.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")))
    s.add_argument("--host", default="127.0.0.1")
    s.set_defaults(func=cmd_serve)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
