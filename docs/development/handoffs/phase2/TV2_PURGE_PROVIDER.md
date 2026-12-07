# TV2 Job retention purge: provider and proposed grant matrix

**Owner:** TV2 · **Review:** TV3 (fence semantics, closed codes, role isolation) · **Acceptance, wiring and deployment:** TV1 · **Date:** 2026-12-07
**Authorization:** `DEC-P2B-CLOSEOUT-15` (issue #159 comment 7461135961).
**Status:** port, provider and native tests on a disposable PostgreSQL. **No migration, no role bootstrap change, no production login, no Manager wiring.** The grants below exist only inside the test fixture until TV1 accepts the matrix.

## 1. What exists

| Item | Where |
|---|---|
| Port `JobPurge` (`purge`, `reconcile`) and closed outcomes | `backend/src/gpu_marketplace/jobs/purge_ports.py` |
| Provider `PostgresJobPurge` | `backend/src/gpu_marketplace/repositories/job_purge.py` |
| Unit of work identity `PURGE_IDENTITY` (`gpm_purge_app` / `gpm_purge_rw`) | `repositories/unit_of_work.py` |
| Native tests and the proposed grants (`PURGE_GRANTS`) | `backend/tests/test_job_purge_postgres.py` |

## 2. Proposed exact matrix

Group `gpm_purge_rw` (`NOLOGIN`); the login name `gpm_purge_app` is reserved and never created by a migration. Both without superuser, `CREATEDB`, `CREATEROLE`, `REPLICATION` or `BYPASSRLS`. Database `CONNECT` and schema `USAGE` for the group.

| Table | `SELECT` | `UPDATE` (row lock only) | `DELETE` |
|---|---|---|---|
| `jobs` | `id, listing_id, worker_id, status, terminal_at` | `id` | yes |
| `gpu_listings` | `id` | `id` | no |
| `execution_attempts` | `job_id, settlement_state, settlement_closed_as, settlement_kind` | `job_id` | no |
| `workers` | `id, security_hold` | none (advisory lock) | no |

Nothing else. In particular **no privilege on any child table**: the foreign keys are `ON DELETE CASCADE` and PostgreSQL runs the cascade as the table owner. A test deletes a Job with a simulation reference, an attempt, a bound Inbox row and an allocation and shows all of them gone.

`gpm_manager_rw` gets nothing new. The Manager coordinates the purge by using a second connection pool for `gpm_purge_app`; it needs no membership in `gpm_purge_rw`, and membership would break the isolation (the unit of work and the update guards expect one runtime identity per login).

Tested: the effective privileges equal this list; revoking any one column or privilege in it makes the purge fail closed with nothing deleted. `workers.security_hold_version`, which the Manager reads since `0013`, is not needed here.

### Residual of the lock columns

PostgreSQL has no lock-only privilege: `SELECT ... FOR UPDATE` needs `UPDATE` on at least one column.

- `jobs` and `execution_attempts`: the existing update guards refuse every `UPDATE` by a role that is neither API, Manager nor maintenance, so the grant gives no write. Tested.
- `gpu_listings`: the `0005` guard keeps the identity immutable but accepts a no-op `SET id = id` from any role, which advances `updated_at`. A compromised purge login could do that and nothing else to a Listing. Tested. Closing it needs a change to the Listing guard; not proposed here.

## 3. Transaction

One `READ COMMITTED` unit of work, native login checked:

1. Unlocked locator: `listing_id`, `worker_id`.
2. Worker advisory lock, shared (`gpm:worker-key:<worker_id>`), the key the hold setter takes exclusively.
3. Security fence read after the lock.
4. Listing `FOR UPDATE`, Job `FOR UPDATE`, locator recheck.
5. Attempt rows `FOR UPDATE`.
6. Terminal status; slot `IDLE`, or `CLOSED` + `COMMITTED` + `FINALIZE`/`FALLBACK`; `clock_timestamp() >= terminal_at + 552 hours`.
7. `DELETE FROM jobs ... RETURNING id`. `trg_jobs_guard_delete` judges again.

## 4. Closed outcomes

| Outcome | Meaning | Caller |
|---|---|---|
| `PURGED` | delete committed | done |
| `NOT_FOUND` | no such Job | done |
| `REFUSED` + reason | `NOT_TERMINAL`, `NOT_EXPIRED`, `SECURITY_HELD`, `FENCE_UNREADABLE`, `SETTLEMENT_HELD`, `LOCATOR_CHANGED`, `GUARD_REFUSED` | do not repeat in a loop; `GUARD_REFUSED` and `LOCATOR_CHANGED` mean something broke the protocol and deserve an alert |
| `BUSY` | lock timeout or deadlock | a later sweep |
| `UNAVAILABLE` | database, identity or grant problem; nothing committed | operator |
| `OUTCOME_UNKNOWN` | the `COMMIT` may be durable | `reconcile(job_id)`: `ABSENT` is done; `PRESENT` allows a new, fully rechecked `purge`; `UNKNOWN` waits. Never resend a `DELETE` |

## 5. Evidence

Commit orders with the actual provider and the native login: **A** (a purge queued behind an uncommitted setter reads the committed hold), **B** (the setter queues behind the purge's shared lock; the purge commits first), **C** (a `REPEATABLE READ` or `SERIALIZABLE` snapshot of the purge login cannot delete), **D** (a setter on one Worker does not block another Worker's purge). Also: two concurrent purges delete once; a backend killed before `COMMIT` reconciles `PRESENT`; a lost `COMMIT` answer reconciles `ABSENT` with one `DELETE` sent; a hold written without the lock is stopped by the guard.

Mutation check: removing the Worker lock, the fence check or the Listing lock each makes tests fail.

Not run, not claimed: a Linux run (GitHub Actions) on a pushed head, the Manager's use of the port, a deployed smoke.

## 6. Questions for TV1 and TV3

1. **Accept the matrix** (section 2)? On acceptance TV2 adds the migration (role bootstrap, grants, preflight, downgrade, rollout readiness). It takes the next revision after whatever head is then on `main`; `0014_gate_b_recovery` is still in Draft PR #177.
2. **Allocation consistency:** the database does not forbid a terminal Job with an `ACTIVE` allocation. Purging one would remove the row and leave the Listing counter raised. Should the purge refuse it? That adds `SELECT (job_id, state)` on `allocations`.
3. **Retention exceptions:** an open dispute has no table yet, so nothing can check it. The step that adds disputes must extend this transaction and the delete guard.
4. **TV1:** which Jobs the Manager offers to the port, how often, the timeouts, and who creates `gpm_purge_app` with which secret.
