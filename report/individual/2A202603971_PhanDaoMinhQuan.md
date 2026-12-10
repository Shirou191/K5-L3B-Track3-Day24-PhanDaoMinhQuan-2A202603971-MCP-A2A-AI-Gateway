# Báo cáo Day 24 · Track 3 · Phan Dao Minh Quan · 2A202603971

Fork: https://github.com/Shirou191/K5-L3B-Track3-Day24-PhanDaoMinhQuan-2A202603971-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `57214c9` (2026-12-10 09:08:58 UTC). Lần chạy thí nghiệm đầu tiên (`fault=0`) ghi
lúc 09:09:08 UTC trong `results/runs.csv`, sau commit này.

Cơ sở: lần chạy `dev` với code hiện tại (fault 0) có `requests = server_calls = 416`, nghĩa là mỗi
case gọi 3 đến 5 tool, mỗi tool đúng một lần, `cache_hits = 0`. Server tiêm lỗi 503 độc lập cho
từng lời gọi với xác suất `p`. `ResilientGateway` thử tối đa 3 lần, nên:

- số retry kỳ vọng mỗi request ≈ `p + p²` (lần 1 lỗi thì retry; lần 2 lỗi thì retry lần nữa);
- một request chỉ thất bại hẳn khi cả 3 lần đều lỗi: xác suất `p³`; khi đó `gateway.call` raise
  `GatewayError` và CLI ghi fallback cho cả case.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm, `server_calls = requests = 416` |
| `fault=0.05` | khoảng 22 (khoảng 10 đến 35) | 0 | 416 × (0,05 + 0,0025) ≈ 22 retry; xác suất fallback mỗi request 0,05³ = 0,000125, kỳ vọng 416 × 0,000125 ≈ 0,05 case |
| `fault=0.2` | khoảng 100 (khoảng 75 đến 125) | khoảng 3 (0 đến 7) | 416 × (0,2 + 0,04) ≈ 100 retry; 0,2³ = 0,008, kỳ vọng 416 × 0,008 ≈ 3,3 request thất bại hẳn, mỗi request đó làm fallback một case; `requests` sẽ nhỏ hơn 416 một chút vì case fallback dừng giữa chừng |

Dự đoán thêm: ở mọi điều kiện `server_calls ≈ requests + retries` (retry đi tới server, cache hit
thì không), nên với `fault=0.2` `server_calls` khoảng 510 đến 520.

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

| Điều kiện | `retries` dự đoán → đo | `fallback_cases` dự đoán → đo | Đánh giá |
|---|---|---|---|
| `fault=0` | 0 → 0 | 0 → 0 | Đúng |
| `fault=0.05` | ≈ 22 → 25 | 0 → 0 | Đúng (25 nằm trong khoảng 10 đến 35) |
| `fault=0.2` | ≈ 100 → 93 | ≈ 3 → 6 | `retries` đúng; `fallback_cases` cao gấp đôi điểm dự đoán nhưng vẫn trong khoảng 0 đến 7 |

- `fault=0.2`, `fallback_cases`: dự đoán điểm 3,3 nhưng đo được 6. Công thức kỳ vọng đúng, nhưng số
  request thất bại hẳn là biến ngẫu nhiên hiếm (xấp xỉ Poisson với trung bình 3,3), nên phương sai
  lớn: xác suất có từ 6 case trở lên vào khoảng 12 %. Một lần chạy không đủ để kết luận tỉ lệ thật;
  cần chạy lặp nhiều lần mới so được với 0,8 % mỗi request.
- `fault=0.2`, `server_calls`: dự đoán 510 đến 520, đo được 496. Dự đoán sai vì mình đã cộng
  retry dự đoán (100) vào 416, trong khi `requests` thật chỉ còn 403: 6 case fallback dừng ở tool
  bị lỗi nên 13 request phía sau không bao giờ được gửi, và số retry thật (93) cũng thấp hơn kỳ vọng.
  Hệ thức `server_calls = requests + retries` vẫn đúng chính xác: 403 + 93 = 496.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `685b315e3c09` | 416 | 416 | 0 | 0 | 0 |
| `fault=0.05` | `685b315e3c09` | 416 | 441 | 25 | 0 | 0 |
| `fault=0.2` | `685b315e3c09` | 403 | 496 | 93 | 6 | 6 |
| `final` (fault 0, chạy lại sau thí nghiệm) | `685b315e3c09` | 416 | 416 | 0 | 0 | 0 |

Cả 4 lần dùng cùng `workflow_sha`, nên khác biệt chỉ đến từ `--fault-rate` của server.

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở `fault=0.05`, server trả 25 lỗi 503 trên 441 lời
  gọi (5,7 %) và retry che hết cả 25: `failures = 0`, `fallback_cases = 0`, đủ 100 case có kết luận.
  Ở `fault=0.2`, số lời gọi lỗi là 93 + 6 × 1 = 99 trên 496 (20,0 %). Retry che được 93 lỗi nhưng 6
  request lỗi đủ 3 lần liên tiếp, thành `failures = 6` và `fallback_cases = 6`. Như vậy với 3 lần
  thử, retry che hoàn toàn ở `fault=0.05` và bắt đầu để lọt fallback ở `fault=0.2` (khoảng 1,5 %
  request, 6 trên 403).
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** `requests` đếm lời
  gọi logic của agent; `server_calls` đếm mọi lần thử thật sự tới server. Mỗi retry là thêm một lần
  gọi server cho cùng một request, nên `server_calls − requests = retries`: 441 − 416 = 25 ở
  `fault=0.05` (+6,0 %), và 496 − 403 = 93 ở `fault=0.2` (+23,1 %). Ở `fault=0` hai số bằng nhau
  (416 = 416) vì không có retry và `cache_hits = 0` (mỗi tool chỉ được gọi một lần mỗi case).
- **Case nào bị fallback ở `fault=0.2`, và ảnh hưởng gì?** `L3A_MOCK_015` (`get_order_items`),
  `L3A_MOCK_024` (`get_order`), `L3A_MOCK_034` (`get_policy`), `L3A_MOCK_060` (`get_order`),
  `L3A_MOCK_067` (`get_payments`), `L3A_MOCK_068` (`get_order`). Trong lần chạy `final` (fault 0),
  6 case này lần lượt là `late_delivery_seller`, `payment_mismatch`, `valid_split_payment`,
  `late_delivery_logistics`, `refund_failed`, `valid_split_payment`. Ở `fault=0.2` cả 6 thành
  `insufficient_evidence`, `needs_investigation`, confidence 0,2, hoàn tiền 0 và **không trích
  ref nào**. Hệ quả: hệ thống không đoán bừa (đúng tinh thần evidence contract), nhưng sai
  `primary_issue` và thiếu evidence bắt buộc, nên mỗi case này gần như mất điểm. Ví dụ
  `L3A_MOCK_034`: trace cho thấy order-agent và payment-agent đã nhận đủ 3 evidence (order, items,
  payments, kết quả `SPLIT_PAYMENT_MATCHES_TOTAL`), chỉ lời gọi `get_policy` thứ 4 lỗi 3 lần, và
  `GatewayError` làm mất cả 3 evidence tốt. Cải tiến có thể làm: gọi policy bằng `try_call` để
  giữ kết luận với confidence thấp hơn khi chỉ thiếu policy.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Tổng: hệ naive crash 8 trên 11 kịch bản; hệ resilient không crash kịch bản nào (7 OK, 4 FALLBACK
có kiểm soát).

Hai kịch bản và cơ chế sửa trong `resilience.py`:

- **`server_503_twice` (naive crash sau 1 lời gọi)**: lỗi `503 service unavailable` được
  `classify()` xếp vào `ErrorKind.TRANSIENT` nhờ `TRANSIENT_MARKERS` ("503", "unavailable",
  "try again"). `_call_with_retry` thử lại với backoff `RetryPolicy.delay` (0,5 s × 2^(n−1),
  jitter ±25 %), tối đa `max_attempts = 3`: hệ resilient thành công sau 4 lời gọi, 2 retry. Đây
  chính là cơ chế đã che 93 lỗi ở `fault=0.2` phía trên.
- **`duplicate_calls` (naive gọi server 5 lần cho cùng một yêu cầu)**: `idempotency_key(case_id,
  tool, args)` cho cùng một key; lời gọi trùng đang chạy dùng chung `_inflight` future, lời gọi
  sau khi xong lấy từ `_results`. Kết quả: 2 lời gọi server thay vì 5, 3 lần dedup, và mỗi request
  logic chỉ nhận một `evidence_ref` (không sinh ref thừa trong audit).

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.
Ref lấy từ lần chạy `final`.

### 3.1 Một case `insufficient_evidence`: `L3A_MOCK_007`

- **Lời khách**: "I paid for order 17730abf... and never heard back. What happened?"
- **Agent và tool**: coordinator giao `LOOKUP_ORDER` cho order-agent; order-agent gọi `get_order`
  → `ev_MOCK_D0ng1TT7SFvo2Towa52SpG5z5D6nhKcX`, `data.found = false` và cảnh báo "entity not found
  in source system". Order-agent handoff `ORDER_NOT_FOUND` và **không** gọi tiếp
  `get_order_items` hay `get_payments` (không có đơn để tra).
- **Kết luận**: `insufficient_evidence`, `needs_investigation`, confidence 0,2, hoàn tiền 0 BRL,
  hành động `REQUEST_ORDER_DETAILS_FROM_CUSTOMER`; trích đúng 1 ref ở trên làm bằng chứng vắng mặt.
  Verifier: `PASS`.
- **Vì sao không phải `unsupported_claim`**: `unsupported_claim` cần evidence **có** và nói ngược
  lời khách (ví dụ đơn đã giao đúng hạn). Ở đây không có bản ghi đơn nào để đối chiếu, nên không thể
  nói khách sai hay đúng; chỉ có thể nói thiếu evidence. Khách nói "I paid", nhưng lời khai
  không phải evidence nên không có tiền hoàn.

### 3.2 Một case có `data_conflicts`: `L3A_MOCK_063`

- **Lời khách**: "My package for order cb363396... came way after the promised date."
- **Agent và tool**:
  - order-agent: `get_order` → `ev_MOCK_bwBAsO9JYGQU24kNAqocbSwJqD-BmYmb` (dự kiến giao
    2018-07-24, `order_delivered_customer_date` 2018-08-01 20:16:50, bàn giao hãng 2018-07-31
    14:36:00); `get_order_items` → `ev_MOCK_Cx7xVFiwFaviXRXzf3jk3AC_qds4eeiS` (1 item,
    `shipping_limit_date` 2018-07-18 22:25:06, phí ship 7,79).
  - shipment-agent: `get_shipment` → `ev_MOCK_1nuWYVL1uXov6eZnxa93E6uQUkv3FPNl`, `delivered_at`
    2018-08-03 00:16:50, khác order record → handoff `SOURCE_CONFLICT`.
  - policy-agent: `get_policy("late_delivery")` → `ev_MOCK_nBzDjjW1qWARgTrNFIQqKNuRAfcD3eJ5`;
    `get_policy("data_sources")` → `ev_MOCK_Bjhj8ce2nMt_EoR-wQtb23xKAvfMS486` ("Carrier tracking
    (shipment) is authoritative over the order record").
- **Suy luận**: theo `data_sources`, dùng `delivered_at` của shipment (2018-08-03). So theo ngày lịch
  với dự kiến 2018-07-24, trễ 10 ngày (theo order record thì trễ 8 ngày, cùng kết luận "trễ").
  Bàn giao hãng 2018-07-31 14:36 sau hạn `shipping_limit_date` 2018-07-18 22:25 → lỗi seller.
- **Kết luận**: `late_delivery_seller`, `action_required`, confidence 0,95; hoàn phí ship 7,79 BRL
  (dòng `LATE_DELIVERY_FREIGHT_REFUND`, entity = order_id); trách nhiệm seller
  `beadbee30901a7f61d031b6b686095ad`; `data_conflicts = [{field: delivered_at, sources: [order,
  shipment], selected_source: shipment, resolution_code: CARRIER_TRACKING_AUTHORITATIVE}]`; trích
  5 ref ở trên. Verifier: `PASS`.

### 3.3 Một case bạn không chắc: `L3A_MOCK_008`

- **Lời khách**: "I was charged more than the price of order 01d5897e...".
- **Agent và tool**: order-agent `get_order` → `ev_MOCK_Gr5K_VLOWLPivS9XbII1OCbG3HQiug9T`,
  `get_order_items` → `ev_MOCK_DZXROCmD92pHTC5Mt36_LPwqJK0fea_W` (tiền hàng + phí ship = 67,21);
  payment-agent `get_payments` → `ev_MOCK_d0_C4ztK--c_M7bfS0PDQY11EJsX4vvp` (1 capture 86,27,
  `pay_efd6cc95f045e1b0`) → handoff `OVERCHARGE`; policy-agent `get_policy("payments")` →
  `ev_MOCK_-QT7hpUERJPLst9PEL_k2eo2ZoeXbzrB` ("Captured total above items price plus freight:
  refund the difference").
- **Kết luận**: `payment_mismatch`, `action_required`, confidence 0,95, hoàn 86,27 − 67,21 = 19,06
  BRL.
- **Chỗ không chắc**: `primary_issue` và số tiền suy ra thẳng từ policy nên mình khá chắc, nhưng có
  hai lựa chọn policy **không nói rõ**:
  1. `refund_lines[].entity_id`: mình chọn `payment_reference` (`pay_efd6cc95f045e1b0`) vì tiền
     thừa nằm ở lần capture đó. Policy `refund` chỉ nói `refund_line_entity: order_id` cho đơn
     huỷ hoặc hết hàng, nên đáp án có thể là `order_id`.
  2. Bên chịu trách nhiệm: mình chọn `platform` (sàn thu sai số tiền), nhưng cũng có thể là
     `payment_provider`. Tương tự, với `duplicate_charge` mình chọn `payment_provider`.

  Ở cả 9 case `payment_mismatch` mình để confidence 0,95 cho `primary_issue`, vì calibration chỉ
  chấm độ đúng của `primary_issue`. Nếu được chấm lại sẽ sửa thế nào: không đoán thêm; muốn chắc
  thì cần thêm một chính sách nói rõ entity và bên chịu trách nhiệm cho từng loại lỗi thanh toán.
  Khi có chính sách đó, chỉ cần sửa một dòng trong `_payment_branch`.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Mỗi tình huống được tiêm "sạch" (ví dụ trùng tiền luôn cùng `authorization_id` và cùng số tiền, 6 xung đột nguồn đều chỉ ở `delivered_at` và không đổi kết luận trễ/không trễ). Vì vậy bộ luật đơn giản ra đúng ~9 case cho mỗi loại; dữ liệu thật có lệch vài xu, refund một phần, nhiều xung đột cùng lúc thì các luật so khớp chính xác này sẽ phân loại sai. |
| Lời khiếu nại sinh từ mẫu câu | Chỉ có 18 mẫu câu tiếng Anh, nên bộ từ khoá (`DELIVERY_WORDS`, `PAYMENT_WORDS`) định tuyến đúng cả 100 case. Tin nhắn thật (tiếng Bồ Đào Nha, mơ hồ, nhắc nhiều đơn) sẽ làm định tuyến sai; khi đó nên dùng LLM qua `llm_gateway.py` kèm rule fallback. Code hiện chỉ xét `referenced_order_ids[0]`. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 độc lập, đều, không có độ trễ mạng thật, nên số đo bám sát công thức `p + p²` và `p³` (25 retry ở 0,05; 93 retry, 6 fallback ở 0,2). Sự cố thật thường dồn cục (cả dịch vụ sập vài phút): 3 lần thử với backoff tối đa ~1,5 s sẽ không đủ và tỉ lệ fallback sẽ cao hơn nhiều so với 6 trên 100. |
| Chấm bằng scorer so với đáp án có sẵn | Điểm đo mức khớp với đáp án của người ra đề cho các lựa chọn mà policy không quy định (entity_id của dòng hoàn tiền, `party_type`, mã hành động; xem 3.3). Điểm cao không có nghĩa là quyết định đúng với nhân viên chăm sóc khách hàng thật, và không chấm trải nghiệm của khách. |

## 5. Ghi nhận hỗ trợ

- **AI**: Claude Code (Claude Opus 5.5) hỗ trợ đọc tài liệu repo, dựng môi trường, viết script khám
  phá dữ liệu qua MCP (chạy ngoài repo, không đọc file của server), viết `workflow.py`,
  `ARCHITECTURE.md`, code bài bonus trong `advanced/` (cùng script tự động hoá trình duyệt để
  chụp ảnh demo) và nháp báo cáo này. Mình đã đọc lại và chạy kiểm tra từng phần; mọi số liệu
  lấy từ `results/runs.csv`, `day24 simulate` và `outputs/` do code của mình sinh ra.
- **Tài liệu**: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`,
  `RUBRIC.md`, `RULES.md`, JSON Schema trong `contracts/`, nội dung `get_policy` của 5 topic.
- **Người trao đổi**: không có.

## 6. Bonus (nếu làm)

Làm cả hai bài, code trong [`advanced/`](../../advanced/README.md) (có README cách chạy). Không bài
nào sửa `workflow.py`, `outputs/`, `traces/trace.jsonl` hay `results/runs.csv`; `day24 verify`
vẫn PASS 9/9 sau khi làm bonus. Test: `pytest -q advanced/tests` → 15 passed (cùng 65 test gốc:
80 passed).

### 6.1 MCP Apps: `case-review` (`advanced/case_review/`)

- **Server** `case-review` dùng `MCPServer` + `mcp.server.apps.Apps`:
  - `review_case(case_id)` gắn `_meta.ui.resourceUri = ui://case-review/review.html`;
  - `flag_case(case_id, reason_code)` có `_meta.ui.visibility = ["app"]`, ghi
    `review/flags.jsonl`;
  - `list_cases()`, `list_flagged()` cho model.

  Server chỉ đọc `outputs/` và `traces/trace.jsonl`, không gọi Evidence Gateway.
- **Tiêu chí, đối chiếu với test in-process** (`async with Client(build_server(root))`, file
  `advanced/tests/test_case_review.py`, 10 test):

  | Tiêu chí | Kết quả |
  |---|---|
  | `list_tools` có `resourceUri` và `visibility=["app"]` | pass |
  | `read_resource` trả MIME `text/html;profile=mcp-app` | pass |
  | Phát hiện ref không có `tool_result_consumed` | pass: ref mồ côi hiện `unlinked`, có trong `unlinked_refs` |
  | Từ chối 5 dạng `case_id` xấu (`../secrets`, `..\secrets`...) | pass |
  | `flag_case` 2 lần cùng cặp chỉ tạo 1 dòng, `outputs/` không đổi byte nào | pass |
  | Có `content` text cho host không hỗ trợ Apps | pass |
- **Demo**: mình không dùng `examples/basic-host` (cần Node và clone repo ext-apps) mà viết một host
  tối giản `dev_host.py` + `host.html`. Host này làm đúng vai host của spec: iframe
  `sandbox="allow-scripts"`, trả lời `ui/initialize`, gửi `tool-input`/`tool-result`, chuyển
  `tools/call` của view về server, đổi chiều cao theo `size-changed`. Đã duyệt 3 case trên output
  thật của lần chạy `final` (063, 007, 008) và bấm "Flag case" **trong iframe** cho `L3A_MOCK_008`
  (case mình không chắc ở mục 3.3). `review/flags.jsonl` có đúng 1 dòng
  `{"case_id": "L3A_MOCK_008", "reason_code": "NEEDS_HUMAN_REVIEW"}`.

  ![review L3A_MOCK_063](../../advanced/screenshots/mcp-apps-1-review-063.png)
  ![review L3A_MOCK_007](../../advanced/screenshots/mcp-apps-2-review-007.png)
  ![flag L3A_MOCK_008](../../advanced/screenshots/mcp-apps-3-flag-008.png)

- **Thảo luận**:
  1. *Vì sao tách server duyệt khỏi Evidence Gateway?* Quyền khác nhau: Evidence Gateway cấp
     evidence và ghi audit theo key của agent; server duyệt chỉ đọc kết quả và ghi cờ của người
     vận hành. Gộp lại thì UI có đường gọi tool cấp evidence (sinh `ev_...` mới vào audit) và lỗi
     của UI có thể ảnh hưởng nguồn dữ liệu của agent.
  2. *Khi nào cần người duyệt trước khi hoàn tiền?* Với output hiện tại, mình sẽ bắt duyệt khi có
     một trong các điều kiện sau:
     - `confidence < 0.9`;
     - có `data_conflicts` (6 case);
     - tiền hoàn lớn (ví dụ trên 500 BRL: `L3A_MOCK_010` 1528,99, `047` 517,64, `083` 516,10);
     - có ref `unlinked`.

     Các case `no_action` không cần duyệt vì không chi tiền.
  3. *Dữ liệu nào không được đi qua `postMessage`?* `MCP_API_KEY` và mọi token, nội dung `.env`,
     prompt hay chain-of-thought, dữ liệu evidence thô của khách (địa chỉ, `customer_id` đầy đủ).
     View chỉ nhận `structuredContent` đã rút gọn của `review_case`.

### 6.2 AG-UI: timeline điều tra + chat (`advanced/agui_app/`)

- **Kiến trúc**: không sửa `solve_case`. `ObservingSource` bọc MCP source **bên dưới**
  `ResilientGateway`, nên mỗi lần thử thành một bộ `TOOL_CALL_START/ARGS/END/RESULT` và retry hiện
  lên UI. `ObservingTrace` bọc `TraceWriter`: `task_assigned`/`handoff` thành
  `STEP_STARTED`/`STEP_FINISHED`, mọi trace event thành `STATE_DELTA add /timeline/-`. Output cuối
  thành `STATE_DELTA replace /output` kèm một tin nhắn tóm tắt. Chat trả lời bằng luật, chỉ từ
  output đã lưu theo `threadId` (không dùng LLM). Trace demo ghi `traces/agui-trace.jsonl`.
- **Test** (`advanced/tests/test_agui.py`, 5 test, parse lại đúng định dạng SSE như trình duyệt):
  - thứ tự event: `RUN_STARTED` đầu, đúng một event kết thúc ở cuối, text message và step khớp
    nhau, mỗi `toolCallId` có đủ 4 event;
  - một lỗi 503 tiêm vào `get_payments` hiện thành 1 `TOOL_CALL_RESULT` có `error`, và source bị
    gọi 2 lần;
  - áp `STATE_SNAPSHOT` + mọi `STATE_DELTA` cho `status="done"`, đúng `output.case_id`, timeline
    đủ 5 loại event bắt buộc;
  - câu hỏi tiếp trong cùng thread được trả lời từ output ("12.0 BRL", "platform"), không gọi MCP
    thêm; thread khác thì báo chưa có kết quả;
  - solver ném `NotImplementedError`, gateway không kết nối được, hay `case_id` lạ đều kết thúc
    bằng `RUN_ERROR` (có `wait_for` 10 s để bắt stream bị treo).
- **Demo** với `day24 mock-server --fault-rate 0.05`: điều tra `L3A_MOCK_063` hết 6 lần thử tool
  cho 5 request (1 lần retry). Lần `get_policy("late_delivery")` đầu bị
  `503 service unavailable` (dòng đỏ), lần sau thành công, case vẫn ra `late_delivery_seller`,
  7,79 BRL như lần chạy `final`. Chat trả lời đúng tiền hoàn, bên chịu trách nhiệm và 5 evidence ref.
  Lúc demo mình phát hiện một lỗi trong chat: từ khoá `ref` khớp với chữ "refunded", nên câu hỏi
  tiền hoàn trả kèm danh sách evidence. Đã sửa và thêm assert vào test.

  ![AG-UI timeline với retry](../../advanced/screenshots/agui-1-timeline-retry.png)
  ![AG-UI chat](../../advanced/screenshots/agui-2-chat.png)

- **Thảo luận**:
  1. *Vì sao `TOOL_CALL_RESULT` chỉ mang tóm tắt?* Frontend là vùng kém tin cậy nhất: evidence thô
     chứa dữ liệu khách hàng và luật nghiệp vụ. Người xem timeline chỉ cần biết agent đã nhận ref
     nào, miền nào, có `found` hay không. Payload nhỏ cũng giữ stream nhẹ.
  2. *`STATE_SNAPSHOT` hay `STATE_DELTA`?* Gửi snapshot khi bắt đầu run, khi client kết nối lại hoặc
     lệch trạng thái (một delta áp lỗi), hoặc khi số delta tích luỹ đã lớn hơn kích thước state.
     Trong lúc chạy thì gửi delta.
  3. *Người dùng đóng tab giữa chừng?* Generator SSE bị đóng; khối `finally` trong `investigate`
     huỷ task `solve_case` để không gọi MCP thêm. Lời gọi đã gửi vẫn nằm trong audit. Nếu cần chạy
     tiếp thì nên tách thành job nền có `runId` để client kết nối lại và nhận snapshot.
