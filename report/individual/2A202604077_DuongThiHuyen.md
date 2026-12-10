# Báo cáo Day 24 · Track 3 · Dương Thị Huyền · 2A202604077

Fork: https://github.com/duongthuyen/K5-L3B-Track3-Day24-DuongThiHuyen-2A202604077-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `2b02dcf` ("Du doan thi nghiem", 2026-12-10, trước lần chạy `fault=0` lúc
14:57:02Z trong `results/runs.csv`)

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

- `fault=0`: đúng hoàn toàn (0 retry, 0 fallback, `server_calls = requests = 370`).
- `fault=0.05`: đo được 23 retry so với dự đoán ≈ 19, 0 fallback, đúng như dự đoán. Chênh +4 retry
  (+21 %) nằm trong khoảng 10–30 đã nêu. Đây là dao động ngẫu nhiên: số lần hỏng là biến nhị thức
  với độ lệch chuẩn ≈ √(370·0,05·0,95) ≈ 4,2, nên +4 chỉ là khoảng 1σ.
- `fault=0.2`: đo được 81 retry so với dự đoán ≈ 89 (−9 %, trong khoảng 70–110), và 4 case fallback
  so với dự đoán ≈ 3 (trong khoảng 0–6). Dự đoán phụ đúng: `requests` giảm từ 370 xuống 364, vì
  4 case dừng ở lời gọi hỏng và không gọi 6 tool còn lại. Retry thấp hơn kỳ vọng một phần vì
  chính cơ chế này: chỉ 364 request được gửi (364·0,24 ≈ 87), và mỗi request hỏng hết 3 lần chỉ
  đóng góp 2 retry.
- Không có dự đoán nào sai về cơ chế. Mô hình p, p², p³ mô tả đúng hành vi của `RetryPolicy`.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `2039593dc5a9` | 370 | 370 | 0 | 0 | 0 |
| `fault=0.05` | `2039593dc5a9` | 370 | 393 | 23 | 0 | 0 |
| `fault=0.2` | `2039593dc5a9` | 364 | 445 | 81 | 4 | 4 |

Cả 3 lần chạy dùng cùng `workflow.py` (`workflow_sha` giống nhau), 100 case, server local. Ngoài
ra `runs.csv` còn lần `dev` (trước khi commit dự đoán) và lần `final` (fault 0 sau thí nghiệm:
370 / 370 / 0 / 0 / 0), là lần được chấm.

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở `fault=0.05`, retry che hết lỗi: 23 lời gọi lỗi
  503 đều được retry thành công, `failures=0`, `fallback_cases=0`, cả 100 case có kết luận từ
  evidence. Ở `fault=0.2`, retry che được 81 lần lỗi nhưng 4 request hỏng cả 3 lần
  (`failures=4`), nên bắt đầu có fallback (4 trên 100 case, 4 %). Ngưỡng này khớp với p³: ở 0,05
  chỉ có 0,0125 % request hỏng hết, ở 0,2 là 0,8 % (gấp 64 lần), tức ≈ 3 trên 370 request.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** `requests` đếm
  lời gọi logic của agent; `server_calls` đếm mọi lần thực sự gửi tới server, tính cả các lần
  retry. Vì không có cache hit (`cache_hits=0` ở cả 3 điều kiện), `server_calls = requests +
  retries` đúng ở cả 3 dòng: `fault=0`: 370 = 370 + 0; `fault=0.05`: 393 = 370 + 23 (+6,2 %);
  `fault=0.2`: 445 = 364 + 81 (+22,3 %).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** Có 4 case:
  `L3A_MOCK_004` (`get_refunds` hỏng 3 lần), `L3A_MOCK_029` (`get_policy` hỏng), `L3A_MOCK_055` và
  `L3A_MOCK_099` (`get_order` hỏng). Ở `fault=0`, kết luận của chúng lần lượt là `refund_pending`,
  `payment_mismatch` (hoàn 13,05 BRL), `valid_split_payment`, `refund_failed` (hoàn 119,30 BRL).
  Ở `fault=0.2`, cả 4 thành `insufficient_evidence` / `needs_investigation`, confidence 0,2, không
  có tiền hoàn và không trích ref (`fallback.py`). Hệ không đoán, nhưng 2 khách đáng được hoàn tổng
  132,35 BRL bị chuyển sang người xử lý thủ công, và cả 4 case sẽ bị điểm thấp nếu được chấm theo
  lần chạy này. Vì vậy lần chạy chấm điểm là `final` ở fault 0.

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

Trên 11 kịch bản: naive crash 8 kịch bản, resilient crash 0 (OK 7, FALLBACK an toàn 4).

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- **`server_503_twice`** (crash): `get_order` trả 503 hai lần liên tiếp. Naive gọi 1 lần, nhận
  `RuntimeError` và cả case crash. Resilient gọi 4 lần (2 retry): `classify()` thấy chuỗi
  "503"/"unavailable"/"try again" thuộc `TRANSIENT_MARKERS`, trả `ErrorKind.TRANSIENT`;
  `_call_with_retry` chờ `RetryPolicy.delay()` (0,5 s · 2^(n−1), jitter ±25 %) rồi gọi lại, lần
  thứ 3 thành công. Nếu vẫn lỗi sau `max_attempts=3` thì raise `GatewayError` và CLI ghi
  `insufficient_evidence` thay vì crash (kịch bản `full_outage`). Đây cũng là con đường của 4 case
  fallback ở `fault=0.2`.
- **`duplicate_calls`** (gọi trùng): naive gửi 5 lời gọi tới server, resilient chỉ 2, khử trùng 3.
  `idempotency_key(case_id, tool, args)` băm SHA-256 lời gọi logic; kết quả thành công được lưu
  trong `_results` (cache hit), lời gọi trùng đang bay cùng lúc dùng chung một future trong
  `_inflight` (inflight join). Server cấp ref mới cho mỗi lời gọi, nên nếu không khử trùng thì
  audit sẽ có nhiều ref cho cùng một dữ liệu.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.
Ref là của lần chạy `final`.

### 3.1 Một case `insufficient_evidence`

**`L3A_MOCK_007`**: "I paid for order 17730abf… and never heard back. What happened?"

- Coordinator không thấy intent rõ, nên giao `LOOKUP_ORDER_ITEMS` cho order-agent.
- Order-agent gọi `get_order`, nhận `ev_MOCK_tZ4O3Xtm4VBP2zYMZ4FvMipxaUPc0xqW` với
  `data.found=false` (warning "entity not found in source system"), rồi handoff `ORDER_NOT_FOUND`.
- Coordinator dừng tại đây, không gọi payment/shipment với một đơn không tồn tại. Kết luận:
  `insufficient_evidence`, `needs_investigation`, confidence 0,3, refund 0, cause
  `ORDER_NOT_FOUND`, hành động `REQUEST_ORDER_DETAILS_FROM_CUSTOMER` + `ESCALATE_TO_MANUAL_REVIEW`.
  Trích đúng 1 ref, là bằng chứng của sự vắng mặt. Verifier: `PASS`.
- **Vì sao không phải `unsupported_claim`?** `unsupported_claim` cần evidence *có dữ liệu* nói
  ngược lời khách, ví dụ đơn đã giao đúng hạn. Ở đây không có dữ liệu nào về đơn: không biết khách
  có trả tiền hay không, nên không thể bác bỏ hay xác nhận lời khách. 9 case
  (`007, 019, 027, 028, 031, 036, 042, 061, 079`) đi nhánh này.

### 3.2 Một case có `data_conflicts`

**`L3A_MOCK_022`**: "Order e6b23db7… arrived 11 days late. I want compensation."

- Order-agent: `get_order` (`ev_MOCK_2WW6aHw2MYRlQyzTwDK137KTwcbJ_qD6`) cho
  `order_delivered_customer_date = 2017-05-17 09:30:02`, `order_estimated_delivery_date =
  2017-05-12`. Kế đến `get_order_items` (`ev_MOCK_hGDFItXlZa17kZiKCEmnuMjwistmgK_3`) cho 2 item,
  2 seller, `shipping_limit_date` muộn nhất là `2017-04-26 21:01:54`, tổng freight 32,65.
- Shipment-agent: `get_shipment` (`ev_MOCK_pYKUGS8Ae7NCEE5q-2-bQBI8OrbbslGi`) cho
  `delivered_at = 2017-05-18 18:30:02` (lệch với order record) và `handed_to_carrier_at =
  2017-05-04 11:36:47`. Handoff `DELIVERY_DATE_CONFLICT`.
- Policy-agent: `get_policy("late_delivery")` (`ev_MOCK_Xr5NWtu7qD8-F1ueXIr9k7iCkS3ES9Y6`) và, vì
  có xung đột, `get_policy("data_sources")` (`ev_MOCK_J5UFA6hlGq_vmOSFh_Q9stbyiJP6g37H`): "Carrier
  tracking (shipment) is authoritative over the order record."
- Kết luận: `data_conflicts = [{field: delivered_at, sources: [order.order_delivered_customer_date,
  shipment.delivered_at], selected_source: shipment.delivered_at, resolution_code:
  CARRIER_TRACKING_AUTHORITATIVE}]`. Giao ngày 18/05 so với hẹn 12/05 (so theo ngày lịch) là trễ
  6 ngày. Seller bàn giao 04/05 11:36, sau hạn 26/04 21:01, nên là `late_delivery_seller`; bên
  chịu trách nhiệm là cả 2 `seller_id`; hoàn tổng freight 32,65 BRL theo `order_id`; confidence 0,85
  (thấp hơn 0,92 vì kết luận phụ thuộc vào việc chọn nguồn).
- Lời khách nói "11 days late"; evidence cho thấy trễ 6 ngày (shipment) hoặc 5 ngày (order). Số
  ngày khách nói không được dùng: chính sách hoàn freight không phụ thuộc số ngày trễ. Ở 6 case có
  xung đột (`021, 022, 046, 063, 092, 094`), chọn nguồn nào cũng ra cùng kết luận trễ, nên xung đột
  chỉ làm thay đổi confidence và `data_conflicts`, không làm đổi `primary_issue`.

### 3.3 Một case bạn làm sai hoặc không chắc

**`L3A_MOCK_008`**: "I was charged more than the price of order 01d5897e…"

- Order-agent: `get_order` (`ev_MOCK_p1hhro4zGvHLGbwBgJrD7SzUNziUAbiF`) và `get_order_items`
  (`ev_MOCK_Ll9Rse0YoQfY7oEPecNhqAWxqXakYZZ5`) cho Σ(price + freight) = 67,21. Payment-agent:
  `get_payments` (`ev_MOCK__JqaNvu2ybgtq5Mk0VNOozuSPDVmqRPp`) cho 1 capture 86,27 (không trùng
  authorization), handoff `OVERCHARGE`. Policy-agent: `get_policy("payments")`
  (`ev_MOCK_cRRXL_pP4rT5NJe1yCTOAmb5PoOuY-oE`): "Captured total above items price plus freight:
  refund the difference."
- Kết luận: `payment_mismatch`, `action_required`, hoàn 86,27 − 67,21 = 19,06 BRL, confidence 0,92.
- **Chỗ không chắc**: chính sách nói rõ số tiền, nhưng **không** nói bên chịu trách nhiệm và
  `entity_id` của dòng hoàn tiền. Mình chọn `platform` (sàn tính tổng tiền thu) và
  `payment_reference` của capture duy nhất (`pay_efd6cc95f045e1b0`). Có thể đáp án mong đợi là
  `payment_provider`, hoặc `entity_id = order_id` như ở chính sách `refund`
  (`refund_line_entity: order_id`). Cùng loại không chắc này có ở `refund_pending`: mình chọn
  `no_action` kèm hành động thông báo ngày hoàn, chọn `platform`, và cho rằng
  `INFORM_CUSTOMER_REFUND_EXPECTED_DATE` không làm hỏng quy tắc "`no_action` thì không có tiền hoàn".
- **Sẽ sửa thế nào**: nếu được phép, hỏi chính sách (`get_policy`) có trường `responsibility` cho
  `payments`, giống `late_delivery`. Nếu không có thì để `party_type: unknown` thay vì đoán, và hạ
  confidence của phần trách nhiệm. Mình cũng giữ confidence 0,92 cho `primary_issue` vì phân loại
  đến thẳng từ so sánh số tiền; sai chỗ trách nhiệm chỉ ảnh hưởng `semantic`, không ảnh hưởng
  `calibration`.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Mọi tình huống tiêm thêm đều "sạch": trùng tiền luôn cùng `authorization_id` và cùng số tiền, refund chỉ `pending`/`failed`, xung đột chỉ ở `delivered_at`. Luật khớp đúng ở 100/100 case (mỗi loại 9–10 case, verifier không hạ cấp case nào), nhưng điều đó không chứng minh luật đúng với dữ liệu thật, nơi có hoàn một phần, chargeback, capture lệch vài xu do làm tròn, hay nhiều refund chồng nhau |
| Lời khiếu nại sinh từ mẫu câu | Bộ regex `INTENT_PATTERNS` định tuyến đúng vì chỉ có ~20 mẫu câu tiếng Anh. Với tin nhắn thật (tiếng Bồ Đào Nha, viết sai, nhiều vấn đề trong một tin), regex sẽ định tuyến sai; hệ giảm rủi ro bằng cách định tuyến theo `order_status` trước, nhưng một khiếu nại trễ hàng bị hiểu nhầm thành khiếu nại thanh toán vẫn sẽ ra `unsupported_claim` sai |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 độc lập, đều theo từng lời gọi, không có độ trễ mạng thật, nên mô hình p³ dự đoán đúng (4 fallback ở 0,2). Lỗi thật thường đến thành đợt (outage vài phút): khi đó 3 lần retry trong ~1,5 s sẽ cùng hỏng và số fallback lớn hơn nhiều so với p³; kết quả "0 fallback ở 5 %" không áp được cho hệ thật |
| Chấm bằng scorer so với đáp án có sẵn | Những lựa chọn mà policy không quy định (bên chịu trách nhiệm cho `payment_mismatch`/`canceled_order_paid`, mã `cause_code`, mã hành động) chỉ đúng nếu trùng quy ước của đáp án; điểm `semantic` đo mức trùng quy ước đó, không đo việc khách hàng thật được xử lý thoả đáng. Confidence 0,92 / 0,85 / 0,3 là mức mình tự đặt, không được hiệu chỉnh trên dữ liệu thật |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

- **Claude Code (Anthropic, model Claude Opus 5.5)**: hỗ trợ đọc đề, cài môi trường, tải dữ liệu,
  viết bản đầu của `src/student_agent/workflow.py` (coordinator, 5 specialist, verifier), chạy
  thí nghiệm, soạn `ARCHITECTURE.md` và bản nháp báo cáo này. Mình đã đọc lại code, chạy lại và đối
  chiếu số liệu với `results/runs.csv` và `outputs/`.
- **Tài liệu**: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`,
  `RUBRIC.md`, `RULES.md`, `SUBMISSION.md`, `contracts/schemas/l3a-output-v2.schema.json`, mã nguồn
  `src/student_agent/resilience.py`, `fallback.py`, `cli.py`.
- **Người**: không trao đổi với bạn học về phần code và số đo.

## 6. Bonus (nếu làm)

Không làm bonus.
