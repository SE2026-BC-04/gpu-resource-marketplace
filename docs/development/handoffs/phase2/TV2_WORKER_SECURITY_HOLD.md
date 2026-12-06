# TV2 Worker incident fence, set-hold: handoff

**Owner:** TV2 · **Contract:** TV3 (`TV3_INCIDENT_FENCE_DELTA.md`, PR #171) · **Acceptance and landing:** TV1 · **Date:** 2026-12-05
**Authorization:** `DEC-P2C-FENCE-FINAL-04` (issue #159 comment 7432985035): test-first implementation of set-hold on development and test databases. Contract read at PR #171 head `56349f4`; TV2 review of it in PR #171 comment 7439166355.
**Status:** revision implemented and tested on a disposable database. No writer, no CLI, no fenced domain path, no deployment. It sits on top of PR #172 (`0012_key_provisioning_grants`, merged here at `b11afb8`). TV1 review `DEC-P2B-PROVISION-FENCE-LANDING-12` (issue #159 comment 7441786859) accepted the direction and required revisions R176-01 to R176-06; section 9 tracks them. Merging does not authorize applying the revision to a deployment.

## 1. What `0013_worker_security_hold` adds

| Item | Definition |
|---|---|
| Columns on `workers` | `security_hold boolean NOT NULL DEFAULT false`, `security_hold_at timestamptz`, `security_hold_version bigint NOT NULL DEFAULT 0` |
| Checks | `ck_workers_security_hold_version`, `ck_workers_security_hold_at`, `ck_workers_security_hold_state` |
| Guard `trg_workers_security_hold_guard` (`BEFORE INSERT OR UPDATE`) | `INSERT` only clear (`false`, `NULL`, `0`); `UPDATE` of the fence only `false` to `true` with version plus one; `security_hold_at` is replaced by database time. Every caller, the owner included. `SECURITY INVOKER`, `search_path=pg_catalog` |
| `fn_jobs_guard_delete` | The `0010` body plus two refusals before the delete: any isolation level but `READ COMMITTED` (`job_delete_needs_read_committed`), and a Job whose Worker is held or cannot be read as clear (`job_delete_security_hold`) |
| `gpm_manager_rw` | `SELECT(id, security_hold, security_hold_version)` on `workers`; nothing else, so it cannot lock a Worker row |
| `gpm_provision_rw` | `SELECT` and `UPDATE` of the three fence columns (`SELECT(id)` is already there from `0012`) |

The API keeps its existing table `SELECT` on `workers` and receives nothing new.

## 2. Rollout rules

- **Quiescence is mandatory.** Every Manager binary without the fence is stopped and cannot reconnect until this revision and the fenced code are both deployed. The connected-login check reads `pg_stat_activity` once; it serializes nothing.
- **No domain path reads the fence yet.** Setting a hold today blocks no allocation, settlement, claim, repair or discovery. Do not treat a set hold as containment until the fenced code ships.
- Preconditions, downgrade rules and lock bounds are in `backend/migrations/README.md`.
- The rollout readiness probe expects `0013`, lists the new guard as mandatory (`INSERT OR UPDATE`) and pins the new body of `fn_jobs_guard_delete`. It also judges the three fence columns (type, nullability, default) and the three CHECKs by their reviewed definitions, and runs the provisioning ACL check over the `0012` grants plus the fence grants of this revision. A database at `0012` is not ready for this code.
- Upgrade refuses a drifted predecessor before any change, with the functions the rollout probe uses: the global `UNIQUE` of `0011` and the key guard of `0012` (no second matrix). The provisioning privileges of `0012` are read as ACL entries as well as effective privileges.
- Downgrade takes `ACCESS EXCLUSIVE` on `workers` before it reads any hold, so a hold committed before is seen and refuses the downgrade, and a setter arriving after queues and then finds no column. It also refuses while a `gpm_manager_app` session is connected. `pg_stat_activity` is read once: a point-in-time check that catches a forgotten process and never proves that nothing reconnects.
- `0008` to `0012` name the new head in `APPROVED_HEADS`.

## 3. Privilege consequences

- Any role that deletes Jobs needs `SELECT(id, security_hold)` on `workers` in addition to `SELECT(job_id, settlement_state, settlement_closed_as, settlement_kind)` on `execution_attempts`. The guard is `SECURITY INVOKER`.
- PostgreSQL grants a row lock to any role with a column `UPDATE`. The provisioning group can therefore now run `SELECT ... FOR UPDATE` on `workers`. The writer takes no such lock; this is the residual risk `DEC-P2C-FENCE-FINAL-04` accepted. A test records it.

## 4. Stricter than the contract: approved

The refusal of other isolation levels in `fn_jobs_guard_delete` is item R1 of the TV2 review of PR #171. TV1 approved it in `DEC-P2B-GATEB-STEP4-10` (issue #159 comment 7441587406). Reason: a `REPEATABLE READ` transaction keeps a snapshot from before the setter committed, so it reads the fence as clear even after waiting for the setter.

## 5. Acceptance coverage

| Case | State |
|---|---|
| `FEN-DB-01`, `FEN-DB-02`, `FEN-DB-03`, `FEN-DB-04`, `FEN-DB-20` | covered natively in `backend/tests/test_worker_security_hold_postgres.py` |
| `FEN-DB-05` | only the SQL level set against set; the writer adapter and its unknown-commit outcome are not implemented |
| `FEN-DB-17` | only the delete guard part; the cleanup path is not fenced |
| `FEN-DB-06` to `FEN-DB-15`, `FEN-DB-18`, `FEN-DB-19` | `NOT_RUN`: they need the writer or the fenced domain paths |
| `FEN-DB-16` | no new case in this change |

## 6. Not in this change

- The set-hold writer (contract section 2.2): exclusive Worker advisory lock, compare-and-set with `RETURNING`, closed outcomes including an unknown `COMMIT`, and its CLI.
- Fencing of allocation, finalize, housekeeping, deadline fallback, Outbox claims, repair, Gate B transactions, discovery and the cleanup path.
- Clear, lift, recovery, durable GA-6 rejection, production application and activation: all on hold.
- Edits to TV3's contract documents (`KL-15`, `KL-25`) and the ADR-006 addendum.

## 7. Order against other open work

PR #168 landed on `main` (`125cfd2`); `main` at `4baf065`, which includes commit `4f41679`, is merged into this branch. Remaining landing order: #169, #172, then this change, which has to merge the updated parents and rerun the suite.

## 8. Evidence

Windows 11, disposable PostgreSQL `16.15` (`postgres:16.15-bookworm`, `127.0.0.1:55432`, timezone `Asia/Bangkok`) prepared as `backend/tests/db_safety.py` requires. The runtime and provisioning logins exist only inside tests.

| Run | Result |
|---|---|
| New test file before the revision: RED | the revision and the three columns were missing |
| New test file with the revision | 66 passed |
| Readiness, schema metadata, migration, key and provisioning files after the pin updates | 409 passed, 4 failed: two stand-in migration graphs assumed the grant revision is not the head, and two `0012` cases did not include the new fence columns; all four tests were corrected |
| Provisioning and new test files and the stand-in graph test after that correction | 141 passed |
| Full `backend/tests` and `tests` | 5631 passed, 20 failed, 13 xfailed |
| Two of those 20, caused by this change: a granted deleting role without the new `workers` read, and a second-head graph that did not leave out the `0013` file; both tests corrected, then their two files | 120 passed; the full suite was not run again after these two test-only edits |
| CI on `316d7c6`, before the merge of `main`, backend job on Linux | 5651 passed, 13 xfailed |
| After the merge of `main` `4baf065`: migration, fence, readiness, key, provisioning, grant, finalization, repair and signer provider files | 850 passed, 9 xfailed; the full local suite was not run on this tree |

The other 18 failures are the known set of this Windows host, seen on earlier trees without this change: 16 in `test_cd_delivery.py` and `test_cd_final_remediation.py`, 1 auth browser end-to-end test and 1 runtime HTTP browser end-to-end test.

**NOT_RUN:** a local Linux run; local simulator and frontend suites; a local Compose smoke; any deployed Compose stack; an upgrade against a deployment.

## 9. TV1 revisions R176-01 to R176-06

| Item | State |
|---|---|
| R176-01 synchronize accepted predecessors and landed fixes, one head, runtime grant delta and guard fingerprints | `main` at `2e13170` (#169 landed) and the #172 branch at `b11afb8` are merged here; one head `0013_worker_security_hold`. #172 is not yet accepted or landed, so the order #172 then this change still holds and a later merge of `main` is needed. |
| R176-02 preflight refuses a missing or wrong `0011` unique and a missing or drifted `0012` guard | Done with the rollout probe's own functions (`unique_key_problems`, `guard_problems`); native cases for missing, other shape, missing, disabled, definer, PUBLIC-callable and rewritten guard, none changing anything. |
| R176-03 targeted readiness for the three columns, CHECKs, guard identity and provisioning ACL | Done: `HOLD_COLUMN_*` and `HOLD_CHECK_*` codes, fingerprint and shape of the guard (already pinned), provisioning ACL over the `0012` plus `0013` grants. Not a schema auditor. |
| R176-04 quiescence, Manager exclusion, setter and cleanup race, bounded waits | Downgrade refuses a connected Manager; `ACCESS EXCLUSIVE` stays before any hold is read; both commit orders of a setter against the downgrade are proved natively; waits stay bounded. The orders of a purge against a hold (Worker-first shared lock, then the fence read) need the cleanup implementation: `NOT_RUN`. Schema-only tests are not `FEN` acceptance. |
| R176-05 sync #171 and the decisions | R1 approved (section 4). The contract at #171 head `8605bb9` was not re-read in this change; contract documents are TV3's. No claim that this migration alone prevents allocation, finalization, fallback or Outbox effects. |
| R176-06 native regression and full CI on the exact synchronized head | Native files rerun; CI on the final head is read after the push. Unimplemented `FEN` paths stay `NOT_RUN`. |

### Evidence of the R176 revisions

| Run | Result |
|---|---|
| New tests (predecessor drift, fence columns and checks, fence grants, downgrade with a connected Manager and with a queued setter) before the code | 9 failed, 25 errors (the errors: the upgrade to the head already failed after merging #172, whose provisioning check needs the `granted` state) |
| The same tests after the code | 34 passed |
| Full `backend/tests tests` at `31b6a9e` | 5807 passed, 14 xfailed, 21 failed: the 18 known Windows-host and browser failures and 3 tests of this branch (two stand-in graph cases and one final-state helper that did not know the `0013` grants); CI at `31b6a9e` showed the same 3 |
| Provisioning, readiness, readiness unit and hold files after correcting those 3 tests | 400 passed |
