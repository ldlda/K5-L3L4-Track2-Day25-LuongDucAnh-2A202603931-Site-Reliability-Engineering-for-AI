# Báo cáo Day 25: SRE cho dịch vụ LLM

Họ tên: Lương Đức Anh · MSSV: 2A202603931 · Máy đo (CPU, số lõi, OS, Python): Linux aarch64, 4 lõi, Python 3.12.16

Mọi số liệu dẫn kèm đường dẫn tệp trong `results/`.

## Phần A: SLI, SLO và baseline

**A1.** SLI đã chọn và lý do tách TTFT/TPOT:
- **Availability SLI:** tỉ lệ request trả `200` trên tổng request (`results/baseline.json`: `success_rate = 1.0`).
- **Latency SLI:** tách riêng **TTFT** (`ttft_ms`, p95 ≤ 800 ms) và **TPOT** (`tpot_ms`, tốc độ sinh mỗi token). Không gộp chung thành một con số "latency" vì với streaming, người dùng cảm nhận độ phản hồi ban đầu qua TTFT (phụ thuộc hàng đợi + prefill), còn TPOT phụ thuộc tốc độ decode của model và độ dài output (`output_tokens`).

**A2.** p95 TTFT tự tính và so với `results/baseline.json`:
- Tự tính từ `results/baseline.requests.jsonl` (`n = 137`, sắp xếp `ttft_ms` tăng dần, lấy phần tử thứ `ceil(0.95 * 137) - 1 = 130`): **`167.4 ms`**, khớp chính xác với `ttft_ms.p95 = 167.4` trong `results/baseline.json` (không lệch).

**A3.** Error budget 30 ngày (phút, số request lỗi ở 300 req/phút):
- 30 ngày = $30 \times 24 \times 60 = 43{,}200\text{ phút}$. Với SLO `99%`, error budget là $1\%$:
  - Theo thời gian: $43{,}200 \times 0.01 = \mathbf{432\text{ phút}}$.
  - Ở tốc độ 300 req/phút (tổng $300 \times 43{,}200 = 12{,}960{,}000$ request): $12{,}960{,}000 \times 0.01 = \mathbf{129{,}600\text{ request lỗi}}$.

## Phần B: Resilience dưới chaos

**B1.** Bảng trước/sau theo từng hook:

| Thay đổi | errors: success / p95 / amp | outage: success / p95 / amp | ratelimit: success / p95 / amp |
|---|---|---|---|
| starter (`results/before/chaos.json`) | `0.7681` / `152.9 ms` / `1.0×` | `0.0` / `None` / `1.0×` | `0.8519` / `170.0 ms` / `1.0×` |
| + B1: Retry (`max_attempts=3`, full jitter, cap `0.40s`) | `1.0` / `206.3 ms` / `1.29×` | `0.0` / `None` / `3.0×` | `0.8642` / `901.9 ms` / `1.444×` |
| + B2: `CircuitBreaker` (5 lỗi, reset `2s`) + `fallback-small` | `1.0` / `206.3 ms` / `1.29×` | `1.0` / `138.7 ms` / `1.261×` | `0.8395` / `898.4 ms` / `1.296×` |
| Final (`results/chaos.json`, kèm TokenBucket `10 req/s`, burst `20`) | `1.0` / `206.2 ms` / `1.29×` | `1.0` / `138.9 ms` / `1.261×` | `0.8148` / `535.3 ms` / `1.185×` |

**B2.** Status được retry và lý do:
- Chỉ retry lỗi tạm thời: `429` (rate limit) và `5xx` (`500–599`, như `503`).
- Không retry `400` (Bad Request) hay `401` (Unauthorized) vì đây là lỗi phía client/xác thực: gọi lại bao nhiêu lần vẫn lỗi y hệt, chỉ làm tăng tải provider và kéo dài TTFT vô ích.

**B3.** Đánh đổi `retry-after` với TTFT ở `ratelimit`:
- Khi thử chờ đủ `retry_after_s` (thường ≥ 1s): `success_rate` tăng lên `0.8889`, nhưng `p95 TTFT` vọt lên **`2090.2 ms`** (> 2.5× SLO 800 ms), kéo `good_rate` còn `0.8025`.
- Vì vậy chọn **giới hạn delay tối đa `0.40s`** (`min(retry_after_s, 0.40)`): `p95 TTFT` giữ ở **`535.3 ms`** (trong SLO 800 ms) trong `results/chaos.json`, chấp nhận fail-fast khi rate limit kéo dài thay vì giữ request vượt SLO.

## Phần C: Công bằng giữa tenant và load shedding

**C1.** Cách chọn `tenant_rate_per_s`, `tenant_burst`:
- Provider có 6 decode slot, thời gian phục vụ trung bình ~0.35–0.40s ⇒ công suất ~15–17 req/s (`max_goodput_rps = 17.83` trong `results/ramp_meta.json`).
- Chọn `tenant_rate_per_s = 10.0` và `tenant_burst = 20`: đủ dư cho `shop` chạy ở `8 req/s` Poisson trong `baseline` (`success_rate = 1.0`, khắc phục lỗi tự throttle ở mức `8.0` từng làm `baseline` rớt còn `0.9051`), đồng thời vẫn chặn `noisy` (`30 req/s`) xuống `10 req/s` để tổng tải `5 + 10 = 15 req/s` nằm dưới công suất provider.

**C2.** 503 sớm so với xếp hàng, số `shop`/`noisy` trước và sau:
- Trước (`results/before/fairness.json`): `shop` `good_rate = 0.1389`, `p95 TTFT = 9365.8 ms`; `noisy` `good_rate = 0.0852`.
- Sau (`results/fairness.json`): `shop` `good_rate = 0.9722`, `p95 TTFT = 544.9 ms`; `noisy` `good_rate = 0.3574`.
- Trả `429`/`503` sớm (`max_inflight = 14`, hoặc `recent_p95_ttft_ms > 750.0`) tốt hơn xếp hàng vì hàng đợi phình làm **mọi** request (kể cả `shop`) chờ > 9s và trễ SLO; từ chối phần dư giữ goodput cao cho các request được nhận.

**C3.** Token bucket khi có nhiều replica và bản production:
- Nếu gateway chạy 3 replica với bucket trong RAM, mỗi replica giữ một bucket riêng ⇒ một tenant có thể gửi tới $3 \times \text{rate}$ và phân bổ không đều.
- Bản production cần bộ đếm tập trung dùng **Redis + Lua script nguyên tử** (hoặc rate limiter phân tán), và giới hạn theo **token đầu vào/ra (TPM/ITPM)** thay vì chỉ đếm số request.

## Phần D: Capacity, đầu gối, Little's law

**D1.** Đầu gối trước và sau, goodput theo offered:
- Số liệu từ `results/ramp.csv` và `results/ramp_meta.json` (với policy hiện tại):
  - `4 req/s`: goodput `3.50`, p95 `152.0 ms`, good `1.0`
  - `8 req/s`: goodput `6.33`, p95 `178.4 ms`, good `1.0`
  - `12 req/s`: goodput `11.83`, p95 `371.4 ms`, good `1.0`
  - `16 req/s`: goodput `17.33`, p95 `517.6 ms`, good `0.9905`
  - `20 req/s`: goodput `17.00`, p95 `633.5 ms`, good `0.8793` (`first_step_below_slo_rps = 20`)
  - `24 req/s`: goodput `17.33`, p95 `675.5 ms`, good `0.7172`
  - `28 req/s`: goodput `17.83`, p95 `685.6 ms`, good `0.6045` (`max_goodput_rps = 17.83`)
- Đầu gối nằm trong khoảng **16–20 req/s**. Nhờ `should_shed` và `TokenBucket`, goodput không sụp sau đầu gối mà giữ phẳng tại `17.83 req/s` ở mức tải `28 req/s` (100% `max_goodput_rps`) với p95 TTFT `685.6 ms` ≤ 800 ms.

**D2.** Kiểm Little's law:
- Theo định luật Little $L = \lambda \cdot W$: với $S = 6$ decode slot và thời gian phục vụ trung bình $W \approx 0.34\text{ s}$, thông lượng tối đa lý thuyết $\lambda_{\max} = S / W \approx 6 / 0.34 \approx \mathbf{17.6\text{ req/s}}$, khớp sát với `max_goodput_rps = 17.83 req/s` đo được.

**D3.** Số replica cho 60 req/s và giả định:
- Giả định: tải ổn định 60 req/s, giữ mức sử dụng ~80–85% để có headroom cho biến động Poisson (tức ~15 req/s hiệu dụng mỗi replica trong SLO) và dự phòng N+1 khi một replica bảo trì/sập.
- Cần tối thiểu $\lceil 60 / 17.83 \rceil = 4$ replica provider cho tải đỉnh, hoặc **5 replica provider** (N+1, ~12–15 req/s/replica) cùng ít nhất **2–3 replica gateway** stateless phía sau load balancer (dùng Redis chung cho rate limit).

## Phần E: Cảnh báo, runbook, postmortem

**E1.** Ngưỡng và % budget mỗi rule:
Trong `submission/alerts.json` (kết quả ở `results/alerts.json`, `noise_pages = 0`, bắt đủ `fast_burn`, `slow_burn`, `chronic`, không page `blip`):
- `page-fast` (`page`, long `60m`, short `5m`, burn `14.4×`): tiêu $14.4 \times 1 / 720 = \mathbf{2\%}$ budget 30 ngày trong 1 giờ.
- `page-slow` (`page`, long `360m` = 6h, short `30m`, burn `6.0×`): tiêu $6.0 \times 6 / 720 = \mathbf{5\%}$ budget trong 6 giờ.
- `ticket-chronic` (`ticket`, long `4320m` = 3 ngày, short `360m` = 6h, burn `1.0×`): tiêu $1.0 \times 72 / 720 = \mathbf{10\%}$ budget trong 3 ngày.

**E2.** Runbook cảnh báo page nhanh (`page-fast`):
- **Triệu chứng:** Burn rate ≥ 14.4× trong cả cửa sổ 60 phút và 5 phút; tỉ lệ `status != 200` hoặc `ttft_ms > 800` tăng đột biến.
- **Dashboard / Log cần xem:** Kiểm tra log JSON (`results/*.requests.jsonl`) theo các field `status` (`503` vs `429`), `reason`, `tenant`, `model`, `fallback`, `attempts`, `ttft_ms`, `correlation_id`.
- **Các bước giảm thiểu theo thứ tự:**
  1. Xác nhận lỗi thuộc provider (`status = 503` trên `main-large`) hay do một tenant spam (`tenant` chiếm tỉ lệ `429`/lưu lượng cao).
  2. Nếu `main-large` lỗi/sập: kiểm tra `CircuitBreaker` đã mở và `fallback` chuyển sang `fallback-small` chưa; nếu chưa, hạ ngưỡng breaker hoặc ép chuyển fallback tạm thời.
  3. Nếu do noisy neighbour: siết `tenant_rate_per_s` / `tenant_burst` riêng cho tenant gây ồn hoặc bật shed mạnh hơn (`max_inflight`).
  4. Nếu do provider `429` toàn cục: liên hệ provider tăng quota ITPM hoặc giảm tải batch/không khẩn cấp.
- **Escalate:** Sau 15 phút không giảm burn rate hoặc `fallback-small` cũng lỗi, escalate lên SRE lead + chủ sở hữu dịch vụ LLM/provider.
- **Đóng sự cố:** Khi short window (5m) trở về burn < 14.4×, `p95 TTFT ≤ 800 ms` và `success_rate ≥ 0.99` ổn định ít nhất 15 phút.

**E3.** Postmortem sự cố `fast_burn` (không đổ lỗi):
- **Tóm tắt:** Sự cố `fast_burn` kích hoạt cảnh báo `page-fast` khi tốc độ lỗi vượt ngưỡng 14.4× trong 60m/5m.
- **Tác động:** Tiêu hao ~2% error budget tháng chỉ trong ~1 giờ (~8.6 phút tương đương downtime ngân sách); một số request của tenant bị trễ SLO hoặc trả lỗi trước khi hệ thống ổn định lại.
- **Timeline:** `T+0m` lỗi tăng đột biến trên model chính → `T+5m` short window vượt 14.4× → `T+60m` (hoặc khi long window tích lũy đủ) `page-fast` bắn → áp dụng kiểm tra breaker/fallback và cô lập tenant → burn rate hạ về mức an toàn.
- **Nguyên nhân gốc giả định:** Model chính (`main-large`) gặp lỗi `503` hàng loạt hoặc nghẽn slot decode khi tải tăng đột biến, khiến retry khuếch đại tải trước khi circuit breaker ngắt hoàn toàn.
- **Điều làm tốt:** Cảnh báo multi-window `14.4×` phát hiện nhanh sự cố nghiêm trọng và bỏ qua được nhiễu ngắn (`blip_paged = False`, `noise_pages = 0`); cơ chế circuit breaker + fallback giúp duy trì khả dụng khi `main-large` sập.
- **Điều cần cải thiện:** Đảm bảo dashboard hiển thị ngay tỉ lệ `fallback_share` và `status_codes` theo từng `tenant` để rút ngắn thời gian chẩn đoán.
- **Action items:**
  1. Bổ sung alert/panel theo dõi `fallback_share > 20%` (Owner: SRE on-call).
  2. Chuyển `TokenBucket` sang Redis + Lua khi scale nhiều replica gateway (Owner: Platform/Gateway team).
  3. Bổ sung giới hạn theo ITPM/TPM cho tenant `batch` và `noisy` (Owner: AI Gateway team).

## Ghi chú dùng AI

Đã sử dụng trợ lý AI để giải thích các khái niệm SRE (full jitter, circuit breaker 3 trạng thái, token bucket, định luật Little, multi-window burn rate), hỗ trợ chạy các kịch bản đo trong `lab.py` và rà soát cấu trúc báo cáo; toàn bộ số liệu đều được chạy kiểm chứng trực tiếp trên máy và đối chiếu với các tệp trong `results/`.
