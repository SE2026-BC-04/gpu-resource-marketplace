# Durable Worker-level incident fence, v3 final delta (KL-D01 option C, set-hold only)

**Status:** the direction of this final delta is **accepted by TV1**: `DEC-P2C-FENCE-FINAL-04` ([#159 comment 7432985035](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7432985035)), on top of the Q1..Q10 answers and with the amendments of TV2. Test-first implementation of **set-hold only** is authorized in this scope. TV2 still synchronizes the exact SQL, grants, matrix and test inventory. Nothing is implemented by this document. **Current state (2026-12-10, `main` `3ea983c`), landed in source** (section 6): the `0013` schema (#176), the set-hold writer and `set-hold` CLI (#180), the Job retention purge provider with `0015` (#182), the fence read of allocation and Listing discovery (#187), of settlement `T1`/`T2`, terminal housekeeping, deadline fallback and their discovery (#191), of the repair claim and its discovery (#192) and of the split Outbox claim and suppression (#201), bounded stress and killed-holder tests (#202) and the Manager composition (#111). The composed Manager claims through the fenced Outbox operations and calls the purge provider; it mounts no deadline fallback or terminal housekeeping write (section 3.2.2). The legacy repository method `OutboxDelivery.claim_one` is still unfenced in source; its removal (#203) is Draft and not landed. One finding on the Manager's finalization path has a fix proposed in #207, not landed (section 9.1). Source on `main` is not a deployment: no authorized runtime, real login provisioning, production parameter or activation follows, and **no FEN ID is accepted** (section 5). Change class L2. **Clear, lift and recovery are on HOLD**, as are durable GA-6 rejection, Gate A/B acceptance, production credentials and parameters, mounting and activation. No new table, service or ledger. `DEC-P2C-FENCE-G1-CLOSEOUT-08` ([#159 comment 7437824914](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7437824914)): direction accepted, document synchronization required. `DEC-P2C-RETENTION-KEY-LIFECYCLE-09` ([#159 comment 7439095721](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7439095721)): DOC-01..05 accepted at source level at `56349f4`; D01..D05 are synchronized here, TV2 cross-owner review applied (R1..R5). Landing is a TV1 action; no FEN acceptance follows from it.

**Authority:** `DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01` ([#167 comment 7429273789](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7429273789)); `DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-02` ([#167 comment 7429321476](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7429321476)); `DEC-P2C-SECURITY-CLOSEOUT-03` ([#159 comment 7430402200](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7430402200)), which approves the three-column direction, Worker-first serialization and the retire lock order, and answers Q1..Q10. Supersedes v1 ([#167 comment 7430156402](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7430156402)) and v2 ([#167 comment 7430578555](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7430578555)). "TV2" below means comment 7432540223. `DEC-P2C-FENCE-FINAL-04` ([#159 comment 7432985035](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7432985035), "FINAL-04") is the latest TV1 decision and wins over earlier text.
**Read at (TV3, v2):** `main` `3705c44b9a2ea6acc36a96e25d21c9701fe99ca3` (migrations 0001-0009); PR #167 `84a38fad1509e34858c651674da0b83f7e171aa1`; Database Design §11.1-11.3; ADR-006; Gate B v0.3 delta (#139). **Read at (TV2, as stated):** the same `main`; PR #168 `dd45645` (migration `0010`); PR #167 `edfcb55`. TV3 did not re-read #168 or #169 for v3.
**Historical snapshot, 2026-12-07:** synchronized with `main` `fb6483d` (merge of #140), which includes #173. **Landed** on `main`: migrations 0001-0013 (Gate B steps 1 to 3 `0010`, #168; `0011` #169; `0012` #172, merge `cc6f0a0`; `0013` #176, merge `a5a1e12`), the key provisioning writer and CLI (#167), the 0009 downgrade guard (#165), the active Worker key read provider (#170), the G1 provider integration test (#174), the unit-of-work cleanup fix (#175), D-19 discovery (#166), the ADR-006 retention-hold addendum (#173, merge `0537add`) and the GA-6 rejection design and test baseline (#140, merge `fb6483d`; durable rejection itself stays on `HOLD`). TV3 read the landed `0013` migration, readiness probe and tests for sections 1, 2 and 6. At that date the set-hold writer, every fenced domain path and the retention cleanup were not landed.
**Historical snapshot, 2026-12-08:** synchronized with `main` `a2bf38c`: `0014_gate_b_recovery`, the set-hold writer and `set-hold` CLI (#180, merge `a578663`), native tests of the provisioning writer (#183, merge `491822c`), the Job retention purge provider and `0015_job_purge` (#182, merge `1bf7fe9`) the provisioning identity boundary (#186, merge `3dfc02c`) and the fence read of allocation and Listing discovery (#187, merge `a2bf38c`) are landed. TV3 read the `0015` delete guard and grants, the purge provider, the set-hold writer and the identity checks for that synchronization and re-ran no test. **Not landed at that date** (superseded by the next line): the fence read of settlement (#191, Draft), of the repair claim (#192, Draft), of `claim_one` and of every other remaining domain path, the Manager's handling of `WORKER_SECURITY_HOLD`, and any Manager use of the purge provider.
**Synchronized on 2026-12-10** with `main` `3ea983c`: #191 (merge `145fbdd`), #192 (`ef68470`), #201 (`a6a9672`), #202 (`5edc728`) and #111 (`3ea983c`) are landed; none adds a migration, so the head is still `0015_job_purge`. TV3 read the Manager composition, runtime profile, purge, Outbox claim and repair runtimes and the fenced repositories, and the log of the post-merge CI run. TV3 ran no test for this synchronization.

## 0. Summary

- Three columns on `workers`. No new table, service, queue or ledger.
- Set-hold takes the D-18 Worker advisory lock **exclusive**. Every path that can create a business effect, change or purge held evidence, or claim a send takes it **shared**, before any domain lock, and reads the fence in a later statement of the same transaction.
- In source on `main` `3ea983c`, allocation, settlement `T1` and `T2`, terminal housekeeping, deadline fallback, the split Outbox claim and suppression, the repair claim and the retention purge take the Worker lock shared and read the fence; discovery filters held Workers as a hint without the lock. The legacy `OutboxDelivery.claim_one` does neither, and the composed Manager does not call it. GA-6 rejection writes nothing (HOLD) and `TX-RESOLVE-DISPUTE` is design only.
- The columns give a durable **current block**. Incident history is a controlled operator record outside the database.

## 1. Schema delta

**Landed in #176 (`0013_worker_security_hold`, schema only):** `security_hold boolean NOT NULL DEFAULT false`, `security_hold_at timestamptz(6) NULL`, `security_hold_version bigint NOT NULL DEFAULT 0`; the three `CHECK` constraints below; `fn_workers_security_hold_guard` and `trg_workers_security_hold_guard`, `BEFORE INSERT OR UPDATE`, `SECURITY INVOKER`, `search_path = pg_catalog`, execute revoked from `PUBLIC`, behaving as section 1.2 describes, the owner included. Only the delete check of `fn_jobs_guard_delete` reads the fence inside the database; no other function or trigger does.

### 1.1 Columns on `workers`

| Column | Type | Why |
|---|---|---|
| `security_hold` | `boolean NOT NULL DEFAULT false` | The current block. Survives restart, including before K2 is registered. |
| `security_hold_at` | `timestamptz NULL` | Database time of the set. Anchors the investigation. It is **not** the start of the compromise. |
| `security_hold_version` | `bigint NOT NULL DEFAULT 0` | Compare-and-set token; +1 on set. With lift on HOLD it can only go from 0 to 1. |

Constraints (names accepted by TV2):

```text
ck_workers_security_hold_version:  security_hold_version >= 0
ck_workers_security_hold_at:       (security_hold_version = 0) = (security_hold_at IS NULL)
ck_workers_security_hold_state:    NOT security_hold OR security_hold_version > 0
```

The columns must not join any key or unique index referenced by a foreign key. An update then takes `FOR NO KEY UPDATE`, compatible with the `FOR KEY SHARE` of foreign-key checks (for example the aggregate insert in finalization).

### 1.2 Database defense

Guard on the fence transitions, least privilege, and authoritative checks inside each transaction. **No** trigger on business effects (Q7).

- Guard (TV2): function `fn_workers_security_hold_guard`, trigger `trg_workers_security_hold_guard`, `BEFORE INSERT OR UPDATE` on `workers` (FINAL-04), `search_path=pg_catalog`, `SECURITY INVOKER`.
- `INSERT` accepts only `security_hold = false`, `security_hold_at IS NULL`, `security_hold_version = 0` (FINAL-04).
- On `UPDATE`, if none of the three columns changes, the row passes.
- Otherwise the only accepted change is `OLD.security_hold = false` to `NEW.security_hold = true` with `NEW.security_hold_version = OLD.security_hold_version + 1`, and the guard itself assigns `NEW.security_hold_at = clock_timestamp()`.
- Every other change to the three columns is refused, including `true -> false`.
- The guard applies to every caller, the owner included (FINAL-04). An offline change then needs an explicit, visible trigger disable.
- `fn_jobs_guard_delete` additionally reads the Job Worker's fence and refuses, fail closed (FINAL-04). It is defense in depth: it replaces neither the Worker-first cleanup lock nor the recheck in the same transaction. No generic business-effect trigger. It first refuses any isolation other than `READ COMMITTED`, before it reads (section 3.1 rule 8).
- The delete guard is `SECURITY INVOKER`. Beyond `DELETE` and `SELECT (id)` on `jobs`, the deleting role needs `SELECT (job_id, settlement_state, settlement_closed_as, settlement_kind)` on `execution_attempts` (required by `0010`) and `SELECT (id, security_hold)` on `workers` (added by `0013`) and `SELECT (job_id, state)` on `allocations` (required by `0015`). With one of them missing the delete fails with `42501` and removes nothing. No API or Manager role holds `DELETE` on `jobs`: since `0015` only `gpm_purge_rw`, the dedicated purge group of section 2.1 (CLOSEOUT-15), has it.
- **Added by `0015` (#182):** the guard also refuses a Job with an allocation that is not `RELEASED`, for every caller (`job_delete_active_allocation`), and a caller that is neither a superuser nor the database owner and whose backend does not already hold the advisory lock of the Job's Worker (`job_delete_without_worker_lock`; section 3.1 rule 6).
- Setting an already held Worker writes nothing; the first `security_hold_at` stays.

### 1.3 Scope and history

One boolean is not an incident history: it names no key, window, evidence or remediation. Per Q9 those live in a **controlled operator record outside the database**: window start, affected key, evidence, remediation, authorization. No Manager `audit_events` INSERT, no new table. Scope inside the database comes from existing evidence:

| Question | Source | Limit |
|---|---|---|
| Which keys, and when | `worker_public_keys.registered_at`, `retired_at` | No "compromised from" time |
| Jobs in flight | `jobs.worker_id`, `status`; `execution_attempts.started_at` | - |
| Receipts waiting | `result_inbox` (`bound_job_id`, `state`, `received_at`, original bytes) | No `key_id` column; parse the bytes |
| Results already accepted | `signed_results.key_id`, `accepted_at` | Not undone by the fence |

## 2. Set-hold

### 2.1 Identity and grants

**Landed in #176:** `gpm_manager_rw` has `SELECT (id, security_hold, security_hold_version)` on `workers`; `gpm_provision_rw` has `SELECT` and `UPDATE` of the three fence columns, on top of its `SELECT (id)` from `0012`. **Landed in #180:** the writer `WorkerSecurityHoldV1`, the `set-hold` CLI and the transaction of section 2.2. **Landed in #186:** the identity check shared with the key writer accepts only the login `gpm_provision_app` authenticating as itself, whose every direct membership is `gpm_provision_rw` (no `ADMIN`, with `INHERIT` and `SET`), the group being a member of nothing.

- Writer: the dedicated provisioning identity through the operator CLI (KL-D03), run by a TV1-authorized operator, with the positive identity check of review finding R03 on the writing connection. No API, Manager, Simulator or `PUBLIC` write path, no `SECURITY DEFINER` path to one.
- Provisioning role: `gpm_provision_rw` (`NOLOGIN` group) holds the grants; `gpm_provision_app` (dedicated login) is the exact expected identity of the writer, never the group. Names approved by TV1 ([#159 comment 7435571226](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7435571226)). **Approving the names approves no grant:** the `0012` matrix (#172) is TV2's own change, was reviewed by TV3 on #172, and it is landed on `main` (#172, merge `cc6f0a0`) after the TV1 source review (`DEC-P2B-PROVISION-FENCE-LANDING-12` ([#159 comment 7441786859](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7441786859))). For the fence (TV2 agrees, [#171 TV2 review](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/171) of `56349f4`): `SELECT (id, security_hold, security_hold_at, security_hold_version)`; `UPDATE` on the three fence columns (`security_hold`, `security_hold_at`, `security_hold_version`) only.
- A column `UPDATE` privilege also allows an explicit row lock on `workers`, and `FOR UPDATE` would block foreign-key checks. The writer therefore takes **no explicit row lock** (no `FOR UPDATE`) on `workers`; FEN-DB-20 pins the foreign-key compatibility. **Residual risk (FINAL-04):** grants do not prevent row locks.
- Manager (`gpm_manager_rw`): exactly `SELECT (id, security_hold, security_hold_version)` on `workers`, **landed in `0013`** (#176, `MANAGER_GRANTS` in `0013_worker_security_hold.py`, read by TV3). No `UPDATE`, hence no row lock on `workers`.
- API: keeps its existing table-level `SELECT` (Q6). No DTO or public route exposes the fence columns.
- Retention cleanup identity (CLOSEOUT-15, `DEC-P2B-CLOSEOUT-15` ([#159 comment 7461135961](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7461135961))): a **dedicated, least-privilege PostgreSQL purge identity** for the Manager-coordinated cleanup. `gpm_manager_rw` gets no broad `DELETE`, the cluster owner is not a runtime login, and there is no new service. This identity is decided; **its exact grant matrix and implementation are owned by TV2 and need TV1 acceptance before a migration that grants it lands.** TV3 reviews fence semantics, closed codes and role isolation. **Landed in `0015` (#182):** the group `gpm_purge_rw` (`NOLOGIN`) with the matrix of `TV2_PURGE_PROVIDER.md` section 2, which includes `SELECT (id, security_hold)` on `workers` and no write on it; the login `gpm_purge_app` is a reserved name that neither the role bootstrap nor a migration creates. TV1 accepted the matrix structure ([#182 comment 7490731990](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/182#issuecomment-7490731990)). No production login, credential, grant or activation is authorized. #111 has since landed the Manager wiring in source (section 3.4); that provisions no login and deploys nothing.

### 2.2 Transaction

```text
BEGIN READ COMMITTED
  pg_advisory_xact_lock(hashtextextended('gpm:worker-key:' || :worker_id, 0))      -- exclusive
  UPDATE workers SET security_hold = true,
         security_hold_at = clock_timestamp(),
         security_hold_version = security_hold_version + 1
   WHERE id = :worker_id AND security_hold_version = :expected AND NOT security_hold
  RETURNING security_hold_version, security_hold_at
COMMIT
```

No key lock, no domain lock, no network call. It waits for in-flight shared holders. A lock timeout means this transaction wrote nothing; it says nothing about the current hold state (section 4).

| Outcome | Handling |
|---|---|
| 1 row | Held at `expected + 1`. Report success only after a known `COMMIT` |
| 0 rows | Read again: already held (report it, change nothing) or stale `expected` (operator re-reads and decides) |
| Unknown `COMMIT` | New transaction: take the same exclusive lock first (waits out a still-running backend), then read. Not held at `expected`: not committed, may repeat. Held at `expected + 1`: the Worker is held; attribution to this call is not provable. Anything else: stop and escalate. Until a read succeeds, **do not claim** the hold is active |

**Closed outcomes of the landed writer** (`key_provisioning/security_hold.py`, #180). Success is `HELD` (`reconciled` when the `COMMIT` answer was lost and the read-back showed the hold at `expected + 1`) or `ALREADY_HELD` (this call changed nothing). Every other result is a fixed code:

| Code | Meaning | CLI |
|---|---|---|
| `STALE_VERSION` | Not held, at another version; nothing written | exit 1 `REFUSED` |
| `WORKER_NOT_FOUND` | No such Worker | exit 1 `REFUSED` |
| `IDENTITY_NOT_ALLOWED` | Not the reserved login with its exact membership | exit 1 `REFUSED` |
| `DATABASE_UNAVAILABLE` | No transaction began | exit 1 `REFUSED` |
| `HOLD_NOT_COMMITTED` | A read-back showed no hold; a repeat is the operator's decision | exit 1 `REFUSED` |
| `COMMIT_OUTCOME_UNKNOWN` | The `COMMIT` answer was lost and no read-back settled it | exit 3 `UNKNOWN` |
| `HOLD_STATE_UNKNOWN` | Failed before `COMMIT`, so this call committed nothing, and no read could tell whether the Worker is held | exit 3 `UNKNOWN` |
| `UNEXPECTED_HOLD_STATE` | The read-back after a lost `COMMIT` showed a state this call cannot explain | exit 4 `ESCALATE` |

### 2.3 Clear

**HOLD (Q1).** Not designed, and refused by the guard. A new key or a passing G1 proof must not release suspect `PENDING` evidence into finalization. A safe disposition of held evidence is needed before any lift.

## 3. Lock and transaction matrix

### 3.1 Rules

1. Order: `Worker advisory -> key_id advisory -> Listing -> Job -> attempt -> allocation -> Inbox -> contribution -> aggregate`.
2. The Worker lock is the first lock. Every domain path takes the Worker id from `jobs.worker_id`, which the Job guard keeps immutable, through an unlocked locator, and rechecks it after the row locks; a mismatch aborts with no write (TV2).
3. The fence is read **in a statement issued after** the lock statement returned. One statement that both locks and reads could use a snapshot taken before the wait.
4. A value read in another transaction (discovery, cache, startup) is a hint only.
5. Missing Worker row or unreadable fence: fail closed.
6. No Worker lock after a domain row lock, and no try-lock exception to this (Q5). **One narrow exception, for the Job delete guard only** (R182-07 option 1, accepted in `DEC-P2B-DOMAIN-FENCE-CLOSEOUT-18` ([#159 comment 7504173416](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7504173416)), landed in `0015`): once `pg_locks` shows that the same backend already holds the advisory lock of the Job's Worker, `fn_jobs_guard_delete` may extend it to the end of the transaction with `pg_try_advisory_xact_lock_shared` on the same key. The try form never waits, and a refusal fails closed (`job_delete_without_worker_lock`). The reason is that a session lock could be released before `COMMIT`. This is defense in depth: it permits no new Worker lock after domain row locks, and every Worker-first path and the no-try-lock rule stay unchanged. The guard cannot see the order in which a caller took its locks, so Worker-first order remains the caller's duty.
7. The fence is the **Job's** Worker (Q8). Trusted key-ownership verification is unchanged; a hold is never turned into a rejection and does not bypass the GA-6 HOLD.
8. Every transaction that reads the fence runs `READ COMMITTED`. Under `REPEATABLE READ` or `SERIALIZABLE` the snapshot is taken before the lock wait, so a read after the lock can miss a committed hold (TV2 probe, [#171 TV2 review](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/171) of `56349f4`). This binds every cleanup path and manual deletes. **Approved** (`DEC-P2B-GATEB-STEP4-10` ([#159 comment 7441587406](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7441587406)), #176 R1): Job deletion requires `READ COMMITTED` and refuses stronger isolation. The Worker lock shared and first, then the authoritative read in a later statement, is mandatory; the delete guard is defense in depth only; a missing or unreadable fence fails closed. **Landed in #176:** the guard refuses any other isolation first and then a Job whose Worker is held or cannot be read (`job_delete_needs_read_committed`, `job_delete_security_hold`); TV2 reports native tests of the guard (FEN-DB-17 in part). **Landed in #182:** the purge provider runs in `READ COMMITTED` and takes the Worker lock shared before any row lock; its evidence is in section 3.4.

Intended lock-order property, not a proven result: domain paths take the Worker lock shared and first; the setter and key writers take it exclusive and no domain row lock, so this order is meant to introduce no lock cycle. The native evidence is bounded (section 5, FEN-DB-14 and FEN-DB-20, both `PARTIAL`): it is not proof of absence of deadlock. A hash collision is expected to cause only false waiting.

### 3.2 Matrix

| Path | Worker lock | Fence read | Other locks | When held |
|---|---|---|---|---|
| Set-hold (landed, #180) | exclusive | CAS | Worker row via `UPDATE` | no-op |
| Key register / K2 rotate | exclusive | none | key exclusive | **allowed** (replacement) |
| Key retire | exclusive, first | none | key exclusive, second | Refused with a `RUNNING` Job (`JOB_RUNNING`, predicate order in 3.2.1; approved retire order; recheck active keys and `RUNNING`, then `retired_at`). Emergency exception needs its own TV1 decision |
| `allocate_one_listing` | shared (landed, #187) | after Worker lock, before any write | Listing, FIFO head | `Blocked(WORKER_SECURITY_HOLD)`, zero writes |
| Settlement `T1` (`open_intent`) | shared (landed, #191) | after the row locks and graph checks, before any write | Listing, Job, attempt, allocation | `SecurityHeld`; no intent, zero writes |
| `finalize_one` | shared (landed, #191) | after Listing, Job, attempt, allocation locks, the terminal and graph checks | Listing, Job, attempt, allocation, Inbox | `NoEffectClosed(SecurityHeld)`: only its own intent is closed `NO_EFFECT`; candidate stays `PENDING` |
| `settle_terminal_pending` | shared (landed, #191) | after the row locks, the terminal check and the pending-row locks | same | `SecurityHeld`; `PENDING` rows not rewritten |
| `deadline_fallback` | shared (landed, #191) | after the row locks, before the clock and the full `RUNNING` graph check | Listing, Job, attempt, allocation | `NoEffectClosed(SecurityHeld)`, also before the deadline; no `SYSTEM_FAULT`, no release, also past the hard deadline |
| GA-6 `reject_candidate` (HOLD: raises `RejectionProvenanceBlocked`, touches no database) | design only: shared, before the key try-lock | design only: after locks | key try-lock, Listing, Job, attempt, Inbox | Design: `SecurityHeld`; durable rejection stays on HOLD |
| First dispatch and retry claim, and suppression (`claim_candidate`) | shared (landed, #201), 3.3 | before claim or suppress | exact Outbox row | `ClaimSkipped(SECURITY_HOLD)`; row untouched: no claim, no suppression, no attempt counted |
| Repair claim (`claim_repair_resend`) | shared (landed, #192), 3.3 | before the claim CAS | Listing, Job, Outbox | `RepairNoop(SECURITY_HOLD)`; count, version, lease unchanged |
| ACK / retry settlement (`settle`), repair finish (`finish_repair_resend`) | none | none | as today | **Still recorded**: bookkeeping without business effect |
| Ingress (`ingest_signed_result`) | none | none | Listing, Job | Unchanged. On time: stored `PENDING` and held. Late: refused; the deadline is not extended (Q3) |
| Submit | none | none | as today | **Allowed**: the Job is `QUEUED` and not allocated while held (Q4) |
| Cancel, Pause, Resume, Listing create | none | none | as today | Unchanged |
| Retention cleanup | shared (landed, #182), 3.4 | `READ COMMITTED`; the authoritative fence read is a later statement of the deleting transaction, after the Worker lock returned | Listing, Job, attempt and domain rows (Gate B: attempt before allocation); immutable locator rechecked; 552-hour retention rechecked | Purge nothing (Q2). The delete guard is defense in depth only. Dedicated purge identity (CLOSEOUT-15) |
| `TX-RESOLVE-DISPUTE` (Phase 3, design only) | shared, first | in a statement after the lock | domain locks, immutable locator rechecked | Resolution deferred: `OPEN` stays `OPEN` (3.4.1) |
| Verification read, `reconcile_*` | none | none | read only | Unchanged. `NotSettled` is not permission to write |
| Gate B slot housekeeping: acknowledgement, `ROLLED_BACK` closure, tightening to `UNRESOLVED` | none | none | as in Gate B | **Allowed**: no business row is written. Never takes a Worker lock after its domain locks (TV2) |
| Discovery: Listing (#187), candidate, terminal-pending and due-Job (#191), repair (#192), Outbox due (#201) | none | hint filter only | none | Skip or page past held Workers so others do not starve |

The `attempt` lock before `allocation` is the Gate B order of `0010` (#168). TV1 accepted this matrix (FINAL-04); the TV3 contract KL-15 follows it. Retirement stays Worker `EXCLUSIVE`, then `key_id` `EXCLUSIVE`.

### 3.2.1 Key lifecycle on a held Worker (FINAL-04)

Outcomes are those of the writer landed on `main` (`key_provisioning/service.py`); the hold adds none and changes none.

| Operation | Held Worker | Landed outcome |
|---|---|---|
| `register` | Allowed with zero active keys | `REGISTERED`; with one active key `ROTATION_REQUIRED` |
| `rotate` | Allowed with the exact expected K1 | `REGISTERED`; another active set `UNEXPECTED_ACTIVE_KEYS` |
| Complete a rotation (`complete_rotation`, retiring K1) | Allowed under the predicates of KL-17: operator attestation supplied, exactly `{K1, K2}` active, no `RUNNING` Job | `RETIRED`; else `UNEXPECTED_ACTIVE_KEYS`, `SIGNER_SELF_CHECK_REQUIRED` or `JOB_RUNNING` |
| Abort a rotation (`complete_rotation`, retiring K2; there is no separate abort call) | Allowed under the predicates of KL-18: K1 restored and its self-check attested, exact pair, no `RUNNING` Job | Same codes |
| Third active key | Refused | `TOO_MANY_ACTIVE_KEYS` |
| `retire` of the only active key, `RUNNING` Job | Refused | `JOB_RUNNING` |
| `retire` of the only active key, no `RUNNING` Job | Allowed | `RETIRED` |
| `retire` while two keys are active | Refused | `UNEXPECTED_ACTIVE_KEYS` |
| Emergency retirement | Needs a separate decision | none exists |

The writer checks ownership (`KEY_NOT_FOUND`), then an already retired key (`ALREADY_RETIRED` when the remaining active set is the expected one, with no write and no `RUNNING` check; else `UNEXPECTED_ACTIVE_KEYS`), then the active set, then `RUNNING`. An unreconciled lost `COMMIT` answer gives `COMMIT_OUTCOME_UNKNOWN`.

The self-check input is an explicit operator attestation for the exact kept key, given before the transaction; neither the writer nor the database verifies it (D03, `DEC-P2C-RETENTION-KEY-LIFECYCLE-09` ([#159 comment 7439095721](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7439095721))). `retire` of the only active key is an intentional decommissioning of the signer by the authorized operator after quiesce and drain (D05); with zero active keys G1 gives no proof, so allocation is blocked. `ALREADY_RETIRED` and the reconciliation of a lost `COMMIT` are not new retirements.

No lifecycle step and no G1 proof clears the hold or changes the fence columns.

### 3.2.2 Providers and the composed Manager (`main` `3ea983c`, read from source)

A fenced provider and a Manager caller are separate facts. Callers below are in `manager/composition.py` unless another file is named.

| Provider call | Caller in the composed Manager | Manager handling of a held answer |
|---|---|---|
| Allocation | Scheduler cycle (`create_postgres_scheduler_runner`) | `Blocked(WORKER_SECURITY_HOLD)`: warning `manager_scheduler_worker_security_hold`, next Listing |
| `open_intent` (`T1`) | finalization runner | `SecurityHeld`: warning `manager_finalization_worker_security_hold`, no `T2` |
| `finalize_one` (`T2`) | finalization runner | `NoEffectClosed(SecurityHeld)`: same warning, then the closure is acknowledged. A bare `SecurityHeld`, which the provider contract does not give for `T2`, is warned and kept unresolved |
| Outbox `locate_due`, `claim_candidate` | `ManagerOutboxClaimOwner` (`outbox_claim_runtime.py`) over `wrap_fenced_delivery`, each unit of work with its own admission operation and cleanup report | `SECURITY_HOLD`: warning `manager_outbox_worker_security_hold`, no send, next candidate |
| Repair claim | `ManagerOutboxRepairOwner` (`outbox_repair_runtime.py`), when repair inputs are given | `SECURITY_HOLD`: warning `manager_outbox_repair_security_hold`, no send |
| Retention purge | `ManagerJobPurgeOwner.run_once()` at the end of each Scheduler cycle (`job_purge_runtime.py`) | `REFUSED SECURITY_HELD`: nothing deleted, no warning |
| `deadline_fallback` | **none**: the deadline step only reads due Jobs and logs `manager_finalization_deadline_fallback_held` | - |
| `settle_terminal_pending` | **none** | - |
| GA-6 rejection | **none**: a rejected verdict is logged `manager_finalization_rejection_held_ga6`, nothing written | - |

Because discovery hides held Workers, these warnings fire when a hold lands between a hint and the locked check; they are not a complete list of held Jobs.

**Source wiring only.** `manager/__main__.py` mounts this composition only with an explicit runtime profile and `GPU_MARKETPLACE_MANAGER_DISPOSABLE_TEST_PROFILE=1`, and the loader accepts a `TEST_PROFILE`. An authorized deployed runtime, provisioning of real logins and credentials, alert routing, timings and SLOs, integrated acceptance and production activation are separate and none is claimed.

### 3.3 Outbox claims: per candidate

For first dispatch, retry, repair and suppression:

```text
1. unlocked candidate locator (event, attempt, Job, Worker)        -- hint
2. one transaction per candidate:
     Worker advisory SHARED
     lock the exact row(s) and recheck due state and bindings
     read the fence
     claim or suppress                      (held: write nothing)
3. COMMIT positively known
4. only then HTTP
```

- Bounded per candidate: the caller examines at most its configured bound, each candidate in its own transaction. **Landed in #201** as `OutboxDelivery.locate_due` (unlocked hints) and `claim_candidate` (one hint, one transaction), in the order above; #111 composes them. A Worker lock not had within `lock_timeout_ms` writes nothing, and gives `ClaimSkipped(NOT_DUE_OR_TAKEN)` (Agent C [confirmed](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/201#issuecomment-7532772699)) **only when the cleanup of that transaction is `CLEAN`**; otherwise the call raises `ClaimCleanupFault`, so such a timeout is not a harmless skip ([TV2 review](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/193#pullrequestreview-6285063506)).
- Two methods are named `claim_one`. The repository method `OutboxDelivery.claim_one` is the legacy claim: it handles several rows in one transaction and reads no fence. It is still in source on `main`; the composed Manager has no fallback to it (`wrap_delivery` raises, `wrap_claim` refuses managed admission). `ManagerOutboxClaimOwner.claim_one` is the Manager's bounded scanner over `locate_due` and `claim_candidate`, and is legitimate. [#203](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/203) removes the repository method; on 2026-12-10 it is Draft, in remediation after [TV1 review](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/203#issuecomment-7579531603) (head `101d45b`), and **not landed**.
- `settle` writing `EXHAUSTED` while recording an observed send is **outside the fence** (TV2): it changes only the Outbox row and settles, releases or fails nothing. Consequence: such a row is never selected again, so the held-evidence disposition required before any lift (section 2.3) has to cover it.
- Repair keeps `Listing -> Job -> Outbox` after the Worker lock.
- Unknown claim `COMMIT`: no HTTP, as today.
- A claim committed **before** the hold may still be sent. An in-flight send cannot be recalled. Its receipt is stored and held.

### 3.4 Retention (Q2)

While a Worker is held, no part of any evidence graph of its Jobs is purged, terminal and resolved Jobs included. The hold overrides the 3600 s post-resolution cleanup bound of ADR-006 Decision 4 (D01, `DEC-P2C-RETENTION-KEY-LIFECYCLE-09` ([#159 comment 7439095721](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7439095721))). All retention holds are independent, and each is checked in the authoritative Worker-first transaction. For expired evidence the 3600 s obligation begins when the last applicable hold ceases and the evidence is otherwise eligible, while services are healthy; ordinary unheld resolution keeps Decision 4. This authorizes no lift.

- `fn_jobs_guard_delete` also reads the fence (section 1.2). Native purge/hold race and progress of an unrelated Worker are required (FINAL-04).
- Cleanup runs `READ COMMITTED` and refuses a stronger isolation. It locates `jobs.worker_id` without a lock and takes the Worker advisory lock **shared first**. After the lock returns it reads the fence in a later statement, as the authoritative check, **inside the same transaction that deletes**. It then takes the domain locks in the order Listing, Job, attempt and the other domain rows, the Dispute included once it exists (Gate B: attempt before allocation; the landed provider locks no allocation row, see below), and rechecks the immutable locator and the 552-hour retention. Held: delete zero rows of the Job's graph (Inbox, signed result, protected reference, attempt, Outbox, allocation, contribution, Dispute data, Job).
- The check belongs inside the same transaction, or the guarded cleanup function, that deletes. A scan result never authorizes a delete.
- The deleting identity is the dedicated purge identity of section 2.1 (`DEC-P2B-CLOSEOUT-15` ([#159 comment 7461135961](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7461135961))): least privilege, no broad `DELETE` for `gpm_manager_rw`, no cluster owner as runtime login, no new service. `fn_jobs_guard_delete` (section 1.2) is defense in depth and replaces none of the checks above. An unknown `COMMIT` of a delete is settled by **read-only reconciliation**, never by a blind retry of the `DELETE`.
- **Landed in #182** (`repositories/job_purge.py`, `0015_job_purge`): one `READ COMMITTED` unit of work on the native login `gpm_purge_app`: unlocked locator, Worker lock shared, fence read, Listing `FOR UPDATE`, Job `FOR UPDATE`, locator recheck, attempts `FOR UPDATE`, then terminal status, settlement slot, no allocation that is not `RELEASED` and the 552 hours, then `DELETE` of the Job. The closed outcomes are in the table below.
- **Manager wiring in source, landed in #111.** `build_engine_bound_manager` builds `PostgresJobPurge` on a separate engine that must log in as `gpm_purge_app` on the same database as the Manager. `runtime_profile.py` gives that engine its own bounded pool (`purge_database`) and the sweep its bounds (`retention_purge.scan_bound`, `max_per_cycle`); no value is a production value. `create_postgres_job_purge_owner` binds the provider to read-only discovery under the Manager identity, and each Scheduler cycle ends with `run_once()`. `OUTCOME_UNKNOWN` is reconciled by a read; an unresolved result stops later sweeps and fails the drain; a Job read as `PRESENT` may be tried again by a later sweep, which repeats every check. No migration or role bootstrap creates `gpm_purge_app`; the disposable Compose smoke (`tools/compose_smoke.py`) creates a temporary one.
- **Unreleased allocation (R182-01).** What keeps such a Job is a check, not a row lock on `allocations`: `fn_jobs_guard_delete` (`0015`) refuses the delete for every caller (`job_delete_active_allocation`). The provider reads the same condition earlier, also without a row lock, to answer `ALLOCATION_ACTIVE`; the purge login holds no lock privilege on `allocations`. `TV2_PURGE_PROVIDER.md` section 3 states why that read stays true.
- **Owner and superuser maintenance (R182-08).** The lock checks of `fn_jobs_guard_delete` do not apply to a superuser or the database owner. A delete under either identity is an **explicitly authorized offline procedure**, never a runtime path: authorization names the operator, the Jobs and the window beforehand; the API, the Manager and every purge client are stopped and no hold setter or provisioning command runs for the whole window; no open or prepared transaction of a runtime, purge or provisioning role remains; the delete runs in `READ COMMITTED` and the retention, hold, settlement and allocation checks of the guard still bind; services restart only after the maintenance transaction has ended. Nothing in the database enforces this quiescence.
- **Retention evidence.** `test_job_purge_postgres.py` runs the actual provider under the native login: both commit orders against a hold (the hold is set by the `0013` statement as test SQL on the owner connection, not by the set-hold writer), a stronger isolation refused, an unrelated Worker not blocked, a hold written without the lock stopped by the guard, direct deletes without the lock or with another Worker's lock refused, a session lock released before `COMMIT`, and the guard not waiting behind a queued setter. TV2 reported Linux CI 47895583249 on `fe5e76d` with these tests ([#182 comment 7493579212](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/182#issuecomment-7493579212)); TV3 did not re-run them. This is not FEN-DB-17 acceptance. The Manager's use of the port has unit tests without PostgreSQL (`test_manager_job_purge_runtime.py`, #111); integrated acceptance of it, the post-hold 3600 s obligation and a deployed smoke are `NOT_RUN`.
- **Dispute hold (R182-04):** no Dispute table exists, so neither the provider nor the guard checks one. Both must be extended before Disputes are activated (Phase 3 gate).
- Monitoring that only adds information (OPEN-Dispute exception marker, warnings) continues.
- Keys are unaffected: there is no `DELETE` on `worker_public_keys`.
- This is an additional hold beside the OPEN-Dispute hold and the Gate B fence hold; each is checked independently. The 23-day rule and audit-log TTLs are otherwise unchanged.
- **Not retroactive:** evidence purged before the hold committed is not restored.
- ADR-006 is **not** changed together with this delta: it gets a separate small docs PR (FINAL-04, #173). That addendum states the hold over the whole Job graph of a held Worker, independent of the OPEN-Dispute and Gate B holds and not retroactive, and it is synchronized before any retention implementation lands. ADR-006 now carries the addendum (#173), which landed before the purge provider.

**Closed outcomes of the landed purge** (`jobs/purge_ports.py`, `repositories/job_purge.py`). `PURGED` confirms a committed delete. `OUTCOME_UNKNOWN` may have committed: it requires read-only reconciliation, and the `DELETE` is never blindly resent.

| Outcome | When |
|---|---|
| `PURGED` | The delete committed |
| `NOT_FOUND` | No such Job |
| `REFUSED` `SECURITY_HELD` | The Job's Worker is held |
| `REFUSED` `FENCE_UNREADABLE` | The fence read returned no value (no Worker row) |
| `REFUSED` `NOT_TERMINAL`, `NOT_EXPIRED`, `SETTLEMENT_HELD`, `ALLOCATION_ACTIVE`, `LOCATOR_CHANGED` | The matching recheck |
| `REFUSED` `GUARD_REFUSED` | `fn_jobs_guard_delete` refused |
| `BUSY` | Lock timeout or deadlock |
| `UNAVAILABLE` | Database, identity or grant problem, **a missing privilege on the fence read included** (`42501` is not `FENCE_UNREADABLE`); nothing committed |
| `OUTCOME_UNKNOWN` | The `COMMIT` may be durable: `reconcile`, never resend the `DELETE` |

### 3.4.1 `TX-RESOLVE-DISPUTE` on a held Worker (D02, design only)

Resolution is deferred while the Worker is held: an `OPEN` Dispute stays `OPEN`, with no automatic `UPHELD` or `REJECTED`, no reputation adjustment and no purge; read-only monitoring and alerts continue. The Phase 3 resolution takes the Worker lock shared first, reads the fence in a later statement and rechecks the immutable locator under the domain locks; both commit orders must be tested. A resolution and its effects committed before the hold remain evidence and are not reversed. No Phase 3 implementation is authorized.

| Race | Result |
|---|---|
| Purge commits first | The Job's graph is gone; the hold covers what remains. Record the loss in the incident record |
| Hold commits first | Purge reads held and deletes nothing |

### 3.5 Gate B composition (migration `0010`, #168, landed)

- The scope stays the Gate B v0.3 delta. Lock order inside `T1`, `T2` and the housekeeping calls: Listing, Job, attempt, then allocation.
- `T1` takes the Worker lock shared first and reads the fence. Held: open no intent.
- `T2` takes it again and rereads. Held (set between `T1` and `T2`): no business effect. A held `T2` closes `NO_EFFECT` on its own `OPEN` slot, and otherwise writes nothing, leaves the slot held by Gate B's rules and escalates.
- Per TV2, the `0010` slot guard accepts `OPEN -> CLOSED` with `NO_EFFECT` for every kind (`FINALIZE`, `FALLBACK`, `REJECT`) when the identity is unchanged, the version steps by one and the intent was committed by an earlier transaction. It sets no condition on Job status or time. `CLOSED`, `UNRESOLVED` or another operation's slot cannot become `NO_EFFECT`. Own-slot (`owner_instance`) is enforced by the adapters; the database cannot prove it. Native tests on `0010` use the fallback path; the held case is FEN-DB-15.
- A closure counts only when its `COMMIT` is **known**. Only then may the owner acknowledge. Unknown `T2` `COMMIT`: follow Gate B §3.3 (locked read: `CLOSED` with this id is durable; `OPEN` is not proof of rollback, so tighten). Never assume `NO_EFFECT`.
- Acknowledgement, the `ROLLED_BACK` closure and tightening to `UNRESOLVED` take no Worker lock and stay allowed (section 3.2). If the owner dies before it, Gate B holds the slot (W13); the incident fence neither lifts nor recovers it, and a Gate B recovery does not clear the incident fence. Nothing lifts automatically.
- Landed: the fence in `T1` and both `T2` calls (#191). The composed Manager (#111) sends only the `FINALIZE` kind; it mounts no fallback `T2`. A `finalize_one` failure before `COMMIT` is not handled there (section 9).
- Acknowledgement bound (#168, accepted then as an unwired internal contract, [#159 comment 7437786650](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7437786650); composed by #111 with the value still injected): `FinalizationRepository` requires a positive `acknowledgement_capacity` with no default (`PENDING_PARAMS`). With the capacity full of unanswered acknowledgements, a new one returns `FenceAcknowledgementDeferred`, writes nothing and leaves the slot `CLOSED`. An unanswered one is never evicted; tightening a contradiction is not deferred; a restart has no evidence.
- Caller obligation: keep the exact unanswered closures in bounded ownership and reconcile them before the deferred work; no busy retry, no unbounded queue; `FenceLost` does not mean the acknowledgement was applied.

## 4. Commit orders and failures

| Pair | Operation commits first | Hold commits first |
|---|---|---|
| Allocation | Job `RUNNING` with Allocation and Outbox stays; no later settlement or new claim. Escalate | `Blocked`, zero writes; Job stays `QUEUED` |
| Finalization | Signed result, terminal Job, release, contribution, aggregate stay. **Not undone.** Escalate | `SecurityHeld`; Inbox `PENDING`, Allocation `ACTIVE`, no reputation change |
| Deadline fallback | `FAILED/SYSTEM_FAULT` and release stay. Escalate | `SecurityHeld`; Job stays `RUNNING` |
| Terminal housekeeping | Settled rows stay | Rows stay `PENDING` |
| Outbox or repair claim | The claimed send may still happen | No claim, no suppression, no send |
| Ingress | On-time row stored, then held | On-time row stored, then held; late refused |
| Key retire | Retirement stays (it committed only with no `RUNNING` Job) | The predicates of section 3.2.1 apply unchanged: `JOB_RUNNING` with a `RUNNING` Job |
| Retention purge | Not restored | Nothing purged |

| Case | Behavior |
|---|---|
| Manager or database restart | Committed column; every path rereads it |
| Stale version | CAS affects 0 rows |
| Unknown `COMMIT` of set | Section 2.2 |
| Unknown `COMMIT` of a domain operation racing the hold | Read-only reconciliation decides what committed. Nothing committed and held: no re-drive. Committed: it preceded the hold; escalate |
| Setter times out before `COMMIT` is sent | Proves only that **this** transaction did not set the hold, not that the Worker is not held: another setter may have set it. In a new transaction take the same exclusive Worker lock, then read, and report only what was read. Until that read succeeds the state is unknown to the operator. No unbounded automatic retry; a repeat is an operator decision after the read. If no read succeeds the landed writer reports `HOLD_STATE_UNKNOWN`. A timeout at or after `COMMIT` is an unknown `COMMIT` (section 2.2) |

**Availability (Q10):** non-terminal Jobs of a held Worker stay `RUNNING` and their GPUs stay allocated until authorized remediation, including Jobs outside the suspect window. Alert and escalate to TV1; nothing releases them automatically. The Manager source logs the warnings of section 3.2.2; routing them to an alert, and the timings, are TV1's and `PENDING_PARAMS`.

## 5. Native tests and evidence (no FEN ID accepted)

This section is the acceptance scope. A status stays `NOT_RUN`, `PARTIAL` or `BLOCKED` until TV1 records an acceptance; a green CI run or a source reading is not one.

- `PARTIAL`: a landed test covers part or all of the text of the ID. It is evidence, not acceptance.
- `NOT_RUN`: TV3 found no landed test for what the ID asks.
- `BLOCKED`: needs something on HOLD.

Two sessions, real PostgreSQL, native runtime logins, deterministic barriers, no sleeps as proof.

### 5.0 Landed evidence by revision

Counts in the third column are the authors' own reports. The last column is what the post-merge CI of `main` `3ea983c` ([run 48447721068](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/48447721068), SUCCESS) shows for those files in its log, read by TV3.

| Source (PR head, merge) | Test files and scope | Author's record | On `3ea983c` |
|---|---|---|---|
| #176 (merge `a5a1e12`) | `test_worker_security_hold_postgres.py`: schema, guard, grants, downgrade | TV2, in #176 | 76 passed |
| #180 (merge `a578663`) | `test_worker_security_hold_writer_postgres.py`: set-hold writer and key writer | writer-level | 63 passed |
| #182 (merge `1bf7fe9`) | `test_job_purge_postgres.py`: purge provider under its native login | TV2, section 3.4 | 89 passed |
| #187 (merge `a2bf38c`) | `test_domain_fence_allocation_postgres.py`: allocation and Listing discovery | TV2, `TV2_DOMAIN_FENCE_SLICE1.md` | 16 passed |
| #191 (`bf2040e`, `145fbdd`; [CI](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/48122059803)) | `test_domain_fence_settlement_postgres.py`, `test_domain_fence_ingress_postgres.py`: `T1`, `T2`, housekeeping, fallback, discovery, ingress at provider level | TV2, `TV2_DOMAIN_FENCE_SLICE2.md` | 50 and 4 passed |
| #192 (`d8043fb`, `ef68470`; [CI](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/48122074597)) | `test_domain_fence_repair_postgres.py`: repair claim and discovery | TV2: 178 with related files | 16 passed |
| #201 (`822f234`, `a6a9672`; [CI](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/48198779102)) | `test_domain_fence_outbox_claim_postgres.py`: split claim and suppression | TV2: 134 focused and regression | 55 passed |
| #202 (`a8450b8`, `5edc728`; [CI](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/48251247029)) | `test_domain_fence_stress_postgres.py`: seven fenced paths, each against the hold setter and `rotate` on one Worker, in a bounded number of rounds; a killed setter; a killed shared holder on allocation, `open_intent`, Outbox claim, repair claim | TV2: 13 passed in 7 runs; its 20-file regression had 1 failure in this new file, fixed, and was not rerun in full | 13 passed |
| #111 (`a576450`, `3ea983c`) | `test_manager_domain_fence_cross_path_postgres.py`: one bounded round that also includes retention purge, Outbox retry and suppression, one Worker per path; it calls the providers, not the Manager owners. Consumer unit tests: `test_manager_job_purge_runtime.py`, `test_manager_outbox_claim_runtime.py`, `test_manager_outbox_repair_runtime.py`, `test_manager_finalization_outcome_owner.py`, `test_manager_ownership_boundary.py` | Agent C / TV1, in #111 | cross-path 5 passed, purge runtime 12 passed; other files not counted here |

**Limits.** #202 is a bounded search: it is not proof of absence of deadlock and not full FEN-DB-12 or FEN-DB-14; it excludes the retention purge, key operations against GA-6 rejection, readiness and production parameters. The #111 round adds the purge but proves no absence of deadlock either. Nothing here shows end-to-end behaviour across API, Manager, Simulator and database under a hold.

**Independent re-execution by TV3** exists only for earlier heads: #191 at `6fa9c8f` merged with `a2bf38c` ([48 passed in the fence file](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/191#issuecomment-7521542695)) and #192 at `160cd07` merged with `a2bf38c` ([178 passed](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/192#issuecomment-7521543712)). Neither is the landed head. TV3 did not re-run #201, #202 or the native tests of #111 ([its #111 review](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/111#issuecomment-7561292801) at `e777eae` relied on CI for PostgreSQL).

### 5.1 TV2

TV3 checked each `PARTIAL` of FEN-DB-01 to -20 and FEN-SEC-05 by reading the body of the tests named in the last column; the reading is not a new execution and not acceptance. File tags (all under `backend/tests/`): HOLD `test_worker_security_hold_postgres.py`; WRITER `test_worker_security_hold_writer_postgres.py`; ALLOC `test_domain_fence_allocation_postgres.py`; SETTLE `test_domain_fence_settlement_postgres.py`; INGRESS `test_domain_fence_ingress_postgres.py`; CLAIM `test_domain_fence_outbox_claim_postgres.py`; REPAIR `test_domain_fence_repair_postgres.py`; STRESS `test_domain_fence_stress_postgres.py`; CROSS `test_manager_domain_fence_cross_path_postgres.py`; PURGE `test_job_purge_postgres.py`; CONSUMER `test_manager_outbox_claim_runtime.py` (unit, no PostgreSQL).

| ID | Test | Status | Evidence and gap |
|---|---|---|---|
| FEN-DB-01 | Upgrade from fresh and populated databases; defaults; single Alembic head | `PARTIAL` | #176. HOLD: `test_upgrade_of_a_populated_database_leaves_every_worker_clear`, `test_the_revision_is_the_single_head_and_every_earlier_one_names_it`. Not shown: a separate assertion of the defaults on a database built fresh |
| FEN-DB-02 | Guard: `INSERT` accepts only false/NULL/0; on `UPDATE` only the set edge succeeds; `true -> false`, version skip or decrease, re-stamping refused | `PARTIAL` | #176. HOLD: `test_set_is_the_one_edge_and_stores_database_time`, `test_the_owner_cannot_change_a_clear_fence_in_any_other_way`, `test_the_owner_cannot_leave_or_rewrite_a_held_fence`, `test_a_new_worker_can_only_be_clear`. Statements run as the owner; the login edges are in WRITER `test_every_edge_other_than_the_set_is_refused_once_held` |
| FEN-DB-03 | Least privilege, the exact column matrix: API `INSERT` and `UPDATE` and Manager writes `42501`; provisioning login limited to the three columns; Manager cannot lock the Worker row | `PARTIAL` | #176. HOLD: `test_the_fence_grants_are_exact`, `test_nobody_else_reaches_the_fence`, `test_the_runtime_reads_work_and_the_provisioning_login_sets_the_hold`. Not shown: API and Manager refusals through their native logins (these cases act as the group roles) |
| FEN-DB-04 | Downgrade refuses while any `security_hold_version > 0`, also against a concurrent set | `PARTIAL` | #176. HOLD: `test_downgrade_refuses_once_a_hold_was_ever_set`, `test_downgrade_waits_for_a_set_in_progress_and_then_refuses`. The concurrent set is the SQL statement, not the writer |
| FEN-DB-05 | Set vs set; stale version | `PARTIAL` | #176, #180. HOLD: `test_a_second_setter_waits_and_then_writes_nothing` (statement). WRITER: `test_a_second_call_reports_the_hold_and_changes_nothing`, `test_a_stale_version_and_an_unknown_worker_write_nothing`. Not shown: two concurrent calls of the actual writer |
| FEN-DB-06 | Set vs allocation, both orders | `PARTIAL` | #187. ALLOC: `test_an_allocation_queued_behind_the_uncommitted_setter_reads_the_committed_hold`, `test_a_setter_queued_behind_the_allocation_commits_after_it`. Provider level, not through the Manager process |
| FEN-DB-07 | Set vs `finalize_one`, both orders, including the aggregate insert | `PARTIAL` | #191, provider level. SETTLE, case `finalize_one`: `test_a_call_queued_behind_the_uncommitted_setter_reads_the_committed_hold`, `test_a_setter_queued_behind_the_call_commits_after_it`. The held order asserts the aggregate unchanged; the other order asserts only the `Finalized` outcome, not the aggregate row |
| FEN-DB-08 | Set vs `deadline_fallback`, both orders, at and after the deadline | `PARTIAL` | #191, provider level; no Manager caller. SETTLE, case `deadline_fallback`: the two tests named for FEN-DB-07 (deadline already passed), and `test_a_held_fallback_before_its_deadline_answers_the_hold`. Not shown: the exact deadline instant; both orders before the deadline |
| FEN-DB-09 | Set vs terminal housekeeping and the GA-6 seam (no durable rejection), both orders | `PARTIAL` | housekeeping: #191, SETTLE case `settle_terminal_pending` of the two tests named for FEN-DB-07. GA-6 seam half `BLOCKED` (HOLD, no fence in `reject_candidate`) |
| FEN-DB-10 | Set vs first claim, retry claim, suppression and repair claim, both orders; counters unchanged when held; ACK and finish still recorded | `PARTIAL` | #201, #192. CLAIM: `test_a_held_worker_gets_no_claim_and_no_suppression`, `test_a_claim_queued_behind_the_uncommitted_setter_reads_the_committed_hold`, `test_a_setter_queued_behind_the_claim_commits_after_it`, `test_a_claim_taken_before_the_hold_is_still_settled_while_held`. REPAIR: `test_a_held_worker_gets_no_repair_claim_and_nothing_is_written`, `test_a_claim_queued_behind_the_uncommitted_setter_reads_the_committed_hold`, `test_a_setter_queued_behind_the_claim_commits_after_it`, `test_finishing_a_claim_taken_before_the_hold_is_not_fenced_and_does_not_wait`. Not shown: both commit orders for the retry claim and for suppression (only held-first) |
| FEN-DB-11 | Ingress around set: on time stored and never settled; late refused | `PARTIAL` | #191. INGRESS: `test_an_on_time_receipt_is_stored_and_never_settled_while_held`, `test_a_late_receipt_is_refused_while_held_and_the_deadline_does_not_move`. Provider level; the HTTP callback route is not exercised |
| FEN-DB-12 | Unknown `COMMIT` of set, both durable results; killed setter and killed shared holder | `PARTIAL` | #202, #180. STRESS: `test_a_setter_killed_before_its_commit_sets_nothing_and_a_queued_path_goes_through`, `test_a_path_killed_while_it_holds_the_shared_worker_lock_lets_the_setter_through_and_writes_nothing` (allocation, `open_intent`, Outbox claim, repair claim). WRITER: `test_a_lost_commit_answer_is_exit_3_unless_the_read_back_proves_the_hold` (durable result, failure injected in process). Not shown: the other holder paths killed |
| FEN-DB-13 | Restart: new engine and process see the hold on every path | `PARTIAL` | new engine only: ALLOC `test_a_new_engine_sees_the_hold_on_allocation_and_discovery`; SETTLE `test_a_new_engine_and_a_new_process_see_the_hold` (despite its name it creates a new engine, no new process); CLAIM and REPAIR `test_a_new_engine_sees_the_hold`. Not shown: any new process or Manager restart; the purge path |
| FEN-DB-14 | Concurrency stress of set, key writers and all domain paths: no `40P01` | `PARTIAL` | #202, #111, with the limits of 5.0. STRESS: `test_a_path_a_setter_and_a_key_writer_on_one_worker_never_deadlock`, `test_every_path_runs_at_once_against_its_own_setter_and_key_writer`. CROSS: `test_set_key_writers_and_all_fenced_manager_paths_complete_without_deadlock`. A bounded search over providers; not proof of absence of deadlock |
| FEN-DB-15 | Gate B: set before `T1`, between `T1` and `T2`, after `T2`; refused `NO_EFFECT`; unknown `T2` `COMMIT` | `PARTIAL` | #191, provider level. SETTLE: `test_a_held_worker_gets_no_settlement_effect` (set before `T1`, and between `T1` and `T2` with `NO_EFFECT`), `test_a_setter_queued_behind_the_call_commits_after_it` (set after `T2`), `test_a_durable_held_closure_is_confirmed_in_the_slot_and_only_its_owner_acknowledges_it`, `test_a_held_closure_that_never_committed_is_not_acknowledged_and_is_tightened`. The unknown `COMMIT` tested is that of the held closure only |
| FEN-DB-16 | Readiness expects the new revision and privilege matrix and fails closed on a lagging database | `NOT_RUN` | #176 landed the readiness checks; TV3 mapped no test to this ID |
| FEN-DB-17 | Set vs retention purge, both orders, including the delete guard; held Worker keeps the whole graph; another Worker is still purged; a cleanup that is not `READ COMMITTED` is refused | `PARTIAL` | #176, #182, #111. HOLD: `test_a_held_worker_keeps_its_jobs_and_another_worker_does_not`, `test_a_cleanup_that_waited_behind_the_setter_deletes_nothing`. PURGE: `test_a_held_worker_keeps_its_job_without_the_delete_being_sent`, `test_order_a_a_purge_queued_behind_the_uncommitted_setter_reads_the_committed_hold`, `test_order_b_a_purge_holding_the_shared_lock_commits_before_the_setter`, `test_order_c_a_purge_login_with_an_older_snapshot_cannot_delete`, `test_order_d_a_hold_in_progress_on_one_worker_does_not_block_another`. The hold is set by test SQL, not the writer; the whole retained graph is not compared row by row |
| FEN-DB-18 | Outbox per candidate: no HTTP before a known claim `COMMIT`; unknown `COMMIT` sends nothing; scan stays bounded | `PARTIAL` | #201, #111. CLAIM: `test_an_unknown_commit_hands_out_nothing_and_is_not_repeated`, `test_held_workers_are_passed_over_before_the_bound`. CONSUMER: `test_outbox_candidate_owner_never_returns_http_authority_for_claim_faults`, `test_outbox_candidate_owner_bounds_scan_alerts_hold_and_stops_at_first_claim`. Not shown: a real database and a real HTTP send in one test |
| FEN-DB-19 | Set vs key register, rotate, complete/abort and retire, both orders, with the outcomes of section 3.2.1; the fence columns are unchanged by every key operation | `PARTIAL` | #180; the tests state they are not acceptance of this ID. WRITER: `test_a_set_waits_for_an_actual_key_writer_that_is_about_to_commit_and_then_holds`, `test_an_actual_key_writer_waits_for_a_set_that_has_not_committed_and_then_runs_under_the_hold` (register and retire, both orders), `test_a_held_worker_still_registers_rotates_and_completes_but_not_a_third_key`, `test_a_held_worker_refuses_to_retire_its_key_under_a_running_job_and_retires_it_otherwise`. Not shown: abort; both commit orders for rotate and complete |
| FEN-DB-20 | The uncommitted `UPDATE` of the setter does not block the foreign-key checks of finalization; the writer holds no `FOR UPDATE` row lock | `PARTIAL` | #176, #180. HOLD: `test_an_uncommitted_set_does_not_block_rows_that_reference_the_worker`. WRITER: `test_the_open_writer_holds_only_the_exclusive_worker_lock_and_blocks_no_referencing_row`. They insert a Listing and a key row while the set is open; no finalization insert is run |

FEN-DB-01 and -04 also cover the refusals of section 6 (wrong parent, extra head, drifted privileges, connected Manager, shadowed `search_path`, lock timeout), each with no partial change.

TV2 owns FEN-DB-01 to -20 (FINAL-04).

### 5.2 TV3

| ID | Test | Status | Evidence and gap |
|---|---|---|---|
| FEN-SEC-01 | On every effect path a held Worker leaves Job, attempt, Allocation, Listing counter, Inbox row and bytes, signed results, keys, contribution and aggregate unchanged | `PARTIAL` | per-path assertions in #187, #191, #192, #201; not every listed item on every path |
| FEN-SEC-02 | A valid signature on an on-time held receipt is not accepted; no rejection, penalty or `WORKER_FAULT` | `PARTIAL` | #191 at persistence level; through ingress and the Manager together `NOT_RUN` |
| FEN-SEC-03 | Another Worker proceeds normally; no discovery starvation | `PARTIAL` | #187, #191, #192, #201; #111 round |
| FEN-SEC-04 | A fresh valid G1 `SignerReadiness` does not override the hold | `PARTIAL` | #187, allocation |
| FEN-SEC-05 | K2 registration allowed while held; K1 retirement refused with a `RUNNING` Job | `PARTIAL` | #180. WRITER: `test_a_held_worker_still_registers_rotates_and_completes_but_not_a_third_key` (K2 registered while held), `test_a_held_worker_refuses_to_retire_its_key_under_a_running_job_and_retires_it_otherwise`. Not shown: K1 retirement refused while K2 is also active (the refusal case has one key) |
| FEN-SEC-06 | Typed outcomes, logs and DTOs expose no key, signature, envelope, credential or fence column | `NOT_RUN` | #111 unit tests check some fixed warning texts only |
| FEN-SEC-07 | Inventory: every path that writes or deletes Job, Allocation or Inbox state is in the matrix | `NOT_RUN` | - |

TV4: race and acceptance with the real Scheduler. TV5: signer quiesce compatibility. TV1: runtime handling of `SecurityHeld` (landed in source in #111, section 3.2.2; acceptance not recorded).

## 6. Delivery constraints

- Migration order (TV2), one head, each earlier revision naming the new head explicitly:
  1. `0011_worker_key_raw_unique` (`KL-D04-UNIQUE-01`; #169, landed `2e13170`);
  2. `0012`: provisioning role grants and key guard (#172, landed `cc6f0a0`);
  3. `0013_worker_security_hold` (#176, landed `a5a1e12`, schema only), which moves the readiness grant delta and adds the new guard to the mandatory list of the probe;
  4. `0014_gate_b_recovery` and then `0015_job_purge` (#182), still the single head on `main` `3ea983c`.
- Fenced code landed on `main`, in order, with no further migration or grant: #187 (`a2bf38c`, allocation and Listing discovery), #191 (`145fbdd`, settlement, housekeeping, fallback and discovery), #192 (`ef68470`, repair claim and discovery), #201 (`a6a9672`, split Outbox claim), #202 (`5edc728`, tests only), #111 (`3ea983c`, Manager composition). Not landed: #203 (Draft).
- Numbering `0010` to `0013` with a single head, and readiness and downgrade guards, are accepted (FINAL-04).
- Upgrade preconditions, **landed in #176** (TV2; the migration refuses, with no partial change): live connection only; exact parent `0012`; one approved head; `search_path` resolving to `public`, temporary shadowing included; every lock wait bounded (the session `lock_timeout`, or `10s`); exact roles, runtime and provisioning privileges, the provisioning ones also as ACL entries; the global `UNIQUE` of `0011` and the key guard of `0012` by the rollout probe's own checks; the `fn_jobs_guard_delete` body of `0010`; no connected `gpm_manager_app`; privileges read back before commit.
- Downgrade, **landed in #176**: `READ COMMITTED`; same `search_path` and lock bounds; `ACCESS EXCLUSIVE` on `workers` before any hold is read; refuses while a `gpm_manager_app` login is connected and while any `security_hold_version > 0`; restores the `0010` delete guard and removes the grants, trigger, checks and columns. A setter queued behind the downgrade finds the columns gone. With lift on HOLD, one set hold ends downgrade.
- Quiescence is a mandatory operator precondition: every Manager binary without the fence is stopped and cannot reconnect until both the revision and the fenced code are deployed. The `pg_stat_activity` check reads once and serializes nothing; there is no business-effect trigger (Q7), so the database does not stop an older Manager from settling, releasing or sending for a held Worker.
- Requirements of `DEC-P2B-PROVISION-FENCE-LANDING-12` ([#159 comment 7441786859](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7441786859)) (owner TV2, not TV3 decisions), all **landed in #176**, read by TV3 in the migration, `rollout_readiness.py` and the native tests; TV3 did not re-run them:
  - R176-02: the preflight refuses a missing or wrong `0011` global `UNIQUE` and a missing or drifted `0012` provisioning guard before any change.
  - R176-03: readiness checks the type, nullability and default of the three columns, their three `CHECK` definitions, the guard fingerprint and the provisioning grants of `0012` plus `0013`, and fails closed. It is targeted, not a schema auditor.
  - R176-04: upgrade and downgrade exclude a connected Manager login, bound lock waits and take `ACCESS EXCLUSIVE` before any hold history is read; downgrade is refused once any hold exists. `pg_stat_activity` is a point-in-time check, never proof against a reconnect.
- `0013` is schema only: the migration alone is not claimed to prevent any allocation, finalization, fallback or Outbox business effect.
- The retention purge identity of `DEC-P2B-CLOSEOUT-15` ([#159 comment 7461135961](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7461135961)) is **not** part of `0010` to `0013`: its grants are `0015` (#182). Applying `0015` to a deployment is not authorized.
- Protection starts only when schema **and** fenced code are both deployed. Older binaries ignore the fence. Do not claim an incident hold works before every effect path is fenced and the native tests pass. Landed source meets neither the deployment condition nor acceptance.
- The change of `0013` updated `rollout_readiness`, the ORM model, Database Design §9 and §11, and the TV3 contract KL-15 and KL-25 (read as landed). The ADR-006 retention addendum landed separately in #173 and precedes any retention implementation (FINAL-04). Older binaries must not run once the fence is applied.

## 7. Resolved by TV1 7430402200

| Q | Decision | Here |
|---|---|---|
| 1 | Lift on HOLD; held evidence needs a safe disposition first | 2.3 |
| 2 | Suspend purge of a held Worker's evidence; prove the purge/hold race; no retroactive restore | 3.4 |
| 3 | Deadline unchanged; late ingress refused | 3.2 |
| 4 | Submit stays `QUEUED`; allocation blocked | 3.2 |
| 5 | First, retry, repair claims and suppression blocked; Worker-first per candidate; no try-lock exception; ACK and finish recorded | 3.2, 3.3 |
| 6 | API keeps `SELECT`; no DTO exposure | 2.1 |
| 7 | Transition guard, least privilege, transaction checks; no business-effect triggers | 1.2 |
| 8 | Fence follows the Job's Worker | 3.1 |
| 9 | Incident record outside the database | 1.3 |
| 10 | GPUs held until authorized remediation; alert TV1 | 4 |

## 8. Open points

FINAL-04 decided the former questions on the `INSERT` guard, row locks, FEN-DB-19, ADR-006, KL-15 and `fn_jobs_guard_delete`. Still open:

1. **TV2:** slices 1, 2, 3a, 3b and 4 (#187, #191, #192, #201, #202) are landed. Open: removal of the legacy `OutboxDelivery.claim_one` (#203, Draft); the `PARTIAL` and `NOT_RUN` items of section 5.1.
2. **TV3:** the set-hold writer and `set-hold` CLI are on `main` (#180). `N-13` is `BLOCKED` in its rejection half and full `N-14` is `NOT_RUN`: they need the GA-6 reject path (HOLD), not a fixture. FEN-SEC is not accepted and -06 and -07 are `NOT_RUN` (section 5.2); no TV3 record yet confirms the claim precedence of #201 or the reading of the #202 results.
3. **TV1 / Agent C:** the finding of section 9; no Manager caller for deadline fallback or terminal housekeeping (section 3.2.2); real provisioning of `gpm_purge_app` and other logins, timeouts and bounds (`PENDING_PARAMS`), alert routing, an authorized deployed runtime, integrated acceptance and activation.
4. Retention scope: FINAL-04 holds the whole Job graph of a held Worker. A Job of another Worker naming a held Worker's key is not held. Unbound rejected Inbox rows and audit events keep their own TTL.

## 9. Open findings after #111

### 9.1 P1: a `finalize_one` failure before `COMMIT` leaves the `FINALIZE` intent `OPEN`

**State on 2026-12-11: fix proposed in #207, not landed.** [#207](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/207) (TV1) is Draft / HOLD, waiting for independent review and landing: source head `5f54dfc7d93fac4b0143d7bd88f8eca96eac7975`, tested merge `c174334fb76fe69f4a53c01de7d14441cf9ecc0a`, [Compose run 48554714228](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/48554714228) green (12 jobs succeeded, 5 skipped), and 173 native tests passed as reported by its author ([#207 comment 7587696257](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/207#issuecomment-7587696257)). As #207 describes it, the change closes the exact owned `OPEN` intent as `ROLLED_BACK` when cleanup proves that no database ownership is left unresolved, tracks the close-to-ACK ownership through cancellation, and does not retry the ACK blindly. **TV3 has not verified this fix and has done no FEN acceptance for it; recovery and lift remain on HOLD.**

**#207 narrows this finding; it does not remove every stuck slot.** It handles the pre-`COMMIT` failure when the exact close and its ACK both settle. The slot can still stay `OPEN` or `CLOSED` under the old `owner_instance`, with `open_intent` answering `FenceHeld`, when `T2` cleanup or the close cleanup is unresolved, when contention on the Listing lock outlasts the close, when the close `COMMIT` is unknown and not reconciled, or when the ACK is deferred or fails ([TV2 review](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/193#pullrequestreview-6285063506)). These cases fail closed; recovery and lift remain on HOLD.

The current cancellation follow-up is [TV1's re-review, #207 comment 7607324757](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/207#issuecomment-7607324757), which keeps #207 Draft / HOLD. Its R207-04 (P1 candidate) concerns an adjacent, already existing path, the attached rollback close (`FinalizeRolledBack`, `FenceWriteRolledBack`, `RejectedCandidate`): cancellation during that close or before its ACK is registered could orphan the closure. **This is derived from source reading, not a reproduced native failure**, and TV1 records that path as untested. The same comment asks for targeted checks of persistent Listing contention (R207-05) and of cancellation during the ACK itself (R207-06). Separately, [#212](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/212) (not landed) only clarifies the `close_rolled_back` docstring about what proves a rollback; it implements no recovery.

The analysis below is of `main`, not of #207; `backend/src/gpu_marketplace/manager/` at `main` `22b11da` is unchanged from the #111 merge `3ea983c` (PR head `a576450`). Raised by Codex ([thread](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/111#discussion_r4865312907)) and analysed by TV3 ([#111 comment 7577742346](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/111#issuecomment-7577742346)). **TV3's analysis is code reading only: not reproduced, no test run.**

Line numbers are those of `manager/composition.py` at `3ea983c`.

1. `T1` commits the intent `OPEN`. In `finalize`, `finalize_one` (`T2`) runs next. A failed begin or statement, a lock timeout `55P03` included, raises `DependencyUnavailable`; only a failure of the `COMMIT` itself becomes `CommitRolledBack` or `CommitUnknown`.
2. Lines 1543-1544 re-raise every error other than `FinalizationCommitOutcomeUnknown`. `close_rolled_back` is reached only from a returned result, so the intent is not closed.
3. The transient classifier (lines 1644-1650) lists `DependencyUnavailable`, but `InboxFinalizationCoordinator.run_once` (`manager/finalization.py`) calls `finalize` outside the `try` that uses it. The error leaves the poller.
4. A later `open_intent` carries a new `operation_id` and gets `FenceHeld` for the `OPEN` slot (`finalization_fence.py`). By this reading the valid receipt does not finalize and the allocation stays reserved; with recovery and lift on HOLD, TV3 found nothing that clears it.
5. The detached path (`reconcile_detached_finalization`, lines 1223-1224) returns `False` for such an error: the outcome stays unresolved and the intent is not closed.

Suggested direction, **not decided** (TV1 / TV2): treat `DependencyUnavailable` from `finalize_one` as no `COMMIT` attempted, close that exact intent with `close_rolled_back` and acknowledge it, keep an unresolved owner if the close cannot complete, then raise as today; with a native test that holds the Listing lock past `lock_timeout`. This document authorizes no code change, recovery or lift.
