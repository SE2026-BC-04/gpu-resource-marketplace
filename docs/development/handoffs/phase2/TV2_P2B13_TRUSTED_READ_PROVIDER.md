# TV2-P2B-13: trusted verification read provider

**Owner:** TV2 · **Status:** implemented and tested locally; **not merged, not mounted, not ACKed** · **Date:** 2026-12-02

**Authority:** TV1 handoff, PR #113 comment 7347114987; decision `DEC-P2C-TRUSTED-READ-01`, PR #104 comment 7347005821. Consumer types and port: `backend/src/gpu_marketplace/result_verification/trusted_snapshot_v1.py` (TV3, on `main` at `05f342f`).

This slice is only the read provider named in that handoff. It does not complete `TV2-P2B-13` as first listed in `HANDOFF_TV2_Phase2B_v1.1.md` (candidate query/state unit of work); candidate discovery (`B-IF-05`, `B-IF-07A`) is not part of it.

## 1. Dependencies

| Needs | State on 2026-12-02 | Effect |
|---|---|---|
| Shared unit of work, PR #113, commit `88bb7f5` (`DEC-P2B-UOW-OWNERSHIP-01` remediation) | Pushed (source tree `0e5b545`); Draft, not merged; two decisions open with TV1 (comment 7351665512) | This branch is fast-forwarded to it. It cannot merge before #113 |
| TV3 consumer types, PR #104 | Merged | Already in `88bb7f5` through its merge of `main` (`05f342f`) |
| Manager column grants, PR #112 (`63738c4`, revision `0007_phase2b_r2_grants`) | Draft, not merged | Every column the provider reads is in that revision. Without it the native tests are skipped as `NOT_RUN` |

No grant, migration, table, role, configuration value or runtime wiring is added.

## 2. Contract as implemented

`PostgresTrustedVerificationReadV1(sessions, *, lock_timeout_ms, statement_timeout_ms, max_bytes, max_depth)` in `repositories/trusted_verification_read.py`. All four values are required and have no default. The provider builds the shared `PostgresUnitOfWork` itself with `MANAGER_IDENTITY`, so a caller cannot hand it another identity.

`read_verification_snapshot(inbox_id)` runs one read-only `READ COMMITTED` unit of work with no row lock.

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

### Consistency strategy (proposed for TV1/TV3 review)

The signed `key_id` exists only inside the retained bytes, so one SQL statement cannot select the key row without a second JSON parser in SQL.

1. Statement 1 reads `state`, `original_envelope_raw`, `envelope_sha256`. TV3's `read_signed_key_id_v1` takes the `key_id` from them.
2. Statement 2 reads the Inbox row joined to its bound attempt and Job, with `LEFT JOIN worker_public_keys` on `key_id` alone. PostgreSQL gives one `READ COMMITTED` statement one snapshot, and every value handed out comes from this statement.
3. If statement 2 does not show the same bytes and hash on a row still `PENDING`, there is no snapshot. No retry.

The isolation level is unchanged. That a single statement sees one snapshot is PostgreSQL behaviour relied on here; the tests commit changes between the two statements, not in the middle of the second one.

## 3. Traceability

`F` = `test_trusted_verification_read.py` (no database), `N` = `test_trusted_verification_read_postgres.py` (native `gpm_manager_app` login).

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

## 4. Open items for other owners

| Item | Owner | Detail |
|---|---|---|
| Stale key lookup wording | TV3, TV1 | `Phase_2C_v0.9.md` (lines 109, 164, 294, 454, 465, 468, 646) and `B-IF-05` describe the lookup as `(worker_id, key_id)`. `DEC-P2C-TRUSTED-READ-01`, the verifier's key lookup boundary and `KEY_WORKER_MISMATCH` need a lookup by the `key_id` primary key without a Worker filter, which is what is implemented. TV2 confirmed following the decision on 2026-12-02. No file of another owner is changed here |
| NULL `result_id` has no outcome of its own | TV3, TV1 | An invariant break and a transient outage reach the caller as the same exception; only the log record tells them apart. A distinct outcome needs an interface change |
| Cleanup status stops at the bridge | TV1, TV3 | The provider sets `uow_cleanup` on what it raises, but `read_and_verify_v1` re-raises a fresh `TrustedReadUnavailableV1`. An executor owner that must act on unresolved cleanup has to call the provider directly or the bridge has to carry the status |
| Parser limits and timeouts | TV1, TV3, TV5 | Values stay `PENDING_PARAMS`. Nothing checks that provider and consumer received the same limits |
| Coherence strategy | TV1, TV3 | Section 2 needs their review |
| Statement boundary residual (`DB-R04`) | TV1 | Unsettled (#113 comment 7351665512). The provider sends two constant textual `SELECT` statements; a narrower boundary would have to be rechecked against them |
| Cleanup ownership (`DB-R07`) | TV1, TV2 | Unsettled (same comment): how `uow_cleanup`, in particular `UNRESOLVED`, reaches the owner before wiring with #110 / #111, and what evidence it retains. The provider only passes the status on |
| Grants and unit of work | TV2 (merge needs reviewers) | #112 and #113 first |

Gate A locked recheck, key admission (G1), runtime wiring and activation remain on hold.

## 5. Verification (2026-12-02, local)

Windows host; a separate disposable PostgreSQL 16.15 cluster on loopback (time zone `Asia/Bangkok`) with the `db_safety.py` guards. The branch tree is commit `88bb7f5` (#113) plus the files of this slice. "Combined" is a temporary copy of that tree with the files of PR #112 (`63738c4`) laid over it; nothing of it is on this branch.

| Check | Tree | Result |
|---|---|---|
| `test_trusted_verification_read.py` | branch | 55 passed |
| `test_trusted_verification_read_postgres.py` | combined | 19 passed (`Asia/Bangkok` and `PGTZ=UTC`) |
| `test_trusted_verification_read_postgres.py` | branch | `NOT_RUN`, 19 skipped (needs #112) |
| Mutations: Worker filter on the key join, inner key join, no state recheck, no NULL `result_id` check (run on the `0588a5a` base) | combined | each fails at least one native test |
| Mutations: ownership loss not mapped; error raised inside the handler | combined | each fails three tests |
| `pytest backend/tests tests` | combined | 3322 passed, **18 failed** |
| `pytest backend/tests tests` | branch | 3175 passed, **18 failed**, 19 skipped |
| CI of this slice | | `NOT_RUN` (nothing pushed) |

The 18 failures are the same set in both runs, and the same set fails on an export of `origin/main` (`05f342f`): 16 in `test_cd_delivery.py` and `test_cd_final_remediation.py` (Windows host, for example `os.fchmod` is missing) and 2 browser end-to-end tests (frontend dependencies not installed in these trees).

Commands, run from the root of the tree under test with the three `db_safety.py` variables set:

```
uv run --project backend --locked --group dev pytest backend/tests/test_trusted_verification_read.py -q
uv run --project backend --locked --group dev pytest backend/tests/test_trusted_verification_read_postgres.py -q
uv run --project backend --locked --group dev pytest backend/tests tests -q -rfs
```
