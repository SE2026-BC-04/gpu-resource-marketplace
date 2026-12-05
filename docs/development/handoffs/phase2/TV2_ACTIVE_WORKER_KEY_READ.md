# TV2 active Worker key read: handoff

**Owner:** TV2 · **Consumer:** TV3 G1 gate · **Composition:** TV1 · **Date:** 2026-12-05
**Contract:** `TV3_KEY_LIFECYCLE_PROVISIONING_CONTRACT.md` KL-29 and KL-34; `DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01` (PR #167 comment 7429273789); R02 of `DEC-P2C-SECURITY-CLOSEOUT-03` (issue #159 comment 7430402200).
**Status:** provider implemented and tested on a disposable database; not wired. It sits on top of PR #167 and cannot land before it.

## Interface

```python
keys = PostgresActiveWorkerKeyReadV1(manager_sessions, lock_timeout_ms=..., statement_timeout_ms=...)
keys.read_active_worker_keys(worker_id, report=sink)  # ActiveWorkerKeySnapshotV1
```

`repositories/active_worker_keys.py` implements TV3's `ActiveWorkerKeyReadPortV1`; TV3's types are used unchanged.

- One `READ COMMITTED` read-only unit of work on the native Manager login. No advisory or row lock is taken, so a writer is never waited for; `TX-ALLOCATE` still rechecks under the Worker lock.
- `db_now` is `clock_timestamp()` read before the rows, in UTC. A proof expiry counted from it can only be early.
- At most two active rows are returned, which is enough to tell a rotation window apart.
- A value that is not a `UUID` raises `TypeError` before a Session is opened and publishes no report.
- A failed read raises the unit of work's `DependencyUnavailable` or `TransactionOwnershipLost` with `uow_cleanup`; `report` receives the single cleanup report from the unit of work.
- It uses the Manager privileges that already exist; no grant, role or migration is added.

## Evidence

Windows 11, disposable PostgreSQL `16.15`: `test_active_worker_keys_postgres.py` failed at collection before the module existed, then 15 passed. The time limits in the tests are explicit test values.

**NOT_RUN:** the full suite on this branch; a Linux run; any Manager composition through `ManagerResourceAdmission.submit_db`; the Simulator exchange against a real signer.

## Not done here

The provisioning role, its grants and guards, and `uq_worker_public_keys_raw` are separate TV2 changes. Time budgets are `PENDING_PARAMS`.
