# TV2-P2B-12: Inbox ingress provider (`TX-INBOX-INGRESS`)

**Owner:** TV2. **Status:** implemented and tested; Draft, not wired, not mounted, not accepted.

## 1. Pinned dependencies

Base: `main` at `fd719a358caf0f79bd3bcc00b28f985b13778275`, tree `7208636be3666b2b4707e73ad2334ebff6091832`. This includes the landed R2 grants (#112), shared unit of work (#113), shared cleanup contract (#121), accepted `ResultIngressPort` (#109), and later accepted main changes. The PR branch was refreshed by an ordinary merge from this base.

First developed on an uncommitted merge of #113 `88bb7f5`, `main` `7abbfe3` and #112 `63738c4`, then moved unchanged onto the base above.

Decisions followed: `DEC-P2C-INGRESS-01` (#109 comment 7346989818), TV2 provider handoff (#113 comment 7347114987), `DEC-P2B-PARALLEL-DELIVERY-01` (#113 comment 7354827429), `DEC-P2B-R2-SCOPED-ACK-01` (#112 comment 7349305070), `DEC-P2B-UOW-FINAL-01` (#113 comment 7356592072), `DEC-PHASE2-REVIEW-POLICY-02` (#60 comment 7353883035).

## 2. Files

| Path | Content |
|---|---|
| `backend/src/gpu_marketplace/repositories/result_ingress.py` | `PostgresResultIngress`, `is_late` |
| `backend/tests/test_result_ingress_provider.py` | database-free tests |
| `backend/tests/test_result_ingress_provider_postgres.py` | native `gpm_api_app` tests |
| this note | handoff |

No change to the unit of work, port, router, migrations, grants, schema, workflows or runtime composition.

## 3. Interface for composition (TV1)

`PostgresResultIngress(sessions, *, lock_timeout_ms, statement_timeout_ms)` implements `ResultIngressPort`. `sessions` must create fresh Sessions that log in as `gpm_api_app`; the identity is fixed to `API_IDENTITY` inside the adapter. The call is synchronous. Both timeouts are required (`PENDING_PARAMS`); the adapter holds no default and never retries.

**Cleanup reporting** (`DEC-P2A-DB-OWNERSHIP-01`; follow-up on `main` `c64e8bf` under `DEC-P2B` closeout, #140 comment 7379590169; finding on #130, review comment 4782503682). `ingest_signed_result(raw, ctx, listing_hint, *, report=None, reconcile_report=None)`:

| Argument | Meaning |
|---|---|
| `report` | one-shot sink of the write unit of work; published once, before the answer or port error leaves |
| `reconcile_report` | zero-argument issuer of the sink for the reconciliation read; called only after an unknown COMMIT, after the write report was published |

Both are given together or neither is: one alone raises `TypeError` before any database work, so a managed write is never followed by an unmanaged read. An issuer that raises or returns `None` means no read happens and the answer stays `CommitOutcomeUnknown`. Reports never change an outcome and the adapter builds none itself. `ResultIngressPort` is unchanged: the extra arguments are optional on the provider, and a managed composition passes them from the owner that holds the admission.

## 4. Behaviour

One `READ COMMITTED` unit of work: unlocked `job_id -> listing_id` locator, lock Listing, lock Job, read the attempt, probe the retained `result_id`, then insert a new candidate with a targetless `ON CONFLICT DO NOTHING RETURNING id, received_at`. Under TV1's accepted D-02 decision (#113 comment 7367742382; provider handoff 7347114987), a suppressed insert is followed by a fresh conflict probe in this same UoW and then rollback; no second UoW or retry is used for that path.

| Situation | Port answer | Durable effect |
|---|---|---|
| Retained row, same SHA-256 and same bound Job/attempt (any Job state, any time) | `ExactDuplicate` | none |
| Retained row, other bytes or a claim that does not bind to the same pair | `Collision` | none |
| No retained row; unknown Job, or claimed Listing, Worker or attempt does not match | `Ineligible(unbound)` | none |
| Bound, Job not `RUNNING` | `Ineligible(not_running)` | none |
| Stored `received_at >= hard_deadline_at` | `Ineligible(late)` after rollback | none |
| Stored before the deadline and COMMIT confirmed | `Stored(id, received_at)` | one `PENDING` row |
| Insert suppressed, fresh probe finds a row | `ExactDuplicate` or `Collision` | none |
| Insert suppressed, fresh probe finds nothing | `DependencyUnavailable` | none |
| Begin, statement, lock-timeout or identity failure; COMMIT proven rolled back | `DependencyUnavailable` | none |
| COMMIT unknown: a new read-only unit of work finds the id returned by our insert with the same evidence | `Stored`, built from the row read | already durable |
| COMMIT unknown: finds another row with the same evidence / other evidence | `ExactDuplicate` / `Collision` | none from this call |
| COMMIT unknown: nothing found or the read fails; transaction ownership lost | `CommitOutcomeUnknown` | not claimed |
| COMMIT confirmed or reconciled but cleanup not `CLEAN` | the same answer, plus log `ingress_cleanup_not_clean` | durable |

Nothing is inserted a second time in any path. Port errors are raised outside the handler with no arguments, cause or context. Log messages are fixed codes; the only added field is the cleanup enum.

**Privileges used:** the Phase 1 API reads and Listing/Job `UPDATE` columns (needed for `FOR UPDATE`), and from `0007_phase2b_r2_grants` only `SELECT (job_id, attempt_id, hard_deadline_at)` on `execution_attempts`, the seven `INSERT` columns and `SELECT (id, received_at, result_id, bound_job_id, bound_attempt_id, envelope_sha256)` on `result_inbox`. `original_envelope_raw` is never selected. The probe reads `id` and `received_at` together with the evidence columns so that one statement also serves reconciliation.

**Unit-of-work boundary (DB-R04):** only parameterized textual `SELECT` and `INSERT`; no transaction control, session-changing function or hook.

## 5. Interpretations that need TV1 confirmation

1. `B-IF-02` says the deadline is read from the attempt row "locked in this UoW". The API role has no `UPDATE` on `execution_attempts`, so `FOR UPDATE` on it is impossible under R2. The row is read under the Job lock; no runtime role holds `UPDATE` on it. No grant change is requested.
2. A claimed attempt that is not the Job's attempt (including a Job that never had one) is `Ineligible(unbound)` (404). Phase 2C section 6.2 also lists "stale attempt" under 409; `uq_execution_attempts_job_id` allows one attempt per Job, so no stored state represents a stale attempt. TV3's contract double answers the same way as this adapter.
3. A retained `result_id` presented with a claim that does not bind (unknown Job, wrong Worker, Listing or attempt) is `Collision` (409), not 404.
4. **D-02 is resolved:** TV1 accepted the targetless conflict insert and same-UoW fresh probe followed by rollback (#113 comment 7367742382; provider handoff 7347114987). Database Design 11.3 is synchronized in this PR; no second UoW or retry is allowed for a suppressed insert.

## 6. Residuals and limits

- Duplicate detection is SHA-256 plus trusted binding (D-01 option C), not literal byte comparison.
- The reconciling read can run while PostgreSQL is still finishing the lost COMMIT. It then finds nothing and the answer is `CommitOutcomeUnknown` (503); the sender's retry resolves it.
- `Stored` with unclean cleanup is durable but is not evidence that the pool slot returned; the owner learns that only from the report (section 3). The unmounted callback handler calls the port with three arguments, so a runtime composition needs an owner that supplies the pair (TV1).
- The `P2B-DRT-05` replay "after finalization" uses an owner-written terminal Job state; `TX-FINALIZE` does not exist yet.
- Equality at the deadline is proved on the predicate and through a scripted Session. PostgreSQL cannot be given `received_at` by the API role, so the native cases cross the deadline while waiting on the Job lock and sweep deadlines a few milliseconds ahead (T-D2).

## 7. Verification

Local Windows host. Disposable PostgreSQL 16.15 (`postgres:16.15-bookworm`, UTC, loopback 55442, data on tmpfs), `db_safety.py` guards, native role logins with passwords restored after each test.

| Check | Result |
|---|---|
| Before this task, first merged tree: R2 grant tests and unit-of-work tests | `PASS` 296 |
| RED, first merged tree: both new files against a signature-only skeleton | `FAIL` as expected: 67 failed (`NotImplementedError`, and one handler test answering 503) |
| GREEN: both new files, first merged tree and again on `c619114` | `PASS` 67 |
| Race, lock and deadline cases repeated three more times (first merged tree) | `PASS` 13 of 13 each run |
| Full `pytest backend/tests tests` on `c619114` | `FAIL`: 3654 passed, 18 failed, 5 xfailed (names below) |
| `git diff --check HEAD` | `PASS` |

Failed tests: in `test_cd_delivery.py`: `application_recovery_is_reported_only_after_readiness_checks`, `rollback_fails_closed_if_postgres_container_or_volume_identity_changes`, `deployment_controller_records_one_continuous_success_path`, `duplicate_release_is_durably_recorded_without_redeploying`, `duplicate_release_does_not_report_current_when_runtime_state_has_drifted`, `duplicate_release_rejects_malformed_previous_image_list`, `host_lock_covers_preflight_backup_migration_update_and_readiness`, `migration_failure_is_recorded_without_database_downgrade_or_app_rollback`, `failed_compose_update_requires_reconciliation_before_another_attempt`, `timed_out_mutating_command_is_recorded_unknown_and_blocks_next_attempt`, `failed_application_rollback_keeps_recovery_gate_closed`, `readiness_failure_restores_only_previous_application_digests`, `compose_failure_is_redacted_and_temporary_interpolation_is_removed`. In `test_cd_final_remediation.py`: `compose_host_command_has_an_explicit_timeout`, `compose_process_environment_cannot_override_release_or_approved_interpolation`, `compose_operation_budget_is_selected_by_operation_kind`. Plus `test_auth_session_in_a_real_browser_against_postgres_and_native_runtime_role` and `test_worker_client_job_lifecycle_over_http_browser_and_native_runtime_role`.

The 16 CD names fall in the two files known to fail on this Windows host; the two browser tests need `frontend/node_modules`, which this worktree does not have. Neither cause was re-diagnosed in this task.

The `winner-rolls-back` race and the lost-backend case were first written with a wrong expectation about timing and statement order; the tests were corrected after the first GREEN run, the provider was not changed.

Coverage against the test matrix: `P2B-DRT-02` (ingress statements under the native login), `03`, `04`, `05` (see residual), `17`. `P2B-MIG-06` already exists in the R2 base.

### Cleanup reporting follow-up (base `main` `c64e8bf`)

Local Windows host, disposable PostgreSQL 16.15 (`postgres:16.15-bookworm`, `127.0.0.1:55432`, cluster time zone `Asia/Bangkok`), same guards.

| Check | Result |
|---|---|
| Both ingress files before any change | `PASS` 67 |
| RED: new report cases against the unchanged adapter | `FAIL` as expected: 14 failed, then the 2 pairing cases after their message assertion was tightened |
| GREEN: both ingress files, callback contract and handler tests, `test_unit_of_work*.py` | `PASS` 483 |
| `returns None` issuer case with its guard removed | `FAIL` as expected |
| Full `pytest backend/tests tests` | `FAIL`: 4812 passed, 13 xfailed, 18 failed (13 `test_cd_delivery.py`, 3 `test_cd_final_remediation.py` on this Windows host; 2 browser E2E without `frontend/node_modules`) |

## 8. NOT_RUN / BLOCKED

- `NOT_RUN` locally (CI results are on the pull request): Compose smoke; combined acceptance with Manager finalization and the Simulator sender; performance.
- `BLOCKED` / not this task: mounting the callback route and composing the adapter (TV1); `lock_timeout`, `statement_timeout`, body size and depth values (`PENDING_PARAMS`); independent technical cross-review and TV1's landing decision (`DEC-PHASE2-REVIEW-POLICY-02`); any required GitHub approval stays binding.
