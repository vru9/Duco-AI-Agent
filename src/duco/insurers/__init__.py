"""Mock insurer APIs + resilient gateway (owner: feature/mock-insurer-apis).

Contract:
    server.create_app(insurer_key: "insurer1"|"insurer2", *, profile=None, seed=None) -> FastAPI
    server.start_background(profile="demo") -> handle with .stop()   # both servers on settings URLs
    server.inprocess_transports(profile="off") -> {"insurer1": transport, "insurer2": transport}  # tests, no ports
    client.InsurerGateway(*, ledger, trace, settings=None, transport=None, cache_dir=None)
        .get_plan(plan_id) -> PlanSchedule
        .get_household() -> Household            # coverages + accumulators from both insurers
        .preauth_requirements(plan_id, claim_id, cpts) -> list[PreAuthRequirement]
        .submit_preauth(plan_id, payload: dict, idempotency_key: str) -> PreAuthSubmission | None
        .issues -> list[Issue]                   # INSURER_DATA_STALE, INSURER_UNAVAILABLE, PREAUTH_NOT_SUBMITTED
        .evidence_by_source -> {"Insurer2 GET /v1/plans/plan_b": "ev-0003", ...}
    Raises client.InsurerUnavailable when an insurer is down and no cached data exists.
"""
