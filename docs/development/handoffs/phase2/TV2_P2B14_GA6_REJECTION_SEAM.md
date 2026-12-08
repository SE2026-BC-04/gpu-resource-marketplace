# GA-6: rejection provenance and key-identity serialization seam (v0.5)

**Owner:** TV2 (persistence, write boundary, SQL and lock plan). TV3 owns the trusted assessment and the verifier-facing provenance contract. **Acceptance:** TV1.
**Status:** `SCOPED_SEAM_DESIGN_ACCEPTED` / `MINIMAL_CONTRACT_SYNC_AND_TEST_PREPARATION_AUTHORIZED` / `DURABLE_REJECTION_HOLD`. v0.2 was accepted as scoped design at `78e9aa8`; v0.3 records that decision and the contracts landed since. v0.4 synced to `main@37755ee` for landing preparation only (`SCOPED_SEAM_DESIGN_ACCEPTED`, `TEST_PREPARATION_ONLY`; durable rejection stays `DURABLE_REJECTION_HOLD`). v0.5 answers the TV1 targeted review of #140 (R140-01 to R140-05, comment 7461970036): the rejection is Worker-first, composed with the accepted incident fence of #171 (`TV3_INCIDENT_FENCE_DELTA.md`, `DEC-P2C-FENCE-FINAL-04`), and the key lifecycle policy follows `TV3_KEY_LIFECYCLE_PROVISIONING_CONTRACT.md` KL-15/17/18/20/25. **Change class:** L2.
**Authority:** `DEC-P2B-GA6-GA7-02` (#128 comment 7367753724), `DEC-P2C-GA6-SEAM-DIRECTION-01` (#128 comment 7368292051), `DEC-P2B-GA6-SEAM-ACCEPT-03` (#140 comment 7368891546), `DEC-P2C-GA6-ISSUANCE-CLOSEOUT-04` (#141 comment 7371079960) and `DEC-P2C-D03-S10-01` (#143 comment 7372707971). Read with `TV2_P2B14_FINALIZE_PREP.md`, `P2B_UOW_INTERFACES.md` (`B-IF-05`, `B-IF-07`, `B-IF-07A`), `database-design.md` section 11, `Phase_2C_v0.9.md` sections 6.6.2 to 6.6.5, and the Gate B design (#139).

No production code, migration, grant, role, trigger, signature, wire format, runtime wiring or numeric default changes here.

## 1. Pins

| Item | Value |
|---|---|
| `main` this version is synced to | the latest `main` at merge time (recorded with the PR report); v0.4 was `37755ee4a4c277903fed613920f69c2dec3bad48`, tree `e6a4a4b996d36e8c4089cf94038d1d18f5a7fa1b` (v0.3 was `3705c44b9a2ea6acc36a96e25d21c9701fe99ca3`, tree `d5ce18ebf5569af7f453aea691e5ccd81be5b2ea`) |
| `verifier_v1.py` / `trusted_snapshot_v1.py` / `wire_v1.py` blobs on it | `db1180dac18f` / `1c45340704c5` / `affd35f47224`. Only `verifier_v1.py` moved since v0.3 (`c24042f4a7d4`): it gained the registration-path key admission `admit_worker_public_key_v1`; the verification code this seam uses is unchanged |
| Trusted read provider (#136) | landed, `repositories/trusted_verification_read.py` |
| Assessment issuance (#141) | landed in `result_verification/trusted_snapshot_v1.py` |
| Gate B design (#139, v0.3) | landed, `TV2_GATE_B_FENCE_LEDGER_V03_DELTA.md` |
| Incident fence contract (#171, TV3) | `TV3_INCIDENT_FENCE_DELTA.md`, direction accepted by `DEC-P2C-FENCE-FINAL-04`; the document itself is on PR #171 and is not yet on `main`. Its section 3 (rules, matrix) is the authority for the lock order below. Only the schema (`0013`) is landed; no domain path reads the fence yet |
| Landed since v0.3 | #168 Gate B fence `0010`; #169 global `UNIQUE (public_key_raw)` `0011`; #172 provisioning role and key writer `0012` (`key_provisioning/service.py`); #176 Worker security hold `0013`; #175 cleanup consistency; #174 provider integration; TV3 `TV3_KEY_LIFECYCLE_PROVISIONING_CONTRACT.md` |
| v0.2 of this note, as accepted | `78e9aa8b5c1ab2a7ed46abc7befa1c50651e777c` |

## 2. What has to be true before a rejection is written

1. The code written is one the **actual verifier** answered during this very operation. Nothing the caller passes in is a source of the code: not the field, not the private issuer token, not the frozen dataclass.
2. Verification (parse, Ed25519) runs outside every lock, from one immutable snapshot and one key lookup (V-OUT).
3. Under the locks, the stored bytes, hash, binding, context and key facts are read again and equal the assessed ones.
4. Absence of a key is proven only if every writer of that key identity takes part in its serialization.
5. Anything stale, ambiguous, unavailable, timed out or contradictory writes no rejection and no `SYSTEM_FAULT`; the row stays `PENDING`.

## 3. Assessment: the landed TV3 contract (#141)

```
assess_rejection_v1(port, inbox_id, *, max_bytes, max_depth, report=None)
    -> VerifiedV1Receipt | RejectionAssessmentV1
KeyFactsV1(present, owner_worker_id, public_key_sha256)
```

TV2 imports these types and defines no second receipt or assessment. The verifier gains no dependency on repositories or Manager.

| Requirement of this seam | Landed field or rule |
|---|---|
| Exact immutable bytes and their hash | `envelope_raw`, `envelope_sha256`; revalidation compares the bytes |
| Identities from trusted rows | `inbox_id`, `result_id`, `job_id`, `attempt_id`, `worker_id`, `listing_id`, `received_at` (compared with the retained row) |
| The actually signed `key_id` | `signed_key_id`, derived by the verifier outside every lock; not parsed again under locks |
| Key facts used | `KeyFactsV1`: absent, or the owner Worker and SHA-256 of the raw public key; no raw-key field, no `retired_at` |
| One definitive code | `code: RejectionCodeV1`, the verifier's own; every fault propagates and yields no assessment |
| Operation-bound issuance and consumption | a value carrier, **not** a capability: the write boundary calls `assess_rejection_v1` itself, inside the operation, over the read port bound at composition; no public method accepts an assessment; it is consumed once and not retained |

## 4. Persistence seam (TV2)

```
FinalizationRepository(uow, max_bytes=, max_depth=, policy=, trusted_reads=)
    reject_candidate(job_id, rejected: RejectedV1Receipt)
```

`trusted_reads` is a `TrustedVerificationReadPortV1` bound once at trusted composition, never per call, with no default. The verifier is imported, not injected. Outcomes and expectations belong in `finalization_contract.py`. On `main` `reject_candidate` still refuses with `RejectionProvenanceBlocked`, and `DEFINITIVE_REJECTION_CODES` is pinned equal to the `RejectionCodeV1` values.

| Outcome | Meaning | Write |
|---|---|---|
| `Rejected(job_id, inbox_id, rejection_code)` | fresh verdict reproduced and revalidated | one Inbox row |
| `AlreadyDecidedNoop(job_id, inbox_id)` | the row is no longer `PENDING` | none |
| `AlreadyTerminalNoop(job_id)` | the Job is terminal with a consistent graph (Gate B `Q11`); housekeeping settles its rows | none |
| `BindingMismatchNoop(job_id)` | no such row for this Job, or an identity field of the carrier differs from the assessment | none |
| `SecurityHeld(job_id)` | the Job's Worker is held (incident fence, accepted #171 contract); the row stays `PENDING`, nothing is written, no `SYSTEM_FAULT`, and a hold is never turned into a rejection | none |
| `RejectionNotReproduced(job_id, inbox_id, reason)` | `FRESH_VERIFIED`, `CODE_DIFFERS`, `KEY_FACTS_CHANGED`, `KEY_BUSY`, `KEY_ABSENCE_NOT_PROVABLE` | none |
| `RejectRolledBack(expected, sqlstate)` | PostgreSQL proved the `COMMIT` failed | none |

Raised, never turned into a verdict: `TrustedReadUnavailableV1` and every `SignedV1VerificationFault` (unchanged), `SettlementInvariantBroken`, `DependencyUnavailable`, `CommitOutcomeUnknown(RejectExpectation)`. Nothing is retried inside the port. A carrier that is not exactly a `RejectedV1Receipt` is a `TypeError`. Each managed database operation of `reject_candidate` (locate read, assessment read, write) needs its own one-shot #123 report sink (`GB-R05`); `assess_rejection_v1` hands `report=` to its single port read only when one is given. How the write boundary obtains the sinks is decided with the implementation.

### 4.1 Operation

| Step | Locks | Action |
|---|---|---|
| 1. Locate | none, read-only | `job_id` equals the carrier's; the row exists and is bound to this Job, else `BindingMismatchNoop`. A terminal Job: `AlreadyTerminalNoop` (invariant fault if its graph is inconsistent). A settled row on a `RUNNING` Job: `AlreadyDecidedNoop`, or an invariant fault if it cannot be right, as in `finalize_one` |
| 2. Assess | none, no open transaction | `assess_rejection_v1` (section 3) |
| 3. Compare | none | verified: `FRESH_VERIFIED`. Identity fields compared one by one: `BindingMismatchNoop`. Code differs: `CODE_DIFFERS`. The carrier is not read again |
| 4. Write | Worker (shared, first), key identity (try, shared), Listing, Job, attempt, Inbox row | The order is: unlocked immutable locator (`jobs.worker_id`, `listing_id`, read in step 1), Worker `SHARED`, key try-lock `SHARED`, domain locks, then in later statements the authoritative fence read and the locator recheck. Held Worker, missing Worker row or unreadable fence: `SecurityHeld` or a fail-closed fault, nothing written. Locator differs under the locks: abort, nothing written. Key busy: no business write, outcome `KEY_BUSY` (section 7). Revalidate (4.2), then `state='REJECTED'`, `rejection_code` = the **assessment's** code, `processed_at` = one `clock_timestamp()` after the locks. No business effect |

No deadline test and no earlier-row ordering applies to a rejection. The Worker lock is the one lock the rejecter may wait for (it is shared, so it waits only for a setter or a key writer holding it exclusive); it never takes it after a key or domain lock.

### 4.2 Locked revalidation

| Fact | Compared with the assessment | Difference means |
|---|---|---|
| Job status; row state | `RUNNING`; `PENDING` | `AlreadyTerminalNoop`; `AlreadyDecidedNoop` |
| `original_envelope_raw` | the bytes themselves | `SettlementInvariantBroken("ASSESSED_EVIDENCE_DIFFERS")` |
| `sha256(locked bytes)` | equals the locked `envelope_sha256` and the assessed one | same fault |
| `result_id`, bound Job and attempt, `received_at` | equal | same fault |
| Job `worker_id`, `listing_id`; attempt of the Job | equal the assessed context | `SettlementInvariantBroken("ASSESSED_CONTEXT_DIFFERS")` |
| Key row looked up by the assessed `signed_key_id` alone (batch decision B3); the locked bytes are not parsed again | absent and `key.present` false; or present with `worker_id` equal to `key.owner_worker_id` and `sha256(public_key_raw)` equal to `key.public_key_sha256` | absent then present: `KEY_FACTS_CHANGED`. Present then absent or different: `SettlementInvariantBroken("KEY_FACTS_CONTRADICTORY")`. Registry unreadable: `DependencyUnavailable` |

`retired_at` is not a verification input (Phase 2C section 6.6.3) and is not compared; there is no sole-active-key requirement. All four codes take the same path.

## 5. Serialization

A `SELECT` that returns no row locks nothing, and `gpm_manager_app` holds only `SELECT` on `worker_public_keys`, so it cannot row-lock even an existing key. The D-18 Worker lock cannot cover absence by itself: `key_id` is the primary key across **all** Workers, so a registration under another Worker holds a different Worker lock and only the key-identity lock covers it. The Worker lock is the first lock of every path (accepted incident-fence contract, #171 section 3.1): the key-identity lock below is taken **after** it.

### 5.1 Namespace (accepted by `ACCEPT-03`; no writer SQL, migration or grant is authorized by it)

```sql
-- rejecter: first the Worker lock (shared), in its own earlier statement
SELECT pg_advisory_xact_lock_shared(hashtextextended('gpm:worker-key:' || :worker_id, 0));
-- rejecter: then the key-identity try-lock, never waiting
SELECT pg_try_advisory_xact_lock_shared(hashtext('gpm:worker-key-id'), hashtext(:key_id));
-- registry writer, after the D-18 Worker lock, before touching the row
SELECT pg_advisory_xact_lock(hashtext('gpm:worker-key-id'), hashtext(:key_id));
```

- `:key_id` is the canonical lowercase UUID text of the **signed** key id (`signed_key_id` of the assessment), whatever Worker the payload claims.
- The two-integer advisory space is disjoint from the single-`bigint` space the D-18 Worker lock uses, so the namespaces cannot collide. A 32-bit collision between two key ids only causes a false `KEY_BUSY` or a short writer wait.
- Executable by `PUBLIC`: no grant change.
- The key is read by a **later** statement, so under `READ COMMITTED` it sees every registration committed before the lock was granted.
- **The rejecter never waits for this key-identity lock.** `false` abandons the transaction with no write. This adds no wait edge into the key-identity level, and under Gate B it gives the positive rollback proof `Abandoned` instead of a lock timeout, which `Q6` would leave unresolved. The preceding Worker lock is a different matter: the rejecter may wait there, behind a setter or key writer of the same Worker (section 5.4). A registration of the job's own Worker is therefore met at the Worker lock; only a registration of the claimed key under another Worker reaches the key try-lock and answers `KEY_BUSY`.
- **Single-key protocol:** a transaction takes at most one key-identity lock. Registration of K2 and retirement of K1 are already separate steps (Phase 2C section 6.6.5 item 6).

### 5.2 Total order and lock matrix (accepted)

`Worker advisory → key-identity advisory → Listing → Job → attempt → allocation → Inbox → contribution → aggregate`. Every path takes the Worker lock first; none takes the Worker lock after a key or domain lock, or a key lock after a domain row lock, and there is no try-lock exception for the Worker lock (#171 rule 6). The Worker id comes from an unlocked locator of the immutable `jobs.worker_id` and is rechecked after the row locks.

| Path | Worker advisory | Key advisory | Listing | Job | attempt / allocation | Inbox | key row |
|---|---|---|---|---|---|---|---|
| `TX-ALLOCATE` | shared | none | row | row | insert | none | read; FK none |
| Key registration | exclusive | exclusive | none | none | none | none | insert |
| Key retirement (`retired_at`) | exclusive, first | exclusive, second (KL-15) | none | none | none | none | update; refused with a `RUNNING` Job (KL-17) |
| Key deletion or identity repair | no such path: registry facts are immutable and no identity may delete a key (KL-03, KL-06, KL-20, KL-21) | | | | | | |
| Set-hold (incident fence, `0013` schema only) | exclusive | none | none | none | none | none | `workers` row by `UPDATE` |
| GA-6 rejection write (Gate B `T2`) | shared, first | try shared | `FOR UPDATE` | `FOR UPDATE` | `T2`: attempt | `FOR UPDATE`, update | plain read |
| `finalize_one` | none today; shared once fenced (#171 section 3.2, KL-15) | none | `FOR UPDATE` | `FOR UPDATE` | allocation | `FOR UPDATE` | FK `KEY SHARE` on insert of the signed result |
| Gate B `T1` (intent creation) | shared, first; reads the authoritative fence in a later statement; held: no intent is opened (#171 section 3.5) | none | row | row | attempt | as #139 | none |
| Gate B `T2` of another kind (finalize, fallback) | shared, first (fenced paths of #171, not this seam) | none | row | row | attempt | as #139 | none |
| Gate B housekeeping without a business effect: acknowledgement, `ROLLED_BACK` closure, tightening to `UNRESOLVED` | none (separate lock contract, allowed while held, #171 section 3.2) | none | row | row | attempt | as #139 | none |
| Lift | on hold (no path exists) | | | | | | |
| `settle_terminal_pending`, `deadline_fallback` | none today; shared once fenced (#171 section 3.2, KL-15) | none | row | row | as today | as today | none |
| Ingress and Gate B slot housekeeping | none, also once fenced | none | row | row | as today | as today | none |

There is no key deletion. If one were ever authorized it would be its own transaction (Worker lock, then key lock, then the row) and never part of a Job purge, which would take a key lock after domain locks.

### 5.3 Commit orders

| Order | Result |
|---|---|
| Registration committed before the assessment | the assessment sees the key; no `UNKNOWN_KEY` |
| Registration committed between assessment and the rejecter's lock | locked read finds the row: `KEY_FACTS_CHANGED`, no write |
| Registration of the job's own Worker in flight | the rejecter waits at the Worker lock; after the commit it proceeds from fresh facts (`KEY_FACTS_CHANGED`), after a rollback it may write the verdict |
| Registration of the claimed key under another Worker holds the key lock | rejecter gets `false` at the key try-lock: `KEY_BUSY`, no write; a later cycle assesses again |
| Hold committed before the rejecter's fence read (setter holds the Worker lock exclusive) | the rejecter waits at the Worker lock, then reads the committed hold: `SecurityHeld`, nothing written |
| Rejecter holds the Worker lock shared first | the setter waits; the rejection linearizes first and stays, then the hold applies to what remains; a hold never undoes it |
| Rejecter holds the lock first | registration waits; the rejection linearizes first and stays |
| Registration rolls back | a later cycle may reproduce `UNKNOWN_KEY` |
| Rejection rolls back or its `COMMIT` is unknown | registration proceeds; the rejection follows `B-IF-07A` / Gate B reconciliation, never a blind re-drive |

A receipt rejected as `UNKNOWN_KEY` stays rejected if its key is registered later. Provisioning must register a key before a Simulator signs with it.

### 5.4 Deadlock analysis

- Every path takes a subsequence of the total order, so row and advisory waits cannot form a cycle.
- The rejecter waits on at most one advisory lock, the Worker lock it takes first (shared), and never on the key-identity lock (try). A writer waits only on advisory locks and on implicit row locks of its own insert (`FOR KEY SHARE` on its `workers` row); no `src` path on `main` row-locks `workers` today. This stops being true when the set-hold writer (#180) lands, so the analysis must be read again then.
- A writer holding the Worker lock exclusive makes the rejecter wait, and a rejecter holding it shared makes the writer wait. That is a single level and cannot cycle: the rejecter holds no key or domain lock while it waits for the Worker lock, because it takes the Worker lock first, and no path takes it later.
- `finalize_one` takes `KEY SHARE` on a key row late (foreign key). Retirement is a non-key update and does not conflict. A deletion would wait on it while holding advisory locks `finalize_one` never asks for.
- Two writers each hold one key lock; there is no key-to-key cycle.
- Tested now with raw statements: allocation, rotation and a rejection-shaped transaction (Worker shared, key try-lock, Listing) all finish in the proposed order; taking the Worker lock after a key lock produces `40P01`.

## 6. Writer and role audit; durability of the codes

| Writer | State at `main@37755ee` |
|---|---|
| Application code | one writer: `key_provisioning/service.py` (register, rotate, retire) under the exclusive Worker lock and the exclusive key-identity lock; no other statement in `backend/src` inserts, updates or deletes `worker_public_keys` |
| `gpm_provision_rw` (`0012`, NOLOGIN group) | writes: `INSERT` of a key and `UPDATE (retired_at)` only; reads (`0012`): the columns of `workers` and `jobs` the writer needs (`workers(id)`, `jobs(worker_id, status)`) and the key registry; the provisioning writer checks `current_user` and `session_user` itself (KL-35) |
| `gpm_api_rw` / `gpm_api_app`, `gpm_manager_rw` / `gpm_manager_app`, `PUBLIC` | no `INSERT`, `UPDATE`, `DELETE` or `TRUNCATE` (catalog and native refusal tests, `N-06`) |
| `SECURITY DEFINER` functions on the registry | none. `0014` (PR #177) adds the only two definer functions, `settlement_approve` and `settlement_apply`; their owner `gpm_recovery_owner` holds no write privilege on the registry (premise test) |
| Registry facts | globally unique `public_key_raw` (`0011`); admission of 32-byte keys with a registration self-check (`admit_worker_public_key_v1`, KL-07); immutability of key facts is enforced by the `0012` guard |
| Retention | no code deletes keys. Only `signed_results` restricts deletion, so a key named only by `PENDING` evidence can be deleted by the owner |
| Owner / migration login, seeds, manual repair, tests | unrestricted; the demo seed registers no key |

The key writer in the seam tests is still a test fixture. The actual provisioning writer under its own native login is exercised in `backend/tests/test_ga6_provisioning_writer_postgres.py`, against a rejection-shaped transaction, not against a rejection (`N-13`, `N-14`, section 10).

**Decided.** `ACCEPT-03` chooses the **writer contract (option A)** for the MVP: TV3 owns the provisioning and security policy, TV2 the native persistence evidence; no trigger or migration is added merely for this seam, and the guard-trigger alternative (B) is escalated only if A cannot prove safety. Every writer that changes a registry fact must really serialize, ordinary runtime identities must be refused natively, and offline owner or maintenance work needs an explicit policy. `DEC-P2C-D03-S10-01` adds a **dedicated provisioning identity**, separate from the runtime logins: TV3 leads the key lifecycle contract, TV2 implements role, grants, guard and native denial tests from it; real identities, credentials and production grants need their own authorization.

**Accepted key lifecycle policy** (`TV3_KEY_LIFECYCLE_PROVISIONING_CONTRACT.md` KL-15, KL-17, KL-18, KL-20, KL-25, with `DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01` and `DEC-P2C-RETENTION-KEY-LIFECYCLE-09`; this replaces the earlier proposal of #140 comment 7370362764):

- **Registration** under the Worker lock exclusive, then the key-identity lock exclusive. **Retirement** always takes the Worker lock exclusive first, then the retiring key's lock exclusive, and needs the Worker to have no `RUNNING` Job (KL-17); no key is ever deleted. There are two distinct retirements (`DEC-P2C-RETENTION-KEY-LIFECYCLE-09` D05):
  - **Completing or aborting a rotation** (two active keys): the active rows must be exactly the expected `{K1, K2}` (which proves ownership) and the operator attests the self-check of the exact kept key (KL-17, KL-18).
  - **Authorized sole-active-key decommissioning** (`retire` of the only active key): an intentional decommissioning of the signer by the authorized operator after quiesce and drain. A new retirement then requires exactly that sole active key and no `RUNNING` Job; two active keys require complete or abort. With zero active keys G1 gives no proof, so allocation stays blocked, retired evidence is kept and no hold is lifted. A fresh G1 proof of possession is required before any subsequent allocation (KL-10, KL-16). The no-write `ALREADY_RETIRED` answer and the reconciliation of a lost `COMMIT` are not new retirements, and an attestation does not prove live possession of a key.
  - While an incident hold is set retirement is refused with a `RUNNING` Job; an emergency exception needs its own TV1 decision (KL-25).
- **No key deletion** by any runtime or provisioning identity (KL-03, KL-20, KL-21). A retired key is kept for historical verification, including a key named only by a `PENDING` Inbox row. The earlier wording that allowed deleting a retired key is withdrawn. The owner can still delete (the premise `N-07` shows it); that is the controlled offline maintenance procedure, with no runtime path.
- **Immutable registry facts:** `key_id`, `worker_id`, `public_key_raw` and `registered_at` never change; `retired_at` changes once from `NULL` to database time. A repair retires the row and registers a new key under a new `key_id`. The public key is also globally unique (`0011`).
- **Admission** of exactly 32 bytes, canonical `y`, not small-order, with a registration self-check (`admit_worker_public_key_v1`). It is not curve or subgroup validation and not the G1 proof of possession.
- **Dedicated provisioning identity:** the group `gpm_provision_rw` holds the grants (`0012`), the login `gpm_provision_app` is the exact expected identity of the writer, which checks `current_user` and `session_user` itself (KL-35). Real credentials and deployment need their own authorization.
- **Offline owner or maintenance work** is an explicit procedure that bypasses this contract and must take the locks of section 5; it never includes key deletion.

TV1 reports that TV3 confirms the final compatibility delta (#140 comment 7462300635, after R140-06 and R140-07).

**Durability: all four codes are on hold.**

| Code | Needs before it may be written |
|---|---|
| `UNKNOWN_KEY` | proven coverage of every writer of that key identity; until then an assessment answers `RejectionNotReproduced(KEY_ABSENCE_NOT_PROVABLE)` and writes nothing, with no configuration switch (no test covers that interim answer yet) |
| `INVALID_SIGNATURE`, `KEY_WORKER_MISMATCH`, `CONTEXT_MISMATCH` | demonstrated immutable key facts, deletion and repair restrictions, and valid Ed25519 key registration with provenance. `CONTEXT_MISMATCH` is not exempted until verifier precedence and the native locked predicates are proven (`CLOSEOUT-04`) |

A pending row that cannot be decided stays fail-closed and is escalated to TV1 with exact evidence: no timeout-based rejection, fallback or release (`CLOSEOUT-04`).

Rejected alternatives: `LOCK TABLE ... IN SHARE MODE` and `SELECT ... FOR SHARE` need privileges the Manager lacks; a placeholder row needs `INSERT`; `SERIALIZABLE` helps only if every writer uses it and the shared unit of work is `READ COMMITTED`; reading `pg_locks` for writers is check-then-act.

## 7. Composition with Gate B (#139: v0.2 as amended by the v0.3 delta)

State and reason names are those of v0.3; `Q` numbers and "v0.2" section numbers refer to the base design. A `T2` closure is `state='CLOSED'` with `closed_as`. A rejection leaves the Job `RUNNING`, so after a positively known closure (`COMMITTED` or `NO_EFFECT`) the owner acknowledges it (`CLOSED` to `IDLE`) in a separate transaction before another `T1` can open (v0.3 section 3).

- Steps 1 to 3 run before `T1`; `T1` records the assessment's code. `FRESH_VERIFIED`, `CODE_DIFFERS`, `BindingMismatchNoop` and assessment faults therefore open no intent (`Q14`). `T1` itself takes the Worker lock shared first and reads the authoritative fence in a later statement; a held Worker opens no new intent (`SecurityHeld` before any slot write, #171 section 3.5). That is intent creation. Acknowledgement of a positively known closure, the `ROLLED_BACK` closure and tightening to `UNRESOLVED` write no business row, take no Worker lock and stay allowed while held; they keep their own lock contract and are never blocked by the fence. A closure counts only when its `COMMIT` is known.
- `T2` takes the Worker lock shared first, then the key try lock, **before** Listing, Job and attempt. Gate B v0.3 amends v0.2 section 8 ("No advisory or Outbox lock") for `REJECT` only. A held Worker answers `SecurityHeld`: with a committed intent the closure is `CLOSED`, `NO_EFFECT` only on a positively committed closure with no business write (slot housekeeping needs no Worker lock, #171 section 3.2); without one, nothing was opened. When the try fails, the same `T2` continues in the lock order and commits only the `NO_EFFECT` closure (`KEY_BUSY`); `KEY_FACTS_CHANGED` closes the same way. An unknown outcome stays fenced.

| `T2` answer | Proposed slot result |
|---|---|
| `Rejected` | `CLOSED`, `COMMITTED` |
| `AlreadyDecidedNoop`, `AlreadyTerminalNoop` | `CLOSED`, `NO_EFFECT` (already listed in v0.2 section 5.2 step 5) |
| `KEY_BUSY`, `KEY_FACTS_CHANGED`, `SecurityHeld` | `CLOSED`, `NO_EFFECT` only on a positively committed closure with no business write. This is a live answer, not the lost `REJECT` of `Q9` |
| `ASSESSED_*` and `KEY_FACTS_CONTRADICTORY` faults | `UNRESOLVED`, `CONTRADICTION` |
| `DependencyUnavailable` (registry outage, lock or statement timeout) | `CLOSED`, `ROLLED_BACK` only with positive rollback proof (`Q6`); otherwise `OPEN` or `UNRESOLVED`, `ROLLBACK_UNPROVEN`: the row stays `PENDING` and the Job is fenced |

A lost `REJECT` whose fresh verdict differs is tightened to `UNRESOLVED`, `VERDICT_CHANGED` (`Q9`), which supersedes `B-IF-07A` Option A for an intent.

## 8. Earlier conflicts

| Conflict raised in v0.2 | Resolution |
|---|---|
| `B-IF-05` / `B-IF-07` allowed a rejection on a terminal Job | `ACCEPT-03`: a terminal Job uses housekeeping only (`Q11`). The superseded blocked test `test_a_rejection_is_allowed_on_a_terminal_job` is removed; `test_a_terminal_job_takes_no_rejection` stays |
| #139 section 8 excluded advisory locks | amended by Gate B v0.3 for `REJECT` (section 7) |
| `B-IF-05` listed neither `AlreadyTerminalNoop` nor `RejectionNotReproduced` | `ACCEPT-03` keeps the typed no-write outcomes and faults of section 4 |
| The read port could not forward the #123 report | resolved by #136 and #141: optional `report=` on the port, passed only when given |

## 9. Residuals

- **In-process hostility (GA-5).** The seam removes the caller's data as a source of the verdict. It does not defend against code in the Manager process that replaces the read provider or the verifier module.
- **A stored key that is not a curve point** is answered `INVALID_SIGNATURE` for a genuine receipt (verifier "KNOWN LIMITATION", unchanged on `main`). A durable rejection would make that permanent, so present-key durable rejection stays on hold. `CLOSEOUT-04` lets TV3 reclassify it as the existing key fault only where invalid key material is positively established, without a new cryptographic dependency; registration must refuse such keys.
- **Limits.** `trusted_reads` and the port must be configured with the same `max_bytes` / `max_depth`; neither can check the other.
- **Owner and superuser** can bypass every mechanism here.

## 10. Native PostgreSQL test plan

`backend/tests/test_finalization_rejection_seam_postgres.py` unless noted. The key writer in it is a **test fixture**, and so is the read provider of every case except `N-15`.

- `test_premise_*` pass today: fixtures, PostgreSQL, role and lock-order facts, and that the current port writes nothing. **Not** GA-6 acceptance. The key-lock premises (`N-02`, `N-05`) are isolated raw-statement premises about the key try-lock alone; the full Worker-first rejection is described by `N-16` (premise) and `N-17` (blocked).
- Everything else is a strict expected failure on `RejectionProvenanceBlocked`: **BLOCKED, never PASS**. The port refuses at its first line, so assertions after that call and their thread choreography have **not** been exercised against any implementation; the first implementation reviews each when it removes a mark.

| ID | Claim | Status |
|---|---|---|
| N-01 | each of the four codes comes from the real verifier; the current port writes nothing | PASS (premise) |
| N-02 | Manager login takes the key lock without a grant; rejecters share; a writer is excluded | PASS (premise) |
| N-03 | key and Worker namespaces are disjoint | PASS (premise) |
| N-04 | Manager cannot row-lock a key; a no-row read does not stop a registration | PASS (premise) |
| N-05 | try lock fails during a registration; a later read sees the commit | PASS (premise) |
| N-06 | no runtime role or `PUBLIC` can write the registry; native API and Manager refusal; no definer function that can write it | PASS (premise) |
| N-07 | coverage gap: owner writes without the lock; a key named only by pending evidence can be deleted | PASS (premise) |
| N-08 | proposed order completes; Worker-after-key deadlocks with `40P01` | PASS (premise, raw statements) |
| N-09 | four codes settle only their row; every swapped code; carrier on a verifiable row; no crypto under a transaction or lock | BLOCKED |
| N-10 | both commit orders, registration rollback, other-Worker registration | BLOCKED; durable `UNKNOWN_KEY` cases also wait for coverage |
| N-11 | rotation; stale bytes, context, key facts; settled row; terminal Job | BLOCKED |
| N-12 | read, integrity, drift, key and verifier faults; registry outage; failed, refused and lost `COMMIT` | BLOCKED |
| N-13 | the actual provisioning writer (`key_provisioning/service.py`, landed) under its own native login (`gpm_provision_app`), both orders against a real rejection | Writer half PASS (`test_ga6_provisioning_writer_postgres.py`: the writer accepts `gpm_provision_app` and refuses `gpm_manager_app`; both orders against a rejection-shaped transaction on the native Manager login, each lock wait observed by backend PID, lock identity and blocker). Other identities and the lifecycle identity semantics are not claimed here. The rejection half stays `BLOCKED` (no `reject_candidate`) |
| N-14 | backend killed while holding the key lock; saturation; Gate B `T1`/`T2` composition | Killed writer (both lock namespaces checked before and after, nothing committed), killed rejecter (Worker lock only, and both shared locks with the writer stopped at either), lock queue fairness on one Worker, lock budget, and connection cleanup of eight independent writers on `NullPool` PASS with the actual writer. This is not Manager saturation or pool acceptance: full Manager saturation, pool budget and a production pool, and Gate B `T1`/`T2` composition, are NOT_RUN |
| N-16 | Worker-first lock order: allocation, rotation and a rejection-shaped transaction finish; Worker after key deadlocks; a same-Worker registration is met at the Worker lock and a registration under another Worker at the key try-lock; the Job worker is immutable (so the locator is a hint) | PASS (premise, raw statements) |
| N-17 | incident fence: a held Worker yields `SecurityHeld` for each of the four codes, nothing written; Gate B `T1` of a held Worker opens no intent (housekeeping without a business effect stays allowed and is not blocked); both commit orders (hold first with the rejection queued behind the setter; rejection first with the setter queued, hold never undoes it); unreadable fence fails closed; a locator that differs under the locks aborts with no write | BLOCKED (strict expected failures; durable rejection and the fenced domain paths do not exist) |
| N-15 | the landed provider (#136) and `assess_rejection_v1` (#141) on the native Manager login give, for each of the four codes, bytes, hash, identities, `received_at` and key facts equal to the retained rows and registry, one `CLEAN` report, nothing written | PASS (premise) |

The eight earlier `BLOCKED_GA6` cases (four test functions) in `test_finalization_repository_contract_postgres.py` stay. At implementation their port construction needs a `trusted_reads` provider.

### Results

v0.2, local, Windows host, own disposable PostgreSQL 16.15 (`gpm-pg-test-ga6`, loopback 55447).

| Check | Tree | Result |
|---|---|---|
| `test_finalization_rejection_seam_postgres.py` | base `276a2fd` | `PASS` 20 (premises only); 40 strict expected failures, `BLOCKED` |
| `test_finalization_*.py`, `test_signed_v1_verifier.py`, `test_trusted_snapshot_v1.py` | base `276a2fd` | `PASS` 366; 48 expected failures, `BLOCKED` (the 40 above and 8 from #128) |
| The same files and `test_unit_of_work*.py` | local merge of `276a2fd` with `main@6077fba`, tree `360cb8bd7c43`, plus the new test file; not committed | `PASS` 621; 48 expected failures, `BLOCKED` |
| Full `pytest backend/tests tests`, CI | | `NOT_RUN` |
| GA-6 acceptance of any rejection behaviour | | `NOT_RUN` (`BLOCKED`) |

v0.3, after the ordinary merge of `main@2c2ef0c` (merge commit `f53ba65`) and the contract sync:

| Check | Tree | Result |
|---|---|---|
| Collection of the seam, finalization contract and TV3 assessment files | working tree | `PASS`: 215 tests collected (before the sync the seam file failed to import) |
| `test_ga6_assessment_red.py`, `test_deadline_fallback.py`, seam file without a database | working tree | 226 passed, 60 `NOT_RUN` (PostgreSQL) |
| `test_finalization_*.py`, `test_ga6_assessment_red.py`, `test_signed_v1_verifier.py`, `test_trusted_*.py`, `test_deadline_fallback*.py`, `test_unit_of_work*.py`, disposable PostgreSQL 16.15 | working tree before `N-15` | `PASS`: 987 passed, 47 strict expected failures (`BLOCKED`) |
| `N-15`; the same with a deliberately wrong key fingerprint in the assessment (reverted) | working tree | `PASS`: 4 passed; with the fault 3 failed, 1 passed (`UNKNOWN_KEY` has no key fact) |
| Full `pytest backend/tests tests` | working tree | `FAIL`: 4844 passed, 52 strict expected failures, 18 failed, all outside this change: 13 in `test_cd_delivery.py` and 3 in `test_cd_final_remediation.py` (Windows host), 2 browser E2E tests without frontend dependencies |
| CI | | `NOT_RUN` |

After the ordinary merge of `main@3705c44` (merge commit `5a85e83`):

| Check | Tree | Result |
|---|---|---|
| Full `pytest backend/tests tests`, disposable PostgreSQL 16.15, Windows host | merge `5a85e83` plus the contract sync in the working tree | `FAIL`: 5010 passed, 52 strict expected failures (`BLOCKED`), 18 failed, all outside this change: the same 13 and 3 CD tests (Windows host) and the 2 browser E2E tests, which stop because `frontend/node_modules` is not installed in this worktree |
| CI | | `NOT_RUN` |

v0.4, after the ordinary merge of `main@37755ee` (merge commit `ab193db`, tree and CI recorded in the PR report). Two test-side adjustments were needed and nothing was removed or weakened: the registry now refuses a reused public key (`0011`), so the registrar derives each key from its own `key_id` (`public_raw(key_id)`, as `test_finalization_repository_support.py` does after #169), and `FinalizationRepository` now needs `owner_instance` and `acknowledgement_capacity` (the seam fixture passes explicit values).

| Check | Tree | Result |
|---|---|---|
| `test_finalization_rejection_seam_postgres.py` and `test_finalization_repository_contract_postgres.py`, disposable PostgreSQL 16.15, Windows host | merge `ab193db` plus the two test-side adjustments | 86 passed (premises `N-01` to `N-08`, `N-15`, the unchanged contract cases); 47 strict expected failures (`BLOCKED`), none unexpectedly passing |
| `N-13`, `N-14` | at #140 | `NOT_RUN` |
| GA-6 acceptance of any rejection behaviour | | `NOT_RUN` (`BLOCKED`) |

v0.5, after the review of #140 (R140-01 to R140-05): the rejection tests follow the Worker-first contract. The premise of the lock order now takes the Worker lock first; the KEY_BUSY case uses a registration under another Worker; the test that expected a rotation holding the Worker lock not to block a rejection is replaced by its opposite (the rejection waits, then proceeds); `N-16` premises and the `N-17` strict expected failures are added. No assertion was weakened and no blocked test was removed.

| Check | Tree | Result |
|---|---|---|
| `test_finalization_rejection_seam_postgres.py` and `test_finalization_repository_contract_postgres.py`, disposable PostgreSQL 16.15, Windows host | the branch after the ordinary merge of `main@0537add` (includes #166, #173 and #175) | 89 passed (premises, including three new ones, and the unchanged contract cases); 58 strict expected failures (`BLOCKED`), none unexpectedly passing. The RED choreography after `reject_candidate` has not run against any implementation |
| Full Linux CI on the exact head | | recorded in the PR report |

`N-13`/`N-14` after #140 landed (`DEC-P2B-CLOSEOUT-15` section 2):

| Check | Tree | Result |
|---|---|---|
| `test_ga6_provisioning_writer_postgres.py`, disposable PostgreSQL 16.15, Windows host, native `gpm_provision_app` and `gpm_manager_app` logins with disposable passwords | `main@fb6483d` plus this test file; no source change | 11 passed. With the writer's key lock removed 4 fail, with its Worker lock removed 4 fail (temporary edits, reverted) |
| rejection half of `N-13`, Gate B `T1`/`T2` composition of `N-14` | | `BLOCKED` / `NOT_RUN` |

After the review of #183 (R183-01 to R183-05), tests and this document only:

| Check | Tree | Result |
|---|---|---|
| `test_ga6_provisioning_writer_postgres.py`, disposable PostgreSQL 16.15, Windows host, native logins | the branch after the ordinary merge of `main@988f9a8` (includes #177) | 13 passed. With the writer's key lock removed 5 fail, with its Worker lock removed 10 fail (temporary edits, reverted) |
| Full Linux CI on the exact head | | recorded in the PR report |

## 11. Open items

- **TV3:** confirmed the final compatibility delta as reported by TV1 (#140 comment 7462300635); the incident fence document of #171 is still open on its own PR, so it is read from that branch; the curve-point classification allowed by `CLOSEOUT-04` (the landed admission is not curve or subgroup validation).
- **TV2 with TV3/TV1:** the rejection half of `N-13` waits for durable rejection; the Gate B `T1`/`T2` part of `N-14` waits for the fenced domain paths. The test fixture writer and the strict expected failures are not evidence for either.
- **TV1:** durable rejection stays on hold until the evidence of section 6 exists and is accepted; any escalation to coverage option B.
- **With the implementation:** the report sinks of `reject_candidate` (section 4); the interim `KEY_ABSENCE_NOT_PROVABLE` test; review of every blocked case when its mark is removed.
