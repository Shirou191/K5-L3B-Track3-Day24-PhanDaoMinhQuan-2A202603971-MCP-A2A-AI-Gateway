# Báo cáo Day 24 · Track 3 · Phan Dao Minh Quan · 2A202603971

Fork: https://github.com/Shirou191/K5-L3B-Track3-Day24-PhanDaoMinhQuan-2A202603971-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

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

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
