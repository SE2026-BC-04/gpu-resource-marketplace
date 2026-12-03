# TV2-P2B-15: deadline fallback and settlement reconciliation (isolated slice)

**Owner:** TV2. **Status:** implemented and tested in isolation; not wired; restart and recovery behaviour `BLOCKED` on Gate B. Nothing here is a landing, activation or merge approval.

## 1. Authorization and pins

- `DEC-PHASE2-BATCH-CODE-01 / TV2` (PR #66 comment 7341337690), `P2B-15` row.
- `DEC-P2B-PARALLEL-DELIVERY-01` (PR #113 comment 7354827429): fallback and settlement reconciliation "on accepted isolated paths"; Gate B-dependent restart, recovery and fresh-write behaviour stays blocked.
- `DEC-P2B-GATE-A-SCOPED-01` (PR #128 comment 7356684808): IF-2 shared contract module, IF-5, IF-6, IF-7.
- `DEC-P2E-VERDICT-POLICY-03` section 3 (PR #73 comment 7365144133): `deadline_fallback` outcome names and eligibility rules.
- Branch `feat/tv2-p2b-15-deadline-fallback`, stacked on PR #128 head `34af4ee99928361dd28511632a7b52a9e5eb0c53`, which contains `main` `c6191147602eeb6dbfb1a6b5f32499f7196c0fc7` (#112, #113, #121). `unit_of_work.py` is unchanged from that `main` (blob `07dc45416baa450cac9f7c81ec6aa42359fc959c`).
- Change class: L2 proposed (concurrency, capacity release, Job terminal state).
- Contract read: `P2B_UOW_INTERFACES.md` common contract, `B-IF-05`, `B-IF-07`, `B-IF-07A` section 4. These sections are still `PENDING_ACK` / `PROPOSED_FOR_ACK` in the checked-in text; this slice relies on the TV1 batch decision above, which is not a signature of TV3 or TV5.

## 2. Files

| File | Content |
|---|---|
| `backend/src/gpu_marketplace/repositories/deadline_fallback.py` | `PostgresDeadlineSettlement`: `deadline_fallback`, `reconcile_settlement`, typed outcomes, pure classifiers |
| `backend/tests/test_deadline_fallback.py` | database-free decision table |
| `backend/tests/test_deadline_fallback_postgres.py` | native `gpm_manager_app` proofs at R2 |
| this note | |

Shared types (expectations, `PendingCursor`, `AlreadyTerminalNoop`, `CommitOutcomeUnknown`, `SettlementInvariantBroken`, definitive codes) are imported from P2B-14's `repositories/finalization_contract.py`; no second copy, and that file is not edited. Outcomes only this port produces stay in `deadline_fallback.py`.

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

### `reconcile_settlement(expected)`

Read-only unit of work, one `SELECT` for the whole graph, therefore one snapshot. The unit of work only runs `READ COMMITTED`, so the single-statement option of `B-IF-07A` section 4 is used, not the `REPEATABLE READ` one. `FINALIZE`, `REJECT` and `FALLBACK` follow the decision table; unlisted combinations are `SettlementUnknown`; an unknown Job is `SettlementUnknown`; a read fault raises. `reconcile_settlement` never reads stored bytes or `simulation_references`.

`NotSettled` is only a classification. **No caller may re-drive on it until Gate B is closed.**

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
| `git diff --check` | clean |

The 18 failures are outside this slice: 13 in `test_cd_delivery.py` and 3 in `test_cd_final_remediation.py` (Windows host), plus `test_auth_session_browser_e2e.py` and `test_phase1_runtime_http_postgres_e2e.py` (this worktree has no `frontend/node_modules`). The P2B-13 session reports the same 18 on a pristine export of `main` `c619114`; that export was not rerun here.

**NOT_RUN:** the two browser tests in a complete environment, a non-UTC cluster time zone, CI.

### Traceability

| Test ID | Part proved here | State |
|---|---|---|
| `P2B-DRT-21` | on-time `PENDING` blocks; a receipt committed under the Job lock is seen; after only definitive rejections one `SYSTEM_FAULT`, one release, no signed result, contribution or aggregate | `PASS` for the fallback port; ingress and finalization are owner-role stand-ins |
| `P2B-DRT-50` | full decision table (database-free), native samples of each answer, single-statement snapshot against an uncommitted settlement | `PASS` for those parts; the "independent statements can build a partial graph" negative demonstration and late-outcome cases are `NOT_RUN` |
| `P2B-DRT-55` | bound `PENDING` and verifier-`REJECTED` rows with a NULL `result_id` block fallback and reconcile to `SettlementUnknown` | `PASS` for those; unbound rows `NOT_RUN` (question IF-4); `finalize_one` / `reject_candidate` parts belong to P2B-14 |
| `P2B-DRT-19`, `-22` fallback side | no contribution or aggregate on `SYSTEM_FAULT` | `PASS` for the fallback side only |
| `P2B-DRT-37`, `-39..49`, `-51..54`, `-57` | restart rescan, discovery, cycle liveness, fence, restart | `NOT_RUN` / `BLOCKED` |

## 5. BLOCKED

| Item | Blocked by |
|---|---|
| any re-drive after `NotSettled`; identity fence; unresolved-settlement set; recovery ledger; what a restarted Manager may write (`P2B-DRT-54`, `-57` (1)-(4)) | Gate B |
| runtime wiring, Manager cycle, activation of the fallback loop | Gate B, TV1 orchestration, activation gates |
| `list_due_running_jobs` and candidate discovery | P2B-13 |
| real ingress and finalization races | P2B-12, P2B-14 (Gate A) |
| timeouts, retry, re-drive and escalation budgets; authorized-recovery authority and audit | `PENDING_PARAMS` |
| authoritative per-operation cleanup evidence (the `cleanup` field here is the legacy #113 carrier, not proof of pool release) | #123 / #121, `DB-R07` |
| landing | #128 on `main`, exact-head CI, two independent human L2 reviews |

## 6. Gate B questions for TV1

- **GB-1.** Which restart rule: (a) rebuild unresolved fences from a durable alert or recovery ledger, or (b) fail-closed reclassification from a coherent snapshot before any fresh write? Option (a) needs a durable location that R1/R2 do not provide, so a separate L2 schema or grant decision.
- **GB-2.** Under (b), an identity whose COMMIT was lost and never classified before a kill looks exactly like `G-RUNNING` after restart. Is "`G-RUNNING`, then the locked port rechecks and writes at most once" an acceptable classification, or must such an identity stay blocked? The snapshot alone cannot tell the two apart.
- **GB-3.** Concrete case: the expected row is definitively `REJECTED` while the lost call was `FINALIZE`, graph `G-RUNNING`. `reconcile_settlement` answers `SettlementUnknown` and the process-local fence holds the Job. After a restart the fence is gone, the graph is valid and no on-time `PENDING` row remains, so `deadline_fallback` would write `SYSTEM_FAULT`. Is that acceptable, and if not, what durable fact must stop it?
- **GB-4.** May the Manager be wired to call `deadline_fallback` at all before Gate B closes, or is every call from a restarted process a fresh write covered by the gate?
- **GB-5.** Who may lift a `SettlementUnknown` fence, with which audit trail, and what bounds the re-drive budget after `NotSettled`?

## 7. Interface questions for TV1

Answered by `DEC-P2B-GATE-A-SCOPED-01`: one shared contract module (applied by import); post-terminal housekeeping belongs to P2B-14.

- **IF-1.** The deadline outcomes (`SystemFaultFinalized`, `ContinueCandidateScan`, `NotYetDue`, `FallbackRolledBack`) and the reconciliation answers stay in `deadline_fallback.py`, because the shared module sits in P2B-14's file. Should they move there, and in which PR?
- **IF-2.** Conflict with P2B-13 (local head `74fab96`): `_page_parameters` accepts only `type(after) is tuple`, so passing the canonical `PendingCursor` to `iter_eligible_inbox` raises `TypeError: a cursor must be a (datetime, uuid.UUID) pair` (reproduced). Also, that read returns rows strictly after its cursor, so a consumer of `ContinueCandidateScan` must not pass `first_pending_cursor` as the starting cursor, or it skips that very row. It should scan from `None`.
- **IF-3.** The `B-IF-07` signature has no outcome for an unknown or `QUEUED` Job. This port raises `SettlementInvariantBroken` for both, and returns `FallbackRolledBack` for a definite COMMIT rollback. Confirm, together with the added `had_rejected_receipt` field.
- **IF-4.** `P2B-DRT-55` expects unbound `ACCEPTED` or verifier-`REJECTED` rows to block "that Job". An unbound row can only be attributed through the untrusted `claimed_job_id`. This adapter attributes by `bound_job_id` only, so such a row does not block fallback. Which is wanted? (A DDL CHECK would be a separate R1 decision.)
- **IF-5.** Fallback leaves the Job's Outbox row as it is. A `PENDING` or `CLAIMED` row of a terminal Job can still be claimed and dispatched by the normal Outbox ports. Is that intended (P2B-11)?
- **IF-6.** No audit event is written (`D-04` is on hold).

## 8. Notes and residual risk

- The snapshot aggregates every Inbox row of one Job by `bound_job_id`. Only `PENDING` rows are indexed (`ix_result_inbox_pending`), so the other states are found by scanning `result_inbox`, inside the Listing and Job locks on the fallback path. This needs `EXPLAIN` under load before runtime; no index is added here.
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
> Gate B questions GB-1..GB-5 and interface questions IF-1..IF-6 in that note. IF-2 is a concrete cursor conflict with P2B-13 `74fab96`. Landing also needs #128, then #123 before runtime integration. `NotSettled` permits no re-drive until Gate B is closed.
>
> ## 6. Reviewer and merge gate
> - [ ] Two independent human L2 reviews. No self-approval, no merge.
