# TV3-P2C-16: cross-owner concurrency and crash matrix (preparation only)

**Updated at main 05f342f15a6e919ee664bb2dea74336548a5b9f6 for TV3-P2C-17.** Port status and links only; scenarios and expected answers are unchanged. Subsequent lead decisions on [R2 grants](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/112#issuecomment-7349305070) and the [shared unit of work](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/113#issuecomment-7349326148) do not change any port or scenario status: provider, landed grants and native evidence are pending and all 22 scenarios stay `BLOCKED`.

**Task:** TV3-P2C-16 under DEC-PHASE2-BATCH-CODE-01 / TV3. TV1 allows preparing fixtures and this matrix only. **Native acceptance is BLOCKED until the actual TV2/TV1/TV5 ports land on `main`. No scenario below has been executed; every one is `NOT_RUN`.**

**Source baseline:** stacked on #72 @ `57cd0ad8a4b354cc80cddb49037083222517afe6` (since merged). **Port availability checked against `main` @ `05f342f15a6e919ee664bb2dea74336548a5b9f6`.** Re-check this file when either moves.

**Sources:** HANDOFF_TV3_Phase2C_v1.1 (TV3-P2C-16); `P2B_UOW_INTERFACES.md` B-IF-02/04, B-IF-05, B-IF-07, B-IF-07A (partly `PROPOSED_FOR_ACK`; the expected answers below inherit that status); `P2B_TEST_MATRIX.md`; `Phase_2C_v0.9.md`; the P2C-15 matrix of PR #105 @ `9c345fb26b457dba9f7a3aa80ca0bebedc2e3956`. `C16-*` are local row labels, not new design IDs.

**Ownership:** TV3 owns only the security assertions (S column). TV2 and TV5 own the database and business fixtures, seeds, barriers and fault injection (@TranVu2005, @NguyenDucThang-tb). Orchestration is TV1.

## Ports needed

| Code | Port (owner) | On `main` |
|---|---|---|
| `R2` | Phase 2 grants and guards, native roles (TV2) | no (R1 schema only; #112 Draft) |
| `UOW` | shared unit of work (TV2) | no (#113 Draft) |
| `ING` | `ingest_signed_result` and duplicate probe (TV2) | no provider (consumer contract on main, #109) |
| `RT` | callback route and service token, mounted (TV3 + TV1) | partial: token guard and handler on main (#106, #107, #109), **not mounted** |
| `RD` | `iter_eligible_inbox`, `list_pending_candidates`, `list_due_running_jobs`, trusted evidence/key reads (TV2) | no provider (trusted snapshot consumer contract on main, #104) |
| `WR` | `reject_candidate`, `finalize_one`, `deadline_fallback` (TV2, TV5 policy) | no |
| `REC` | `reconcile_settlement` (TV2) | no |
| `ORC` | Manager Inbox/finalization cycle (TV1) | no (#65 Draft, isolated) |
| `VER` | pure verifier (TV3, #72) | **yes** (#68, #72) |
| `SIM` | Simulator signer and callback sender composed end to end (TV5) | partial: signer, sender, dispatch and attempt cache modules; composition open (#60, #73) |

**Gates also open:** Gate A (locked equality or re-derivation of every persisted/scored field, before `finalize_one` is coded), Gate B (#66, restart rule for unresolved fences), size/depth limits and all budgets `PENDING_PARAMS`.

## Oracle common to all rows

- `O1`: per Job at most one `signed_results` row, one allocation release with one counter decrement, and at most one reputation contribution with at most one aggregate delta (`SUCCESS`/`WORKER_FAULT` +1; `JOB_FAULT` category `NONE`, no counter change; `SYSTEM_FAULT` no signed result, no contribution).
- `O2`: stored bytes, `envelope_sha256` and `received_at` are never overwritten.
- `O3` (TV3 security): only a verifier-accepted, context-bound, on-time candidate becomes `ACCEPTED`; a fault is never a rejection; no envelope, signature, key or token in logs or errors.

Evidence required later: real restricted-role PostgreSQL, HTTP, Docker Compose with the Simulator, barriers or the trusted test clock (no Python sleeps), and **both** lock/commit orders.

## Scenarios

Status is native acceptance. `Fixture` says only that the signed input bytes (or instants) exist in `backend/tests/fixtures_p2c16.py`; `READY_FIXTURE` does not include any database seed, barrier or fault injector.

| ID | Scenario and order | Expected (plus O1-O3) | S: TV3 security assertion | DB/business fixtures | Design IDs | Status | Fixture |
|---|---|---|---|---|---|---|---|
| C16-01 | Two concurrent callbacks, same `result_id`, same bytes; run with each client holding the Job lock first | one Inbox row; `Stored` + `ExactDuplicate`, both `202` | no `202` before a confirmed commit | TV2 | P2B-DRT-03; P2C-DRT-06 | BLOCKED(R2,UOW,ING,RT) | READY_FIXTURE `success_case` |
| C16-02 | Same `result_id`, re-encoded bytes; A commits first, then B first | winner `202`, other `409`; only the winner's bytes kept | digest decides, not JSON equality | TV2 | P2B-DRT-04; P2C-DRT-05,06 | BLOCKED(R2,UOW,ING,RT) | READY_FIXTURE `same_result_id_reencoded_pair` |
| C16-03 | Same `result_id`, different signed claims; both commit orders | winner `202`, other `409`; effect follows the stored claim only | the losing claim never reaches the verifier or `signed_results` | TV2, TV5 | P2B-DRT-04; SEC-06 | BLOCKED(R2,UOW,ING,RT,RD,WR) | READY_FIXTURE `same_result_id_conflicting_pair` |
| C16-04 | Stored `received_at` = deadline -1 µs / deadline / +1 µs (owner-seeded rows) | only -1 µs is a candidate and blocks fallback; equality is late | signed `finished_at` plays no part | TV2 | P2C-DRT-10; T-D2(a) | BLOCKED(R2,RD,WR) | READY_FIXTURE `deadline_instants` |
| C16-05 | Real DB clock at ingress: lock holder releases before the deadline, then after it | before: `Stored`; after: `409`, nothing stored; never `202` with `received_at >= hard_deadline_at` | late callback leaves no row, event or effect | TV2 | P2C-DRT-10; T-D2(b,c); API-INT-10 | BLOCKED(R2,UOW,ING,RT) | READY_FIXTURE `success_case` |
| C16-06 | Ingress against `deadline_fallback`; ingress locks first, then fallback first | on-time row first: `ContinueCandidateScan`; fallback first: `SystemFaultFinalized`, callback `409` | no false `SYSTEM_FAULT` while an on-time row is `PENDING` | TV2, TV5 | P2B-DRT-21 | BLOCKED(R2,UOW,ING,RD,WR) | READY_FIXTURE `success_case` |
| C16-07 | On-time row committed, Manager restarts after the deadline; candidate step first, then deadline step first | candidate finalizes in both orders; fallback only continues the scan | processing never compares now with the deadline | TV2, TV1 | P2C-DRT-24; API-INT-09 | BLOCKED(R2,RD,WR,ORC) | READY_FIXTURE `success_case` |
| C16-08 | Exact duplicate against finalization: duplicate commits first, then finalization first (terminal Job); includes lost ACK | `202 DUPLICATE` in both; no new effect, row or timestamp | replay gives no second effect | TV2, TV5 | P2B-DRT-05; P2C-DRT-04,07; SEC-05 | BLOCKED(R2,UOW,ING,RT,RD,WR) | READY_FIXTURE `success_case` |
| C16-09 | Same `result_id`, other bytes, after the Job is terminal | `409`; accepted evidence unchanged | accepted bytes cannot be replaced | TV2 | P2C-DRT-05; API-INT-07 | BLOCKED(R2,UOW,ING,RT,WR) | READY_FIXTURE `same_result_id_conflicting_pair` |
| C16-10 | Two valid `result_id`, two finalizers; earlier row's finalizer locks first, then the later one's | earlier `(received_at, id)` wins in both; the later gets `PrecedingPending` or `AlreadyTerminalNoop` | order is persisted state, not lock arrival | TV2, TV5 | P2B-DRT-07,20; P2C-DRT-13 | BLOCKED(R2,RD,WR) | READY_FIXTURE `two_result_ids_pair` |
| C16-11 | Second `result_id` arrives before finalization commits, then after | before: stored, later settled by housekeeping; after: `409`, not stored | second valid signature gives no effect | TV2, TV5 | P2C-DRT-13 | BLOCKED(R2,UOW,ING,WR) | READY_FIXTURE `two_result_ids_pair` |
| C16-12 | Manager killed before the finalization `COMMIT` (before each statement) | no partial row; Inbox `PENDING`; restart finalizes once | evidence reloaded and re-verified, no cached verdict | TV2, TV1 | P2B-DRT-10; P2C-DRT-18; API-INT-12 | BLOCKED(R2,RD,WR,ORC) | READY_FIXTURE `success_case`, `worker_fault_case`, `job_fault_case` |
| C16-13 | Manager killed after `COMMIT`, before it sees the answer | restart sees terminal state; no second effect | no re-drive creates a second release or score | TV2, TV1 | P2B-DRT-10,54; P2C-DRT-18 | BLOCKED(R2,RD,WR,ORC) | READY_FIXTURE `success_case` |
| C16-14 | Invalid first, valid later, more rows than the scan bound (bound 1), with and without restart between batches | invalid rows `REJECTED(INVALID_SIGNATURE)`, valid one finalizes; no `SYSTEM_FAULT` | an invalid signature never hides or rejects the valid row | TV2, TV1 | P2B-DRT-06,37; P2C-DRT-08,16 | BLOCKED(R2,RD,WR,ORC) | READY_FIXTURE `invalid_then_valid_sequence` |
| C16-15 | Same rows, two consumers; the valid row's consumer locks first, then the invalid row's | `PrecedingPending` until the earlier row is settled | stale or other-row verdict rejects nothing | TV2 | P2B-DRT-20,23 | BLOCKED(R2,RD,WR) | READY_FIXTURE `invalid_then_valid_sequence` |
| C16-16 | `finalize_one` raises `CommitOutcomeUnknown` and the commit did happen | `reconcile_settlement` = `Settled`; no write, no re-drive | no blind resend | TV2, TV1 | P2B-DRT-44,50 | BLOCKED(R2,WR,REC,ORC) | READY_FIXTURE `success_case` |
| C16-17 | Same, the commit did not happen | `NotSettled`; reload bytes, binding and key, re-verify, `finalize_one` once | the lost call's verdict is not reused | TV2, TV1 | P2B-DRT-44,50 | BLOCKED(R2,RD,WR,REC,ORC) | READY_FIXTURE `success_case` |
| C16-18 | `NotSettled`, then another winner commits before the re-drive; and re-drive before it | late: `AlreadyTerminalNoop`, reconcile again = `SettledOther`; early: re-drive wins | one winner in both orders | TV2, TV5 | P2B-DRT-50 | BLOCKED(R2,WR,REC,ORC) | READY_FIXTURE `two_result_ids_pair` |
| C16-19 | `reject_candidate` outcome unknown; committed, then not committed | committed: `Settled`; not: `NotSettled`, re-verify, reject only with the same code | verdict change writes no rejection | TV2, TV1 | P2B-DRT-44,50 | BLOCKED(R2,RD,WR,REC,ORC) | READY_FIXTURE `invalid_signature_case` |
| C16-20 | Rejection codes and verifier faults under a concurrent valid row | four codes only reject; a fault keeps the row `PENDING` and blocks that Job alone | fault is never `INVALID_SIGNATURE` | TV2, TV1 | P2C-DRT-09,21,25 | BLOCKED(R2,RD,WR,ORC) | READY_FIXTURE `context_mismatch_case`, `unknown_key_case`, `key_worker_mismatch_case` |
| C16-21 | `deadline_fallback` outcome unknown; committed, then not committed, with a receipt winning in between | `Settled` / `NotSettled` then `deadline_fallback` again / `SettledOther` | fallback never carries or invents a receipt | TV2, TV5 | P2B-DRT-44,50 | BLOCKED(R2,WR,REC,ORC) | NOT_PREPARED (graph seeds) |
| C16-22 | `SettlementUnknown`, discovery repeats, then restart | no write or re-drive; fence kept; other Jobs progress | fail closed across restart | TV2, TV1 | P2B-DRT-54,57 | BLOCKED(R2,REC,ORC,Gate B) | NOT_PREPARED (graph seeds) |

**Counts:** 22 scenarios; native status BLOCKED 22, READY 0; fixtures READY_FIXTURE 20, NOT_PREPARED 2.

## Crosswalk: the 21 `PENDING(P2C-16)` rows of the P2C-15 matrix (#105)

"Not covered" rows stay PENDING under P2C-16; the seven preparation scenarios above do not include them and no fixture here claims them.

| P2C-15 row | Here |
|---|---|
| `WIRE-03` | not covered (output digest across implementations, TV5) |
| `WIRE-07b` | partly C16-04; dispute/retention boundary not covered |
| `ENUM-01..03` | C16-12 |
| `ENUM-06c` | C16-06, C16-21 |
| `SIG-10`, `SEC-09` | not covered (signed but false claim, protected oracle) |
| `P2C-ACC-03` | C16-20 |
| `P2C-ACC-06..07,09` | C16-08, C16-10, C16-12; retained K1 and rotation not covered |
| `P2C-ACC-08`, `SEC-08` | O3 only; end-to-end leak scan not covered |
| `API-INT-01`, `-03`, `-04` | not covered (dispatch direction, TV5) |
| `API-INT-09` | C16-07 |
| `API-INT-11` | C16-14 |
| `API-INT-12` | C16-12, C16-13 |
| `SEC-01..04,07` | partly C16-14, C16-20 |
| `SEC-05..06` | C16-03, C16-08 |
| `P2C-DRT-07..18` | 07: C16-08; 08: C16-14; 09: C16-20; 10: C16-04, 05; 13: C16-10, 11; 16: C16-14 (backlog part); 18: C16-12, 13; 11, 12, 14, 15, 17 not covered |
| `P2C-DRT-20,23..25` | 20: C16-15, 18; 24: C16-07; 25: C16-20; 23 not covered |
| `P2C-DRT-21` | C16-20 |

## Fixture limits

- Test keys are derived from public labels in the fixture file; never register them outside a disposable database.
- Identifiers and `inbox_id` values are fixed. A native harness must seed matching rows, and real `inbox_id` / `received_at` come from the database.
- `backend/tests/test_fixtures_p2c16.py` checks the fixtures only (bytes, labelled verdicts, instants). It is not evidence for any row above.
