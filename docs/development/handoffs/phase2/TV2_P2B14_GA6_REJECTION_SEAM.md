# GA-6: rejection provenance and key-identity serialization seam (v0.2)

**Owner:** TV2 (persistence, write boundary, SQL and lock plan). TV3 owns the trusted assessment and the verifier-facing provenance contract. **Acceptance:** TV1.
**Status:** `PROPOSED_FOR_REVIEW`; design and RED tests only. `DURABLE_REJECTION_HOLD`. **Change class:** L2 proposed.
**Authority:** `DEC-P2B-GA6-GA7-02` (#128 comment 7367753724) and `DEC-P2C-GA6-SEAM-DIRECTION-01` (#128 comment 7368292051). Read with `TV2_P2B14_FINALIZE_PREP.md`, `P2B_UOW_INTERFACES.md` (`B-IF-05`, `B-IF-07`, `B-IF-07A`), `database-design.md` section 11, `Phase_2C_v0.9.md` sections 6.6.2 to 6.6.5, and the Gate B design (#139).

No production code, migration, grant, role, trigger, signature, wire format, runtime wiring or numeric default changes here.

## 1. Pins

| Item | Value |
|---|---|
| Latest accepted `main` (#123 merged) | `6077fbac86e19caf81095d05e5923b28aad0e454`, tree `581e59567afe0c4fa90ca24e7a98a84fc74048c7` |
| Branch base (#128 head) | `276a2fd11f857b5b2e5d841db3ed02722e16c93e` |
| `verifier_v1.py` / `trusted_snapshot_v1.py` / `wire_v1.py` blobs on `main` | `c24042f4a7d4` / `bb886f5988fe` / `affd35f47224` |
| Trusted read provider (#136, not landed) | `d57e339c89944c50cf83f039f2ef8ad0c1d989be` |
| Gate B design (#139, v0.2, not accepted) | `cf98ccc251ef` |

## 2. What has to be true before a rejection is written

1. The code written is one the **actual verifier** answered during this very operation. Nothing the caller passes in is a source of the code: not the field, not the private issuer token, not the frozen dataclass.
2. Verification (parse, Ed25519) runs outside every lock, from one immutable snapshot and one key lookup (V-OUT).
3. Under the locks, the stored bytes, hash, binding, context and key facts are read again and equal the assessed ones.
4. Absence of a key is proven only if every writer of that key identity takes part in its serialization.
5. Anything stale, ambiguous, unavailable, timed out or contradictory writes no rejection and no `SYSTEM_FAULT`; the row stays `PENDING`.

## 3. Assessment: what TV2 needs from TV3

TV3 defines the type and its issuance in `result_verification`; TV2 imports that type and defines no second receipt or assessment. The verifier gains no dependency on repositories or Manager.

| Requirement | Reason |
|---|---|
| Binds the exact immutable bytes and their hash | revalidation compares bytes, not a hash of a mutable carrier |
| Binds `inbox_id`, `result_id`, Job, attempt, Worker, Listing from trusted rows | locked comparison |
| Carries the **actually signed `key_id`** explicitly | `KEY_ABSENT` names no identity, and the lock and re-read need one |
| Carries the key facts used: absent, or `worker_id` and `public_key_raw` | locked comparison |
| Carries one of the four definitive codes, or is a verified answer or a fault | no other outcome can be written |
| **Operation-bound issuance and consumption:** the write boundary calls TV3's issuing function itself, inside the operation, with the read port bound at composition; no public method accepts an assessment as an argument; it is consumed once and not retained | a frozen dataclass or private issuer token is not proof of provenance |

A natural shape is `assess_rejection_v1(port, inbox_id, *, max_bytes, max_depth)` next to `read_and_verify_v1`, which would delegate to it so the inbox-identity check and fault mapping exist once. Name and fields are TV3's to propose.

## 4. Persistence seam (TV2)

```
FinalizationRepository(uow, max_bytes=, max_depth=, policy=, trusted_reads=)
    reject_candidate(job_id, rejected: RejectedV1Receipt)
```

`trusted_reads` is a `TrustedVerificationReadPortV1` bound once at trusted composition, never per call, with no default. The verifier is imported, not injected. Outcomes and expectations live in `finalization_contract.py`.

| Outcome | Meaning | Write |
|---|---|---|
| `Rejected(job_id, inbox_id, rejection_code)` | fresh verdict reproduced and revalidated | one Inbox row |
| `AlreadyDecidedNoop(job_id, inbox_id)` | the row is no longer `PENDING` | none |
| `AlreadyTerminalNoop(job_id)` | the Job is terminal with a consistent graph (Gate B `Q11`); housekeeping settles its rows | none |
| `BindingMismatchNoop(job_id)` | no such row for this Job, or an identity field of the carrier differs from the assessment | none |
| `RejectionNotReproduced(job_id, inbox_id, reason)` | `FRESH_VERIFIED`, `CODE_DIFFERS`, `KEY_FACTS_CHANGED`, `KEY_BUSY`, `KEY_ABSENCE_NOT_PROVABLE` | none |
| `RejectRolledBack(expected, sqlstate)` | PostgreSQL proved the `COMMIT` failed | none |

Raised, never turned into a verdict: `TrustedReadUnavailableV1` and every `SignedV1VerificationFault` (unchanged), `SettlementInvariantBroken`, `DependencyUnavailable`, `CommitOutcomeUnknown(RejectExpectation)`. Nothing is retried inside the port. A carrier that is not exactly a `RejectedV1Receipt` is a `TypeError`. On `main` the unit of work takes the #123 report sink; `reject_candidate` forwards it on every managed read and write (`GB-R05`).

### 4.1 Operation

| Step | Locks | Action |
|---|---|---|
| 1. Locate | none, read-only | `job_id` equals the carrier's; the row exists and is bound to this Job, else `BindingMismatchNoop`. A terminal Job: `AlreadyTerminalNoop` (invariant fault if its graph is inconsistent). A settled row on a `RUNNING` Job: `AlreadyDecidedNoop`, or an invariant fault if it cannot be right, as in `finalize_one` |
| 2. Assess | none, no open transaction | issue the assessment (section 3) |
| 3. Compare | none | verified: `FRESH_VERIFIED`. Identity fields compared one by one: `BindingMismatchNoop`. Code differs: `CODE_DIFFERS`. The carrier is not read again |
| 4. Write | key identity (try, shared), Listing, Job, Inbox row | key busy: abandon with `KEY_BUSY`. Revalidate (4.2), then `state='REJECTED'`, `rejection_code` = the **assessment's** code, `processed_at` = one `clock_timestamp()` after the locks. No business effect |

No deadline test and no earlier-row ordering applies to a rejection.

### 4.2 Locked revalidation

| Fact | Compared with the assessment | Difference means |
|---|---|---|
| Job status; row state | `RUNNING`; `PENDING` | `AlreadyTerminalNoop`; `AlreadyDecidedNoop` |
| `original_envelope_raw` | the bytes themselves | `SettlementInvariantBroken("ASSESSED_EVIDENCE_DIFFERS")` |
| `sha256(locked bytes)` | equals the locked `envelope_sha256` and the assessed one | same fault |
| `result_id`, bound Job and attempt, `received_at` | equal | same fault |
| Job `worker_id`, `listing_id`; attempt of the Job | equal the assessed context | `SettlementInvariantBroken("ASSESSED_CONTEXT_DIFFERS")` |
| Key by `key_id` alone (batch decision B3), `key_id` re-derived from the locked bytes with `read_signed_key_id_v1` and equal to the assessed one | absent and absent; or present with equal `worker_id` and `public_key_raw` | absent then present: `KEY_FACTS_CHANGED`. Present then absent or different: `SettlementInvariantBroken("KEY_FACTS_CONTRADICTORY")`. Registry unreadable: `DependencyUnavailable` |

`retired_at` is not a verification input (Phase 2C section 6.6.3) and is not compared; there is no sole-active-key requirement. All four codes take the same path.

## 5. Serialization

A `SELECT` that returns no row locks nothing, and `gpm_manager_app` holds only `SELECT` on `worker_public_keys`, so it cannot row-lock even an existing key. The D-18 Worker lock cannot cover absence: `key_id` is the primary key across **all** Workers.

### 5.1 Namespace (proposed SQL, not authorized)

```sql
-- rejecter, first statement of the write transaction
SELECT pg_try_advisory_xact_lock_shared(hashtext('gpm:worker-key-id'), hashtext(:key_id));
-- registry writer, after the D-18 Worker lock, before touching the row
SELECT pg_advisory_xact_lock(hashtext('gpm:worker-key-id'), hashtext(:key_id));
```

- `:key_id` is the canonical lowercase UUID text of the **signed** key id, whatever Worker the payload claims.
- The two-integer advisory space is disjoint from the single-`bigint` space the D-18 Worker lock uses, so the namespaces cannot collide. A 32-bit collision between two key ids only causes a false `KEY_BUSY` or a short writer wait.
- Executable by `PUBLIC`: no grant change.
- The key is read by a **later** statement, so under `READ COMMITTED` it sees every registration committed before the lock was granted.
- **The rejecter never waits for this lock.** `false` abandons the transaction with no write. This adds no wait edge into the advisory level, and under Gate B it gives the positive rollback proof `Abandoned` instead of a lock timeout, which `Q6` would leave unresolved.
- **Single-key protocol:** a transaction takes at most one key-identity lock. Registration of K2 and retirement of K1 are already separate steps (Phase 2C section 6.6.5 item 6).

### 5.2 Total order and lock matrix

`Worker advisory (where D-18 requires it) → key-identity advisory → Listing → Job → attempt → allocation → Inbox → contribution → aggregate`. No path takes the Worker lock after a key lock, or a key lock after a domain row lock.

| Path | Worker advisory | Key advisory | Listing | Job | attempt / allocation | Inbox | key row |
|---|---|---|---|---|---|---|---|
| `TX-ALLOCATE` | shared | none | row | row | insert | none | read; FK none |
| Key registration | exclusive | exclusive | none | none | none | none | insert |
| Key retirement (`retired_at`) | exclusive | none | none | none | none | none | update |
| Key deletion or identity repair (no such path exists) | exclusive | exclusive | none | none | none | none | delete / update |
| GA-6 rejection write (Gate B `T2`) | none | try shared | `FOR UPDATE` | `FOR UPDATE` | `T2`: attempt | `FOR UPDATE`, update | plain read |
| `finalize_one` | none | none | `FOR UPDATE` | `FOR UPDATE` | allocation | `FOR UPDATE` | FK `KEY SHARE` on insert of the signed result |
| Gate B `T1`, mark, closure, lift | none | none | row | row | attempt | as #139 | none |
| Housekeeping, fallback, ingress | none | none | row | row | as today | as today | none |

A future key deletion is its own transaction (key lock first, row second) and never part of a Job purge, which would take a key lock after domain locks.

### 5.3 Commit orders

| Order | Result |
|---|---|
| Registration committed before the assessment | the assessment sees the key; no `UNKNOWN_KEY` |
| Registration committed between assessment and the rejecter's lock | locked read finds the row: `KEY_FACTS_CHANGED`, no write |
| Registration holds the lock | rejecter gets `false`: `KEY_BUSY`, no write; a later cycle assesses again |
| Rejecter holds the lock first | registration waits; the rejection linearizes first and stays |
| Registration rolls back | a later cycle may reproduce `UNKNOWN_KEY` |
| Rejection rolls back or its `COMMIT` is unknown | registration proceeds; the rejection follows `B-IF-07A` / Gate B reconciliation, never a blind re-drive |

A receipt rejected as `UNKNOWN_KEY` stays rejected if its key is registered later. Provisioning must register a key before a Simulator signs with it.

### 5.4 Deadlock analysis

- Every path takes a subsequence of the total order, so row and advisory waits cannot form a cycle.
- The rejecter never waits on an advisory lock. A writer waits only on advisory locks and on implicit row locks of its own insert (`FOR KEY SHARE` on its `workers` row); no current `src` path row-locks `workers`.
- A writer holding the Worker lock while it waits for a rejecter delays allocation of that Worker for the length of that transaction. It cannot cycle: the rejecter never asks for the Worker lock.
- `finalize_one` takes `KEY SHARE` on a key row late (foreign key). Retirement is a non-key update and does not conflict. A deletion would wait on it while holding advisory locks `finalize_one` never asks for.
- Two writers each hold one key lock; there is no key-to-key cycle.
- Tested now with raw statements: allocation, rotation and a rejection-shaped transaction all finish in the proposed order; taking the Worker lock after a key lock produces `40P01`.

## 6. Writer and role audit; `UNKNOWN_KEY`

| Writer | State at `main@6077fba` |
|---|---|
| Application code | none: no statement in `backend/src` inserts, updates or deletes `worker_public_keys` |
| `gpm_api_rw` / `gpm_api_app`, `gpm_manager_rw` / `gpm_manager_app`, `PUBLIC` | no `INSERT`, `UPDATE`, `DELETE` or `TRUNCATE` (catalog and native refusal tests) |
| `SECURITY DEFINER` functions in `public` | none |
| Provisioning writer (registration, rotation) | **does not exist**; identity is open (`S-10` / `D-03`) |
| Retention | no code deletes keys. Only `signed_results` restricts deletion, so a key named only by `PENDING` evidence can be deleted |
| Owner / migration login, seeds, manual repair, tests | unrestricted; the demo seed registers no key |

**Coverage is not proven.** An advisory lock is cooperative, so **`UNKNOWN_KEY` stays non-durable**: until TV1 accepts a coverage mechanism and it is in place, the implementation answers an `UNKNOWN_KEY` assessment with `RejectionNotReproduced(KEY_ABSENCE_NOT_PROVABLE)` and writes nothing, with no configuration switch. No test covers that interim answer yet.

| Option | What proves conformance | Cost |
|---|---|---|
| **A. Writer contract** | review and tests of the single provisioning writer; every other write path forbidden by procedure | no migration; PostgreSQL does not enforce it |
| **B. Guard trigger (recommended)** | `BEFORE INSERT OR UPDATE OF key_id, worker_id, public_key_raw OR DELETE` takes the exclusive key lock; identity-fact updates refused | a new migration and its own approval; `TRUNCATE` and disabled triggers stay outside; a trigger takes the key lock for a writer that skipped the Worker lock, so the writer contract is still needed for order |

The other three codes depend on a **present** row and on identity facts no runtime role can change and policy never changes. TV2 proposes they may become durable once this seam is accepted; TV1 decides whether writer coverage gates them too.

Rejected alternatives: `LOCK TABLE ... IN SHARE MODE` and `SELECT ... FOR SHARE` need privileges the Manager lacks; a placeholder row needs `INSERT`; `SERIALIZABLE` helps only if every writer uses it and the shared unit of work is `READ COMMITTED`; reading `pg_locks` for writers is check-then-act.

## 7. Composition with Gate B (#139 v0.2)

- Steps 1 to 3 run before `T1`; `T1` records the assessment's code. `FRESH_VERIFIED`, `CODE_DIFFERS`, `BindingMismatchNoop` and assessment faults therefore open no intent (`Q14`).
- `T2` takes the key try lock **before** Listing, Job and attempt. #139 section 8 says "No advisory or Outbox lock" and must be amended for `REJECT`.

| `T2` answer | Proposed slot result |
|---|---|
| `Rejected` | `COMMITTED` |
| `AlreadyDecidedNoop`, `AlreadyTerminalNoop` | `NO_EFFECT` (already listed in section 5.2 step 5) |
| `KEY_BUSY`, `KEY_FACTS_CHANGED` | `NO_EFFECT`, a decision under the locks with no business write; needs adding to step 5. This is a live answer, not the lost `REJECT` of `Q9` |
| `ASSESSED_*` and `KEY_FACTS_CONTRADICTORY` faults | `UNRESOLVED` `INVARIANT_BROKEN` |
| `DependencyUnavailable` (registry outage, lock or statement timeout) | `UNRESOLVED` or `OPEN` per `Q6`: the row stays `PENDING` and the Job is fenced |

A lost `REJECT` whose fresh verdict differs stays `UNRESOLVED` (`Q9`), which supersedes `B-IF-07A` Option A for an intent.

## 8. Conflicts to escalate

1. `B-IF-05` / `B-IF-07` say a rejection is callable while the Job is terminal, and #128 has a blocked test expecting that (`test_a_rejection_is_allowed_on_a_terminal_job`). Gate B `Q11` opens no `REJECT` intent on a terminal Job. This design follows `Q11` (`test_a_terminal_job_takes_no_rejection`). Both blocked tests are kept until TV1 confirms; one of them must then be removed.
2. #139 section 8 excludes advisory locks (section 7).
3. `B-IF-05` lists neither `AlreadyTerminalNoop` nor `RejectionNotReproduced` for `reject_candidate`.
4. `TrustedVerificationReadPortV1` has no way to forward the #123 report, so a managed read inside the assessment is not reported (`GB-R05`). TV3 and TV2 (#136) need one agreed shape.

## 9. Residuals

- **In-process hostility (GA-5).** The seam removes the caller's data as a source of the verdict. It does not defend against code in the Manager process that replaces the read provider or the verifier module.
- **A stored key that is not a curve point** is answered `INVALID_SIGNATURE` for a genuine receipt (verifier "KNOWN LIMITATION"). A durable rejection would make that permanent. Registration must refuse such keys before the first durable rejection is enabled.
- **Limits.** `trusted_reads` and the port must be configured with the same `max_bytes` / `max_depth`; neither can check the other.
- **Owner and superuser** can bypass every mechanism here.

## 10. Native PostgreSQL test plan

`backend/tests/test_finalization_rejection_seam_postgres.py` unless noted. The read provider and key writer in it are **test fixtures**.

- `test_premise_*` pass today: fixtures, PostgreSQL, role and lock-order facts, and that the current port writes nothing. **Not** GA-6 acceptance.
- Everything else is a strict expected failure on `RejectionProvenanceBlocked`: **BLOCKED, never PASS**. The port refuses at its first line, so assertions after that call and their thread choreography have **not** been exercised against any implementation; the first implementation reviews each when it removes a mark.

| ID | Claim | Status |
|---|---|---|
| N-01 | each of the four codes comes from the real verifier; the current port writes nothing | PASS (premise) |
| N-02 | Manager login takes the key lock without a grant; rejecters share; a writer is excluded | PASS (premise) |
| N-03 | key and Worker namespaces are disjoint | PASS (premise) |
| N-04 | Manager cannot row-lock a key; a no-row read does not stop a registration | PASS (premise) |
| N-05 | try lock fails during a registration; a later read sees the commit | PASS (premise) |
| N-06 | no runtime role or `PUBLIC` can write the registry; native API and Manager refusal; no definer function | PASS (premise) |
| N-07 | coverage gap: owner writes without the lock; a key named only by pending evidence can be deleted | PASS (premise) |
| N-08 | proposed order completes; Worker-after-key deadlocks with `40P01` | PASS (premise, raw statements) |
| N-09 | four codes settle only their row; every swapped code; carrier on a verifiable row; no crypto under a transaction or lock | BLOCKED |
| N-10 | both commit orders, registration rollback, other-Worker registration | BLOCKED; durable `UNKNOWN_KEY` cases also wait for coverage |
| N-11 | rotation; stale bytes, context, key facts; settled row; terminal Job | BLOCKED |
| N-12 | read, integrity, drift, key and verifier faults; registry outage; failed, refused and lost `COMMIT` | BLOCKED |
| N-13 | provisioning writer under its own native login, both orders against a real rejection (needs `S-10`) | NOT_RUN |
| N-14 | backend killed while holding the key lock; saturation; Gate B `T1`/`T2` composition | NOT_RUN |

The eight earlier `BLOCKED_GA6` cases (four test functions) in `test_finalization_repository_contract_postgres.py` stay. At implementation their port construction needs a `trusted_reads` provider.

### Results

Local, Windows host, own disposable PostgreSQL 16.15 (`gpm-pg-test-ga6`, loopback 55447).

| Check | Tree | Result |
|---|---|---|
| `test_finalization_rejection_seam_postgres.py` | base `276a2fd` | `PASS` 20 (premises only); 40 strict expected failures, `BLOCKED` |
| `test_finalization_*.py`, `test_signed_v1_verifier.py`, `test_trusted_snapshot_v1.py` | base `276a2fd` | `PASS` 366; 48 expected failures, `BLOCKED` (the 40 above and 8 from #128) |
| The same files and `test_unit_of_work*.py` | local merge of `276a2fd` with `main@6077fba`, tree `360cb8bd7c43`, plus the new test file; not committed | `PASS` 621; 48 expected failures, `BLOCKED` |
| Full `pytest backend/tests tests`, CI | | `NOT_RUN` |
| GA-6 acceptance of any rejection behaviour | | `NOT_RUN` (`BLOCKED`) |

## 11. Decisions requested

**TV3:** the assessment type and issuance of section 3; no new code, signature or wire format; provider lookup by `key_id` alone (#136); `read_signed_key_id_v1` at the write boundary; the key-identity lock as part of key registration policy; the report-forwarding shape (conflict 4); the curve-point residual.

**TV1:** the seam and outcomes of section 4; the namespace, non-waiting rejecter and total order of section 5 (`database-design.md` section 11.1, L2); coverage option A or B and the owner of the key writer; whether coverage also gates the three present-key codes; the Gate B mapping of section 7; the conflicts of section 8.
