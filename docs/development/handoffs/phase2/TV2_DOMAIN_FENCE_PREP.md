# TV2 persistence-side Worker security fence: integration preparation

**Owner:** TV2 · **Coordination:** TV3 (semantics, `FEN-SEC`), TV1 (runtime handling, landing), TV4 (Scheduler races) · **Date:** 2026-12-07
**Basis:** `TV3_INCIDENT_FENCE_DELTA.md` at PR #171 head `b1c37e0` (TV1: `DESIGN_ACCEPTED_MINOR_SYNC_REQUIRED`, not yet landed), sections 3 and 5. Source read at `main` `fb6483d`.
**Status:** preparation only. **No source changed and no test written or run.** A hold set today blocks only Job deletion; do not claim an incident hold works.

## 1. What is already in place

- `0013`: the three fence columns, the transition guard, and `SELECT (id, security_hold, security_hold_version)` on `workers` for `gpm_manager_rw`. The reads below need **no new grant and no new revision**. `jobs.worker_id` is immutable for every writer (`trg_jobs_guard_update`).
- `allocate_one_listing` already takes the Worker lock shared and first.

## 2. Shared piece

One helper in `repositories/`, used by every fenced path, so the lock key and the read cannot drift:

1. `pg_advisory_xact_lock_shared(hashtextextended('gpm:worker-key:' || :worker_id, 0))` as the first lock of the transaction.
2. A **separate, later** statement `SELECT security_hold FROM workers WHERE id = :worker_id`. Missing row or unreadable fence: no write.

One typed `SecurityHeld(job_id)` in `finalization_contract.py` for the settlement paths.

## 3. Changes per path

| Path (file) | Today | Change | When held |
|---|---|---|---|
| `allocate_one_listing` (`allocation.py`) | locator, Worker lock, Listing lock, FIFO head | fence read after the locks, before any write | `Blocked("WORKER_SECURITY_HOLD")`; `BlockedReason` is in `manager/allocation_ports.py` |
| `open_intent`, `T1` (`finalization_fence.py`) | `_LOCATE_JOB` reads `listing_id`; `_lock_located` | locator also reads `worker_id`; Worker lock before `_LOCK_LISTING`; recheck `job.worker_id` under the Job lock | open no intent, `Abandon(SecurityHeld)`. `FINALIZE` and `FALLBACK`; `REJECT` stays refused (GA-6) |
| `finalize_one`, `T2` (`finalization.py`) | `_lock_job`: Listing, Job, slot, allocation | same lock and locator; fence after the terminal check, before the candidate lock | close own `OPEN` slot `NO_EFFECT` (the existing `no_effect(...)` path); candidate stays `PENDING` |
| `deadline_fallback`, `T2` (`deadline_fallback.py`) | its own lock statements; `_LOCK_JOB` reads only `status` | same; `_LOCK_JOB` also reads `worker_id`; fence after the terminal check, before the clock read | `no_effect(SecurityHeld)`; no `SYSTEM_FAULT`, no release, also past the deadline |
| `settle_terminal_pending` (`finalization.py`) | `_lock_job` | same lock; fence after the terminal check | `Abandon(SecurityHeld)`; `PENDING` rows unchanged |
| `claim_one` (`outbox_delivery.py`) | one transaction: up to `scan_limit` rows by `FOR UPDATE SKIP LOCKED`, suppressing several and claiming one | **restructure**: an unlocked candidate locator joined to `jobs.worker_id`, then one transaction per candidate (Worker lock, lock exactly that row, recheck due state, fence, claim or suppress) | row untouched: no claim, no suppression, no attempt counted |
| `claim_repair_resend` (`outbox_repair.py`) | locator, Listing, Job, Outbox | locator also reads `worker_id`; Worker lock first; fence before the claim CAS | `RepairNoop(SECURITY_HOLD)`, new reason |

Unchanged by design: ingress, Outbox `settle`, `finish_repair_resend`, Submit, cancel, Pause/Resume, every `reconcile_*` and verification read, Gate B slot housekeeping (`acknowledge`, `ROLLED_BACK` closure, tightening). `reject_candidate` writes nothing today and stays on HOLD. The retention purge is fenced in its own provider (separate change).

### Discovery (hint only, never authority)

`allocation_discovery.py`, the Inbox, terminal-row and due-Job queries of `candidate_discovery.py`, the Outbox candidate locator and the repair discovery skip held Workers. Without this, rows of a held Worker stay oldest forever and can fill every page (`FEN-SEC-03`). Discovery runs as the Manager, which already may read the fence.

## 4. Order of delivery

Each slice is test-first on disposable PostgreSQL with native logins, deterministic barriers and both commit orders.

| Slice | Content | Tests |
|---|---|---|
| 1 | helper, allocation, allocation discovery | `FEN-DB-06`, `-13` (allocation) |
| 2 | `T1`, both `T2`, terminal housekeeping, their discovery. One change: `T1` and `T2` share the outcome | `FEN-DB-07`, `-08`, `-09`, `-11`, `-15`, `-13` |
| 3 | first, retry, suppression and repair claims, their discovery | `FEN-DB-10`, `-18`, `-13` |
| 4 | cross-path stress and restart | `FEN-DB-14`, remaining `-12` |

Slice 2 and slice 3 touch different files and can run in parallel once slice 1 has landed the helper.

**Activation condition:** protection starts only when every row of section 3 is deployed and its tests pass. A partial deployment is not an incident hold.

## 5. Coordination needed

**TV1**

1. May TV2 start slice 1 now, or only after #171 lands? Its matrix is what the tests pin.
2. Runtime handling (#111) of `SecurityHeld`, `Blocked("WORKER_SECURITY_HOLD")` and `RepairNoop(SECURITY_HOLD)`: no busy retry, an alert, and no fallback attempt loop on a held Job. `manager/finalization.py` currently knows none of these.
3. Per-candidate claiming turns one claim transaction into up to `scan_limit` transactions. The connection and time budget of `claim_one` is `PENDING_PARAMS`.
4. Quiescence at rollout: every Manager binary without the fence stopped (TV3 delta section 6). The database does not stop an old binary.

**TV3**

1. `FEN-SEC-07` inventory: besides the paths above, the purge provider deletes the Job graph, and the Gate B recovery functions of PR #177 write only the settlement slot. Please confirm the recovery functions need no row in matrix 3.2; they take no Worker lock.
2. `finalize_one` when held: the matrix reads the fence after the terminal check, so a terminal Job still answers `AlreadyTerminalNoop`. Confirm.

**TV4:** allocation outcome mapping and the Scheduler race of slice 1.
