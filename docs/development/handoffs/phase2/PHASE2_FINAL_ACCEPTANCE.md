# Phase 2 Final Acceptance

**Snapshot:** 2026-12-03

**Evidence baseline:** GitHub main at 787401cd25efcdcee6e00f95502282cf920b4899, tree 99c4bdce1a1232f781b734d330a20cd8d9f5c8f6

**Preparation branch:** docs/tv1-phase2-final-acceptance

**Disposition:** Phase 2 acceptance is **not complete**. Gate A, Gate B, native integration, and activation remain on HOLD.

### Official D01–D05 closeout

TV1 accepted D01–D05=A in [PR #143 comment #7372707971](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/143#issuecomment-7372707971), recorded against `PHASE2_REMAINING_DECISIONS.md` at `d51ec16686d1286bff2dc4ff5496334dcb8170ae` after checking main `3235775ffd314bac066f9f484d2e90b3fd0396b3`. This accepts the scoped designs and authorizes the specified test-first implementation work. It does not establish implementation or acceptance evidence, approve production parameters, close Gate A/B, authorize production wiring, or activate runtime. Preserve all existing PENDING_PARAMS and activation HOLDs.

This document consolidates the accepted Phase 2 architecture/handoffs, current mainline history, exact PR evidence, and the latest TV1 decisions. It does not re-review accepted implementation source. A merged PR is recorded as provenance, never as proof that its requirement passed.

## Evidence rules and current baseline

Use the status for the row's stated scope only:

- **PASS** means the named isolated contract or test evidence passed at the cited revision. It does not imply end-to-end Phase 2 acceptance.
- **BLOCKED** means an identified implementation, owner, gate, or environment dependency prevents the required acceptance check.
- **NOT_RUN** means no actual test evidence was found for that requirement. A skipped, xfailed, or supporting test does not count as PASS.
- **FAIL** is reserved for a reproducible violation of the stated requirement. This snapshot has no newly established full-system FAIL; previously observed missing-composition behavior is listed as a blocker.

Remote main was read from the GitHub branch API and reports 787401cd25efcdcee6e00f95502282cf920b4899; local HEAD and origin/main match. A direct git fetch origin main was attempted but this environment could not connect to github.com over HTTPS. The API result and matching local object are the basis for this snapshot.

The exact-main [Compose run 47061303637](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/47061303637) checked out main at 787401cd25efcdcee6e00f95502282cf920b4899, event push, and succeeded. TV1 reported 8/8 applicable jobs passed, including 4,011 Backend/PostgreSQL tests and 414 Simulator tests; five backend tests were xfailed. Publish/deploy release jobs were skipped. This is a current-main regression and Compose smoke result, not proof that every Phase 2 service port is wired.

No test-concurrency.yml run was returned for this exact main push or a workflow_dispatch event. Concurrency runs attached to component PRs remain evidence for those isolated components only. The current #111 Draft PR also has a reported prior manager_composition_incomplete smoke refusal; the refusal is consistent with fail-closed composition while required production ports are missing. Do not weaken the health/smoke check or insert fake production ports.

### Source documents

- [Phase 2A v0.9](../../../architecture/phases/phase2/Phase_2A_v0.9.md), [Phase 2B v1.3](../../../architecture/phases/phase2/Phase_2B_v1.3.md), [Phase 2C v0.9](../../../architecture/phases/phase2/Phase_2C_v0.9.md), [Phase 2D v0.9](../../../architecture/phases/phase2/Phase_2D_v0.9.md), [Phase 2E v1.8](../../../architecture/phases/phase2/Phase_2E_v1.8.md).
- Owner handoffs: [TV1 / 2A](./HANDOFF_TV1_Phase2A_v1.2.md), [TV2 / 2B](./HANDOFF_TV2_Phase2B_v1.1.md), [TV3 / 2C](./HANDOFF_TV3_Phase2C_v1.1.md), [TV4 / 2D](./HANDOFF_TV4_Phase2D_v1.1.md), [TV5 / 2E](./HANDOFF_TV5_Phase2E_v1.1.md).
- Detailed supporting matrices: [TV1 T01–T16](./TV1_P2A_13_ACCEPTANCE_MATRIX.md), [TV2 P2B tests](./tv2-p2b-precode/P2B_TEST_MATRIX.md), [TV3 cross-owner matrix](./TV3_P2C16_CROSS_OWNER_MATRIX.md), [TV4 acceptance run plan](./TV4_P2D_16_ACCEPTANCE_RUN_PLAN.md), and [TV5 runtime/release plan](./tv5-p2e-precode/TV5_TEST_AND_RELEASE_PLAN.md).

## Acceptance matrix

### Phase 2A — orchestration, resource ownership, and integrated acceptance

| Requirement | Implementation / exact source | Actual evidence | Status | Remaining blocker / owner |
|---|---|---|---|---|
| P2A-10A finalization coordinator and typed verifier-fault containment | [#65](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/65), source 4032adf2e1e4eda364f8ab72e2bd326f0e05b419, merged into current main | Focused Finalization suite 48/48; all four typed non-definitive verifier faults stay candidate-local and the next candidate can progress. TV1 independently verified #65 Compose 8/8 applicable jobs and concurrency 951 passes across three repetitions. | PASS — isolated coordinator | Does not prove durable rejection, settlement, or full runtime. TV1/TV2/TV3/TV5 integration remains gated below. |
| P2A-10B finalization resource-consumer adapter | [#116](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/116), merged source head 6f34ab462ac952989f5b9039cc8e1201f986b440 | Locked Python 3.12.15 evidence: Manager finalization 48 passed; adapter 6 passed in each of 3 independent runs (18 total), zero skips/failures/errors. The adapter tests are separate from actual native PostgreSQL pool/cleanup acceptance. | PASS — isolated adapter | Actual settlement and retained DB cleanup ownership still require TV2 UoW providers and TV1 runtime composition. |
| P2A-11B resource admission/provider | [#110](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/110), source c80383a58758b390cebad9e2efe71ae2f2669dc7 | Exact provider CI: three concurrency repetitions, 345 passes per round / 1,035 total; reservation, deadline worker progress, late typed outcome ownership, and drain cases are included. | PASS — isolated provider | Provider verification does not prove production composition, actual business settlement, or database cleanup. |
| P2A-13 acceptance harness | [#108](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/108), source 79842ad3a0dcb0c5eed30c82018b2b3a6a127b1e | Harness/support paths are merged. Prior CI on an older synthetic tree passed 3,070 backend tests, 19 helper tests, and 5 native snapshot tests; #108's final tip itself reported no fresh workflow run. | NOT_RUN — final-tip evidence | Harness presence does not execute T01–T16. TV1 owns the exact integrated run and durable-state oracle. |
| P2A-12B fail-closed composition root | [#111](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/111), Draft/HOLD, head 7e0c89f2ef5821cb9621468e68dd24005830b68a | PR reports 124 focused composition tests and a three-repeat concurrency run. Required ports remain absent; a smoke attempt reported manager_composition_incomplete. Its latest Compose evidence is not a successful exact-head acceptance result. | BLOCKED | #128/#136/#137 and #130/#132/#127/#135 integrations, cleanup owner, and measured parameters. Owner: TV1 with TV2–TV5. |
| DEC-P2B-UOW-OWNERSHIP-01: retain owner until DB cleanup/outcome is known | Accepted TV1 decision; implementation support includes [#121](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/121) and [#123](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/123) | #121 provider suite 161 passed; #123 reporter/admission/UoW suites 283 passed in each of three local repetitions. #123 explicitly leaves the sink unwired. These prove provider/reporter behavior, not that worker completion proves cleanup. | BLOCKED — production integration | TV1/#111 must preserve operation ownership until cleanup report and durable business outcome are reconciled; TV2 owns provider cleanup reporting. The decision is settled; no repeat TV1 decision is needed. |

#### TV1 integrated acceptance tests

All TV1-T01–T16 are the Phase 2A runtime acceptance oracle. Component tests above support these rows but do not satisfy them.

| Requirement | Required actual check | Evidence / status | Blocker and owner |
|---|---|---|---|
| TV1-T01 startup preflight | Exact Alembic head, required tables/guards/grants, real native Manager login, fail-closed and secret-safe readiness | #70/#112 include isolated schema/grant tests; full Manager preflight NOT_RUN — BLOCKED | #135 revision read and #127 readiness are open; TV2/TV1 wiring and native credentials. |
| TV1-T02 Supervisor/process behavior | Fatal and hung task, empty scan, process health/exit under actual composition | Supervisor component tests exist; process-level acceptance NOT_RUN — BLOCKED | #111 composition and TV1 process harness. |
| TV1-T03 shared-resource progress | Saturate real DB scheduler and Simulator HTTP; assert dispatch/finalize progress | Provider reservation tests pass in isolation; integrated progress NOT_RUN — BLOCKED | Real #111 ports and runtime topology; TV1/TV2/TV5. |
| TV1-T04 FIFO/capacity | Native PostgreSQL head lock, capacity conservation, next-scan resume | #132 has isolated native TX-ALLOCATE evidence; cross-service acceptance NOT_RUN — BLOCKED | #132 remains Draft/HOLD and is not composed; TV2/TV4/TV1. |
| TV1-T05 Pause/Cancel/Resize races | Both commit orders with persisted Job/Allocation/Listing invariants | Existing policy/race fixtures are support only; required integrated run NOT_RUN — BLOCKED | TX-ALLOCATE #132 and resize path/DB UoW; TV4/TV2. |
| TV1-T06 unknown allocation COMMIT | Kill around TX-ALLOCATE commit and prove reconciliation without duplicate reservation | #131 reconciliation adapter is merged and has isolated native cases; full allocate/reconcile run NOT_RUN — BLOCKED | #132 composition with #131 and TV2 UoW; TV4/TV2/TV1. |
| TV1-T07 Outbox delivery races | Two dispatchers, lease takeover/stale ACK, lost 202, stable Event/Attempt | #126 Outbox adapter is merged with isolated tests; required runtime race NOT_RUN — BLOCKED | #111 dispatch composition and TV5 callback path; TV1/TV2/TV5. |
| TV1-T08 PAUSED same-attempt repair | Lost receipt and redispatch without new Allocation/Attempt | NOT_RUN — BLOCKED | D-19 port is accepted under D01; TV2 port/schema/guard/native `P2B-DRT-30..36`, TV4 `D-IF-05`, and TV5 compatibility evidence remain outstanding before acceptance. |
| TV1-T09 callback ingress | Duplicate/collision, committed received_at, HTTP 202/409 against native DB | Parser/auth and test-double coverage exist; mounted native-provider acceptance NOT_RUN — BLOCKED | #130 ingress provider and route composition are open; TV2/TV3/TV1. |
| TV1-T10 cold Simulator restart | Option B stable logical identity with distinct receipt IDs and single durable result | D-16 Option B is an accepted design decision; cold-restart integrated acceptance NOT_RUN — BLOCKED | #73 Stage A remains Draft/HOLD; finalization/ingress composition still open. TV5/TV2/TV1. |
| TV1-T11 candidate batching/restart | Invalid first candidate, later valid candidate, bounded batches and restart after deadline | #65 coordinator unit regressions pass; native provider/fallback cycle NOT_RUN — BLOCKED | #128/#136/#137 and Gate A/B; TV2/TV3/TV5/TV1. |
| TV1-T12 deadline/callback ordering | Deadline −1µs/equality and both callback/fallback commit orders using trusted DB time | Isolated deadline tests only; integrated native acceptance NOT_RUN — BLOCKED | #130/#128/#137 with Gate A/B; TV2/TV3/TV5. |
| TV1-T13 signatures and reputation | Real signed SUCCESS/WORKER_FAULT/JOB_FAULT, invalid signature/key, SYSTEM_FAULT no reputation delta | Pure verifier and reputation-policy tests pass; database-backed finalization acceptance NOT_RUN — BLOCKED | #128 finalizer, #136 trusted reads, durable GA-6 and actual UoW; TV2/TV3/TV5. |
| TV1-T14 auth/isolation/secrets | Directional tokens, Simulator DB/oracle isolation, protected DTO/log behavior in composed apps | Isolated security tests exist; composed deployment acceptance NOT_RUN — BLOCKED | #130 route and #73 provisioning/composition; TV2/TV3/TV5. |
| TV1-T15 shutdown/recovery | SIGTERM/SIGKILL, in-flight UoW, pool exhaustion, stalled HTTP and durable restart | Provider lifecycle and Supervisor unit tests pass; runtime shutdown/recovery NOT_RUN — BLOCKED | #111 + #113/#123 cleanup owner + Gate B; TV1/TV2. |
| TV1-T16 full E2E | Five-service disposable PostgreSQL + HTTP/Chromium: Listing → Submit → Allocate → signed receipt → Finalize → Job read | Current-main general Compose smoke passes, but this Phase 2 flow is NOT_RUN — BLOCKED | Required ports and native roles are not composed. TV1 with TV2–TV5. |

### Phase 2B — database, UoW, and durable outcomes

| Requirement | Implementation / exact source | Actual evidence | Status | Remaining blocker / owner |
|---|---|---|---|---|
| P2B-MIG-01..06 R1 schema | [#70](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/70), source f4f9a5905bfa00c5377d31ac9ed5cc95f38f30f1 | Native PostgreSQL migration/schema evidence: 1,429 full-suite tests at an earlier exact source, plus scoped migration tests. | PASS — migration slice | Current startup/readiness preflight is not closed; see P2B-MIG-05. |
| P2B-08 R2 grants/guards | [#112](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/112), source da30aeaa7f5f4698fc200dcb5b7d7c9a1f025b2a | Grant/R1/Phase 1 grant suites: 280 passed with native API/Manager roles. | PASS — isolated grants | Does not prove exact production provisioning or all cross-owner access-denial cases. |
| P2B-09 shared UoW | [#113](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/113), source 1dff8e1843f78a85449a12f2ed4d1be0226d6ecf | UoW/native PostgreSQL suite: 168 passed, including COMMIT ambiguity, cleanup and cancellation boundaries. | PASS — provider contract | Production consumers and retained cleanup owner remain incomplete. |
| P2B cleanup reporter / DB owner | [#121](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/121), [#123](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/123) | Provider 161 passed; reporter and related suites 283 passed × 3. #123 says no sink is wired yet. | BLOCKED — consumer wiring | Apply accepted DEC-P2B-UOW-OWNERSHIP-01 in #111; preserve unresolved operation and cleanup outcome through drain/disposal. TV1/TV2. |
| P2B-11 Outbox | [#126](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/126), source 82870b569f22ca87258e06fce3847cf0d08d3c60 | 105 local adapter tests; focused adjacent set 473 passed. | PASS — isolated adapter | TV1-T07 runtime delivery/lease/lost-202 acceptance remains BLOCKED until composition and TV5 callback path. |
| P2B-MIG-05 + readiness | [#135](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/135) and stacked [#127](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/127), both Draft | Tests and code are not on main; PRs explicitly exclude Manager wiring and applying the migration. | BLOCKED | Land/review in dependency order, then TV1 exact native preflight and fail-closed startup tests. TV2/TV1. |
| P2B-12 Inbox ingress | [#130](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/130), Draft | Consumer mapping tests exist, but provider/native mounted-route acceptance is absent from main. | BLOCKED | Provider plus existing-listener route, actual role/received_at and HTTP duplicate/collision tests. TV2/TV3/TV1. |
| P2B-13 discovery/trusted reads | [#136](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/136), Draft | 242 local tests, including 54 native PostgreSQL trusted-read/discovery cases. This is isolated PR evidence, not mainline/runtime acceptance. | BLOCKED | PR remains open and unwired; connect to the canonical cursor and composition only after exact review/landing. TV2/TV1. |
| P2B-14 finalization/housekeeping | [#128](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/128), Draft | 103 focused tests pass; 8 GA-6 cases are xfailed/BLOCKED in the PR's recorded suite. | BLOCKED | Verified path can progress under its scoped decision; durable rejection, cleanup owner and Gate B remain held. TV2/TV3/TV1. |
| P2B-15 deadline fallback/reconciliation | [#137](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/137), Draft stacked on #128 | Isolated source is proposed; it explicitly excludes runtime, restart/recovery and numeric budgets. | BLOCKED | Requires compatible #128, Gate B/recovery and actual bounded run evidence. TV2/TV1. |
| Gate B durable settlement fence | Design [#139](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/139), Draft; TV1 decisions [ACCEPT-04](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/139#issuecomment-7368885983) and [CODE-AUTH-05](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/139#issuecomment-7371536282) | Design accepted; GBA-1..10 are NOT_RUN. Steps 1–3 have scoped test-first code authorization, not test or runtime acceptance. | BLOCKED | Migration/code and native acceptance remain outstanding; recovery grants/actors, positive audit bounds and lift enablement are separate gates. TV2/TV1. |

### Phase 2C — signed result, verifier, keys, and ingress security

| Requirement | Implementation / exact source | Actual evidence | Status | Remaining blocker / owner |
|---|---|---|---|---|
| P2C verifier, wire contract, typed receipt | Merged [#72](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/72), [#102](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/102), [#114](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/114) | Isolated cryptographic vectors, typed result and cross-owner fixtures are in main; #138 reports 377 verifier/snapshot/UoW regressions at its local source and current main Compose is green. | PASS — pure verifier/contracts | Does not prove provider-sourced trust or a durable DB effect. |
| P2C key lifecycle, tokens, negative security | Merged [#103](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/103), [#105](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/105), [#106](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/106), [#118](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/118), [#119](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/119) | Isolated rotation, token-direction, negative-input and redaction suites are merged and covered by current-main CI. | PASS — isolated security behavior | Provisioning, actual route mount, native role tests and live K1/K2 rotation remain unaccepted. TV3/TV5/TV2. |
| P2C ingress/cross-owner native races | Merged contract/fixture work [#109](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/109), [#114](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/114); provider #130 open | TV3's C16-01..22 and SA-01..26 handoffs mark native/provider and cross-owner scenarios NOT_RUN/BLOCKED. | BLOCKED | #130 mounted provider plus #128/#136/#137 integration, native DB clocks and barriers. TV2/TV3/TV1. |
| GA-6 rejection assessment and durable write | Pure issuance/test coverage merged in [#141](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/141); provider seam design/tests [#140](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/140) open | #141: pure assessment suite 59 and combined verifier/security suites 608 passed. #140: 20 premise tests pass, 40 strict xfails are still BLOCKED. | BLOCKED — durable rejection | TV1 accepted issuance direction but durable rejection remains on hold until global key_id serialization/writer coverage and exact native no-write tests prove all four codes. TV2/TV3/TV1. |

### Phase 2D — FIFO allocation, listings, and reconciliation

| Requirement | Implementation / exact source | Actual evidence | Status | Remaining blocker / owner |
|---|---|---|---|---|
| P2D-07..10, P2D-15 FIFO/allocation policy | Merged #64 and #75–77/#82, with source/evidence summary in [TV4 review handoff](./TV4_P2D_17_REVIEW_HANDOFF.md) | Pure FIFO/property and allocation outcome policies have scoped CI evidence. | PASS — policy scope | Real TX-ALLOCATE and cross-service acceptance remain below. TV4/TV1. |
| P2D-11..14 listing/job races and key rotation | Merged #78–81 | Deterministic fixtures and plans exist; TV4 handoff explicitly leaves native listing/job races and signer rotation NOT_RUN. | BLOCKED / NOT_RUN | Require actual role-backed allocation UoWs and both lock orders; TV2/TV4/TV5. |
| P2D-16 acceptance run | Merged run-plan/support work #83; [TV4 run plan](./TV4_P2D_16_ACCEPTANCE_RUN_PLAN.md) | Disposable native-role PostgreSQL, actual ports, and full Phase 2 E2E acceptance are not shown as completed; plan status remains NOT_RUN. | NOT_RUN | Execute on the composed current tree after #132 and dependent ports land; TV1/TV2/TV4/TV5. |
| P2D-18 listing discovery | [#115](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/115), source 321fa1f6bd35f7ac58685d14f8ecf44a3b894b1e | 95 local contract/policy tests; exact CI reported 3,836 backend/PostgreSQL passed, 5 xfailed, including four native discovery cases. | PASS — isolated read adapter | Not a complete allocation workflow; managed cleanup report forwarding remains a runtime gate. |
| P2D-20 allocation reconciliation | [#131](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/131), source 870d4bffc6fb67cd82d9cf3c1ec9f08d8796a827 | 17 focused local pass; exact CI reported 3,817 backend/PostgreSQL passed, 5 xfailed, including three native reconciliation cases. | PASS — isolated reconciliation port | Must be composed with the TX-ALLOCATE producer and TV2 UoW. |
| P2D-19 TX-ALLOCATE | [#132](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/132), Draft/HOLD, head 6bb700a78e21ff0d21db80b33f5bdf589dbd1679 | PR reports exact-head CI with 12 native TX-ALLOCATE cases passing, 3,824 backend/PostgreSQL passes and 5 xfails. | PASS — isolated adapter tests | Still an open Draft adapter; composition, final ACK and TV1-T04..T06 integrated races remain BLOCKED. TV4/TV2/TV1. |
| D-19 PAUSED/lost-receipt repair | D-19 handoff and #73/#80 supporting work | No approved repair behavior or integrated acceptance test was found. | BLOCKED | TV1/TV2/TV5 decision and compatible repair ports are required before this path can be accepted. |

### Phase 2E — Simulator dispatch/cache, finalization policy, release behavior

| Requirement | Implementation / exact source | Actual evidence | Status | Remaining blocker / owner |
|---|---|---|---|---|
| P2E-07A attempt cache and failed producer rule | [#60](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/60), source 75115372a576c404619078905ef8ce08fa375b8c | Cache/dispatch component suites are included in historical concurrency verification; TV1 selected FAILED_NO_RECEIPT only after positive producer termination, with no automatic rerun. | PASS — scoped cache policy | Simulator-to-API callback, real key custody, provisioning and cold-restart acceptance remain incomplete. |
| D-16 / P2E-CACHE-GAP-01 | TV1 decision in [#60](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/60#issuecomment-7080433755) | Option B was selected: retained-cache guarantees do not imply historical conflict detection after a cold process restart. This is a resolved decision, not an outstanding approval request. | PASS — decision only | DRT-03 cold-restart stable identity/result test remains NOT_RUN; TV5/#73 plus TV2/TV3 integration. |
| P2E-13 finalization classification tests | [#138](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/138), source b704edd539cdecaddc5298cdadd1e263cebe7d8b | 16 focused tests passed; Manager finalization 48 passed; pure outcomes and four rejection codes are distinct. Current main Compose is green. | PASS — isolated policy/contract | No durable PostgreSQL finalizer or rejected-receipt write acceptance. TV2/TV3/TV5. |
| P2E-16 System Fault policy | [#133](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/133), source e519475331f1b46356ebc06c7c4d31e7af3bd95b | 20 focused tests passed; current main Compose includes this source. | PASS — isolated policy | Actual deadline fallback, terminal Job, and zero-reputation DB effect remain NOT_RUN. |
| P2E-17 reputation classification | [#134](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/134), source a1628edd395da78af2256233065b733dd033c220 | 31 focused tests and 255 adjacent verifier/finalization regressions passed. | PASS — pure classifier | DB score/contribution update through actual finalizer remains BLOCKED by #128/Gate A. |
| P2E-DRT-01..03, 05..19, 21..28 runtime matrix | [TV5 test/release plan](./tv5-p2e-precode/TV5_TEST_AND_RELEASE_PLAN.md); #73 Stage A remains Draft/HOLD | Plan records the runtime tests as NOT_RUN; #73 remains open and unwired. DRT-04's cold-restart conflict guarantee was superseded by the accepted D-16 Option B decision, recorded separately above. | BLOCKED / NOT_RUN by row | Simulator/API callback, signing-key operations, bounded values, and five-service lifecycle evidence; TV5/TV3/TV2/TV1. |
| P2E-DRT-20 retention/dispute | Phase 3 dependency | Test plan marks it BLOCKED_BY_PHASE_3. | BLOCKED | Outside Phase 2 closeout; do not implement or count it as a Phase 2 pass. |

### Gate and activation disposition

| Gate / condition | Accepted decision or implementation | Actual evidence | Status | Owner / next evidence |
|---|---|---|---|---|
| Gate A — verified finalization | Scoped verified-path design and code direction accepted in [#128](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/128#issuecomment-7356684808) and [#128 GA6/GA7 decision](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/128#issuecomment-7367753724). | #65 coordinator and pure verifier tests pass; #128 remains Draft; GA-6 durable rejection is held. | BLOCKED — Gate A not closed | TV2/TV3 exact trusted assessment, locked evidence, native writer serialization and no-write tests; TV1 scoped acceptance. |
| Gate B — unknown settlement and recovery | MVP design accepted in [#139 ACCEPT-04](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/139#issuecomment-7368885983); scoped code authorization in [#139 CODE-AUTH-05](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/139#issuecomment-7371536282). | GBA-1..10 NOT_RUN; no migration/recovery functions/runtime fence on main. | BLOCKED — Gate B not implemented/accepted | TV2 steps 1–3 plus native crash/unknown-COMMIT/restart tests; recovery-role grants, actors, bounds and lift gates. |
| Activation | #111 remains Draft/HOLD; current main is not a production Phase 2 composition. | Main Compose regression passed, but required Phase 2 ports are missing and exact PR #111 Compose is not accepted. | BLOCKED | All readiness/ports, measured PENDING_PARAMS, Gate A/B, native PostgreSQL and shutdown ownership, exact current-main E2E, then human landing/activation authorization. TV1 + TV2–TV5. |

## Closeout checklist

### Independent adapter merge

- [ ] Exact current-main base/tree verified; PR diff contains only assigned adapter/tests/docs.
- [ ] Port contract is accepted and compatible with current shared types; no duplicate executor, UoW, classifier, cleanup owner, or trusted-evidence source.
- [ ] RED/GREEN or equivalent deterministic regression evidence is tied to exact source SHA; native PostgreSQL tests are identified separately from doubles/isolated adapter tests.
- [ ] Fresh applicable Compose and concurrency CI identify actual source, base, tested merge/tree, checkout, counts, skips, failures, and artifacts.
- [ ] Independent review, branch protection, and TV1 landing order are satisfied. Merge is only the adapter landing condition, not Phase 2 acceptance.

### Runtime integration

- [ ] #111 binds actual injected ports to canonical resource, outcome, UoW, cleanup, and lifecycle owners; no fake production ports or silent fallback.
- [ ] P2B-MIG-05 readiness and actual native roles/grants/migrations fail closed on mismatch.
- [ ] DEC-P2B-UOW-OWNERSHIP-01 is met: operation ownership survives worker completion until business outcome and DB cleanup are both classified; unresolved outcome cannot trigger blind resubmit or release.
- [ ] Gate A verified path and any allowed rejection path use fresh trusted evidence and exact locked rechecks; Gate B fence/recovery is durable and passes restart/unknown-COMMIT checks.
- [ ] Real PostgreSQL barriers, clocks, roles, two-connection races, crash/restart, callback HTTP, Simulator signing/key rotation, bounded drain and full Compose E2E pass.
- [ ] All configured capacities, body/depth, timeout, batch, retry/escalation, cache, audit and recovery bounds have measured, explicitly approved values. No PENDING_PARAMS is replaced by a guessed default.

### Whole Phase 2 acceptance

- [ ] Every applicable TV1-T01..T16 row is PASS on one exact integrated acceptance tree; any not-applicable exception is documented and approved.
- [ ] TV2 P2B migration/role/UoW/ingress/finalization/fallback and GBA tests; TV3 parser/key/ingress/GA6 native assertions; TV4 allocation/discovery/reconciliation races; and TV5 DRT/release tests each have exact source/test evidence and no hidden skip/xfail counted as PASS.
- [ ] Fresh exact-tree CI artifacts include source provenance, trial merge/tree, backend/PostgreSQL and Simulator results, Compose/browser coverage, and three-repeat concurrency where required.
- [ ] All technical blockers, PENDING_PARAMS and operational recovery/retention owners are resolved; Gate A and Gate B each have explicit acceptance evidence.
- [ ] TV1 records final acceptance and human landing/activation authorization separately. No PR merge alone closes Phase 2.

## Real blockers and decisions

### Blockers with an owner

1. **Composition and exact Phase 2 E2E — TV1 with TV2–TV5.** #111 is Draft/HOLD with missing production ports. Current main Compose success does not exercise the absent composition. Preserve manager_composition_incomplete fail-closed behavior.
2. **Readiness and native DB deployment — TV2/TV1.** #135/#127 remain open; the exact Manager preflight, migration/grant readiness and startup refusal are not integrated.
3. **Ingress, trusted reads, finalization and fallback — TV2/TV3/TV5.** #130/#136/#128/#137 remain open. Their local test evidence is useful but does not replace current-main integration.
4. **TX-ALLOCATE and native cross-service allocation races — TV4/TV2/TV1.** #132 has isolated native test evidence but remains Draft/HOLD and is not wired into #111.
5. **Retained outcome and database cleanup ownership — TV1/TV2.** #121/#123 prove isolated providers/reporter behavior. The cleanup sink is not wired. Worker completion must not release the owner or authorize a blind retry when settlement/cleanup is unresolved.
6. **GA-6 durable rejection — TV2/TV3/TV1.** Pure issuance passed; durable rejection remains on hold until the exact assessment is operation-bound and all key registry writers serialize on the accepted key_id lock protocol, with native role and no-write evidence.
7. **Gate B implementation/recovery — TV2/TV1.** Design is accepted and steps 1–3 have scoped test-first code authorization; GBA-1..10 have not run and no durable fence/recovery is accepted.
8. **Simulator callback/runtime release — TV5/TV3/TV2.** #73 remains Draft/HOLD; real callback delivery, key custody/rotation, cold restart and five-service behavior remain unaccepted.
9. **D-19 repair implementation/evidence — TV2/TV4/TV5.** The `B-IF-06R` contract is accepted under D01; port/schema/guard/native `P2B-DRT-30..36`, `D-IF-05` compatibility, and same-attempt/callback evidence remain outstanding. TV1-T08 stays BLOCKED until those checks pass.
10. **Measured operational bounds — TV1 with affected owners.** Runtime budgets, retry/escalation, candidate/deadline/pool reservations, ingress size/depth, cache and Gate B audit limits remain PENDING_PARAMS where the handoffs say so.

### Decisions already settled — do not request again

- **D-16 / P2E-CACHE-GAP-01:** Option B was selected; it does not promise historical conflict detection after a cold Simulator restart. The decision is closed; tests/runtime still remain.
- **D-19 / DEC-P2-D19-PORT-01:** D01 accepted `B-IF-06R` as the concrete ADR-005 repair port, with same Attempt/Event/payload/deadlines, separate fencing, ordered locks and no send on unknown claim COMMIT. Implementation, tests and production activation are still separate gates.
- **D02–D05:** TV1 accepted the G1 endpoint update, dedicated least-privilege provisioning identity, fail-closed key-incident MVP, and no Manager audit INSERT for MVP in comment #7372707971. Their implementation/evidence and production authorization remain scoped as recorded in the companion closeout.
- **DEC-P2B-BATCH-CLOSEOUT-02:** accepted shared contracts, bounded housekeeping, lock order, result types, canonical PendingCursor dependency and landing order are recorded at [#113](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/113#issuecomment-7367742382).
- **Gate A scoped direction:** verified path and locked-evidence contract are accepted; this did not close Gate A or authorize durable rejection.
- **GA-6 direction:** fresh operation-bound trusted assessment and global key_id serialization are the accepted seam direction; durable writes remain HOLD until provider/native proof.
- **Gate B MVP design:** B1/B2 accepted and B3 requires explicit positive bounds; latest scoped code authorization is #139 comment 7371536282. Migration, recovery activation, and Gate B acceptance remain separate.
- **DEC-P2B-UOW-OWNERSHIP-01:** TV1 already chose retained ownership before production wiring. The open item is implementation and evidence, not a new decision request.
- **Review policy:** DEC-PHASE2-REVIEW-POLICY-02 removed the team's extra routine manual L2 review requirement; preserve independent technical evidence and actual external branch protection. Do not ask for duplicate routine reviews.

### Remaining parameter approvals

- **Measured PENDING_PARAMS:** owners must supply and TV1 must record positive values for each affected budget before runtime acceptance: pool/executor shares and drain limits, scan/batch and retry/escalation limits, verifier body/depth limits, cache capacity/TTL/concurrency, G1 proof/nonce/time limits, D-19 repair lease/backoff/count, and Gate B audit entry/byte/reference bounds. Gather measurements; do not fill values speculatively. D01–D05 are closed and must not be requested again.

The current durable-rejection HOLD and Gate A/B implementation/activation HOLD are already explicit decisions. They need technical evidence and the approved implementation sequence; they are not requests for a new blanket architecture decision.

## Current conclusion

The repository has substantial passing isolated adapter, policy, verifier, schema, UoW and helper evidence. The latest main Compose run is green. Phase 2 is nevertheless **not accepted**: TV1-T01..T16 integrated runtime acceptance is still BLOCKED/NOT_RUN, Gate A and Gate B are not closed, operational parameters remain pending, and no production activation is authorized by this matrix.
