# TV2 persistence-side Worker security fence: accepted integration plan

**Owner:** TV2 · **Coordination:** TV3 (semantics, `FEN-SEC`), TV4 (Scheduler acceptance, allocation outcome mapping), Agent C (Manager consumer, ownership, wiring, integrated acceptance), TV1 (landing) · **Date:** 2026-12-08
**Decisions:** `DEC-P2B-DOMAIN-FENCE-17` ([PR #184 comment](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/184#issuecomment-7482079985), R184-01 to -06) and `DEC-P2B-DOMAIN-FENCE-CLOSEOUT-18` ([#159 comment](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7504173416)).
**Contract:** `TV3_INCIDENT_FENCE_DELTA.md` sections 3 and 5, as on `main` `1bf7fe9`.

**Status:** the plan is accepted and all four slices are authorized, test-first on disposable PostgreSQL. Slice 1 is in Draft PR [#187](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/187), slice 2 in Draft PR [#191](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/191) and the repair part of slice 3 in Draft PR [#192](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/192). Nothing is landed; the Outbox dispatch claim and slice 4 are not written. **A partial deployment is not an incident hold.**

## 1. What is on `main`

| Change | What it gives the fence |
|---|---|
| `0013` | the three fence columns, the transition guard, and `SELECT (id, security_hold, security_hold_version)` on `workers` for `gpm_manager_rw` |
| #171 | the TV3 contract and its lock matrix |
| #177 | Gate B Step 4 offline recovery. It stays disabled and separate and takes no Worker lock |
| #180 | the set-hold writer and CLI |
| #182 (`0015`) | the retention purge provider, fenced in its own provider and delete guard |

The reads below need **no new grant and no new revision**. `jobs.worker_id` is immutable for every writer (`trg_jobs_guard_update`).

## 2. Rules for every fenced path (R184-01)

- One shared helper, `repositories/worker_fence.py` (slice 1): the Worker advisory lock shared and the fence read.
- The Worker lock is the first lock. The Worker id comes from an unlocked immutable locator and is rechecked after the row locks; a mismatch writes nothing.
- The transaction runs `READ COMMITTED` and the fence is read in a **later statement** than the lock.
- A missing row or an unreadable fence fails closed.
- Transaction ownership stays in the repositories.
- No Worker lock after a domain row lock and no try-lock. The one exception is the purge delete guard, which may only extend a lock its own backend already holds on the same key (`CLOSEOUT-18`); TV3 owns that contract text. No other path may use it.

## 3. Behaviour per path

| Path (file) | Where the fence is read | When held | Slice |
|---|---|---|---|
| `allocate_one_listing` (`allocation.py`) | after the locks and locator rechecks, before any write | `Blocked("WORKER_SECURITY_HOLD")`, zero writes | 1 |
| `open_intent`, `T1` (`finalization_fence.py`) | after the locks and the terminal check | no intent is opened; `SecurityHeld`. `REJECT` stays refused (GA-6) | 2 |
| `finalize_one`, `T2` (`finalization.py`) | after the locks and the terminal check, before the candidate lock | close **its own** `OPEN` slot `NO_EFFECT`; candidate stays `PENDING`; allocation stays | 2 |
| `deadline_fallback`, `T2` (`deadline_fallback.py`) | after the locks and the terminal check, before the clock read | as `finalize_one`; no `SYSTEM_FAULT` and no release, also past the hard deadline | 2 |
| `settle_terminal_pending` (`finalization.py`) | after the locks and the terminal checks | `SecurityHeld`; `PENDING` rows untouched | 2 |
| `claim_one`: first dispatch, retry, suppression (`outbox_delivery.py`) | per candidate, before claim or suppress | row untouched: no claim, no suppression, no attempt counted | 3 |
| `claim_repair_resend` (`outbox_repair.py`) | before the claim CAS | `RepairNoop(SECURITY_HOLD)`; count, version and lease unchanged | 3 |

**Unchanged by design:** ingress, Outbox `settle` and `finish_repair_resend` (existing committed claims and their bookkeeping keep their approved semantics), Submit, cancel, Pause/Resume, every `reconcile_*` and verification read, and Gate B slot housekeeping (`acknowledge`, `ROLLED_BACK` closure, tightening), which takes **no** Worker lock. `reject_candidate` writes nothing and stays on HOLD.

### 3.1 Settlement (R184-02, R184-03)

- The Gate B `T1`/`T2` ownership rules are unchanged. `T2` may close only the `OPEN` slot of its own operation.
- A held `T2` closes `NO_EFFECT`. The closure's `COMMIT` must be **known** before it is acknowledged; an unknown `COMMIT` is reconciled as today.
- The approved `AlreadyTerminalNoop` precedence stays: a consistent terminal Job answers it, held or not.

### 3.2 Outbox claims (R184-04)

- One transaction per candidate: Worker lock, lock exactly that row, recheck binding and due state, fence, then claim or suppress.
- The scan and the time are bounded. A held candidate is left untouched.
- A claim `COMMIT` must be known before any HTTP call. No HTTP call after an unknown claim or an unsafe cleanup, and no database connection is held during HTTP.
- **Per-checkout managed ownership is agreed with Agent C before `claim_one` is restructured.** A one-shot cleanup report is never reused across units of work. A separate Manager-owned operation per candidate is preferred if it fits the bounded executor.

### 3.3 Discovery (R184-05)

Discovery is a hint and never authority. Listing discovery (slice 1), the Inbox, terminal-row and due-Job reads of `candidate_discovery.py` (slice 2), and the Outbox and repair locators (slice 3) pass over held Workers, so their rows cannot fill every page (`FEN-SEC-03`). The D-19 cursor, wrap and inspected-prefix semantics are preserved. The per-Job candidate scan `iter_eligible_inbox` cannot starve another Job.

## 4. Delivery

Separate small Draft PRs, test-first, native logins, both commit orders, an unrelated Worker making progress, fail-closed reads, stale locator and ownership regressions.

| Slice | Content | Tests | State |
|---|---|---|---|
| 1 | helper, allocation, allocation discovery | `FEN-DB-06`, `-13` | Draft PR #187 |
| 2 | `T1`, both `T2`, terminal housekeeping, their discovery | `FEN-DB-07`, `-08`, `-09`, `-11`, `-15`, `-13` | Draft PR #191 |
| 3 | first, retry, suppression and repair claims, their discovery | `FEN-DB-10`, `-18`, `-13` | repair claim and discovery: Draft PR #192; `claim_one`: after the ownership agreement |
| 4 | cross-path stress, restart, native evidence, with TV3, TV4, Agent C and the Manager of #111 | `FEN-DB-14`, remaining `-12` | after slices 2 and 3 |

Slices 2 and 3 run in parallel on the helper of slice 1. Scoped slice 1 does not wait for slice 4 to land.

## 5. Owners of the remaining items

| Owner | Item |
|---|---|
| TV3 | fence semantics and `FEN-SEC` evidence; `FEN-SEC-07` inventory including the #177 recovery functions and the recovery/incident boundaries (R184-06); contract text for the purge exception; D05 offline evidence-verifier design |
| TV4 | Scheduler acceptance and the allocation outcome mapping |
| Agent C | Manager handling of `Blocked("WORKER_SECURITY_HOLD")`, `SecurityHeld` and `RepairNoop(SECURITY_HOLD)` (no busy retry, an alert, no fallback loop on a held Job); per-candidate claim ownership; integrated acceptance and runtime wiring |
| TV1 | landing |

## 6. Held and not claimed

- Production parameters, including the claim connection and time budget, are `PENDING_PARAMS`. Disposable profiles only.
- No production credentials, grants, migration, deployment or activation; no clear or lift; no actual recovery; no durable GA-6 rejection. Recovery stays disabled and separate, and gets no Worker lock without a new decision. Affected `FINALIZE`/`REJECT` recovery is `KEEP` only.
- The rejection half of N-13 is `BLOCKED`. Full N-14 and the integrated `FEN` evidence are `NOT_RUN`.
- **Activation condition:** protection starts only when every row of section 3 is deployed and its tests pass, and every Manager binary without the fence is stopped (delta section 6). The database does not stop an old binary.
