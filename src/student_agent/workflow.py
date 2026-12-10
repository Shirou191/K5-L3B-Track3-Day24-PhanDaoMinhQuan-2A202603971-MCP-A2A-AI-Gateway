"""Multi-agent workflow for the Day 24 complaint investigation.

Actors (all inside one process, coordinated through the trace):

- coordinator     reads the complaint, routes work, assembles the draft output
- order-agent     get_order, get_order_items
- payment-agent   get_payments
- shipment-agent  get_shipment
- refund-agent    get_refunds
- policy-agent    get_policy(topic)
- verifier        no tool calls; checks the draft and downgrades it when an invariant fails

Every fact comes from MCP evidence. The customer's words only decide *which* specialists to ask;
the conclusion is always taken from the evidence and the policy text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

# --- Claim routing (keywords only choose specialists, they never decide the answer) ----------

DELIVERY_WORDS = (
    "late", "promised date", "never received", "not received", "never arrived", "delay",
    "where is my package", "still waiting",
)
PAYMENT_WORDS = (
    "charged twice", "same charge", "more than one charge", "double charge", "charged more",
    "amount taken", "does not match", "several payments", "payment of my order", "overcharg",
)
NOT_RECEIVED_WORDS = ("never received", "not received", "never arrived")
CANCEL_STATUSES = {"canceled", "cancelled", "unavailable"}

MONEY_TOLERANCE = 0.01
CONF_HIGH = 0.95
CONF_MEDIUM = 0.85
CONF_LOW = 0.3
TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d")


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in TIME_FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def _money(value: float) -> float:
    return round(float(value) + 1e-9, 2)


def _has_any(text: str, words: tuple[str, ...]) -> bool:
    return any(word in text for word in words)


# --- Case context: the evidence each agent consumed and the facts it reported ------------------


@dataclass
class CaseContext:
    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    received: dict[str, str] = field(default_factory=dict)  # evidence_ref -> tool (this case)
    cited: list[str] = field(default_factory=list)  # refs that support the conclusion

    @property
    def cid(self) -> str:
        return self.case["case_id"]

    # Trace helpers: observable events only, never reasoning text.
    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str, refs: list[str] | None = None) -> None:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code, evidence_refs=refs or None)

    async def fetch(self, agent: str, tool: str, **arguments: str) -> dict[str, Any]:
        """One MCP call through the resilient gateway, recorded as consumed by ``agent``.

        ``gateway.call`` raises ``GatewayError`` when the source stays down after retries: the
        CLI then writes the safe insufficient-evidence fallback instead of a guessed answer.
        """
        evidence = await self.gateway.call(tool, case_id=self.cid, **arguments)
        ref = evidence["evidence_ref"]
        self.received[ref] = tool
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[ref])
        return evidence

    def cite(self, *evidences: dict[str, Any] | None) -> None:
        for evidence in evidences:
            if evidence is None:
                continue
            ref = evidence["evidence_ref"]
            if ref not in self.cited:
                self.cited.append(ref)


# --- Specialist agents --------------------------------------------------------------------------


async def order_agent(ctx: CaseContext, order_id: str, *, with_items: bool) -> dict[str, Any]:
    ctx.assign("order-agent", "LOOKUP_ORDER")
    order = await ctx.fetch("order-agent", "get_order", order_id=order_id)
    items = None
    found = order["data"].get("found", True) is not False
    if found and with_items:
        items = await ctx.fetch("order-agent", "get_order_items", order_id=order_id)
    code = "ORDER_FOUND" if found else "ORDER_NOT_FOUND"
    ctx.handoff("order-agent", code, [order["evidence_ref"]])
    return {"order": order, "items": items, "found": found}


async def payment_agent(ctx: CaseContext, order_id: str, items_total: float | None
                        ) -> dict[str, Any]:
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    evidence = await ctx.fetch("payment-agent", "get_payments", order_id=order_id)
    payments = [p for p in evidence["data"].get("payments") or []
                if p.get("status", "captured") == "captured"]
    payments.sort(key=lambda p: (p.get("payment_sequential", 0), p.get("captured_at") or ""))
    captured = _money(sum(p["payment_value"] for p in payments))

    # Duplicate capture: same authorization_id and same amount; the first one is legitimate.
    seen: set[tuple[str, float]] = set()
    duplicates: list[dict[str, Any]] = []
    for payment in payments:
        key = (payment.get("authorization_id"), _money(payment["payment_value"]))
        if key in seen:
            duplicates.append(payment)
        else:
            seen.add(key)
    duplicate_total = _money(sum(p["payment_value"] for p in duplicates))

    overcharge = 0.0
    if items_total is not None:
        overcharge = _money(captured - duplicate_total - items_total)

    if duplicates:
        code = "DUPLICATE_CAPTURE"
    elif items_total is not None and overcharge > MONEY_TOLERANCE:
        code = "OVERCHARGE"
    elif items_total is not None and overcharge < -MONEY_TOLERANCE:
        code = "UNDERCHARGE"
    elif len(payments) > 1:
        code = "SPLIT_PAYMENT_MATCHES_TOTAL"
    elif payments:
        code = "SINGLE_CAPTURE_MATCHES_TOTAL" if items_total is not None else "CAPTURED"
    else:
        code = "NO_CAPTURE"
    ctx.handoff("payment-agent", code, [evidence["evidence_ref"]])
    return {"evidence": evidence, "payments": payments, "captured": captured,
            "duplicates": duplicates, "duplicate_total": duplicate_total,
            "overcharge": max(overcharge, 0.0), "code": code}


async def refund_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("refund-agent", "CHECK_REFUNDS")
    evidence = await ctx.fetch("refund-agent", "get_refunds", order_id=order_id)
    refunds = evidence["data"].get("refunds") or []
    statuses = {r.get("status") for r in refunds}
    if "failed" in statuses:
        code = "REFUND_FAILED"
    elif "pending" in statuses:
        code = "REFUND_PENDING"
    elif refunds:
        code = "REFUND_" + str(sorted(statuses)[0]).upper()
    else:
        code = "NO_REFUND"
    ctx.handoff("refund-agent", code, [evidence["evidence_ref"]])
    return {"evidence": evidence, "refunds": refunds, "code": code}


async def shipment_agent(ctx: CaseContext, order_id: str, order_data: dict[str, Any],
                         items: list[dict[str, Any]]) -> dict[str, Any]:
    ctx.assign("shipment-agent", "CHECK_SHIPMENT")
    evidence = await ctx.fetch("shipment-agent", "get_shipment", order_id=order_id)
    ship = evidence["data"]
    found = ship.get("found", True) is not False

    # Fields where the order record and the carrier record can disagree.
    pairs = (
        ("delivered_at", "order_delivered_customer_date", "delivered_at"),
        ("handed_to_carrier_at", "order_delivered_carrier_date", "handed_to_carrier_at"),
        ("estimated_delivery_date", "order_estimated_delivery_date", "estimated_delivery_date"),
    )
    conflicts = []
    if found:
        for name, order_key, ship_key in pairs:
            left, right = order_data.get(order_key), ship.get(ship_key)
            if left and right and _parse_time(left) != _parse_time(right):
                conflicts.append(name)

    code = "SHIPMENT_NOT_FOUND" if not found else (
        "SOURCE_CONFLICT" if conflicts else "SHIPMENT_FOUND")
    ctx.handoff("shipment-agent", code, [evidence["evidence_ref"]])
    return {"evidence": evidence, "data": ship, "found": found, "conflicts": conflicts,
            "items": items}


async def policy_agent(ctx: CaseContext, topic: str) -> dict[str, Any]:
    ctx.assign("policy-agent", f"POLICY_{topic.upper()}")
    evidence = await ctx.fetch("policy-agent", "get_policy", topic=topic)
    ctx.trace.emit(case_id=ctx.cid, event_type="policy_decided", actor="policy-agent",
                   decision_code=f"APPLY_{topic.upper()}",
                   evidence_refs=[evidence["evidence_ref"]])
    ctx.handoff("policy-agent", f"POLICY_{topic.upper()}_LOADED", [evidence["evidence_ref"]])
    return evidence


# --- Output assembly ---------------------------------------------------------------------------


def _draft(cid: str) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": cid,
        "assessment": {"primary_issue": "insufficient_evidence",
                       "case_status": "needs_investigation", "confidence": CONF_LOW},
        "affected_entities": {"order_ids": [], "item_ids": [], "seller_ids": [],
                              "payment_references": [], "shipment_ids": []},
        "root_cause_analysis": {"ranked_causes": [], "responsible_parties": []},
        "evidence_refs": [],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 0.0,
                                 "refund_lines": []},
        "resolution_actions": [],
    }


def _set(out: dict[str, Any], issue: str, status: str, confidence: float, causes: list[str],
         parties: list[tuple[str, str | None]], actions: list[str]) -> None:
    out["assessment"] = {"primary_issue": issue, "case_status": status,
                         "confidence": confidence}
    out["root_cause_analysis"] = {
        "ranked_causes": [{"cause_code": c, "rank": i} for i, c in enumerate(causes, start=1)],
        "responsible_parties": [{"party_type": t, "party_id": p} for t, p in parties],
    }
    out["resolution_actions"] = list(dict.fromkeys(actions))


def _refund(out: dict[str, Any], lines: list[tuple[str, float, str | None]]) -> None:
    refund_lines = [{"reason_code": r, "amount_brl": _money(a), "entity_id": e}
                    for r, a, e in lines if _money(a) > 0]
    out["financial_resolution"] = {
        "currency": "BRL",
        "recommended_refund_brl": _money(sum(line["amount_brl"] for line in refund_lines)),
        "refund_lines": refund_lines,
    }


def _entities(out: dict[str, Any], **values: list[str]) -> None:
    for key, ids in values.items():
        out["affected_entities"][key] = list(dict.fromkeys(i for i in ids if i))[:20]


# --- Coordinator branches -------------------------------------------------------------------------


async def _cancellation_branch(ctx: CaseContext, out: dict[str, Any], order_id: str,
                               order: dict[str, Any], items: dict[str, Any] | None) -> None:
    """Canceled or unavailable order: was money captured, and is a refund already running?"""
    status = order["data"].get("order_status")
    payment = await payment_agent(ctx, order_id, None)
    refund = await refund_agent(ctx, order_id)
    _entities(out, order_ids=[order_id],
              payment_references=[p["payment_reference"] for p in payment["payments"]])

    if refund["refunds"]:
        sla = await policy_agent(ctx, "refund_sla")
        ctx.cite(order, refund["evidence"], sla)
        days = int(sla["data"].get("processing_days", 15))
        failed = [r for r in refund["refunds"] if r.get("status") == "failed"]
        pending = [r for r in refund["refunds"] if r.get("status") == "pending"]
        refs = [r.get("payment_reference") for r in refund["refunds"]]
        _entities(out, order_ids=[order_id], payment_references=refs)
        if failed:
            _set(out, "refund_failed", "action_required", CONF_HIGH,
                 ["REFUND_FAILED_AT_PAYMENT_PROVIDER"],
                 [("payment_provider", None)], ["REISSUE_REFUND", "NOTIFY_CUSTOMER"])
            _refund(out, [("REFUND_REISSUE", r["amount"], r.get("refund_id")) for r in failed])
            return
        if pending:
            received = _parse_time(ctx.case.get("received_at"))
            within = True
            for r in pending:
                deadline = _parse_time(r.get("expected_by"))
                if deadline is None:
                    requested = _parse_time(r.get("requested_at"))
                    deadline = requested + timedelta(days=days) if requested else None
                if received is None or deadline is None or received > deadline:
                    within = False
            if within:
                _set(out, "refund_pending", "no_action", CONF_HIGH,
                     ["REFUND_IN_PROGRESS_WITHIN_SLA"], [],
                     ["INFORM_CUSTOMER_EXPECTED_REFUND_DATE"])
            else:
                _set(out, "refund_pending", "needs_investigation", 0.6,
                     ["REFUND_PENDING_PAST_SLA"], [("platform", None)],
                     ["ESCALATE_TO_MANUAL_REVIEW"])
            _refund(out, [])
            return
        # Refund already completed or in another state: nothing to pay again.
        _set(out, "unsupported_claim", "no_action", CONF_MEDIUM, ["REFUND_ALREADY_PROCESSED"],
             [], ["INFORM_CUSTOMER_REFUND_STATUS"])
        _refund(out, [])
        return

    if payment["captured"] <= MONEY_TOLERANCE:
        # Order canceled but nothing captured: the customer's charge claim is contradicted.
        ctx.cite(order, payment["evidence"])
        _set(out, "unsupported_claim", "no_action", CONF_MEDIUM, ["NO_CAPTURE_FOUND"], [],
             ["INFORM_CUSTOMER_NO_CHARGE"])
        _refund(out, [])
        return

    policy = await policy_agent(ctx, "refund")
    if status == "unavailable":
        item_list = (items or {}).get("data", {}).get("items") or []
        ctx.cite(order, items, payment["evidence"], policy)
        sellers = [i.get("seller_id") for i in item_list]
        _entities(out, item_ids=[i.get("item_id") for i in item_list], seller_ids=sellers)
        seller_id = sellers[0] if len(set(sellers)) == 1 else None
        _set(out, "unavailable_order_paid", "action_required", CONF_HIGH,
             ["ITEM_UNAVAILABLE_AFTER_CAPTURE"], [("seller", seller_id)],
             ["REFUND_FULL_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"])
    else:
        ctx.cite(order, payment["evidence"], policy)
        _set(out, "canceled_order_paid", "action_required", CONF_HIGH,
             ["ORDER_CANCELED_AFTER_CAPTURE"], [("platform", None)],
             ["REFUND_FULL_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"])
    _refund(out, [("CANCELED_ORDER_FULL_REFUND" if status != "unavailable"
                   else "UNAVAILABLE_ORDER_FULL_REFUND", payment["captured"], order_id)])


async def _payment_branch(ctx: CaseContext, out: dict[str, Any], order_id: str,
                          order: dict[str, Any], items: dict[str, Any]) -> None:
    item_list = items["data"].get("items") or []
    items_total = _money(sum(i["price"] + i["freight_value"] for i in item_list))
    payment = await payment_agent(ctx, order_id, items_total)
    policy = await policy_agent(ctx, "payments")
    ctx.cite(order, items, payment["evidence"], policy)
    _entities(out, order_ids=[order_id], item_ids=[i.get("item_id") for i in item_list],
              payment_references=[p["payment_reference"] for p in payment["payments"]])

    if payment["duplicates"]:
        lines = [("DUPLICATE_CAPTURE", p["payment_value"], p["payment_reference"])
                 for p in payment["duplicates"]]
        causes = ["DUPLICATE_CAPTURE_SAME_AUTHORIZATION"]
        if payment["overcharge"] > MONEY_TOLERANCE:
            lines.append(("OVERCHARGE_DIFFERENCE", payment["overcharge"], order_id))
            causes.append("CAPTURED_ABOVE_ORDER_TOTAL")
        _set(out, "duplicate_charge", "action_required", CONF_HIGH, causes,
             [("payment_provider", None)], ["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"])
        _refund(out, lines)
    elif payment["code"] == "OVERCHARGE":
        target = max(payment["payments"], key=lambda p: p["payment_value"])
        _set(out, "payment_mismatch", "action_required", CONF_HIGH,
             ["CAPTURED_ABOVE_ORDER_TOTAL"], [("platform", None)],
             ["REFUND_OVERCHARGE_DIFFERENCE", "NOTIFY_CUSTOMER"])
        _refund(out, [("OVERCHARGE_DIFFERENCE", payment["overcharge"],
                       target["payment_reference"])])
    elif payment["code"] == "SPLIT_PAYMENT_MATCHES_TOTAL":
        _set(out, "valid_split_payment", "no_action", CONF_HIGH,
             ["SPLIT_PAYMENT_SUM_MATCHES_ORDER_TOTAL"], [],
             ["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"])
        _refund(out, [])
    elif payment["code"] == "SINGLE_CAPTURE_MATCHES_TOTAL":
        _set(out, "unsupported_claim", "no_action", CONF_MEDIUM,
             ["CAPTURE_MATCHES_ORDER_TOTAL"], [], ["INFORM_CUSTOMER_CHARGE_IS_CORRECT"])
        _refund(out, [])
    else:  # undercharge or no capture: evidence does not explain the complaint
        _set(out, "insufficient_evidence", "needs_investigation", CONF_LOW,
             ["PAYMENT_EVIDENCE_INCONCLUSIVE"], [("unknown", None)],
             ["ESCALATE_TO_MANUAL_REVIEW"])
        _refund(out, [])


async def _delivery_branch(ctx: CaseContext, out: dict[str, Any], order_id: str,
                           order: dict[str, Any], items: dict[str, Any]) -> None:
    item_list = items["data"].get("items") or []
    ship = await shipment_agent(ctx, order_id, order["data"], item_list)
    policy = await policy_agent(ctx, "late_delivery")
    if not ship["found"]:
        ctx.cite(order, ship["evidence"])
        _entities(out, order_ids=[order_id])
        _set(out, "insufficient_evidence", "needs_investigation", CONF_LOW,
             ["SHIPMENT_RECORD_MISSING"], [("unknown", None)], ["ESCALATE_TO_MANUAL_REVIEW"])
        _refund(out, [])
        return

    data = ship["data"]
    order_data = order["data"]
    sources_policy = None
    if ship["conflicts"]:
        # Ask which source wins instead of choosing silently.
        sources_policy = await policy_agent(ctx, "data_sources")
        rule = str(sources_policy["data"].get("delivery_date", "")).lower()
        trust_shipment = "shipment" in rule or "carrier" in rule
        selected = "shipment" if trust_shipment else "order"
        out["data_conflicts"] = [
            {"field": name, "sources": ["order", "shipment"], "selected_source": selected,
             "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE" if trust_shipment
             else "ORDER_RECORD_AUTHORITATIVE"}
            for name in ship["conflicts"]
        ]
    else:
        trust_shipment = True

    def pick(order_key: str, ship_key: str) -> datetime | None:
        first, second = (data.get(ship_key), order_data.get(order_key))
        if not trust_shipment:
            first, second = second, first
        return _parse_time(first or second)

    delivered = pick("order_delivered_customer_date", "delivered_at")
    estimated = _parse_time(order_data.get("order_estimated_delivery_date")
                            or data.get("estimated_delivery_date"))
    handed = pick("order_delivered_carrier_date", "handed_to_carrier_at")
    limits = [t for t in (_parse_time(i.get("shipping_limit_date")) for i in item_list) if t]
    if not limits and data.get("shipping_limit_date"):
        limits = [_parse_time(data["shipping_limit_date"])]
    latest_limit = max(limits) if limits else None

    _entities(out, order_ids=[order_id], shipment_ids=[data.get("shipment_id")])
    message = ctx.case.get("customer_message", "").lower()

    if delivered is None:
        ctx.cite(order, ship["evidence"], policy, sources_policy)
        _set(out, "insufficient_evidence", "needs_investigation", CONF_LOW,
             ["DELIVERY_NOT_CONFIRMED"], [("unknown", None)], ["ESCALATE_TO_MANUAL_REVIEW"])
        _refund(out, [])
        return

    late = estimated is not None and delivered.date() > estimated.date()
    if not late:
        # Delivered on time (or delivered at all, for "never received"): evidence contradicts.
        ctx.cite(order, ship["evidence"], policy, sources_policy)
        cause = ("DELIVERY_CONFIRMED_BY_CARRIER" if _has_any(message, NOT_RECEIVED_WORDS)
                 else "DELIVERED_ON_OR_BEFORE_ESTIMATE")
        _set(out, "unsupported_claim", "no_action", CONF_MEDIUM if sources_policy else CONF_HIGH,
             [cause], [], ["INFORM_CUSTOMER_DELIVERY_EVIDENCE"])
        _refund(out, [])
        return

    ctx.cite(order, items, ship["evidence"], policy, sources_policy)
    _entities(out, item_ids=[i.get("item_id") for i in item_list])
    freight = _money(sum(i["freight_value"] for i in item_list))
    seller_late = handed is not None and latest_limit is not None and handed > latest_limit
    if seller_late:
        sellers = list(dict.fromkeys(i.get("seller_id") for i in item_list))
        _entities(out, seller_ids=sellers)
        _set(out, "late_delivery_seller", "action_required", CONF_HIGH,
             ["SELLER_HANDED_TO_CARRIER_AFTER_SHIPPING_LIMIT"],
             [("seller", s) for s in sellers], ["REFUND_FREIGHT", "NOTIFY_CUSTOMER"])
    else:
        _set(out, "late_delivery_logistics", "action_required", CONF_HIGH,
             ["CARRIER_DELIVERED_AFTER_ESTIMATE"],
             [("logistics_provider", data.get("carrier_id"))],
             ["REFUND_FREIGHT", "NOTIFY_CUSTOMER"])
    _refund(out, [("LATE_DELIVERY_FREIGHT_REFUND", freight, order_id)])


# --- Verifier ------------------------------------------------------------------------------------


def verifier(ctx: CaseContext, out: dict[str, Any]) -> dict[str, Any]:
    """Cross-check the draft; on a failed invariant downgrade it instead of polishing it."""
    problems: list[str] = []
    assessment = out["assessment"]
    money = out["financial_resolution"]
    lines_total = _money(sum(line["amount_brl"] for line in money["refund_lines"]))

    if abs(lines_total - money["recommended_refund_brl"]) > MONEY_TOLERANCE:
        problems.append("REFUND_TOTAL_MISMATCH")
    if any(ref not in ctx.received for ref in out["evidence_refs"]):
        problems.append("FOREIGN_EVIDENCE_REF")
    if not out["evidence_refs"]:
        problems.append("NO_EVIDENCE_CITED")
    if assessment["case_status"] == "no_action" and money["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if assessment["case_status"] == "action_required" and not out["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if assessment["primary_issue"] == "insufficient_evidence" and (
            money["recommended_refund_brl"] > 0 or assessment["confidence"] > 0.5):
        problems.append("INSUFFICIENT_EVIDENCE_TOO_CONFIDENT")
    if not 0 <= assessment["confidence"] <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")
    order_ids = set(ctx.case.get("referenced_order_ids") or [])
    if not set(out["affected_entities"]["order_ids"]) <= order_ids:
        problems.append("ORDER_OUT_OF_SCOPE")
    for party in out["root_cause_analysis"]["responsible_parties"]:
        if party["party_type"] == "seller" and party["party_id"] and (
                party["party_id"] not in out["affected_entities"]["seller_ids"]):
            problems.append("SELLER_NOT_IN_ENTITIES")

    if problems:
        out["assessment"] = {"primary_issue": assessment["primary_issue"],
                             "case_status": "needs_investigation",
                             "confidence": min(assessment["confidence"], CONF_LOW)}
        out["evidence_refs"] = [r for r in out["evidence_refs"] if r in ctx.received]
        _refund(out, [])
        out["resolution_actions"] = ["ESCALATE_TO_MANUAL_REVIEW"]
    decision = "PASS" if not problems else "DOWNGRADED_" + problems[0]
    ctx.trace.emit(case_id=ctx.cid, event_type="verification_completed", actor="verifier",
                   decision_code=decision[:80], evidence_refs=out["evidence_refs"] or None,
                   attributes={"checks_failed": len(problems)})
    return out


# --- Coordinator ---------------------------------------------------------------------------------


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    ctx = CaseContext(case, gateway, trace)
    out = _draft(ctx.cid)
    order_ids = case.get("referenced_order_ids") or []
    message = case.get("customer_message", "").lower()

    if not order_ids:
        # No order to look up: nothing can be fetched in scope, so nothing can be concluded.
        _set(out, "insufficient_evidence", "needs_investigation", 0.2, ["NO_ORDER_REFERENCED"],
             [("unknown", None)], ["REQUEST_ORDER_ID_FROM_CUSTOMER"])
        ctx.trace.emit(case_id=ctx.cid, event_type="verification_completed", actor="verifier",
                       decision_code="PASS_NO_EVIDENCE")
        return out

    order_id = order_ids[0]
    looked = await order_agent(ctx, order_id, with_items=True)
    order, items = looked["order"], looked["items"]

    if not looked["found"]:
        # found=false is evidence of absence: cite it, conclude nothing else.
        ctx.cite(order)
        _set(out, "insufficient_evidence", "needs_investigation", 0.2, ["ORDER_NOT_FOUND"],
             [("unknown", None)], ["REQUEST_ORDER_DETAILS_FROM_CUSTOMER"])
    else:
        status = str(order["data"].get("order_status", "")).lower()
        if status in CANCEL_STATUSES:
            await _cancellation_branch(ctx, out, order_id, order, items)
        elif _has_any(message, DELIVERY_WORDS):
            await _delivery_branch(ctx, out, order_id, order, items)
        elif _has_any(message, PAYMENT_WORDS):
            await _payment_branch(ctx, out, order_id, order, items)
        else:
            # Unknown claim type on an active order: check money first, then delivery.
            await _payment_branch(ctx, out, order_id, order, items)
            if out["assessment"]["case_status"] == "no_action":
                ctx.cited.clear()
                out = _draft(ctx.cid)
                await _delivery_branch(ctx, out, order_id, order, items)

    out["evidence_refs"] = ctx.cited[:30]
    return verifier(ctx, out)
