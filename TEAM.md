# Team

LAB 19 · Dataset từ environment của bạn. Nhóm 1–3 người · 105 phút trong buổi · nộp 12:45–13:00.

Hai phần: **environment** (task + verifier) và **dataset** (sinh → chấm → lọc). Nộp ba thứ: code, dataset, README một trang. Cách chấm: [RUBRIC.md](RUBRIC.md).

## Thông tin nhóm

- Tên nhóm (`TenNhom`, không dấu, không khoảng trắng): `DoDuyTung`
- Lớp: `L3B`
- Nơi nộp (repo, notebook hoặc thư mục; hình thức tự do, miễn người khác mở ra và hiểu được): Thư mục repo `K5-L3B-Track3-DAY19-DoDuyTung-2A202603844-SyntheticDatasetLab` (`lab19/`, `tests/`, `data/`, `README.md`, `TEAM.md`)
- Task nhóm chọn: **Dual-Snapshot SQLite Warehouse Analytics** — sinh truy vấn SQLite phân tích đa tầng trên DB kho hàng 4 bảng và chấm tự động trên 2 snapshot độc lập (`db_primary` + `db_hidden`).

## Thành viên

Họ tên đầy đủ và MSSV của mọi thành viên. Nhóm một người chỉ điền dòng 1; nhóm hai người để trống dòng 3.

Vai do nhóm tự chia theo hai phần của lab:

- **Environment:** task, `reset` / action / `step`, chỗ model làm việc.
- **Verifier:** code trả PASS hoặc FAIL kèm lý do, và một ca đã thử lừa verifier (kết quả, và cách vá nếu lách được).
- **Dataset và README:** số lượt sinh, số giữ, vài mẫu bị loại kèm lý do, giới hạn còn thiếu.

| STT | Họ và tên | MSSV | Vai |
| --: | --------- | ---- | --- |
|   1 | Đỗ Duy Tùng | 2A202603844 | Toàn bộ (Environment, Verifier, Dataset & README — làm cá nhân) |
|   2 |           |      |     |
|   3 |           |      |     |

## Cá nhân

## DoDuyTung-2A202603844

### Phần việc phụ trách

Phụ trách trọn gói cả Phần 1 (Environment + Verifier `v1`/`v2` + Red-team tests) và Phần 2 (Gemini rollout generator + Calibrate pilot + Lọc/dedupe + Human audit + README):
- Environment & Tasks: `lab19/db_gen.py`, `lab19/tasks.py`, `lab19/env.py`
- Verifier & Red-team: `lab19/verifier.py`, `tests/test_env_and_tasks.py`, `tests/test_verifier.py`, `tests/test_redteam.py`
- Dataset Pipeline & Stats: `lab19/gemini_client.py`, `lab19/generate.py`, `lab19/verify_and_stats.py`, `tests/test_pipeline.py`, `data/raw_rollouts.jsonl`, `data/dataset_kept.jsonl`, `data/dataset_rejected.jsonl`, `data/stats_summary.json`, `data/human_audit_sample.jsonl`
- Báo cáo & Tài liệu: `README.md`, `TEAM.md`

### Đóng góp cụ thể

- **Task & Environment:** Xây dựng DB SQLite 4 bảng (`warehouses`, `products`, `orders`, `order_items`) deterministic theo `seed` và 8 template phân tích SQL đa tầng (anti-fanout, `LEFT JOIN` zero-sales, Pareto cutoff, market-basket pairs, MoM + rolling average, `DENSE_RANK()=2` with gap, multi-category rate, returns penalty), có `reference_solution()` kiểm tra 50/50 seeds đều không rỗng và khác kết quả giữa 2 snapshot.
- **Verifier & Red-team (`v1 → v2`):** Thử 7 ca biên trong `tests/test_redteam.py`. Ca hardcode kết quả của `db_primary` (RT4) và ca sai tên cột (RT5) lọt qua `v1` nhưng đã bị chặn ở `v2` bằng cơ chế đối chiếu chéo trên `db_hidden` và kiểm tra khớp tên cột; đồng thời vá chặn multi-block SQL, chặn `DROP`/`DELETE` bằng `set_authorizer` chỉ đọc, và chặn recursive CTE vô hạn bằng `set_progress_handler` (~0.05s).
- **Dataset & Calibrate:** Chạy Pilot 1 (`gemini-3.5-flash-lite`, `40/40 PASS`) → nâng cấp độ khó 8 template → Pilot 2 (`29/40 PASS`, `7/10` task mixed) → Full rollout (`30` task × `4` lượt = `120` lượt, `temperature=0.7`). Kết quả: `100` PASS (`v2`), giữ `98` mẫu sau dedupe (`2` trùng), loại `20` mẫu (`18 query_error`, `2 row_mismatch` do dính bẫy fan-out join); `15/30` task có cả PASS lẫn FAIL. Kiểm chéo chấm tay `25` mẫu ngẫu nhiên đạt đồng thuận `25/25`.
- **AI Coding Assistant:** Có sử dụng Antigravity (Gemini) để thiết kế spec/plan/docs/audit và Codex CLI để triển khai TDD `lab19/` + `tests/` (đã ghi rõ trong `README.md`).

### Bằng chứng

- Toàn bộ code, test và dataset nằm trực tiếp trong repo tại `lab19/`, `tests/`, `data/`.
- Lệnh kiểm thử (31/31 PASS): `python3 -m unittest discover -s tests -v`
- Lệnh tính lại chính xác toàn bộ số liệu (sinh `120`, PASS `100`, giữ sau dedupe `98`, loại `20`): `python3 -m lab19.verify_and_stats`
- Tình trạng: Tất cả các phần trong kế hoạch đã chạy hoàn chỉnh; không có phần nào bị bỏ dở.
