"""FastAPI backend for the DuCO dashboard: run listing, live trace SSE, artifacts and the SPA.

With no real runs it serves the committed golden run in ``examples/golden-run`` read-only.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import importlib
import json
import os
import re
import secrets
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import pymupdf
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..config import get_settings

WEB_DIR = Path(__file__).resolve().parent
STATIC_DIR = WEB_DIR / "static"
EXAMPLE_DIR = get_settings().root / "examples" / "golden-run"
SAMPLE_ID = "sample"
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class RunRequest(BaseModel):
    mode: Literal["standard_cob", "irdai_choice"] = "standard_cob"


def safe_join(base: Path, rel: str) -> Path | None:
    """Resolve ``rel`` under ``base``; None if it escapes ``base``."""
    if not rel or "\x00" in rel or rel.startswith(("/", "\\")):
        return None
    base = base.resolve()
    try:
        target = (base / rel).resolve()
    except (OSError, RuntimeError):
        return None
    if target != base and not target.is_relative_to(base):
        return None
    return target


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class BasicAuth:
    """Require HTTP Basic auth with a shared password on every route except /healthz."""

    def __init__(self, app, password: str) -> None:
        self.app, self.password = app, password.encode()

    def _allowed(self, scope) -> bool:
        if scope.get("path") == "/healthz":
            return True
        header = dict(scope.get("headers") or []).get(b"authorization", b"")
        if not header.startswith(b"Basic "):
            return False
        try:
            given = base64.b64decode(header[6:], validate=True).partition(b":")[2]
        except (binascii.Error, ValueError):
            return False
        return secrets.compare_digest(given, self.password)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or self._allowed(scope):
            return await self.app(scope, receive, send)
        await Response("Authentication required.", status_code=401,
                       headers={"WWW-Authenticate": 'Basic realm="DuCO"'})(scope, receive, send)


def create_app(runs_dir: Path | None = None, inputs_dir: Path | None = None,
               password: str | None = None, example_dir: Path | None = None) -> FastAPI:
    settings = get_settings()
    runs_root = Path(runs_dir) if runs_dir else settings.runs_dir
    inputs_root = Path(inputs_dir) if inputs_dir else settings.inputs_dir
    example_root = Path(example_dir) if example_dir else EXAMPLE_DIR
    active: dict[str, dict[str, Any]] = {}
    lock = threading.Lock()

    app = FastAPI(title="DuCO-Agent dashboard", version="1.0")
    password = password if password is not None else os.getenv("DUCO_PASSWORD")
    if password:
        app.add_middleware(BasicAuth, password=password)

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    def real_run_dirs() -> list[Path]:
        if not runs_root.is_dir():
            return []
        return [p for p in runs_root.iterdir()
                if p.is_dir() and not p.is_symlink() and _ID_RE.match(p.name)]

    def summary(run_id: str, data: dict[str, Any] | None, fallback_created: str) -> dict[str, Any]:
        data = data or {}
        return {
            "id": run_id,
            "created_at": data.get("created_at", fallback_created),
            "status": data.get("status", "running"),
            "mode": data.get("mode"),
            "sample": False,
        }

    def list_real_runs() -> list[dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for d in real_run_dirs():
            data = _read_json(d / "run.json")
            if data is None and d.name not in active:
                continue
            created = datetime.fromtimestamp(d.stat().st_mtime, timezone.utc).isoformat()
            out[d.name] = summary(d.name, data, created)
        with lock:
            for rid, meta in active.items():
                if rid not in out:
                    out[rid] = {"id": rid, "created_at": meta["created_at"], "status": "running",
                                "mode": meta["mode"], "sample": False}
        return sorted(out.values(), key=lambda r: r["created_at"] or "", reverse=True)

    def load_sample() -> dict[str, Any]:
        data = _read_json(example_root / "run.json")
        if data is None:
            raise HTTPException(404, "No runs yet and the bundled example run is missing.")
        data["run_id"] = SAMPLE_ID
        return data

    def thread_alive(run_id: str) -> bool:
        with lock:
            meta = active.get(run_id)
        return bool(meta and meta["thread"].is_alive())

    def load_run(run_id: str) -> dict[str, Any]:
        if not _ID_RE.match(run_id):
            raise HTTPException(400, "Invalid run id.")
        if run_id == SAMPLE_ID and not list_real_runs():
            return load_sample()
        data = _read_json(runs_root / run_id / "run.json")
        if data is not None:
            return data
        with lock:
            meta = active.get(run_id)
        if meta:
            status = "running" if meta["thread"].is_alive() else "failed"
            stub: dict[str, Any] = {"run_id": run_id, "created_at": meta["created_at"],
                                    "status": status, "mode": meta["mode"]}
            if meta.get("error"):
                stub["degradations"] = [meta["error"]]
            return stub
        raise HTTPException(404, f"Run {run_id!r} not found.")

    @app.get("/api/runs")
    def list_runs() -> list[dict[str, Any]]:
        runs = list_real_runs()
        if runs:
            return runs
        sample = _read_json(example_root / "run.json")
        if sample is None:
            return []
        return [{"id": SAMPLE_ID, "created_at": sample.get("created_at"), "status": sample.get("status"),
                 "mode": sample.get("mode"), "sample": True}]

    @app.get("/api/runs/latest")
    def latest_run() -> dict[str, Any]:
        runs = list_real_runs()
        if not runs:
            return load_sample()
        return load_run(runs[0]["id"])

    @app.post("/api/runs")
    def start_run(req: RunRequest) -> JSONResponse:
        try:
            run_pipeline = getattr(importlib.import_module("duco.pipeline"), "run_pipeline")
        except (ImportError, AttributeError) as exc:
            raise HTTPException(501, f"Pipeline is not wired yet ({type(exc).__name__}: {exc}). "
                                     "Showing sample data until `duco run` is available.") from exc

        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
        meta: dict[str, Any] = {"mode": req.mode, "created_at": datetime.now(timezone.utc).isoformat(),
                                "error": None}

        def target() -> None:
            try:
                run_pipeline(mode=req.mode, run_id=run_id)
            except NotImplementedError as exc:
                meta["error"] = f"not_implemented: {exc}"
            except Exception as exc:  # noqa: BLE001
                meta["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                meta["done"] = True

        thread = threading.Thread(target=target, name=f"duco-run-{run_id}", daemon=True)
        meta["thread"] = thread
        with lock:
            if any(not m.get("done") for m in active.values()):
                raise HTTPException(409, "An analysis is already running. Open it from the sidebar, "
                                         "or start a new one when it finishes.")
            active[run_id] = meta
        thread.start()
        thread.join(timeout=0.3)
        if not thread.is_alive() and meta["error"] and meta["error"].startswith("not_implemented"):
            with lock:
                active.pop(run_id, None)
            raise HTTPException(501, "Pipeline is not implemented yet "
                                     f"({meta['error'].split(': ', 1)[-1] or 'NotImplementedError'}).")
        return JSONResponse({"run_id": run_id, "mode": req.mode}, status_code=202)

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        return load_run(run_id)

    @app.get("/api/runs/{run_id}/events")
    async def run_events(run_id: str) -> StreamingResponse:
        if not _ID_RE.match(run_id):
            raise HTTPException(400, "Invalid run id.")
        is_sample = run_id == SAMPLE_ID and not list_real_runs()
        run_dir = runs_root / run_id
        if not is_sample and not run_dir.is_dir() and run_id not in active:
            raise HTTPException(404, f"Run {run_id!r} not found.")

        def status_now() -> str:
            data = _read_json(run_dir / "run.json")
            if data and data.get("status") != "running":
                return data["status"]
            if thread_alive(run_id):
                return "running"
            if data is None and run_id in active:
                return "failed"
            return data.get("status", "running") if data else "unknown"

        async def stream():
            if is_sample:
                for ev in load_sample().get("trace", []):
                    yield f"event: trace\ndata: {json.dumps(ev)}\n\n"
                yield f"event: done\ndata: {json.dumps({'status': 'completed', 'sample': True})}\n\n"
                return
            trace_path = run_dir / "trace.jsonl"
            pos = 0
            idle = 0
            while True:
                if trace_path.exists():
                    with trace_path.open("r", encoding="utf-8") as fh:
                        fh.seek(pos)
                        while True:
                            line = fh.readline()
                            if not line or not line.endswith("\n"):
                                break
                            pos = fh.tell()
                            if line.strip():
                                yield f"event: trace\ndata: {line.strip()}\n\n"
                status = status_now()
                if status not in ("running", "unknown") or (status == "unknown" and idle > 20):
                    yield f"event: done\ndata: {json.dumps({'status': status})}\n\n"
                    return
                idle += 1
                if idle % 30 == 0:
                    yield ": keep-alive\n\n"
                await asyncio.sleep(0.5)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/runs/{run_id}/artifacts/{path:path}")
    def run_artifact(run_id: str, path: str) -> FileResponse:
        if not _ID_RE.match(run_id):
            raise HTTPException(404, "Artifact not found.")
        if run_id == SAMPLE_ID:
            if list_real_runs():
                raise HTTPException(404, "Artifact not found.")
            base = example_root
        else:
            base = runs_root / run_id
        target = safe_join(base, path)
        if target is None:
            raise HTTPException(400, "Invalid artifact path.")
        if not target.is_file():
            raise HTTPException(404, "Artifact not found.")
        return FileResponse(target)

    @app.get("/api/inputs/{name}")
    def input_file(name: str) -> FileResponse:
        if not _NAME_RE.match(name):
            raise HTTPException(400, "Invalid input name.")
        target = safe_join(inputs_root, name)
        if target is None:
            raise HTTPException(400, "Invalid input name.")
        if not target.is_file():
            raise HTTPException(404, "Input not found.")
        return FileResponse(target, content_disposition_type="inline", filename=target.name)

    @app.get("/api/inputs/{name}/pages/{page}.png")
    def input_page(name: str, page: int, dpi: int = 110) -> Response:
        if not _NAME_RE.match(name) or not name.lower().endswith(".pdf"):
            raise HTTPException(400, "Page previews are available for PDF inputs only.")
        target = safe_join(inputs_root, name)
        if target is None or not target.is_file():
            raise HTTPException(404, "Input not found.")
        with pymupdf.open(target) as pdf:
            if not 1 <= page <= pdf.page_count:
                raise HTTPException(404, "Page out of range.")
            png = pdf[page - 1].get_pixmap(dpi=max(48, min(dpi, 200))).tobytes("png")
        return Response(png, media_type="image/png", headers={"Cache-Control": "max-age=3600"})

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/", StaticFiles(directory=STATIC_DIR), name="static")
    return app
