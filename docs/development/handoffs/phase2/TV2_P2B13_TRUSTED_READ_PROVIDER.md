# TV2-P2B-13: candidate discovery and trusted verification read

**Owner:** TV2 · **Status:** implemented and tested locally; **not merged, not mounted, not ACKed** · **Date:** 2026-12-03

**Authority:**

- Slice and prerequisites: `DEC-PHASE2-BATCH-CODE-01 / TV2` (#66 comment 7341337690): P2B-13 is the candidate locator/state and D-20 discovery reads, with scoped bounded pagination and rechecks; settlement mutations stay subject to their own prerequisites.
- Parallel development on pinned revisions: `DEC-P2B-PARALLEL-DELIVERY-01` (#113 comment 7354827429): bounded detached reads, no invented grant or lock order, D-20 activation conditions preserved.
- Contract closure: `DEC-P2B-BATCH-CLOSEOUT-02` (#113 comment 7367742382) and #136 comment 7367780243: terminal-Job pending read (A3), `DRT-40` wording (B1), `scanned_through` (B2), key lookup (B3), shared `PendingCursor`, landing after #128 or an explicit shared-type dependency.
- Cursor and discovery closeout, report forwarding: `DEC-P2B-DISCOVERY-CLOSEOUT-03` (#136, TV1).
- Trusted read: TV1 handoff, #113 comment 7347114987; `DEC-P2C-TRUSTED-READ-01`, #104 comment 7347005821. Consumer types and port: `result_verification/trusted_snapshot_v1.py` (TV3).

`HANDOFF_TV2_Phase2B_v1.1.md` also lists non-winner housekeeping under P2B-13. #66 and A1 of the closure decision place the write under P2B-14 (#128), so **this slice holds reads only** and writes nothing.

## 1. Dependencies

Landed on `main` `c6191147602eeb6dbfb1a6b5f32499f7196c0fc7`: merges of #112, #113 and #121 (the #113 head `88bb7f5` and the #112 head `63738c4` are ancestors of it).

**Not landed:** #128. Its head `276a2fd11f857b5b2e5d841db3ed02722e16c93e` is merged into this branch as an explicit dependency for `finalization_contract.py`, so the diff against `main` also shows the #128 files until it lands. **This slice lands after #128.**

| Needs | From |
|---|---|
| Shared unit of work, with the consumer review checklist of `DB-R04` / `DB-R07` in its module docstring | PR #113 |
| Manager column grants, revision `0007_phase2b_r2_grants` | PR #112 |
| TV3 consumer types of the trusted read | PR #104 |
| `PendingCursor` of `finalization_contract.py` | PR #128 (open) |
| Cleanup report sink of the unit of work (`DEC-P2A-DB-OWNERSHIP-01`) | PR #123, on `main` `6077fba` |

The runtime integration hold on the unit of work stays. No grant, migration, table, index, role, configuration value or runtime wiring is added.

## 2. Contract as implemented

Every value without a default is a required argument. Both classes build the shared `PostgresUnitOfWork` themselves with `MANAGER_IDENTITY`, so a caller cannot hand them another identity. Every call is one read-only `READ COMMITTED` unit of work with no row lock, and returns detached immutable values after the Session is released.

**Cleanup report seam.** All four discovery reads and `read_verification_snapshot` take the optional keyword `report: UowCleanupReportSink | None = None` and hand it to the unit of work, the shape `claim_one` / `settle` of P2B-11 use. The unit of work calls it once, after cleanup and before the result or failure leaves. An argument refused before the unit of work publishes nothing. TV3's port and `read_and_verify_v1` are unchanged and do not pass it: a managed caller, GA-6 included, binds the sink around the provider method. This shape is TV2's proposal for the seam to coordinate with TV3 and GA-6.

### 2.1 Discovery reads

`PostgresCandidateDiscovery(sessions, *, lock_timeout_ms, statement_timeout_ms)` in `repositories/candidate_discovery.py`.

| Method | Rows | Order | Page cursor |
|---|---|---|---|
| `iter_eligible_inbox(job_id, cursor, bound) -> Batch(candidates, has_more, scanned_through)` (`B-IF-05`) | `PENDING`, `received_at < hard_deadline_at` of the bound attempt, this Job; the Job status is not filtered | `(received_at, id)` | `scanned_through` is the key of the last returned candidate; `None` for an empty page (B2) |
| `list_pending_candidates(after, bound) -> CandidateBatch(candidates, has_more, next_after)` (`B-IF-07A` §1) | the same, across Jobs, bound Job `RUNNING` | `(received_at, id)` | `next_after` only when `has_more` |
| `list_terminal_pending_rows(after, bound) -> CandidateBatch(candidates, has_more, next_after)` (A3) | `PENDING` rows whose bound Job is `COMPLETED`, `FAILED` or `CANCELLED`, whatever the receive time | `(received_at, id)` | `next_after` only when `has_more` |
| `list_due_running_jobs(after, bound) -> DueBatch(jobs, has_more, next_after)` (`B-IF-07A` §2) | Job `RUNNING` with `clock_timestamp() >= hard_deadline_at` | `(hard_deadline_at, job_id)` | `next_after` only when `has_more` |

- The candidate cursor is the shared `PendingCursor` of `finalization_contract.py`; a plain pair of the same values is also accepted, as the contract says it compares equal. Its time zone and UUID are validated before any Session. The due-Job cursor is `(hard_deadline_at, job_id)` and refuses a `PendingCursor`.
- `ContinueCandidateScan(first_pending_cursor)` is a hint: the caller rescans from `None` and never uses it as an exclusive start, which would skip the blocking row (B2).
- The terminal-Job read returns one locator per leftover row, so one Job can appear several times. It keeps no durable cursor, picks no rejection code and does not judge whether the terminal graph is consistent.
- A candidate is `(inbox_id, job_id, attempt_id, received_at)`; a due Job is `(job_id, hard_deadline_at)`. No signed bytes and no hash are selected.
- `bound` is a positive integer chosen by the caller; one extra row is read to answer `has_more`. No maximum is invented (`PENDING_PARAMS`).
- `DependencyUnavailable` and `TransactionOwnershipLost` of the unit of work propagate unchanged. No batch is returned beside them and nothing is retried.
- Everything returned is a hint. An empty page, `has_more = False` or an exhausted cursor proves nothing; the locked write ports decide. Cursors, deferred sets, budgets and the cycle belong to the caller (`B-IF-07A` §3, TV1).

### 2.2 Trusted verification read

`PostgresTrustedVerificationReadV1(sessions, *, lock_timeout_ms, statement_timeout_ms, max_bytes, max_depth)` in `repositories/trusted_verification_read.py`.

| Situation | Result |
|---|---|
| Row `PENDING`, evidence readable | `VerificationSnapshotV1`, returned after the Session is released |
| No row with the signed `key_id`, in a statement that succeeded | snapshot with `KEY_ABSENT` |
| Key row of another Worker, or retired | snapshot with that row, unfiltered |
| Row missing, `ACCEPTED` or `REJECTED` | `TrustedReadUnavailableV1` |
| Row left `PENDING`, or bytes or hash differ, between the two statements | `TrustedReadUnavailableV1` |
| `PENDING` row with NULL `result_id` (`B-IF-07` item 9) | `TrustedReadUnavailableV1`, error log `trusted_read_invariant_break` |
| Row the consumer types cannot hold | `TrustedReadUnavailableV1`, error log `trusted_read_row_unreadable` |
| Wrong identity, permission error, timeout, lost connection, cleanup failure | `TrustedReadUnavailableV1`, never `KEY_ABSENT` |
| The unit of work reports lost transaction ownership | `TrustedReadUnavailableV1`; neither its cause nor its context holds the value that was read |
| Retained bytes fail the hash check or the strict parse while reading `key_id` | the verifier's own fault (`EvidenceIntegrityError`, `ParserDriftError`) |

Nothing is written in any case. The Job status and the deadline are deliberately not filtered: the port contract names only the `PENDING` candidate, and the locked recheck of the finalization ports (`B-IF-07`) stays authoritative.

**Consistency strategy (proposed for review).** The signed `key_id` exists only inside the retained bytes, so one SQL statement cannot select the key row without a second JSON parser in SQL.

1. Statement 1 reads `state`, `original_envelope_raw`, `envelope_sha256`. TV3's `read_signed_key_id_v1` takes the `key_id` from them.
2. Statement 2 reads the Inbox row joined to its bound attempt and Job, with `LEFT JOIN worker_public_keys` on `key_id` alone. PostgreSQL gives one `READ COMMITTED` statement one snapshot, and every value handed out comes from this statement.
3. If statement 2 does not show the same bytes and hash on a row still `PENDING`, there is no snapshot. No retry.

That a single statement sees one snapshot is PostgreSQL behaviour relied on here; the tests commit changes between the two statements, not in the middle of the second one.

### 2.3 Consumer review checklist (`DB-R04`, `DB-R07`)

| Restriction (#113 comment 7354827429; unit of work module docstring) | This slice |
|---|---|
| Reviewed parameterized data statements only | Six constant textual `SELECT` statements with bound parameters |
| No transaction-control fragment, no session- or transaction-changing function | None; `clock_timestamp()` in the due-Job statement reads only |
| No hook that acquires a connection or changes transaction ownership | The adapters install none; only tests add cursor events |
| `Cleanup` / `uow_cleanup` is not authoritative proof of reservation release | The adapters only pass it on and take no admission decision. Authoritative evidence is the #123 report, forwarded as above; admission through #121 is not wired |

The accepted `DB-R04` residual stays: a marker read after the body cannot undo an earlier unauthorized commit, and a body that raises is not rechecked.

## 3. Traceability

`D` = `test_candidate_discovery.py`, `DN` = `test_discovery_postgres.py`, `F` = `test_trusted_verification_read.py`, `N` = `test_trusted_verification_read_postgres.py`. `D` and `F` use no database; `DN` and `N` log in as the native runtime roles.

| Test ID | Covered here | Not covered here |
|---|---|---|
| `P2B-DRT-06` | later rows are reached by paging (`DN`) | rejection, finalization, absence of `SYSTEM_FAULT` (P2B-14/15) |
| `P2B-DRT-37` | a new instance rescans from `None`; a settled row is not returned (`DN`) | killed finalizer process (P2B-14) |
| `P2B-DRT-39` | filters, global order, ties, cursor, empty page (`DN`) | `PrecedingPending` from `finalize_one` (P2B-14) |
| `P2B-DRT-40` | native Manager with existing grants, explicit columns, no write; API login refused by the port; the candidate statements, the terminal-Job one included, are `42501` for the API; the due-Job statement is refused by the identity check, not by SQL (B1, grants unchanged) (`DN`) | `reconcile_settlement` (P2B-15) |
| `P2B-DRT-41` | filter, order, ties, PAUSED Listing, both cursor fields (`DN`) | hint versus recheck and the finalize/fallback race (P2B-15) |
| `P2B-DRT-51`, `-52` | continuation from an examined item; a later commit is found from `None` (`DN`) | the cycle's progress cursor, budgets and wrap (TV1) |
| `P2B-DRT-53`, `-54`, `-57` | none | cycle and write ports |

Closure decision items: shared cursor accepted and handed out (`D`: `test_a_candidate_read_accepts_the_shared_pending_cursor`, `test_a_candidate_read_hands_out_the_shared_pending_cursor`, `test_the_fields_of_a_pending_cursor_are_validated`; `DN`: `test_the_shared_pending_cursor_round_trips_through_the_candidate_reads`); terminal-Job read (`DN`: `test_terminal_job_rows_left_pending_are_found_in_order_whatever_their_receive_time`, `test_a_cancelled_job_is_terminal_and_a_queued_or_running_one_is_not`, `test_the_terminal_read_writes_nothing_waits_for_no_lock_and_is_refused_to_the_api`).

**Key lookup erratum (B3):** the trusted read looks the key up by `key_id` alone, so a key of another Worker is `KEY_WORKER_MISMATCH` and not an absent key; an unavailable read is never absence. `(worker_id, key_id)` wording in `Phase_2C_v0.9.md` (lines 109, 164, 294, 454, 465, 468, 646) and `B-IF-05` is superseded; those files belong to their owners and are not edited here.

Trusted read obligations:

| Obligation | Evidence |
|---|---|
| Explicit limits and timeouts, no defaults | F: `test_every_budget_is_a_required_keyword_without_default`, `test_an_unusable_parser_limit_is_refused_at_construction` |
| Native Manager identity | F: `test_only_the_native_manager_identity_may_read`; N: `test_only_the_native_manager_login_gets_a_snapshot` |
| Short read-only unit of work, no lock | F: `test_one_read_only_manager_unit_of_work_that_never_commits`; N: `test_the_read_waits_for_no_row_lock_of_a_finalizer` |
| Coherent view, fail closed on drift | F: `test_every_snapshot_value_comes_from_the_second_statement`, `test_drift_between_the_two_statements_fails_closed`; N: `test_a_candidate_settled_between_the_statements_fails_closed`, `test_a_key_registered_between_the_statements_is_in_the_snapshot` |
| Bound context, never the signed claim | N: `test_the_context_is_the_one_the_row_is_bound_to_not_the_signed_claim` |
| Lookup by `key_id` without Worker filter; retired key | N: `test_a_key_registered_to_another_worker_is_key_worker_mismatch`, `test_a_retired_key_still_verifies_its_receipt` |
| Definitive absence versus outage | N: `test_a_key_id_with_no_row_is_definitively_absent`, `test_an_unreadable_key_registry_is_unavailable_and_never_absent`; F: `test_a_dependency_failure_is_unavailable_and_never_key_absent` |
| Missing or settled candidate | N: `test_an_unknown_inbox_id_is_unavailable`, `test_a_settled_candidate_is_unavailable` |
| Verifier faults stay faults | F: `test_a_fault_of_the_key_id_read_stays_that_fault_after_release`; N: `test_drift_of_the_retained_bytes_stays_a_verifier_fault` |
| Detached values, cleanup before the verifier | F: `test_release_is_complete_before_the_verifier_runs`; N: `test_the_native_manager_reads_a_detached_snapshot_that_verifies_and_writes_nothing` |
| Lost transaction ownership | F: `test_lost_transaction_ownership_is_unavailable_and_carries_no_snapshot`, `test_an_ownership_check_that_cannot_run_is_unavailable`; N: `test_a_transaction_replaced_under_the_read_gives_no_snapshot` |
| Cleanup failure and lost connection | F: `test_a_cleanup_failure_gives_no_snapshot_and_reports_the_cleanup`; N: `test_a_backend_lost_between_the_statements_is_unavailable_and_releases_the_connection`, `test_a_rollback_fault_on_a_real_connection_gives_no_snapshot` |

Drift of the retained bytes or hash between the two statements is covered only without a database.

## 4. Open items for TV1

| Item | Detail |
|---|---|
| Non-winner housekeeping is not in this slice | A1/A2 of the closure decision place the write on #128 (P2B-14), whose merged head carries it. This slice supplies the discovery read only; calling one from the other is runtime wiring and stays held |
| Cross-Job read cost | `ix_result_inbox_pending` leads with `bound_job_id`, the due-Job filter calls `clock_timestamp()`, and the terminal-Job read filters on the Job status. No plan or latency was measured; whether an index is needed stays a measurement item |
| Cycle adapter | The merged coordinator (#65) asks for one candidate and one deadline evaluation per call; mapping pages and cursors onto those ports is TV1's |
| NULL `result_id` has no outcome of its own | The trusted read reports an invariant break and an outage as the same exception; only the log record differs |
| Cleanup status stops at the bridge | `read_and_verify_v1` re-raises a fresh `TrustedReadUnavailableV1`, so the status the provider sets is lost there |
| Parser limits and timeouts | Values stay `PENDING_PARAMS`; nothing checks that provider and consumer received the same limits |
| Activation | D-20 runtime and recovery conditions, G1, wiring, independent technical review of the affected source and branch protection remain open |

## 5. Verification (2026-12-03, local)

Windows host; own disposable PostgreSQL 16.15 cluster on loopback port 55446 (time zone `Asia/Bangkok`) with the `db_safety.py` guards. "Merged" is a scratch export of the merge of `6524361` with `main` `c619114` (merged tree `db1f99d`, no conflict) plus the working files of this slice.

| Check | Tree | Result |
|---|---|---|
| The four P2B-13 test files (`D` 73, `DN` 25, `F` 55, `N` 19) | merged, rerun on branch merge `74fab96` | 172 passed, none skipped |
| `DN` and `N` with `PGTZ=UTC` | `74fab96` | 44 passed |
| `pytest backend/tests tests` | merged, rerun on `74fab96` | 3759 passed, 5 xfailed, **18 failed** (same failure list in both runs) |
| The four files holding those failures | `main` `c619114` export | the same 18 failed, 85 passed |
| `D` and `DN` before the module existed | before the landing | collection error `ModuleNotFoundError` (RED) |
| `DN` and `N` with `PGTZ=UTC` | `main` `7abbfe3` + #112 overlay, before the landing | 44 passed |
| 12 mutations of the discovery statements and page logic | same overlay | all killed. The inclusive-cursor mutation first hung an unbounded test loop; the run was stopped, the loop bounded and the mutation rerun |
| The four P2B-13 test files (`D`, `DN`, `F`, `N`) after the closure changes | `ebfa9a3` (with #128 `276a2fd`) | 219 passed, none skipped |
| `DN` and `N` with `PGTZ=UTC` | `ebfa9a3` | 52 passed |
| `pytest backend/tests tests` | `ebfa9a3` | 3909 passed, 13 xfailed, **18 failed** (same failure list as at `74fab96`) |
| Closure tests before the change | `75adb9a` + #128 `34af4ee` | `D`: 34 failed, 78 passed (RED) |
| The four P2B-13 test files with report forwarding | `6c76451` (main `6077fba`, #128 `276a2fd`) | 242 passed, none skipped |
| `DN` and `N` with `PGTZ=UTC` | `6c76451` | 54 passed |
| `pytest backend/tests tests` | `6c76451` | 4019 passed, 13 xfailed, **18 failed** (same failure list as before) |
| Report forwarding tests before the change | `main` merge `95f5e61` | `D` and `F`: 21 failed, 167 passed (RED) |
| CI of this slice | | not run when this note was written; see the pull request checks |

The 18 failures are 16 in `test_cd_delivery.py` and `test_cd_final_remediation.py` (Windows host, for example `os.fchmod` is missing) and 2 browser end-to-end tests (frontend dependencies not installed in these trees). They are not reported as passed.

```
uv run --project backend --locked --group dev pytest backend/tests/test_candidate_discovery.py backend/tests/test_discovery_postgres.py backend/tests/test_trusted_verification_read.py backend/tests/test_trusted_verification_read_postgres.py -q
uv run --project backend --locked --group dev pytest backend/tests tests -q -rfs
```
