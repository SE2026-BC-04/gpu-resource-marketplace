# TV2 Gate B Step 4, offline settlement recovery: handoff

**Owner:** TV2 · **Acceptance and landing:** TV1 · **Date:** 2026-12-06
**Authorization:** `DEC-P2B-GATEB-STEP4-10` (issue #159 comment 7441587406): test-first implementation on disposable PostgreSQL, approved scope only (`GB4-D01` to `GB4-D05`). Design proposal: issue #159 comment 7440134875.
**Status:** revision implemented and tested on a disposable database. It sits on top of PR #176 (`0013_worker_security_hold`). Nothing is deployed, no personal login exists, and the functions stay **disabled** until an owner installs bounds. Applying this revision to any other database is not authorized by the decision above.

## 1. What `0014_gate_b_recovery` adds

| Item | Definition |
|---|---|
| Roles (created by the role bootstrap, `NOLOGIN`) | `gpm_recovery_owner` (no members, owns the functions), `gpm_recovery_approver`, `gpm_recovery_executor` (groups; personal logins are an operator's later choice) |
| `settlement_approve(job, operation, version, decision, digest, operator_ref, evidence_ref, request)` | `SECURITY DEFINER`, `search_path = pg_catalog`, no dynamic SQL, `EXECUTE` only for the approver group, owned by the recovery owner |
| `settlement_apply(job, operation, version, decision, digest, request)` | Same shape, `EXECUTE` only for the executor group |
| `fn_settlement_recovery_bounds()` | Returns no row, so recovery is disabled. The reviewed owner step later replaces it with `max_entries`, `max_bytes` and `evidence_ref_max_length` |
| Slot guard `fn_execution_attempts_guard_update` | One new branch for `current_user = 'gpm_recovery_owner'`: exactly one appended log record with every other column unchanged, or the lift edge (`IDLE` / `LIFTED`, reason cleared, version plus one, identity unchanged) with one appended record. Every other caller keeps the `0010` rules |
| Grants | Column `SELECT` for the owner and both groups on the rows the functions read; column `UPDATE` for the owner on five settlement columns of `execution_attempts`, `gpu_listings(id)` and `jobs(id)` (row locks only). Database `CONNECT` and schema `USAGE` for the groups |

No table, no ledger, no service, no business row is written by a recovery call.

## 2. Rules a call must pass (refusal order)

1. `READ COMMITTED`. 2. The actor is `session_user` (never `current_user`), not a superuser, database owner or holder of a privileged attribute, in exactly the matching group and in no runtime, provisioning or owner role. 3. Argument shape. 4. Bounds are valid (entries at least 2, reference length at least 1, bytes at least `2 * (APPROVAL_FIXED + 2 * L) + 4`); nothing is ever truncated. 5. References match `^[A-Za-z0-9][A-Za-z0-9._:/-]*$`. 6. Locks in the order Listing, Job, attempt. 7. A replay by `request_id` returns the stored record for the same content and refuses a different one (`recovery_replay_conflict`). 8. The slot is held and the operation and version match exactly. 9. An application needs the last log record to be an approval of the same operation, version, decision and digest, by a person who still exists, still logs in, is still only an approver and is not the executor. 10. Offline cessation for every decision except `KEEP`: no backend of a `gpm_manager_rw` member (superusers excluded), no prepared transaction. 11. The graph class allows the decision: effects absent allows `RELEASE`; a settled graph allows `CONFIRM_SETTLED`; anything else allows only `KEEP`. 12. Room for the record plus the apply reserve.

The cessation read is necessary, not sufficient. The offline evidence is bound by the digest and stays with the operators (`GB4-D05`, evidence access is HOLD).

## 3. Rollout and operations

- The upgrade needs a **superuser migration role**: assigning a `SECURITY DEFINER` owner needs one. It refuses otherwise, before any change.
- Preconditions fail closed: `search_path` resolving to `public`, exact parent, one approved head, the three recovery roles present and defined as approved, exact runtime and provisioning privileges, none of the new objects, no recovery privilege held beforehand, the `0010` body of the slot guard.
- Downgrade needs `READ COMMITTED`, takes `ACCESS EXCLUSIVE` on `execution_attempts` and refuses while any slot carries a recovery record (history is never erased). It restores the `0010` guard body and drops the functions and grants.
- `0008` to `0013` name `0014_gate_b_recovery` in `APPROVED_HEADS`.
- The rollout readiness probe expects `0014`, pins the new body of `fn_execution_attempts_guard_update`, and judges the recovery roles (`ROLE_MISSING`, `ROLE_DEFINITION`), their effective privileges including grant options and `PUBLIC` (`RECOVERY_PRIVILEGES`), and the two functions (owner, `SECURITY DEFINER`, `search_path`, no `PUBLIC` execute, pinned body) plus the bounds function (existence, owner, `SECURITY INVOKER`) as `RECOVERY_FUNCTION`.
- Record size constants (`APPROVAL_FIXED = 600`, `APPLY_WORST = 580`) were measured with two 63-character logins and 64-character references (693 and 541 bytes of `jsonb` text); a test fails if the shape outgrows them or they become loose by more than ten percent.

## 4. Acceptance coverage

`backend/tests/test_gate_b_recovery_postgres.py` (about 100 cases on a disposable cluster) covers: the revision and its objects, the `EXECUTE` matrix, role definitions, exact owner grants and the need for each, the happy path, downgrade refusal and restore, upgrade refusals, disabled and invalid bounds, every actor rule, binding of operation, version, decision and digest, replay and conflict, the audit record, every graph class, isolation level, offline cessation, a stale owner, no business effect, hostile `search_path` and temporary objects, and bounds-function ownership. `test_rollout_readiness_postgres.py` adds the recovery drift cases.

`W10` is covered: a backend killed before `COMMIT` (approval and application) leaves nothing and the same request is retried, and a `COMMIT` whose answer is lost is answered by the stored record without a second effect.

**GB4-D04 (conditional on source inventory and races):** the recovery functions take no allocation or Inbox row lock. `test_gate_b_recovery_source_inventory.py` pins the four modules that write `allocations`, `result_inbox`, `signed_results` or `job_reputation_contributions` (`allocation.py`, `deadline_fallback.py`, `finalization.py`, `result_ingress.py`) and checks that each declares the Listing lock before the Job lock before its first graph write; a new writer or a changed order fails the test. Deterministic native races in `test_gate_b_recovery_postgres.py`: an apply (and an approval) queued behind a settling writer that holds Listing and Job waits on the lock, then judges the committed graph and is refused (`recovery_not_held`) without writing; two concurrent applies lift once and the other is refused; two applies with one request id lift once and both receive the same record. If a future writer takes row locks without Listing and Job, this condition no longer holds and the required locks and grants must go to TV1 for review.

**Not run, not claimed:** the remaining `W11` combinations beyond the races above (for example a Manager reconnect racing the lift, which is covered only by the cessation checks), evidence access (`GB4-D05`, HOLD: affected FINALIZE and REJECT recovery stays `KEEP`-only), the purge-versus-hold commit-order proofs (they need the cleanup provider, TV2 with TV3), N-13 and N-14 with the actual provisioning writer, a Linux run on the synchronized HEAD (GitHub Actions) and a deployed Compose smoke (TV1 integrated acceptance).

## 5. For TV1

- This is a separate Draft/HOLD change on top of the accepted `0013` head, as `DEC-P2B-GATEB-STEP4-10` requires; it must not land before #169, #172 and #176.
- Open question: who installs bounds and appoints the first personal logins, and under which deployment authorization. Neither is part of this revision.
