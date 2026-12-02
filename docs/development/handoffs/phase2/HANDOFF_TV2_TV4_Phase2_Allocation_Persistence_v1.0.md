# HANDOFF bổ sung TV2 → TV4 — Phase 2 Allocation Persistence

**Phiên bản:** v1.0 — 2026-12-02 (+07:00)  
**Repository:** `SE2026-BC-04/gpu-resource-marketplace`  
**Baseline quan sát:** `main@3c379f6fcb9b50276c0e9fd1026ad2f7b3ede80f`  
**Điều phối:** TV1 `@thangSy221105`  
**DB Architecture Owner:** TV2 `@TranVu2005`  
**Allocation Delivery Owner đề xuất:** TV4 `@VietNguyen865`  
**Decision đề xuất:** `DEC-P2B-P2D-OWNERSHIP-01` — `PROPOSED / OWNER_ACK_PENDING / CODE_HOLD`.

> TV1 đã đồng ý về hướng phân công trong trao đổi ngày 02/12/2026. File này là dự thảo ghi nhận chuyển giao để đưa lên PR docs, không phải bằng chứng rằng TV2 đã ACK, coding gate đã mở hoặc runtime được phép kích hoạt. Sau khi merge tài liệu và có authorization riêng theo từng slice, phần phạm vi chuyển giao dưới đây mới thay thế giới hạn ownership cũ trong hai handoff. Không thay đổi các hợp đồng nghiệp vụ hoặc thẩm quyền kiến trúc.

## 1. Mục tiêu

TV4 đã landing các slice chuẩn bị P2D-07..17; P2D-08/11/12/13/14/16 vẫn còn acceptance thực tế. TV2 đã landing R1 schema (#70) và D-20 discovery-read design (#66), nhưng còn R2 grants, UoW foundation và nhiều transaction adapters. Chuyển việc triển khai Allocation Persistence cho TV4 để TV2 tập trung Outbox, Inbox và Finalization. Không tạo hai implementation cho cùng một port; không coi các test chuẩn bị đã merge là native acceptance PASS.

## 2. Phương án và quyết định

| Phương án | Nội dung | Đánh giá |
|---|---|---|
| A (đề xuất) | TV4 viết Listing discovery, TX-ALLOCATE và allocation reconciliation; TV2 giữ kiến trúc DB, shared UoW, ACL và kiểm định | Song song hóa đường găng, tận dụng FIFO/policy expertise |
| B | TV2 giữ toàn bộ SQL/UoW, TV4 chỉ test/review | Ít đổi ownership nhưng không giảm đáng kể tải implementation TV2 |

Chọn A khi TV1 ghi quyết định trên PR và TV2/TV4 ACK phạm vi. TV1 xác định change class theo change-control; đây là thay đổi phân công, không tự sửa schema/API/lock contract. Mọi thay đổi normative hoặc security/lock semantics ngoài contract đã chốt phải có CR L2 riêng trước code. Không tự hạ mức review do đổi người thực hiện.

## 3. Nguồn chuẩn và thứ tự ưu tiên

Đọc latest main và đối chiếu accepted normative deltas; dừng tại phần mâu thuẫn hoặc chưa chốt.

- [Handoff TV2](HANDOFF_TV2_Phase2B_v1.1.md), §2, §5–10.
- [Handoff TV4](HANDOFF_TV4_Phase2D_v1.1.md), §2, §4–11.
- [Handoff TV1](HANDOFF_TV1_Phase2A_v1.2.md).
- [Phase 2B](../../../architecture/phases/phase2/Phase_2B_v1.3.md), [Phase 2D](../../../architecture/phases/phase2/Phase_2D_v0.9.md), [Phase 2A](../../../architecture/phases/phase2/Phase_2A_v0.9.md), [Phase 2C](../../../architecture/phases/phase2/Phase_2C_v0.9.md), [Phase 2E](../../../architecture/phases/phase2/Phase_2E_v1.8.md).
- [UoW interfaces](tv2-p2b-precode/P2B_UOW_INTERFACES.md), đặc biệt B-IF-06, B-IF-09; B-IF-06R và B-IF-07A không thuộc phạm vi chuyển giao.
- [Role grants](tv2-p2b-precode/PHASE2_ROLE_GRANTS.md), [runtime budget](tv2-p2b-precode/RUNTIME_BUDGET.md), [test matrix](tv2-p2b-precode/P2B_TEST_MATRIX.md), [test isolation](tv2-p2b-precode/DB_TEST_ISOLATION.md), [decision register](tv2-p2b-precode/OPEN_DECISION_REGISTER.md).
- [TV4 landed evidence](TV4_P2D_17_REVIEW_HANDOFF.md), [database design](../../../design/database-design.md), [API contract](../../../design/api-contract.md), [test design](../../../design/test-design.md), [change-control](../../change-control.md), [team rules](../../team-contribution-rules.md), root `AGENTS.md`, `CONTRIBUTING.md`, ADR-002/003/004/005.

Không coi nhãn APPROVED_DESIGN_CONDITIONAL/PROPOSED_FOR_ACK trong tài liệu là quyền code; xác minh các ACK và quyết định exact revision đã được ghi nhận.

## 4. Ma trận chuyển giao — không trùng ownership

| Task gốc | Delivery sau khi handoff được duyệt | Quyền giữ lại / giới hạn |
|---|---|---|
| TV2-P2B-01..06 | TV2 | TV4 ACK phần Allocation, TV1 điều phối |
| TV2-P2B-07 — R1 schema | TV2 (đã landing #70) | Không sửa lại migration lịch sử |
| TV2-P2B-08 — R2 grants/guards | TV2 | TV4 cung cấp privilege requirements và test cases; không tự cấp quyền |
| TV2-P2B-09 — shared UoW | TV2 | TV4 sử dụng Session factory/error mapping/cleanup được ACK, không tạo framework UoW thứ hai |
| TV2-P2B-10 — TX-ALLOCATE | **TV4** | TV2 duyệt DB contract, SQL/locking, schema/grants; TV1/TV3/TV5 ACK phần liên quan |
| B-IF-06 — reconcile_allocation | **TV4** | Chỉ allocation, không chuyển reconcile_settlement hoặc Outbox reconciliation |
| Listing discovery read port (P2D-04/10) | **TV4** | TV2/TV1 xác nhận signature, ordering, bounded paging; không sửa policy runtime của TV1 |
| TV2-P2B-11 — Outbox claim/ACK/retry/repair | TV2 | TV4 chỉ INSERT immutable Outbox trong TX-ALLOCATE; không claim/update delivery |
| TV2-P2B-12/13 — Inbox ingress/discovery | TV2 | Không chuyển sang TV4 |
| TV2-P2B-14/15 — Finalize/fallback/reconcile_settlement | TV2 | TV5 giữ business policy; TV4 chỉ kiểm tra conservation trong acceptance |
| TV2-P2B-16 — native DB tests | Chia phạm vi | TV4 viết/chạy allocation races; TV2 giữ ACL, migration, UoW chung, Outbox/Inbox/settlement native tests |
| TV2-P2B-17 — DB handoff | TV2 | TV4 bàn giao allocation evidence để TV2 tổng hợp, không tự đóng toàn Phase 2B |
| TV1-P2A-08/11/12 — Manager wiring | TV1 | TV4 giao adapter và contract tests, hỗ trợ integration; TV1 sửa composition/executor/entrypoint |

TV4 có quyền sở hữu delivery code mới trong phạm vi được chuyển giao, không trở thành DB Architecture Owner. TV2 không viết implementation thứ hai cho TX-ALLOCATE trong nhánh riêng. Nếu TV2 đã có work-in-progress chưa push, hai bên inventory và chọn một source implementation trước khi phân công bắt đầu.

## 5. Task bổ sung TV4 — một task, một branch, một PR

Các mã 18–24 là mã đề xuất bổ sung cho registry hiện có; không tạo lại các task đã merge. Các path mới bên dưới là gợi ý, phải thống nhất với TV2 theo cấu trúc repo thật trước code.

| ID | Branch đề xuất | Deliverable / phạm vi | Dependency | Review đề xuất |
|---|---|---|---|---|
| P2D-18 | `feat/tv4-p2d-18-listing-discovery` | Read adapter trả immutable Listing locator/snapshot theo D-IF-03/04; bounded deterministic scan; không mutate hoặc lock FIFO head | Handoff + read-port ACK + native read grant | TV2, TV1 |
| P2D-19 | `feat/tv4-p2d-19-tx-allocate` | Một UoW TX-ALLOCATE theo B-IF-06, reuse pure FIFO policy, atomic reservation/graph | R2 + shared UoW + readiness contract ACK + coding gate | TV2, TV1; TV3/TV5 scoped ACK |
| P2D-20 | `feat/tv4-p2d-20-allocation-reconcile` | Read-only reconciliation 4 IDs; lost COMMIT ACK, terminal/released graph, unknown escalation | shared UoW + graph contract; integrate #19 trước landing nếu cần | TV2, TV5 |
| P2D-21 | `test/tv4-p2d-21-listing-allocation-races` | Native Pause/Resume/Resize/Hardware PATCH vs allocation, key rotation controls | #19, R2, native fixtures | TV2, TV1; TV3 readiness scope |
| P2D-22 | `test/tv4-p2d-22-job-allocation-races` | Native Cancel/Submit/two-Managers + commit uncertainty | #19/#20, native fixtures | TV2, TV5 |
| P2D-23 | `test/tv4-p2d-23-scheduler-port-acceptance` | Adapter handoff và actual-port contract/integration tests; TV1 owns wiring PR | #18–20, TV1 Scheduler composition, readiness producer | TV1, TV2 |
| P2D-24 | `test/tv4-p2d-24-scheduler-acceptance` | Fairness/saturation, bounded resources, native acceptance evidence | actual ports, measured/approved budgets, runtime acceptance gate | TV1, TV2 |

Task P2D-18 có thể đi trước R2 write grants nếu TV2 xác nhận read privileges đủ và gate đọc đã mở. P2D-19/20 có thể chuẩn bị test-first/thiết kế song song trong phạm vi được phép, nhưng không tạo shared UoW hoặc đóng băng DTO riêng. Native tests không chạy khi role/schema prerequisite chưa đạt. P2D-21/22 có thể triển khai song song sau dependency tương ứng. P2D-23/24 phải phối hợp TV1; chưa có runtime thì ghi BLOCKED, không tạo mock-only PASS thay thế.

## 6. Ranh giới file và chống xung đột

| Khu vực | Người thực hiện | Quy tắc |
|---|---|---|
| `backend/migrations/versions/`, domain schema, role/trigger SQL | TV2 | TV4 chỉ gửi finding/requirement, không sửa trực tiếp |
| Shared Session/UoW infrastructure và `repositories/commit_outcome.py` | TV2 | TV4 reuse API; thay đổi chung phải qua PR TV2 trước |
| `repositories/` — module allocation/discovery/reconciliation mới | TV4 | Tên file/symbol chốt tại preflight; gợi ý `allocation.py`, `allocation_discovery.py`, `allocation_reconciliation.py`, không tạo nếu đã tồn tại implementation tương đương |
| `manager/fifo_policy.py`, `allocation_outcome_policy.py`, `listing_scan_policy.py` | TV4 policy owner | Reuse code đã landing; thay đổi contract cần review, không copy policy vào SQL adapter |
| `manager/scheduler*.py`, `service.py`, `__main__.py`, executor | TV1 | TV4 không sửa runtime production wiring trừ task riêng được duyệt |
| `backend/tests/` — allocation-specific tests | TV4 | Reuse test support #78/#79/#83; shared fixture/conftest thay đổi qua TV2/TV1 ACK |
| Outbox/Inbox/settlement repositories | TV2 | TV4 không viết mutation ngoài allocation creation graph |
| Verifier, signer readiness, API auth/callback | TV3/TV1 | TV4 consume approved typed proof only |
| Simulator/Finalizer policy | TV5 | TV4 không đổi receipt, callback hoặc reputation semantics |

Trước code: TV2/TV4 lập danh sách actual paths, symbols, PR đang mở/WIP, owner và base SHA; nếu trùng file shared thì tách dependency PR hoặc chốt một tác giả. Không rebase/force-push nhánh người khác, không sửa closed source PR.

## 7. Contract bắt buộc — TX-ALLOCATE (B-IF-06)

Không mở lại các quyết định D-05/D-13 P1, D-18/E-C3 và G1. Khi exact text còn conditional hoặc ACK pending, xin xác nhận trước implementation tương ứng.

1. Manager thu proof `SignerReadiness(worker_id, key_id, public_key_fingerprint, proof_expires_at)` ngoài UoW; TV4 không tự viết G1 proof endpoint hoặc key registry provisioning. Không HTTP trong DB transaction.
2. Chọn stable UUIDv4 `attempt_id`, `event_id` trước statement đầu tiên và ngoài retry loop theo P1. Unlocked locator đọc Worker ID, lấy shared transaction Worker advisory lock theo D-18, rồi Listing lock và recheck Worker; tiếp theo real QUEUED FIFO head `ORDER BY enqueue_seq LIMIT 1 FOR UPDATE`. Không dùng `SKIP LOCKED` để vượt head. Giữ thứ tự và gate precedence của source B-IF-06, không tự quyết khi có mâu thuẫn giữa pseudocode và sáu bước.
3. Kiểm Listing ACTIVE, đúng Worker, đúng QUEUED head, đúng capacity. Chính xác một active Worker key và proof khớp key ID, fingerprint SHA-256 raw public key theo contract, Worker, expiry theo DB clock (`now < proof_expires_at`, equality hết hạn). Zero hoặc từ hai active keys trở lên fail closed. Không thêm partial unique active-key index. TTL/clock-domain/nonce/compromise policy còn gate riêng.
4. Dùng DB time `clock_timestamp()` theo approved lock/time contract; `started_at=t`, `finish_due_at=t+duration`, `hard_deadline_at=finish_due_at+120s`. Guard `allocated_gpu_count + requested <= total_gpu_count`; conditional Job update QUEUED→RUNNING đúng một row; insert Allocation, Attempt, Outbox trong một commit. Không thay `allocated_gpu_count` thành tên cột sai.
5. Immutable payload đúng 10 keys: `outbox_event_id`, `job_id`, `attempt_id`, `worker_id`, `listing_id`, `gpu_count`, `duration_seconds`, `simulation_input`, `finish_due_at`, `hard_deadline_at`; `simulation_input={"workload_profile":"demo-v1"}`. IDs/timestamps khớp durable columns; UTC RFC3339 6 fractional digits + Z theo source. Không oracle, seed, reference, token/key, arbitrary commands. TV1 owns canonical HTTP serialization.
6. Return typed `Allocated`, `Blocked(LISTING_NOT_ACTIVE/HEAD_DOES_NOT_FIT/SIGNER_NOT_READY)`, `Noop(NO_QUEUED_HEAD/LISTING_NOT_FOUND/LOCK_BUSY)` hoặc `CommitOutcomeUnknown` đúng B-IF-06. No-op commit/rollback/cleanup theo từng outcome trong source, return sau Session closed. `55P03` rollback/no writes; không head bypass; không suy timeout/cancellation là rollback. Không tự chọn retry numeric budgets.

Conservation: `0 <= allocated_gpu_count <= total_gpu_count`; counter bằng tổng GPU của ACTIVE Allocation cùng Listing. Một Listing, tối đa một Job, một transaction; failure trước commit không để partial RUNNING/graph/counter.

## 8. Allocation reconciliation — không retry mù

`reconcile_allocation(expected=(listing_id,job_id,attempt_id,event_id))` là fresh read, không mutation. So cả bốn expected IDs với complete graph Allocation/Attempt/Outbox theo B-IF-06.

- Complete graph đúng IDs: `AllocationCommitted`, kể cả Job đã COMPLETED/FAILED và Allocation RELEASED sau commit mất ACK.
- Whole graph absent + Job vẫn QUEUED: `AllocationNotCommitted`.
- Partial graph, mismatch IDs, Job đã advance nhưng không graph hoặc read chưa thể kết luận: `AllocationUnknown`/fault đúng approved taxonomy; escalate, không allocate lại.

TV1 quyết định bước tiếp theo từ typed outcome; TV4 không viết tự động retry hoặc recovery loop. `reconcile_settlement` của D-20 không nằm trong task này.

## 9. Test-first và nghiệm thu native

Reuse oracle và preparation đã landing từ #64/#100/#77/#75/#78/#79/#80/#81/#82/#83/#84. Lập mapping cụ thể tới P2D-TX/RACE/SCHED/DRT và P2B-DRT-18,24..29; đối chiếu test matrix hiện hành, không tự tạo mã acceptance thay thế.

| Nhóm | PASS oracle tối thiểu |
|---|---|
| FIFO/capacity | Head không fit chặn chính Listing, không xét Job sau; Listing khác vẫn tiến; exactly one graph và counter đúng |
| Read adapter | Bound, stable order, cursor wrap/restart theo contract; immutable detached data; no unintended writes |
| Listing races | Pause-first không allocate, Allocate-first giữ RUNNING; Resize/Hardware PATCH theo guards Phase1; Resume cho phép pass sau; conservation |
| Job races | Cancel-first vs Allocate-first gate bằng Listing lock; sau allocation commit Cancel 409 theo contract; Cancel lock timeout riêng không phải 409; two Managers không double reserve; Submit/replay tương thích Phase1 |
| Signer controls | Fresh matching proof; wrong Worker/key/fingerprint/expiry, equal expiry, 0/2+ active keys không write; native shared/exclusive ordering khi owner provisioning gate cho phép |
| Fault injection | Rollback trước commit; lost ACK sau commit; exact IDs, terminal/released complete graph; partial/mismatch fails closed; no blind retry |
| Outbox identity | Exactly ten payload keys, immutable ID/time/bytes contract; actual PAUSED retry và stale lease do TV2/TV1/TV5 cùng nghiệm thu khi ports sẵn sàng |
| Resource/fairness | Bounded scan/worker/connection use; unrelated Listing progress; no invented SLA; saturation và 736 VU profile chỉ khi approved integrated environment đủ điều kiện |

Native PostgreSQL 16 disposable, xác minh exact applied revision, role `current_user/session_user`, native `gpm_manager_app` và API role liên quan, không superuser/owner làm runtime actor. Dùng independent sessions, deterministic barriers và observer `pg_stat_activity`/`pg_blocking_pids` khi phù hợp; không sleep-only hoặc production test hook. Không chạy destructive tests trên persistent DB. Kiểm tra actual committed rows bằng session độc lập; test cả hai commit orders, rollback và timeout controls. Synthetic readiness fixture không chứng minh key provisioning security. Mọi test chưa chạy ghi NOT_RUN/BLOCKED.

## 10. Dependency graph và nhịp phối hợp

```mermaid
graph TD
  H[Docs handoff + TV2/TV4 ACK + TV1 decision] --> R[TV2 read-port ACK]
  H --> G[TV2 R2 grants + UoW foundation]
  R --> A18[P2D-18 Listing discovery]
  G --> A19[P2D-19 TX-ALLOCATE]
  S[TV1/TV3/TV5 readiness contract ACK] --> A19
  G --> A20[P2D-20 allocation reconcile]
  A19 --> A21[P2D-21 Listing races]
  A19 --> A22[P2D-22 Job races]
  A20 --> A22
  A18 --> A23[P2D-23 actual-port acceptance]
  A19 --> A23
  A20 --> A23
  W[TV1 actual Scheduler wiring + real readiness] --> A23
  A21 --> A24[P2D-24 fairness and acceptance]
  A22 --> A24
  A23 --> A24
  B[Approved budgets + native integrated runtime] --> A24
  G --> O[TV2 Outbox / Inbox / settlement work]
```

TV2 tiếp tục P2B-11..15 song song, tuân thủ dependencies riêng của từng port; không phải chờ TV4 hoàn tất acceptance mới viết các port độc lập. TV4 có thể review R2/shared UoW ngay và chuẩn bị test plan trước code gate. TV1 chốt các open decisions theo từng dependency, không chờ tất cả Phase 2 xong mới landing một slice an toàn.

## 11. Review, CI và Definition of Done

- Docs PR trước: đề xuất `docs/tv2-tv4-allocation-handoff`; chỉ file handoff (hoặc cross-reference chính thức được duyệt), không production code. TV2/TV4 ACK exact HEAD, TV1 xác nhận decision và change class, applicable human review theo team rules.
- Coding gate riêng mỗi slice: actual source/consumer SHA, file owner, accepted interface, privilege/revision prerequisite, explicit scope và reviewers. Contract thay đổi L2 phải review design trước code.
- Mỗi PR: RED/GREEN test evidence nếu khả thi, focused/full relevant regression, diff check, actual test counts, exact HEAD/tree, source/consumer ACK. Dùng `ci-cd.yml` và `test-concurrency.yml`; Required technical quality gate PASS, concurrency phù hợp scope. Không tạo workflow mới hoặc bypass audit/branch protection.
- Independent human review theo class/risk: L1 tối thiểu một, L2 tối thiểu hai; TV2 là reviewer bắt buộc cho SQL/UoW theo đề xuất phân công. AI-assisted comment không phải human approval; không self-approve/self-merge. TV1 quyết định landing riêng, không auto merge.
- Một task có thể landing khi đủ scoped gate; full acceptance P2D-16/17 và P2B-16/17 chỉ đóng sau actual native evidence. Không kích hoạt default Manager loops/production DB/registry/deployment từ handoff này.

## 12. Mẫu báo cáo mỗi PR

```text
Task / original task mapping:
Owner / independent reviewer(s):
Authorization / accepted contracts / producer-consumer ACK:
Base SHA / HEAD SHA / tree SHA:
Changed paths / shared-file coordination:
Native DB revision / roles / disposable proof:
RED / GREEN / focused / full regression:
CI run URLs / exact tested tree / concurrency repetitions:
Acceptance IDs / PASS / FAIL / SKIPPED / NOT_RUN / BLOCKED:
Open decisions / dependency / security gate:
Review disposition / requested landing decision:
```

## 13. Biên bản phê duyệt (điền trên PR, không tự suy diễn)

| Người | Xác nhận cần ghi nhận | Trạng thái |
|---|---|---|
| TV2 | Không có duplicate Allocation WIP hoặc đã thống nhất chuyển giao; R2/shared UoW/ACL giữ tại TV2; ACK interfaces/path split | PENDING |
| TV4 | Nhận ownership implementation và native tests, không vượt scope; xác nhận dependency/branch plan | PENDING |
| TV1 | Chọn phương án A; chốt change class, effective handoff revision, reviewer và coding gate từng slice | PENDING formal record |
| TV3/TV5 | ACK exact readiness, Job/Attempt/Outbox identity và impacted contracts theo slice | PENDING khi áp dụng |

**Kết quả mong muốn:** TV4 phụ trách delivery Allocation Persistence; TV2 tập trung DB foundation và các transaction còn lại; TV1 tích hợp Scheduler và nghiệm thu toàn hệ thống. Không thay đổi MVP, SRS/ADR, public API, wire format, schema, lock order, security policy, retention hoặc resource budgets bằng tài liệu phân công này.
