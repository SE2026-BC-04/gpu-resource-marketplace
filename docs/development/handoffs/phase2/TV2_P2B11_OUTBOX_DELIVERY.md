# TV2-P2B-11: normal Outbox delivery transactions

**Owner:** TV2. **Status:** isolated adapter, not wired into any runtime. Not approved, not merged.
**Authorization:** `DEC-P2B-PARALLEL-DELIVERY-01` (TV1, PR #113 comment 7354827429): implement normal Outbox
claim / ACK / retry / exhausted with fencing against the accepted port, explicit test parameters, no D-19 repair.

## 1. Pins

| Dependency | Commit | Tree |
|---|---|---|
| Branch base: #113 shared unit of work | `88bb7f51f5902a31f28de9cac7661d4e5c6e75a9` | `0e5b5455576f643f59acdefa681a0ae1a513d364` |
| `origin/main` (merged) | `7abbfe37e8a02f1971c562a60b6260667ad7a1ac` | `aca77ba54677de8b026dccecab049ccc5c8a9e68` |
| #112 R2 grants (merged) | `63738c4cf7532ec209084106ad2cb8ac2b4303f7` | `d6e4360b31cbdef9f4603bcd989d6692ad79fd57` |

Merged tree of the three, before this task's files: `158f69011aa6445d1d6970bbf1db03cf6d939258`.
`unit_of_work.py` is unchanged from #113 (blob `c83de87`). No migration, grant, schema, role or runtime file is
changed by this task. None of the pins is treated as landed; reconcile with the landed revisions before merge.

## 2. Files

| File | Blob | Content |
|---|---|---|
| `backend/src/gpu_marketplace/repositories/outbox_delivery.py` | `d9efbd6` | adapter |
| `backend/tests/test_outbox_delivery.py` | `f798ec6` | database-free contract tests |
| `backend/tests/test_outbox_delivery_postgres.py` | `99a6e33` | native Manager-login PostgreSQL tests |
| this note | | |

## 3. Interface

`OutboxDelivery(unit_of_work, *, owner, lease, scan_limit, clock_sql="clock_timestamp()")`. `owner`, `lease` and
`scan_limit` have no default. `clock_sql` is the T-D1 test seam.

| Call | Returns | Raises |
|---|---|---|
| `claim_one()` | committed `FencedClaim`, or `None` | `ClaimCommitUnknown`, `DependencyUnavailable` |
| `settle(claim, Acknowledged() \| RetryAfter(delay) \| Exhausted())` | `FencedUpdated(state)`, `StaleClaimNoop`, `SettlementRolledBack`, `CommitOutcomeUnknown` | `DependencyUnavailable` (including `55P03`) |

`FencedClaim`: `event_id`, `attempt_id`, `owner`, `lease_version`, `delivery_attempts`, `lease_until`,
`payload_json` (not printed), `cleanup`; `payload()` returns a fresh copy of the stored body.

Both calls are complete blocking transactions for `OutboxExecutorAdapter.wrap_claim` / `wrap_settlement`.

## 4. Behaviour

- Claim: one row, `PENDING` and due or `CLAIMED` and expired (both inclusive), ordered by
  `(next_retry_at, event_id)`, `FOR UPDATE SKIP LOCKED`; `lease_version + 1`. `ACKED` / `EXHAUSTED` never selected.
- Settlement: row lock under `state = 'CLAIMED'` + owner + version, then the clock and Job facts, then one fenced
  `UPDATE`. Zero rows is `StaleClaimNoop`. Lease expiry alone does not block the owner.
- Only `execution_outbox` is locked or written. Job and attempt are read without a lock; Listing is not read.
- No transaction is open when the claim is returned, so nothing is held across HTTP.

## 5. Interpretations for TV1 to confirm

1. **Claim-time suppression.** A due row whose Job is not `RUNNING`, or whose `hard_deadline_at` has been reached,
   is written `EXHAUSTED` with the lease cleared, and is not returned. `delivery_attempts` and `lease_version` are
   unchanged because nothing was sent. Sources: `database-design.md` section 11.1 (nonlocking Job lookup, separate
   Outbox-only suppression write) and ADR-005 sections 2.1 and 3.1 (no new dispatch at or after the deadline);
   `P2D-TX-12`. The B-IF-06 due predicate is unchanged; this is a decision taken after the row is locked.
2. **Retry beyond the window.** `RetryAfter` whose instant would be at or after `hard_deadline_at`, or whose Job is
   not `RUNNING`, is recorded `EXHAUSTED` (`delivery_attempts + 1`, `next_retry_at` unchanged). The caller sees
   `FencedUpdated("EXHAUSTED")`.
3. **One claim per call.** The accepted port claims one row. B-IF-06 still writes
   `claim_due_outbox(batch_limit, owner) -> list`; no batch variant was built. `scan_limit` bounds the rows one
   call examines while suppressing.
4. **Claim fields.** `delivery_attempts` (needed to compute the ADR-005 backoff step), `lease_until` and `cleanup`
   are additions to the B-IF-06 `FencedClaim`. The payload is carried as PostgreSQL's JSON text so the value is
   immutable; `canonical_dispatch_body` remains TV1's.
5. **Port result of settlement.** The accepted `Settle` port returns `None` and
   `OutboxExecutorAdapter.wrap_settlement` discards the operation's result. The composition that binds `settle`
   must record `CommitOutcomeUnknown` and `SettlementRolledBack` instead of dropping them. The adapter returns a
   typed `StaleClaimNoop`; whether the port exposes it (`P2D-DRT-15`) is still TV1 / TV2 / TV5's decision.
6. **Not decided here.** Mapping a transport observation to a decision, the `2, 4, 8, 16, 30` delays, the
   30-second `401` / `403` rate and the production values of owner, lease, `scan_limit` and UoW timeouts.

## 6. Limits

- The deadline and Job check is made at claim time. HTTP starts after COMMIT, so a send can begin just after the
  deadline or after a concurrent terminalization. ADR-003 delivery is at least once; no second business effect
  follows from it.
- A `CLAIMED` row whose lease has expired on a terminal Job or past the deadline is suppressed even if its owner
  had received a `202`; that late ACK is then `StaleClaimNoop`.
- A `PENDING` row of a terminal Job that is not yet due stays `PENDING` until it falls due.
- Cleanup: `cleanup` is carried on `FencedClaim` and on settlement results. A claim call that only suppressed rows
  returns `None`, and a non-clean release is then visible only in the unit of work's log. These carriers are not
  authoritative proof of release (DB-R07); #123 / #121 are not integrated.
- The #113 DB-R04 residual applies: this adapter uses only parameterized data statements; `clock_sql` is spliced
  into SQL text and is trusted composition input only.

## 7. Evidence

Local, Windows host. Disposable PostgreSQL 16.15 (`timezone=Asia/Bangkok`) on `127.0.0.1:55441`, `db_safety.py`
guards. Python 3.12.13, SQLAlchemy 2.1.5, psycopg 3.3.6, pytest 9.1.1 from `uv.lock`.

| Step | Result |
|---|---|
| RED, module absent | 2 collection errors, `ModuleNotFoundError` |
| RED, names only (methods raise `NotImplementedError`) | 68 failed, 2 passed (signature and 128-character owner) |
| GREEN, both new files | 70 passed |
| Race, lock, unknown-COMMIT and port subset, 5 repeats | 10 passed each time |
| Full suite `backend/tests tests` | **FAIL**: 3,394 passed, 18 failed, 0 skipped, 0 errors (section 7.1) |

### 7.1 Full-suite failures

None of the failing tests imports a file of this task; the CD tests, `tools/` and the two browser E2E tests are
identical to the pinned `origin/main`. They were not rerun on a pristine checkout of that revision.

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
| CI on this branch | NOT_RUN when this note was written; the pull request checks are the record |
| Runtime wiring, Manager composition, readiness probe (P2B-MIG-05) | NOT_RUN, out of scope |
| Real HTTP dispatch, `RT-03` lost `202`, wire bytes of `P2B-DRT-18`, `canonical_dispatch_body` | NOT_RUN, TV1 / TV5 |
| Missing-receipt repair of `ACKED` rows (`B-IF-06R`, D-19, `P2B-DRT-30..36`, `P2D-TX-10`) | BLOCKED, not approved |
| Executor and pool saturation, index use and performance, runtime budget values | NOT_RUN |
| Independent human L2 reviews, owner ACKs | NOT_RUN |
