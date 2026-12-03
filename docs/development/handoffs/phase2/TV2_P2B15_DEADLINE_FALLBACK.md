# TV2-P2B-15: deadline fallback and settlement reconciliation (isolated slice)

**Owner:** TV2. **Status:** implemented and tested in isolation; not wired; restart and recovery behaviour `BLOCKED` on Gate B. Nothing here is a landing, activation or merge approval.

## 0. Superseded by the Gate B fence slice

Sections 2 to 9 describe the slice before the fence. On the fence branch (`B-IF-07B`, steps 1 to 3 of `TV2_GATE_B_FENCE_LEDGER_V03_DELTA.md` section 11) the following replaces what they say:

- `deadline_fallback(job_id, intent)` is `T2` under an open `FALLBACK` intent from `FinalizationRepository.open_intent`; both adapters take the same `owner_instance`.
- `NotYetDue`, `ContinueCandidateScan` and a terminal Job found under the intent commit a `NO_EFFECT` closure and arrive inside `NoEffectClosed`, which the owner acknowledges.
- `fallback_hint(job_id)` is the unlocked read before `T1`.
- `reconcile_settlement` returns `FencedReconciliation(answer, action, reason, closure)` from one statement; it writes nothing. A lost closure is confirmed with `acknowledge`, a lost opening with `read_fence`.
- `FallbackExpectation`, `FinalizeExpectation` and `RejectExpectation` carry `operation_id` and `version`.
- `FinalizationRepository.fence_report()` is the startup read.

Gate B is still not accepted: nothing is wired, no recovery or lift is enabled, and there is no re-drive.

## 1. Authorization and pins

- `DEC-PHASE2-BATCH-CODE-01 / TV2` (PR #66 comment 7341337690), `P2B-15` row.
- `DEC-P2B-PARALLEL-DELIVERY-01` (PR #113 comment 7354827429): fallback and settlement reconciliation "on accepted isolated paths"; Gate B-dependent restart, recovery and fresh-write behaviour stays blocked.
- `DEC-P2B-GATE-A-SCOPED-01` (PR #128 comment 7356684808): IF-2 shared contract module, IF-5, IF-6, IF-7.
- `DEC-P2E-VERDICT-POLICY-03` section 3 (PR #73 comment 7365144133): `deadline_fallback` outcome names and eligibility rules.
- `DEC-P2B-GATE-B-DIRECTION-01` (PR #137 comment 7367756959): answers GB-1..GB-5 and IF-1..IF-6 as reviewed at `6593cba0b6a66e39feddac3701002fa3a67a0f88`; authorizes isolated interface and test corrections, `EXPLAIN` and native tests, and recovery design only.
- `DEC-P2B-BATCH-CLOSEOUT-02` C2 and GA-7 (PR #113 comment 7367742382) and the TV1 parallel closeout (PR #137 comment 7371336222).
- Reconciled with PR #128 head `276a2fd11fbfd0e7b3f1a3279ef4f8d3a3e5f13c` and `main` `787401cd25efcdcee6e00f95502282cf920b4899` (#123 and #134 landed), both merged without conflict.
- Branch `feat/tv2-p2b-15-deadline-fallback`, stacked on PR #128 head `34af4ee99928361dd28511632a7b52a9e5eb0c53`, which contains `main` `c6191147602eeb6dbfb1a6b5f32499f7196c0fc7` (#112, #113, #121). This branch edits neither `unit_of_work.py` nor the classifier.
- Change class: L2 proposed (concurrency, capacity release, Job terminal state).
- Contract read: `P2B_UOW_INTERFACES.md` common contract, `B-IF-05`, `B-IF-07`, `B-IF-07A` section 4. These sections are still `PENDING_ACK` / `PROPOSED_FOR_ACK` in the checked-in text; this slice relies on the TV1 batch decision above, which is not a signature of TV3 or TV5.

## 2. Files

| File | Content |
|---|---|
| `backend/src/gpu_marketplace/repositories/deadline_fallback.py` | `PostgresDeadlineSettlement`: `deadline_fallback`, `reconcile_settlement`, typed outcomes, pure classifiers |
| `backend/tests/test_deadline_fallback.py` | database-free decision table |
| `backend/tests/test_deadline_fallback_postgres.py` | native `gpm_manager_app` proofs at R2 |
| this note | |

Every externally consumed type (expectations, `PendingCursor`, faults, deadline outcomes, `GraphClass` and the reconciliation answers) lives in `repositories/finalization_contract.py` (`IF-1`), a file introduced by #128 that this branch extends additively. `ExpectedRow`, the snapshot types and the classifiers stay in `deadline_fallback.py`.

No change to `unit_of_work.py`, migrations, grants, schema, another task's files, runtime composition or configuration. No numeric default: both timeouts are required arguments.

## 3. Behaviour

### `deadline_fallback(job_id)`

One unit of work as `gpm_manager_app`, `READ COMMITTED`. Locks Listing, Job, allocation, in that order; Inbox rows are only read. Trusted time is read after the locks.

| State under the locks | Result | Writes |
|---|---|---|
| Job terminal, graph consistent (`G-FINALIZED`, `G-FALLBACK`, or `CANCELLED` with nothing held or scored) | `AlreadyTerminalNoop` | none (rolled back) |
| Job terminal, graph contradictory | raises `SettlementInvariantBroken(TERMINAL_GRAPH_INVALID)` (`IF-6`) | none |
| Job `RUNNING`, before `hard_deadline_at` | `NotYetDue` | none |
| due, graph not `G-RUNNING` | raises `SettlementInvariantBroken(GRAPH_INVALID)` | none |
| due, `PENDING` receipt with `received_at < hard_deadline_at` | `ContinueCandidateScan(PendingCursor)` | none |
| due, otherwise | `SystemFaultFinalized` | Listing counter, Job `FAILED/SYSTEM_FAULT`, allocation `RELEASED`, one COMMIT |
| definite COMMIT rollback | `FallbackRolledBack(sqlstate)` | none |
| unknown COMMIT | raises `CommitOutcomeUnknown(FallbackExpectation)` after the Session is closed | unknown; reconcile |
| unknown Job / `QUEUED` Job | raises `SettlementInvariantBroken(JOB_NOT_FOUND / JOB_NOT_ALLOCATED)` | none |
| busy lock or database fault | `DependencyUnavailable` (`55P03` for a lock wait) | none |

No signed result, contribution, aggregate, audit, Inbox or Outbox write exists in this path, so a timeout cannot penalize the Worker. A `PENDING` row bound to the Job with a NULL `result_id` makes the graph invalid, so it stays `PENDING` and nothing is written (`IF-5`). A committed finalization is seen under the Job lock and answered `AlreadyTerminalNoop`. `had_rejected_receipt` separates "every on-time receipt was definitively rejected" from "no receipt".

Both methods take the optional owner-issued `report` sink and forward it unchanged to the unit of work, which publishes it once per operation (`DEC-P2A-DB-OWNERSHIP-01`). The `cleanup` field of the outcomes stays the legacy carrier.

A terminal graph is judged completely (C2): `CANCELLED` has no attempt, allocation or result effect; every other terminal Job has its attempt and a `RELEASED` allocation of the requested size; a signed settlement also needs one accepted row matching the signed result (identities and original bytes, compared inside the database), a contribution of the same Worker, and status, failure reason and original category equal to `classify_verified_values` (TV5, GA-7).

### `reconcile_settlement(expected)`

Read-only unit of work, one `SELECT` for the whole graph, therefore one snapshot. The unit of work only runs `READ COMMITTED`, so the single-statement option of `B-IF-07A` section 4 is used, not the `REPEATABLE READ` one. `FINALIZE`, `REJECT` and `FALLBACK` follow the decision table; unlisted combinations are `SettlementUnknown`; an unknown Job is `SettlementUnknown`; a read fault raises. `reconcile_settlement` never returns stored bytes and never reads `simulation_references`. A `HousekeepingExpectation` is refused with `TypeError` before any database work: no decision table exists for a housekeeping batch.

`NotSettled` is only a classification. It does not prove that the lost COMMIT rolled back. **No caller may re-drive on it until Gate B is accepted, and no production caller may invoke `deadline_fallback` before then (`GB-4`).**

`ContinueCandidateScan` is a hint: the consumer rescans the Job from `None` (`IF-2`).

## 4. Actual verification

Local, Windows host, own disposable PostgreSQL 16.15 container `gpm-pg-test-p2b15` (`127.0.0.1:55444`, UTC, data on tmpfs), `db_safety.py` guards, native logins through `restored_login_role_credentials`, serial run.

| Check | Result |
|---|---|
| Earlier base (#113 `88bb7f5` + `main` `7abbfe3` + #112 `63738c4`): dependency baseline | `PASS`, 296 passed |
| RED: new tests without the module | `FAIL` as expected, 2 collection errors (`ModuleNotFoundError`) |
| RED: new tests against a typed skeleton | `FAIL` as expected, 140 failed, 9 passed (type-only cases) |
| RED: cursor tuple compatibility case | `FAIL` as expected, 1 failed (`TypeError`) |
| Earlier base: 6 applicable mutations of the adapter | all detected (not repeated on the current base) |
| RED on the current base: shared types and terminal graph cases | `FAIL` as expected: 9 identity cases and 4 contradictory terminal graphs; the added `CANCELLED` case also failed on a bad seed, then fixed |
| GREEN on the current base: both new files and `test_finalization_repository*.py` | `PASS`: 234 passed, 8 xfailed (the xfails are P2B-14's) |
| Current base: `pytest backend/tests tests` | `FAIL`: 3821 passed, 13 xfailed, 18 failed |
| After `DEC-P2B-GATE-B-DIRECTION-01`: RED, 11 type-location cases | `FAIL` as expected; the 2 unbound-row cases (`IF-4`) passed at once, they pin existing behaviour |
| After that decision: both new files and `test_finalization_repository*.py` | `PASS`: 250 passed, 8 xfailed |
| Reconciled base (#128 `276a2fd`, `main` `787401c`): both new files, `test_finalization_repository*.py` and `test_unit_of_work*.py` before any change | `PASS`: 538 passed, 8 xfailed |
| RED on the reconciled base (shared codes, canonical mapping, C2 graphs, housekeeping refusal, report forwarding) | `FAIL` as expected: 11 failed |
| GREEN: both new files and `test_finalization_repository*.py` | `PASS`: 294 passed, 8 xfailed |
| Reconciled base: `pytest backend/tests tests` | `FAIL`: 4287 passed, 13 xfailed, 18 failed (the same four files as above, outside this slice) |
| `git diff --check` | clean |

The 18 failures are outside this slice: 13 in `test_cd_delivery.py` and 3 in `test_cd_final_remediation.py` (Windows host), plus `test_auth_session_browser_e2e.py` and `test_phase1_runtime_http_postgres_e2e.py` (this worktree has no `frontend/node_modules`). The P2B-13 session reports the same 18 on a pristine export of `main` `c619114`; that export was not rerun here.

**NOT_RUN:** the two browser tests in a complete environment, a non-UTC cluster time zone, CI.

### Traceability

| Test ID | Part proved here | State |
|---|---|---|
| `P2B-DRT-21` | on-time `PENDING` blocks; a receipt committed under the Job lock is seen; after only definitive rejections one `SYSTEM_FAULT`, one release, no signed result, contribution or aggregate | `PASS` for the fallback port; ingress and finalization are owner-role stand-ins |
| `P2B-DRT-50` | full decision table (database-free), native samples of each answer, single-statement snapshot against an uncommitted settlement | `PASS` for those parts; the "independent statements can build a partial graph" negative demonstration and late-outcome cases are `NOT_RUN` |
| `P2B-DRT-55` | bound `PENDING` and verifier-`REJECTED` rows with a NULL `result_id` block fallback and reconcile to `SettlementUnknown` | `PASS` for those; unbound `ACCEPTED` and verifier-`REJECTED` rows are proved not to block the claimed Job (`IF-4`, see the erratum in section 7); the global alert is `NOT_RUN`; `finalize_one` / `reject_candidate` parts belong to P2B-14 |
| `P2B-DRT-19`, `-22` fallback side | no contribution or aggregate on `SYSTEM_FAULT` | `PASS` for the fallback side only |
| `P2B-DRT-37`, `-39..49`, `-51..54`, `-57` | restart rescan, discovery, cycle liveness, fence, restart | `NOT_RUN` / `BLOCKED` |

## 5. BLOCKED

| Item | Blocked by |
|---|---|
| any re-drive after `NotSettled`; identity fence; unresolved-settlement set; recovery ledger; what a restarted Manager may write (`P2B-DRT-54`, `-57` (1)-(4)) | Gate B: ledger design not yet written or accepted |
| runtime wiring, Manager cycle, activation of the fallback loop | Gate B, TV1 orchestration, activation gates |
| `list_due_running_jobs` and candidate discovery | P2B-13 |
| real ingress and finalization races | P2B-12, P2B-14 (Gate A) |
| timeouts, retry, re-drive and escalation budgets; authorized-recovery authority and audit | `PENDING_PARAMS` |
| use of the cleanup report by a managed owner (this port only forwards the sink; `cleanup` is the legacy carrier, not proof of pool release) | runtime wiring |
| landing | #128 on `main`, exact-head CI, two independent human L2 reviews |

## 6. Gate B direction (`DEC-P2B-GATE-B-DIRECTION-01`)

| Question | Decision | Effect on this slice |
|---|---|---|
| `GB-1` restart rule | durable intent/fence ledger; identity persisted before mutation; unresolved fence survives restart; coherent graph reconciled before any re-drive | none built; needs a separate L2 design, reviewed before any migration or code |
| `GB-2` `G-RUNNING` after restart | never proves that an unknown COMMIT rolled back | `NotSettled` stays non-authorizing |
| `GB-3` rejected candidate of a lost `FINALIZE`, `G-RUNNING` | stays `SettlementUnknown`; the durable fence blocks fallback and re-drive | the answer is already `SettlementUnknown` (decision table test); the durable fence does not exist yet |
| `GB-4` production calls | none before Gate B acceptance; isolated test path allowed | adapter stays unwired |
| `GB-5` lifting a fence | only an explicitly authorized recovery owner, with exact-identity evidence and durable audit; no automatic clearing; re-drive budget `PENDING_PARAMS` | none built |

Still to design separately: ledger schema and ACL, intent atomicity, crash windows, lock order, retention, ownership, fail-closed startup and tests.

## 7. Interface decisions

- **IF-1.** Externally consumed deadline and reconciliation types moved to `finalization_contract.py`. Applied.
- **IF-2.** `ContinueCandidateScan` is a hint; rescan from `None`. Documented on the type. `candidate_discovery._page_parameters` of P2B-13 (`74fab96` when checked) still accepts only an exact `tuple`, so a canonical `PendingCursor` passed to it raises `TypeError`; that file is P2B-13's.
- **IF-3.** Invariant faults for a missing or `QUEUED` Job, `FallbackRolledBack` and `had_rejected_receipt` accepted; the flag is diagnostic, not authorization.
- **IF-4.** Rows are attributed by the trusted `bound_job_id` only. **Proposed erratum** to `P2B_UOW_INTERFACES.md` common contract item 9 and `P2B-DRT-55` (those files are not edited here): replace "only that Job is blocked" for an unbound `ACCEPTED` or verifier-`REJECTED` row with "no Job is blocked through `claimed_job_id`; the row is a global invariant break that is alerted and quarantined". **Open:** no slice yet owns that global alert and quarantine. A reconciliation that expects such a row answers `SettlementUnknown`.
- **IF-5.** Fallback leaves the Outbox row unchanged. Suppression of a new dispatch belongs to #126 at claim time and to the TV1 pre-send check; a late acknowledgement is fenced.
- **IF-6.** No audit event; the `D-04` hold is unchanged.

Follow-ups on the reconciled base:

- **IF-7.** `finalization_contract.py` (#128) still defines its own `FinalizationDecision` beside TV5's identical type in `jobs/reputation_policy.py`; replacing it is P2B-14's GA-7 integration. Until then this port calls `classify_verified_values` directly and #128's repository takes an injected policy.
- **IF-8.** The terminal graph rule exists twice (`FinalizationRepository` and this port), each tested against C2. One shared check would need both slices to agree on an owner.
- **IF-9.** No one reconciles an unknown housekeeping `COMMIT`; this port refuses it.

## 8. Notes and residual risk

- The snapshot aggregates every Inbox row of one Job by `bound_job_id`. Only `PENDING` rows are indexed (`ix_result_inbox_pending`), so the other states are found by scanning `result_inbox`, inside the Listing and Job locks on the fallback path.
- `EXPLAIN (ANALYZE, BUFFERS)` of the snapshot statement as `gpm_manager_app`, one local sample after `ANALYZE` with 3 rows for the Job and 50000 other settled rows: `Seq Scan on result_inbox` for the per-Job aggregate (50000 rows removed by filter, 910 shared buffers, about 9 ms of a 9.8 ms execution); the first-pending probe used `ix_result_inbox_pending`. The cost grows with the whole table while the Listing and Job locks are held. An index on `bound_job_id` is a schema change that needs its own approval; none is added. This is not a load or performance acceptance result.
- `clock_sql` is the T-D1 test clock: a trusted SQL fragment that only test composition passes.
- The `DB-R04` boundary applies: statements are fixed, parameterized data statements with no transaction control.

## 9. Draft PR text

**Title:** `feat(db): deadline fallback and settlement reconciliation port (TV2-P2B-15)`

**State:** Draft / hold. **Base:** `claude/p2b-14-finalize-prep-a2eb06` (PR #128).

> ## 1. Task and purpose
> - **Task:** TV2-P2B-15 under `DEC-PHASE2-BATCH-CODE-01 / TV2` and `DEC-P2B-PARALLEL-DELIVERY-01` (#113 comment 7354827429). Stacked on #128 at `34af4ee`.
> - **Author / module:** TV2, database and persistence.
> - **Change class:** L2.
> - **Goal:** `TX-DEADLINE-FALLBACK` and read-only `reconcile_settlement` on isolated paths.
> - **Out of scope:** runtime wiring, restart and recovery (Gate B), discovery, ingress, finalization, housekeeping, schema, grants, migrations, numeric budgets.
>
> ## 2. Traceability and approval
> - **Design:** `P2B_UOW_INTERFACES.md` `B-IF-05`, `B-IF-07`, `B-IF-07A` section 4; ADR-005 deadline rule; `DEC-P2B-GATE-A-SCOPED-01` (#128 comment 7356684808); `DEC-P2E-VERDICT-POLICY-03` section 3 (#73 comment 7365144133).
> - **Test design:** `P2B-DRT-21`, `-50`, `-55` (partial, see the handoff note).
> - **New table, service, role, dependency or grant:** No.
>
> ## 3. Changes and risks
> - Adapter, two test files, one handoff note. Nothing imports the adapter at runtime. Shared types are imported from #128's `finalization_contract.py`.
> - A due Job with no on-time pending receipt becomes `FAILED/SYSTEM_FAULT` with one release; no signed result, contribution or aggregate change. Contradictory graphs fail closed, terminal ones included.
> - **Migration:** none. **Rollback:** revert; the module is unwired.
>
> ## 4. Actual verification
> See section 4 of `docs/development/handoffs/phase2/TV2_P2B15_DEADLINE_FALLBACK.md`. CI: `NOT_RUN` until pushed.
>
> ## 5. Blockers and questions for the lead
> Gate B direction and interface decisions are recorded in sections 6 and 7 of that note. The cursor conflict with P2B-13 `74fab96` remains. Landing also needs #128, then #123 before runtime integration. `NotSettled` permits no re-drive until Gate B is closed.
>
> ## 6. Reviewer and merge gate
> - [ ] Two independent human L2 reviews. No self-approval, no merge.
