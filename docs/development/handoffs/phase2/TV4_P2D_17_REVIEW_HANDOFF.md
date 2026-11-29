# TV4-P2D-17 — Phase 2D review handoff

Snapshot last refreshed on 2026-11-29 14:49 +07:00 (Asia/Bangkok). Use this index for one coordinated review round while keeping changes and follow-up commits on their task branches. The SHA identifies the evidence reviewed here. Check the current head before posting a review or counting CI and approvals. An independent review or owner ACK remains scoped to its diff and revision.

All counts below are author/branch-local evidence unless a CI link is attached. They are not directly comparable across different selected suites, and none is Phase 2 PostgreSQL race or E2E evidence. New heads require fresh exact-head CI before merge.

## Review queue

| Task | Draft and source | Evidence already available | Outstanding acceptance |
|---|---|---|---|
| P2D-07 | [#64](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/64) `b54480b` | 27 focused, 872 backend passed, 372 skipped. [CI PASS](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46031890531). TV1 technical findings closed. | Independent review and separate merge decision. |
| P2D-08 | [#76](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/76) `52d05ef` | 9 focused tests pass after gate-precedence clarification. | Real TX-ALLOCATE and D-IF-01/02. Stacked on #64, final main-target CI pending. |
| P2D-09 | [#77](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/77) `fdb97c1` | 9 focused tests pass after no-write ordering clarification. | Concrete TV2 outcomes and real reconciliation. Stacked on #64, final main-target CI pending. |
| P2D-10 | [#75](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/75) `65ea511` | 60 focused tests pass; sorted/unique snapshot validation added. Historical CI link predates this head. | D-IF-03/04, TV2 read-port ACK, SQL scan and TV1 runtime integration. |
| P2D-11 | [#78](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/78) `3390754` | 4 focused Phase 1 guard tests pass after fixture-plan revision. Historical CI link predates this head. | Valid readiness and two-key negative controls are specified; real races remain NOT_RUN. |
| P2D-12 | [#79](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/79) `34c53e4` | 16 snapshot-oracle tests pass. Historical CI link predates this head. | Valid readiness fixture and real contention/lock evidence remain NOT_RUN. |
| P2D-13 | [#80](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/80) `b87388e` | 11 assertion fixture tests pass. | TV1/TV2 Outbox + TV5 dispatch behavior; stale-result contract decision and D-19 repair still gated. |
| P2D-14 | [#81](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/81) `76f0425` | Docs-only rotation/expiry test plan; tests NOT_RUN. | R2/D-18 provisioning grants, TV1/TV2/TV3/TV5 readiness wiring, `D-IF-07`, rollback procedure and native-role fixtures. |
| P2D-15 | [#82](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/82) `cbc4e01` | 104 focused policy/property tests pass. | Stacked on #64. Reconcile and run final main-target CI after that base lands. |
| P2D-16 | [#83](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/83) `9618df2` | 17 setup checks pass; 1 real PostgreSQL check skipped/NOT_RUN. | Disposable native-role PostgreSQL 16, accepted migrations/grants, actual ports and Phase 2 E2E evidence. |

## Coordinated review and evidence closure

- **TV1:** review policy/runtime boundaries across #75, #80, #82 and #83, then coordinate the merges. Check #64 before retargeting #76, #77 and #82 to accepted main and obtaining fresh evidence. Check CI directly on the proposed final commits.
- **TV2:** agree the actual allocation port and `reconcile_allocation`, plus finalization/fallback settlement reconciliation through `reconcile_settlement`; review the native-role/race harness and proposed Outbox snapshots; confirm the accepted Alembic revision and privileges once available. [R1 #70](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/70) is not the TX-ALLOCATE implementation.
- **TV3/TV5:** review #81's signer controls and the source contract for expected Worker/key/fingerprint/expiry data. After that, apply the fixture controls to #78 and #79. TV5 also reviews Job and retry behavior in #79 and #80. [TV1's isolated Scheduler #62](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/62) and [Outbox #63](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/63) still need their own integration and review.
- **TV4:** accumulate review comments by task, fix each finding on its branch, and request re-review on the new SHA. Attach the exact integration tree, native role and revision evidence, run commands, CI links and any remaining BLOCKED/NOT_RUN cases once those tests are actually executed.

Live phase 2 race, DB and E2E evidence remains **NOT_RUN** for these preparations. Unit counts and Phase 1 CI do not certify allocation, stale-lease handling, key rotation or final release. Budgets, D-19/D-20 and unresolved port decisions follow their separate owner gates.

The saturation/liveness and end-to-end rows also depend on open Drafts [#61 bounded executor](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/61), [#66 cross-Job discovery reads](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/66), and [#87 Outbox executor adapter](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/87). Their current heads were refreshed on 2026-11-29; none is treated here as merged authority or completed integration evidence.
