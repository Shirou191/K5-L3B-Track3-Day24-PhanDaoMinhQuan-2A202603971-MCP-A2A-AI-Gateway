"""`case-review`: an MCP server (with the MCP Apps extension) for reviewing agent outputs.

It only *reads* ``outputs/`` and ``traces/trace.jsonl`` produced by ``day24 run``. It never calls
the Evidence Gateway and never creates or edits ``ev_...`` refs. The only thing it writes is
``review/flags.jsonl`` (operator flags), never ``outputs/``.

Run over Streamable HTTP:  python -m advanced.case_review.server [--root .] [--port 8002]
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

UI_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
HTML_PATH = Path(__file__).with_name("review.html")
TIMELINE_FIELDS = ("occurred_at", "actor", "event_type", "target", "decision_code", "tool_name")
UNLINKED = "unlinked"


class CaseStore:
    """Read-only view of one repo's ``outputs/`` + ``traces/``; append-only flag log."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.outputs = self.root / "outputs"
        self.trace_path = self.root / "traces" / "trace.jsonl"
        self.flags_path = self.root / "review" / "flags.jsonl"

    @staticmethod
    def check_case_id(case_id: str) -> str:
        # Validate before touching the filesystem: blocks "../secrets", "a/b", "C:\\x", ...
        if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
            raise ToolError(f"invalid case_id {case_id!r}: must match {CASE_ID_PATTERN.pattern}")
        return case_id

    def output(self, case_id: str) -> dict[str, Any]:
        path = self.outputs / f"{self.check_case_id(case_id)}.json"
        if not path.is_file():
            raise ToolError(f"no output for case {case_id}: run `day24 run` first")
        return json.loads(path.read_text(encoding="utf-8"))

    def trace(self, case_id: str) -> list[dict[str, Any]]:
        if not self.trace_path.is_file():
            return []
        events = []
        with self.trace_path.open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("case_id") == case_id:
                    events.append(event)
        return events

    def case_ids(self) -> list[str]:
        if not self.outputs.is_dir():
            return []
        return sorted(p.stem for p in self.outputs.glob("*.json")
                      if CASE_ID_PATTERN.fullmatch(p.stem))

    def flags(self) -> list[dict[str, Any]]:
        if not self.flags_path.is_file():
            return []
        with self.flags_path.open(encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]


def review(store: CaseStore, case_id: str) -> dict[str, Any]:
    """Everything an operator needs to accept or flag one case (no raw evidence data)."""
    output = store.output(case_id)
    events = store.trace(case_id)

    consumed_by: dict[str, list[str]] = {}
    for event in events:
        if event.get("event_type") == "tool_result_consumed":
            for ref in event.get("evidence_refs") or []:
                consumed_by.setdefault(ref, [])
                if event["actor"] not in consumed_by[ref]:
                    consumed_by[ref].append(event["actor"])

    evidence = []
    for ref in output.get("evidence_refs", []):
        agents = consumed_by.get(ref, [])
        evidence.append({"evidence_ref": ref, "consumed_by": agents or [UNLINKED],
                         "linked": bool(agents)})

    money = output.get("financial_resolution", {})
    rca = output.get("root_cause_analysis", {})
    flagged = [f["reason_code"] for f in store.flags() if f.get("case_id") == case_id]
    return {
        "case_id": case_id,
        "assessment": output.get("assessment", {}),
        "recommended_refund_brl": money.get("recommended_refund_brl", 0),
        "refund_lines": money.get("refund_lines", []),
        "responsible_parties": rca.get("responsible_parties", []),
        "ranked_causes": rca.get("ranked_causes", []),
        "data_conflicts": output.get("data_conflicts", []),
        "resolution_actions": output.get("resolution_actions", []),
        "timeline": [{k: e.get(k) for k in TIMELINE_FIELDS} for e in events],
        "evidence": evidence,
        "unlinked_refs": [e["evidence_ref"] for e in evidence if not e["linked"]],
        "flags": flagged,
    }


def summary_text(data: dict[str, Any]) -> str:
    """Plain-text rendering for hosts that do not support MCP Apps."""
    a = data["assessment"]
    parties = ", ".join(f"{p['party_type']}:{p.get('party_id') or '-'}"
                        for p in data["responsible_parties"]) or "none"
    lines = [
        f"Case {data['case_id']}: {a.get('primary_issue')} / {a.get('case_status')} "
        f"(confidence {a.get('confidence')})",
        f"Refund: {data['recommended_refund_brl']} BRL in {len(data['refund_lines'])} line(s)",
        f"Responsible: {parties}",
        f"Data conflicts: {len(data['data_conflicts'])}",
        f"Trace events: {len(data['timeline'])}; evidence refs: {len(data['evidence'])}, "
        f"unlinked: {len(data['unlinked_refs'])}",
    ]
    if data["unlinked_refs"]:
        lines.append("Unlinked refs (no tool_result_consumed): " + ", ".join(data["unlinked_refs"]))
    if data["flags"]:
        lines.append("Flags: " + ", ".join(data["flags"]))
    return "\n".join(lines)


def add_flag(store: CaseStore, case_id: str, reason_code: str) -> dict[str, Any]:
    store.check_case_id(case_id)
    if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
        raise ToolError(f"invalid reason_code {reason_code!r}: must match "
                        f"{REASON_CODE_PATTERN.pattern}")
    store.output(case_id)  # only existing cases can be flagged
    for flag in store.flags():
        if flag.get("case_id") == case_id and flag.get("reason_code") == reason_code:
            return {**flag, "created": False}  # idempotent: same pair, no new line
    flag = {"case_id": case_id, "reason_code": reason_code,
            "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z")}
    store.flags_path.parent.mkdir(parents=True, exist_ok=True)
    with store.flags_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(flag, ensure_ascii=False) + "\n")
    return {**flag, "created": True}


def build_server(root: Path | str = ".") -> MCPServer:
    store = CaseStore(Path(root))
    apps = Apps()

    @apps.tool(resource_uri=UI_URI, name="review_case",
               description="Review one case: conclusion, refund lines, responsible parties, data "
               "conflicts, trace timeline and which agent consumed each evidence_ref.")
    def review_case(case_id: str) -> CallToolResult:
        data = review(store, case_id)
        return CallToolResult(content=[TextContent(type="text", text=summary_text(data))],
                              structured_content=data)

    @apps.tool(resource_uri=UI_URI, visibility=["app"], name="flag_case",
               description="Operator flag for a case (UI only). Idempotent per "
               "(case_id, reason_code); writes review/flags.jsonl, never outputs/.")
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        result = add_flag(store, case_id, reason_code)
        verb = "flagged" if result["created"] else "already flagged"
        return CallToolResult(
            content=[TextContent(type="text", text=f"{case_id} {verb} {reason_code}")],
            structured_content=result)

    apps.add_html_resource(UI_URI, HTML_PATH.read_text(encoding="utf-8"),
                           name="case-review", title="Case review",
                           description="Operator review screen for one case", prefers_border=True)

    server = MCPServer("case-review", extensions=[apps],
                       instructions="Read-only review of day24 outputs and traces. Use "
                       "review_case to inspect a case; operators flag cases from the UI.")

    @server.tool(description="All cases with an output: id, primary_issue, status, confidence, "
                 "refund.")
    def list_cases() -> dict[str, Any]:
        rows = []
        for case_id in store.case_ids():
            out = store.output(case_id)
            a = out.get("assessment", {})
            rows.append({"case_id": case_id, "primary_issue": a.get("primary_issue"),
                         "case_status": a.get("case_status"), "confidence": a.get("confidence"),
                         "refund_brl": out.get("financial_resolution", {})
                         .get("recommended_refund_brl", 0)})
        return {"cases": rows, "count": len(rows)}

    @server.tool(description="Cases flagged by an operator (from review/flags.jsonl).")
    def list_flagged() -> dict[str, Any]:
        flags = store.flags()
        return {"flags": flags, "count": len(flags)}

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="case-review MCP server (MCP Apps)")
    parser.add_argument("--root", default=".")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args()
    import uvicorn

    app = build_server(args.root).streamable_http_app()
    print(f"case-review MCP server: http://{args.host}:{args.port}/mcp")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
