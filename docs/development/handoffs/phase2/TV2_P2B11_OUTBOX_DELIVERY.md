# TV2-P2B-11: normal Outbox delivery transactions

**Owner:** TV2. **Status:** isolated adapter, not wired into any runtime. Draft, not merged.
**Authorization:** `DEC-P2B-PARALLEL-DELIVERY-01` (TV1, PR #113 comment 7354827429): implement normal Outbox
claim / ACK / retry / exhausted with fencing against the accepted port, explicit test parameters, no D-19 repair.
**Review:** `DEC-P2B-OUTBOX-NORMAL-01` (TV1, PR #126 comment 7356630681): interface decisions accepted, changes
required before landing. TV1 re-reviewed head `0148b1a` in `DEC-P2B-OUTBOX-REVIEW-02`: scoped remediation
authorized, landing preparation. Section 5 records both responses; the second has not been reviewed.

## 1. Pins

| Revision | Commit | Tree |
|---|---|---|
| `origin/main` now merged (adds #123, the unit-of-work cleanup reporter) | `6077fbac86e19caf81095d05e5923b28aad0e454` | `581e59567afe0c4fa90ca24e7a98a84fc74048c7` |
| Branch head the merge was applied to | `6f161a908fffa109b8c364cdbce44f13eefd22dc` | `fa1e6db5f189a86ac4ad1de28add35958c5cdce8` |
| Merged tree before this change (`git write-tree`) | | `c1926d4280fe3d7527aaef5d6f323bc878013e14` |
| First reviewed head | `60113903121e9649f8512fdc11f3d32a3e02f21f` | `796daec4` |

`unit_of_work.py` (blob `894d098`, as on `main`), `outbox.py`, `outbox_executor.py` (blob `17347b7`),
`resource_admission.py`, migrations, grants, roles and runtime files are not changed by this task.

## 2. Files

| File | Blob | Content |
|---|---|---|
| `backend/src/gpu_marketplace/repositories/outbox_delivery.py` | `41d4afc` | adapter |
| `backend/tests/test_outbox_delivery.py` | `a3f7d3f` | database-free contract tests |
| `backend/tests/test_outbox_delivery_postgres.py` | `6d9b07c` | native Manager-login PostgreSQL tests |
| `backend/tests/test_outbox_delivery_report_postgres.py` | `8769ed5` | tests under `ManagerResourceAdmission.submit_db` |
| `docs/development/handoffs/phase2/tv2-p2b-precode/P2B_UOW_INTERFACES.md` | | B-IF-06 erratum |
| this note | | |

## 3. Interface

`OutboxDelivery(unit_of_work, *, owner, lease, scan_limit, test_clock=None)`. `owner` (1 to 128 characters),
`lease` (positive) and `scan_limit` (positive integer) are validated and have no default. `test_clock` accepts only
a `FixedTestClock` holding a timezone-aware instant; otherwise time is PostgreSQL's `clock_timestamp()`.

The adapter's `claim_one` (one transaction scanning several rows) was removed after the Manager switched to `locate_due` and
`claim_candidate`. `scan_limit` is kept only so that the constructor contract does not change; it is validated and no
claim reads it. `ManagerOutboxClaimOwner.claim_one` is a different thing, the Manager scanner over these two calls, and stays.

| Call | Returns | Raises |
|---|---|---|
| `locate_due(report=None, *, after, bound)` | `DueEventBatch` of unlocked hints (held Workers left out) | `ClaimCleanupFault`, `DependencyUnavailable` |
| `claim_candidate(candidate, report=None)` | committed `FencedClaim`, or `ClaimSkipped` | `ClaimCommitUnknown`, `ClaimCleanupFault`, `DependencyUnavailable` |
| `settle(claim, Acknowledged() \| RetryAfter(delay) \| Exhausted(), report=None)` | `FencedUpdated`, `StaleClaimNoop`, `SettlementRolledBack`, `CommitOutcomeUnknown` | `ClaimIdentityMismatch`, `DependencyUnavailable` (including `55P03`) |
| `settlement_operation(delivery, decide=, consume=)` | the `(claim, observation) -> None` operation for `wrap_settlement` | `TypeError` without both owners |
| `reported_settlement_operation(delivery, decide=, consume=)` | the `(report, claim, observation) -> None` operation for `submit_db` | `TypeError` without both owners |

`FencedClaim`: `event_id`, `attempt_id`, `owner`, `lease_version`, `delivery_attempts`, `claimed_at`,
`lease_until`, `hard_deadline_at`, `payload_json` (not printed), `cleanup`; `payload()` returns a fresh copy of the
stored body.

Every settlement outcome carries `request` (`event_id`, `attempt_id`, `owner`, `lease_version`, `decision`).
`SettlementRolledBack` and `CommitOutcomeUnknown` also carry `intended` (`state`, `recorded_at`, `next_retry_at`).

All are complete blocking calls, each one unit of work. The managed runtime binds the two claim calls with
`OutboxExecutorAdapter.wrap_fenced_delivery(delivery)`, whose `locate_due` and `claim_candidate` ports admit separate
operations, each with its own report. `wrap_claim` is for isolated tests only and refuses a managed adapter.

`submit_db` passes the sink as the first positional argument, while both claim calls take `candidate` or keywords there,
so a direct submission needs a report-first closure, one per unit of work:

```python
lambda report: delivery.locate_due(report, after=after, bound=bound)
lambda report: delivery.claim_candidate(candidate, report)
```

`reported_settlement_operation` is already report-first. `settlement_operation` fits the unmanaged `wrap_settlement`.

## 4. Behaviour

- Claim: one row, `PENDING` and due or `CLAIMED` and expired (both inclusive), ordered by
  `(next_retry_at, event_id)`, `FOR UPDATE SKIP LOCKED`; `lease_version + 1`. `ACKED` / `EXHAUSTED` never selected.
- Settlement: row lock under `state = 'CLAIMED'` + owner + version, then the clock and Job facts, then one fenced
  `UPDATE`. Zero rows is `StaleClaimNoop`. Lease expiry alone does not block the owner.
- Only `execution_outbox` is locked or written. Job and attempt are read without a lock; Listing is not read.
- No transaction is open when the claim is returned, so nothing is held across HTTP.

## 5. Response to `DEC-P2B-OUTBOX-NORMAL-01`

| Item | Response |
|---|---|
| Decisions 1, 2 (suppression, retry outside the window, late `202`) | Behaviour unchanged; late ACK past the deadline now has its own test |
| Decision 3 (one claim per call) | Unchanged; B-IF-06 reconciled by erratum |
| Decision 4 (detached claim, storage-only JSON) | Test shows identical ten-key bytes across claim, takeover, retry and a second engine. The serialization rule is restated in the test; the production function is TV1's |
| Decision 5, OB-R01 (outcomes behind `Settle -> None`) | `settlement_operation` consumes each outcome once on the worker; tested for unknown and rolled back, awaited and with the waiter cancelled. No duplicate observer path |
| OB-R02 (deadline before send) | Claim carries `claimed_at` and `hard_deadline_at`. The pre-send check is TV1's and is not built |
| OB-R03 (cleanup ownership) | A suppression-only claim with a non-clean release raises `ClaimCleanupFault` with `uow_cleanup`. `StaleClaimNoop` comes from an abandon, where the UoW raises on a cleanup fault. Report-sink forwarding was blocked at that time; see section 5.1 |
| OB-R04 (clock) | SQL text parameter removed; only `FixedTestClock` replaces the database clock |

Response to `DEC-P2B-OUTBOX-REVIEW-02`:

| Item | Response |
|---|---|
| Held `attempt_id` must equal `claim.attempt_id` | Checked under the row lock before any write. A mismatch raises `ClaimIdentityMismatch`, rolls back and produces no outcome; tested for all three decisions through `settlement_operation` |
| Bind the test clock | `FixedTestClock` is now a bound parameter; no timestamp text enters SQL |
| OB-R03 report sink through `submit_db` | Done at the adapter after #123 landed (section 5.1). Not wired through `OutboxExecutorAdapter` |
| OB-R01, OB-R02 | Accepted for the isolated scope; unchanged. The pre-send check and no-send path are TV1's |

If `consume` raises, the exception carries `outbox_outcome` and nothing is settled again; keeping that record is the
consumer owner's duty. Mapping a transport observation to a decision, the `2, 4, 8, 16, 30` delays, the 30-second
`401` / `403` rate and the production values of owner, lease, `scan_limit` and UoW timeouts are not decided here.

`DEC-P2B-OUTBOX-CLOSEOUT-03` (TV1, comment 7368841062) closed the review items of `6f161a9` with a conditional
landing for the unwired adapter, asked for a trial merge and CI on the latest `main` with no overlapping source
change, and preferred completing report forwarding in this pull request if small and testable (section 5.1).
`main@6077fba` changed only `unit_of_work.py` and its three report test files since `c619114`; none of them is a file
of this task.

### 5.1 Cleanup report sink (OB-R03, after #123)

`locate_due`, `claim_candidate` and `settle(..., report=)` hand the sink to `PostgresUnitOfWork.write` and never call it.
Native tests on the Manager login, through the real `submit_db` on the `OUTBOX` lane:

| Case | Report | Admission owner | Result seen |
|---|---|---|---|
| Claim, then settlement | | released | `FencedClaim`; `FencedUpdated` consumed |
| Discovery with nothing due | `CLEAN` | released | empty `DueEventBatch` |
| Suppression only | `CLEAN` | released | `ClaimSkipped(SUPPRESSED)` |
| Stale settlement | `CLEAN` | released | `StaleClaimNoop` consumed |
| Mismatched attempt | `CLEAN` | released | `ClaimIdentityMismatch`, nothing consumed |
| Consumer raises | `CLEAN` | released | error carries `outbox_outcome` |
| Lock timeout on discovery | `CLEAN` | released | `DependencyUnavailable` |
| Claim `COMMIT` answer lost, durable or not | `CLEAN` | released | `ClaimCommitUnknown` |
| Suppression only, Session close fails | `UNRESOLVED` | retained, DB admissions closed | `ClaimCleanupFault` |
| Stale settlement, Session close fails | `UNRESOLVED` | retained, DB admissions closed | error with `uow_cleanup`, nothing consumed |
| Durable settlement, pool check-in fails | `UNRESOLVED` | retained, DB admissions closed | `CommitOutcomeUnknown` consumed |
| `decide` raises before the unit of work | none | retained, DB admissions closed | the `decide` error |

For TV1:
- The managed composition (#111) submits through `submit_db`: `wrap_fenced_delivery` for the two claim calls and a
  report-first operation for settlement.
- A failure before the unit of work publishes no report, so a faulty `decide` closes every DB admission of the owner.
  The adapter does not attest on the unit of work's behalf. Confirm this is wanted.
- `on_outcome` also sees every completion; it must not reconcile an outcome that `consume` already received.

## 6. Limits

- The deadline and Job check is made at claim time. HTTP starts after COMMIT, so a send can begin just after the
  deadline or after a concurrent terminalization, even with TV1's pre-send check. ADR-003 delivery is at least
  once; no second business effect follows from it.
- A `CLAIMED` row whose lease has expired on a terminal Job or past the deadline is suppressed even if its owner
  had received a `202`; that late ACK is then `StaleClaimNoop`.
- A `PENDING` row of a terminal Job that is not yet due stays `PENDING` until it falls due.
- Cleanup: `cleanup` on claims and outcomes and `ClaimCleanupFault` are diagnostic. Only the report decides what the
  admission owner releases. A claim can return a handle while the report is `UNRESOLVED`.
- The #113 DB-R04 residual applies: this adapter uses only parameterized data statements.
- The attempt check applies to a row the claim still holds. A claim that no longer holds the row returns
  `StaleClaimNoop` echoing the caller's identity, and writes nothing.

## 7. Evidence

Local, Windows host. Disposable PostgreSQL 16.15 (`timezone=Asia/Bangkok`) on `127.0.0.1:55441`, `db_safety.py`
guards. Python 3.12.13, SQLAlchemy 2.1.5, psycopg 3.3.6, pytest 9.1.1 from `uv.lock`.

| Step | Result |
|---|---|
| First head: RED against a names-only stub, then GREEN | 68 failed, 2 passed; then 70 passed |
| First head: CI as reported by TV1 (run 46949877465, trial `2e63f53a`, tree `796daec4`, base `7abbfe37`) | 8/8 applicable jobs passed |
| Merged tree `743716c`, tests of the first head | 70 passed |
| Review changes: RED, new tests on the old source | 2 collection errors, `ImportError` |
| Review changes: RED against names-only stubs | 66 failed, 18 passed |
| Review changes: GREEN, both files | 84 passed |
| Both files, 5 further repeats | 84 passed each time |
| Full suite `backend/tests tests`, head `0148b1a` | **FAIL**: 3,671 passed, 18 failed, 5 xfailed (section 7.1) |
| CI on head `0148b1a` | All applicable jobs passed; image retain, publish and deploy skipped |
| Second review: RED, 4 new tests against a names-only stub | 4 failed, 84 passed |
| Second review: GREEN, both files (new disposable cluster, same recipe) | 88 passed |
| Ruff 0.17.4 check of the three Python files, line length 100 | passed |
| Report sink: RED, new tests on `main@6077fba` merged, names-only stub | 17 failed, 88 passed |
| Report sink: GREEN, the three adapter test files | 105 passed |
| Targeted regression: adapter, unit of work, cleanup contract, Manager outbox, admission and finalization adapter tests | 473 passed |
| Ruff 0.17.4 check of the adapter and its three test files | passed |

### 7.1 Full-suite failures

The 18 names are those of the CD and browser E2E groups below. None of them imports a file of this task, and this
task changes none of them relative to `origin/main@c619114`. They were not rerun on a pristine checkout of that
revision. The failure messages in the table were recorded on the first head's full run.

| Tests | Count | Failure |
|---|---|---|
| `test_auth_session_browser_e2e::test_auth_session_in_a_real_browser_against_postgres_and_native_runtime_role`, `test_phase1_runtime_http_postgres_e2e::test_worker_client_job_lifecycle_over_http_browser_and_native_runtime_role` | 2 | frontend dependencies not installed (`npm ci` not run); both are NOT verified here |
| `test_cd_delivery`: `test_deployment_controller_records_one_continuous_success_path`, `test_duplicate_release_is_durably_recorded_without_redeploying`, `test_host_lock_covers_preflight_backup_migration_update_and_readiness` | 3 | `DeploymentBlocked: deployment state directory must be a protected host directory` |
| `test_cd_delivery`: `test_duplicate_release_does_not_report_current_when_runtime_state_has_drifted`, `test_duplicate_release_rejects_malformed_previous_image_list`, `test_migration_failure_is_recorded_without_database_downgrade_or_app_rollback`, `test_failed_compose_update_requires_reconciliation_before_another_attempt`, `test_timed_out_mutating_command_is_recorded_unknown_and_blocks_next_attempt`, `test_failed_application_rollback_keeps_recovery_gate_closed` | 6 | `AssertionError: Regex pattern did not match` |
| `test_cd_delivery::test_readiness_failure_restores_only_previous_application_digests` | 1 | `IndexError: list index out of range` |
| `test_cd_delivery`: `test_application_recovery_is_reported_only_after_readiness_checks`, `test_rollback_fails_closed_if_postgres_container_or_volume_identity_changes`, `test_compose_failure_is_redacted_and_temporary_interpolation_is_removed`; `test_cd_final_remediation`: `test_compose_host_command_has_an_explicit_timeout`, `test_compose_process_environment_cannot_override_release_or_approved_interpolation`, `test_compose_operation_budget_is_selected_by_operation_kind` | 6 | `PermissionError: [WinError 32]` on a temporary file |

The CD failures look specific to the Windows host; that is an inference, not verified on Linux for this tree.

Mapping: `P2B-DRT-08` and `DBTX-07-OUTBOX-FENCE` (adapter level, both commit orders of takeover versus ACK),
`RT-02` / `RT-05` (database part only), `P2D-DRT-07` / `P2D-TX-12` (database part only), `P2B-DRT-11` (Outbox
unknown-COMMIT part only).

## 8. NOT_RUN / BLOCKED

| Item | State |
|---|---|
| CI on the report-sink changes | NOT_RUN when this note was written; the pull request checks are the record |
| Local full suite after the second review and report-sink changes | NOT_RUN |
| `OutboxExecutorAdapter` use of `submit_db` (TV1 file) | NOT_RUN, not changed |
| TV1's pre-send deadline check (OB-R02), production `canonical_dispatch_body`, executor / composition wiring | NOT_RUN |
| Runtime wiring, Manager composition, readiness probe (P2B-MIG-05) | NOT_RUN, out of scope |
| Real HTTP dispatch, `RT-03` lost `202`, wire bytes of `P2B-DRT-18`, `canonical_dispatch_body` | NOT_RUN, TV1 / TV5 |
| Missing-receipt repair of `ACKED` rows (`B-IF-06R`, D-19, `P2B-DRT-30..36`, `P2D-TX-10`) | BLOCKED, not approved |
| Executor and pool saturation, index use and performance, runtime budget values | NOT_RUN |
| Independent human L2 reviews, owner ACKs | NOT_RUN |
