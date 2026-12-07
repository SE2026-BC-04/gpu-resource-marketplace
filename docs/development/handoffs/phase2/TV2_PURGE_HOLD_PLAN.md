# TV2 purge versus Worker hold: implementation and test plan

**Owner:** TV2 with TV3 · **Decision:** `DEC-P2B-REMAINING-BLOCKERS-14` item 3 (issue #159 comment 7458385436) · **Date:** 2026-12-06
**Status:** PLAN, plus a protocol proof. The provider is not implemented. `backend/tests/test_purge_hold_order_postgres.py` runs orders A, B, C and D of section 3 on a disposable PostgreSQL with a **reference purge transaction that lives only in that test file** (it follows section 2, runs as the cluster owner and decides no login or grant). It shows the setter, the shared Worker lock, the post-lock fence read and `fn_jobs_guard_delete` compose as planned. Removing the post-lock fence read makes three of the six cases fail. It is not evidence that a provider exists, and the provider, its login and its native proofs remain open.

## 1. What exists and what does not

| Piece | State |
|---|---|
| Worker fence columns, set-only guard, Manager `SELECT(id, security_hold, security_hold_version)` on `workers` | Landed with `0013` (#176) |
| `fn_jobs_guard_delete` refuses a Job of a held Worker, a fence that is not clear and any isolation level but `READ COMMITTED` | Landed with `0013`; defense in depth only |
| Worker advisory lock helpers (`gpm:worker-key:` hashing, shared for fenced paths, exclusive for the setter) | Used by TX-ALLOCATE and the key writer; the setter and the shared reader for purge are not written |
| Cleanup provider that purges terminal Jobs (the 552 hour retention path) | **Does not exist** in `backend/src`; only the delete guard exists |

So both commit orders can be proved natively against the guard today, but the provider that must take the locks and read the fence does not exist. That provider is the work.

## 2. Provider contract (what the purge transaction must do)

One `READ COMMITTED` transaction per Job, in this order:

1. Unlocked locator read of the immutable `job_id -> (listing_id, worker_id)`; nothing is decided from it.
2. **Worker-first shared advisory lock** for that Worker.
3. **Subsequent authoritative fence read** of `workers.security_hold` and `security_hold_version`, after the lock and in the same transaction (a read before the lock proves nothing). Held, missing or unreadable: refuse, delete nothing, report a closed code.
4. Domain locks in the approved order: Listing, Job, attempt, then the rows to be removed.
5. **Immutable locator recheck** under those locks (`listing_id`, `worker_id` unchanged) and every retention condition again (terminal, 552 hours after `terminal_at`, no unfinished or unresolved settlement fence, no retention exception).
6. Delete; `fn_jobs_guard_delete` stays as the last, independent refusal.

Unknown `COMMIT` is never retried as a delete; the provider re-reads the Job.

## 3. The two commit orders to prove

| Order | Setup | Expected |
|---|---|---|
| A: hold first | A setter commits the hold; the purge starts afterwards, or is queued on the shared lock behind the setter's exclusive lock | The purge reads the committed hold after its lock and refuses; the Job and every child row stay; the guard is not what stopped it |
| B: purge first | The purge holds the shared Worker lock and the domain locks; the setter queues on the exclusive lock | The purge deletes only a Job that is clear at its read; the setter then commits the hold (version plus one) and applies to what remains |
| C: stale snapshot | A `REPEATABLE READ` transaction snapshots before the hold commits, then tries the delete | The guard refuses (`READ COMMITTED` required); the Job stays |
| D: unrelated progress | A hold on Worker W1 while a purge of a Job of Worker W2 runs | The W2 purge is not blocked by the W1 hold and completes |

Each order is a deterministic native test (a lock-wait probe on `pg_stat_activity`, as in `test_gate_b_recovery_postgres.py`), not a sleep.

## 4. Owners and delta

| Part | Owner |
|---|---|
| Provider, repository port and native tests A to D | TV2 |
| Fence-reader semantics, the closed report codes, consistency with `TV3_INCIDENT_FENCE_DELTA.md` | TV3 |
| Manager wiring, which role runs the purge, composition | TV1 |

**Delta, to be decided by TV1, not assumed:** which login performs the purge and therefore whether it needs `DELETE` on the Job and child tables and `SELECT` on `workers` columns beyond what `0013` grants. This plan adds no schema and no grant. If the answer is yes, the exact grants come back to TV1 before any migration.

## 5. Not covered here

The Worker hold writer itself, recovery or lift (`0014`, HOLD), durable GA-6 rejection (HOLD), and any production activation.
