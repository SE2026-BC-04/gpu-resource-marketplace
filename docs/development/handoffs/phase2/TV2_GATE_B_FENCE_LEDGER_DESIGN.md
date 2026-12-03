# TV2 Gate B: durable settlement intent and fence ledger (L2 design)

**Owner:** TV2 (database and persistence). **Reviewer for direction:** TV1.
**Status:** `PROPOSED`. Design only. No code, migration, grant, trigger, configuration or numeric value is authorized or added by this document. Every test in section 11 is `NOT_RUN`. Gate B is **not** accepted.

## 1. Basis

| Source | Use |
|---|---|
| `DEC-P2B-GATE-B-DIRECTION-01` (PR #137 comment 7367756959) | answers `GB-1..GB-5`; asks for this design; "no migration/code for ledger until reviewed" |
| `P2B_UOW_INTERFACES.md` common contract, `B-IF-05`, `B-IF-07`, `B-IF-07A` sections 3 and 4 | ports, identity fence, graph classes, `reconcile_settlement` |
| `TV2_P2B15_DEADLINE_FALLBACK.md` sections 5 and 6 (PR #137, head `a1a5555`) | what is blocked |
| `database-design.md` sections 2, 9, 11 | 18-table catalog, retention, lock order |
| `change-control.md` sections 1-3 | change class and gates |

The checked-in `B-IF-07A` text is still `PROPOSED_FOR_ACK`. This design does not turn it into an approved contract.

### 1.1 Fixed inputs

| # | Rule |
|---|---|
| F1 | The operation identity is durable **before** the settlement mutation starts. |
| F2 | An unresolved fence survives a restart. A coherent graph is reconciled before any re-drive. |
| F3 | `G-RUNNING` alone never proves that an unknown `COMMIT` rolled back. |
| F4 | A lost `FINALIZE` whose candidate is now rejected on a `G-RUNNING` Job stays `SettlementUnknown`. The fence blocks fallback and re-drive across restarts. |
| F5 | No restart, timeout, retry budget or cursor reset clears a fence. |
| F6 | Only an explicitly authorized recovery owner lifts a fence, after documented exact-identity evidence, with a durable audit record. |
| F7 | The re-drive budget is `PENDING_PARAMS`. |
| F8 | No production caller invokes the fallback before Gate B is accepted. |

### 1.2 Change class and a conflict that needs a decision first

The task is classified **L2**. The approved catalog has **18 tables**, and `change-control.md` section 1 makes a 19th table **L3** (owner or stakeholder decision before any work on it). `DEC-P2B-GATE-B-DIRECTION-01` chooses a "ledger" but states that it is not schema authorization. This document therefore defines the **logical record** once and offers two physical forms (section 3.2). It recommends the form that stays inside 18 tables. The choice is question `Q1`.

## 2. Goal and scope

A process that loses the answer to a settlement `COMMIT`, or dies around it, must not lead any later process to settle the same Job a second, contradictory way.

**In scope:** the settlement ports `finalize_one`, `reject_candidate` and `deadline_fallback`, their `reconcile_settlement`, and the authorized lift of a fence.

**Out of scope:** `TX-ALLOCATE` and `reconcile_allocation`, Outbox claim/ACK, `B-IF-06R`, Inbox ingress, discovery paging, the Manager cycle (TV1), graph repair of a `G-INVALID` Job, the global quarantine of unbound settled rows (`IF-4`), and the `GA-6` rejection provenance. `reject_candidate` writes nothing today because of `GA-6`; the ledger covers it so that opening `GA-6` later does not reopen Gate B.

## 3. Ledger

### 3.1 Logical record: one fence slot per Job

The fence is **Job-level**: while it is not `IDLE`, no new settlement operation of any kind starts on that Job. A narrower per-row fence would let a fallback or another candidate settle a Job whose earlier outcome is unknown.

| Field | Type (proposed) | Meaning |
|---|---|---|
| `state` | `varchar(10)`, not null, default `IDLE` | `IDLE`, `OPEN`, `UNRESOLVED` |
| `version` | `bigint`, not null, default `0` | fencing token; increases by exactly 1 on every change of the slot |
| `operation_id` | `uuid`, null | chosen by the caller before the intent transaction; stable for that intent |
| `kind` | `varchar(8)`, null | `FINALIZE`, `REJECT`, `FALLBACK` |
| `inbox_id`, `result_id` | `uuid`, null | required for `FINALIZE` and `REJECT`, null for `FALLBACK` (none is invented) |
| `rejection_code` | `varchar(48)`, null | `REJECT` only; one of the four definitive codes |
| `opened_at` | `timestamptz(6)`, null | `clock_timestamp()` after the locks |
| `owner_instance` | `uuid`, null | random id of the opening process; **diagnostic only, never a lease or an expiry** |
| `unresolved_reason` | `varchar(32)`, null | closed set, section 4.3 |
| `unresolved_at` | `timestamptz(6)`, null | database time |
| `sqlstate` | `char(5)`, null | of the lost or failed `COMMIT`, if PostgreSQL gave one |
| `closed_as` | `varchar(16)`, null | how the last operation ended: `COMMITTED`, `ROLLED_BACK`, `NO_EFFECT`, `LIFT_RELEASED`, `LIFT_SETTLED` |
| `closed_xid` | `xid8`, null | `pg_current_xact_id()` of the closing transaction, set by the guard, never by the caller |
| `recovery_log` | `jsonb` array, not null, default `[]` | append-only recovery records, section 7.3 |

`attempt_id` and `job_id` come from the owning attempt. `closed_as` and the identity fields of a closed operation stay until the next intent overwrites them, so the owner can always ask "what happened to my `operation_id`".

Row shape (CHECK candidates): `IDLE` has no `unresolved_*`; `OPEN` and `UNRESOLVED` have `operation_id`, `kind`, `opened_at` and no `closed_as`; `UNRESOLVED` has `unresolved_reason` and `unresolved_at`; the `inbox_id`/`result_id`/`rejection_code` presence follows `kind`.

**Never stored:** envelope bytes, signatures, payloads, keys, tokens, oracle data, driver or SQL text.

### 3.2 Physical form (decision `Q1`)

| Option | Shape | For | Against |
|---|---|---|---|
| **S2 (recommended)** | columns `settlement_*` on `execution_attempts` (one attempt per Job in the MVP, `uq_execution_attempts_job_id`) | 18 tables stay; L2; already at lock level 2; purged with the Job | mixes mutable state into a row that is immutable today; holds only the current slot, so history is the closed fields plus `recovery_log`; needs a first Manager `UPDATE` grant on this table and a new guard trigger |
| S1 | new table `settlement_intents`, one row per operation, partial unique index on `job_id` where `state <> 'IDLE'` | real ledger history; separate ACL; cleaner guards | **19th table: L3**, owner decision, `database-design.md` and retention design change first |
| S3 | `audit_events` | exists | rejected: independent 23-day TTL, insert-only, no Manager grant (`D-04` held), and no essential per-Job evidence may live only there |
| S4 | file or process-external store | no schema | rejected: not atomic with the effects, breaks PostgreSQL as source of truth |

The rest of this document is independent of S1 or S2 unless it names a column grant.

### 3.3 Index

Listing fences for startup and alerting needs `state <> 'IDLE'`. A partial index on `(unresolved_at)` or `(opened_at)` with that predicate is a candidate. It needs the same schema approval and an `EXPLAIN` sample; none is claimed.

## 4. Protocol

### 4.1 State machine

| From | To | Who | Condition |
|---|---|---|---|
| `IDLE` | `OPEN` | Manager | intent transaction `T1` |
| `OPEN` | `IDLE` (`COMMITTED`) | Manager, owner of the intent | inside the same transaction as the business effects (`T2`) |
| `OPEN` | `IDLE` (`NO_EFFECT`) | Manager, owner | `T2` decided on no business write; it commits only the closure |
| `OPEN` | `IDLE` (`ROLLED_BACK`) | Manager, owner | PostgreSQL proved that the `COMMIT` of `T2` failed (`is_definite_commit_rollback`) |
| `OPEN` | `UNRESOLVED` | Manager | section 4.3; tightening only |
| `OPEN` or `UNRESOLVED` | `IDLE` (`LIFT_*`) | recovery role only | section 7 |

No other edge exists. In particular the Manager has **no** edge out of `UNRESOLVED`, and no edge is driven by time.

### 4.2 Transactions

Every transaction is one `PostgresUnitOfWork` call as the native login, `READ COMMITTED`, with `lock_timeout` and `statement_timeout` (values `PENDING_PARAMS`), and takes **Listing, Job, attempt/allocation** in that order.

**`T1`, open the intent.** Preceded by the usual unlocked hint reads, so an intent is not opened for work that is plainly not due.

1. Locate, lock Listing, Job, attempt.
2. If the slot is not `IDLE` and its `operation_id` is not the caller's: abandon, answer `FenceHeld(job_id, state)`.
3. Check identity: the attempt belongs to the Job; for `FINALIZE`/`REJECT` the Inbox row exists with that `result_id` and binding.
4. Set `OPEN`, the identity fields, `opened_at`, `version + 1`. `COMMIT`.

`T2` starts **only** after `T1` is known durable. A definite rollback of `T1` ends the operation. An unknown `COMMIT` of `T1` is resolved by reading the slot **under the same locks**: the caller's `operation_id` present and `OPEN` means continue; absent means nothing was opened. A lock-free read is not enough, because the lost backend may still be committing while it holds the Job lock.

**`T2`, settle.**

1. Locate, lock Listing, Job, attempt.
2. Under the attempt row lock, require `state = 'OPEN'`, `operation_id = :op` and `version = :version`. Otherwise abandon the whole transaction with `FenceLost`; no business effect.
3. The existing port logic, unchanged in its rechecks (allocation, then `result_inbox`, contribution, aggregate). Its last statement is the closure, a compare-and-set on the same three values that sets `IDLE`, `closed_as` and `version + 1`. Zero rows aborts the transaction.
4. A business decision with no write (`NotYetDue`, `ContinueCandidateScan`, `AlreadyTerminalNoop`, `PrecedingPending`, `AlreadyDecidedNoop`) commits the closure alone as `NO_EFFECT`. This removes the window that a rollback followed by a separate closing transaction would leave. It changes the present "abandon and roll back" behaviour of these paths and needs the matching contract wording (`Q5`).
5. A fault (`SettlementInvariantBroken`, `BINDING_MISMATCH`, an extractor error) rolls back; a separate transaction then moves the slot to `UNRESOLVED` (`Q6`).

Because the closure and the effects share one `COMMIT`, they are durable together or not at all.

**Fencing.** The original lost `T2`, a re-drive and a recovery lift all need the same `(operation_id, version)` under the Job lock. At most one of them changes the slot. A late backend whose `version` is stale writes nothing.

### 4.3 When the slot becomes `UNRESOLVED`

| `unresolved_reason` | Trigger |
|---|---|
| `COMMIT_UNKNOWN` | unknown `COMMIT` of `T2` that is not re-driven (always, while the budget is `PENDING_PARAMS`) |
| `CANDIDATE_VERDICT_CHANGED` | lost `FINALIZE`, fresh verification now rejects the candidate (F4) |
| `RECONCILE_UNKNOWN` | `reconcile_settlement` answered `SettlementUnknown` |
| `INVARIANT_BROKEN` | `G-INVALID`, `E-BAD` or an invariant fault in `T2` |
| `ROLLBACK_BUDGET` | a re-drive budget was reached (only once a budget exists) |

Marking is itself a compare-and-set on `(operation_id, version)`. If it matches zero rows because the lost `T2` committed meanwhile, the slot already says `COMMITTED` and that is the answer. If marking fails or its `COMMIT` is lost, the slot is still `OPEN`, which blocks the same way. **Safety never depends on the mark succeeding.**

### 4.4 Reconciliation with the ledger

`reconcile_settlement` stays read-only and reads the slot **in the same single statement** as the graph, so both come from one snapshot. The `B-IF-07A` decision table is not widened. The slot only narrows what the caller may do. The F4 case reads `NotSettled` from the graph (`G-RUNNING`, `E-PEND`) until the fresh verification rejects; from then on the caller holds it as `SettlementUnknown`, and the contract text must say so.

| Slot for the expected `operation_id` | Graph answer | Meaning and action by the **owning** process |
|---|---|---|
| `IDLE`, `COMMITTED` | `Settled` | committed; done |
| `IDLE`, `COMMITTED` | anything else | contradiction; alert; how it is held is `Q7` |
| `IDLE`, any other `closed_as` | any | the operation is closed without a business effect of its own; no re-drive of it; ordinary discovery decides later work |
| `OPEN` | `NotSettled` | **no proof of rollback** (F3). Budget defined and fresh evidence still gives the same verdict: re-drive `T2` with the same identity and `version`. Budget undefined: mark `UNRESOLVED`. Never open a new operation |
| `OPEN` | `NotSettled`, `FINALIZE`, fresh verifier now rejects | mark `UNRESOLVED` `CANDIDATE_VERDICT_CHANGED` (F4). No `reject_candidate`, no fallback |
| `OPEN` | `Settled` or `SettledOther` | cannot happen if every writer honours the fence (the closure commits with the effects). Mark `UNRESOLVED` `INVARIANT_BROKEN` (`Q8`) |
| `OPEN` | `SettlementUnknown` | mark `UNRESOLVED` |
| `UNRESOLVED` | any | nothing. Skip until recovery |
| another `operation_id`, or read fault | any | nothing; a read fault is `DependencyUnavailable`, never `NotSettled` |

The existing `REJECT` rule of `B-IF-07A` (a changed verdict leaves the row an ordinary `PENDING` candidate, Option A) writes no stale rejection. With the ledger the lost `REJECT` slot is still unresolved for the Job until closed; whether Option A may close it as `NO_EFFECT` is `Q9`.

## 5. Restart and ownership

- **Ownership.** TV2 owns the ledger schema, adapters, guards and tests. TV1 owns the Manager cycle that opens and drives intents. TV5 owns the verdict policy, TV3 the verifier. The recovery owner is a person or role that TV1 or the lead must name (`Q2`).
- **A process drives only intents whose `operation_id` it created in its own memory.** After a restart every non-`IDLE` slot is **foreign**: the new process may run the read-only reconciliation for alerting, but it does not re-drive, close or lift it, whatever the graph looks like. This gives F2 to F5 without relying on in-memory state: a crash between "fresh verifier rejected" and "mark `UNRESOLVED`" leaves a foreign `OPEN` slot that no process re-verifies.
- **No lease.** `owner_instance` and `opened_at` age raise alerts only. A second Manager instance sees the first one's intent as foreign and answers `FenceHeld`.
- **Startup writes nothing to the ledger.** Moving foreign `OPEN` slots to `UNRESOLVED` at startup would be safe in direction but would break a live peer's operation; it is not proposed.
- **Discovery.** `list_pending_candidates` and `list_due_running_jobs` stay hints and may return a fenced Job. `FenceHeld` counts as examined-and-deferred (`P2B-DRT-53`), so the cursor moves on and unrelated Jobs progress. The durable slot replaces the process-local unresolved-settlement set as the authority; the in-memory set may remain as a cache.
- **Unaffected writers.** Ingress still stores receipts for a fenced Job. API cancel concerns `QUEUED` Jobs only. Outbox behaviour is unchanged (`IF-5`).
- **Cost, stated plainly.** Any crash or unknown `COMMIT` between a durable `T1` and the closure of its slot leaves the Job `RUNNING` and its GPUs reserved until recovery acts, including cases where nothing was written. This is the price of F3 and F5. `Q3` asks whether TV1 wants a stronger proof rule instead.

## 6. Crash windows

| # | Failure point | Durable state | After restart |
|---|---|---|---|
| W0 | before `T1` `COMMIT` | slot `IDLE`, no effect | ordinary discovery |
| W1 | `T1` `COMMIT` unknown | `IDLE` or `OPEN` | `IDLE`: ordinary. `OPEN`: foreign, held |
| W2 | after `T1`, before `T2` begins | `OPEN`, no effect | held |
| W3 | inside `T2` before `COMMIT` | `OPEN` once PostgreSQL rolls the backend back; until then the Job lock is held | held |
| W4 | `T2` `COMMIT` sent, answer lost, process alive | both durable or neither | `IDLE`/`COMMITTED`: done. `OPEN`: section 4.4 |
| W5 | same, process dies | same | `IDLE`: done. `OPEN`: held |
| W6 | lost `FINALIZE`, candidate now rejected, before the mark | `OPEN` | held (F4) |
| W7 | during or after the mark | `OPEN` or `UNRESOLVED` | held either way |
| W8 | definite rollback of `T2`, before the `ROLLED_BACK` closure | `OPEN` | held (the proof lived only in the dead process) |
| W9 | during a recovery lift | lifted with its record, or unchanged | recovery repeats from fresh evidence |
| W10 | late `T2` backend after a lift | slot `version` advanced | compare-and-set matches nothing; no effect |

**Outside the model:** restoring a backup or failing over to a replica that lost committed transactions can remove a slot together with its effects, or restore an older slot. The deployment must not claim Gate B across such an event without a separate recovery procedure (`Q12`).

## 7. ACL, guards and the lift

### 7.1 Proposed privileges (no grant is made here)

| Principal | Privilege |
|---|---|
| `gpm_api_rw` | **none** on the slot. Its present column `SELECT (job_id, attempt_id, hard_deadline_at)` stays as it is |
| `gpm_manager_rw` | `SELECT` (the R2 table-level `SELECT` on `execution_attempts` would cover new columns); `UPDATE` on the slot columns except `closed_xid` and `recovery_log` |
| new recovery group and login (names and holder `Q2`) | `CONNECT`, schema `USAGE`, and `EXECUTE` on one lift function; read access for evidence limited to the columns `reconcile_settlement` reads; no table `UPDATE`, `INSERT` or `DELETE`; not a member of any runtime group, and no runtime login is a member of it |
| owner | migrations only; not a routine recovery path |

A new database role is itself part of the L2 decision. It adds no product actor.

### 7.2 Guards (defence in depth)

1. **Slot guard**, `BEFORE UPDATE` on the slot's row: only the edges of section 4.1 for the caller's class (classified from `current_user` by role membership, as `fn_jobs_guard_update` does); `version` increases by exactly 1; identity fields are immutable while not `IDLE`; every non-slot column of `execution_attempts` is unchangeable; `closed_xid` is set by the guard; `recovery_log` can only grow, and only through the recovery path. The Manager gets no edge out of `UNRESOLVED`.
2. **Terminal-Job guard**, a deferred constraint check for a Manager `RUNNING` to terminal edge: at `COMMIT` the Job's slot is `IDLE`, `closed_as = 'COMMITTED'` and `closed_xid` is the current transaction. A writer that skips the ledger, including an older binary, cannot terminalize a Job.
3. The same check for a Manager `result_inbox` definitive rejection is a candidate (`Q10`).

Residual: the database cannot verify that a Manager's `ROLLED_BACK` or `NO_EFFECT` closure is truthful. The guards stop a missing step and any exit from `UNRESOLVED`, not a hostile Manager process.

### 7.3 Lifting a fence

Only the recovery role, only through the lift function, never from runtime code, a scheduled job or a startup hook.

The function takes `job_id`, the expected `operation_id` and `version`, a decision, and an evidence reference. In one transaction it locks Listing, Job, attempt, rechecks the identity, classifies the graph **itself** under those locks, applies the decision and appends the audit record.

| Decision | Allowed when | Effect |
|---|---|---|
| `RELEASE` | graph `G-RUNNING`, slot identity equal, and the evidence below | slot `IDLE`, `LIFT_RELEASED`; ordinary processing resumes through the locked ports |
| `CONFIRM_SETTLED` | graph `G-FINALIZED` or `G-FALLBACK`, complete and consistent with the identity | slot `IDLE`, `LIFT_SETTLED` |
| `KEEP` | always | no state change; the review is recorded |

`G-INVALID` allows only `KEEP`. The function never writes the Job, allocation, Inbox, signed result, contribution, aggregate or counter. Repairing a broken graph is a separate approved change.

**Evidence required for `RELEASE`** (F3: the graph alone is not enough): the exact identity (`operation_id`, `version`, `kind`, `job_id`, `attempt_id`, and `inbox_id`, `result_id`, `rejection_code` where present); confirmation that the owning process is stopped or has reported the operation finished; the slot still `OPEN` or `UNRESOLVED` under the Job lock, which the lost `T2` would have closed had it committed; for `FINALIZE` or `REJECT`, the category of a fresh verification and, if it differs from the lost call's, the recorded cause. Whether this set is sufficient is TV1's decision (`Q3`).

**Audit record** (one element appended to `recovery_log`): sequence number, decision, prior `state`, `version`, `operation_id`, `kind` and reason, graph class seen by the function, `session_user` and database time (both set by the function), an operator reference, an evidence reference and its SHA-256. No secret, payload or personal data beyond the operator reference. A copy into `audit_events` is wanted but waits on `D-04` and cannot be the only record.

Two-person control for `RELEASE` is not designed (`Q4`).

## 8. Lock order

No new global position. The slot is the attempt row (S2) or a row locked at the same level (S1), taken after Listing and Job and before `result_inbox`, contribution and aggregate.

| Transaction | Locks |
|---|---|
| `T1`, mark `UNRESOLVED`, `ROLLED_BACK` closure | Listing, Job, attempt |
| `T2` | Listing, Job, attempt, allocation, Inbox row, contribution, aggregate (as each port needs) |
| lift | Listing, Job, attempt |
| reconciliation, startup report | none (single-statement read) |

- No transaction holds a lock across HTTP, verification, sleep or a person's decision. Evidence is gathered first; the lift rechecks under locks.
- No Outbox or advisory lock is taken. No `SKIP LOCKED` on the slot.
- Each settlement now costs two committed transactions and two Listing locks. The effect on contention and on the deadline-step interval is unmeasured.

## 9. Retention

- The slot and its `recovery_log` live exactly as long as the Job-history graph and are purged with it (23 days after `terminal_at`, ADR-006). No new TTL and no new number.
- A `RUNNING` Job is never purged, so its fence cannot disappear.
- A **terminal** Job with a non-`IDLE` slot (possible for a `REJECT` on a terminal Job, or an anomaly) must not be purged silently. Proposal: guarded cleanup refuses it and raises an operational alert. This extends the retention rule beyond the approved OPEN-Dispute hold and `retention_exceptions` cannot carry it (`dispute_id` is required). It needs a decision (`Q11`).
- The OPEN-Dispute hold and audit TTL are unchanged.

## 10. Fail-closed startup

Settlement (`finalize_one`, `reject_candidate`, `deadline_fallback`, and any re-drive) stays disabled unless every check passes. Ingress and read paths are not governed by this gate.

1. Migration head is exactly the revision that adds the ledger.
2. Columns, constraints and guards exist as specified, and the guards are enabled.
3. Effective privileges of all runtime roles equal the approved matrix, including that no runtime role can execute the lift or is a member of the recovery role.
4. The native identity and `READ COMMITTED` checks of the unit of work pass.
5. The ledger is readable; the count of `OPEN` and `UNRESOLVED` slots is read and reported. A non-zero count does **not** disable settlement for other Jobs.
6. Required parameters are configured. A missing re-drive budget means **no re-drive**, never a default.
7. Gate B acceptance and the other activation gates are satisfied through reviewed configuration (F8). The ledger's presence alone activates nothing.

A failed or unreadable check is "disabled", with a secret-free alert. A failed slot read during operation is `DependencyUnavailable` and no write.

**Migration precondition:** no settlement port has run in production (F8), so existing attempts may start `IDLE`. The revision should refuse a database that cannot show this (`Q13`). Downgrade must refuse while any slot is not `IDLE` or any `recovery_log` is non-empty.

## 11. Test design (all `NOT_RUN`)

Disposable PostgreSQL 16 with `db_safety` markers, native logins, barriers and a trusted test clock, never `sleep`. RED first against the missing behaviour. IDs `GBL-*` are local to this design until TV1 accepts it; they extend, and do not replace, `P2B-DRT-44`, `-50`, `-53`, `-54`, `-55`, `-57`.

| ID | Case | Pass oracle |
|---|---|---|
| `GBL-01` | privileges and guards as each real login | API refused (`42501`) on the slot; Manager can do only the listed edges; every exit from `UNRESOLVED` refused; non-slot columns unchangeable; runtime roles cannot execute the lift |
| `GBL-02` | intent before effect | a barrier between `T1` and `T2` shows a durable `OPEN` slot and zero business change from a second session |
| `GBL-03` | closure atomic with effects, each kind | kill before and after `COMMIT` of `T2`: effects and `COMMITTED` are both present or both absent |
| `GBL-04` | unknown `COMMIT` of `T1` | both outcomes; `T2` never starts without a locked read that shows the intent |
| `GBL-05` | two openers | exactly one `OPEN`; the other gets `FenceHeld`; different kinds included |
| `GBL-06` | fallback against a fence | due Job with an `OPEN` and with an `UNRESOLVED` slot: no `SYSTEM_FAULT`, no release, counter unchanged |
| `GBL-07` | F4 across restart | lost `FINALIZE`, candidate then rejected, process killed before and after the mark: new process writes nothing, no `reject_candidate`, no fallback, also after repeated restarts and an advanced test clock |
| `GBL-08` | F3 | foreign `OPEN` slot on a graph that looks exactly like `G-RUNNING`: no re-drive, no closure |
| `GBL-09` | late backend | original `T2` held back, lift or re-drive wins: the late one changes nothing; reverse order gives one effect |
| `GBL-10` | budget absent | unknown `COMMIT` with `NotSettled` marks `UNRESOLVED`; no second settlement statement is sent |
| `GBL-11` | no time-based clearing | clock far past every deadline, restarts, cursor reset: slot unchanged |
| `GBL-12` | lift | wrong role, stale `version`, wrong identity, `G-INVALID` with `RELEASE`, `G-RUNNING` with `CONFIRM_SETTLED`: all refused with no change; a valid lift appends exactly one record and writes no business row |
| `GBL-13` | lift crash and replay | atomic; a replay with the old `version` is refused |
| `GBL-14` | skipping the ledger | Manager terminalizes a Job without closing a slot in the same transaction: `COMMIT` refused |
| `GBL-15` | `NO_EFFECT` paths | `NotYetDue`, `ContinueCandidateScan`, `PrecedingPending`, `AlreadyTerminalNoop`: slot closed, business rows byte-identical |
| `GBL-16` | liveness | fenced Jobs spread over pages never stop unrelated Jobs in either step |
| `GBL-17` | lock order | concurrent ingress, allocation on the same Listing, settlement and lift with barriers: no deadlock; statement log shows the order of section 8 |
| `GBL-18` | single snapshot | reconciliation against an uncommitted `T2` sees neither the closure nor the effects |
| `GBL-19` | fail-closed startup | each check of section 10 broken in turn: no settlement statement; ingress still works |
| `GBL-20` | retention and migration | purge removes slot and log with the Job; refusal for a non-`IDLE` terminal slot (if `Q11` accepted); upgrade preconditions and downgrade refusal |
| `GBL-21` | no leakage | logs, exceptions and records contain no bytes, SQL, DSN or secret |

## 12. Work after review (not authorized now)

1. Decisions on section 13, then the normative edits (`database-design.md`, `B-IF-07A`, role grant matrix, test matrix) with their own L2 reviews, or L3 first if S1 is chosen.
2. Migration with grants and guards; adapters and port outcome types (`FenceHeld`, `FenceLost`); recovery function and runbook.
3. TV1 orchestration, then activation gates. None of this follows from accepting this document.

## 13. Open questions for TV1

| # | Question | TV2 proposal |
|---|---|---|
| `Q1` | Physical form: columns on `execution_attempts` (S2, L2) or a 19th table (S1, L3 with an owner decision)? | S2 |
| `Q2` | Who is the authorized recovery owner, and is a dedicated database role and login acceptable? | name one person plus a deputy; dedicated role |
| `Q3` | Is a slot still `OPEN` under the Job lock, together with the stopped owner, acceptable evidence (a) for a manual `RELEASE`, and (b) for any **automatic** rule after restart? | (a) yes; (b) no, keep manual until separately decided |
| `Q4` | Does `RELEASE` need two people? | decide with `Q2` |
| `Q5` | May no-write outcomes commit the closure instead of rolling back? Common contract wording changes. | yes |
| `Q6` | Does every fault in `T2` (including a transient `DependencyUnavailable` before `COMMIT`, which proves no effect) go to `UNRESOLVED`? | no: a failure before `COMMIT` closes as `NO_EFFECT` once the owner confirms the rollback; invariant faults go to `UNRESOLVED` |
| `Q7` | How is a `COMMITTED` slot whose graph does not agree held, given the slot is `IDLE`? | allow the Manager the extra tightening edge `IDLE` to `UNRESOLVED` with reason `INVARIANT_BROKEN` |
| `Q8` | Foreign or own `OPEN` slot with a complete settled graph (only through a bypassing writer): runtime closes it, or recovery only? | recovery only |
| `Q9` | Lost `REJECT` with a changed verdict: may the owner close `NO_EFFECT` so Option A (row stays an ordinary candidate) continues, or must it be `UNRESOLVED`? Option A and F3 pull in different directions. | `UNRESOLVED`; needs an explicit amendment of Option A |
| `Q10` | Add the database check that a definitive rejection closes a slot in the same transaction? Do the housekeeping writes (`NOT_SELECTED`, `ALREADY_TERMINAL`) stay outside the ledger? | decide with `GA-6`; housekeeping stays outside but skips the row named by a non-`IDLE` slot |
| `Q11` | Terminal Job with a non-`IDLE` slot: hold its 23-day purge? May `REJECT` on a terminal Job open an intent at all? | hold and alert; confirm against ADR-006 |
| `Q12` | Is backup restore or failover recovery a Gate B acceptance item? | state it as a limitation; separate runbook |
| `Q13` | What proves the migration precondition "no settlement ever ran" on a given database? | no `signed_results`, contribution or terminal Manager edge for any attempt, else refuse |
| `Q14` | Does the ledger also hold the repeating `TrustedKeyError` row, or any fault with no lost `COMMIT`? | out of scope; `T1` is never opened when verification faults before it |
| `Q15` | The re-drive budget and the alert ages for `OPEN` and `UNRESOLVED` (`PENDING_PARAMS`): who sets them? | TV1 with TV5; none proposed |

## 14. Acceptance and rollback of this document

Accepting it means TV1 has answered `Q1` to `Q3` and `Q9`, and two independent human L2 reviews cover the design. It authorizes no migration, grant, code, activation or merge. Rollback is deleting this file; nothing depends on it.
