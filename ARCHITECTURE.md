# Architecture Record · Day 24 · Track 3

Thiết kế của `solve_case()` trong [src/student_agent/workflow.py](src/student_agent/workflow.py).
Tài liệu chỉ ghi các quyết định kiểm chứng được (tool, decision code, invariant), không ghi
prompt hay nội dung suy luận.

## 1. System overview

```text
inputs/<case_id>.json
   │  (CLI ghi case_received)
   ▼
Coordinator ── đọc referenced_order_ids + lời khách (chỉ để chọn agent, không để kết luận)
   │
   ├─► order-agent ── get_order, get_order_items ──► ORDER_FOUND / ORDER_NOT_FOUND
   │        │
   │        ├─ found=false ───────────────────────────► insufficient_evidence
   │        ├─ order_status ∈ {canceled, unavailable} ─► nhánh HUỶ:
   │        │      payment-agent (get_payments) + refund-agent (get_refunds)
   │        │      policy-agent: refund_sla (có refund) | refund (chưa có refund)
   │        ├─ lời khách về giao hàng ─────────────────► nhánh GIAO HÀNG:
   │        │      shipment-agent (get_shipment) + policy-agent: late_delivery
   │        │      (+ data_sources nếu order và shipment lệch nhau)
   │        └─ lời khách về thanh toán ────────────────► nhánh THANH TOÁN:
   │               payment-agent (get_payments) + policy-agent: payments
   ▼
Coordinator ghép output nháp (chỉ trích ref ủng hộ kết luận)
   ▼
Verifier ── không gọi tool, kiểm invariant ── PASS | DOWNGRADED_<lý do>
   ▼
outputs/<case_id>.json, traces/trace.jsonl   (CLI ghi case_finalized)

Mọi lời gọi tool đi qua ResilientGateway (idempotency, retry, timeout) → MCP server (audit).
```

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | case input (`case_id`, `referenced_order_ids`, `customer_message`, `received_at`) | Chọn nhánh theo trạng thái đơn (evidence) và loại lời khai; giao việc; ghép output; quyết định `primary_issue` | `task_assigned` cho từng agent; output nháp cho verifier |
| Order/item | `order_id` | Gọi `get_order`, `get_order_items`; báo đơn có tồn tại không, trạng thái, item, seller, tổng tiền hàng + phí ship | `handoff` `ORDER_FOUND` / `ORDER_NOT_FOUND` |
| Payment | `order_id`, tổng tiền hàng + phí ship (nếu có) | Gọi `get_payments`; tìm capture trùng (cùng `authorization_id` và cùng số tiền), thu thừa, trả nhiều phần | `handoff` `DUPLICATE_CAPTURE` / `OVERCHARGE` / `SPLIT_PAYMENT_MATCHES_TOTAL` / `SINGLE_CAPTURE_MATCHES_TOTAL` / `NO_CAPTURE` |
| Shipment | `order_id`, order record, items | Gọi `get_shipment`; so các trường ngày giữa order và shipment để phát hiện xung đột | `handoff` `SHIPMENT_FOUND` / `SOURCE_CONFLICT` / `SHIPMENT_NOT_FOUND` |
| Refund | `order_id` | Gọi `get_refunds`; trạng thái hoàn tiền | `handoff` `REFUND_FAILED` / `REFUND_PENDING` / `NO_REFUND` |
| Policy | `topic` | Gọi `get_policy(topic)` cho đúng loại vấn đề; `processing_days` của `refund_sla`, nguồn được tin của `data_sources` được dùng trực tiếp trong suy luận | `policy_decided` `APPLY_<TOPIC>`, `handoff` `POLICY_<TOPIC>_LOADED` |
| Verifier | output nháp + tập ref đã nhận trong case | Kiểm invariant (mục 6); không gọi tool | `verification_completed` `PASS` hoặc `DOWNGRADED_<LÝ_DO>` |

Quyền gọi tool: mỗi agent chỉ gọi tool trong miền của mình (bảng trên). Coordinator và verifier
không gọi tool. Không agent nào gọi `get_seller`, `get_customer`, `get_product`: các thông tin cần
(seller_id, giá, phí ship) đã có trong `get_order_items`, và evidence thừa làm giảm độ chính xác
của phần trích dẫn.

## 3. Giao tiếp giữa các agent

- **Envelope**: mỗi agent là một hàm `async` nhận `CaseContext` (gắn `case_id`, gateway, trace)
  và tham số miền (`order_id`, tổng tiền...), trả về dict gồm evidence gốc và các sự kiện đã tính
  (ví dụ `duplicates`, `overcharge`, `conflicts`). Coordinator chỉ đọc các trường này.
- **Correlation**: mọi lời gọi tool và mọi event trace mang `case_id` của case hiện tại.
  `CaseContext.received` chỉ chứa ref nhận trong case này; CLI gọi `gateway.forget_case` sau mỗi
  case nên cache không bao giờ dùng chéo case.
- **Điều kiện handoff**: agent luôn handoff về coordinator sau khi dùng xong evidence, kèm decision
  code ở bảng mục 2. Coordinator chỉ giao việc tiếp khi đã nhận handoff trước (chạy tuần tự).
- **Định tuyến**: trạng thái đơn (evidence) được ưu tiên trước lời khách. Lời khách chỉ chọn
  giữa nhánh giao hàng và nhánh thanh toán khi đơn đang hoạt động; nếu không nhận ra loại lời khai,
  coordinator chạy nhánh thanh toán rồi tới nhánh giao hàng.
- **Timeout và vòng lặp**: không có vòng lặp giữa agent; mỗi tool được gọi tối đa một lần mỗi
  case (idempotency key `(case_id, tool, args)`). Timeout mỗi lời gọi 60 s và retry do
  `ResilientGateway` lo, agent không tự retry.

## 4. Evidence lifecycle

1. `CaseContext.fetch` gọi `gateway.call(tool, case_id=..., ...)`. `EvidenceGateway` đã kiểm
   response theo `mcp-evidence-response-v1.schema.json` (sai contract → `ValueError` →
   `INVALID_RESPONSE`).
2. Ref được lưu vào `ctx.received[ref] = tool` và agent emit `tool_result_consumed` với đúng ref.
3. Khi một nhánh kết luận, coordinator gọi `ctx.cite(...)` chỉ cho evidence ủng hộ kết luận đó
   (ví dụ `duplicate_charge`: order, items, payments, policy `payments`; không trích refund hay
   shipment). Evidence `found=false` được trích như **bằng chứng vắng mặt** cho
   `insufficient_evidence`.
4. `output.evidence_refs = ctx.cited`; verifier kiểm mọi ref nằm trong `ctx.received`.
5. Ref không được sửa, tạo hay dùng lại giữa các case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `try_call` để agent hạ cấp kết luận, hoặc fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Không dùng LLM: lời khách được đọc bằng từ khoá, nên không có điểm lỗi này | Rule-based là đường chính | Không áp dụng |
| Source conflict | Không (không phải lỗi tạm thời) | Shipment-agent báo `SOURCE_CONFLICT`; policy-agent gọi `get_policy("data_sources")`; dùng nguồn policy chỉ định (carrier tracking), ghi `data_conflicts` với `selected_source` và `resolution_code=CARRIER_TRACKING_AUTHORITATIVE`; trích dẫn ref policy `data_sources` | `handoff` `SOURCE_CONFLICT`, `policy_decided` `APPLY_DATA_SOURCES` |
| Invalid specialist result | Không | Verifier hạ cấp: `case_status=needs_investigation`, confidence ≤ 0.3, bỏ tiền hoàn, hành động `ESCALATE_TO_MANUAL_REVIEW`; bỏ ref không thuộc case | `verification_completed` `DOWNGRADED_<LÝ_DO>` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

Agent dùng `gateway.call` (không phải `try_call`): khi một nguồn bắt buộc vẫn lỗi sau 3 lần thử,
cả case rơi về fallback `insufficient_evidence` của CLI thay vì kết luận từ evidence thiếu.

## 6. Verification invariants

Verifier (hàm `verifier`) kiểm trước khi chốt; mỗi lỗi có một mã:

| Invariant | Mã khi vi phạm |
| --- | --- |
| Tổng `refund_lines[].amount_brl` = `recommended_refund_brl` (sai số 0.01) | `REFUND_TOTAL_MISMATCH` |
| Mọi `evidence_ref` trong output đều nhận từ gateway trong case này | `FOREIGN_EVIDENCE_REF` |
| Có ít nhất một ref được trích | `NO_EVIDENCE_CITED` |
| `no_action` thì không hoàn tiền | `NO_ACTION_WITH_REFUND` |
| `action_required` thì có ít nhất một hành động | `ACTION_REQUIRED_WITHOUT_ACTION` |
| `insufficient_evidence` thì không hoàn tiền và confidence ≤ 0.5 | `INSUFFICIENT_EVIDENCE_TOO_CONFIDENT` |
| `confidence` ∈ [0, 1] | `CONFIDENCE_OUT_OF_RANGE` |
| `order_ids` ⊆ `referenced_order_ids` của case (entity scope) | `ORDER_OUT_OF_SCOPE` |
| Seller bị quy trách nhiệm phải có trong `seller_ids` | `SELLER_NOT_IN_ENTITIES` |

Schema đầy đủ do CLI kiểm (`contracts.validate_output`) trước khi ghi file. Khi có vi phạm, verifier
**hạ cấp** (không sửa số cho khớp).

## 7. Reproducibility

- Không dùng LLM, không có random trong `solve_case`: cùng evidence cho cùng output.
- Python 3.12, cài bằng `pip install -e ".[dev]"` theo `pyproject.toml` (khoảng phiên bản đã ghim
  ở đó). Dữ liệu: `day26-cases-v2.zip` (SHA-256 kiểm trong script) + Olist từ Kaggle, kiểm băm
  bởi `day24 build-world`.
- Chạy tuần tự từng case, mỗi case tuần tự từng agent (không concurrency).
- `RetryPolicy` mặc định: 3 lần, backoff 0.5 s × 2^(n-1), tối đa 8 s, jitter ±25 %, timeout 60 s.
- Lệnh: `day24 mock-server [--fault-rate F]`, `day24 run --note "..."`, `day24 validate`,
  `day24 package`, `day24 verify --mssv 2A202603971`. Không ghi API key vào repo.
