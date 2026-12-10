# Architecture Record · Day 24 · Track 3

Code: [src/student_agent/workflow.py](src/student_agent/workflow.py). Không dùng LLM: lời khách
được đọc bằng regex (`INTENT_PATTERNS`), mọi kết luận đến từ evidence MCP theo luật trong
`get_policy`.

## 1. System overview

```text
inputs/<case_id>.json
   │  (CLI ghi case_received)
   ▼
Coordinator (solve_case) ── detect_intents(customer_message) → chỉ để ĐỊNH TUYẾN
   │
   ├─ task_assigned → order-agent      get_order (+ get_order_items khi cần so tiền/ngày)
   │                    └─ ORDER_NOT_FOUND → insufficient_evidence (trích ref found=false) ─┐
   │                                                                                        │
   ├─ định tuyến theo order_status (evidence) trước, rồi theo intent:                       │
   │    canceled/unavailable → refund-agent (get_refunds)                                   │
   │        refund pending/failed → policy-agent(refund_sla)                                │
   │        không có refund       → payment-agent(get_payments) → policy-agent(refund)      │
   │    intent payment  → payment-agent → policy-agent(payments)                            │
   │    intent delivery → shipment-agent(get_shipment) → policy-agent(late_delivery)        │
   │                        + policy-agent(data_sources) khi order/shipment lệch ngày giao  │
   │    không rõ intent → payment-agent, nếu tiền ổn thì shipment-agent                     │
   ▼                                                                                        │
Bản nháp output ──────────────────────────────────────────────────────────────────────────┤
   ▼                                                                                        ▼
Verifier (không gọi tool) → PASS hoặc DOWNGRADED_<lý do> → verification_completed
   ▼
outputs/<case_id>.json + traces/trace.jsonl (CLI ghi case_finalized)

Mọi lời gọi tool: agent → CaseContext.fetch → ResilientGateway (idempotency, retry, timeout)
→ MCP server. Hết retry: GatewayError → CLI fallback insufficient_evidence.
```

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (case_id, referenced_order_ids, customer_message, received_at) | Phát hiện intent, giao việc (`task_assigned`), chọn nhánh theo `order_status` + intent, áp luật policy để ghép output. **Không gọi tool.** | Bản nháp output cho verifier |
| Order/item | `order_id` | `get_order`, `get_order_items`: đơn có tồn tại không, trạng thái, item, seller, tổng `price + freight_value`, tổng freight, `shipping_limit_date` muộn nhất | `handoff` `ORDER_FOUND` / `ORDER_NOT_FOUND` |
| Payment | `order_id`, tổng tiền hàng (nếu có) | `get_payments`: lọc capture `captured`, tổng đã trả, phát hiện trùng (cùng `authorization_id` + cùng số tiền), thu thừa, trả nhiều phần | `DUPLICATE_CAPTURE` / `OVERCHARGE` / `SPLIT_PAYMENT_MATCHES_TOTAL` / `PAYMENT_MATCHES_TOTAL` / `NO_CAPTURE` |
| Shipment | order record | `get_shipment`: ngày giao của hãng, ngày bàn giao, phát hiện lệch `order.order_delivered_customer_date` ≠ `shipment.delivered_at` | `DELIVERED` / `DELIVERY_DATE_CONFLICT` / `SHIPMENT_NOT_FOUND` / `NOT_DELIVERED` |
| Refund | `order_id` | `get_refunds`: refund mới nhất, trạng thái, `expected_by`, `failure_reason` | `REFUND_PENDING` / `REFUND_FAILED` / `NO_REFUND` |
| Policy | `topic` | `get_policy(topic)` với topic đúng loại vấn đề (`refund`, `refund_sla`, `payments`, `late_delivery`, `data_sources`); ghi `policy_decided` | `POLICY_<TOPIC>` |
| Verifier | Bản nháp output + tập ref nhận/đã consume trong case | Kiểm invariant (mục 6). **Không gọi tool**, không thêm tiền/evidence | `verification_completed` `PASS` / `DOWNGRADED_<lý do>` |

Quyền gọi tool được ép trong code bằng `AGENT_TOOLS`; `CaseContext.fetch` raise `PermissionError`
nếu agent gọi tool ngoài miền của mình. `get_seller`, `get_customer`, `get_product` không agent
nào được cấp vì không luật nghiệp vụ nào cần chúng (tránh evidence thừa làm giảm precision).

## 3. Giao tiếp giữa các agent

- **Envelope**: `CaseContext` gói `case`, `gateway`, `trace` của đúng một case. Mỗi specialist
  nhận tham số tối thiểu (`order_id`, tổng tiền hàng, order record) và trả `Finding(agent, code,
  evidence[], facts{})`. `code` là decision code quan sát được; `facts` là số liệu trích từ evidence.
- **Correlation**: mọi lời gọi tool và mọi trace event mang `case_id` của case; `order_id` chỉ lấy
  từ `referenced_order_ids` (không lấy từ lời khách), nên không có lời gọi ngoài phạm vi case.
- **Điều kiện handoff**: specialist ghi `tool_result_consumed` cho từng evidence nó dùng, rồi
  `handoff` về coordinator với `decision_code`. Coordinator chỉ giao việc tiếp khi handoff trước đó
  cho thấy cần (ví dụ chỉ hỏi `data_sources` khi shipment-agent trả `DELIVERY_DATE_CONFLICT`;
  không hỏi payment khi đơn không tồn tại).
- **Timeout / vòng lặp**: luồng là DAG cố định, mỗi agent được giao tối đa một lần cho mỗi
  (case, tham số); không có vòng lặp hay agent gọi agent. Timeout mỗi lời gọi do
  `RetryPolicy.call_timeout = 60 s` lo.
- Trace chỉ chứa event và decision code; không ghi lời khách, prompt hay suy luận.

## 4. Evidence lifecycle

1. `CaseContext.fetch` gọi `gateway.call(tool, case_id=cid, ...)`. MCP client đã kiểm envelope
   `day24-mcp-evidence-v1` (sai contract → `ErrorKind.INVALID_RESPONSE`).
2. Ref được ghi vào `ctx.received_refs`; agent đọc `data` (kể cả `found=false`).
3. Agent nào dùng evidence để suy luận thì emit `tool_result_consumed` với `tool_name` và
   `evidence_refs=[ref]`, ref vào `ctx.consumed_refs`.
4. Coordinator chỉ trích (`_cite`) evidence hỗ trợ kết luận: ví dụ `duplicate_charge` không trích
   `get_order_items`; `canceled_order_paid` không trích item; `insufficient_evidence` chỉ trích ref
   `found=false` của `get_order`.
5. Không có ref nào được tạo, sửa hay giữ lại qua case: CLI gọi `gateway.forget_case(case_id)` sau
   mỗi case, và verifier loại mọi ref không thuộc `received_refs` của case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `try_call` để agent hạ cấp kết luận, hoặc fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Rule fallback bắt buộc | Không trace prompt; ghi `provider` vào attributes nếu cần |
| Source conflict (`order.order_delivered_customer_date` ≠ `shipment.delivered_at`) | Không (dữ liệu, không phải lỗi tạm) | Policy-agent lấy `get_policy("data_sources")` → tin carrier tracking (shipment); ghi `data_conflicts` (`field=delivered_at`, `selected_source=shipment.delivered_at`, `resolution_code=CARRIER_TRACKING_AUTHORITATIVE`); confidence 0,85 thay vì 0,92 | `handoff` `DELIVERY_DATE_CONFLICT`, `policy_decided` `POLICY_DATA_SOURCES` |
| Invalid specialist result (tổng refund lệch, ref lạ, seller không có trong entities, `no_action` có tiền hoàn...) | Không | Verifier hạ cấp: `needs_investigation`, confidence 0,25, refund 0, `ESCALATE_TO_MANUAL_REVIEW`, chỉ giữ ref đã nhận và đã consume | `verification_completed` `DOWNGRADED_<lý do>` |
| Không có rule cho trạng thái thanh toán (trả thiếu, không có capture) | Không | `insufficient_evidence`, `needs_investigation`, confidence 0,3 | `handoff` `CAPTURED` / `NO_CAPTURE` |
| Không có shipment / chưa giao | Không | `insufficient_evidence`, mở điều tra hãng vận chuyển | `handoff` `SHIPMENT_NOT_FOUND` / `NOT_DELIVERED` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

Retry có giới hạn (3 lần) và idempotent theo `(case_id, tool, args)`. Missing evidence không bao
giờ thành dữ liệu phỏng đoán: `found=false` dẫn tới `insufficient_evidence`.

## 6. Verification invariants

Verifier (`verifier()` trong `workflow.py`) kiểm trước khi chốt; một mục hỏng là hạ cấp:

1. **Money totals**: `sum(refund_lines.amount_brl) == recommended_refund_brl` (±0,01).
2. **Status/refund/action**: `no_action` ⇒ refund = 0; `action_required` ⇒ có ít nhất một
   `resolution_action`.
3. **Confidence bounds**: confidence ∈ [0, 1]; `insufficient_evidence` ⇒ confidence ≤ 0,5 và
   refund = 0.
4. **Evidence ownership**: mọi ref trong output nằm trong `received_refs` của chính case này.
5. **Claim linkage**: mọi ref trong output đã có `tool_result_consumed` (`consumed_refs`);
   output phải có ít nhất một ref.
6. **Entity scope**: `order_ids` ⊆ `referenced_order_ids` của case.
7. **Responsibility consistency**: bên chịu trách nhiệm `seller` thì `party_id` phải nằm trong
   `affected_entities.seller_ids`.
8. **Schema**: CLI validate thêm output với `l3a-output-v2.schema.json` trước khi ghi.

Luật nghiệp vụ coordinator áp (theo nội dung `get_policy`):

| Điều kiện evidence | `primary_issue` | Tiền hoàn / entity | Bên chịu trách nhiệm |
| --- | --- | --- | --- |
| `get_order.found=false` | `insufficient_evidence` | 0 | unknown |
| Đơn canceled/unavailable, có refund `failed` | `refund_failed` | `refund.amount` / `refund_id` | payment_provider |
| Đơn canceled/unavailable, refund `pending`, `received_at ≤ expected_by` | `refund_pending` (`no_action`) | 0 | platform |
| Đơn canceled, không refund, có capture | `canceled_order_paid` | tổng capture / `order_id` | platform |
| Đơn unavailable, không refund, có capture | `unavailable_order_paid` | tổng capture / `order_id` | platform |
| ≥2 capture cùng `authorization_id` và số tiền | `duplicate_charge` | số tiền capture trùng / `payment_reference` của bản trùng | payment_provider |
| Tổng capture > Σ(price + freight) | `payment_mismatch` | phần chênh / `payment_reference` (1 capture) | platform |
| ≥2 capture, tổng = Σ(price + freight) | `valid_split_payment` (`no_action`) | 0 | — |
| Ngày (lịch) giao theo shipment > ngày `order_estimated_delivery_date`, `handed_to_carrier_at` > `shipping_limit_date` muộn nhất (so cả giờ) | `late_delivery_seller` | Σ freight / `order_id` | seller (từng `seller_id`) |
| Như trên nhưng bàn giao đúng hạn | `late_delivery_logistics` | Σ freight / `order_id` | logistics_provider (`carrier_id`) |
| Khách nói trễ / chưa nhận / thu sai nhưng evidence nói ngược | `unsupported_claim` (`no_action`) | 0 | — |

## 7. Reproducibility

- Python 3.12 (venv `.venv`), `pip install -e ".[dev]"` theo `pyproject.toml` (mcp 2.x, httpx2,
  jsonschema 4.x). Không dùng LLM (`LLM_PROVIDER` để trống), nên kết quả tất định với cùng dữ liệu.
- Không random trong `workflow.py`; jitter của retry chỉ ảnh hưởng thời gian, không ảnh hưởng kết
  luận. Lỗi tiêm do `--fault-rate` của server là ngẫu nhiên (không seed) nên `retries` thay đổi
  giữa các lần chạy.
- Concurrency: CLI chạy tuần tự 100 case, mỗi case tuần tự từng agent (1 lời gọi MCP đang bay tại
  một thời điểm). ~3,7 lời gọi/case, 370 lời gọi cho 100 case; chạy ~10 s với fault 0.
- Lệnh: `day24 mock-server` (terminal riêng) → `day24 run --note "final"` → `day24 validate` →
  `day24 package` → `day24 verify --mssv 2A202604077`.
- Dữ liệu: `day26-cases-v2.zip` (SHA-256 kiểm trong script) + Olist Kaggle; `build-world` kiểm mã
  băm `world.json`. `MCP_API_KEY` nằm trong `.env` (không commit).
