"""AG-UI bonus: event-order rules, state reconstruction, follow-up chat and RUN_ERROR."""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder

from advanced.agui_app.patch import apply_patch
from advanced.agui_app.runner import AgentService
from student_agent.contracts import Contracts
from student_agent.resilience import RetryPolicy
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parents[2]
REQUIRED = {"case_received", "task_assigned", "handoff", "verification_completed",
            "case_finalized"}
CASE = {"case_id": "CASE_A", "channel": "chat", "received_at": "2018-01-10T00:00:00Z",
        "customer_id": "c1", "referenced_order_ids": ["o1"],
        "customer_message": "My order o1 was canceled but I was still charged R$ 12.00."}
DATA = {
    "get_order": {"order_id": "o1", "customer_id": "c1", "order_status": "canceled"},
    "get_order_items": {"order_id": "o1", "found": True, "items": [
        {"item_id": "o1#1", "seller_id": "s1", "price": 10.0, "freight_value": 2.0,
         "shipping_limit_date": "2018-01-05 00:00:00"}]},
    "get_payments": {"order_id": "o1", "found": True, "payments": [
        {"payment_reference": "pay1", "authorization_id": "auth1", "payment_sequential": 1,
         "payment_value": 12.0, "status": "captured"}]},
    "get_refunds": {"order_id": "o1", "found": True, "refunds": []},
}
POLICY = {"refund": {"canceled_or_unavailable_after_payment": "Refund the full amount."}}
DOMAIN = {"get_order": "order", "get_order_items": "item", "get_payments": "payment",
          "get_refunds": "refund", "get_policy": "policy"}


class FakeSource:
    """In-memory evidence source; ``flaky`` fails the first get_payments with a 503."""

    def __init__(self, flaky: bool = False) -> None:
        self.flaky = flaky
        self.calls: list[str] = []

    async def list_tools(self) -> list[str]:
        return sorted(DOMAIN)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        self.calls.append(tool_name)
        if self.flaky and tool_name == "get_payments" and self.calls.count(tool_name) == 1:
            raise RuntimeError("MCP tool get_payments failed: 503 service unavailable, try again")
        data = POLICY[arguments["topic"]] if tool_name == "get_policy" else DATA[tool_name]
        return {"schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": "ev_TEST_" + secrets.token_urlsafe(18),
                "result_hash": "sha256:" + "0" * 64, "domain": DOMAIN[tool_name], "data": data}


def make_service(tmp_path: Path, solver: Any = solve_case, *, flaky: bool = False,
                 broken_source: bool = False) -> tuple[AgentService, FakeSource]:
    source = FakeSource(flaky)

    @contextlib.asynccontextmanager
    async def factory() -> AsyncIterator[FakeSource]:
        if broken_source:
            raise ConnectionError("evidence gateway is down")
        yield source

    async def no_sleep(_: float) -> None:
        await asyncio.sleep(0)

    contracts = Contracts(ROOT / "contracts" / "schemas")
    service = AgentService(
        load_case=lambda cid: CASE if cid == "CASE_A" else None, source_factory=factory,
        trace_writer=TraceWriter(tmp_path / "agui-trace.jsonl", contracts), solver=solver,
        policy=RetryPolicy(base_delay=0, jitter=0), sleep=no_sleep)
    return service, source


def run_input(thread: str, text: str, **props: Any) -> RunAgentInput:
    return RunAgentInput.model_validate({
        "threadId": thread, "runId": "run_" + secrets.token_hex(4), "state": {},
        "messages": [{"id": "u1", "role": "user", "content": text}], "tools": [],
        "context": [], "forwardedProps": props})


async def collect(service: AgentService, inp: RunAgentInput) -> list[dict[str, Any]]:
    """Run through the real SSE encoder and parse the wire format back, like the browser."""
    encoder = EventEncoder()
    frames: list[dict[str, Any]] = []

    async def consume() -> None:
        async for event in service.run(inp):
            wire = encoder.encode(event)
            assert wire.startswith("data: ") and wire.endswith("\n\n")
            frames.append(json.loads(wire[len("data: "):]))

    await asyncio.wait_for(consume(), timeout=10)  # a stuck stream fails the test
    return frames


def check_order(events: list[dict[str, Any]]) -> None:
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED"
    terminal = [i for i, t in enumerate(types) if t in ("RUN_FINISHED", "RUN_ERROR")]
    assert terminal == [len(types) - 1], "exactly one terminal event, and it is last"

    open_messages: set[str] = set()
    tool_stage: dict[str, int] = {}
    order = ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]
    open_steps: list[str] = []
    for e in events:
        t = e["type"]
        if t == "TEXT_MESSAGE_START":
            assert e["messageId"] not in open_messages
            open_messages.add(e["messageId"])
        elif t in ("TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END"):
            assert e["messageId"] in open_messages
            if t == "TEXT_MESSAGE_END":
                open_messages.remove(e["messageId"])
        elif t in order:
            stage = order.index(t)
            assert tool_stage.get(e["toolCallId"], -1) == stage - 1, f"{t} out of order"
            tool_stage[e["toolCallId"]] = stage
        elif t == "STEP_STARTED":
            open_steps.append(e["stepName"])
        elif t == "STEP_FINISHED":
            assert e["stepName"] in open_steps
            open_steps.remove(e["stepName"])
    assert not open_messages
    if types[-1] == "RUN_FINISHED":
        assert all(s == 3 for s in tool_stage.values()), "every tool call has START..RESULT"
        assert not open_steps


def reduce_state(events: list[dict[str, Any]]) -> dict[str, Any]:
    state: dict[str, Any] = {}
    for e in events:
        if e["type"] == "STATE_SNAPSHOT":
            state = e["snapshot"]
        elif e["type"] == "STATE_DELTA":
            state = apply_patch(state, e["delta"])
    return state


async def test_investigation_respects_event_order_and_shows_retry(tmp_path: Path) -> None:
    service, source = make_service(tmp_path, flaky=True)
    events = await collect(service, run_input("t1", "CASE_A"))
    check_order(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    results = [json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"]
    assert sum("error" in r for r in results) == 1  # the injected 503 is visible...
    assert source.calls.count("get_payments") == 2  # ...and was retried by ResilientGateway
    ok = [r for r in results if "error" not in r]
    assert all(set(r) == {"evidence_ref", "domain", "found"} for r in ok)  # summary only
    assert {e["stepName"] for e in events if e["type"] == "STEP_STARTED"} >= {
        "order-agent", "payment-agent", "refund-agent", "policy-agent", "verifier"}
    trace_lines = (tmp_path / "agui-trace.jsonl").read_text(encoding="utf-8").splitlines()
    assert trace_lines and all(json.loads(line)["case_id"] == "CASE_A" for line in trace_lines)


async def test_state_reconstruction(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path)
    events = await collect(service, run_input("t2", "investigate", case_id="CASE_A"))
    state = reduce_state(events)
    assert state["status"] == "done"
    assert state["output"]["case_id"] == "CASE_A"
    assert state["output"]["assessment"]["primary_issue"] == "canceled_order_paid"
    assert {t["event_type"] for t in state["timeline"]} >= REQUIRED
    assert len(state["tool_calls"]) == 5 and all(c["status"] == "ok" for c in state["tool_calls"])


async def test_follow_up_chat_uses_thread_output(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path)
    await collect(service, run_input("t3", "CASE_A"))
    events = await collect(service, run_input("t3", "How much is refunded and who is responsible?"))
    check_order(events)
    text = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert "12.0 BRL" in text and "platform" in text
    assert "Evidence refs" not in text  # "refunded" must not trigger the evidence answer
    assert not any(e["type"].startswith("TOOL_CALL") for e in events)  # no new MCP calls

    other = await collect(service, run_input("t-other", "How much is refunded?"))
    other_text = "".join(e["delta"] for e in other if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert "No investigation in this thread" in other_text


async def test_solver_error_ends_with_run_error(tmp_path: Path) -> None:
    async def broken(case: Any, gateway: Any, trace: Any) -> dict[str, Any]:
        await gateway.call("get_order", case_id=case["case_id"], order_id="o1")
        raise NotImplementedError("Implement the L3A multi-agent workflow in solve_case()")

    service, _ = make_service(tmp_path, solver=broken)
    events = await collect(service, run_input("t4", "CASE_A"))
    check_order(events)
    assert events[-1]["type"] == "RUN_ERROR"
    assert "NotImplementedError" in events[-1]["message"]
    assert reduce_state(events)["status"] == "error"


async def test_unreachable_gateway_and_unknown_case_end_with_run_error(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path, broken_source=True)
    events = await collect(service, run_input("t5", "CASE_A"))
    check_order(events)
    assert events[-1]["type"] == "RUN_ERROR" and "down" in events[-1]["message"]

    service, _ = make_service(tmp_path)
    unknown = await collect(service, run_input("t6", "NOPE_404"))
    check_order(unknown)
    assert unknown[-1]["type"] == "RUN_ERROR" and unknown[-1]["code"] == "UNKNOWN_CASE"
