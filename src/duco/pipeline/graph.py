"""DuCO-Agent control flow as a LangGraph StateGraph (topology exported to docs/agent_graph.mmd)."""

from __future__ import annotations

import json
import operator
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Callable, TypedDict

import yaml
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from ..config import Settings
from ..contracts import (
    Briefing,
    Claim,
    COBResult,
    CostFlow,
    ExtractedDocument,
    ExtractedValue,
    Household,
    Issue,
    PlanSchedule,
    PreAuthLetter,
    PreAuthRequirement,
)
from ..evidence import EvidenceLedger
from ..llm import LLMUnavailable
from ..trace import TraceRecorder

PLAN_IDS = ("plan_a", "plan_b")
DEGRADABLE = (NotImplementedError, ImportError, LLMUnavailable)

def _merge_dict(a: dict | None, b: dict | None) -> dict:
    out = dict(a or {})
    out.update(b or {})
    return out


class PipelineState(TypedDict, total=False):
    run_id: str
    mode: str
    documents: list[dict]
    issues: list[dict]
    claims: list[dict]
    household: dict | None
    household_source: str
    plans: Annotated[dict[str, dict], _merge_dict]
    preauth_requirements: list[dict]
    cob: dict | None
    cost_flows: list[dict]
    letters: list[dict]
    briefings: list[dict]
    degradations: Annotated[list[str], operator.add]
    attempts: dict[str, int]
    pending_questions: list[dict]
    user_answers: dict[str, str]
    status: str
    plan_id: str  # set only in fetch_plans Send payloads


@dataclass
class RunContext:
    run_id: str
    settings: Settings
    run_dir: Path
    ledger: EvidenceLedger
    trace: TraceRecorder
    interactive: bool = False
    gateway: Any = None
    gateway_error: str | None = None
    services: Any = None
    extras: dict[str, Any] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)


_REGISTRY: dict[str, RunContext] = {}


def register(ctx: RunContext) -> RunContext:
    _REGISTRY[ctx.run_id] = ctx
    return ctx


def get_context(run_id: str) -> RunContext:
    try:
        return _REGISTRY[run_id]
    except KeyError as e:
        raise RuntimeError(f"run {run_id} is not registered") from e


def unregister(run_id: str) -> None:
    _REGISTRY.pop(run_id, None)


def make_gateway(*, ledger: EvidenceLedger, trace: TraceRecorder, settings: Settings):
    from ..insurers.client import InsurerGateway

    return InsurerGateway(ledger=ledger, trace=trace, settings=settings)


def reset_insurer_faults(settings: Settings) -> None:
    import httpx

    for url in (settings.insurer1_url, settings.insurer2_url):
        try:
            httpx.post(f"{url.rstrip('/')}/admin/faults/reset", params={"profile": settings.fault_profile},
                       timeout=1.0)
        except Exception:
            pass


def start_insurer_services(settings: Settings):
    from ..insurers import server

    handle = server.start_background(profile=settings.fault_profile, settings=settings)
    reset_insurer_faults(settings)
    return handle


def gateway_for(ctx: RunContext):
    with ctx.lock:
        if ctx.gateway is None and ctx.gateway_error is None:
            try:
                ctx.gateway = make_gateway(ledger=ctx.ledger, trace=ctx.trace, settings=ctx.settings)
            except DEGRADABLE as e:
                ctx.gateway_error = f"{type(e).__name__}: {e}"
        return ctx.gateway


def _dump(obj) -> Any:
    if obj is None:
        return None
    if isinstance(obj, list):
        return [_dump(o) for o in obj]
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    return obj


def docs_of(state) -> list[ExtractedDocument]:
    return [ExtractedDocument.model_validate(d) for d in state.get("documents") or []]


def issues_of(state) -> list[Issue]:
    return [Issue.model_validate(i) for i in state.get("issues") or []]


def claims_of(state) -> list[Claim]:
    return [Claim.model_validate(c) for c in state.get("claims") or []]


def household_of(state) -> Household | None:
    h = state.get("household")
    return Household.model_validate(h) if h else None


def plans_of(state) -> dict[str, PlanSchedule]:
    return {k: PlanSchedule.model_validate(v) for k, v in (state.get("plans") or {}).items()}


def preauth_of(state) -> list[PreAuthRequirement]:
    return [PreAuthRequirement.model_validate(p) for p in state.get("preauth_requirements") or []]


def cob_of(state) -> COBResult | None:
    c = state.get("cob")
    return COBResult.model_validate(c) if c else None


def open_blockers(issues: list[Issue]) -> list[Issue]:
    return [i for i in issues if i.severity == "blocker" and not i.resolution]


class Degraded(Exception):
    def __init__(self, message: str, update: dict | None = None) -> None:
        super().__init__(message)
        self.update = update or {}


def node(name: str) -> Callable:
    def deco(fn: Callable[[RunContext, dict], dict]):
        def wrapper(state: dict) -> dict:
            ctx = get_context(state["run_id"])
            label = name if "plan_id" not in state else f"{name}[{state['plan_id']}]"
            t0 = time.perf_counter()
            tags = {"plan_id": state["plan_id"]} if "plan_id" in state else {}
            ctx.trace.emit(name, "node_start", f"{label} started", **tags)
            outcome = "ok"
            try:
                update = fn(ctx, state) or {}
            except Degraded as d:
                outcome = "degraded"
                update = dict(d.update)
                update["degradations"] = list(update.get("degradations", [])) + [f"{label}: {d}"]
                ctx.trace.emit(name, "degraded", str(d))
            except DEGRADABLE as e:
                outcome = "degraded"
                msg = f"{label}: {type(e).__name__}: {str(e) or 'not implemented'}"
                update = {"degradations": [msg]}
                ctx.trace.emit(name, "degraded", msg, exception=type(e).__name__)
            except Exception as e:
                ms = round((time.perf_counter() - t0) * 1000, 1)
                ctx.trace.emit(name, "error", f"{label} failed: {type(e).__name__}: {e}",
                               exception=type(e).__name__)
                ctx.trace.emit(name, "node_end", f"{label} failed", duration_ms=ms, outcome="error", **tags)
                raise
            if update.get("degradations") and outcome == "ok":
                outcome = "degraded"
            ms = round((time.perf_counter() - t0) * 1000, 1)
            ctx.trace.emit(name, "node_end", f"{label} finished ({outcome})", duration_ms=ms, outcome=outcome,
                           **tags)
            snapshot_ledger(ctx)
            return update

        wrapper.__name__ = wrapper.__qualname__ = name  # not functools.wraps: LangGraph reads the wrapped signature as the input schema
        return wrapper

    return deco


def snapshot_ledger(ctx: RunContext) -> None:
    led = ctx.ledger
    data = {
        "n": getattr(led, "_n", len(led.items)),
        "items": [e.model_dump(mode="json") for e in led.items],
        "assumptions": [a.model_dump(mode="json") for a in led.assumptions],
    }
    tmp = ctx.run_dir / f"evidence.json.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(ctx.run_dir / "evidence.json")


def restore_ledger(run_dir: Path) -> EvidenceLedger:
    from ..contracts import Assumption, Evidence

    led = EvidenceLedger()
    p = run_dir / "evidence.json"
    if p.exists():
        data = json.loads(p.read_text())
        led._items = {e["id"]: Evidence.model_validate(e) for e in data.get("items", [])}
        led._assumptions = {a["id"]: Assumption.model_validate(a) for a in data.get("assumptions", [])}
        led._n = int(data.get("n", len(led._items)))
    return led


@node("start_services")
def start_services(ctx: RunContext, state: dict) -> dict:
    try:
        ctx.services = start_insurer_services(ctx.settings)
    except DEGRADABLE as e:
        raise Degraded(f"insurer mock servers unavailable ({type(e).__name__}); gateway calls may fall back")
    except Exception as e:
        raise Degraded(f"insurer mock servers not started: {type(e).__name__}: {e}")
    h = ctx.services
    ctx.trace.emit("start_services", "tool_call", "insurer mock APIs ready", fault_profile=ctx.settings.fault_profile,
                   started=list(getattr(h, "started", []) or []), reused=list(getattr(h, "reused", []) or []))
    return {}


def _household_from_yaml(settings: Settings) -> Household:
    try:
        from ..cob.plans import load_household_yaml

        return load_household_yaml(settings.plans_dir / "household.yaml")
    except (ImportError, AttributeError, NotImplementedError):
        data = yaml.safe_load((settings.plans_dir / "household.yaml").read_text())
        return Household.model_validate(data)


@node("load_household")
def load_household(ctx: RunContext, state: dict) -> dict:
    gw = gateway_for(ctx)
    reason = ctx.gateway_error
    if gw is not None:
        try:
            hh = gw.get_household()
            ctx.trace.emit("load_household", "tool_call", "household + accumulators from insurer APIs",
                           people=len(hh.people), coverages=len(hh.coverages))
            return {"household": _dump(hh), "household_source": "insurer_api"}
        except DEGRADABLE as e:
            reason = f"{type(e).__name__}: {e}"
        except Exception as e:
            reason = f"{type(e).__name__}: {e}"
    ctx.trace.emit("load_household", "fallback", "insurer APIs unavailable; using mock household.yaml",
                   reason=reason)
    hh = _household_from_yaml(ctx.settings)
    ctx.ledger.add(kind="assumption", source="data/plans/household.yaml", method="yaml-fallback",
                   quote="MOCK household, coverages and year-to-date accumulators",
                   detail={"reason": reason})
    ctx.ledger.assume("A-HH-FALLBACK", "mock_data",
                      "Household and accumulators were read from the local mock file because the insurer "
                      "APIs were unreachable; balances may be stale.")
    raise Degraded(f"household loaded from household.yaml (insurer API unavailable: {reason})",
                   {"household": _dump(hh), "household_source": "yaml_fallback"})


@node("intake")
def intake(ctx: RunContext, state: dict) -> dict:
    from .. import intake as intake_mod

    docs = intake_mod.extract_all(ctx.settings.inputs_dir, ledger=ctx.ledger, trace=ctx.trace)
    issues = [i for d in docs for i in d.issues]
    ctx.trace.emit("intake", "decision", f"extracted {len(docs)} documents",
                   doc_ids=[d.doc_id for d in docs], issues=len(issues))
    return {"documents": _dump(docs), "issues": _dump(issues)}


def _doc_path(ctx: RunContext, doc: ExtractedDocument) -> Path:
    p = Path(doc.file)
    return p if p.is_absolute() else ctx.settings.inputs_dir / p.name


def make_reread(ctx: RunContext, docs: list[ExtractedDocument]):
    by_id = {d.doc_id: d for d in docs}

    def reread(doc_id: str, page: int, question: str, bbox=None) -> ExtractedValue:
        from .. import intake as intake_mod

        doc = by_id.get(doc_id)
        if doc is None:
            raise KeyError(f"unknown doc_id {doc_id}")
        ctx.trace.emit("validate", "tool_call", f"re-read {doc_id} p{page}: {question}",
                       doc_id=doc_id, page=page, bbox=list(bbox) if bbox else None)
        return intake_mod.reread_region(_doc_path(ctx, doc), page=page, question=question, bbox=bbox,
                                        ledger=ctx.ledger, trace=ctx.trace)

    return reread


@node("validate")
def validate(ctx: RunContext, state: dict) -> dict:
    from .. import validation

    attempts = dict(state.get("attempts") or {})
    attempts["validate"] = attempts.get("validate", 0) + 1
    docs = docs_of(state)
    try:
        docs, issues = validation.reconcile(docs, ledger=ctx.ledger, trace=ctx.trace,
                                            reread=make_reread(ctx, docs))
    except DEGRADABLE as e:
        raise Degraded(f"validation unavailable ({type(e).__name__}); extracted values pass through unreconciled",
                       {"attempts": attempts})
    blockers = open_blockers(issues)
    for b in blockers:
        ctx.trace.emit("validate", "validation_fail", f"{b.code}: {b.message}", issue_id=b.id,
                       needs_user=b.needs_user, attempt=attempts["validate"])
    ctx.trace.emit("validate", "decision", f"pass {attempts['validate']}: {len(issues)} issues, "
                   f"{len(blockers)} open blockers", issues=len(issues), blockers=len(blockers))
    return {"documents": _dump(docs), "issues": _dump(issues), "attempts": attempts}


def route_after_intake(state: dict) -> str:
    return "validate" if state.get("documents") else "finalize"


def route_after_validate(state: dict) -> str:
    ctx = get_context(state["run_id"])
    blockers = open_blockers(issues_of(state))
    attempts = state.get("attempts") or {}
    if not blockers:
        return "build_claims"
    if attempts.get("reextract", 0) < ctx.settings.max_reextract_attempts and _affected_docs(ctx, state, blockers):
        return "reextract"
    if any(b.needs_user for b in blockers):
        return "human_review"
    return "build_claims"


def _affected_docs(ctx: RunContext, state: dict, blockers: list[Issue]) -> list[str]:
    docs = docs_of(state)
    ids = {b.id for b in blockers}
    affected = [d.doc_id for d in docs if any(i.id in ids for i in d.issues)]
    files = set()
    for b in blockers:
        for eid in b.evidence_ids:
            ev = ctx.ledger.get(eid)
            if ev is not None and ev.kind == "document":
                files.add(Path(ev.source).name)
    affected += [d.doc_id for d in docs if Path(d.file).name in files and d.doc_id not in affected]
    return affected or [d.doc_id for d in docs]


@node("reextract")
def reextract(ctx: RunContext, state: dict) -> dict:
    from .. import intake as intake_mod

    attempts = dict(state.get("attempts") or {})
    attempts["reextract"] = attempts.get("reextract", 0) + 1
    blockers = open_blockers(issues_of(state))
    targets = set(_affected_docs(ctx, state, blockers))
    docs = docs_of(state)
    out: list[ExtractedDocument] = []
    for d in docs:
        if d.doc_id in targets:
            ctx.trace.emit("reextract", "reextract", f"re-extracting {d.doc_id} (attempt {attempts['reextract']})",
                           doc_id=d.doc_id, blockers=[b.code for b in blockers])
            try:
                d = intake_mod.extract_document(_doc_path(ctx, d), ledger=ctx.ledger, trace=ctx.trace)
            except DEGRADABLE as e:
                raise Degraded(f"re-extraction unavailable ({type(e).__name__})", {"attempts": attempts})
        out.append(d)
    return {"documents": _dump(out), "attempts": attempts}


@node("human_review")
def human_review(ctx: RunContext, state: dict) -> dict:
    answers: dict[str, str] = dict(state.get("user_answers") or {})
    issues = issues_of(state)
    pending: list[dict] = []
    for i in issues:
        if i.severity != "blocker" or i.resolution or not i.needs_user:
            continue
        if i.id in answers:
            eid = ctx.ledger.add(kind="user", source="human_review", quote=answers[i.id],
                                 detail={"issue_id": i.id, "question": i.question})
            i.resolution = f"Confirmed by user: {answers[i.id]}"
            i.evidence_ids.append(eid)
            ctx.trace.emit("human_review", "decision", f"user answered {i.id}", issue_id=i.id)
        else:
            q = {"issue_id": i.id, "code": i.code, "question": i.question or i.message,
                 "evidence_ids": i.evidence_ids}
            pending.append(q)
            ctx.trace.emit("human_review", "user_question", q["question"], issue_id=i.id, code=i.code)
    if pending:
        ctx.trace.emit("human_review", "decision",
                       f"{len(pending)} question(s) pending; continuing with flagged values")
    return {"issues": _dump(issues), "pending_questions": pending}


@node("build_claims")
def build_claims(ctx: RunContext, state: dict) -> dict:
    from .. import validation
    from ..contracts import Knowledge

    hh = household_of(state)
    if hh is None:
        raise Degraded("no household data; claims cannot be attributed to members", {"claims": []})
    degr: list[str] = []
    try:
        from .. import knowledge as knowledge_mod

        kb = knowledge_mod.load()
    except DEGRADABLE as e:
        kb = Knowledge()
        degr.append(f"build_claims: knowledge base unavailable ({type(e).__name__}); codes unverified")
        ctx.trace.emit("build_claims", "degraded", degr[-1])
    claims = validation.build_claims(docs_of(state), hh, knowledge=kb, ledger=ctx.ledger, trace=ctx.trace)
    ctx.trace.emit("build_claims", "decision", f"built {len(claims)} claims",
                   claim_ids=[c.claim_id for c in claims])
    return {"claims": _dump(claims), "degradations": degr}


def route_after_claims(state: dict):
    if not state.get("claims"):
        return "finalize"
    return [Send("fetch_plans", {"run_id": state["run_id"], "plan_id": pid}) for pid in PLAN_IDS]


def _plan_from_yaml(settings: Settings, plan_id: str) -> PlanSchedule:
    try:
        from ..cob.plans import load_plan_yaml

        return load_plan_yaml(settings.plans_dir / f"{plan_id}.yaml")
    except (ImportError, AttributeError, NotImplementedError):
        return PlanSchedule.model_validate(yaml.safe_load((settings.plans_dir / f"{plan_id}.yaml").read_text()))


@node("fetch_plans")
def fetch_plans(ctx: RunContext, state: dict) -> dict:
    pid = state["plan_id"]
    gw = gateway_for(ctx)
    reason = ctx.gateway_error
    if gw is not None:
        try:
            plan = gw.get_plan(pid)
            ctx.trace.emit("fetch_plans", "tool_call", f"{pid} schedule from {plan.insurer} API",
                           plan_id=pid, version=plan.version)
            return {"plans": {pid: _dump(plan)}}
        except Exception as e:
            reason = f"{type(e).__name__}: {e}"
    ctx.trace.emit("fetch_plans", "fallback", f"{pid}: insurer API unavailable; using mock SOB file",
                   plan_id=pid, reason=reason)
    plan = _plan_from_yaml(ctx.settings, pid)
    ctx.ledger.add(kind="document", source=f"data/plans/{pid}.yaml", method="yaml-fallback",
                   quote=plan.name, detail={"reason": reason, "version": plan.version})
    raise Degraded(f"{pid} schedule loaded from local file (insurer API unavailable)",
                   {"plans": {pid: _dump(plan)}})


@node("preauth_check")
def preauth_check(ctx: RunContext, state: dict) -> dict:
    claims = claims_of(state)
    plans = plans_of(state)
    gw = gateway_for(ctx)
    reqs: list[PreAuthRequirement] = []
    fallbacks: list[str] = []
    for c in claims:
        cpts = [ln.cpt for ln in c.lines if ln.cpt]
        for pid in PLAN_IDS:
            got = None
            if gw is not None:
                try:
                    got = gw.preauth_requirements(pid, c.claim_id, cpts)
                    ctx.trace.emit("preauth_check", "tool_call", f"{pid} pre-auth rules for {c.claim_id}",
                                   plan_id=pid, claim_id=c.claim_id, cpts=cpts)
                except Exception as e:
                    ctx.trace.emit("preauth_check", "fallback", f"{pid} pre-auth API failed: {type(e).__name__}",
                                   plan_id=pid, claim_id=c.claim_id)
            if got is None and pid in plans:
                got = _preauth_from_schedule(ctx, plans[pid], c.claim_id, cpts)
                fallbacks.append(f"{pid}/{c.claim_id}")
            reqs.extend(got or [])
    required = [r for r in reqs if r.required]
    ctx.trace.emit("preauth_check", "decision", f"{len(required)} pre-auth requirement(s) found",
                   required=[f"{r.plan_id}:{r.cpt}" for r in required])
    update = {"preauth_requirements": _dump(reqs)}
    if fallbacks:
        raise Degraded(f"pre-auth rules read from plan schedules for {', '.join(fallbacks)}", update)
    return update


def _preauth_from_schedule(ctx: RunContext, plan: PlanSchedule, claim_id: str, cpts: list[str]):
    out = []
    rules = {str(r.get("cpt")): r for r in plan.preauth}
    for cpt in cpts:
        r = rules.get(cpt)
        if r is None:
            continue
        clause = r.get("clause")
        eid = ctx.ledger.add(kind="rule", source=clause or f"{plan.plan_id}.preauth", quote=plan.clauses.get(clause or ""),
                             method="plan-schedule")
        out.append(PreAuthRequirement(plan_id=plan.plan_id, insurer=plan.insurer, claim_id=claim_id, cpt=cpt,
                                      required=bool(r.get("required")),
                                      reason=plan.clauses.get(clause or "", "per plan schedule"),
                                      rule_refs=[clause] if clause else [], evidence_ids=[eid]))
    return out


def _non_claimable(state: dict) -> list[dict]:
    try:
        from ..validation import excluded_costs
    except ImportError:
        return []
    return [{"description": "Hinged knee brace" if "brace" in c.get("note", "").lower() else c.get("note", ""),
             "approximate": True, **c} for c in excluded_costs(docs_of(state))]


@node("cob")
def cob(ctx: RunContext, state: dict) -> dict:
    from .. import cob as cob_mod

    claims, hh, plans = claims_of(state), household_of(state), plans_of(state)
    missing = [p for p in PLAN_IDS if p not in plans]
    if not claims or hh is None or missing:
        raise Degraded(f"COB skipped: claims={len(claims)}, household={'yes' if hh else 'no'}, "
                       f"missing plans={missing}", {"cob": None})
    result = cob_mod.adjudicate(claims, hh, plans, mode=state.get("mode", "standard_cob"),
                                ledger=ctx.ledger, trace=ctx.trace,
                                non_claimable_costs=_non_claimable(state))
    ctx.trace.emit("cob", "decision", f"household OOP {result.household_oop_paise} paise",
                   household_oop_paise=result.household_oop_paise,
                   orders={c.claim_id: c.order for c in result.claims})
    update: dict = {"cob": _dump(result)}
    try:
        flows = cob_mod.cost_flows(result, claims)
        update["cost_flows"] = _dump(flows)
    except DEGRADABLE as e:
        update["degradations"] = [f"cob: cost flows unavailable ({type(e).__name__})"]
        ctx.trace.emit("cob", "degraded", update["degradations"][0])
    return update


def route_after_cob(state: dict) -> str:
    return "outputs" if state.get("cob") else "finalize"


@node("outputs")
def outputs(ctx: RunContext, state: dict) -> dict:
    from ..context import OutputContext

    cob_result = cob_of(state)
    hh = household_of(state)
    if cob_result is None or hh is None:
        raise Degraded("outputs skipped: no COB result")
    octx = OutputContext(household=hh, plans=plans_of(state), documents=docs_of(state),
                         claims=claims_of(state), cob=cob_result, preauth_requirements=preauth_of(state))
    gw = gateway_for(ctx)

    def run_letters() -> list[PreAuthLetter]:
        from .. import letters

        ctx.extras.setdefault("output_threads", {})["letters"] = threading.get_ident()
        return letters.generate_letters(octx, gateway=gw, ledger=ctx.ledger, trace=ctx.trace, out_dir=ctx.run_dir)

    def run_briefing() -> list[Briefing]:
        from .. import briefing

        ctx.extras.setdefault("output_threads", {})["briefing"] = threading.get_ident()
        return briefing.generate_briefings(octx, ledger=ctx.ledger, trace=ctx.trace, out_dir=ctx.run_dir)

    update: dict = {"degradations": []}
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="duco-out") as pool:
        futs = {"letters": pool.submit(run_letters), "briefings": pool.submit(run_briefing)}
        for key, fut in futs.items():
            try:
                update[key] = _dump(fut.result())
            except DEGRADABLE as e:
                msg = f"outputs: {key} unavailable ({type(e).__name__}: {str(e) or 'not implemented'})"
                update["degradations"].append(msg)
                update[key] = []
                ctx.trace.emit("outputs", "degraded", msg)
    return update


def compute_status(state: dict) -> str:
    issues = issues_of(state)
    letters = [PreAuthLetter.model_validate(x) for x in state.get("letters") or []]
    briefs = [Briefing.model_validate(x) for x in state.get("briefings") or []]
    if not state.get("documents") and not state.get("claims"):
        return "failed" if state.get("degradations") else "completed_with_warnings"
    blocked = any(l.status == "blocked" for l in letters) or any(b.status == "blocked" for b in briefs)
    warn = (bool(state.get("degradations")) or blocked or bool(state.get("pending_questions"))
            or any(i.severity in ("warning", "blocker") and not i.resolution for i in issues)
            or not state.get("cob"))
    return "completed_with_warnings" if warn else "completed"


@node("finalize")
def finalize(ctx: RunContext, state: dict) -> dict:
    issues = issues_of(state)
    known = {i.id for i in issues}
    for gi in getattr(ctx.gateway, "issues", None) or []:
        gi = Issue.model_validate(_dump(gi))
        if gi.id not in known:
            issues.append(gi)
            known.add(gi.id)
    state = {**state, "issues": _dump(issues)}
    status = compute_status(state)
    ctx.trace.emit("finalize", "decision", f"run {status}", status=status,
                   degradations=len(state.get("degradations") or []))
    from . import write_run

    write_run(ctx, {**state, "status": status})
    return {"status": status, "issues": state["issues"]}


def build_graph() -> StateGraph:
    g = StateGraph(PipelineState)
    g.add_node("start_services", start_services)
    g.add_node("load_household", load_household)
    g.add_node("intake", intake)
    g.add_node("validate", validate)
    g.add_node("reextract", reextract)
    g.add_node("human_review", human_review)
    g.add_node("build_claims", build_claims)
    g.add_node("fetch_plans", fetch_plans)
    g.add_node("preauth_check", preauth_check)
    g.add_node("cob", cob)
    g.add_node("outputs", outputs)
    g.add_node("finalize", finalize)

    g.add_edge(START, "start_services")
    g.add_edge("start_services", "load_household")
    g.add_edge("load_household", "intake")
    g.add_conditional_edges("intake", route_after_intake, {"validate": "validate", "finalize": "finalize"})
    g.add_conditional_edges("validate", route_after_validate,
                            {"reextract": "reextract", "human_review": "human_review",
                             "build_claims": "build_claims"})
    g.add_edge("reextract", "validate")
    g.add_edge("human_review", "build_claims")
    g.add_conditional_edges("build_claims", route_after_claims, ["fetch_plans", "finalize"])
    g.add_edge("fetch_plans", "preauth_check")
    g.add_edge("preauth_check", "cob")
    g.add_conditional_edges("cob", route_after_cob, {"outputs": "outputs", "finalize": "finalize"})
    g.add_edge("outputs", "finalize")
    g.add_edge("finalize", END)
    return g


def compile_graph(checkpointer=None, *, interactive: bool = False):
    return build_graph().compile(checkpointer=checkpointer,
                                 interrupt_before=["human_review"] if interactive else None)


def export_mermaid(path: Path | str | None = None) -> str:
    text = compile_graph().get_graph().draw_mermaid()
    if path is not None:
        Path(path).write_text(text)
    return text
