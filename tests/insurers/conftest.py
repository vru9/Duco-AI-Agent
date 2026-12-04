from __future__ import annotations

import httpx
import pytest

from duco.evidence import EvidenceLedger
from duco.insurers.client import InsurerGateway
from duco.insurers.server import asgi_transport, create_app
from duco.trace import TraceRecorder


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def make_gateway(tmp_path, sleeps, clock):
    created: list[InsurerGateway] = []

    def _make(profile: str = "off", transport=None, **kwargs) -> InsurerGateway:
        if transport is None:
            transport = {k: asgi_transport(create_app(k, profile=profile)) for k in ("insurer1", "insurer2")}
        gw = InsurerGateway(ledger=EvidenceLedger(), trace=TraceRecorder(), transport=transport,
                            cache_dir=tmp_path / "cache", sleep=sleeps.append, clock=clock, **kwargs)
        created.append(gw)
        return gw

    yield _make
    for gw in created:
        gw.close()


class Switchable:
    """Wraps a real in-process insurer and lets a test force failures."""

    def __init__(self, app) -> None:
        self.inner = asgi_transport(app)
        self.mode: str | None = None
        self.calls = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.mode == "down":
            return httpx.Response(503, json={"error": "down"})
        if self.mode == "connect":
            raise httpx.ConnectError("refused", request=request)
        if self.mode == "invalid":
            return httpx.Response(200, json={"response_id": "x"})
        return self.inner.handle_request(request)


def switchable(app) -> httpx.MockTransport:
    sw = Switchable(app)
    t = httpx.MockTransport(sw.handle_request)
    t.switch = sw  # type: ignore[attr-defined]
    return t
