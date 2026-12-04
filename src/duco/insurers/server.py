"""Mock insurer APIs (FastAPI) serving data/plans YAML, with demo/chaos fault injection."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ..config import Settings, get_settings

INSURERS: dict[str, dict[str, str]] = {
    "insurer1": {"plan_id": "plan_a", "insurer": "Insurer1", "prefix": "INS1"},
    "insurer2": {"plan_id": "plan_b", "insurer": "Insurer2", "prefix": "INS2"},
}
PROFILES = ("off", "demo", "chaos")
CHAOS_RATE = 0.30



@lru_cache(maxsize=8)
def _load_yaml(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_plan(plan_id: str, plans_dir: Path | None = None) -> dict[str, Any]:
    plans_dir = plans_dir or get_settings().plans_dir
    return _load_yaml(str(plans_dir / f"{plan_id}.yaml"))


def load_household(plans_dir: Path | None = None) -> dict[str, Any]:
    plans_dir = plans_dir or get_settings().plans_dir
    return _load_yaml(str(plans_dir / "household.yaml"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _envelope(**body: Any) -> dict[str, Any]:
    return {"response_id": str(uuid.uuid4()), "served_at": _now(), **body}


class PreAuthRequirementsRequest(BaseModel):
    claim_id: str
    cpts: list[str] = Field(min_length=1)



@dataclass
class FaultInjector:
    insurer_key: str
    profile: str = "demo"
    seed: int = 7
    rate: float = CHAOS_RATE
    fired: set[str] = field(default_factory=set)
    log: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.profile not in PROFILES:
            raise ValueError(f"unknown fault profile {self.profile!r}; expected one of {PROFILES}")
        self._rng = random.Random(f"{self.seed}:{self.insurer_key}")
        self._lock = threading.Lock()

    def reset(self, profile: str | None = None, seed: int | None = None) -> None:
        with self._lock:
            if profile is not None:
                if profile not in PROFILES:
                    raise ValueError(f"unknown fault profile {profile!r}")
                self.profile = profile
            if seed is not None:
                self.seed = seed
            self.fired.clear()
            self.log.clear()
            self._rng = random.Random(f"{self.seed}:{self.insurer_key}")

    def _once(self, key: str) -> bool:
        if key in self.fired:
            return False
        self.fired.add(key)
        return True

    def decide(self, method: str, path: str) -> str | None:
        if not path.startswith("/v1/"):
            return None
        with self._lock:
            fault: str | None = None
            if self.profile == "demo":
                if (self.insurer_key == "insurer2" and method == "GET"
                        and path == "/v1/plans/plan_b" and self._once("plan_503")):
                    fault = "503"
                elif (self.insurer_key == "insurer1" and method == "POST"
                        and path == "/v1/preauth/requirements" and self._once("preauth_req_429")):
                    fault = "429"
                elif (self.insurer_key == "insurer1" and method == "GET"
                        and re.fullmatch(r"/v1/members/[^/]+/accumulators", path)
                        and self._once("accumulators_malformed")):
                    fault = "malformed"
            elif self.profile == "chaos":
                if self._rng.random() < self.rate:
                    fault = self._rng.choice(["503", "429", "latency", "malformed"])
            if fault:
                self.log.append({"ts": _now(), "method": method, "path": path, "fault": fault})
            return fault

    def latency_s(self) -> float:
        with self._lock:
            return self._rng.choice([0.4, 0.8, 1.5, 6.0])  # 6s exceeds the gateway read timeout


def _install_faults(app: FastAPI, injector: FaultInjector) -> None:
    @app.middleware("http")
    async def fault_middleware(request: Request, call_next):  # noqa: ANN001
        fault = injector.decide(request.method, request.url.path)
        if fault == "503":
            return JSONResponse({"error": "service_unavailable", "injected_fault": True}, status_code=503)
        if fault == "429":
            return JSONResponse({"error": "rate_limited", "injected_fault": True}, status_code=429,
                                headers={"Retry-After": "1"})
        if fault == "latency":
            await asyncio.sleep(injector.latency_s())
        response = await call_next(request)
        if fault == "malformed":
            body = b"".join([chunk async for chunk in response.body_iterator])
            truncated = body[: max(1, len(body) // 2)]
            headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
            return Response(content=truncated, status_code=response.status_code, headers=headers,
                            media_type="application/json")
        return response



def create_app(insurer_key: str, *, profile: str | None = None, seed: int | None = None,
               settings: Settings | None = None) -> FastAPI:
    if insurer_key not in INSURERS:
        raise ValueError(f"unknown insurer {insurer_key!r}; expected one of {sorted(INSURERS)}")
    settings = settings or get_settings()
    meta = INSURERS[insurer_key]
    plan_id, insurer_name, prefix = meta["plan_id"], meta["insurer"], meta["prefix"]
    profile = profile or os.getenv("DUCO_FAULT_PROFILE") or settings.fault_profile
    seed = seed if seed is not None else int(os.getenv("DUCO_FAULT_SEED", "7"))
    injector = FaultInjector(insurer_key=insurer_key, profile=profile, seed=seed)

    app = FastAPI(title=f"{insurer_name} mock API (MOCK DATA)", version="1.0")
    app.state.insurer_key = insurer_key
    app.state.faults = injector
    preauths: dict[str, dict[str, Any]] = {}
    by_reference: dict[str, dict[str, Any]] = {}
    lock = threading.Lock()

    def plan() -> dict[str, Any]:
        return load_plan(plan_id, settings.plans_dir)

    def member(member_id: str) -> dict[str, Any]:
        for cov in load_household(settings.plans_dir)["coverages"]:
            if cov["member_id"] == member_id and cov["plan_id"] == plan_id:
                return cov
        raise HTTPException(status_code=404, detail=f"member {member_id} not found at {insurer_name}")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "insurer_key": insurer_key, "insurer": insurer_name,
                "plan_id": plan_id, "fault_profile": injector.profile}

    @app.get("/v1/plans/{req_plan_id}")
    def get_plan(req_plan_id: str) -> dict[str, Any]:
        if req_plan_id != plan_id:
            raise HTTPException(status_code=404, detail=f"plan {req_plan_id} not served by {insurer_name}")
        return _envelope(**plan())

    @app.get("/v1/members/{member_id}/eligibility")
    def eligibility(member_id: str) -> dict[str, Any]:
        cov = member(member_id)
        return _envelope(member_id=member_id, active=True, plan_id=plan_id, insurer=insurer_name,
                         relationship=cov["relationship"], coverage=dict(cov))

    @app.get("/v1/members/{member_id}/accumulators")
    def accumulators(member_id: str) -> dict[str, Any]:
        cov = member(member_id)
        for acc in load_household(settings.plans_dir)["accumulators"]:
            if acc["person_id"] == cov["person_id"] and acc["plan_id"] == plan_id:
                return _envelope(member_id=member_id, **acc)
        raise HTTPException(status_code=404, detail=f"no accumulators for {member_id}")

    @app.post("/v1/preauth/requirements")
    def preauth_requirements(req: PreAuthRequirementsRequest) -> dict[str, Any]:
        p = plan()
        rules = {str(r["cpt"]): r for r in p.get("preauth", [])}
        rows, not_listed = [], []
        for cpt in req.cpts:
            rule = rules.get(str(cpt))
            if rule is None:
                not_listed.append(cpt)
                continue
            clause_id = rule["clause"]
            rows.append({"cpt": str(cpt), "required": bool(rule["required"]), "clause_id": clause_id,
                         "clause_text": p.get("clauses", {}).get(clause_id, "")})
        return _envelope(plan_id=plan_id, insurer=insurer_name, claim_id=req.claim_id,
                         requirements=rows, not_listed=not_listed)

    @app.post("/v1/preauth")
    def submit_preauth(payload: dict[str, Any],
                       idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
        if not idempotency_key:
            raise HTTPException(status_code=400, detail="Idempotency-Key header is required")
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        with lock:
            existing = preauths.get(idempotency_key)
            if existing is not None:
                if existing["payload_sha256"] != digest:
                    raise HTTPException(status_code=409,
                                        detail="Idempotency-Key reused with a different payload")
                return _envelope(**existing, replayed=True)
            missing = [k for k in ("claim_id", "cpts") if not payload.get(k)]
            record = {
                "reference_id": f"{prefix}-PA-{uuid.uuid4().hex[:10].upper()}",
                "idempotency_key": idempotency_key,
                "status": "pended" if missing else "received",
                "pend_reason": f"missing fields: {', '.join(missing)}" if missing else None,
                "submitted_at": _now(),
                "plan_id": plan_id,
                "insurer": insurer_name,
                "claim_id": payload.get("claim_id"),
                "payload_sha256": digest,
            }
            preauths[idempotency_key] = record
            by_reference[record["reference_id"]] = record
        return _envelope(**record, replayed=False)

    @app.get("/v1/preauth/{reference_id}")
    def get_preauth(reference_id: str) -> dict[str, Any]:
        record = by_reference.get(reference_id)
        if record is None:
            raise HTTPException(status_code=404, detail=f"pre-auth {reference_id} not found")
        return _envelope(**record)

    @app.get("/admin/faults")
    def faults() -> dict[str, Any]:
        return {"profile": injector.profile, "seed": injector.seed, "fired": sorted(injector.fired),
                "log": injector.log}

    @app.post("/admin/faults/reset")
    def reset_faults(profile: str | None = None) -> dict[str, Any]:
        try:
            injector.reset(profile=profile)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"profile": injector.profile, "reset": True}

    _install_faults(app, injector)
    return app


def asgi_transport(app: FastAPI) -> httpx.BaseTransport:
    """A sync httpx transport that serves requests in-process from ``app`` (no network, no ports)."""
    from fastapi.testclient import TestClient

    tc = TestClient(app, raise_server_exceptions=True)

    def handler(request: httpx.Request) -> httpx.Response:
        r = tc.request(request.method, request.url.raw_path.decode(), headers=dict(request.headers),
                       content=request.content)
        headers = {k: v for k, v in r.headers.items() if k.lower() not in ("content-length", "content-encoding")}
        return httpx.Response(r.status_code, headers=headers, content=r.content)

    return httpx.MockTransport(handler)


def inprocess_transports(profile: str = "off", seed: int | None = None) -> dict[str, httpx.BaseTransport]:
    """``{"insurer1": transport, "insurer2": transport}`` for ``InsurerGateway(transport=...)`` in tests."""
    return {key: asgi_transport(create_app(key, profile=profile, seed=seed)) for key in INSURERS}



class _BackgroundHandle:
    def __init__(self) -> None:
        self.servers: list[Any] = []
        self.threads: list[threading.Thread] = []
        self.reused: list[str] = []
        self.started: list[str] = []
        self.urls: dict[str, str] = {}

    def stop(self, timeout: float = 5.0) -> None:
        for server in self.servers:
            server.should_exit = True
        for t in self.threads:
            t.join(timeout=timeout)
        self.servers.clear()
        self.threads.clear()

    def __enter__(self) -> "_BackgroundHandle":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop()


def _healthy(url: str, insurer_key: str) -> bool:
    try:
        r = httpx.get(f"{url.rstrip('/')}/health", timeout=0.5)
        return r.status_code == 200 and r.json().get("insurer_key") == insurer_key
    except Exception:  # noqa: BLE001
        return False


def start_background(profile: str = "demo", *, settings: Settings | None = None, seed: int | None = None,
                     ready_timeout: float = 10.0) -> _BackgroundHandle:
    """Run both mock insurers on the settings URLs in daemon threads; reuse ports already healthy."""
    import uvicorn

    settings = settings or get_settings()
    handle = _BackgroundHandle()
    for key, url in (("insurer1", settings.insurer1_url), ("insurer2", settings.insurer2_url)):
        handle.urls[key] = url
        if _healthy(url, key):
            handle.reused.append(key)
            continue
        parsed = urlparse(url)
        config = uvicorn.Config(create_app(key, profile=profile, seed=seed, settings=settings),
                                host=parsed.hostname or "127.0.0.1", port=parsed.port or 80,
                                log_level="warning", access_log=False, lifespan="off")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, name=f"duco-{key}", daemon=True)
        thread.start()
        handle.servers.append(server)
        handle.threads.append(thread)
        handle.started.append(key)
    deadline = time.monotonic() + ready_timeout
    for key in handle.started:
        while not _healthy(handle.urls[key], key):
            if time.monotonic() > deadline:
                handle.stop()
                raise RuntimeError(f"mock {key} did not become healthy at {handle.urls[key]}")
            time.sleep(0.05)
    return handle
