# TV2 Job retention purge: provider, migration and grant matrix

**Owner:** TV2 · **Review:** TV3 (fence semantics, closed outcomes, role isolation) · **Acceptance, wiring and deployment:** TV1 · **Date:** 2026-12-07
**Authorization:** `DEC-P2B-CLOSEOUT-15` (issue #159 comment 7461135961), `DEC-P2B-PURGE-PROVIDER-16` (PR #182 comment 7481912526), final targeted review (PR #182 comment 7490731990: R182-07, R182-08).
**Status:** port, provider, migration `0015_job_purge` and native tests on a disposable PostgreSQL. Draft and on hold: **the exact grant matrix and the landing of the migration are TV1 decisions.** No production grant, login, credential, Manager wiring or activation.

## 1. What exists

| Item | Where |
|---|---|
| Port `JobPurge` (`purge`, `reconcile`, optional cleanup report sink) and closed outcomes | `backend/src/gpu_marketplace/jobs/purge_ports.py` |
| Provider `PostgresJobPurge` | `backend/src/gpu_marketplace/repositories/job_purge.py` |
| Unit of work identity `PURGE_IDENTITY`, which pins `search_path` | `repositories/unit_of_work.py` |
| Grants, delete guard checks, Listing write refusal | `backend/migrations/versions/0015_job_purge.py` |
| Roles `gpm_purge_rw` (created) and `gpm_purge_app` (reserved, never created) | `common/db_roles.py` |
| Readiness: head, purge privileges, guard fingerprints | `common/rollout_readiness.py` |
| Native tests | `backend/tests/test_job_purge_postgres.py`, `test_job_purge_migration_postgres.py` |

## 2. Exact matrix proposed for acceptance

Group `gpm_purge_rw` (`NOLOGIN`); login `gpm_purge_app`, never created by the bootstrap or a migration. Both without superuser, `CREATEDB`, `CREATEROLE`, `REPLICATION` or `BYPASSRLS`. Database `CONNECT` and schema `USAGE` for the group.

| Table | `SELECT` | `UPDATE` (row lock only) | `DELETE` |
|---|---|---|---|
| `jobs` | `id, listing_id, worker_id, status, terminal_at` | `id` | yes |
| `gpu_listings` | `id` | `id` | no |
| `execution_attempts` | `job_id, settlement_state, settlement_closed_as, settlement_kind` | `job_id` | no |
| `workers` | `id, security_hold` | none (advisory lock) | no |
| `allocations` | `job_id, state` | none | no |

Nothing else. In particular no `DELETE` on any child table: the foreign keys are `ON DELETE CASCADE` and PostgreSQL runs the cascade as the table owner. `gpm_manager_rw` and `gpm_api_rw` get nothing. The Manager uses a separate pool for `gpm_purge_app` and needs no membership in the group.

Tested: the effective privileges equal this list; revoking any one column or privilege in it makes the purge fail closed with nothing deleted; the migration refuses a purge role that already holds anything but `CONNECT`.

### The row lock columns give no write

PostgreSQL has no lock-only privilege: `SELECT ... FOR UPDATE` needs `UPDATE` on at least one column.

- `jobs`, `execution_attempts`: the existing update guards refuse this role.
- `gpu_listings` (R182-02): `trg_gpu_listings_refuse_purge` refuses every `UPDATE` by a member of `gpm_purge_rw`, `SET id = id` included, so `updated_at` cannot move. `FOR UPDATE` fires no `UPDATE` trigger and keeps working.

## 3. Transaction

One `READ COMMITTED` unit of work, native login checked, `search_path = pg_catalog, pg_temp` set before that check, every relation and function qualified (R182-06):

1. Unlocked locator: `listing_id`, `worker_id`.
2. Worker advisory lock, shared (`gpm:worker-key:<worker_id>`), the key the hold setter takes exclusively.
3. Security fence read after the lock.
4. Listing `FOR UPDATE`, Job `FOR UPDATE`, locator recheck.
5. Attempt rows `FOR UPDATE`.
6. Terminal status; slot `IDLE`, or `CLOSED` + `COMMITTED` + `FINALIZE`/`FALLBACK`; no allocation that is not `RELEASED`; `clock_timestamp() >= terminal_at + 552 hours`.
7. `DELETE FROM public.jobs ... RETURNING id`.

### Why the allocation read is stable (R182-01)

The login holds no lock privilege on `allocations`, and needs none:

- a **new** allocation of the Job needs `FOR KEY SHARE` on the Job row through `fk_allocations_job_listing`, which waits for the `FOR UPDATE` of step 4 (tested: the insert waits and then fails, the Job being gone);
- an **existing** allocation accepts one change only, `ACTIVE` to `RELEASED` (`trg_allocations_guard_update`, every caller). A concurrent release can only make the refusal conservative.

Nothing releases an allocation or repairs a counter here. A Job refused with `ALLOCATION_ACTIVE` is an inconsistency for an operator.

### Delete guard

`fn_jobs_guard_delete` now also refuses:

- a Job with an allocation that is not `RELEASED`, for every caller;
- a caller that is neither a superuser nor the database owner and does not hold the Job's Worker advisory lock (R182-05);
  for a lock found held, the guard keeps it until the end of the transaction (R182-07).

**The R182-05 concern was real.** Before this change a direct `DELETE` by the purge login took no Worker lock: with the delete still open, the hold setter committed, and the delete committed after it. The guard had read the hold before it existed. The guard now reads `pg_locks` for the lock of the Job's Worker held by its own backend, and refuses without it: waiting for that lock after the Job row lock would invert the lock order. A caller that takes the lock inside or after taking row locks of its own can deadlock; that is a liveness fault of that caller, not a way past the fence.

**R182-07: presence is not lifetime.** `pg_locks` cannot tell a session advisory lock from a transaction one. Reproduced: take the session form, `DELETE`, unlock before `COMMIT` (`pg_advisory_unlock_shared`, `pg_advisory_unlock` or `pg_advisory_unlock_all`, also after a released savepoint); the hold setter committed while the delete was still open. Correction, only for a lock already found held: `pg_try_advisory_xact_lock_shared` on the same key. A backend extending a lock it holds is granted at once, the try form never waits, and a refusal is fail closed (`job_delete_without_worker_lock`), so Worker-first order stands: no Worker lock is waited for after row locks. A transaction lock cannot be released explicitly; rolling the delete back to a savepoint releases it together with the delete.

### Owner and superuser maintenance (R182-08)

The lock checks do not apply to a superuser or the database owner. A delete under either identity is an **explicitly authorized offline procedure**, never a runtime path:

1. authorization names the operator, the Jobs and the window before anything runs;
2. quiescence: the API, the Manager and every purge client are stopped, and no hold setter or provisioning command runs for the whole window;
3. drain: no open or prepared transaction of a runtime, purge or provisioning role remains, checked in `pg_stat_activity` and `pg_prepared_xacts`;
4. `READ COMMITTED`; the retention, hold, settlement and allocation checks of the guard still bind these identities;
5. the services restart only after the maintenance transaction has ended.

This is a written procedure. Nothing in the database enforces quiescence.

## 4. Closed outcomes

| Outcome | Meaning | Caller |
|---|---|---|
| `PURGED` | delete committed | done |
| `NOT_FOUND` | no such Job | done |
| `REFUSED` + reason | `NOT_TERMINAL`, `NOT_EXPIRED`, `SECURITY_HELD`, `FENCE_UNREADABLE`, `SETTLEMENT_HELD`, `ALLOCATION_ACTIVE`, `LOCATOR_CHANGED`, `GUARD_REFUSED` | do not repeat in a loop; `ALLOCATION_ACTIVE`, `GUARD_REFUSED` and `LOCATOR_CHANGED` deserve an alert |
| `BUSY` | lock timeout or deadlock | a later sweep |
| `UNAVAILABLE` | database, identity or grant problem; nothing committed | operator |
| `OUTCOME_UNKNOWN` | the `COMMIT` may be durable | `reconcile(job_id)`: `ABSENT` is done; `PRESENT` allows a new, fully rechecked `purge`; `UNKNOWN` waits. Never resend a `DELETE` |

### Cleanup report (R182-03)

`purge` and `reconcile` take the owner-issued one-shot `UowCleanupReportSink` of the shared unit of work, published once before anything leaves. A cleanup fault or a failing sink never changes the outcome of a `COMMIT`; a process-control exception carries it as `uow_commit`; only the report attests the release of the connection. Consuming the report in the Manager belongs to the consumer integration (Agent C).

## 5. Not covered: Dispute hold (R182-04)

An open dispute has no table, so nothing here can check it. **This is a Phase 3 integration gate:** the provider and `fn_jobs_guard_delete` must be extended before Disputes are activated. No table is added now.

## 6. Evidence

Commit orders with the actual provider and the native login: **A** (a purge queued behind an uncommitted setter reads the committed hold), **B** (the setter queues behind the purge's shared lock; the purge commits first), **C** (a `REPEATABLE READ` or `SERIALIZABLE` snapshot of the purge login cannot delete), **D** (a setter on one Worker does not block another Worker's purge). Also: two concurrent purges delete once; a backend killed before `COMMIT` reconciles `PRESENT`; a lost `COMMIT` answer reconciles `ABSENT` with one `DELETE` sent; a hold written without the lock is stopped by the guard; a direct `DELETE` without the lock, or with another Worker's lock, is refused; a session lock released before `COMMIT` still holds the hold setter back, the guard does not wait behind a queued setter, and a delete rolled back to a savepoint gives the lock up; a hostile `search_path` and temporary look-alike tables change nothing; upgrade, downgrade, preflight refusals and readiness drift of `0015`.

Not run, not claimed: the Manager's use of the port, bounded discovery and scheduling, pool budget, a deployed smoke, production timeouts (`PENDING_PARAMS`). The Linux run on the exact head is recorded in the PR report.

## 7. Open for TV1 and TV3

1. **TV1:** the matrix structure (section 2) is accepted (PR #182 comment 7490731990). Landing `0015` stays TV1's decision, conditional on closing R182-07 and on exact-head CI.
2. **TV1:** `0015` moves the Manager's expected head (`PHASE2_ROLLOUT_REVISION`). Applying it refuses a deployment whose purge role already holds privileges.
3. **TV3:** fence semantics, the closed outcomes with `ALLOCATION_ACTIVE`, and role isolation.
4. **TV1 / Agent C:** which Jobs the Manager offers to the port, a deterministic cursor, the dedicated pool inside the total budget, the timeouts, and who creates `gpm_purge_app` with which secret.
