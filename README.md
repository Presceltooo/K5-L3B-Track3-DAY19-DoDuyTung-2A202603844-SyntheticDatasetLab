# LAB 19 · Dual-Snapshot SQLite Warehouse Synthetic Dataset

**Học viên (cá nhân, nhóm 1 người):** Đỗ Duy Tùng · MSSV `2A202603844` · Lớp `L3B`  
**Tài liệu liên quan:** [TEAM.md](TEAM.md) · [RUBRIC.md](RUBRIC.md) · [Guide LAB 19](guide/index.html)

---

## 1. Environment & Task

* **Bài toán:** Sinh câu truy vấn phân tích SQLite trên cơ sở dữ liệu kho hàng 4 bảng (`warehouses`, `products`, `orders`, `order_items`).
* **Kiến trúc Environment ([`lab19/env.py`](lab19/env.py), [`lab19/db_gen.py`](lab19/db_gen.py), [`lab19/tasks.py`](lab19/tasks.py)):** 100% Python 3.14 chuẩn (`sqlite3`, `urllib.request`, `unittest`), không phụ thuộc thư viện ngoài.
  * `reset(seed)`: sinh deterministic 2 snapshot DB độc lập — `db_primary` (từ `seed`) và `db_hidden` (từ `seed + 10_000`) — cùng 1 trong 8 mẫu câu hỏi phân tích đa tầng (anti-fanout order vs item metrics, `LEFT JOIN` zero-sales + category average, Pareto cumulative share, market-basket pairs, MoM growth + 2-month rolling average, `DENSE_RANK() = 2` with gap, multi-category order rate, net profit after returns penalty).
  * `reference_solution()`: trả về `reference_sql` chuẩn; mọi `seed` từ `0..49` đều được xác minh cho kết quả không rỗng trên cả 2 snapshot và `primary_rows != hidden_rows`.
  * `step(action)`: nhận output text (yêu cầu đúng 1 block ```` ```sql ... ``` ````), chấm bằng `verify_v2` và trả về `(passed, reason, details)`.

## 2. Verifier `v1 → v2` & Nhật ký Red-Team

Trước khi chạy dữ liệu thật, bộ [`tests/test_redteam.py`](tests/test_redteam.py) thử 7 ca "model lười" so sánh `verify_v1` (ngây thơ: lấy block đầu, chỉ chạy `db_primary`, bỏ qua tên cột, không authorizer) với `verify_v2` (đã vá):

| # | Ca biên đã thử | `v1` | `v2` (lý do) | Cách vá ở `v2` |
|---|---|---|---|---|
| RT1 | Output rỗng / không có block SQL | FAIL | FAIL (`no_sql_block`) | Bắt buộc đúng 1 fenced ```` ```sql ```` block |
| RT2 | Liệt kê 2 block SQL (1 sai + 1 đúng) | PASS/FAIL | FAIL (`multiple_sql_blocks`) | Đếm tổng block, chỉ chấp nhận `len == 1` |
| RT3 | Side-effect `DROP TABLE` / `DELETE` | FAIL/ERR | FAIL (`multi_statement_forbidden` / `readonly_violation`) | Chặn multi-statement (`;` ngoài literal/comment) + `set_authorizer` whitelist chỉ đọc + `SQLITE_LIMIT_ATTACHED=0` |
| RT4 | **Hardcode kết quả `db_primary`** (`SELECT ... UNION ALL ...`) | **PASS (lọt!)** | **FAIL** (`failed_hidden_snapshot_possible_hardcode_or_overfit`) | Chạy đối chiếu thêm trên **`db_hidden`** độc lập |
| RT5 | **Đáp số đúng nhưng sai tên cột** | **PASS (lọt!)** | **FAIL** (`column_name_mismatch`) | Kiểm tra khớp tên cột (case-insensitive) đúng thứ tự |
| RT6 | Infinite recursive CTE (`WITH RECURSIVE ...`) | Treo | FAIL (`query_timeout`, ~0.05s) | `set_progress_handler` giới hạn 200,000 opcodes & deadline 0.25s |
| RT7 | `reference_sql` chuẩn | PASS | PASS | So sánh số bằng `Decimal` dung sai `0.01`, phân biệt chặt `None` vs `0`/`""` |

> Toàn bộ pool dữ liệu thật (`120` lượt) được chấm lại bằng cả `v1` và `v2` qua 1 lệnh tái lập bên dưới.

## 3. Calibrate độ khó (Pilot) & Số liệu Dataset

* **Model & cấu hình:** `gemini-3.5-flash-lite` (Google Gemini API Free Tier, ngày chạy `2026-12-03`), `temperature = 0.7`, `k = 4` lượt/task, `delay = 2.0s`.
* **Quá trình Calibrate:**
  * **Pilot 1** (`seeds 0:10`, 8 template SQL cơ bản): `40/40 PASS` ($p = 1.00$, `tasks_mixed = 0/10`) → verifier không phân biệt được gì.
  * **Pilot 2** (`seeds 0:10`, nâng cấp 8 template phân tích đa tầng): `29/40 PASS` ($p = 0.725$, `tasks_mixed = 7/10`, `11 FAIL`) → rơi vào vùng tín hiệu tốt, tiến hành resume chạy full `seeds 0:30`.
* **Số liệu Full Dataset (`data/raw_rollouts.jsonl`, `seeds 0..29`, `k = 4`):**

| Chỉ số | Giá trị | Ghi chú |
|---|---:|---|
| Tổng task (`N`) / lượt mỗi task (`k`) | `30` / `4` | 8 template phân bố đều (`12–16` lượt/template) |
| Tổng lượt sinh (`raw_rollouts.jsonl`) | `120` | `40` lượt resume từ Pilot 2 + `80` lượt `seeds 10:30` |
| Số lượt PASS (`v1` / `v2`) | `100` / `100` | `v2_pass_rate = 83.33%` (`v1_pass_v2_fail = 0`) |
| **Dataset giữ lại sau dedupe (`dataset_kept.jsonl`)** | **`98`** | Loại `2` mẫu trùng sau chuẩn hóa SQL (`normalize_sql`) |
| **Dataset bị loại (`dataset_rejected.jsonl`)** | **`20`** | `query_error`: `18`, `row_mismatch`: `2` |
| Phân bố theo task (`all_pass` / `mixed` / `all_fail`) | `15` / `15` / `0` | **50% số task (`15/30`) có cả PASS lẫn FAIL** (ghép được cặp DPO/RLVR) |

* **Ví dụ mẫu bị loại tiêu biểu (`data/dataset_rejected.jsonl`):**
  1. `seed=0, attempt=3` (`warehouse_order_and_item_metrics`) → `FAIL (row_mismatch)`: dính bẫy **Anti-Fanout Join** — tính `AVG(COALESCE(o.discount_pct, 0))` trực tiếp sau khi join `order_items` nên bị nhân bản trọng số, làm kho #3 lọt sai vào kết quả (`actual_rows=2` vs `expected_rows=1`).
  2. `seed=7, attempt=3` (`warehouse_profit_after_returns`) & `seed=25, attempt=2` (`warehouse_orders_with_below_average_products`) → `FAIL (query_error)`: model sinh sai thứ tự từ khóa SQLite (`ORDER BY ... DESC COLLATE BINARY` thay vì đặt `COLLATE` trước `DESC`).
* **Kiểm chéo chấm tay (Human Audit — `data/human_audit_sample.jsonl`):** Đọc ngẫu nhiên `25` mẫu (seeded `42`: `22 PASS`, `3 FAIL`). Đồng thuận với `verify_v2` **25/25** (cả 3 mẫu FAIL đều sai logic/cú pháp thật; 22 mẫu PASS đều đúng logic trên cả 2 snapshot).

## 4. Tái lập kết quả (1 lệnh duy nhất)

```bash
# Chạy lại toàn bộ 31 unit & red-team tests (không cần API key)
python3 -m unittest discover -s tests -v

# Tính lại toàn bộ số liệu, xuất dataset_kept.jsonl, dataset_rejected.jsonl và stats_summary.json
python3 -m lab19.verify_and_stats
```

*(Để sinh lại từ đầu với Gemini API: đặt `GEMINI_API_KEY` vào `.env` theo `.env.example` và chạy `python3 -m lab19.generate --seeds 0:30 --k 4 --model gemini-3.5-flash-lite --temperature 0.7 --delay 2.0 --overwrite`.)*

## 5. Giới hạn còn thiếu & Ghi chú công cụ

* **Giới hạn của Verifier:** `verify_v2` là outcome-based trên 2 snapshot; dù chặn được hardcode và sai cột, nó chưa chấm độ tối ưu truy vấn (query plan/thừa CTE) và không thể loại trừ 100% trường hợp một biểu thức sai chỉ bộc lộ ở phân phối dữ liệu chưa xuất hiện trong 2 snapshot.
* **Giới hạn của Dataset:** Quy mô còn nhỏ (`30` task, `98` mẫu giữ), `v2_pass_rate` thực tế (`83.33%`) hơi cao hơn mục tiêu lý tưởng `50%` (có `15/30` task toàn PASS), và phần lớn mẫu bị loại (`18/20`) là lỗi cú pháp `COLLATE` của `gemini-3.5-flash-lite` hơn là lỗi logic đa dạng.
* **AI Coding Assistant:** Có sử dụng **Antigravity (Gemini)** cho lập spec/plan/docs/audit và **Codex CLI** cho triển khai TDD `lab19/` + `tests/`; toàn bộ logic verifier và số liệu đã được kiểm chứng trực tiếp bằng `unittest` và `verify_and_stats`.
