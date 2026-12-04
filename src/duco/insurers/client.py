"""Resilient insurer gateway: validated responses, retries, circuit breakers and a last-known-good cache."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Literal, TypeVar

import httpx
from pydantic import BaseModel, Field, ValidationError
from tenacity import RetryCallState, Retrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ..config import Settings, get_settings
from ..contracts import (
    Accumulator,
    Coverage,
    Household,
    Issue,
    Person,
    PlanId,
    PlanSchedule,
    PreAuthRequirement,
    PreAuthSubmission,
)
from ..evidence import EvidenceLedger
from ..trace import TraceRecorder
from .server import load_household

PLAN_TO_INSURER: dict[str, str] = {"plan_a": "insurer1", "plan_b": "insurer2"}
INSURER_NAMES: dict[str, str] = {"insurer1": "Insurer1", "insurer2": "Insurer2"}
NODE = "insurer_gateway"

M = TypeVar("M", bound=BaseModel)


class PlanResponse(PlanSchedule):
    response_id: str
    served_at: datetime


class EligibilityResponse(BaseModel):
    response_id: str
    served_at: datetime
    member_id: str
    active: bool
    plan_id: PlanId
    insurer: str
    relationship: Literal["self", "spouse"]
    coverage: Coverage


class AccumulatorResponse(Accumulator):
    response_id: str
    served_at: datetime
    member_id: str


class RequirementRow(BaseModel):
    cpt: str
    required: bool
    clause_id: str
    clause_text: str


class RequirementsResponse(BaseModel):
    response_id: str
    served_at: datetime
    plan_id: PlanId
    insurer: str
    claim_id: str
    requirements: list[RequirementRow]
    not_listed: list[str] = Field(default_factory=list)


class PreAuthResponse(BaseModel):
    response_id: str
    served_at: datetime
    reference_id: str
    idempotency_key: str
    status: Literal["received", "approved", "pended", "denied"]
    submitted_at: datetime
    plan_id: PlanId
    insurer: str
    claim_id: str | None = None
    pend_reason: str | None = None
    replayed: bool = False


class InsurerError(Exception):
    pass


class InsurerUnavailable(InsurerError):
    def __init__(self, label: str, reason: str) -> None:
        super().__init__(f"{label} unavailable: {reason}")
        self.label, self.reason = label, reason


class InsurerRequestError(InsurerError):
    def __init__(self, label: str, status: int, detail: str) -> None:
        super().__init__(f"{label} rejected the request with HTTP {status}: {detail}")
        self.label, self.status, self.detail = label, status, detail


class _Retryable(Exception):
    def __init__(self, reason: str, *, status: int | None = None, retry_after: float | None = None,
                 kind: str = "transport") -> None:
        super().__init__(reason)
        self.reason, self.status, self.retry_after, self.kind = reason, status, retry_after, kind


class _CircuitOpen(Exception):
    pass


class CircuitBreaker:
    """closed -> open after N consecutive failures -> half_open after cooldown -> closed on success."""

    def __init__(self, name: str, *, failure_threshold: int = 3, cooldown_s: float = 2.0,
                 clock: Callable[[], float] = time.monotonic,
                 on_change: Callable[[str, CircuitBreaker, dict[str, Any]], None] | None = None) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.cooldown_s = cooldown_s
        self.state: Literal["closed", "open", "half_open"] = "closed"
        self.failures = 0
        self.opened_at: float | None = None
        self._clock = clock
        self._on_change = on_change
        self._lock = threading.Lock()

    def _notify(self, state: str, **data: Any) -> None:
        if self._on_change:
            self._on_change(state, self, data)

    def allow(self) -> bool:
        with self._lock:
            if self.state == "open":
                elapsed = self._clock() - (self.opened_at or 0.0)
                if elapsed < self.cooldown_s:
                    return False
                self.state = "half_open"
                half_open = True
            else:
                half_open = False
        if half_open:
            self._notify("half_open", elapsed_s=round(elapsed, 3))
        return True

    def record_success(self) -> None:
        with self._lock:
            previous = self.state
            self.state, self.failures, self.opened_at = "closed", 0, None
        if previous != "closed":
            self._notify("closed", previous=previous)

    def record_failure(self, reason: str) -> None:
        with self._lock:
            self.failures += 1
            trip = self.state == "half_open" or (self.state == "closed" and self.failures >= self.failure_threshold)
            if trip:
                previous = self.state
                self.state, self.opened_at = "open", self._clock()
        if trip:
            self._notify("open", previous=previous, consecutive_failures=self.failures, reason=reason,
                         cooldown_s=self.cooldown_s)


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    value = resp.headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            return max(0.0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError):
            return None


class InsurerGateway:
    def __init__(self, *, ledger: EvidenceLedger, trace: TraceRecorder, settings: Settings | None = None,
                 transport: httpx.BaseTransport | Mapping[str, httpx.BaseTransport] | None = None,
                 cache_dir: Path | str | None = None, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic, max_attempts: int = 4,
                 breaker_threshold: int = 3, breaker_cooldown_s: float = 2.0,
                 timeout: httpx.Timeout | None = None, node: str = NODE) -> None:
        self.settings = settings or get_settings()
        self.ledger = ledger
        self.trace = trace
        self.node = node
        self.max_attempts = max_attempts
        self.cache_dir = Path(cache_dir) if cache_dir else self.settings.root / "out" / ".cache" / "insurers"
        self._sleep = sleep
        self._backoff = wait_exponential_jitter(multiplier=0.25, max=4.0, jitter=0.25)
        timeout = timeout or httpx.Timeout(4.0, connect=2.0)
        urls = {"insurer1": self.settings.insurer1_url, "insurer2": self.settings.insurer2_url}
        self._clients: dict[str, httpx.Client] = {}
        for key, url in urls.items():
            t = transport.get(key) if isinstance(transport, Mapping) else transport
            self._clients[key] = httpx.Client(base_url=url, timeout=timeout, transport=t,
                                              headers={"User-Agent": "duco-agent/0.1"})
        self.breakers = {
            key: CircuitBreaker(INSURER_NAMES[key], failure_threshold=breaker_threshold,
                                cooldown_s=breaker_cooldown_s, clock=clock, on_change=self._on_breaker)
            for key in urls
        }
        self.evidence_by_source: dict[str, str] = {}
        self._issues: list[Issue] = []
        self._stale_insurers: set[str] = set()
        self._lock = threading.Lock()

    @property
    def issues(self) -> list[Issue]:
        return list(self._issues)

    def close(self) -> None:
        for c in self._clients.values():
            c.close()

    def __enter__(self) -> InsurerGateway:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def get_plan(self, plan_id: str) -> PlanSchedule:
        key = self._insurer_for(plan_id)
        resp, _ = self._call(key, "GET", f"/v1/plans/{plan_id}", PlanResponse)
        return PlanSchedule.model_validate(resp.model_dump(exclude={"response_id", "served_at"}))

    def get_household(self) -> Household:
        directory = load_household(self.settings.plans_dir)
        self.ledger.add(kind="document", source="data/plans/household.yaml", method="yaml",
                        detail={"used_for": "people and member ids; coverages and accumulators come from insurer APIs"})
        people = [Person.model_validate(p) for p in directory["people"]]
        coverages: list[Coverage] = []
        accumulators: list[Accumulator] = []
        for row in directory["coverages"]:
            key = self._insurer_for(row["plan_id"])
            member_id = row["member_id"]
            elig, eid = self._call(key, "GET", f"/v1/members/{member_id}/eligibility", EligibilityResponse)
            if not elig.active:
                self._issue("warning", "MEMBER_INACTIVE", f"{INSURER_NAMES[key]} reports member {member_id} inactive",
                            evidence_ids=[eid])
                continue
            coverages.append(elig.coverage)
            acc, _ = self._call(key, "GET", f"/v1/members/{member_id}/accumulators", AccumulatorResponse)
            accumulators.append(Accumulator.model_validate(
                acc.model_dump(exclude={"response_id", "served_at", "member_id"})))
        return Household(people=people, coverages=coverages, accumulators=accumulators)

    def preauth_requirements(self, plan_id: str, claim_id: str, cpts: Iterable[str]) -> list[PreAuthRequirement]:
        key = self._insurer_for(plan_id)
        body = {"claim_id": claim_id, "cpts": [str(c) for c in cpts]}
        resp, eid = self._call(key, "POST", "/v1/preauth/requirements", RequirementsResponse, body=body)
        rows = [
            PreAuthRequirement(plan_id=plan_id, insurer=resp.insurer, claim_id=claim_id, cpt=r.cpt,
                               required=r.required, reason=r.clause_text, rule_refs=[r.clause_id],
                               evidence_ids=[eid])
            for r in resp.requirements
        ]
        for cpt in resp.not_listed:
            self._issue("info", "PREAUTH_RULE_NOT_FOUND",
                        f"{resp.insurer} lists no pre-authorisation rule for CPT {cpt} on {claim_id}",
                        evidence_ids=[eid])
        return rows

    def submit_preauth(self, plan_id: str, payload: dict[str, Any], idempotency_key: str) -> PreAuthSubmission | None:
        key = self._insurer_for(plan_id)
        name = INSURER_NAMES[key]
        if key in self._stale_insurers:
            reason = f"{name} data in this run came from the stale cache"
            self.trace.emit(self.node, "decision", f"Refusing to submit pre-auth to {name}: {reason}",
                            insurer=name, plan_id=plan_id, idempotency_key=idempotency_key)
            self._preauth_not_submitted(name, plan_id, reason)
            return None
        try:
            resp, _ = self._call(key, "POST", "/v1/preauth", PreAuthResponse, body=payload,
                                 headers={"Idempotency-Key": idempotency_key}, use_cache=False)
        except InsurerError as exc:
            self._preauth_not_submitted(name, plan_id, str(exc))
            return None
        return PreAuthSubmission(reference_id=resp.reference_id, idempotency_key=resp.idempotency_key,
                                 status=resp.status, submitted_at=resp.submitted_at)

    def get_preauth(self, plan_id: str, reference_id: str) -> PreAuthSubmission:
        key = self._insurer_for(plan_id)
        resp, _ = self._call(key, "GET", f"/v1/preauth/{reference_id}", PreAuthResponse, use_cache=False)
        return PreAuthSubmission(reference_id=resp.reference_id, idempotency_key=resp.idempotency_key,
                                 status=resp.status, submitted_at=resp.submitted_at)

    def _insurer_for(self, plan_id: str) -> str:
        try:
            return PLAN_TO_INSURER[plan_id]
        except KeyError:
            raise ValueError(f"unknown plan {plan_id!r}") from None

    def _call(self, key: str, method: str, path: str, model: type[M], *, body: dict[str, Any] | None = None,
              headers: dict[str, str] | None = None, use_cache: bool = True) -> tuple[M, str]:
        name = INSURER_NAMES[key]
        label = f"{name} {method} {path}"
        breaker = self.breakers[key]
        client = self._clients[key]
        attempts = 0
        started = time.monotonic()

        def attempt() -> tuple[M, httpx.Response, Any]:
            nonlocal attempts
            if not breaker.allow():
                raise _CircuitOpen(label)
            attempts += 1
            try:
                resp = client.request(method, path, json=body, headers=headers)
            except httpx.TimeoutException as exc:
                failure = _Retryable(f"timeout ({type(exc).__name__})", kind="timeout")
            except httpx.TransportError as exc:
                failure = _Retryable(f"transport error ({type(exc).__name__})", kind="transport")
            else:
                failure = None
                status = resp.status_code
                if status == 429 or status >= 500:
                    failure = _Retryable(f"HTTP {status}", status=status, retry_after=_retry_after_seconds(resp),
                                         kind="http")
                elif status >= 400:
                    raise InsurerRequestError(label, status, resp.text[:200])
                else:
                    try:
                        data = resp.json()
                        parsed = model.model_validate(data)
                    except ValueError as exc:
                        kind = "schema" if isinstance(exc, ValidationError) else "malformed"
                        reason = (f"schema invalid ({exc.error_count()} errors)" if isinstance(exc, ValidationError)
                                  else "malformed JSON body")
                        failure = _Retryable(reason, status=status, kind=kind)
                        self.trace.emit(self.node, "validation_fail", f"{label}: {reason}; response rejected",
                                        insurer=name, endpoint=f"{method} {path}", attempt=attempts,
                                        body_bytes=len(resp.content), model=model.__name__)
            if failure is not None:
                breaker.record_failure(failure.reason)
                if breaker.state == "open":
                    raise _CircuitOpen(failure.reason) from failure
                raise failure
            breaker.record_success()
            return parsed, resp, data

        retryer = Retrying(stop=stop_after_attempt(self.max_attempts), wait=self._wait,
                           retry=retry_if_exception_type(_Retryable), sleep=self._sleep,
                           before_sleep=lambda rs: self._on_retry(name, label, rs), reraise=True)
        try:
            parsed, resp, data = retryer(attempt)
        except _CircuitOpen as exc:
            reason = f"circuit open after {attempts} attempt(s)"
            if attempts:
                reason += f": {exc}"
        except _Retryable as exc:
            reason = f"retries exhausted after {attempts} attempt(s): {exc.reason}"
        else:
            response_id = getattr(parsed, "response_id", None)
            eid = self.ledger.add(kind="api", source=label, method="api",
                                  detail={"response_id": response_id, "attempts": attempts, "stale": False,
                                          "status": resp.status_code, "url": str(resp.request.url)})
            self.evidence_by_source[label] = eid
            if use_cache:
                self._cache_write(key, method, path, body, data, response_id)
            self.trace.emit(self.node, "tool_call", f"{label} -> {resp.status_code} after {attempts} attempt(s)",
                            insurer=name, endpoint=f"{method} {path}", status=resp.status_code, attempts=attempts,
                            response_id=response_id, evidence_id=eid,
                            elapsed_ms=round((time.monotonic() - started) * 1000))
            return parsed, eid

        if use_cache:
            cached = self._cache_read(key, method, path, body, model)
            if cached is not None:
                parsed, entry, cache_path = cached
                with self._lock:
                    self._stale_insurers.add(key)
                eid = self.ledger.add(kind="api", source=label, method="api",
                                      detail={"response_id": entry.get("response_id"), "attempts": attempts,
                                              "stale": True, "cached_at": entry.get("cached_at"),
                                              "cache_path": str(cache_path), "reason": reason})
                self.evidence_by_source[label] = eid
                self.trace.emit(self.node, "degraded", f"{label} unavailable ({reason}); using last-known-good data",
                                insurer=name, endpoint=f"{method} {path}", reason=reason,
                                cached_at=entry.get("cached_at"), evidence_id=eid)
                self._issue("warning", "INSURER_DATA_STALE",
                            f"{name} was unavailable for {method} {path} ({reason}); used cached data from "
                            f"{entry.get('cached_at')}.", evidence_ids=[eid],
                            resolution="Continued with last-known-good insurer data; pre-auth submission is blocked.")
                return parsed, eid
        self.trace.emit(self.node, "error", f"{label} unavailable: {reason}", insurer=name,
                        endpoint=f"{method} {path}", reason=reason, cache_used=False)
        if use_cache:
            self._issue("blocker", "INSURER_UNAVAILABLE",
                        f"{name} was unavailable for {method} {path} ({reason}) and no cached data exists.")
        raise InsurerUnavailable(label, reason)

    def _wait(self, rs: RetryCallState) -> float:
        backoff = self._backoff(rs)
        exc = rs.outcome.exception() if rs.outcome else None
        retry_after = getattr(exc, "retry_after", None)
        return max(min(float(retry_after), 30.0), backoff) if retry_after is not None else backoff

    def _on_retry(self, name: str, label: str, rs: RetryCallState) -> None:
        exc = rs.outcome.exception() if rs.outcome else None
        wait_s = rs.next_action.sleep if rs.next_action else None
        self.trace.emit(self.node, "retry", f"{label}: {getattr(exc, 'reason', exc)}; retrying in {wait_s:.2f}s",
                        insurer=name, endpoint=label.split(" ", 1)[1], attempt=rs.attempt_number,
                        max_attempts=self.max_attempts, reason=getattr(exc, "reason", str(exc)),
                        failure_kind=getattr(exc, "kind", None), status=getattr(exc, "status", None),
                        retry_after=getattr(exc, "retry_after", None), wait_s=round(wait_s or 0.0, 3))

    def _on_breaker(self, state: str, breaker: CircuitBreaker, data: dict[str, Any]) -> None:
        if state == "open":
            self.trace.emit(self.node, "circuit_open", f"Circuit for {breaker.name} opened", insurer=breaker.name,
                            state=state, **data)
        elif state == "closed":
            self.trace.emit(self.node, "circuit_close", f"Circuit for {breaker.name} closed", insurer=breaker.name,
                            state=state, **data)
        else:
            self.trace.emit(self.node, "decision", f"Circuit for {breaker.name} half-open; sending probe request",
                            insurer=breaker.name, state=state, **data)

    def _cache_path(self, key: str, method: str, path: str, body: dict[str, Any] | None) -> Path:
        ident = json.dumps({"method": method, "path": path, "body": body}, sort_keys=True, default=str)
        return self.cache_dir / key / f"{hashlib.sha256(ident.encode()).hexdigest()[:16]}.json"

    def _cache_write(self, key: str, method: str, path: str, body: dict[str, Any] | None, data: Any,
                     response_id: str | None) -> None:
        target = self._cache_path(key, method, path, body)
        entry = {"insurer": INSURER_NAMES[key], "method": method, "path": path, "body": body,
                 "response_id": response_id, "cached_at": datetime.now(timezone.utc).isoformat(), "data": data}
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(entry, indent=2, default=str), encoding="utf-8")
            os.replace(tmp, target)
        except OSError as exc:
            self.trace.emit(self.node, "error", f"Could not write insurer cache {target}: {exc}", path=str(target))

    def _cache_read(self, key: str, method: str, path: str, body: dict[str, Any] | None,
                    model: type[M]) -> tuple[M, dict[str, Any], Path] | None:
        target = self._cache_path(key, method, path, body)
        try:
            entry = json.loads(target.read_text(encoding="utf-8"))
            return model.model_validate(entry["data"]), entry, target
        except (OSError, ValueError, KeyError):
            return None

    def _issue(self, severity: str, code: str, message: str, *, evidence_ids: list[str] | None = None,
               resolution: str | None = None, needs_user: bool = False, question: str | None = None) -> Issue:
        with self._lock:
            issue = Issue(id=f"ISS-INS-{len(self._issues) + 1:03d}", severity=severity, code=code,  # type: ignore[arg-type]
                          message=message, evidence_ids=evidence_ids or [], resolution=resolution,
                          needs_user=needs_user, question=question)
            self._issues.append(issue)
        return issue

    def _preauth_not_submitted(self, name: str, plan_id: str, reason: str) -> None:
        self._issue("warning", "PREAUTH_NOT_SUBMITTED", f"Pre-authorisation for {plan_id} was not submitted to {name}: "
                    f"{reason}", resolution="Letter kept as a draft; resubmit with the same Idempotency-Key once "
                    f"{name} is reachable with fresh data.")
