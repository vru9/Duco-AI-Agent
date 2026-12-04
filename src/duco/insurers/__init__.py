"""Mock insurer APIs + resilient gateway (owner: feature/mock-insurer-apis).

Contract:
    server.create_app(insurer_key: "insurer1"|"insurer2") -> FastAPI
    server.start_background(profile="demo") -> handle with .stop()   # both servers on settings URLs
    client.InsurerGateway(*, ledger, trace, settings=None)
        .get_plan(plan_id) -> PlanSchedule
        .get_household() -> Household            # coverages + accumulators from both insurers
        .preauth_requirements(plan_id, claim_id, cpts) -> list[PreAuthRequirement]
        .submit_preauth(plan_id, payload: dict, idempotency_key: str) -> PreAuthSubmission | None
"""
