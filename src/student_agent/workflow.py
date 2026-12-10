"""Multi-agent workflow for the Day 24 complaint investigation.

Coordinator -> specialist agents (order, payment, shipment, refund, policy) -> verifier.

* Every fact used in a conclusion comes from MCP evidence fetched for *this* case; the
  customer message is only used to route work (which specialist to ask), never as data.
* Each specialist calls only the tools of its own domain (see ``AGENT_TOOLS``).
* The verifier calls no tool: it checks the draft output and downgrades it when an
  invariant fails, instead of "fixing" the answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

# --- agent permissions --------------------------------------------------------------------
AGENT_TOOLS: dict[str, frozenset[str]] = {
    "order-agent": frozenset({"get_order", "get_order_items"}),
    "payment-agent": frozenset({"get_payments"}),
    "shipment-agent": frozenset({"get_shipment"}),
    "refund-agent": frozenset({"get_refunds"}),
    "policy-agent": frozenset({"get_policy"}),
}

MONEY_TOL = 0.01

CONF_CERTAIN = 0.92  # rule matched directly on evidence
CONF_CONFLICT = 0.85  # conclusion depends on resolving a source conflict
CONF_UNSUPPORTED = 0.85  # evidence contradicts the claim
CONF_INSUFFICIENT = 0.3  # no evidence to conclude
CONF_DOWNGRADED = 0.25  # verifier found an inconsistency

# --- intent routing (customer message -> which specialists to ask) ------------------------
INTENT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("refund", re.compile(r"refund", re.I)),
    ("unavailable", re.compile(r"out of stock|unavailable", re.I)),
    ("canceled", re.compile(r"cancel", re.I)),
    ("payment", re.compile(
        r"twice|double charge|more than one charge|same charge|charged more|"
        r"does not match|several payments|payment of my order|overcharg", re.I)),
    ("delivery", re.compile(r"late|promised date|never received|not received|delay", re.I)),
]


def detect_intents(message: str) -> set[str]:
    return {name for name, pattern in INTENT_PATTERNS if pattern.search(message or "")}


# --- helpers ------------------------------------------------------------------------------
def _ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "").replace("T", " "))


def _money(value: float) -> float:
    return round(float(value) + 1e-9, 2)


@dataclass
class Evidence:
    tool: str
    ref: str
    data: dict[str, Any]

    @property
    def found(self) -> bool:
        return bool(self.data.get("found", True))


@dataclass
class Finding:
    """What a specialist hands back to the coordinator."""

    agent: str
    code: str
    evidence: list[Evidence] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)


class CaseContext:
    """Per-case envelope shared by the agents: case_id correlation, trace helpers and the
    set of refs that were really received in this case (used by the verifier)."""

    def __init__(self, case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter):
        self.case = case
        self.cid: str = case["case_id"]
        self.gateway = gateway
        self.trace = trace
        self.received_refs: set[str] = set()
        self.consumed_refs: set[str] = set()

    async def fetch(self, agent: str, tool: str, **args: str) -> Evidence:
        if tool not in AGENT_TOOLS[agent]:
            raise PermissionError(f"{agent} may not call {tool}")
        envelope = await self.gateway.call(tool, case_id=self.cid, **args)
        evidence = Evidence(tool, envelope["evidence_ref"], envelope["data"])
        self.received_refs.add(evidence.ref)
        return evidence

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def consumed(self, agent: str, evidence: Evidence) -> None:
        self.consumed_refs.add(evidence.ref)
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=evidence.tool, evidence_refs=[evidence.ref])

    def handoff(self, finding: Finding) -> Finding:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=finding.agent,
                        target="coordinator", decision_code=finding.code,
                        evidence_refs=[e.ref for e in finding.evidence] or None)
        return finding


# --- specialist agents --------------------------------------------------------------------
async def order_agent(ctx: CaseContext, order_id: str, *, with_items: bool) -> Finding:
    agent = "order-agent"
    ctx.assign(agent, "LOOKUP_ORDER_ITEMS" if with_items else "LOOKUP_ORDER")
    order = await ctx.fetch(agent, "get_order", order_id=order_id)
    ctx.consumed(agent, order)
    if not order.found:
        return ctx.handoff(Finding(agent, "ORDER_NOT_FOUND", [order]))
    finding = Finding(agent, "ORDER_FOUND", [order], {"order": order.data})
    if with_items:
        items = await ctx.fetch(agent, "get_order_items", order_id=order_id)
        ctx.consumed(agent, items)
        rows = items.data.get("items", [])
        finding.evidence.append(items)
        finding.facts.update(
            items=rows,
            goods_total=_money(sum(r["price"] + r["freight_value"] for r in rows)),
            freight_total=_money(sum(r["freight_value"] for r in rows)),
            latest_shipping_limit=max((r["shipping_limit_date"] for r in rows), default=None),
        )
    return ctx.handoff(finding)


async def payment_agent(ctx: CaseContext, order_id: str, goods_total: float | None) -> Finding:
    agent = "payment-agent"
    ctx.assign(agent, "CHECK_PAYMENTS")
    ev = await ctx.fetch(agent, "get_payments", order_id=order_id)
    ctx.consumed(agent, ev)
    captures = [p for p in ev.data.get("payments", []) if p.get("status") == "captured"]
    total = _money(sum(p["payment_value"] for p in captures))
    facts: dict[str, Any] = {"captures": captures, "captured_total": total}

    # duplicate: same authorization_id and same amount captured more than once
    seen: dict[tuple[str, float], dict[str, Any]] = {}
    duplicates: list[dict[str, Any]] = []
    for p in sorted(captures, key=lambda p: (p.get("captured_at") or "", p["payment_sequential"])):
        key = (p["authorization_id"], _money(p["payment_value"]))
        if key in seen:
            duplicates.append(p)
        else:
            seen[key] = p
    facts["duplicates"] = duplicates

    if not captures:
        code = "NO_CAPTURE"
    elif duplicates:
        code = "DUPLICATE_CAPTURE"
    elif goods_total is not None and total > goods_total + MONEY_TOL:
        code = "OVERCHARGE"
        facts["overcharge"] = _money(total - goods_total)
    elif goods_total is not None and len(captures) > 1 and abs(total - goods_total) <= MONEY_TOL:
        code = "SPLIT_PAYMENT_MATCHES_TOTAL"
    elif goods_total is not None and abs(total - goods_total) <= MONEY_TOL:
        code = "PAYMENT_MATCHES_TOTAL"
    else:
        code = "CAPTURED"
    return ctx.handoff(Finding(agent, code, [ev], facts))


async def shipment_agent(ctx: CaseContext, order: dict[str, Any]) -> Finding:
    agent = "shipment-agent"
    ctx.assign(agent, "CHECK_SHIPMENT")
    ev = await ctx.fetch(agent, "get_shipment", order_id=order["order_id"])
    ctx.consumed(agent, ev)
    if not ev.found:
        return ctx.handoff(Finding(agent, "SHIPMENT_NOT_FOUND", [ev]))
    sh = ev.data
    facts = {
        "shipment": sh,
        "carrier_delivered_at": sh.get("delivered_at"),
        "order_delivered_at": order.get("order_delivered_customer_date"),
        "handed_to_carrier_at": sh.get("handed_to_carrier_at"),
    }
    conflict = (
        facts["carrier_delivered_at"] and facts["order_delivered_at"]
        and _ts(facts["carrier_delivered_at"]) != _ts(facts["order_delivered_at"])
    )
    facts["delivery_conflict"] = bool(conflict)
    code = "DELIVERY_DATE_CONFLICT" if conflict else (
        "DELIVERED" if sh.get("delivered_at") else "NOT_DELIVERED")
    return ctx.handoff(Finding(agent, code, [ev], facts))


async def refund_agent(ctx: CaseContext, order_id: str) -> Finding:
    agent = "refund-agent"
    ctx.assign(agent, "CHECK_REFUNDS")
    ev = await ctx.fetch(agent, "get_refunds", order_id=order_id)
    ctx.consumed(agent, ev)
    refunds = ev.data.get("refunds", [])
    if not refunds:
        return ctx.handoff(Finding(agent, "NO_REFUND", [ev], {"refunds": []}))
    latest = max(refunds, key=lambda r: r.get("requested_at") or "")
    code = {"failed": "REFUND_FAILED", "pending": "REFUND_PENDING"}.get(
        latest.get("status"), "REFUND_" + str(latest.get("status", "unknown")).upper())
    return ctx.handoff(Finding(agent, code, [ev], {"refunds": refunds, "refund": latest}))


async def policy_agent(ctx: CaseContext, topic: str) -> Finding:
    agent = "policy-agent"
    ctx.assign(agent, f"GET_POLICY_{topic.upper()}")
    ev = await ctx.fetch(agent, "get_policy", topic=topic)
    ctx.consumed(agent, ev)
    ctx.trace.emit(case_id=ctx.cid, event_type="policy_decided", actor=agent,
                   decision_code=f"POLICY_{topic.upper()}", evidence_refs=[ev.ref])
    return ctx.handoff(Finding(agent, f"POLICY_{topic.upper()}", [ev], {"policy": ev.data}))


# --- output construction ------------------------------------------------------------------
def _draft(cid: str) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": cid,
        "assessment": {"primary_issue": "insufficient_evidence",
                       "case_status": "needs_investigation", "confidence": CONF_INSUFFICIENT},
        "affected_entities": {"order_ids": [], "item_ids": [], "seller_ids": [],
                              "payment_references": [], "shipment_ids": []},
        "root_cause_analysis": {"ranked_causes": [], "responsible_parties": []},
        "evidence_refs": [],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 0.0,
                                 "refund_lines": []},
        "resolution_actions": [],
    }


def _set(out: dict[str, Any], issue: str, status: str, confidence: float) -> None:
    out["assessment"] = {"primary_issue": issue, "case_status": status,
                         "confidence": confidence}


def _cause(out: dict[str, Any], *codes: str) -> None:
    out["root_cause_analysis"]["ranked_causes"] = [
        {"cause_code": c, "rank": i} for i, c in enumerate(codes, start=1)]


def _party(out: dict[str, Any], party_type: str, party_id: str | None = None) -> None:
    out["root_cause_analysis"]["responsible_parties"].append(
        {"party_type": party_type, "party_id": party_id})


def _refund(out: dict[str, Any], reason: str, amount: float, entity: str | None) -> None:
    fin = out["financial_resolution"]
    fin["refund_lines"].append({"reason_code": reason, "amount_brl": _money(amount),
                                "entity_id": entity})
    fin["recommended_refund_brl"] = _money(sum(x["amount_brl"] for x in fin["refund_lines"]))


def _cite(out: dict[str, Any], *findings: Finding | None, skip_tools: tuple[str, ...] = ()):
    refs = out["evidence_refs"]
    for f in findings:
        if f is None:
            continue
        for e in f.evidence:
            if e.tool not in skip_tools and e.ref not in refs:
                refs.append(e.ref)


def _entities(out: dict[str, Any], key: str, *values: str | None) -> None:
    bucket = out["affected_entities"][key]
    for v in values:
        if v and v not in bucket:
            bucket.append(v)


# --- verifier -----------------------------------------------------------------------------
def verifier(ctx: CaseContext, out: dict[str, Any]) -> dict[str, Any]:
    """Cross-checks before finalizing. Never adds evidence or money: only downgrades."""
    problems: list[str] = []
    fin = out["financial_resolution"]
    lines_total = _money(sum(x["amount_brl"] for x in fin["refund_lines"]))
    if abs(lines_total - fin["recommended_refund_brl"]) > MONEY_TOL:
        problems.append("REFUND_LINES_MISMATCH")
    status = out["assessment"]["case_status"]
    issue = out["assessment"]["primary_issue"]
    if status == "no_action" and fin["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if status == "action_required" and not out["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if issue == "insufficient_evidence" and (
            fin["recommended_refund_brl"] > 0 or out["assessment"]["confidence"] > 0.5):
        problems.append("INSUFFICIENT_EVIDENCE_TOO_STRONG")
    if not out["evidence_refs"]:
        problems.append("NO_EVIDENCE")
    foreign = [r for r in out["evidence_refs"] if r not in ctx.received_refs]
    if foreign:
        problems.append("REF_NOT_FROM_THIS_CASE")
    unconsumed = [r for r in out["evidence_refs"] if r not in ctx.consumed_refs]
    if unconsumed:
        problems.append("REF_NOT_CONSUMED")
    order_ids = set(ctx.case.get("referenced_order_ids") or [])
    if any(o not in order_ids for o in out["affected_entities"]["order_ids"]):
        problems.append("ORDER_OUT_OF_SCOPE")
    sellers = set(out["affected_entities"]["seller_ids"])
    for party in out["root_cause_analysis"]["responsible_parties"]:
        if party["party_type"] == "seller" and party["party_id"] not in sellers:
            problems.append("SELLER_NOT_IN_ENTITIES")
    if not 0 <= out["assessment"]["confidence"] <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")

    if problems:
        # Downgrade rather than repair: keep only evidence really received, refund nothing.
        out["evidence_refs"] = [r for r in out["evidence_refs"]
                                if r in ctx.received_refs and r in ctx.consumed_refs]
        _set(out, issue, "needs_investigation", CONF_DOWNGRADED)
        out["financial_resolution"]["refund_lines"] = []
        out["financial_resolution"]["recommended_refund_brl"] = 0.0
        out["resolution_actions"] = ["ESCALATE_TO_MANUAL_REVIEW"]
        decision = "DOWNGRADED_" + problems[0]
    else:
        decision = "PASS"
    ctx.trace.emit(case_id=ctx.cid, event_type="verification_completed", actor="verifier",
                   target="coordinator", decision_code=decision[:80],
                   evidence_refs=out["evidence_refs"] or None,
                   attributes={"checks_failed": len(problems)})
    return out


# --- coordinator --------------------------------------------------------------------------
async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    ctx = CaseContext(case, gateway, trace)
    cid = ctx.cid
    out = _draft(cid)
    intents = detect_intents(case.get("customer_message", ""))
    order_ids = case.get("referenced_order_ids") or []

    if not order_ids:
        # Nothing to look up: no evidence can be produced, so nothing can be concluded.
        _cause(out, "NO_ORDER_REFERENCED")
        _party(out, "unknown")
        out["resolution_actions"] = ["REQUEST_ORDER_ID_FROM_CUSTOMER"]
        return verifier(ctx, out)
    order_id = order_ids[0]

    # 1. Order agent: does the order exist? Items are needed to compare money or dates.
    needs_items = bool(intents & {"payment", "delivery", "unavailable"}) or not intents
    order_f = await order_agent(ctx, order_id, with_items=needs_items)
    if order_f.code == "ORDER_NOT_FOUND":
        # Evidence of absence: cite it and refuse to guess.
        _cite(out, order_f)
        _cause(out, "ORDER_NOT_FOUND")
        _party(out, "unknown")
        out["resolution_actions"] = ["REQUEST_ORDER_DETAILS_FROM_CUSTOMER",
                                     "ESCALATE_TO_MANUAL_REVIEW"]
        return verifier(ctx, out)

    order = order_f.facts["order"]
    status = order.get("order_status")
    _entities(out, "order_ids", order_id)

    # 2. Route by evidence first (order status), then by the customer's claim.
    if status in ("canceled", "unavailable"):
        refund_f = await refund_agent(ctx, order_id)
        if refund_f.code in ("REFUND_PENDING", "REFUND_FAILED"):
            await _resolve_refund(ctx, out, order_f, refund_f)
        else:
            await _resolve_not_fulfilled(ctx, out, order_f, refund_f, status)
    elif "payment" in intents:
        await _resolve_payment(ctx, out, order_f)
    elif "delivery" in intents:
        await _resolve_delivery(ctx, out, order_f)
    else:
        # Unclear claim on an active order: check money first, then delivery.
        await _resolve_payment(ctx, out, order_f, fallthrough=True)
        if out["assessment"]["primary_issue"] == "insufficient_evidence":
            out["evidence_refs"].clear()
            await _resolve_delivery(ctx, out, order_f)

    return verifier(ctx, out)


async def _resolve_refund(ctx: CaseContext, out: dict[str, Any], order_f: Finding,
                          refund_f: Finding) -> None:
    policy_f = await policy_agent(ctx, "refund_sla")
    refund = refund_f.facts["refund"]
    _entities(out, "payment_references", refund.get("payment_reference"))
    _cite(out, order_f, refund_f, policy_f, skip_tools=("get_order_items",))
    if refund_f.code == "REFUND_FAILED":
        _set(out, "refund_failed", "action_required", CONF_CERTAIN)
        _cause(out, "REFUND_FAILED_AT_PAYMENT_PROVIDER")
        _party(out, "payment_provider")
        _refund(out, "REFUND_REISSUE", refund["amount"], refund.get("refund_id"))
        out["resolution_actions"] = ["REISSUE_REFUND"]
        return
    received = _ts(ctx.case.get("received_at"))
    expected = _ts(refund.get("expected_by"))
    if received and expected and received > expected:
        # Pending past the SLA window: the evidence does not say why, so escalate.
        _set(out, "refund_pending", "needs_investigation", 0.6)
        _cause(out, "REFUND_PENDING_PAST_SLA")
        _party(out, "payment_provider")
        out["resolution_actions"] = ["ESCALATE_REFUND_TO_PAYMENT_PROVIDER"]
        return
    _set(out, "refund_pending", "no_action", CONF_CERTAIN)
    _cause(out, "REFUND_WITHIN_SLA")
    _party(out, "platform")
    out["resolution_actions"] = ["INFORM_CUSTOMER_REFUND_EXPECTED_DATE"]


async def _resolve_not_fulfilled(ctx: CaseContext, out: dict[str, Any], order_f: Finding,
                                 refund_f: Finding, status: str) -> None:
    payment_f = await payment_agent(ctx, order_f.facts["order"]["order_id"], None)
    captured = payment_f.facts["captured_total"]
    issue = "canceled_order_paid" if status == "canceled" else "unavailable_order_paid"
    if captured <= 0:
        # Not charged: the claim "I was charged" is contradicted by payment evidence.
        policy_f = await policy_agent(ctx, "refund")
        _cite(out, order_f, payment_f, policy_f, skip_tools=("get_order_items",))
        _set(out, "unsupported_claim", "no_action", CONF_UNSUPPORTED)
        _cause(out, "NO_CAPTURED_PAYMENT")
        out["resolution_actions"] = ["INFORM_CUSTOMER_NO_CHARGE"]
        return
    policy_f = await policy_agent(ctx, "refund")
    skip = ("get_order_items",) if issue == "canceled_order_paid" else ()
    _cite(out, order_f, payment_f, policy_f, skip_tools=skip)
    if issue == "unavailable_order_paid":
        items = order_f.facts.get("items", [])
        _entities(out, "item_ids", *(i["item_id"] for i in items))
        _entities(out, "seller_ids", *(i["seller_id"] for i in items))
    _entities(out, "payment_references",
              *(p["payment_reference"] for p in payment_f.facts["captures"]))
    _set(out, issue, "action_required", CONF_CERTAIN)
    _cause(out, "ORDER_CANCELED_AFTER_CAPTURE" if status == "canceled"
           else "ITEM_UNAVAILABLE_AFTER_CAPTURE")
    _party(out, "platform")
    _refund(out, "FULL_REFUND_CAPTURED_AMOUNT", captured, order_f.facts["order"]["order_id"])
    out["resolution_actions"] = ["REFUND_FULL_CAPTURED_AMOUNT"]


async def _resolve_payment(ctx: CaseContext, out: dict[str, Any], order_f: Finding,
                           *, fallthrough: bool = False) -> None:
    order_id = order_f.facts["order"]["order_id"]
    goods_total = order_f.facts.get("goods_total")
    payment_f = await payment_agent(ctx, order_id, goods_total)
    if fallthrough and payment_f.code in ("PAYMENT_MATCHES_TOTAL", "CAPTURED", "NO_CAPTURE"):
        return  # nothing wrong with money: let the caller check delivery
    policy_f = await policy_agent(ctx, "payments")
    captures = payment_f.facts["captures"]
    _entities(out, "payment_references", *(p["payment_reference"] for p in captures))
    code = payment_f.code
    if code == "DUPLICATE_CAPTURE":
        _cite(out, order_f, payment_f, policy_f, skip_tools=("get_order_items",))
        _set(out, "duplicate_charge", "action_required", CONF_CERTAIN)
        _cause(out, "DUPLICATE_CAPTURE_SAME_AUTHORIZATION")
        _party(out, "payment_provider")
        for dup in payment_f.facts["duplicates"]:
            _refund(out, "DUPLICATE_CAPTURE", dup["payment_value"], dup["payment_reference"])
        out["resolution_actions"] = ["REFUND_DUPLICATE_CAPTURE"]
        return
    _cite(out, order_f, payment_f, policy_f)
    _entities(out, "item_ids", *(i["item_id"] for i in order_f.facts.get("items", [])))
    if code == "OVERCHARGE":
        _set(out, "payment_mismatch", "action_required", CONF_CERTAIN)
        _cause(out, "CAPTURED_ABOVE_ORDER_TOTAL")
        _party(out, "platform")
        entity = captures[0]["payment_reference"] if len(captures) == 1 else order_id
        _refund(out, "OVERCHARGE_DIFFERENCE", payment_f.facts["overcharge"], entity)
        out["resolution_actions"] = ["REFUND_OVERCHARGE_DIFFERENCE"]
    elif code == "SPLIT_PAYMENT_MATCHES_TOTAL":
        _set(out, "valid_split_payment", "no_action", CONF_CERTAIN)
        _cause(out, "SPLIT_PAYMENT_SUM_MATCHES_ORDER_TOTAL")
        out["resolution_actions"] = ["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"]
    elif code == "PAYMENT_MATCHES_TOTAL":
        _set(out, "unsupported_claim", "no_action", CONF_UNSUPPORTED)
        _cause(out, "PAYMENT_MATCHES_ORDER_TOTAL")
        out["resolution_actions"] = ["INFORM_CUSTOMER_PAYMENT_CORRECT"]
    else:
        # Captured less than the order total, or nothing captured: no rule covers it.
        out["evidence_refs"] = [e.ref for e in order_f.evidence + payment_f.evidence]
        _set(out, "insufficient_evidence", "needs_investigation", CONF_INSUFFICIENT)
        _cause(out, "PAYMENT_STATE_NOT_COVERED_BY_POLICY")
        _party(out, "unknown")
        out["resolution_actions"] = ["ESCALATE_TO_MANUAL_REVIEW"]


async def _resolve_delivery(ctx: CaseContext, out: dict[str, Any], order_f: Finding) -> None:
    order = order_f.facts["order"]
    shipment_f = await shipment_agent(ctx, order)
    if shipment_f.code in ("SHIPMENT_NOT_FOUND", "NOT_DELIVERED"):
        _cite(out, order_f, shipment_f, skip_tools=("get_order_items",))
        _set(out, "insufficient_evidence", "needs_investigation", CONF_INSUFFICIENT)
        _cause(out, "NO_CARRIER_DELIVERY_RECORD")
        _party(out, "unknown")
        out["resolution_actions"] = ["OPEN_CARRIER_INVESTIGATION"]
        return
    policy_f = await policy_agent(ctx, "late_delivery")
    sources_f = None
    delivered_at = shipment_f.facts["carrier_delivered_at"]
    if shipment_f.facts["delivery_conflict"]:
        sources_f = await policy_agent(ctx, "data_sources")
        out["data_conflicts"].append({
            "field": "delivered_at",
            "sources": ["order.order_delivered_customer_date", "shipment.delivered_at"],
            "selected_source": "shipment.delivered_at",
            "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
        })
    shipment = shipment_f.facts["shipment"]
    _entities(out, "shipment_ids", shipment.get("shipment_id"))

    estimated = _ts(order.get("order_estimated_delivery_date")
                    or shipment.get("estimated_delivery_date"))
    delivered = _ts(delivered_at)
    late = bool(estimated and delivered and delivered.date() > estimated.date())
    confidence = CONF_CONFLICT if sources_f else CONF_CERTAIN

    if not late:
        _cite(out, order_f, shipment_f, policy_f, sources_f, skip_tools=("get_order_items",))
        _set(out, "unsupported_claim", "no_action", CONF_UNSUPPORTED)
        _cause(out, "DELIVERED_ON_OR_BEFORE_ESTIMATE")
        out["resolution_actions"] = ["INFORM_CUSTOMER_DELIVERY_RECORD"]
        return

    _cite(out, order_f, shipment_f, policy_f, sources_f)
    items = order_f.facts.get("items", [])
    _entities(out, "item_ids", *(i["item_id"] for i in items))
    handed = _ts(shipment_f.facts["handed_to_carrier_at"])
    limit = _ts(order_f.facts.get("latest_shipping_limit") or shipment.get("shipping_limit_date"))
    seller_late = bool(handed and limit and handed > limit)  # date AND time
    if seller_late:
        sellers = list(dict.fromkeys(i["seller_id"] for i in items))
        _entities(out, "seller_ids", *sellers)
        _set(out, "late_delivery_seller", "action_required", confidence)
        _cause(out, "SELLER_HANDED_TO_CARRIER_AFTER_LIMIT")
        for s in sellers:
            _party(out, "seller", s)
    else:
        _set(out, "late_delivery_logistics", "action_required", confidence)
        _cause(out, "CARRIER_DELIVERED_AFTER_ESTIMATE")
        _party(out, "logistics_provider", shipment.get("carrier_id"))
    _refund(out, "LATE_DELIVERY_FREIGHT", order_f.facts["freight_total"], order["order_id"])
    out["resolution_actions"] = ["REFUND_FREIGHT"]
