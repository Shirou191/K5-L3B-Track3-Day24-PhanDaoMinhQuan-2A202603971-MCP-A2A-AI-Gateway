"""MCP Apps bonus: in-process client tests for the case-review server."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp import Client

from advanced.case_review.server import UI_URI, build_server

pytestmark = pytest.mark.anyio

REF_A = "ev_TEST_aaaaaaaaaaaaaaaaaaaaaaaa"
REF_B = "ev_TEST_bbbbbbbbbbbbbbbbbbbbbbbb"
REF_ORPHAN = "ev_TEST_cccccccccccccccccccccccc"


def _event(case_id: str, event_type: str, actor: str, **extra: object) -> dict:
    return {"schema_version": "day24-trace-event-v1", "event_id": f"evt_{event_type}_{actor}",
            "case_id": case_id, "event_type": event_type,
            "occurred_at": "2026-12-10T09:00:00.000000Z", "actor": actor, **extra}


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    output = {
        "schema_version": "day24-l3a-output-v2", "case_id": "CASE_A",
        "assessment": {"primary_issue": "duplicate_charge", "case_status": "action_required",
                       "confidence": 0.95},
        "affected_entities": {"order_ids": ["o1"], "item_ids": [], "seller_ids": [],
                              "payment_references": ["pay2"], "shipment_ids": []},
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": "DUPLICATE_CAPTURE", "rank": 1}],
            "responsible_parties": [{"party_type": "payment_provider", "party_id": None}]},
        "evidence_refs": [REF_A, REF_B, REF_ORPHAN],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 12.0,
                                 "refund_lines": [{"reason_code": "DUPLICATE_CAPTURE",
                                                   "amount_brl": 12.0, "entity_id": "pay2"}]},
        "resolution_actions": ["REFUND_DUPLICATE_CAPTURE"],
    }
    (tmp_path / "outputs" / "CASE_A.json").write_text(json.dumps(output), encoding="utf-8")
    other = dict(output, case_id="CASE_B", evidence_refs=[])
    (tmp_path / "outputs" / "CASE_B.json").write_text(json.dumps(other), encoding="utf-8")
    events = [
        _event("CASE_A", "case_received", "coordinator"),
        _event("CASE_A", "task_assigned", "coordinator", target="order-agent"),
        _event("CASE_A", "tool_result_consumed", "order-agent", tool_name="get_order",
               evidence_refs=[REF_A]),
        _event("CASE_A", "tool_result_consumed", "payment-agent", tool_name="get_payments",
               evidence_refs=[REF_B]),
        _event("CASE_A", "verification_completed", "verifier", decision_code="PASS"),
        _event("CASE_B", "case_received", "coordinator"),
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    (tmp_path / ".env").write_text("MCP_API_KEY=sk-team-should_never_leak\n", encoding="utf-8")
    return tmp_path


async def test_tools_declare_ui_and_visibility(root: Path) -> None:
    async with Client(build_server(root)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert {"review_case", "flag_case", "list_cases", "list_flagged"} <= set(tools)
    assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
    assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
    assert not (tools["list_cases"].meta or {}).get("ui")


async def test_ui_resource_is_mcp_app_html(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.read_resource(UI_URI)
    content = result.contents[0]
    assert content.mime_type == "text/html;profile=mcp-app"
    assert content.text.lstrip().startswith("<!DOCTYPE html>")
    assert "ui/initialize" in content.text and ".innerHTML" not in content.text
    assert "<script src" not in content.text  # self-contained, no CDN


async def test_review_case_links_evidence_and_detects_orphans(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("review_case", {"case_id": "CASE_A"})
    assert not result.is_error
    data = result.structured_content
    links = {e["evidence_ref"]: e["consumed_by"] for e in data["evidence"]}
    assert links[REF_A] == ["order-agent"]
    assert links[REF_B] == ["payment-agent"]
    assert links[REF_ORPHAN] == ["unlinked"]
    assert data["unlinked_refs"] == [REF_ORPHAN]
    assert [t["event_type"] for t in data["timeline"]][0] == "case_received"
    assert len(data["timeline"]) == 5  # CASE_B events are not mixed in
    assert data["refund_lines"][0]["amount_brl"] == 12.0
    text = result.content[0].text  # meaningful text for hosts without Apps support
    assert "duplicate_charge" in text and REF_ORPHAN in text
    assert "should_never_leak" not in json.dumps(data)


@pytest.mark.parametrize("bad", ["../secrets", "..\\secrets", "CASE_A/../../.env", "a", ""])
async def test_path_traversal_rejected(root: Path, bad: str) -> None:
    async with Client(build_server(root)) as client:
        review = await client.call_tool("review_case", {"case_id": bad})
        flag = await client.call_tool("flag_case", {"case_id": bad, "reason_code": "BAD_CASE"})
    assert review.is_error and flag.is_error
    assert "invalid case_id" in review.content[0].text


async def test_flag_case_is_idempotent_and_never_touches_outputs(root: Path) -> None:
    before = (root / "outputs" / "CASE_A.json").read_bytes()
    async with Client(build_server(root)) as client:
        first = await client.call_tool("flag_case", {"case_id": "CASE_A",
                                                     "reason_code": "WRONG_REFUND_AMOUNT"})
        second = await client.call_tool("flag_case", {"case_id": "CASE_A",
                                                      "reason_code": "WRONG_REFUND_AMOUNT"})
        other = await client.call_tool("flag_case", {"case_id": "CASE_A",
                                                     "reason_code": "NEEDS_HUMAN_REVIEW"})
        bad = await client.call_tool("flag_case", {"case_id": "CASE_A", "reason_code": "bad"})
        flagged = await client.call_tool("list_flagged", {})
        review = await client.call_tool("review_case", {"case_id": "CASE_A"})
    assert first.structured_content["created"] is True
    assert second.structured_content["created"] is False
    assert other.structured_content["created"] is True
    assert bad.is_error
    lines = (root / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert flagged.structured_content["count"] == 2
    assert review.structured_content["flags"] == ["WRONG_REFUND_AMOUNT", "NEEDS_HUMAN_REVIEW"]
    assert (root / "outputs" / "CASE_A.json").read_bytes() == before


async def test_list_cases(root: Path) -> None:
    async with Client(build_server(root)) as client:
        result = await client.call_tool("list_cases", {})
    rows = result.structured_content["cases"]
    assert [r["case_id"] for r in rows] == ["CASE_A", "CASE_B"]
    assert rows[0]["primary_issue"] == "duplicate_charge"
