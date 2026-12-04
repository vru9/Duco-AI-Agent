"""Sankey-style cost flows (bill -> insurers / member categories -> member) from a COBResult."""

from __future__ import annotations

from ..contracts import Claim, COBResult, CostFlow, FlowLink, FlowNode
from ..money import format_inr
from .engine import BREAKDOWN_KEYS, plan_label

_CATEGORY_LABELS = {
    "deductible": "Deductible",
    "coinsurance": "Coinsurance",
    "not_covered": "Not covered",
    "over_limit": "Over benefit limit",
}


class _Builder:
    def __init__(self, claim_id: str) -> None:
        self.claim_id = claim_id
        self.nodes: dict[str, FlowNode] = {}
        self.links: dict[tuple[str, str], int] = {}

    def node(self, nid: str, label: str, kind: str) -> str:
        self.nodes.setdefault(nid, FlowNode(id=nid, label=label, kind=kind))  # type: ignore[arg-type]
        return nid

    def link(self, source: str, target: str, value: int) -> None:
        if value > 0:
            self.links[(source, target)] = self.links.get((source, target), 0) + value

    def add_claim(self, r, claim: Claim | None) -> None:
        bill_label = f"{r.claim_id} bill {format_inr(r.billed_paise)}"
        if claim is not None:
            bill_label = f"{claim.provider} ({r.claim_id}) {format_inr(r.billed_paise)}"
        bill = self.node(f"bill:{r.claim_id}", bill_label, "bill")
        for adj in (r.primary, r.secondary):
            ins = self.node(adj.plan_id, f"{adj.insurer} ({plan_label(adj.plan_id)})", "insurer")
            self.link(bill, ins, adj.paid_paise)
        member = self.node("member", "Member", "member")
        for key in BREAKDOWN_KEYS:
            value = r.member_breakdown.get(key, 0)
            if value <= 0:
                continue
            kind = "not_covered" if key in ("not_covered", "over_limit") else "category"
            cat = self.node(f"member:{key}", _CATEGORY_LABELS[key], kind)
            self.link(bill, cat, value)
            self.link(cat, member, value)

    def build(self) -> CostFlow:
        labels = {nid: n.label for nid, n in self.nodes.items()}
        links = [FlowLink(source=s, target=t, value_paise=v, label=f"{labels[t]} {format_inr(v)}")
                 for (s, t), v in self.links.items()]
        return CostFlow(claim_id=self.claim_id, nodes=list(self.nodes.values()), links=links)


def cost_flows(cob: COBResult, claims: list[Claim] | None = None) -> list[CostFlow]:
    """One flow per claim plus a ``household`` flow. Link values sum exactly to each bill."""
    by_id = {c.claim_id: c for c in claims or []}
    flows = []
    household = _Builder("household")
    for r in cob.claims:
        b = _Builder(r.claim_id)
        b.add_claim(r, by_id.get(r.claim_id))
        flows.append(b.build())
        household.add_claim(r, by_id.get(r.claim_id))
    flows.append(household.build())
    return flows
