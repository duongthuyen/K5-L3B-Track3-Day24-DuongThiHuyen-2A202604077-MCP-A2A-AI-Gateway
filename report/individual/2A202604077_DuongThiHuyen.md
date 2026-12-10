# Báo cáo Day 24 · Track 3 · Dương Thị Huyền · 2A202604077

Fork: https://github.com/duongthuyen/K5-L3B-Track3-Day24-DuongThiHuyen-2A202604077-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: (xem lịch sử git, commit "Du doan thi nghiem")

Cơ sở: lần chạy `dev` (fault 0) có `requests=370` (trung bình 3,7 lời gọi/case), `cache_hits=0`.
`ResilientGateway` thử mỗi request tối đa 3 lần (`RetryPolicy.max_attempts=3`). Nếu lỗi 503 độc
lập với xác suất p ở mỗi lần gọi server:

- số retry kỳ vọng ≈ `requests · (p + p²)` (retry sau lần 1 hỏng, và sau lần 2 hỏng);
- một request thành fallback khi cả 3 lần đều hỏng, xác suất p³; một case fallback ngay khi một
  request của nó hết retry (`gateway.call` raise `GatewayError`), nên số case fallback ≈ `requests · p³`.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm: mỗi request gọi server đúng 1 lần, `server_calls = requests = 370` |
| `fault=0.05` | ≈ 19 (khoảng 10–30) | 0 | 370·(0,05 + 0,0025) ≈ 19 retry; P(hỏng 3 lần) = 0,05³ = 1,25·10⁻⁴, kỳ vọng 0,05 request hỏng hết, nên gần như chắc 0 fallback |
| `fault=0.2` | ≈ 89 (khoảng 70–110) | ≈ 3 (khoảng 0–6) | 370·(0,2 + 0,04) ≈ 89 retry; 0,2³ = 0,008, kỳ vọng 370·0,008 ≈ 3 request hết retry, mỗi request đó làm cả case rơi về `insufficient_evidence` |

Dự đoán phụ: `server_calls = requests + retries` ở mọi điều kiện (mỗi retry là một lời gọi server
thêm). `requests` ở `fault=0.2` hơi thấp hơn 370 vì case fallback dừng giữa chừng, các agent sau
không gọi tool nữa.

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

<điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền>

## 3. Phân tích 3 case

<điền>

## 4. Giới hạn

<điền>

## 5. Ghi nhận hỗ trợ

<điền>
