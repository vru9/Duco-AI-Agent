from __future__ import annotations

import httpx
import pytest

from duco.insurers.client import CircuitBreaker, InsurerUnavailable
from duco.insurers.server import asgi_transport, create_app

from .conftest import switchable


def kinds(gw, kind: str):
    return [e for e in gw.trace.events if e.kind == kind]


def codes(gw) -> list[str]:
    return [i.code for i in gw.issues]


def test_happy_path_all_endpoints(make_gateway):
    gw = make_gateway("off")
    plan = gw.get_plan("plan_a")
    assert plan.plan_id == "plan_a" and plan.coinsurance == {"insurer_pct": 80}
    reqs = gw.preauth_requirements("plan_b", "clm-aarav-acl", ["29888", "29881", "97110"])
    assert [(r.cpt, r.required) for r in reqs] == [("29888", True), ("29881", True), ("97110", False)]
    assert reqs[0].rule_refs == ["plan_b.sob.8.2"] and reqs[0].evidence_ids
    ev = gw.ledger.get(reqs[0].evidence_ids[0])
    assert ev.kind == "api" and ev.method == "api" and ev.source == "Insurer2 POST /v1/preauth/requirements"
    assert ev.detail["stale"] is False and ev.detail["attempts"] == 1 and ev.detail["response_id"]
    sub = gw.submit_preauth("plan_b", {"claim_id": "clm-aarav-acl", "cpts": ["29888"]}, "idem-1")
    assert sub is not None and sub.status == "received" and sub.reference_id.startswith("INS2-PA-")
    assert gw.get_preauth("plan_b", sub.reference_id).reference_id == sub.reference_id
    assert gw.ledger.get(gw.evidence_by_source["Insurer1 GET /v1/plans/plan_a"]).detail["stale"] is False
    assert not kinds(gw, "retry") and gw.issues == []


def test_get_household_merges_four_coverages_and_accumulators(make_gateway):
    gw = make_gateway("off")
    hh = gw.get_household()
    assert {p.id for p in hh.people} == {"priya", "aarav"}
    assert {(c.person_id, c.plan_id, c.relationship) for c in hh.coverages} == {
        ("priya", "plan_a", "self"), ("aarav", "plan_a", "spouse"),
        ("aarav", "plan_b", "self"), ("priya", "plan_b", "spouse")}
    assert len(hh.accumulators) == 4
    priya_a = next(a for a in hh.accumulators if a.person_id == "priya" and a.plan_id == "plan_a")
    assert priya_a.deductible_met_paise == 400000 and priya_a.plan_year == "2026"
    sources = {e.source for e in gw.ledger.items}
    assert "Insurer2 GET /v1/members/INS2-CHP-771093-02/accumulators" in sources


def test_demo_profile_retries_through_all_faults(make_gateway, sleeps):
    gw = make_gateway("demo")
    plan = gw.get_plan("plan_b")
    assert plan.plan_id == "plan_b"
    retries = kinds(gw, "retry")
    assert retries and retries[0].data["status"] == 503 and retries[0].data["insurer"] == "Insurer2"
    assert gw.ledger.get(gw.evidence_by_source["Insurer2 GET /v1/plans/plan_b"]).detail["attempts"] == 2

    reqs = gw.preauth_requirements("plan_a", "clm-aarav-acl", ["29888"])
    assert reqs[0].required is True
    r429 = [e for e in kinds(gw, "retry") if e.data["status"] == 429]
    assert r429 and r429[0].data["retry_after"] == 1.0
    assert sleeps[-1] >= 1.0

    hh = gw.get_household()
    assert len(hh.accumulators) == 4
    assert kinds(gw, "validation_fail")
    assert any(e.data["failure_kind"] == "malformed" for e in kinds(gw, "retry"))
    assert not kinds(gw, "circuit_open") and gw.issues == []


def test_retry_after_is_honoured(make_gateway, sleeps):
    calls = {"n": 0}
    inner = asgi_transport(create_app("insurer1", profile="off"))

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "3"}, json={"error": "slow down"})
        return inner.handle_request(request)

    gw = make_gateway(transport={"insurer1": httpx.MockTransport(handler)})
    assert gw.get_plan("plan_a").plan_id == "plan_a"
    assert sleeps == [3.0]
    assert kinds(gw, "retry")[0].data["wait_s"] == 3.0


def test_malformed_and_schema_invalid_bodies_are_rejected_then_retried(make_gateway):
    responses = iter([
        httpx.Response(200, content=b'{"response_id": "abc", "plan_id": "pla', headers={"content-type": "application/json"}),
        httpx.Response(200, json={"response_id": "abc", "served_at": "2026-11-01T00:00:00Z", "plan_id": "plan_a"}),
    ])
    inner = asgi_transport(create_app("insurer1", profile="off"))

    def handler(request: httpx.Request) -> httpx.Response:
        return next(responses, None) or inner.handle_request(request)

    gw = make_gateway(transport={"insurer1": httpx.MockTransport(handler)})
    assert gw.get_plan("plan_a").name.startswith("Insurer1")
    assert [e.data["failure_kind"] for e in kinds(gw, "retry")] == ["malformed", "schema"]
    assert len(kinds(gw, "validation_fail")) == 2


def test_timeouts_are_retried(make_gateway):
    inner = asgi_transport(create_app("insurer2", profile="off"))
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return inner.handle_request(request)

    gw = make_gateway(transport={"insurer2": httpx.MockTransport(handler)})
    assert gw.get_plan("plan_b").plan_id == "plan_b"
    assert kinds(gw, "retry")[0].data["failure_kind"] == "timeout"


def test_breaker_opens_after_three_failures_and_half_opens(make_gateway, clock):
    t = switchable(create_app("insurer2", profile="off"))
    gw = make_gateway(transport={"insurer2": t})
    t.switch.mode = "down"
    with pytest.raises(InsurerUnavailable):
        gw.get_plan("plan_b")
    assert t.switch.calls == 3 and len(kinds(gw, "retry")) == 2
    opened = kinds(gw, "circuit_open")
    assert len(opened) == 1 and opened[0].data["consecutive_failures"] == 3
    assert gw.breakers["insurer2"].state == "open"
    assert "INSURER_UNAVAILABLE" in codes(gw)

    with pytest.raises(InsurerUnavailable):
        gw.get_plan("plan_b")
    assert t.switch.calls == 3

    clock.now += 2.5
    t.switch.mode = None
    assert gw.get_plan("plan_b").plan_id == "plan_b"
    assert any(e.data.get("state") == "half_open" for e in kinds(gw, "decision"))
    assert kinds(gw, "circuit_close") and gw.breakers["insurer2"].state == "closed"


def test_half_open_probe_failure_reopens():
    events = []
    now = [0.0]
    br = CircuitBreaker("X", failure_threshold=3, cooldown_s=2.0, clock=lambda: now[0],
                        on_change=lambda s, b, d: events.append(s))
    for _ in range(3):
        br.record_failure("boom")
    assert br.state == "open" and not br.allow()
    now[0] = 2.0
    assert br.allow() and br.state == "half_open"
    br.record_failure("still down")
    assert br.state == "open" and events == ["open", "half_open", "open"]


def test_stale_cache_fallback_and_submit_refuses(make_gateway, clock):
    t = switchable(create_app("insurer2", profile="off"))
    gw = make_gateway(transport={"insurer2": t})
    fresh = gw.preauth_requirements("plan_b", "clm-aarav-acl", ["29888"])
    gw.get_plan("plan_b")

    t.switch.mode = "connect"
    stale = gw.preauth_requirements("plan_b", "clm-aarav-acl", ["29888"])
    assert [(r.cpt, r.required, r.rule_refs) for r in stale] == [(r.cpt, r.required, r.rule_refs) for r in fresh]
    ev = gw.ledger.get(stale[0].evidence_ids[0])
    assert ev.detail["stale"] is True and ev.detail["cached_at"]
    assert kinds(gw, "degraded") and kinds(gw, "circuit_open")
    stale_issue = next(i for i in gw.issues if i.code == "INSURER_DATA_STALE")
    assert stale_issue.severity == "warning" and stale_issue.evidence_ids == [ev.id]

    assert gw.get_plan("plan_b").plan_id == "plan_b"
    assert codes(gw).count("INSURER_DATA_STALE") == 2

    clock.now += 5
    t.switch.mode = None
    calls_before = t.switch.calls
    assert gw.submit_preauth("plan_b", {"claim_id": "clm-aarav-acl", "cpts": ["29888"]}, "idem-x") is None
    assert t.switch.calls == calls_before
    assert "PREAUTH_NOT_SUBMITTED" in codes(gw)


def test_submit_preauth_never_uses_cache_when_insurer_down(make_gateway):
    t = switchable(create_app("insurer1", profile="off"))
    gw = make_gateway(transport={"insurer1": t})
    payload = {"claim_id": "clm-aarav-acl", "cpts": ["29888"]}
    assert gw.submit_preauth("plan_a", payload, "idem-1") is not None
    t.switch.mode = "down"
    assert gw.submit_preauth("plan_a", payload, "idem-1") is None
    assert "PREAUTH_NOT_SUBMITTED" in codes(gw) and not kinds(gw, "degraded")


def test_idempotent_preauth_returns_same_reference(make_gateway):
    responses = []
    inner = asgi_transport(create_app("insurer1", profile="off"))

    def handler(request: httpx.Request) -> httpx.Response:
        resp = inner.handle_request(request)
        responses.append(resp)
        if len(responses) == 1:
            return httpx.Response(200, content=resp.content[:20], headers={"content-type": "application/json"})
        return resp

    gw = make_gateway(transport={"insurer1": httpx.MockTransport(handler)})
    payload = {"claim_id": "clm-aarav-acl", "cpts": ["29888", "29881"]}
    first = gw.submit_preauth("plan_a", payload, "idem-acl-1")
    second = gw.submit_preauth("plan_a", payload, "idem-acl-1")
    assert first is not None and second is not None
    assert first.reference_id == second.reference_id
    assert kinds(gw, "retry")


def test_schema_invalid_exhausts_retries_without_passing_bad_data(make_gateway):
    t = switchable(create_app("insurer1", profile="off"))
    t.switch.mode = "invalid"
    gw = make_gateway(transport={"insurer1": t}, breaker_threshold=10)
    with pytest.raises(InsurerUnavailable):
        gw.get_plan("plan_a")
    assert t.switch.calls == 4
    assert len(kinds(gw, "validation_fail")) == 4 and len(kinds(gw, "retry")) == 3


@pytest.mark.parametrize("seed", [1, 7, 42])
def test_chaos_profile_never_leaks_bad_data(make_gateway, seed):
    transports = {}
    for key in ("insurer1", "insurer2"):
        app = create_app(key, profile="chaos", seed=seed)
        app.state.faults.latency_s = lambda: 0.0
        transports[key] = asgi_transport(app)
    gw = make_gateway(transport=transports, breaker_threshold=10)
    try:
        hh = gw.get_household()
        assert len(hh.coverages) == 4 and len(hh.accumulators) == 4
        assert gw.get_plan("plan_a").plan_id == "plan_a"
    except InsurerUnavailable:
        assert "INSURER_UNAVAILABLE" in codes(gw)
    assert kinds(gw, "retry")
