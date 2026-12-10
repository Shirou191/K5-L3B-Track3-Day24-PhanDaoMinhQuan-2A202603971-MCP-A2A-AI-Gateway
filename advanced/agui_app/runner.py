"""Turn one run of ``solve_case`` into an AG-UI event stream, without changing ``solve_case``.

Layers (top to bottom) for an investigation run::

    solve_case ──► ResilientGateway ──► ObservingSource ──► EvidenceSource (MCP)
         │            (retry, idempotency)   (one TOOL_CALL_* per attempt, so retries are visible)
         └──► ObservingTrace ──► TraceWriter (traces/agui-trace.jsonl)
                 (task_assigned/handoff → STEP_*, every event → STATE_DELTA add /timeline/-)

Observers push events into an ``asyncio.Queue``; ``investigate`` runs the solver in a task and
yields queued events until it finishes, then the final output, a summary message and
RUN_FINISHED. Any unexpected exception becomes RUN_ERROR and the stream ends.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from student_agent.cases import CASE_ID_PATTERN
from student_agent.fallback import emit_fallback_trace, insufficient_evidence_output
from student_agent.resilience import EvidenceSource, GatewayError, ResilientGateway, RetryPolicy
from student_agent.trace import TraceWriter

Emit = Callable[[BaseEvent], None]
Solver = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]
SourceFactory = Callable[[], AbstractAsyncContextManager[EvidenceSource]]
TIMELINE_KEYS = ("occurred_at", "actor", "event_type", "target", "decision_code", "tool_name",
                 "evidence_refs")


def _id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


class ObservingSource:
    """Wraps the raw MCP source *below* ResilientGateway: every attempt is one tool call."""

    def __init__(self, inner: EvidenceSource, emit: Emit) -> None:
        self._inner = inner
        self._emit = emit

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        call_id = _id("tc")
        self._emit(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        self._emit(ToolCallArgsEvent(tool_call_id=call_id,
                                     delta=json.dumps({"case_id": case_id, **arguments})))
        self._emit(ToolCallEndEvent(tool_call_id=call_id))
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        except Exception as exc:
            # The resilient gateway above decides whether to retry; the UI just sees the attempt.
            error = str(exc)[:200] or type(exc).__name__
            self._emit(ToolCallResultEvent(message_id=_id("msg"), tool_call_id=call_id,
                                           content=json.dumps({"error": error}), role="tool"))
            self._emit(StateDeltaEvent(delta=[{"op": "add", "path": "/tool_calls/-", "value": {
                "id": call_id, "tool": tool_name, "args": arguments, "status": "error",
                "error": error}}]))
            raise
        # Only a summary goes to the browser, never the evidence data itself.
        data = evidence.get("data") or {}
        summary = {"evidence_ref": evidence.get("evidence_ref"), "domain": evidence.get("domain"),
                   "found": data.get("found", True) is not False}
        self._emit(ToolCallResultEvent(message_id=_id("msg"), tool_call_id=call_id,
                                       content=json.dumps(summary), role="tool"))
        self._emit(StateDeltaEvent(delta=[{"op": "add", "path": "/tool_calls/-", "value": {
            "id": call_id, "tool": tool_name, "args": arguments, "status": "ok", **summary}}]))
        return evidence


class ObservingTrace:
    """Same interface as TraceWriter: writes the trace, then mirrors it to the UI."""

    def __init__(self, inner: TraceWriter, emit: Emit) -> None:
        self._inner = inner
        self._emit = emit
        self.open_steps: list[str] = []

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        kind, actor, target = event["event_type"], event["actor"], event.get("target")
        if kind == "task_assigned" and target:
            if target in self.open_steps:  # re-assigned without handoff: close the old step
                self.finish(target)
            self.open_steps.append(target)
            self._emit(StepStartedEvent(step_name=target))
        if kind == "verification_completed":
            self._emit(StepStartedEvent(step_name="verifier"))
        self._emit(StateDeltaEvent(delta=[{"op": "add", "path": "/timeline/-", "value": {
            k: event[k] for k in TIMELINE_KEYS if k in event}}]))
        if kind == "handoff" and actor in self.open_steps:
            self.finish(actor)
        if kind == "verification_completed":
            self._emit(StepFinishedEvent(step_name="verifier"))
        return event

    def finish(self, name: str) -> None:
        self.open_steps.remove(name)
        self._emit(StepFinishedEvent(step_name=name))

    def close_all(self) -> None:
        for name in list(self.open_steps):
            self.finish(name)


def text_message(text: str) -> list[BaseEvent]:
    message_id = _id("msg")
    chunks = [c for c in re.split(r"(?<=[.!?])\s+", text) if c] or [text]
    events: list[BaseEvent] = [TextMessageStartEvent(message_id=message_id, role="assistant")]
    for i, chunk in enumerate(chunks):
        events.append(TextMessageContentEvent(message_id=message_id,
                                              delta=chunk + (" " if i < len(chunks) - 1 else "")))
    events.append(TextMessageEndEvent(message_id=message_id))
    return events


def summarize(output: dict[str, Any]) -> str:
    a = output["assessment"]
    money = output["financial_resolution"]
    parties = ", ".join(p["party_type"] + (f" {p['party_id']}" if p.get("party_id") else "")
                        for p in output["root_cause_analysis"]["responsible_parties"]) or "none"
    text = (f"{output['case_id']}: {a['primary_issue']} ({a['case_status']}, confidence "
            f"{a['confidence']}). Refund {money['recommended_refund_brl']} BRL. "
            f"Responsible: {parties}. Evidence: {len(output['evidence_refs'])} refs.")
    if output.get("data_conflicts"):
        text += f" Data conflicts: {len(output['data_conflicts'])}."
    return text


async def investigate(
    case: dict[str, Any],
    source_factory: SourceFactory,
    trace_writer: TraceWriter,
    solver: Solver,
    *,
    thread_id: str,
    run_id: str,
    policy: RetryPolicy | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    on_output: Callable[[dict[str, Any]], None] | None = None,
) -> AsyncIterator[BaseEvent]:
    cid = case["case_id"]
    queue: asyncio.Queue[BaseEvent] = asyncio.Queue()
    yield RunStartedEvent(thread_id=thread_id, run_id=run_id)
    yield StateSnapshotEvent(snapshot={"case_id": cid, "status": "running", "timeline": [],
                                       "tool_calls": [], "output": None})
    trace = ObservingTrace(trace_writer, queue.put_nowait)

    async def work(source: EvidenceSource) -> dict[str, Any]:
        gateway = ResilientGateway(ObservingSource(source, queue.put_nowait), policy, sleep=sleep)
        trace.emit(case_id=cid, event_type="case_received", actor="coordinator")
        try:
            output = await solver(case, gateway, trace)
        except GatewayError as exc:  # same safe fallback as `day24 run`
            trace.close_all()
            output = insufficient_evidence_output(cid, reason=f"TOOL_{exc.kind}")
            emit_fallback_trace(trace, cid, f"TOOL_{exc.kind}")  # type: ignore[arg-type]
        trace.close_all()
        trace.emit(case_id=cid, event_type="case_finalized", actor="coordinator")
        return output

    task: asyncio.Task[dict[str, Any]] | None = None
    try:
        async with source_factory() as source:
            task = asyncio.create_task(work(source))
            while not (task.done() and queue.empty()):
                getter = asyncio.ensure_future(queue.get())
                await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
                if getter.done():
                    yield getter.result()
                else:
                    getter.cancel()
            output = task.result()  # re-raises the solver's exception, handled below
    except Exception as exc:
        while not queue.empty():  # deliver what the agents did before the failure
            yield queue.get_nowait()
        yield StateDeltaEvent(delta=[{"op": "replace", "path": "/status", "value": "error"}])
        yield RunErrorEvent(message=f"{type(exc).__name__}: {exc}"[:500],
                            code=type(exc).__name__)
        return
    finally:
        if task is not None and not task.done():
            task.cancel()  # client went away: stop the investigation, do not leak the task

    if on_output:
        on_output(output)
    yield StateDeltaEvent(delta=[{"op": "replace", "path": "/output", "value": output},
                                 {"op": "replace", "path": "/status", "value": "done"}])
    for event in text_message(summarize(output)):
        yield event
    yield RunFinishedEvent(thread_id=thread_id, run_id=run_id, result={"case_id": cid})


# --- follow-up chat: answers only from the output already produced in this thread -----------

def answer(question: str, output: dict[str, Any] | None) -> str:
    if output is None:
        return ("No investigation in this thread yet. Run a case first (type a case_id such as "
                "L3A_MOCK_001), then ask about it.")
    q = question.lower()
    a = output["assessment"]
    money = output["financial_resolution"]
    rca = output["root_cause_analysis"]
    parts = []
    if any(w in q for w in ("refund", "hoàn", "bao nhiêu", "how much", "money", "tiền")):
        lines = "; ".join(f"{line['reason_code']} {line['amount_brl']} BRL → {line['entity_id']}"
                          for line in money["refund_lines"]) or "no refund line"
        parts.append(f"Recommended refund: {money['recommended_refund_brl']} BRL ({lines}).")
    if any(w in q for w in ("responsib", "chịu trách nhiệm", "who", "ai ", "fault", "lỗi")):
        parties = ", ".join(p["party_type"] + (f" {p['party_id']}" if p.get("party_id") else "")
                            for p in rca["responsible_parties"]) or "no responsible party"
        causes = ", ".join(c["cause_code"] for c in rca["ranked_causes"]) or "none"
        parts.append(f"Responsible: {parties}. Cause: {causes}.")
    if any(w in q for w in ("evidence", "bằng chứng", "evidence_ref", "proof")):
        parts.append(f"Evidence refs ({len(output['evidence_refs'])}): "
                     + ", ".join(output["evidence_refs"]) + ".")
    if any(w in q for w in ("conflict", "xung đột", "mâu thuẫn")):
        conflicts = "; ".join(f"{c['field']}: {' vs '.join(c['sources'])} → {c['selected_source']}"
                              for c in output["data_conflicts"]) or "none"
        parts.append(f"Data conflicts: {conflicts}.")
    if any(w in q for w in ("issue", "vấn đề", "kết luận", "what happened", "status",
                            "confidence", "action", "hành động")):
        parts.append(f"Conclusion: {a['primary_issue']}, status {a['case_status']}, confidence "
                     f"{a['confidence']}. Actions: {', '.join(output['resolution_actions'])}.")
    if not parts:
        parts.append("I can only answer from this case's output: ask about the refund, who is "
                     "responsible, the evidence, data conflicts or the conclusion. "
                     + summarize(output))
    return " ".join(parts)


def _last_user_text(run_input: RunAgentInput) -> str:
    for message in reversed(run_input.messages):
        if message.role == "user":
            content = message.content
            if isinstance(content, str):
                return content
            return " ".join(getattr(part, "text", "") for part in content or [])
    return ""


class AgentService:
    """One AG-UI endpoint: an investigation run or a follow-up chat run, keyed by threadId."""

    def __init__(self, *, load_case: Callable[[str], dict[str, Any] | None],
                 source_factory: SourceFactory, trace_writer: TraceWriter,
                 solver: Solver, policy: RetryPolicy | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self.load_case = load_case
        self.source_factory = source_factory
        self.trace_writer = trace_writer
        self.solver = solver
        self.policy = policy
        self.sleep = sleep
        self.outputs: dict[str, dict[str, Any]] = {}  # threadId -> last output

    async def run(self, run_input: RunAgentInput) -> AsyncIterator[BaseEvent]:
        props = run_input.forwarded_props if isinstance(run_input.forwarded_props, dict) else {}
        text = _last_user_text(run_input).strip()
        case_id = props.get("case_id") or (text if CASE_ID_PATTERN.fullmatch(text) else None)
        thread_id, run_id = run_input.thread_id, run_input.run_id

        if case_id:
            case = self.load_case(case_id) if CASE_ID_PATTERN.fullmatch(case_id) else None
            if case is None:
                yield RunStartedEvent(thread_id=thread_id, run_id=run_id)
                yield RunErrorEvent(message=f"unknown case_id {case_id!r}", code="UNKNOWN_CASE")
                return
            async for event in investigate(
                case, self.source_factory, self.trace_writer, self.solver,
                thread_id=thread_id, run_id=run_id, policy=self.policy, sleep=self.sleep,
                on_output=lambda out: self.outputs.__setitem__(thread_id, out),
            ):
                yield event
            return

        yield RunStartedEvent(thread_id=thread_id, run_id=run_id)
        for event in text_message(answer(text, self.outputs.get(thread_id))):
            yield event
        yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)
