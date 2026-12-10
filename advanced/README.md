# Bonus · Day 24 · Track 3

Hai bài nâng cao, đều đứng ngoài bài chính: không sửa `workflow.py`, `outputs/`,
`traces/trace.jsonl` hay `results/runs.csv`.

```sh
python -m pip install -e ".[dev,advanced]"
pytest -q advanced/tests          # 15 test: 6 MCP Apps + 5 AG-UI (+ parametrize)
```

## Bài 1 · MCP Apps: `case-review` ([case_review/](case_review/))

| File | Vai trò |
|---|---|
| `server.py` | MCP server `case-review` (`MCPServer` + extension `Apps`). Tool `review_case` gắn UI `ui://case-review/review.html`; `flag_case` có `_meta.ui.visibility=["app"]`; `list_cases`, `list_flagged` cho model. Chỉ đọc `outputs/` và `traces/trace.jsonl`; chỉ ghi `review/flags.jsonl`. |
| `review.html` | View (HTML thuần, tự chứa): `ui/initialize` → `ui/notifications/initialized` → nhận `tool-input`/`tool-result` → render bằng `textContent` → `tools/call flag_case` → `size-changed`. Chỉ nhận message có `event.source === window.parent`. |
| `dev_host.py`, `host.html` | Host tối giản để demo trong trình duyệt: gọi server bằng `mcp.Client` in-process, render resource trong `<iframe sandbox="allow-scripts">`, trả lời JSON-RPC của view qua `postMessage`. |

Kiểm tra an toàn: `case_id` được kiểm bằng `CASE_ID_PATTERN` trước khi đọc file (chặn
`../secrets`); `reason_code` theo `^[A-Z][A-Z0-9_]{2,79}$`; `flag_case` idempotent theo
`(case_id, reason_code)`; mọi tool UI vẫn trả `content` text cho host không hỗ trợ Apps.

```sh
python -m advanced.case_review.server --port 8002      # MCP Streamable HTTP: /mcp
python -m advanced.case_review.dev_host --port 8003    # demo: http://127.0.0.1:8003/?case=L3A_MOCK_063
```

## Bài 2 · AG-UI: timeline điều tra + chat ([agui_app/](agui_app/))

| File | Vai trò |
|---|---|
| `runner.py` | `ObservingSource` bọc MCP source **dưới** `ResilientGateway` (mỗi lần thử là một `TOOL_CALL_START/ARGS/END/RESULT`, nên retry hiện trên UI); `ObservingTrace` bọc `TraceWriter` (`task_assigned`/`handoff` → `STEP_STARTED`/`STEP_FINISHED`, mọi trace event → `STATE_DELTA add /timeline/-`). `investigate()` chạy `solve_case` thật trong `asyncio.Task`, phát `RUN_STARTED` → `STATE_SNAPSHOT` → … → `STATE_DELTA replace /output` → tin nhắn tóm tắt → `RUN_FINISHED`; lỗi bất kỳ → `RUN_ERROR` rồi dừng. `AgentService` định tuyến theo `threadId`: tin nhắn là `case_id` thì điều tra, còn lại thì chat chỉ từ output của thread (luật, không LLM). |
| `patch.py` | JSON Patch tối giản (add/replace/remove) cho test. |
| `server.py` | Starlette: `POST /agent` (RunAgentInput → SSE qua `EventEncoder`), `GET /`, `GET /api/cases`. Trace demo ghi vào `traces/agui-trace.jsonl`, tách khỏi trace nộp bài. |
| `static/index.html` | Hai khung; tự parse SSE từ `fetch` (`ReadableStream`) và tự áp JSON Patch; render bằng `textContent`. |

`TOOL_CALL_RESULT` chỉ mang `{evidence_ref, domain, found}` (hoặc `{error}`), không gửi dữ liệu
khách hàng ra frontend.

```sh
day24 mock-server --fault-rate 0.05                    # terminal 1
python -m advanced.agui_app.server --port 8010         # terminal 2 → http://127.0.0.1:8010/
```

## Ảnh demo ([screenshots/](screenshots/))

- `mcp-apps-1-review-063.png`: review case có `data_conflicts`, mọi ref liên kết tới agent.
- `mcp-apps-2-review-007.png`: case `insufficient_evidence`.
- `mcp-apps-3-flag-008.png`: sau khi bấm "Flag case" trong iframe (`NEEDS_HUMAN_REVIEW`).
- `agui-1-timeline-retry.png`: `fault=0.05`, `get_policy` lỗi 503 (đỏ), gateway retry, case vẫn `done`.
- `agui-2-chat.png`: hỏi tiếp tiền hoàn, bên chịu trách nhiệm, evidence trong cùng thread.
