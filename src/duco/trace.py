"""Append-only trace of agent state transitions, tool calls, retries and verifier outcomes."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Callable

from .contracts import TraceEvent


class TraceRecorder:
    def __init__(self, sink: Callable[[TraceEvent], None] | None = None) -> None:
        self._events: list[TraceEvent] = []
        self._lock = threading.Lock()
        self._sink = sink                         # e.g. append to out/runs/<id>/trace.jsonl, push to UI

    def emit(self, node: str, kind: str, message: str, **data: Any) -> TraceEvent:
        with self._lock:
            ev = TraceEvent(seq=len(self._events) + 1, ts=datetime.now(timezone.utc), node=node,
                            kind=kind, message=message, data=data)  # type: ignore[arg-type]
            self._events.append(ev)
        if self._sink:
            self._sink(ev)
        return ev

    @property
    def events(self) -> list[TraceEvent]:
        return list(self._events)


class NullTrace(TraceRecorder):
    """Use in unit tests when nothing needs recording."""
