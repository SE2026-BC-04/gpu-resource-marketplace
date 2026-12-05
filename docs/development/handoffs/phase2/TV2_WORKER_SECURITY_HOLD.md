# TV2 Worker incident fence, set-hold: handoff

**Owner:** TV2 · **Contract:** TV3 (`TV3_INCIDENT_FENCE_DELTA.md`, PR #171) · **Acceptance and landing:** TV1 · **Date:** 2026-12-05
**Authorization:** `DEC-P2C-FENCE-FINAL-04` (issue #159 comment 7432985035): test-first implementation of set-hold on development and test databases. Contract read at PR #171 head `56349f4`; TV2 review of it in PR #171 comment 7439166355.
**Status:** revision implemented and tested on a disposable database. No writer, no CLI, no fenced domain path, no deployment. It sits on top of PR #172 (`0012_key_provisioning_grants`). Merging does not authorize applying the revision to a deployment.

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
- The rollout readiness probe expects `0013`, lists the new guard as mandatory (`INSERT OR UPDATE`) and pins the new body of `fn_jobs_guard_delete`. A database at `0012` is not ready for this code.
- `0008` to `0012` name the new head in `APPROVED_HEADS`.

## 3. Privilege consequences

- Any role that deletes Jobs needs `SELECT(id, security_hold)` on `workers` in addition to `SELECT(job_id, settlement_state, settlement_closed_as, settlement_kind)` on `execution_attempts`. The guard is `SECURITY INVOKER`.
- PostgreSQL grants a row lock to any role with a column `UPDATE`. The provisioning group can therefore now run `SELECT ... FOR UPDATE` on `workers`. The writer takes no such lock; this is the residual risk `DEC-P2C-FENCE-FINAL-04` accepted. A test records it.

## 4. Stricter than the contract: needs acceptance

The refusal of other isolation levels in `fn_jobs_guard_delete` is item R1 of the TV2 review of PR #171. Neither TV3 nor TV1 has accepted it yet. Reason: a `REPEATABLE READ` transaction keeps a snapshot from before the setter committed, so it reads the fence as clear even after waiting for the setter. If R1 is rejected, the change is the two lines of the isolation check, its test and the pinned fingerprint.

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
