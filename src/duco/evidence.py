"""Evidence ledger and assumptions register for one run."""

from __future__ import annotations

import threading

from .contracts import Assumption, Evidence


class EvidenceLedger:
    def __init__(self) -> None:
        self._items: dict[str, Evidence] = {}
        self._assumptions: dict[str, Assumption] = {}
        self._lock = threading.Lock()
        self._n = 0

    def add(self, **kwargs) -> str:
        """Record evidence and return its id (``ev-0001``)."""
        with self._lock:
            self._n += 1
            eid = f"ev-{self._n:04d}"
            self._items[eid] = Evidence(id=eid, **kwargs)
            return eid

    def get(self, eid: str) -> Evidence | None:
        return self._items.get(eid)

    def assume(self, aid: str, category: str, text: str) -> str:
        self._assumptions[aid] = Assumption(id=aid, category=category, text=text)  # type: ignore[arg-type]
        return aid

    @property
    def items(self) -> list[Evidence]:
        return list(self._items.values())

    @property
    def assumptions(self) -> list[Assumption]:
        return list(self._assumptions.values())
