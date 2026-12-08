# Phase 3 MVP — Definition of Done (DoD)

Version: v0.1 — DRAFT / TV1 REVIEW REQUIRED
Purpose: checklist tự kiểm chứng trước bàn giao cho TV1; áp dụng sau khi được chấp nhận.
Scope: cả 5 thành viên, các delivery implementation (I) và verification/design/release (V).

Nguồn: [MVP README](README.md) §§2–7, 10, [Issue #189](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189), handoff từng owner và reference #95 đã pin trong README. Khi cần chi tiết, tra đúng acceptance/contract được tham chiếu và nguồn normative đang áp dụng. DoD không thay thế yêu cầu, review policy, dependency, G1–G6, G-RC1..8 hoặc cấp quyền runtime. Không thêm delivery hay giảm acceptance.

## 1. Cách sử dụng

- Owner tự kiểm chứng mỗi delivery hoặc phần bàn giao độc lập đã được TV1 cho phép; không lập file báo cáo riêng cho mỗi PR.
- Giao diện, API và chức năng có thể code song song theo frozen contract; fixture chỉ chứng minh phần cô lập. Không landing khi còn thiếu predecessor bắt buộc.
- Một delivery có thể có nhiều PR hợp lý nhưng phải giữ lịch sử và traceability; tránh PR quá nhỏ chỉ để báo cáo, không tạo stacked branch ngoài quy định.
- Chỉ chạy checklist chung và mục chuyên biệt có liên quan. Điều kiện acceptance chi tiết lấy từ README §10, Issue #189 và reference; không lặp toàn bộ test matrix tại đây.
- Kết quả của owner là self-verification, không phải independent review, acceptance, activation hoặc quyền tự merge.

## 2. Checklist chung — trước khi bàn giao

### 2.1 Scope, implementation và self-review
- [ ] Đúng delivery/legacy IDs, revision baseline, phạm vi được giao, dependency và contract đã chốt; không bỏ chức năng bắt buộc.
- [ ] Tái sử dụng implementation hiện có; không tạo service, schema, adapter, abstraction hoặc workflow dư thừa. TV2 giữ migration lane.
- [ ] Code xử lý happy path và các lỗi/biên liên quan; không còn placeholder, TODO bắt buộc, dead control hoặc mock trên đường chạy thực tế được tuyên bố hoàn chỉnh.
- [ ] Tự đọc toàn bộ diff: API/ABI/DDL/port tương thích, không sửa ngoài phạm vi, không bỏ validation, không vô hiệu hóa test để đạt PASS.
- [ ] Kiểm tra quyền, ownership, input, secret/log redaction và failure behavior có liên quan. Không commit secret, dữ liệu cá nhân hoặc bằng chứng riêng tư.
- [ ] Cập nhật tài liệu interface, config, migration/runbook khi hành vi thay đổi; ghi cách rollback/forward-fix và giới hạn phục hồi phù hợp. Không tự ý downgrade dữ liệu hay đảo giao dịch chain đã finalized.

### 2.2 Kiểm thử và evidence
- [ ] Test-first cho hành vi mới/sửa lỗi theo chính sách; có regression tái hiện lỗi khi thích hợp. Mỗi legacy ID có test/oracle/evidence hoặc chỉ rõ checkpoint tích hợp còn thiếu.
- [ ] Chạy focused suite và lint/typecheck/build liên quan trong quá trình code; chạy các regression bị ảnh hưởng và suite bắt buộc tại revision bàn giao.
- [ ] Positive, negative, boundary và failure/retry/race tests theo rủi ro thực tế; kiểm tra invariant bằng trạng thái/side effect, không chỉ status code hay số test.
- [ ] Test dùng fixture phù hợp; khi acceptance yêu cầu native PostgreSQL/real roles, Anvil, S3, Compose hoặc browser thật, dùng môi trường thật được phép. Không thay real evidence bằng mock.
- [ ] Evidence ghi exact HEAD/base, tested commit/tree nếu dùng trial merge, môi trường/profile, lệnh hoặc CI run, PASS/FAIL/NOT_RUN/BLOCKED/ERROR và case liên quan. Không lấy log cũ gán cho source mới.
- [ ] Required checks và independent review/ACK theo chính sách đang áp dụng; đánh giá tương thích với main hiện tại. Sau commit mới, kiểm tra lại evidence/review bị ảnh hưởng.
- [ ] Không còn lỗi blocking trong phạm vi tuyên bố hoàn thành. Lỗi ngoài phạm vi phải ghi owner/impact và gate bị chặn; không tự waiver mandatory case.
- [ ] Bàn giao một lần trong PR hoặc #189; TV1 quyết định landing/acceptance, không tạo PR chỉ để nộp báo cáo.

## 3. Mức kiểm chứng theo rủi ro

Class tối thiểu lấy từ README §4; phân loại lại theo diff thực tế và dùng mức cao nhất khi gộp. L1* giữ yêu cầu independent evidence/reviewer liên quan. Bảng này bổ sung cách chọn test, không hạ review class.

| Phạm vi thay đổi | Kiểm chứng phù hợp ngoài checklist chung |
|---|---|
| L0 / tài liệu | Nội dung, link, traceability, không đổi normative/scope ngoài phê duyệt; kiểm tra bắt buộc. |
| L1 / thay đổi cục bộ | Focused unit/regression, build/lint liên quan; browser hoặc API smoke nếu có thay đổi hành vi. |
| L2 / interface, integration, operation | Contract/integration test, negative access, compatibility, failure/retry, môi trường thực liên quan; ACK khi boundary thay đổi. |
| L3 / money, security, transaction, runtime | Invariant, native role/lock/race, duplicate/replay/unknown outcome, failure recovery và độc lập kiểm chứng theo contract/acceptance. |

Trong lúc code ưu tiên phản hồi nhanh. Full CI và specialized concurrency thực hiện theo workflow/gate đang có tại mốc landing, không bỏ required checks. Fast CI chỉ được áp dụng theo thay đổi pipeline đã chấp nhận; DoD không tự sửa trigger hay quyền merge.

## 4. Kiểm chứng chuyên biệt theo owner

Chỉ kiểm mục thuộc delivery đang bàn giao. Domain acceptance cuối kỳ chạy khi composition và authorization tương ứng sẵn sàng.

### TV1 — System Integration (A)
- [ ] A-BASE/A-SUP: exact P2 baseline, supervisor/lifecycle, bounded capacity và drain/shutdown/recovery.
- [ ] A-RPC/A-RELAY/A-IDX/A-RUN: chain/config đúng môi trường; nonce/action idempotency, persist signed bytes, unknown send/COMMIT, canonical finality/reorg/quarantine, retry và không RPC/S3 I/O dưới DB lock.
- [ ] A-UI/A-ADMIN: shared Foxism shell, route/role, Admin read-only, projection/health đúng dữ liệu; không fake metrics hoặc stale cross-account.
- [ ] A-OPS/A-COMP: health/log/metrics, CI artifact provenance, real composition và actual dependencies; tách G4 verification với activation.
- [ ] A-ACC/A-RC: hệ thống thực, domain acceptance, performance/recovery/restore/rollback đúng oracle, exact RC manifest và G5 sign-off theo §7 README.

### TV2 — Database & Storage (B)
- [ ] B-BASE/B-DIS-SCHEMA/B-FIN-SCHEMA: migration ancestry và upgrade thật, real login/grants/negative role, schema/guard/port tương thích; không cấp quyền rộng.
- [ ] B-DIS/B-ADMIT/B-SETTLE: native PG lock order, FIFO/capacity, exactly-once admission/terminal/obligation, unknown COMMIT, dispute cutoff/OPEN hold, correction/reputation; không double transfer/release.
- [ ] B-S3/B-STORE: actual pinned SeaweedFS compatibility, private ACL, quota, digest/immutable pin, concurrent lifecycle/delete/orphan/restart; không dùng public bucket thay private store.
- [ ] B-CLEAN/B-ACC: retention 23d và OPEN hold, lifetime reputation không giảm do purge, restore phối hợp DB+S3 và real-role/race evidence đúng test scope.

### TV3 — Security & Blockchain (C)
- [ ] C-ABI/C-TOKEN: versioned ABI/event/role manifest, Foundry build/unit/fuzz/invariant/static theo scope, token cap/registry/least privilege; frozen vectors bàn giao consumer.
- [ ] C-WALLET/C-FAUCET: nonce/challenge one-use, expiry/domain/chain/account, consent, replay/wrong chain và atomic cooldown/cap; không lộ key.
- [ ] C-ESCROW/C-ANCHOR/C-COMPARE: EIP-712/amount, conservation, safe exits/refund/payout, duplicate/reentrancy/role guards; exact V1 commitment và scoped oracle, không lộ receipt/raw private proof.
- [ ] C-PREFLIGHT/C-ACC: golden vectors, real Anvil và approved Sepolia rehearsal theo gate; finality/reorg/role boundaries, không mainnet hoặc real-value payment.

### TV4 — Marketplace & Resource (D)
- [ ] D-BASE/D-PRICE: FIFO/regression; integer base-unit price, boundary/overflow, version và không dùng float cho tiền.
- [ ] D-LIST/D-QUOTE/D-CATALOG: provider ownership/readiness, PAUSED, stale listing/version, quote expiry và payer/payee snapshot; quote không phải admission; catalog/reputation đúng projection.
- [ ] D-UI: Marketplace/Provider/Network routes, form, button, error/loading/empty/stale states; dùng shared Foxism component và chính sách browser bên dưới.
- [ ] D-ACC: browser E2E, listing/quote/admission races và performance handoff đúng oracle trên accepted composition.

### TV5 — Jobs & Worker (E)
- [ ] E-BASE/E-JOB: preserve Scheduler→Simulator→signed V1 callback→Finalization; retry/restart/cache/deadline, QUEUED-only cancel, immutable receipt/report, no duplicate effect; không tạo verifier hay settlement owner thứ hai.
- [ ] E-ATTACH/E-INTENT: ownership/immutable digest, quote/fund/bind/admit đúng finalized BOUND và DB deadline; late fund/abort/refund, idempotency, không unfunded admission.
- [ ] E-DIS: dispute unique/eligible/owner, cutoff/OPEN/effective projection; không tự thay adjudicator hoặc settlement contract.
- [ ] E-UI/E-HISTORY: Client wallet/fund/job/storage/dispute/history, đúng trạng thái thực và role, dùng shared Foxism component và chính sách browser bên dưới.
- [ ] E-ACC: real Client E2E từ wallet/faucet đến job/result, cancel/refund, dispute/settlement/anchor và history; negative access/error trên accepted composition.

### Khi delivery có UI (TV1/TV4/TV5; TV3 wallet nếu liên quan)
- [ ] Kiểm route/deep link, login/logout/role, thao tác/form/keyboard, trạng thái loading/empty/error/pending/offline/stale; dữ liệu thực, không fake progress/finality.
- [ ] Test frontend, typecheck, production build; screenshot/kiểm thủ công browser theo scope. U01 acceptance: 1440/768/390, reflow 320 CSS px, 44px primary controls, accessibility WCAG 2.2 AA target, approved browser/wallet/asset provenance.
- [ ] Fixture QA chỉ VERIFIED_ISOLATED, không thay actual browser/API E2E hoặc backend RBAC. Chức năng chưa nối backend phải ghi rõ chưa hoàn thành và không tạo thao tác giả thành công.

## 5. Mẫu bàn giao gọn (PR body hoặc comment #189)

```text
Delivery / legacy IDs:
Scope hoàn thành / chưa hoàn thành:
PR / HEAD / base / tested commit-tree (nếu có):
Test + oracle/acceptance IDs + kết quả + link evidence:
Contract/dependency/review class / ACK còn thiếu:
Blocker / owner / rollback boundary:
Đề nghị trạng thái: READY_FOR_REVIEW | VERIFIED_ISOLATED | BLOCKED_LANDING
```

Không chép toàn bộ checklist vào từng comment; chỉ ghi kết quả và evidence. Với V không sửa source, dùng exact revision và link evidence, không bắt buộc mở PR riêng nếu policy cho phép. Chỉ ghi N/A có lý do phù hợp scope; mandatory case chưa chạy phải là NOT_RUN/BLOCKED, không phải PASS.

## 6. Khi nào thực sự hoàn thành?

| Trạng thái | Điều kiện |
|---|---|
| READY_FOR_REVIEW | Owner tự review, kiểm chứng phần được giao và bàn giao evidence; chưa phải approval. |
| VERIFIED_ISOLATED | Phần được phép đã kiểm chứng cô lập; dependency/real integration còn thiếu được ghi rõ. |
| BLOCKED_LANDING | Còn required dependency, review, CI, evidence hoặc finding; không merge delivery. |
| INTEGRATED | Landing được phép; exact merge/main evidence và post-merge checks được kiểm tra, fix nếu regression. |
| ACCEPTED | TV1 xác nhận đủ phạm vi delivery, required test/ACK/review và acceptance liên quan; tick #189. |

Nếu một delivery gồm nhiều legacy ID, chỉ tick khi toàn bộ ID đủ evidence tương ứng; phần đã merge không tự động thành ACCEPTED. Không yêu cầu domain/final RC acceptance chưa đến mốc như điều kiện tự kiểm chứng cô lập; các gate bắt buộc của delivery vẫn giữ nguyên.

**Đóng Phase 3:** 46 delivery được chấp nhận và tất cả G-RC1..8/G5 đạt trên exact RC: 30 FR/37 NFR, IF01..12, 24 system/30 specialist groups, mandatory real E2E, security, performance, restore/rollback và artifact sign-off. Phase 4 chỉ deploy exact accepted RC sau G6. DoD PASS của một PR không thay thế những điều kiện này.
