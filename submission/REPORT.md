# Báo cáo Lab 21: tra giao dịch tương tự trong luồng phê duyệt thẻ

Họ tên: Vũ Tiến Hùng · MSSV: 2A202603882 · Mã học viên (`--team`): 2A202603882

Máy đo: CPU Intel Core i5-12400F (6 lõi vật lý, 12 luồng; Docker thấy 12 CPU), RAM 31,8 GB, Windows 11 Pro + Docker Desktop 29.9.3, dùng `compose.yaml` (không dùng `compose.small.yaml`; cpuset lõi 0–3 cho Postgres, 4–7 cho Qdrant). Lưu ý: 8 "lõi" ghim là CPU logic, nên số đo không so thẳng được với máy có 8 lõi vật lý. Ba container khác của máy (`p-062-postgres-1`, `site-manager-nocodb`, `site-manager-postgres`) vẫn chạy nhưng rảnh (CPU ≤ 0,02% theo `docker stats` trước khi đo); tôi không tắt chúng.

Quy ước: mọi con số lấy từ `results/` (tệp và tham số ghi kèm). Phần "ước lượng" hoặc "lập luận" là suy luận, không phải số đo, và được ghi rõ.

## Phần A: ngân sách SLO

**A1.** Bảng chia ngân sách 100 ms (các con số là **ước lượng của tôi, không đo**):

| Bước trong luồng phê duyệt | Ước lượng (ms) | Lý do |
|---|---:|---|
| Cổng vào: TLS, xác thực, định tuyến từ POS/switch | 10 | một vòng mạng nội bộ cộng xác thực |
| Lấy feature khách hàng, velocity (cache/feature store) | 15 | một lần đọc key-value trong cùng trung tâm dữ liệu |
| Rule engine (luật cứng: blacklist, hạn mức) | 10 | luật chạy trong bộ nhớ |
| Tra vector hàng xóm gần nhất | ≤ 25 (p99) | bước đang thiết kế |
| Mô hình chấm điểm (kết hợp điểm hàng xóm và feature) | 20 | suy luận một mô hình nhỏ |
| Hợp nhất quyết định và trả lời về switch | 10 | |
| Dự phòng cho đuôi (GC, retry, hàng đợi) | 10 | |
| **Tổng** | **100** | Ghi log kiểm toán chạy bất đồng bộ, không nằm trên đường găng |

Vì sao đặt SLO trên p99: mỗi giao dịch thẻ có thời hạn riêng (quá hạn thì rơi sang giám sát bất đồng bộ), nên điều quan trọng là tỉ lệ giao dịch bị trễ chứ không phải thời gian trung bình. Ở 2 000 TPS, 1% vượt p99 là khoảng 20 giao dịch mỗi giây. Số đo cho thấy trung bình che đuôi: ở 32 client trung bình 10,69 ms nhưng p99 32,2 ms (gấp 3 lần), ở 16 client 5,42 ms so với 13,56 ms (`results/ramp.csv`, dòng `conc=32` và `conc=16`).

**A2.** Exact search trên PaySim (`results/fraud.csv`, dòng `index=none`): 70 119 hàng × 10 chiều, **p50 = 9,88 ms, p99 = 14,04 ms** (1 client, quét tuần tự, `enable_indexscan=off`).
- Ở quy mô này **không cần ANN để đạt p99 ≤ 25 ms**: exact vẫn nằm trong ngân sách.
- *Ước lượng* theo tuyến tính (thời gian ∝ số hàng): p99 chạm 25 ms ở khoảng 70 119 × 25/14,04 ≈ **125 nghìn hàng** trên một lõi; thêm các worker song song thì dịch lên vài lần. Ở 1 triệu hàng exact vào khoảng 200 ms, ở 100 triệu hàng vào khoảng 20 giây, nên từ cỡ vài trăm nghìn hàng trở lên là bắt buộc phải có ANN. Giả định tuyến tính chưa được kiểm ở các quy mô khác.

**A3.** Ramp (`results/ramp.csv`, `results/ramp.png`; `pg-hnsw`, `ef_search=40`, 95 000 vector Cohere, 4 lõi cho Postgres):

| conc | QPS | p99 (ms) | L = X·R |
|---:|---:|---:|---:|
| 1 | 612,8 | 2,71 | 1,00 |
| 2 | 1 236,7 | 2,33 | 2,00 |
| 4 | 2 279,8 | 2,75 | 3,99 |
| 8 | 2 898,5 | 5,78 | 8,00 |
| 16 | 2 952,6 | 13,56 | 16,00 |
| 32 | 2 998,0 | 32,20 | 32,05 |
| 64 | 2 969,9 | 58,41 | 64,15 |

- **Đầu gối ở khoảng 8 client**: QPS tăng gần tuyến tính đến 4 client rồi phẳng ở khoảng 2 950–3 000 (server dùng 3,84–3,94 trên 4 lõi). Sau đầu gối chỉ có độ trễ tăng; p99 vẫn trong 25 ms đến 16 client và vượt ở 32 client.
- **Kiểm Little**: cột `L = X·R` bằng `conc` ở mọi mức (8,00 / 16,00 / 32,05 / 64,15), sai lệch ≤ 0,3%.
- **Số replica cho 2 000 TPS** (giả định mỗi giao dịch là một lần tra vector): một replica như máy này chịu được khoảng 2 900 QPS ở đầu gối với p99 5,8 ms, nên về throughput **1 replica là đủ** (2 000/2 900 ≈ 69% tải). Để giữ tải ≤ 70% khi có ghi, xoá và chịu được sự cố một node, tôi đề xuất **2 replica** (N+1). Trong lượt race có ghi và xoá đồng thời, một replica đạt 3 298–3 375 QPS ở 16 client. Số đo trên closed loop nên đánh giá đuôi thấp hơn thực tế (xem Phần E, mục 6).

## Phần B: index và đánh đổi

**B1.** Bảng cấu hình (`results/sweep.csv`; điểm rẻ nhất đạt recall ≥ 0,90; QPS đo ở 8 client). Kèm `results/pareto.png`.

| engine | `--opt` | build (s) | dung lượng (MB) | RAM (MB) | `--set` rẻ nhất đạt recall ≥ 0,90 | recall | QPS |
|---|---|---:|---:|---:|---|---:|---:|
| `pg-hnsw` (HNSW float32) | mặc định | 58,9 | 371,1 (index) | 840,2 | `ef_search=20` | 0,9036 | 4 256 |
| `pg-halfvec` (HNSW float16) | mặc định | 51,5 | 185,6 (index) | 893,4 | `ef_search=20` | 0,9051 | 4 209 (3 lần chạy lại: 4 565–4 585) |
| `pg-vchordrq` (IVF + RaBitQ) | mặc định | 14,8 | 394,4 (index) | 881,3 | `probes=10` | 0,9072 | 2 613 |
| `qd-int8` (Qdrant HNSW + int8) | mặc định | 20,1 | 755,0 (disk) | 608,2 | `ef=32` | 0,9061 | 3 858 (3 lần chạy lại: 4 354–4 438) |
| `qd-binary` (Qdrant HNSW + nhị phân) | mặc định | 16,1 | 635,0 (disk) | 707,8 | `ef=32, oversampling=20` | 0,9534 | 3 164 |

Cột "dung lượng" của Postgres là index; bảng thêm 380,8 MB. Cột của Qdrant là disk khi mới build.

- **`qd-binary` (đo thêm, không bắt buộc):** với mặc định recall bị chặn ở khoảng 0,65 (`ef=16..256`: 0,6217–0,6530). Bật `oversampling` mới lên được: 3 → 0,7359; 10 → 0,8987 (vẫn dưới 0,90); **20 → 0,9534** (`results/sweep.csv`, các dòng `qd-binary`). Nén nhị phân cho disk nhỏ hơn int8 (635 so với 755 MB) nhưng phải lấy gấp 20 lần số ứng viên rồi chấm lại bằng vector gốc, nên QPS (3 164) thấp hơn `qd-int8` (3 858–4 438) ở cùng mức recall; vì vậy tôi không chọn nó cho Phần D.
- **`faiss-ivfpq` (B1b) không chạy được trên máy này:** `lab.py build --engine faiss-ivfpq` lỗi `read_InvertedLists: could not load ArrayInvertedLists as "ilod"`. Mã frozen `vlab/engines.py` đọc index bằng `faiss.IO_FLAG_MMAP`, mà bản FAISS cài trên Windows không hỗ trợ cách đọc này. Sửa được chỉ khi chỉnh tệp frozen, điều đề cấm, nên tôi bỏ B1b, không có số đo IVF-PQ và không trả lời được các câu (i)–(iii) của B1b. Các lần build lỗi không ghi dòng nào vào `results/`.

- **VectorChord so với HNSW:** build nhanh hơn 3,98 lần (14,8 s so với 58,9 s). Cái giá: ở recall ≥ 0,90 QPS thấp hơn 39% (2 613 so với 4 256), p99 ở 8 client cao hơn (6,93 so với 3,94 ms ở điểm tương ứng) và index lớn hơn (394 so với 371 MB). Hợp với bài toán cần build/rebuild nhanh hơn bài toán cần QPS đỉnh.
- **`halfvec`:** index 185,6 MB so với 371,1 MB, **giảm 50%** (đúng bằng tỉ lệ 2 byte so với 4 byte mỗi chiều). Recall gần như không đổi ở cùng `ef_search` (0,9521 so với 0,9544 ở ef=40; 0,9922 so với 0,9946 ở ef=320) trong khi QPS cao hơn 9% ở ef=40 (3 243 so với 2 975) và 15% ở ef=320 (826 so với 719). Vì sao QPS có thể tăng: mỗi phép tính khoảng cách đọc ít byte hơn, nên ít trang và cache line phải nạp hơn; với 100K vector nằm trong RAM thì băng thông bộ nhớ và cache là nút thắt. (Cơ chế là giải thích, tôi chưa tách riêng bằng đo cache miss.)

**B2.** Ba lần chạy lại cùng một điểm, ngay sau lần đầu (`results/sweep.csv`):

| cấu hình | lần đầu sau build | 3 lần chạy lại | dao động 3 lần chạy lại |
|---|---|---|---|
| `qd-int8`, `ef=32` | QPS 3 858, recall 0,9061 | QPS 4 354 / 4 430 / 4 438; recall 0,9061 ×3 | 1,9% (max − min trên trung bình) |
| `pg-halfvec`, `ef_search=20` | QPS 4 209, recall 0,9051 | QPS 4 576 / 4 565 / 4 585; recall 0,9051 ×3 | 0,4% |

- **Recall không dao động** giữa các lần chạy (index cố định); **QPS dao động nhỏ khi đã nóng (0,4–1,9%)** nhưng **lần chạy đầu sau build chậm hơn 8–13%** (bộ nhớ đệm nguội). Hệ quả: các điểm đo ngay sau `build` (kể cả `pg-hnsw` và `pg-vchordrq` trong bảng B1) có thể bị thiệt cỡ 10% so với trạng thái nóng.
- **Khác biệt tối thiểu đáng tin:** hai cấu hình phải khác nhau hơn khoảng 5% QPS (gấp đôi dao động lớn nhất 1,9%) và phải đo cùng trạng thái nóng mới kết luận được. Chênh 9–15% giữa `halfvec` và `hnsw` ở B1 vượt ngưỡng này, nhưng cần đọc kèm cảnh báo về lần chạy đầu. Số đo chỉ 3 lần, nên đây là ngưỡng thô.

**B3.** Bảng PaySim (`results/fraud.csv`). HNSW chạy 3 lần build cho mỗi cấu hình (khoảng min–max); `ivfflat` chạy 2 lần; exact là 1 lần.

| index | tham số | recall@k | fill | catch@1% | AUC | p99 (ms) |
|---|---|---:|---:|---:|---:|---:|
| exact | không index | 1,0000 | 1,00 | 0,8915 | 0,9796 | 14,04 |
| HNSW m=16, efc=64 | `ef_search=5` | 0,471–0,490 | **0,50** | 0,854–0,895 | 0,964–0,969 | 0,74–0,77 |
| HNSW m=16, efc=64 | `ef_search=10` | 0,921–0,974 | 1,00 | 0,865–0,890 | 0,976–0,979 | 0,77–0,80 |
| HNSW m=16, efc=64 | `ef_search=40` | 0,944–0,981 | 1,00 | 0,872–0,891 | 0,976–0,980 | 0,83–0,87 |
| HNSW m=16, efc=64 | `ef_search=100` | 0,956–0,985 | 1,00 | 0,875–0,891 | 0,977–0,980 | 0,95–0,99 |
| HNSW m=4, efc=16 | `ef_search=10` | 0,805–0,844 | 1,00 | 0,863–0,873 | 0,967–0,973 | 0,72–0,73 |
| HNSW m=4, efc=16 | `ef_search=40` | 0,842–0,874 | 1,00 | 0,863–0,883 | 0,971–0,977 | 0,75–0,76 |
| IVFFlat lists=265 | `probes=1` | 0,877 | 1,00 | 0,887–0,892 | 0,978 | 0,78–0,82 |
| IVFFlat lists=265 | `probes=2` | 0,978–0,979 | 1,00 | 0,891–0,892 | 0,979 | 0,89–0,96 |
| IVFFlat lists=265 | `probes=8` | 1,000 | 1,00 | 0,8915 | 0,980 | 1,74–2,00 |

- **B3a.** `fill` < 1 xảy ra ở **HNSW `ef_search=5`: fill = 0,50** (cả m=16 và m=4, mọi lần build). Lý do: HNSW chỉ trả tối đa `ef_search` ứng viên (5 < k=10), nên truy vấn chỉ nhận được 5 hàng trong 10. Truy vấn **không báo lỗi hay exception**, chỉ trả ít dòng hơn. Phát hiện trong production bằng metric `số hàng trả về / k` (fill) theo từng truy vấn, đặt cảnh báo khi fill trung bình < 1, cộng kiểm tra cấu hình `ef_search ≥ k` khi triển khai. Điểm số gian lận khi ấy vẫn tính ra nhưng dựa trên ít hàng xóm hơn.
- **B3b.** Lấy trung bình 3 lần build. (i) m=16, `ef_search=10` (nhỏ nhất có fill = 1): recall 0,951 (giảm 4,9 điểm % so với exact), catch 0,874 (giảm 1,8 điểm %). (ii) m=4, `ef_search=40`: recall 0,859 (giảm 14,1 điểm %), catch 0,876 (giảm 1,6 điểm %). Recall của (ii) giảm gấp gần 3 lần (i) nhưng **catch giảm như nhau**. Hơn nữa chênh lệch giữa các lần build của cùng một cấu hình (catch 0,865–0,890 ở (i), tức 2,6 điểm %; 0,863–0,883 ở (ii)) lớn hơn chênh lệch giữa (i) và (ii) (0,2 điểm %): **tôi không phân biệt được hai cấu hình bằng catch**. Giải thích (giả thuyết, chưa kiểm riêng): các ca gian lận PaySim tập trung ở TRANSFER/CASH_OUT, kèm cờ "rút cạn tài khoản" (khoảng 97,5% ca gian lận theo `bank-prepare`), nên chúng tạo cụm dày trong không gian feature; thiếu vài hàng xóm gần nhất thì vẫn còn hàng xóm cùng cụm và điểm gần như không đổi. Kết luận cho hội đồng: **đặt SLO trên cả hai**. Recall là chỉ số kỹ thuật để phát hiện index hỏng (rất nhạy: giảm 14 điểm % mà catch không đổi thì không có tín hiệu nào khác báo động), còn catch@FPR là chỉ số nghiệp vụ nhưng cần nhãn và dao động giữa các lần build ~2–3 điểm %.
- **B3c.** Exact đã nằm trong ngân sách ở quy mô 70 nghìn hàng (p99 14,04 ms < 25 ms), nên ở quy mô này ANN không "mua" được độ đúng, chỉ mua được headroom: HNSW `ef_search=40` có p99 0,83–0,87 ms (nhanh gấp khoảng 16–17 lần) và chừa chỗ cho các bước khác. Ở **100 triệu giao dịch** (ước lượng tuyến tính từ A2): exact cỡ 20 giây mỗi truy vấn, vượt ngân sách 800 lần; ANN tăng chậm theo kích thước (HNSW tăng gần theo log N, chưa đo ở quy mô này) nên là lựa chọn duy nhất. Ngoài ra ANN chịu được throughput: exact ở 10–14 ms/truy vấn trên một lõi chỉ đạt khoảng 70–100 QPS mỗi lõi.
- **B3d (thảo luận).** `paysim-stats.json` ghi tỉ lệ gian lận theo tuần của tập con: 0,00225 / 0,00149 / 0,00335 / 0,01881 / 0,02815 (tuần 0–4), tức tăng khoảng 12 lần từ tuần 0 đến tuần 4. Nếu bộ nhớ chỉ chứa hồ sơ "già" thì các mẫu gian lận mới không có hàng xóm cùng loại, catch sẽ giảm dù recall giữ nguyên vì recall đo so với chính tập dữ liệu cũ. Đó là lý do cần luật độ tươi 2 giây ở Phần D (ca vừa xác nhận phải tra được ngay). Lab cố ý chia theo thời gian (bộ nhớ đến phân vị 70 của `step`, truy vấn sau đó) nên số catch ở B3 đã là bản "bộ nhớ già"; tôi **chưa đo** việc catch tăng bao nhiêu khi nạp thêm dữ liệu mới.

## Phần C: lọc theo chi nhánh và RLS

Bảng Phần C (`results/branch.csv`, lượt chạy thứ hai; lượt đầu giống hệt về fill và recall; 180 000 giao dịch, 300 truy vấn, k=10, `ef_search=40`). Cột `foreign_rows` = 0 ở mọi dòng.

| chi nhánh (tỉ lệ) | chế độ | fill | recall | p99 (ms) | `plan` |
|---|---|---:|---:|---:|---|
| 1 (9,78%) | post-filter | **0,39** | 0,369 | 0,93 | HNSW index scan |
| 1 (9,78%) | iterative-strict | 1,00 | 0,914 | 3,44 | HNSW index scan |
| 1 (9,78%) | iterative-relaxed | 1,00 | 0,922 | 1,18 | HNSW index scan |
| 1 (9,78%) | exact-btree | 1,00 | 1,000 | 9,45 | btree bitmap + sort |
| 1 (9,78%) | rls | **0,39** | 0,369 | 4,60 | HNSW index scan |
| 1 (9,78%) | rls-iterative | 1,00 | 0,914 | 5,44 | HNSW index scan |
| 1 (9,78%) | qdrant | 1,00 | 0,993 | 1,51 | filtered HNSW, 17 605 điểm khớp |
| 18 (1,04%) | post-filter | **0,05** | 0,045 | 0,85 | HNSW index scan |
| 18 (1,04%) | iterative-strict | 1,00 | 0,905 | 9,80 | HNSW index scan |
| 18 (1,04%) | iterative-relaxed | 1,00 | 0,947 | 4,52 | HNSW index scan |
| 18 (1,04%) | exact-btree | 1,00 | 1,000 | 2,35 | btree bitmap + sort |
| 18 (1,04%) | rls | **0,05** | 0,045 | 3,24 | HNSW index scan |
| 18 (1,04%) | rls-iterative | 1,00 | 0,905 | 11,83 | HNSW index scan |
| 18 (1,04%) | qdrant | 1,00 | 1,000 | 1,78 | payload-index scan (exact), 1 864 điểm |
| 95 (0,20%) | post-filter / rls | 1,00 | 1,000 | 0,96 / 3,30 | btree bitmap + sort |
| 95 (0,20%) | iterative-strict / relaxed / rls-iterative | 1,00 | 1,000 | 1,04 / 0,98 / 2,95 | btree bitmap + sort |
| 95 (0,20%) | exact-btree | 1,00 | 1,000 | 0,98 | btree bitmap + sort |
| 95 (0,20%) | qdrant | 1,00 | 1,000 | 1,29 | payload-index scan (exact), 358 điểm |

p99 của Qdrant ở lượt chạy đầu là 55,09 / 37,56 / 10,53 ms (lần đầu sau khi nạp, nguội) và chỉ 1,3–1,8 ms ở lượt hai; các p99 khác dao động ≤ 2× giữa hai lượt (ví dụ `rls` chi nhánh 1: 2,76 → 4,60), nên không rút kết luận từ chênh lệch dưới 2×.

- **C1.** Fill kỳ vọng ≈ `ef_search × tỉ lệ chi nhánh / k`: chi nhánh 9,78%: 40 × 0,0978 = 3,9 hàng ≈ **0,39** (đo 0,392 ✓.); chi nhánh 1,04%: 40 × 0,0104 = 0,41 hàng ≈ **0,04** (đo 0,045 ✓.); chi nhánh 0,2%: kỳ vọng 0,08 hàng nhưng đo **1,00**, vì planner chuyển sang btree + sort exact (không dùng HNSW). Giao dịch viên ở chi nhánh 1% sẽ thấy trung bình **0,45 hàng trên 10**: gần như luôn là danh sách rỗng hoặc một giao dịch, không có thông báo lỗi. Vì sao kiểm thử "0 dòng chi nhánh khác" chưa đủ: cả `post-filter` và `rls` có `foreign_rows = 0` ở mọi chi nhánh, tức đạt kiểm thử, trong khi chỉ trả 5% số hàng cần có; hệ thống hỏng ở chiều độ đầy đủ (fill/recall) chứ không hỏng ở chiều cô lập. Kiểm thử phải đo cả fill và recall.
- **C2.** Ở chi nhánh nhỏ nhất (chi nhánh 95, 0,2%, 358 hàng khớp) planner chọn **btree bitmap + sort** cho mọi chế độ: lọc theo `branch_id` bằng btree rồi tính khoảng cách chính xác trên vài trăm hàng, nên recall = 1,000 và p99 chỉ 0,96–1,04 ms. Ở chi nhánh 10% exact-btree tốn **p50 6,15 ms, p99 9,45 ms**, chậm hơn `iterative-relaxed` (p99 1,18 ms) khoảng 8 lần, nhưng vẫn trong 25 ms. Ở chi nhánh 1% exact-btree là lựa chọn tốt nhất (p99 2,35 ms, recall 1,0; trong khi `rls-iterative` p99 11,83 ms). **Luật chọn đường đề xuất**: chi nhánh có ≲ 2 000 hàng (khoảng ≤ 1% của 180 nghìn) dùng btree + exact; chi nhánh lớn hơn dùng HNSW với `iterative_scan = relaxed_order` và sắp xếp lại; điểm hoà vốn nằm giữa 1 864 hàng (btree thắng) và 17 605 hàng (HNSW thắng), tôi chưa đo mịn hơn. Qdrant dùng ngưỡng 2 560 vector, cùng cỡ với luật này.
- **C3.** `iterative-strict` bảo toàn thứ tự khoảng cách nhưng quét nhiều hơn: p99 3,44 ms (chi nhánh 9,78%) và 9,80 ms (1,04%) so với relaxed 1,18 và 4,52 ms. `relaxed` đổi thứ tự chặt lấy tốc độ (nhanh gấp 2–3 lần ở đây) và recall cao hơn một chút (0,922 so với 0,914; 0,947 so với 0,905) vì quét thêm ứng viên. Vì relaxed có thể trả các hàng sai thứ tự khoảng cách, phải sắp xếp lại bên ngoài bằng CTE `MATERIALIZED` rồi `ORDER BY ... LIMIT k`. Nếu quên, `LIMIT` có thể cắt phải hàng gần hơn nhưng nằm sau trong danh sách, và điểm gian lận (trọng số 1/(khoảng cách + 0,001)) sẽ dùng sai hàng xóm mà không báo lỗi. Tôi chưa chạy thử trường hợp quên sắp xếp lại.
- **C4.** Kết quả `leak` (`results/leak-20261207-161333.json`): cả 8 phép thử đúng kỳ vọng.

| phép thử | số dòng thấy | dòng chi nhánh khác | ý nghĩa |
|---|---:|---:|---|
| analyst + `SET LOCAL` chi nhánh | 1 864 | 0 | đường an toàn |
| analyst, quên đặt chi nhánh | 0 | 0 | fail-closed |
| pool: request trước `SET` (session), request sau quên | 17 605 | 17 605 | rò chéo: ngữ cảnh request trước còn trên connection |
| view của superuser (`security_invoker=false`) | 180 000 | 178 136 | view chạy bằng quyền owner nên bỏ qua RLS |
| view `security_invoker=true` | 1 864 | 0 | sửa: chạy bằng quyền người gọi |
| hàm `SECURITY DEFINER` (top-k) | 10 | 8 | trả top-k toàn ngân hàng |
| hàm `SECURITY INVOKER` (top-k) | 2 | 0 | sửa; nhưng chỉ còn 2 hàng (cùng vấn đề fill ở C1) |
| role `BYPASSRLS` (`etl_job`) | 180 000 | 178 136 | đúng thiết kế cho ETL, phải nằm trong danh sách audit |

  Cách sửa và kiểm thử CI cho bốn đường lách:
  1. **Connection pool.** Sửa: dùng `SET LOCAL` trong transaction (như `rls` của lab) hoặc reset session khi trả connection (`DISCARD ALL`/`server_reset_query`). Test CI: mượn một connection, đặt chi nhánh A, trả lại pool, mượn lại và chạy truy vấn *không đặt* chi nhánh; khẳng định 0 dòng (fail-closed).
  2. **View thường.** Sửa: `security_invoker = true` cho mọi view trên bảng có RLS. Test CI: truy vấn `pg_class` tìm view trên bảng RLS mà `reloptions` thiếu `security_invoker=true` thì fail; chạy truy vấn qua view bằng role `analyst` và khẳng định `foreign_rows = 0`.
  3. **Hàm `SECURITY DEFINER`.** Sửa: mặc định `SECURITY INVOKER`; nếu bắt buộc DEFINER thì lọc theo chi nhánh trong thân hàm và cố định `search_path`. Test CI: liệt kê hàm có `prosecdef = true` đụng bảng RLS ngoài allow-list thì fail; gọi hàm bằng `analyst` ở chi nhánh A và khẳng định không có dòng chi nhánh khác.
  4. **Role `BYPASSRLS`.** Sửa: chỉ cấp cho tài khoản ETL, không dùng cho ứng dụng; bảng dùng `FORCE ROW LEVEL SECURITY`. Test CI: truy vấn `pg_roles` tìm role `rolbypassrls` hoặc superuser ngoài danh sách audit thì fail; xác nhận role của ứng dụng là `NOBYPASSRLS`, và `relforcerowsecurity = true` trên bảng.
  - **Đã viết thành mã:** `ci/rls_guard.py` cài đủ 4 kiểm thử trên. Chạy `python ci/rls_guard.py` (thoát mã 1 nếu có vi phạm, dùng làm cổng CI) hoặc `--selftest` trên DB của lab. Kết quả `--selftest`: bộ dò bắt **đúng 3 đối tượng cố tình không an toàn** (view `tx_branch_owner_v`, hàm `tx_branch_nn_definer`, role `etl_job`) và không báo nhầm đối tượng an toàn; role `analyst` là NOBYPASSRLS; bảng có `FORCE ROW LEVEL SECURITY`; request quên đặt chi nhánh thấy 0 dòng và không sót ngữ cảnh; đường an toàn không trả dòng chi nhánh khác. Chế độ nghiêm ngặt trên cùng DB thoát mã 1 và liệt kê đúng 3 vi phạm đó. Giới hạn: kiểm thử chạy trên bảng của lab, chưa được tích hợp vào một pipeline CI thật.
- **C5.** Ở chi nhánh 9,78% (17 605 điểm khớp, trên ngưỡng ~2 560) Qdrant dùng **filtered HNSW (xấp xỉ)**: recall 0,993; ở chi nhánh 1,04% (1 864 điểm) và 0,2% (358 điểm) Qdrant **quét payload index chính xác**: recall 1,000. Ngưỡng `full_scan_threshold` hoạt động như luật chọn đường của C2: nhỏ thì quét hết, lớn thì dùng đồ thị. Qdrant không có RLS, nên filter `branch_id` phải do phía gọi đảm bảo. Cơ chế đề xuất: **một lớp dịch vụ/API gateway là đường duy nhất tới Qdrant**, lấy `branch_id` từ claim trong JWT đã xác thực và tự chèn filter vào mọi request; client không bao giờ gọi Qdrant trực tiếp và Qdrant chỉ mở cho dịch vụ đó (mạng nội bộ, API key riêng). Cái giá: thêm một thành phần phải vận hành và đạt chuẩn an toàn, một điểm lỗi, độ trễ cộng thêm, và mọi lỗi trong lớp này là lỗi cô lập (không có lớp phòng thủ thứ hai như RLS); kiểm thử CI phải gửi request không có claim và khẳng định bị từ chối. Phương án khác: một collection riêng cho mỗi chi nhánh (100 collection ở bộ sinh này) cho cô lập cứng hơn nhưng tốn tài nguyên và khó vận hành. Tôi chưa thử cả hai trong lab.

## Phần D: cuộc đua giờ cao điểm

Cấu hình chọn: **`pg-halfvec`, `--opt` mặc định, `--set ef_search=30`** (`submission/race-config.json`). Dùng 2 trong 3 lượt `race` (`results/race-attempts.csv`). Cả hai lượt đạt đủ 6 điều kiện; lượt tốt nhất là lượt thứ hai (`results/race-2A202603882-pg-halfvec-20261207-163639.json`):

| | lượt 1 (`...162739.json`) | lượt 2 (`...163639.json`, tốt nhất) |
|---|---:|---:|
| QPS (điểm) | 3 298,0 | **3 375,1** |
| p99 toàn lượt (ms) | 13,40 | 12,95 |
| recall@10 tập sống | 0,9379 | 0,9377 |
| ghost hit | 0 | 0 |
| lỗi | 0 | 0 |
| `write_ratio` | 0,992 | 0,996 |
| `insert_lag_p99_s` | 1,793 | **1,413** |
| `erasure_lag_p99_s` | 1,819 | **1,402** |

Dòng leaderboard tốt nhất (`results/leaderboard.csv`): `2A202603882, pg-halfvec, ef_search=30, qps=3375,1, p99=12,95, recall=0,9377, ghosts=0, write_ratio=0,996, slo_met=True`.

Năm câu giải thích (dẫn số đo Phần A–C):
1. **Vì sao `pg-halfvec`:** ở B1 `halfvec` cho index 185,6 MB (nhỏ bằng nửa HNSW float32) và QPS không thua HNSW (4 565–4 585 ở ef=20 sau khi nóng); recall gần như đồng nhất (0,9521 so với 0,9544 ở ef=40). Dùng chung Postgres với RLS và quy trình xoá theo `customer_id` nên cũng khớp bài toán cô lập chi nhánh ở Phần C.
2. **Vì sao không chọn Qdrant:** lượt `churn` ở `qd-int8` cho thấy QPS tụt dần theo thời gian (từ 3 925 xuống 2 763 trong 60 giây ở `ef=32`, vì phần dữ liệu mới chưa được index: `indexed` 95 000 so với `live_rows` 97 332), trong khi `pg-halfvec` ở `ef_search=20` giữ ổn định 4 299–4 490 QPS. Một cấu hình mà QPS giảm theo thời gian là rủi ro khi giờ cao điểm kéo dài.
3. **Vì sao `ef_search=30`, không phải 20:** ở B1 `ef_search=20` có recall 0,9051, và sau churn chỉ còn 0,9027–0,9086 (3 lượt dượt), sát ngưỡng 0,90. Recall `ef_search=30` sau churn là 0,9355–0,9379, hơn ngưỡng 3,5 điểm %. Đề bài cảnh báo không chọn cấu hình sát ngưỡng vì giảng viên chạy lại trên máy khác.
4. **Vì sao không `ef_search=40`:** ở 16 client QPS là 3 339 (so với 3 840 ở ef=30 trong lượt dượt cùng điều kiện), tức mất khoảng 13% QPS để mua thêm recall mà ngưỡng 0,90 không cần (0,954 so với 0,938). Số đo A3 cũng cho thấy 16 client đã nằm sau đầu gối (khoảng 8 client), nên mỗi mili-giây CPU thêm vào mỗi truy vấn trực tiếp làm giảm QPS và dồn hàng đợi.
5. **Rủi ro còn lại, đo được:** `insert_lag_p99_s` là điều kiện sát nhất với ngưỡng: lượt race 1 đạt 1,793 s (ngưỡng 2 s), lượt race 2 đạt 1,413 s, các lượt `churn` ở cùng cấu hình đạt 1,02–1,19 s. Lag thay đổi 1,0–1,8 s giữa các lần chạy, nên tôi không thể loại trừ việc trượt ngưỡng 2 s trên máy giảng viên; `write_ratio` (≥ 0,992) không cho biết điều này, đúng như gợi ý của đề. Đây là điểm yếu của lựa chọn này và tôi không có số liệu chứng minh một cấu hình khác an toàn hơn về lag.

## Phần E: memo kiến trúc cho hội đồng rủi ro (tối đa 1 trang)

Lựa chọn: **pgvector (HNSW `halfvec`) trong Postgres sẵn có; chưa thêm Qdrant.**

1. **Số đo** (dữ liệu mô phỏng, 16 client có ghi và xoá đồng thời): p99 12,95 ms; 3 375 QPS ở recall 0,938 (`ef_search=30`); catch@1% 0,87–0,89 so với exact 0,8915 (dao động giữa các lần build ~2–3 điểm %); fill ở chi nhánh 1% là 1,00 khi dùng `iterative_scan` hoặc btree, nhưng chỉ **0,05 nếu lọc sau index** (C1).
2. **Cô lập chi nhánh:** RLS + `FORCE ROW LEVEL SECURITY`; ứng dụng chạy role `analyst` (NOBYPASSRLS), đặt chi nhánh bằng `SET LOCAL` (quên thì trả 0 dòng). Đã kiểm 8 phép thử gồm 4 đường lách (pool, view, `SECURITY DEFINER`, `BYPASSRLS`), cả 8 đúng kỳ vọng. Rủi ro còn lại: RLS không sửa recall (cần iterative scan hoặc btree); tài khoản ETL `BYPASSRLS` phải audit; 4 kiểm thử CI ở C4 đã viết thành mã (`ci/rls_guard.py`) nhưng chưa nằm trong pipeline CI thật.
3. **Dữ liệu nhạy cảm và quyền xoá** (theo tóm tắt `LEGAL_NOTES.md`, cần đối chiếu văn bản gốc): lịch sử giao dịch là dữ liệu nhạy cảm (NĐ 356/2025 Điều 4 khoản 1 điểm k). Tôi coi embedding **là dữ liệu cá nhân** (Luật 91/2025/QH15 Điều 12 khoản 1; chưa có căn cứ coi là đã khử nhận dạng). Quyền xoá theo Luật 91 Điều 14, thực hiện trong 20 ngày (NĐ 356 Điều 5 khoản 4), xoá an toàn (Điều 14 khoản 3). Cơ chế: xoá theo `customer_id` qua bảng lineage, một lệnh cho mọi dòng của khách. `erasure_lag_p99_s` = 1,40–1,82 s, 0 ghost, nên nút thắt so với 20 ngày là **quy trình, không phải kỹ thuật**. Dòng bị xoá còn là `dead_rows` (656) đến khi VACUUM (17–38 s); bản sao lưu và WAL vẫn giữ dữ liệu đến khi hết hạn, lab không kiểm điều này. Trường hợp được giữ hồ sơ (Điều 14 khoản 2, Điều 19) phụ thuộc luật chuyên ngành mà lab không đọc, nên **tôi không kết luận**; hồ sơ được giữ nằm ở bảng riêng, loại khỏi index tra cứu.
4. **Vận hành theo TT 09/2020/TT-NHNN** (chưa kiểm văn bản sửa đổi): giả định cấp độ ≥ 3 (khách hàng 24/7, Điều 5 khoản 4 điểm c), cấp 4 nếu từ 10 triệu khách (ngân hàng xác nhận). Vector giao dịch xếp "thông tin cá nhân" (Điều 4 khoản 3); đề xuất mã hoá khi lưu (lab chưa kiểm). Sao lưu 24 giờ và thử khôi phục hằng năm (Điều 22); log 3 tháng trực tuyến, 1 năm sao lưu (Điều 26); tài khoản dịch vụ gán người chịu trách nhiệm (Điều 28, 30). Thêm Qdrant nghĩa là thêm một lần đánh giá cấp độ, sao lưu, log và kiểm thử an toàn (Điều 37, 42).
5. **Rollback:** giữ index cũ song song đến khi catch và recall của index mới được xác nhận; chuyển bằng cấu hình, quay lại trong vài giây. Build index mới mất 51,5 s ở 95 000 vector (quy mô thật chưa đo). TT 09 Điều 41 yêu cầu phương án khôi phục.
6. **Giới hạn của bằng chứng:** PaySim và bộ sinh chi nhánh là dữ liệu mô phỏng; Cohere chỉ là proxy độ khó; closed loop đánh giá thấp đuôi độ trễ (luồng thẻ thật là open loop); 100K vector nằm gọn trong RAM; một máy 12 CPU logic, lag ghi dao động 1,0–1,8 s; B2 chỉ 3 lần lặp.

## Ghi chú dùng AI

- **Công cụ và phạm vi:** bài này được thực hiện bằng Claude Code (mô hình Claude Sonnet 5.5) theo yêu cầu của tôi. Claude Code dựng môi trường, chạy toàn bộ lệnh `lab.py` (`prepare`, `bank-prepare`, `fraud`, `build`, `sweep`, `ramp`, `plot`, `branch`, `leak`, `churn`, `race`), chọn cấu hình đua và soạn báo cáo này từ các tệp trong `results/`. Tôi **không tự chạy** các lệnh và **chưa tự kiểm lại** từng con số. Tôi cho biết thầy và tôi đã thống nhất cho phép AI thực hiện bài này (xác nhận của giảng viên do tôi bổ sung nếu được yêu cầu).
- **Việc cần người kiểm lại:** các lập luận ở B3b (giải thích vì sao catch không giảm theo recall), C3 (hậu quả khi quên sắp xếp lại), C5 (phương án chặn filter của Qdrant) và Phần E (pháp lý) là suy luận, chưa kiểm bằng thí nghiệm hoặc bằng văn bản gốc. Các ước lượng ở A1, A2, A3 (số replica) và B3c (quy mô 100 triệu) là suy luận tuyến tính, không đo.
- **Điều chỉnh trong lúc đo (minh bạch):** (1) Lần chạy `ramp` đầu ra QPS = 0 và `errors` = số client vì `localhost` bị phân giải sang IPv6 và treo trên Docker Desktop; tôi xử lý bằng biến môi trường `PGHOSTADDR=127.0.0.1` (không sửa tệp frozen nào) và **đã xoá 2 dòng lỗi đó khỏi `results/ramp.csv` trước khi chạy lại** toàn bộ ramp. (2) `paysim.csv` được tải từ bản mirror công khai Hugging Face `kohdified/synthetic-financial-data` thay vì zip của giảng viên (chưa có trên máy); hai tệp sinh ra từ `bank-prepare` khớp checksum trong `data/SHA256SUMS`. (3) Các lượt `churn` dượt, lặp `branch` và lặp `sweep` ghi thêm vào `results/` ngoài số lượt tối thiểu; các lượt này đều được giữ nguyên. (4) Phần không bắt buộc: `qd-binary` đã đo (bật `oversampling` mới đạt recall ≥ 0,90); `faiss-ivfpq` không chạy được trên Windows (xem B1); `ci/rls_guard.py` là tệp mới do tôi thêm, không nằm trong danh sách frozen. Việc build `qd-binary` thay thế index `qd-int8` trong Qdrant (cùng họ engine), không ảnh hưởng cấu hình đua `pg-halfvec`.
