# TV2 Gate B: durable settlement intent and fence ledger (L2 design, v0.2)

> **Read with the [v0.3 MVP scope delta](TV2_GATE_B_FENCE_LEDGER_V03_DELTA.md).** Where the two differ, the delta wins.

**Owner:** TV2 (database and persistence). **Acceptance:** TV1.
**Status:** `PROPOSED`, revised for focused TV1 acceptance. Design only. No code, migration, grant, role, trigger, configuration or numeric value is authorized or added. Every test in section 14 is `NOT_RUN`. Gate B is **not** accepted; settlement runtime, `GA-6`, activation and deployment stay on hold.

**v0.2** applies `DEC-P2B-GATE-B-DESIGN-02` (PR #139 comment 7368216981; verdict `ARCHITECTURE_DIRECTION_ACCEPTED / DESIGN_CHANGES_REQUIRED / DOCS_REMEDIATION_AUTHORIZED / CODE_AND_ACTIVATION_HOLD`): decisions `Q1..Q15` and findings `GB-R01..GB-R06`. Traceability is in section 17.

## 1. Basis and pins

| Source | Use |
|---|---|
| `DEC-P2B-GATE-B-DIRECTION-01` (PR #137 comment 7367756959) | `GB-1..GB-5`; asked for this design |
| `DEC-P2B-GATE-B-DESIGN-02` (PR #139 comment 7368216981) | decisions and required remediation |
| `DEC-PHASE2-REVIEW-POLICY-02` (PR #60 comment 7353883035) | review policy cited by TV1: no new routine human L2 wait for these decisions; external requirements and branch protection remain |
| `P2B_UOW_INTERFACES.md` common contract, `B-IF-05`, `B-IF-07`, `B-IF-07A` | ports, identity fence, graph classes, `reconcile_settlement` |
| `database-design.md` sections 2, 9, 11; ADR-005, ADR-006 | catalog, retention, lock order |

| Pin | Value |
|---|---|
| Base `main` | `6077fbac86e19caf81095d05e5923b28aad0e454`, tree `581e59567afe0c4fa90ca24e7a98a84fc74048c7` (contains #123, the managed cleanup report) |
| Integration into this branch | ordinary merge `2a97a1ba6d42e2ff46a174a23454ecd19f0ad7f6` of that `main` into `047f32d5931afbf7197e0420c1c58c8ee74a08da` |
| Compared, not merged (all Draft) | #127 `e6e998b2`, #128 `276a2fd1`, #135 `251e985a`, #136 `d57e339c`, #137 `a1a55555` |

The checked-in `B-IF-07A` text is still `PROPOSED_FOR_ACK`. The normative changes this design needs are listed in section 15 and are **not** applied to those documents here.

### 1.1 Fixed rules

| # | Rule |
|---|---|
| F1 | The operation identity is durable **before** the settlement mutation starts. |
| F2 | An unresolved fence survives a restart. A coherent graph is reconciled before anything else happens to it. |
| F3 | `G-RUNNING` alone never proves that an unknown `COMMIT` rolled back. |
| F4 | A lost `FINALIZE` whose candidate is now rejected on a `G-RUNNING` Job stays `SettlementUnknown`; the fence blocks fallback and re-drive across restarts. |
| F5 | No restart, timeout, lease, retry budget or cursor reset clears a fence. |
| F6 | A fence is lifted only by authorized recovery with documented exact-identity evidence, two-person control and a durable audit record. |
| F7 | All budgets are `PENDING_PARAMS`. Until TV1 accepts them there is **no automatic re-drive**. |
| F8 | No production caller invokes the fallback before Gate B is accepted. |

## 2. Goal and scope

A process that loses the answer to a settlement `COMMIT`, or dies around it, must not let any later process settle the same Job a second, contradictory way.

**In scope:** `finalize_one`, `reject_candidate`, `deadline_fallback`, their `reconcile_settlement`, the fence's effect on housekeeping and retention, and authorized recovery.

**Out of scope:** `TX-ALLOCATE` and `reconcile_allocation`, Outbox claim/ACK, `B-IF-06R`, ingress behaviour, discovery paging, the Manager cycle (TV1), repair of a `G-INVALID` graph, the global quarantine of unbound settled rows (`IF-4`), `GA-6`. A verifier fault before `T1` opens no record (`Q14`); a repeating `TrustedKeyError` gets no ledger of its own.

## 3. Storage (`Q1`: S2)

One slot on `execution_attempts`. `uq_execution_attempts_job_id` keeps one attempt, therefore one slot, per Job. The catalog stays at **18 tables**; there is no ledger table and no approval table. This is a selection for normative design, **not** migration approval. Rejected: a 19th table, `audit_events` (own 23-day TTL, no Manager grant), any store outside PostgreSQL.

The fence is **Job-level**: while the slot is not `IDLE`, no settlement or housekeeping write happens on that Job.

### 3.1 Columns (proposed DDL shape, not a migration)

| Column (`settlement_` prefix omitted) | Type | Meaning |
|---|---|---|
| `state` | `varchar(10)` not null default `IDLE` | `IDLE`, `OPEN`, `UNRESOLVED` |
| `version` | `bigint` not null default `0` | fencing token of the slot; exactly `+1` on every change of any column in this table except `recovery_log` |
| `operation_id` | `uuid` | chosen by the caller before `T1` |
| `kind` | `varchar(8)` | `FINALIZE`, `REJECT`, `FALLBACK` |
| `inbox_id`, `result_id` | `uuid` | required for `FINALIZE` and `REJECT`; null for `FALLBACK` |
| `rejection_code` | `varchar(48)` | `REJECT` only; one of the four definitive codes |
| `opened_at` | `timestamptz(6)` | `clock_timestamp()` after the locks |
| `owner_instance` | `uuid` | random id of the opening process; diagnostic, never a lease |
| `unresolved_reason`, `unresolved_at` | `varchar(32)`, `timestamptz(6)` | section 5.3 |
| `reported_operation_id` | `uuid` | an obsolete identity that caused a quarantine (section 5.3); claims nothing about it |
| `sqlstate` | `char(5)` | of a lost or failed `COMMIT`, when PostgreSQL gave one |
| `closed_as` | `varchar(16)` | `COMMITTED`, `NO_EFFECT`, `ROLLED_BACK`, `LIFT_RELEASED`, `LIFT_SETTLED` |
| `closed_xid` | `xid8` | closing transaction, assigned by the guard only |
| `recovery_log` | `jsonb` array not null default `[]` | append-only recovery records, section 11 |

CHECK candidates: `IDLE` has no `unresolved_*`; `OPEN` has `operation_id`, `kind`, `opened_at`, no `closed_as`; `UNRESOLVED` has `operation_id`, `kind`, reason and time, and keeps `closed_as` only when it was tightened from `IDLE`; identity column presence follows `kind`; `jsonb_typeof(recovery_log) = 'array'`.

Never stored: envelope bytes, signatures, payloads, keys, tokens, oracle data, driver or SQL text, free-form text.

**The slot is not history.** It holds the current or the **last** operation only. A new `T1` overwrites the last closure.

## 4. Identity rules (`GB-R01`)

The **immutable expectation** of an operation is `(operation_id, job_id, attempt_id, kind, inbox_id, result_id, rejection_code)`.

| `T1` finds under the locks | Answer | Write |
|---|---|---|
| `OPEN`, same `operation_id`, identical expectation, opened by this process | `AlreadyOpen(version)`; resume | none: no version bump, no field update |
| any non-`IDLE`, same `operation_id`, any differing field | `OperationIdReused`; programming fault, escalate | none |
| any non-`IDLE`, other `operation_id`, or a foreign owner | `FenceHeld(state)` | none. An `OPEN` slot is never overwritten, not even with the same id |
| `IDLE`, same `operation_id` | `AlreadyClosed(closed_as)`; never reopened | none |
| `IDLE`, same `operation_id`, differing expectation | `OperationIdReused` | none |
| `IDLE`, other or no `operation_id` | compatibility validation (section 5.2), then open | `T1` |

An identity is never reused. After a `T1` outcome:

| `T1` outcome | Meaning | Next |
|---|---|---|
| committed | intent durable | `T2` |
| definite rollback (`CommitRolledBack`) | `T1` had no effect | end; a later discovery starts with a new id |
| unknown `COMMIT`, locked read shows the slot `OPEN` with the identical expectation | durable | `T2` |
| unknown `COMMIT`, locked read does not show it | **current absence only**, not proof that it never ran | abandon the id; never send `T2` under it. No `T2` was sent, so no settlement effect exists for it; later work starts as a new operation with a new id |

For an operation whose `T2` **was** sent: if its `operation_id` is no longer in the slot, its outcome is `UNKNOWN_OBSOLETE`. Success or failure is not inferred from the graph, nothing is re-driven, and the Job is quarantined (section 5.3).

Late `T2`, late mark and late lift all compare `(operation_id, version, state)` **before their first write**; a stale one writes nothing.

## 5. Protocol

### 5.1 State machine

| From | To | Who | Condition |
|---|---|---|---|
| `IDLE` | `OPEN` | Manager | `T1` |
| `OPEN` | `IDLE` `COMMITTED` | owner | in `T2`, with exactly one matching effect set (section 9) |
| `OPEN` | `IDLE` `NO_EFFECT` | owner | closure-only `COMMIT` of a business decision with no write |
| `OPEN` | `IDLE` `ROLLED_BACK` | owner | positive proof only (section 5.4) |
| `OPEN` | `UNRESOLVED` | Manager | section 5.3 |
| `IDLE` | `UNRESOLVED` | Manager | tightening only: contradiction with the exact last identity and version (`Q7`), or quarantine of an obsolete identity |
| `OPEN`, `UNRESOLVED` | `IDLE` `LIFT_*` | recovery functions only | section 11 |

The Manager has **no** edge out of `UNRESOLVED`. No edge is driven by time.

### 5.2 Transactions

Each is one `PostgresUnitOfWork` call as the native login, `READ COMMITTED`, with `lock_timeout` and `statement_timeout` (`PENDING_PARAMS`), locking **Listing, Job, attempt** first.

**`T1`, open.** Preceded by unlocked hint reads, so no intent is opened for work plainly not due.

1. Locate; lock Listing, Job, attempt.
2. Apply section 4.
3. A terminal Job opens **no** intent of any kind, `REJECT` included (`Q11`): validate the terminal graph and answer `AlreadyTerminalNoop`, or raise the invariant fault.
4. **Compatibility validation** before overwriting a closure. The Job is `RUNNING` and its current graph is coherent, and the last closure does not contradict it: `COMMITTED` `FINALIZE` or `FALLBACK`, or `LIFT_SETTLED` of those kinds, with a `RUNNING` Job is a contradiction; `COMMITTED` or `LIFT_SETTLED` `REJECT` requires **that exact row** still `REJECTED` with that code. Nothing else is compared: a historic graph class is not equated with the current one. A contradiction tightens `IDLE` to `UNRESOLVED` and opens nothing.
5. For `FINALIZE`/`REJECT` the Inbox row exists, is `PENDING` and matches the attempt and `result_id`; otherwise abandon with the existing port outcome.
6. Write the identity, `OPEN`, `version + 1`; clear the previous closure. `COMMIT`.

**`T2`, settle.** One intended operation per transaction.

1. Locate; lock Listing, Job, attempt.
2. Require `OPEN`, the identical expectation and the expected `version`. Otherwise abandon with `FenceLost`.
3. The existing port rechecks and writes (allocation, `result_inbox`, `signed_results`, contribution, aggregate, counter, Job).
4. Last statement: compare-and-set closure `COMMITTED`, `version + 1`. Zero rows aborts the transaction.
5. A business decision with no write (`NotYetDue`, `ContinueCandidateScan`, `AlreadyTerminalNoop`, `PrecedingPending`, `AlreadyDecidedNoop`) skips 3 and commits the closure alone as `NO_EFFECT` (`Q5`, a new contract). Business rows are byte-identical. The port returns a typed `NoEffectClosed(business_outcome)`. A ledger change **was** committed, so this is never reported as a rollback.

**Unknown `COMMIT` of a closure-only transaction** raises `CommitOutcomeUnknown(ClosureExpectation)`. The slot is read under the locks: `IDLE` `NO_EFFECT` for the id means closed; `OPEN` means still uncertain and is tightened to `UNRESOLVED`.

No cryptographic verification, network I/O or wait on a person happens while any of these locks is held.

### 5.3 Becoming `UNRESOLVED`

| `unresolved_reason` | Trigger |
|---|---|
| `COMMIT_UNKNOWN` | unknown `COMMIT` of `T2` or of a closure (always, while no re-drive is accepted) |
| `CANDIDATE_VERDICT_CHANGED` | lost `FINALIZE`, fresh verification now rejects (F4) |
| `REJECT_VERDICT_CHANGED` | lost `REJECT`, fresh verification differs (`Q9`) |
| `ROLLBACK_UNPROVEN` | a fault, timeout, cancellation or `DependencyUnavailable` with no positive proof (`Q6`) |
| `INVARIANT_BROKEN` | binding, evidence or graph contradiction; `OPEN` with a settled graph (`Q8`) |
| `RECONCILE_UNKNOWN` | `reconcile_settlement` answers `SettlementUnknown` |
| `CLOSURE_CONTRADICTION` | `IDLE` last closure contradicts a coherent graph under locks (`Q7`) |
| `OBSOLETE_IDENTITY` | quarantine: an owner holds an unresolved `operation_id` that the slot no longer carries |
| `ROLLBACK_BUDGET` | only after a re-drive budget is accepted |

Marking is a compare-and-set on `(operation_id, version, state)`. If it matches nothing because the lost `T2` committed, the slot already says so. If marking itself fails or its `COMMIT` is lost, an `OPEN` slot blocks exactly the same way: **safety never depends on a mark succeeding.**

**Quarantine path.** For `OBSOLETE_IDENTITY` on an `IDLE` slot, under the locks: set `UNRESOLVED`, keep the last identity columns untouched, set `reported_operation_id`, `version + 1`, no business write. On a non-`IDLE` slot the Job is already fenced and nothing is written. If the quarantine write cannot be made durable, the owner keeps the Job in its in-memory unresolved set, alerts and escalates; that residual is not durable and is listed in section 18.

### 5.4 Positive proof of rollback (`Q6`)

The owner may close `ROLLED_BACK` only with a matching slot and `version`, and only when:

- the unit of work returned `CommitRolledBack` for `T2` (`is_definite_commit_rollback`), or
- the unit of work returned `Abandoned` (body asked for rollback and rollback and close succeeded) before any `COMMIT` was sent.

`DependencyUnavailable`, timeout, cancellation, any exception leaving the body and any cleanup value prove nothing: the slot stays `OPEN` or is tightened. The original typed outcome and `sqlstate` are preserved and returned unchanged. If the `ROLLED_BACK` closure is itself unknown or lost, the slot rules of section 5.2 apply.

A fault after `T1` is never turned into a Worker or system fault (`Q14`).

### 5.5 Reconciliation

`reconcile_settlement` stays read-only and reads the slot **in the same single statement** as the graph. The slot only narrows what a caller may do. Only the **owning** process acts; every other process reads for alerting only.

| Slot for the expected `operation_id` | Kind and graph | Action |
|---|---|---|
| `IDLE` `COMMITTED` | effect predicates of that operation hold | settled |
| `IDLE` `COMMITTED` | they do not hold | tighten `CLOSURE_CONTRADICTION` |
| `IDLE` `NO_EFFECT` or `ROLLED_BACK` | any coherent | closed with no effect of its own; no re-drive |
| `IDLE` `LIFT_*` | any | closed by recovery; nothing |
| `OPEN` | `FINALIZE`, `G-RUNNING`, `E-PEND` | not proof of rollback (F3). No accepted budget: tighten `COMMIT_UNKNOWN`. A fresh rejection: tighten `CANDIDATE_VERDICT_CHANGED`, treated as `SettlementUnknown`; no `reject_candidate`, no fallback |
| `OPEN` | `REJECT`, row `PENDING` | same; a changed verdict tightens `REJECT_VERDICT_CHANGED`. `B-IF-07A` Option A is amended: no closure to `NO_EFFECT`, no stale rejection, no new intent (`Q9`) |
| `OPEN` | `FALLBACK`, `G-RUNNING` | tighten `COMMIT_UNKNOWN` |
| `OPEN` | any settled graph or settled target row | contradiction; tighten `INVARIANT_BROKEN` (`Q8`) |
| `OPEN` | `SettlementUnknown` | tighten `RECONCILE_UNKNOWN` |
| `UNRESOLVED` | any | nothing; skip until recovery |
| another `operation_id` | any | `UNKNOWN_OBSOLETE`; quarantine |
| read fault | any | `DependencyUnavailable`; never `NotSettled` |

`REJECT` is reconciled by its **non-terminal effect**: the exact row `REJECTED` with the exact code, whatever valid class the Job is in. `FINALIZE` and `FALLBACK` are reconciled by their terminal effect sets.

A future accepted re-drive budget would re-drive `T2` with the same identity and `version`, owner only, same verdict only. Nothing here enables it.

## 6. Restart, ownership, liveness

- TV2 owns schema, adapters, guards, tests. TV1 owns the Manager cycle, is the **accountable recovery authority** (`Q2`) and owns parameter decisions with TV2/TV5 evidence (`Q15`). TV3 owns the verifier, TV5 the verdict policy.
- A process drives only intents it created in its own memory. After a restart every non-`IDLE` slot is **foreign**: no automatic release, no re-drive, no closure, whatever the graph looks like. This covers a crash between "fresh verifier rejected" and the mark.
- No lease. `opened_at` and `owner_instance` raise alerts only.
- Startup writes nothing to any slot.
- Discovery reads stay hints. `FenceHeld` counts as examined-and-deferred (`P2B-DRT-53`): the cursor advances and unrelated Jobs progress. The durable slot is the authority; an in-memory set is a cache.
- Ingress keeps storing receipts for a fenced Job. API cancel concerns `QUEUED` Jobs. Outbox behaviour is unchanged (`IF-5`).
- **Cost:** any crash or uncertainty between a durable `T1` and its closure leaves the Job `RUNNING` and its GPUs reserved until recovery, including cases where nothing was written.

## 7. Crash windows

| # | Failure point | Durable state | After restart |
|---|---|---|---|
| W0 | before `T1` `COMMIT` | `IDLE`, no effect | ordinary |
| W1 | `T1` `COMMIT` unknown | `IDLE` or `OPEN` | `OPEN`: foreign, held |
| W2 | after `T1`, before `T2` | `OPEN` | held |
| W3 | inside `T2` before `COMMIT` | `OPEN`; the Job lock is held until the backend ends | held |
| W4 | `T2` `COMMIT` unknown, owner alive | both effects and closure, or neither | section 5.5 |
| W5 | same, owner dies | same | `IDLE`: done. `OPEN`: held |
| W6 | verdict changed, before the mark | `OPEN` | held (F4) |
| W7 | during or after a mark | `OPEN` or `UNRESOLVED` | held either way |
| W8 | definite rollback, before the `ROLLED_BACK` closure | `OPEN` | held; the proof died with the process |
| W9 | closure-only `COMMIT` unknown | `OPEN` or `IDLE` `NO_EFFECT` | `OPEN`: held |
| W10 | during approval or lift | unchanged, or appended / lifted with its record | repeat from fresh evidence |
| W11 | late backend after a lift or a new intent | `version` advanced | compare-and-set matches nothing |
| W12 | committed closure overwritten before a lost answer is reconciled | other identity in the slot | `UNKNOWN_OBSOLETE`, quarantine |

### 7.1 Backup restore and failover (`Q12`)

A protocol stored in the same database cannot protect against **lost committed transactions**; no such protection is claimed. After a restore, point-in-time recovery or failover, settlement stays disabled until a separate runbook completes:

1. Record the recovery event and keep settlement, housekeeping and cleanup stopped.
2. Recovery attests database lineage and integrity: what point was restored, which committed window may be missing, who checked it.
3. Run the native graph preflight (section 13) over every attempt and reconcile every non-`IDLE` slot and every Job whose effects fall in the doubtful window.
4. Enable only through reviewed configuration bound to that attestation. No attestation means disabled.

How the Manager recognises that an attestation matches the running database lineage is not yet designed; until it is, step 4 is an operator control only.

## 8. Lock order

No new global position. The slot is the attempt row, after Listing and Job, before allocation's dependants.

| Transaction | Locks, in order |
|---|---|
| `T1`, mark, closure, quarantine | Listing, Job, attempt |
| `T2` | Listing, Job, attempt, allocation, Inbox row, contribution, aggregate |
| housekeeping | Listing, Job, attempt, allocation, Inbox rows |
| approve, lift, `KEEP` | Listing, Job, attempt; allocation and Inbox rows when the matrix rechecks them |
| guarded purge | Listing, Job, attempt, then dependency order of `database-design.md` section 11 |
| reconciliation, startup report | none (single statement) |

Ingress already takes Listing and Job before the Inbox, so a lift holding both serializes against ingress, housekeeping, settlement and allocation on that Listing. Taking the attempt lock **in the allocation, attempt order of the existing ports** must be fixed once for all writers; this design puts the attempt before the allocation, and #128's `_lock_job` must lock the attempt row at that point. No `SKIP LOCKED` on a slot. No advisory or Outbox lock. No lock across verification, external I/O or human approval.

## 9. Database guards (`GB-R02`, `Q10`)

All guards use a fixed trusted `search_path`, schema-qualified names and no dynamic SQL, and classify the caller from `current_user` role membership as `fn_jobs_guard_update` does.

**Slot guard** (`BEFORE UPDATE` on `execution_attempts`): only the edges of section 5.1 for the caller class; `version` `+1` exactly; identity columns immutable while non-`IDLE`; every non-settlement column unchangeable; `closed_xid` assigned by the guard; the Manager cannot change `recovery_log`; the recovery path may only append (old array is an unchanged prefix).

**Effect to closure** (deferred, checked at `COMMIT`). Each effect row requires the Job's slot to be `IDLE`, `closed_as = COMMITTED`, `closed_xid` = current transaction, with the **exact** binding:

| Effect | Required slot binding |
|---|---|
| Job `RUNNING` to `COMPLETED`, or `FAILED` other than `SYSTEM_FAULT` | `FINALIZE`; same Job and attempt; the `ACCEPTED` row is `inbox_id`; `signed_results.result_id = result_id` |
| Job `RUNNING` to `FAILED/SYSTEM_FAULT` | `FALLBACK`; same Job and attempt |
| Inbox row to `ACCEPTED` | `FINALIZE`; `NEW.id = inbox_id`, `NEW.result_id = result_id`, bound Job and attempt equal |
| Inbox row to `REJECTED` with a definitive code | `REJECT`; `NEW.id = inbox_id`, `NEW.result_id = result_id`, `NEW.rejection_code = rejection_code` |
| `signed_results` insert; contribution insert | `FINALIZE` of that Job, matching identities |
| allocation to `RELEASED` | `FINALIZE` or `FALLBACK` of that Job |
| Inbox row to `NOT_SELECTED` / `ALREADY_TERMINAL` | not an operation: slot `IDLE`, Job terminal with a consistent graph, slot **not** closed by the current transaction |

**Closure to effect** (deferred). A closure `COMMITTED` requires, **written by the same transaction**: `FINALIZE` the Job terminal edge, that row `ACCEPTED`, that signed result, the release; `FALLBACK` the `SYSTEM_FAULT` edge and the release, and no result effect; `REJECT` that row rejected with that code. A standalone forged `COMMITTED` closure fails. A closure `NO_EFFECT` or `ROLLED_BACK` requires that the transaction wrote **no** effect row of that Job.

Because a settled Inbox row accepts only one change and a binding names one row, a second effect under the same `closed_xid` cannot satisfy the predicates. "Written by the same transaction" needs a proven mechanism (candidate: the row's `xmin` against the current transaction id, valid only without subtransactions, which the unit of work's statement boundary refuses); it is a native test obligation, not an assumption.

A guard that reads a slot takes the attempt row lock. Conforming writers hold it already; a non-conforming writer is refused or deadlocks and aborts.

**Old binaries and direct runtime DML** that settle without a slot, or housekeep a fenced Job, are refused at `COMMIT` by the same predicates. Mixed-version writers are nevertheless excluded operationally (section 13).

**Trusted-code residual, explicit:** the database cannot prove that a verdict is true, that a `ROLLED_BACK` or `NO_EFFECT` closure follows a truthful decision, that the Listing counter or reputation aggregate delta belongs to this operation (they have no per-operation identity), or anything against an owner, superuser or a disabled trigger.

`GA-6` still blocks any durable rejection; the `REJECT` predicates exist so that opening it does not reopen Gate B.

## 10. Privileges

| Principal | Privilege (proposed; nothing granted here) |
|---|---|
| `gpm_api_rw` and `PUBLIC` | none on settlement columns or recovery functions; the API column `SELECT (job_id, attempt_id, hard_deadline_at)` is unchanged |
| `gpm_manager_rw` | `SELECT` (the R2 table-level `SELECT` already covers new columns, `recovery_log` included); `UPDATE` on the settlement columns except `closed_xid` and `recovery_log`. This is the first Manager `UPDATE` on this table |
| function owner (dedicated `NOLOGIN`, no members) | owns the recovery functions; column `SELECT` needed for the graph checks; `UPDATE` on the settlement columns; the one-column `UPDATE` PostgreSQL requires for `FOR UPDATE` on Listing and Job. No business write in any function body. Not the table owner |
| recovery executor group (`NOLOGIN`) with personal logins | `CONNECT`, schema `USAGE`, `EXECUTE` on `keep` and `lift`; evidence reads limited to the reconciliation columns |
| recovery approver group (`NOLOGIN`) with personal logins | `CONNECT`, schema `USAGE`, `EXECUTE` on `approve` and `revoke`; the same evidence reads |

No recovery role is a member of a runtime role or the reverse; no login is in both recovery groups; no direct table `INSERT`, `UPDATE` or `DELETE`; recovery credentials are never available to API, Manager or Simulator processes; the owner credential is not an operator tool. Final role names are decided with the migration. These are database roles, not product actors.

Final raw-evidence access of the function owner (an envelope hash recheck needs `SELECT(original_envelope_raw)`) is a widening of raw access and needs its own explicit acceptance (section 18).

## 11. Authorized recovery (`Q2`, `Q3`, `Q4`, `GB-R03`, `GB-R04`)

**Lift is disabled** until the mechanism below is specified in normative documents, implemented and accepted, and TV1 has appointed a named independent deputy or approver. This document invents no identity.

### 11.1 Functions

`SECURITY DEFINER`, owned by the `NOLOGIN` function owner, `SET search_path` fixed to `pg_catalog`, every object schema-qualified, no dynamic SQL, `EXECUTE` revoked from `PUBLIC` and granted only as in section 10. Inside them `current_user` is the function owner and **`session_user` is the authenticated actor**; each function checks the actor's current group membership, and the slot guard accepts recovery edges only when `current_user` is the function owner.

| Function | Who | Effect |
|---|---|---|
| `approve` | approver | appends an approval bound to `operation_id`, slot `version`, decision, evidence digest |
| `revoke` | approver | appends a revocation of an unused approval |
| `lift` | executor | with a valid approval: applies `RELEASE` or `CONFIRM_SETTLED` and appends the record |
| `keep` | executor | appends a review record; slot state and `version` unchanged |

**Two-person control.** `RELEASE` and `CONFIRM_SETTLED` (every decision that lets processing resume) require an approval by a different authenticated login. A caller-supplied name is never an actor: both actors are `session_user` values written by the functions. `lift` refuses an approval that is revoked, already consumed, made by itself, made by a login no longer in the approver group, or bound to another operation, `version`, decision or digest. A successful lift bumps `version`, so the approval cannot be replayed. Revoking a person: remove membership or `LOGIN`; unused approvals of that login become invalid by the membership check. One person holding two logins cannot be detected by the database and is an administrative control.

### 11.2 Records

Each `recovery_log` element: `seq`, `request_id` (uuid), action (`APPROVE`, `REVOKE`, `KEEP`, `RELEASE`, `CONFIRM_SETTLED`), `operation_id`, `version`, prior state and reason, graph classification computed by the function, `session_user`, database time, `operator_ref`, `evidence_ref`, `evidence_sha256` (32 bytes), for a changed verdict a cause code, and for a lift the consumed approval `seq`.

- References are structured identifiers with a restricted character set and a maximum length (`PENDING_PARAMS`). No free text, secret, payload or personal data beyond the references.
- The database checks digest format and equality between approval and lift. It **cannot** verify the evidence behind the digest.
- Append-only, enforced by the guard.
- Replay: the same `request_id` with identical content returns the earlier record and appends nothing; with different content it is refused.
- Bounds: maximum entries and bytes are `PENDING_PARAMS`. An append that would exceed them is **refused**, so nothing is lifted; no record is truncated, rotated or dropped. Continuing needs a reviewed evidence export and a separately approved procedure that keeps the records. Until bounds are accepted, lift stays disabled.
- A copy in `audit_events` is wanted but waits on `D-04` and can never be the only record.

### 11.3 Evidence required before any lift (`Q3`)

All of: exact identity; the slot as currently locked; evidence that the original owner has ceased or is quiescent, including its database backends; the `T2` closure and effect invariant (guards enabled, this operation's effects absent for `RELEASE` or exactly present for `CONFIRM_SETTLED`); a fresh coherent graph; evidence integrity of the targeted row (envelope hash and binding); for `FINALIZE` and `REJECT` a fresh verifier assessment with provenance (verifier and key version, inputs, limits) and, if the verdict changed, an explained reason; plus evidence specific to the `unresolved_reason`. **`OPEN` plus a stopped owner is not enough.** A changed verdict is not proof of rollback. If anything is uncertain: `KEEP`.

The function revalidates identities and graph under the global locks. Evidence gathered earlier is an input, not a result. No generic graph label is sufficient.

### 11.4 Lift matrix

"Absent" means: for `FINALIZE`, Job `RUNNING`, allocation `ACTIVE`, no signed result or contribution, no `ACCEPTED` row, target row `PENDING`; for `REJECT`, target row `PENDING`; for `FALLBACK`, Job `RUNNING`, allocation `ACTIVE`, no result effect.

| Slot situation | Graph under locks | Allowed | Extra evidence |
|---|---|---|---|
| any kind, effects absent, `COMMIT_UNKNOWN` or `ROLLBACK_UNPROVEN` or `RECONCILE_UNKNOWN`, or `OPEN` | coherent, identity equal | `RELEASE` | proof the lost backend ended |
| `CANDIDATE_VERDICT_CHANGED`, `REJECT_VERDICT_CHANGED` | effects absent | `RELEASE` only with an explained verdict change; otherwise `KEEP` | both assessments and the cause |
| `INVARIANT_BROKEN` from `OPEN` plus settled graph | exactly this operation's effect set, consistent | `CONFIRM_SETTLED` | how a writer bypassed the closure; without it `KEEP` |
| `REJECT`, target row `REJECTED` with the exact code | any valid class | `CONFIRM_SETTLED` | fresh assessment agrees |
| `FINALIZE`, another winner, or target row rejected | any | `KEEP` | repair decision |
| `FALLBACK` slot, graph finalized | any | `KEEP` | repair decision |
| `CLOSURE_CONTRADICTION`, `OBSOLETE_IDENTITY` | coherent; the quarantined or contradicted identity is explained | `RELEASE` if `RUNNING` and coherent; `CONFIRM_SETTLED` if terminal and consistent | no historic success or failure is claimed for an overwritten id; without an explanation `KEEP` |
| any | `G-INVALID`, unbound or NULL `result_id` rows (`E-BAD`) | `KEEP` | separate repair decision |

No function writes the Job, allocation, Inbox, signed result, contribution, aggregate or counter. After `RELEASE`, ordinary processing re-verifies through the locked ports with a new operation.

### 11.5 Recovery runbook outline

1. Alert names the Job, `operation_id`, `version`, reason.
2. Executor establishes owner cessation and collects section 11.3 evidence; stores it outside the database; computes the digest.
3. Approver reviews the evidence itself and calls `approve`.
4. Executor calls `lift`; a stale `version` or changed graph refuses it and the process restarts.
5. Verify one ordinary cycle on the Job; record the outcome.
6. Uncertain at any step: `keep`, escalate to TV1.

## 12. Retention, housekeeping, lifecycle

- Slot and `recovery_log` live with the Job-history graph and follow ADR-006. A `RUNNING` Job is never purged.
- **Housekeeping stays outside the ledger** and runs only on a consistent terminal graph with an `IDLE` slot, checked under the attempt lock. For a non-`IDLE` slot the **whole Job** is deferred; winner and codes are preserved. #128 `settle_terminal_pending` needs this check and a typed deferred outcome.
- No new `REJECT` intent on a terminal Job; its pending rows are settled by bounded housekeeping when unfenced.
- **Purge hold (`Q11`, ADR-006 amendment required):** a terminal Job with a non-`IDLE` slot is not purged: the whole evidence graph and its records are kept, an alert is raised, nothing expires silently, and only a controlled lift releases the hold. The 23-day rule and the OPEN-Dispute hold are otherwise unchanged. `retention_exceptions` cannot carry this hold (`dispute_id` is required). The guarded cleanup and `fn_jobs_guard_delete` must check the slot under the lock order of section 8, so a purge and a late tightening cannot cross.

## 13. Migration, readiness, startup, compatibility (`Q13`, `GB-R05`)

### 13.1 Migration precondition and downgrade

The revision proceeds only with **all** of: authoritative deployment and activation history showing settlement was never enabled on this database; quiescence of settlement writers; the exact expected head, grants and guards; a native graph preflight. Empty signed-result, contribution or terminal-edge sets are **not** proof, especially after retention has purged. If the precondition cannot be proven, the revision **refuses**.

Downgrade needs explicit offline quiescence and separate approval, and refuses while any slot is non-`IDLE` or any `recovery_log` is non-empty. It never erases unresolved state or required evidence; an export does not authorize deletion.

### 13.2 Readiness (`P2B-MIG-05`, #135 and #127)

- The ledger revision comes **after** the accepted head. #135 adds `0008_manager_revision_read` and #127 pins it; neither is on `main`.
- #127 pins `PHASE2_ROLLOUT_REVISION`, a guard list with body fingerprints, and rejects any other trigger on the guarded tables. The new revision must update the pins and add: the slot guard, every deferred guard, and the changed `fn_jobs_guard_delete` fingerprint.
- The probe's trigger shape requires plain, non-constraint, non-deferrable triggers. Deferred guards need their own expected shape; otherwise the probe reports them as defects.
- The privilege self-check evaluates the four runtime roles, and its explicit-ACL check covers `PUBLIC`, the logins and grant options. It does not evaluate new recovery groups, the function owner or function `EXECUTE`. The revision and the probe need native effective-privilege checks for Manager, API, `PUBLIC`, executor, approver and owner, including memberships and `session_replication_role`.

### 13.3 Fail-closed startup

Settlement, housekeeping and any recovery enablement stay off unless all pass: exact head; columns, constraints, guards enabled with expected shape and body; effective privileges exact; native identity and `READ COMMITTED`; the slot is readable and non-`IDLE` counts are reported (a non-zero count does not block other Jobs); required parameters configured (no default; no accepted budget means no re-drive); any restore or failover attestation (section 7.1); no old settlement writer connected, established by the deployment procedure; Gate B and activation gates through reviewed configuration. A failed slot read during operation is `DependencyUnavailable` and no write. Ingress and read paths are not governed by this gate.

### 13.4 Managed unit-of-work reports (#123)

Every managed `T1`, `T2`, mark, closure, quarantine, housekeeping and reconciliation call takes its own one-shot `report` sink of `PostgresUnitOfWork.write` / `read`; a recovery tool does the same where it is managed. The report states **database ownership only**. It never changes a slot, and no ledger result releases an `UNRESOLVED` ownership report: a closed slot can coexist with a held reservation, and an `IDLE` report disposition says nothing about settlement.

### 13.5 Compatibility with the open slices

| PR | Change needed |
|---|---|
| #128 `finalize_one` | take an operation; lock the attempt row; CAS check and closure; no-write outcomes commit `NoEffectClosed` instead of abandoning; `BINDING_MISMATCH` after a valid `T1` tightens (`Q6`) |
| #128 `settle_terminal_pending` | require an `IDLE` slot for the Job; typed deferred outcome; its `HousekeepingExpectation` stays a non-ledger expectation |
| #128 / #137 `finalization_contract.py` | additive types: operation identity on settlement expectations, `FenceHeld`, `FenceLost`, `AlreadyOpen`, `AlreadyClosed`, `OperationIdReused`, `NoEffectClosed`, `ClosureExpectation`, `UnknownObsolete`; `reconcile_settlement` must handle or refuse housekeeping expectations |
| #137 `deadline_fallback` | same protocol as `finalize_one`; snapshot adds slot columns; the isolated adapter stays unwired |
| #136 discovery | no change; rows of a fenced terminal Job may be listed and are deferred by housekeeping |
| #135, #127 | section 13.2 |

## 14. Test design (all `NOT_RUN`)

Disposable PostgreSQL 16 with `db_safety` markers, native logins, barriers, fault injection and a trusted test clock; never `sleep`. RED first. `GBL-01..21` are accepted by TV1 as proposed coverage; ids are local to this design and extend `P2B-DRT-44`, `-50`, `-53`, `-54`, `-55`, `-57`.

| ID | Case and pass oracle |
|---|---|
| `GBL-01` | effective privileges per real login and `PUBLIC`: only the listed edges; no exit from `UNRESOLVED` for the Manager; non-slot columns unchangeable |
| `GBL-02` | between `T1` and `T2` a second session sees durable `OPEN` and no business change |
| `GBL-03` | kill before and after the `T2` `COMMIT`, each kind: effects and closure both or neither |
| `GBL-04` | unknown `T1`, both outcomes: no `T2` without a locked read showing the identical intent |
| `GBL-05` | two openers: one `OPEN`, the other `FenceHeld` |
| `GBL-06` | due Job with `OPEN` or `UNRESOLVED`: no fallback, release or counter change |
| `GBL-07` | F4 across repeated restarts, killed before and after the mark |
| `GBL-08` | foreign `OPEN` on a perfect `G-RUNNING` graph: no re-drive, no closure |
| `GBL-09` | late `T2` versus lift and versus new intent, both orders: at most one effect |
| `GBL-10` | no accepted budget: unknown `COMMIT` tightens; no second settlement statement is sent |
| `GBL-11` | far-future clock, restarts, cursor reset: slot unchanged |
| `GBL-12` | lift refusals: wrong role, stale version, wrong identity, `G-INVALID`, wrong decision for the graph; a valid lift appends exactly one record and writes no business row |
| `GBL-13` | lift crash and replay |
| `GBL-14` | settlement without a ledger closure is refused at `COMMIT` |
| `GBL-15` | each `NO_EFFECT` path: closure committed, business rows byte-identical, typed outcome; unknown closure `COMMIT`, both outcomes |
| `GBL-16` | fenced Jobs across pages never stop unrelated Jobs in either step |
| `GBL-17` | ingress, allocation on the same Listing, settlement, housekeeping, lift with barriers: no deadlock in conforming paths; statement log matches section 8 |
| `GBL-18` | reconciliation against an uncommitted `T2` sees neither closure nor effects |
| `GBL-19` | each startup check broken in turn: no settlement; ingress still works |
| `GBL-20` | purge removes slot and log with the Job; non-`IDLE` terminal Job held; upgrade refusal without provable history; downgrade refusal |
| `GBL-21` | no bytes, SQL, DSN or secret in logs, errors or records |
| `GBL-22` | guard negatives: wrong kind, wrong code, wrong Inbox/result/Job/attempt identity |
| `GBL-23` | closure-only `COMMITTED`; `NO_EFFECT` with an effect; a second effect under one transaction; effect rows from an earlier transaction |
| `GBL-24` | disabled, missing, altered or extra guard: startup and readiness refuse |
| `GBL-25` | concurrent old binary (no ledger) settling and housekeeping: refused, in both commit orders |
| `GBL-26` | `T1` same-id race; same id with different kind or field; same id after closure |
| `GBL-27` | overwritten closed identity: `UNKNOWN_OBSOLETE`, quarantine, no inferred result; quarantine write failure alerts |
| `GBL-28` | each compatibility contradiction tightens; a historic `REJECT` closure with its row intact is accepted |
| `GBL-29` | owner death at every crash window `W0..W12` by fault injection |
| `GBL-30` | approvals: self-approval, same login in both groups, revoked, consumed, wrong version, decision or digest, removed membership: all refused |
| `GBL-31` | function hardening: `PUBLIC` execute refused, hostile `search_path` objects ignored, recovery login has no direct DML, runtime login cannot reach any function |
| `GBL-32` | audit: `request_id` replay, conflicting replay, prefix mutation refused, overflow refuses the lift and drops nothing |
| `GBL-33` | lift matrix rows of section 11.4, including `KEEP` on contradiction, with concurrent ingress and housekeeping |
| `GBL-34` | terminal purge racing tightening, housekeeping and lift |
| `GBL-35` | managed reports: one per call; `UNRESOLVED` ownership survives a closed slot |
| `GBL-36` | restore or failover without attestation: settlement stays disabled |

### 14.1 Cost and capacity (`GB-R06`)

Structural, from the protocol, not measured:

| Path | Today (isolated ports) | With the ledger |
|---|---|---|
| settlement with effect | one write transaction, one `COMMIT`, one Listing lock | two of each; one extra slot update in `T1` and one closure in `T2` |
| no-write decision after `T1` | rolled back, no `COMMIT` | two `COMMIT`s |
| work rejected by the unlocked pre-hint | no lock | unchanged: no `T1` |
| deferred guard checks | none | one check per effect row at `COMMIT`, under the Listing lock |

Index candidate for startup, alerting and recovery listing: partial index on `execution_attempts (settlement_opened_at, attempt_id) WHERE settlement_state <> 'IDLE'`, backing `... WHERE settlement_state <> 'IDLE' ORDER BY settlement_opened_at, attempt_id`. It needs schema approval and `EXPLAIN (ANALYZE, BUFFERS)` evidence. Guard lookups use existing unique indexes by Job; the per-Job `result_inbox` scan noted in P2B-15 also applies to the guards.

Measurements to record before activation, all `NOT_RUN`: Listing lock hold and wait for both transactions under concurrent allocation and ingress on one Listing; deadline-step interval (`P2B-DRT-45`); unrelated-Job progress with `N` fenced Jobs; **GPUs held** (sum of active allocation counts of fenced `RUNNING` Jobs), oldest fence age and count by reason. A single fenced Job may hold capacity indefinitely; the recovery SLA is `PENDING_PARAMS`.

## 15. Proposed normative delta (not applied here)

| Document | Change |
|---|---|
| `database-design.md` §2, §9.2 | settlement columns on `execution_attempts`; no new table |
| `database-design.md` §9.3, §9.5 | purge hold for a non-`IDLE` terminal Job |
| `database-design.md` §11 | slot in the lock order; `T1`/`T2` recipes; attempt-before-allocation |
| ADR-006 | explicit retention exception and controlled release |
| `B-IF-05` | housekeeping defers a fenced Job |
| `B-IF-07` | operation identity; `NoEffectClosed`; no new `REJECT` intent on a terminal Job; new outcomes and faults |
| `B-IF-07A` §3.3 | durable fence replaces the process-local fence as authority; restart rule selected |
| `B-IF-07A` §4 | slot narrowing of section 5.5; **Option A amended**: a lost `REJECT` with a changed verdict stays unresolved; recovery definition replaces `PENDING_PARAMS` authority |
| common contract 6 | `NO_EFFECT` closure `COMMIT` as a returned outcome |
| `PHASE2_ROLE_GRANTS.md` | section 10 |
| `PHASE2_SCHEMA_MATRIX.md`, `GUARDS_TRIGGER_PLAN.md` | sections 3 and 9 |
| `P2B_TEST_MATRIX.md` | `GBL-*` under accepted ids; `P2B-DRT-54`, `-57` restated |
| `OPEN_DECISION_REGISTER.md` | record both decisions |

## 16. Parameters (`Q15`)

Owner: TV1, with TV2 and TV5 evidence. All `PENDING_PARAMS`; no default is proposed: lock and statement timeouts; admission and whole-operation deadlines; re-drive budget; alert ages; audit entry, byte and reference bounds; recovery SLA.

## 17. Decision and finding traceability

| Item | Section |
|---|---|
| `Q1` | 3 |
| `Q2` | 6, 10, 11 |
| `Q3` | 11.3, 11.4 |
| `Q4` | 11.1 |
| `Q5` | 5.2 |
| `Q6` | 5.3, 5.4 |
| `Q7` | 5.1, 5.2, 5.3 |
| `Q8` | 5.5, 11.4 |
| `Q9` | 5.5, 15 |
| `Q10` | 9, 12 |
| `Q11` | 5.2, 12 |
| `Q12` | 7.1 |
| `Q13` | 13.1 |
| `Q14` | 2, 5.4 |
| `Q15` | 16 |
| `GB-R01` | 4, 5.2 |
| `GB-R02` | 9, `GBL-22..25` |
| `GB-R03` | 11.1, 11.2 |
| `GB-R04` | 5.5, 11.3, 11.4 |
| `GB-R05` | 8, 10, 12, 13 |
| `GB-R06` | 14, 14.1 |

## 18. Open points and residuals for TV1

1. **Quarantine durability:** if the quarantine write itself fails and the owner then dies, nothing durable marks an obsolete identity. Acceptable residual, or should `T1` also refuse to overwrite a `COMMITTED` closure until the closer acknowledges it?
2. **Raw evidence for the lift:** may the function owner `SELECT(original_envelope_raw)` for the hash recheck, or is the hash check operator evidence only?
3. **Same-transaction proof:** accept the `xmin` candidate subject to native tests, or require another mechanism?
4. **Lineage attestation:** design of the check in section 7.1.
5. **Deputy / approver:** TV1 appoints before activation; not named here.

## 19. Acceptance checklist

- [ ] TV1 focused acceptance of this revision at an exact head.
- [ ] Section 18 answered.
- [ ] Section 15 applied in a separate reviewed documentation change.
- [ ] Parameters of section 16 accepted where a mechanism depends on them.
- [ ] Named approver appointed before any lift is enabled.
- [ ] Migration, guards, roles, adapters and runbooks separately authorized; `GBL-*` actually run.
- [ ] External requirements and branch protection satisfied before any merge.

Acceptance of this document authorizes no migration, runtime code, grant, role, activation, deployment or merge. Rollback is deleting this file; nothing depends on it.
