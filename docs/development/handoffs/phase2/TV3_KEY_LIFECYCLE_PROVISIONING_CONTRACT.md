# Worker signing key lifecycle and provisioning contract (TV3)

- **Decision:** `DEC-P2C-D03-S10-01` (TV3 leads this contract; TV2 builds role, grants, guard and native denial tests from it). Change class L2.
- **Base:** `main` at `3705c44b9a2ea6acc36a96e25d21c9701fe99ca3`. Synchronized on 2026-12-05 with `main` `b5bd3cf3212421f49bf77413e552159a813b737a` (writer and CLI #167, read provider #170 and Gate B `0010` #168 landed; `0011` #169, `0012` #172 and `0013` #176 landed; `0013` is schema only); `DEC-P2C-RETENTION-KEY-LIFECYCLE-09` ([#159 comment 7439095721](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7439095721)) applied to KL-15, KL-17, KL-18 and KL-25.
- **Status:** contract for test-first work. Nothing here is implemented or accepted by this document; every test named below is `NOT_RUN` for acceptance unless its own record says otherwise. Production and activation stay on HOLD.
- **No** migration, role, grant, trigger, credential, wire change, new table or numeric production value is made or chosen here.

**Authority:** D01-D05 ([#143 comment 7372707971](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/143#issuecomment-7372707971)); `DEC-P2B-GA6-SEAM-ACCEPT-03` ([#140 comment 7368891546](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/140#issuecomment-7368891546)); `DEC-P2C-GA6-ISSUANCE-CLOSEOUT-04` ([#141 comment 7371079960](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/141#issuecomment-7371079960)); `DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01` ([#167 comment 7429273789](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7429273789)); `DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-02` ([#167 comment 7429321476](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7429321476)); `DEC-P2C-SECURITY-CLOSEOUT-03` ([#159 comment 7430402200](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7430402200)); `DEC-P2C-FENCE-FINAL-04` ([#159 comment 7432985035](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7432985035)); [#159](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159); API Contract §13.1.1; Database Design §11.1 (D-18) and §11.1.2; Phase 2C §2.4, §6.6.5, §7; the provider port of #157; TV2's GA-6 note on #140 (lock matrix, `N-01..N-15`). Where this text and an accepted source differ, the accepted source wins and the difference goes to TV1.

"Writer" means any code or person that changes `worker_public_keys`. MUST, MUST NOT and MAY are normative. Clause numbers are stable identifiers, not positions.

## 1. Provisioning identity

- **KL-01** Registry facts MUST be written only by one dedicated provisioning identity, distinct from the Manager, API and Simulator identities. It is not reachable from a user route or the browser.
- **KL-02** In the MVP its privileges on the registry are limited to: the `SELECT` it needs; `INSERT` of a new key; a guarded `UPDATE` of `retired_at` only. It MUST NOT hold `DELETE`, `TRUNCATE`, `UPDATE` on `key_id`, `worker_id`, `public_key_raw` or `registered_at`, schema ownership or superuser rights. Any further read it needs (Worker existence; `worker_id` and `status` of Jobs for KL-17) is column-limited (KL-D02).
- **KL-03** No provisioning or runtime identity deletes or truncates registry rows. Registration, rotation, repair and incident handling never delete a key.
- **KL-04** `gpm_api_rw`, `gpm_api_app`, `gpm_manager_rw`, `gpm_manager_app` and `PUBLIC` MUST be refused every registry write natively with SQLSTATE `42501`. No `SECURITY DEFINER` path may give them one.
- **KL-05** TV1 approved the names `gpm_provision_rw` (`NOLOGIN` group) and `gpm_provision_app` (dedicated login) ([#159 comment 7435571226](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7435571226)); that approves no grant; the grant matrix (#172) is landed after the TV1 source review (`DEC-P2B-PROVISION-FENCE-LANDING-12` ([#159 comment 7441786859](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7441786859))). Login creation, password, credential, secret delivery and real grants are not chosen here. TV2 and TV1 own them, and real ones need a separate deployment authorization. Owner or superuser work is an explicit offline maintenance procedure with no runtime path; it bypasses this contract and MUST take the locks of section 4. It does not include key deletion (KL-21).
- **KL-35** The writer is a dedicated provisioning CLI run by an operator authorized by TV1. It is not a public API, a microservice or a UI, and it MUST NOT use API, Manager or superuser credentials. The expected provisioning role is a required input with no default. On the very connection of each writer transaction, before any lock or write, `current_user` and `session_user` MUST both equal it, and it MUST NOT be, or be able to act as, a superuser, a runtime group or the owner of the key table; otherwise the writer refuses. The expected identity is the exact login `gpm_provision_app`, never the group `gpm_provision_rw` ([#159 comment 7435571226](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7435571226)); the grant matrix is landed (#172). Owner-only or temporary-role tests do not replace `N-13` / `N-14`. Neither it nor its logs expose private keys. Real operator credentials and deployment stay on HOLD (KL-D03).

## 2. Key facts and admission

- **KL-06** `key_id`, `worker_id`, `public_key_raw` and `registered_at` are immutable after insert. `retired_at` changes once, from `NULL` to database time, and is never cleared or rewritten. A wrong row is repaired by retiring it and registering a new key under a new `key_id`.
- **KL-07** Admission MUST refuse, before any write, unless all hold: `key_id` and `worker_id` are UUIDv4; the Worker exists; the public key is exactly 32 bytes; its encoding is canonical (`y < p`); it is not one of the small-order encodings; and the registration self-check passes. For the self-check the provisioning step signs this fixed, domain-separated message with the private key, and backend code verifies the signature against the submitted public key with the existing Ed25519 primitive:

  ```text
  UTF-8 "GPU-MARKETPLACE:KEY-REGISTRATION:V1\n" + worker_id + "\n" + key_id   (canonical lowercase UUID text)
  ```

  No full curve or subgroup validation is claimed. The only claim is that a key which does not pass admission cannot be registered through the provisioning path (SF4-ADMISSION-01). There is no runtime bypass, and a fresh G1 proof is still required before allocation (KL-10). No curve arithmetic is written and no dependency is added (`DEC-P2C-GA6-ISSUANCE-CLOSEOUT-04`). The verifier and its three existing regression tests are unchanged: it keeps its KNOWN LIMITATION, an ordinary signature mismatch is not reclassified as a key fault, and present-key durable rejection stays on HOLD. A refusal writes nothing and echoes no key or signature bytes.
- **KL-08** `register` needs zero active keys. With exactly one active key it is refused: the second key goes only through `rotate`, which names the expected K1 (KL-16). Both are checked under the locks of KL-13, and a third active key is refused. Repeating a committed `key_id` with the same facts stays idempotent (KL-11).
- **KL-09** The private key never enters the database, the repository, logs, test evidence or the Manager. The controlled provisioning step creates the pair and delivers the bundle `{worker_id, key_id, private key}` to the Simulator's untracked secret storage (Phase 2C §6.6.5 item 1). Real custody is not authorized here.
- **KL-10** A key MUST NOT be used for allocation until the Manager has verified a G1 proof of possession (API Contract §13.1.1) for exactly that `(worker_id, key_id, public_key_raw)`. Passing admission (including the registration self-check), or the Simulator's startup self-check, is not proof of possession by the registered key.
- **KL-11** The bundle is published to the Simulator only after the registration `COMMIT` is positively known. An unknown `COMMIT` is reconciled by reading the same `key_id` and comparing the exact immutable facts (`worker_id`, `public_key_raw`); the writer does not blindly retry, mint a second key or publish early. A mismatch or an undeterminable result publishes nothing.
- **KL-36** The same `public_key_raw` MUST NOT be registered under a different `key_id` anywhere in the registry: any Worker, retired keys included. Rotation creates a new key pair. The database enforces this with the global `UNIQUE` constraint `uq_worker_public_keys_raw` (TV2); an application precheck alone is not enough. The migration preflight fails closed on existing duplicates and never repairs or deletes rows or evidence; it keeps a single Alembic head, numbered after Gate B 0010. A duplicate refusal is typed, redacted and leaves no partial write. Reconciling the same `key_id` with the exact committed facts is not reuse (KL-D04, KL-D04-UNIQUE-01). Not implemented yet.

## 3. Transaction rules

- **KL-12** Each writer step is one short `READ COMMITTED` transaction: take the advisory locks first, then read, recheck and write in later statements. No network call, signing or user input happens inside it. A failed recheck writes nothing. No timeout value is chosen here.

## 4. Serialization

- **KL-13** Lock namespaces:

  ```text
  Worker (D-18, one bigint):  hashtextextended('gpm:worker-key:' || worker_id, 0)
  Key id (two int4, ACCEPT-03): hashtext('gpm:worker-key-id'), hashtext(key_id)
  ```

  `TX-ALLOCATE` takes the Worker lock shared; writers take it exclusive (`pg_advisory_xact_lock`). `key_id` is the canonical lowercase UUID text.
- **KL-14** Total order: `Worker advisory -> key_id advisory -> Listing -> Job -> attempt -> allocation -> Inbox -> contribution -> aggregate`. A transaction takes at most one key-identity lock. It never takes a Worker lock after a key lock, or a key lock after a domain row lock.
- **KL-15** Lock matrix, with the incident fence rows approved by TV1 ([#159 comment 7432985035](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7432985035)):

| Path | Worker advisory | Key advisory | Domain rows | Registry row |
|---|---|---|---|---|
| `TX-ALLOCATE` | shared; fence read after the lock | none | Listing, Job, inserts | read |
| Register (first key, or K2) | exclusive | exclusive, the new key | none | insert |
| Retire | exclusive, first | exclusive, the retiring key, second | none (plain read for KL-17) | update `retired_at` |
| Rotate K1 to K2 | one Register transaction, later one Retire transaction (KL-16) | K2 only, at registration | as above | as above |
| GA-6 rejection write | shared, before the key try-lock (with the fence; none today) | **try** shared, never waits | Listing, Job, attempt, Inbox | plain read |
| `finalize_one` | shared (with the fence, migration `0013`; none today) | none | Listing, Job, attempt, allocation, Inbox (attempt before allocation: Gate B `0010`, #168) | foreign-key `KEY SHARE` on insert |

  With the incident fence (`DEC-P2C-FENCE-FINAL-04`, [#159 comment 7432985035](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7432985035)), `finalize_one`, terminal housekeeping, deadline fallback, allocation, outbox claims and any future purge take the Worker lock `SHARED` before any key or domain lock, read the fence in a statement issued after the lock returned, and recheck the immutable locator; the full matrix is section 3.2 of [`TV3_INCIDENT_FENCE_DELTA.md`](TV3_INCIDENT_FENCE_DELTA.md). Not implemented yet.

  Retirement reads no fence column, and a hold adds and changes no lifecycle outcome. A future `TX-RESOLVE-DISPUTE` (Phase 3, design only) takes the Worker lock `SHARED` first and defers while held (D02).

  A failed try-lock gives `KEY_BUSY` and no business write. Durable rejection stays on HOLD; this table does not lift it. Any identity repair done offline takes both exclusive locks.

  Retire lock order, **APPROVED by TV1** (`DEC-P2C-SECURITY-CLOSEOUT-03`, [#159 comment 7430402200](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7430402200)): Worker advisory `EXCLUSIVE`, then `key_id` advisory `EXCLUSIVE`, then recheck the active keys and `RUNNING` Jobs, then set `retired_at`. It follows Database Design §11.1.2 and the lifecycle code and replaces the ACCEPT-03 matrix row, where retirement takes no key lock; TV2 aligns that matrix and the native concurrency evidence. The total order of KL-14 is unchanged.

## 5. Rotation, quiesce and history

- **KL-16** Planned rotation is: (1) register K2 with `rotate`, naming the expected K1, under KL-07 and KL-08; the committed second active row is the durable fence, so `TX-ALLOCATE` answers `Blocked(SIGNER_NOT_READY)`; (2) drain until no attempt of the Worker is non-terminal, K1 signing and verification continuing; (3) quiesce the Simulator signer (refuse new leases, drain issued ones), install K2, pass the startup self-check; (4) retire K1 per KL-17; (5) obtain a fresh G1 proof for K2 before allocating.
- **KL-17** Before completing a rotation the authorized operator MUST quiesce and drain, install the intended signer and actually verify its self-check, then attest it with `signer_self_check_passed` for the exact kept key. That is an explicit operator attestation given before the transaction: neither the writer nor the database verifies it, and it is not a claim that the self-check ran under a database lock. For a new retirement the transaction MUST recheck, under Worker `EXCLUSIVE` then the retiring `key_id` `EXCLUSIVE`, that the active rows are exactly the expected `{K1, K2}` (which proves ownership) and that the Worker has no `RUNNING` Job. Otherwise it writes nothing. A fresh G1 proof for the sole active key remains mandatory before allocation. No attestation service or protocol is added. Normal retirement never retires a key while its Worker has a `RUNNING` Job; an emergency exception needs its own TV1 decision.

  Retiring the only active key (`retire`) is an intentional decommissioning of the signer by the authorized operator after quiesce and drain: a new retirement requires exactly that sole active key and no `RUNNING` Job, and two active keys require complete or abort. With zero active keys G1 gives no proof, so allocation is blocked. Retired evidence is kept and no hold is lifted. The no-write `ALREADY_RETIRED` answer and the reconciliation of a lost `COMMIT` are not new retirements, and an attestation does not prove live possession of a key.
- **KL-18** Abort: if step 3 fails, restore K1, verify its self-check and attest it, then retire K2 through `complete_rotation` under the locks and predicates of KL-17. If that self-check does not succeed, keep both active keys, keep allocation blocked and escalate. K2 is not deleted and its `key_id` is not reused. Any other state with two active rows stays blocked and raises an alert.
- **KL-19** Retired keys remain usable for historical verification. Retirement never makes a stored candidate `UNKNOWN_KEY` or invalid. The number of active keys is not a verification input.
- **KL-20** Retired keys are kept for historical verification, including a key named only by a `PENDING` `result_inbox` row. The 23-day retention of execution evidence is not key retention. The Inbox stores no `key_id` column and a foreign key protects only `signed_results`, so the protection is the missing `DELETE` privilege (KL-02), not a reference check.
- **KL-21** The MVP has no key deletion, neither at runtime nor as an offline procedure. Introducing one needs a separate TV1 decision (KL-D02).

## 6. Compromise incident (D04)

- **KL-22** On suspected compromise: block new allocation for the affected Worker; stop planned rotation; keep every key row and all evidence; use the D-18 two-key quiesce for the replacement.
- **KL-23** Record the incident window and the affected in-flight and retained results. A valid signature inside the suspect window is not by itself proof of trust. Ambiguous evidence stays `PENDING` or held. The incident MUST NOT by itself reject, settle, release a GPU, change or delete evidence, or assign `WORKER_FAULT` or a reputation effect.
- **KL-24** Resume only after verified remediation, a fresh G1 proof of the replacement key and explicit TV1 incident authorization.
- **KL-25** Incident hold: KL-D01 **option C**, a durable fence at Worker level on the existing Worker table. TV1 approved the **direction** of three columns (`workers.security_hold`, `security_hold_at`, `security_hold_version`) and Worker-first serialization (`DEC-P2C-SECURITY-CLOSEOUT-03`, [#159 comment 7430402200](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7430402200)). TV1 accepted the final delta direction (`DEC-P2C-FENCE-FINAL-04`, [#159 comment 7432985035](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7432985035)); test-first set-hold is authorized; the schema alone (`0013`, #176, set-hold only) is landed, and no domain path reads the fence yet. The delta is [`TV3_INCIDENT_FENCE_DELTA.md`](TV3_INCIDENT_FENCE_DELTA.md); every FEN test is `NOT_RUN`. The fence has to survive restart, block new allocation, hold suspect on-time `PENDING` evidence, and stop finalization, deadline fallback, GA-6 rejection and repair from causing business effects within its scope; Job, attempt, allocation, Inbox, key history and reputation are preserved. It does not undo effects already committed; those are kept as evidence and escalated. Incident scope and history are established from existing evidence, and one boolean is not assumed to be enough; if the minimum schema cannot preserve them, report to TV1. The hold is checked inside the transaction, with no Worker row lock after domain row locks; TV2 synchronizes the exact SQL, grants, matrix and test inventory. Clearing needs verified remediation, a fresh G1 proof, explicit TV1 authorization and a CAS on the exact version; lift is not authorized. Only set-hold is designed. While held, no part of any Job evidence graph of the Worker is purged, resolved Jobs included, a Dispute is not resolved, and Job deletion requires `READ COMMITTED` with the Worker lock first (R1, `DEC-P2B-GATEB-STEP4-10` ([#159 comment 7441587406](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7441587406)); D01, D02, `DEC-P2C-RETENTION-KEY-LIFECYCLE-09` ([#159 comment 7439095721](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7439095721))). Until the fence exists, incident hold is not working, nobody may claim that evidence is held, activation stays on HOLD and the case is escalated to TV1.

  TV1 answers to Q1..Q10 (`DEC-P2C-SECURITY-CLOSEOUT-03`, [#159 comment 7430402200](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7430402200)):

  1. Lift is on HOLD. A new key or a passing G1 proof MUST NOT release all suspect `PENDING` evidence into finalization; a safe disposition of held evidence is needed first.
  2. Purge of a held Worker's evidence is suspended and referenced evidence is preserved. ADR-006 is to be synchronized and the purge/hold race proven; purged evidence is not restored.
  3. The deadline is unchanged; late ingress is refused.
  4. Submit is allowed (`QUEUED`); allocation is blocked.
  5. First, retry and repair outbox claims and suppression are blocked while held: unlocked candidate locator, Worker `SHARED`, exact row lock and recheck, known `COMMIT`, then HTTP, bounded per candidate. No Worker-after-domain try-lock exception. A claim committed before the hold may still be sent. ACK and finish bookkeeping without business effect is still recorded.
  6. The API keeps its current `SELECT`; no DTO or public API exposes the fence fields.
  7. Defense is a transition guard, least privilege and authoritative transaction checks; no trigger on business effects yet.
  8. The fence follows the Job's Worker. Trusted key-ownership verification is kept; a hold is never turned into a rejection and does not bypass the GA-6 HOLD.
  9. The incident record is a controlled operator record outside the database (window start, affected key, evidence, remediation, authorization); no Manager `audit_events` INSERT and no new table.
  10. The GPU stays held until authorized remediation; alert and escalate to TV1; nothing is released automatically.

## 7. Committed signer resolver (Simulator, for TV5)

- **KL-26** The resolver implements `ActiveSignerProvider.acquire_active(worker_id)` and returns `ActiveSignerBundle` from the provisioned secret bundle of KL-09 and KL-11. It MUST NOT connect to PostgreSQL or hold database credentials. "Committed, registered" is established by the publication rule KL-11 and proven to the Manager by G1. `CommittedKeyBundleProvider` (`simulator/src/gpu_marketplace_simulator/committed_signer.py`) is the **reference provider handed over by TV3**; TV5 owns its integration (KL-D03). It takes records from its caller: it reads no file, defines no secret format, generates no key and is not wired.
- **KL-27** The lease pins one immutable bundle until signing and verification finish. Quiesce refuses new leases and drains old ones; a new key is a new bundle with a new `key_id`, never a replacement of private material under an existing one. The reference provider does this in process memory only; behavior across a restart and the integration of quiesce are TV5's.
- **KL-28** Faults: definitively no bundle for the Worker gives `WorkerKeyBundleNotFound` (404). Unreadable, permission denied, malformed, identity or public-key mismatch, quiescing, more than one candidate bundle, or unknown gives `ActiveSignerUnavailable` (503). Faults carry no path, key or secret. There is no default, created-on-demand or fallback signer; test keys stay test-only. The reference provider requires the caller to supply the admission check; reading the secret source and its faults belong to TV5's integration.

## 8. Manager-side G1

- **KL-29** TV2 provides a short read-only port returning the Worker's active rows (`worker_id`, `key_id`, `public_key_raw`) and the PostgreSQL time read with that snapshot, as plain immutable values, enough to detect more than one. The port takes the operation-bound cleanup report sink of #123 (passed only when there is one). The snapshot is one database operation, run in a Manager composition through `ManagerResourceAdmission.submit_db`; HTTP and verification follow only after that operation succeeded with no unresolved ownership, holding no database worker, Session or capacity. An unsettled ownership or cleanup is a typed fault, not an ordinary "no proof". That composition is TV1's and is not wired. Zero, two or more rows, or a read fault give no proof.
- **KL-30** Each attempt uses a fresh 32-byte CSPRNG nonce, once. It is never resent, retried or cached, whatever the outcome.
- **KL-31** Verification is a pure TV3 function: strict response with exactly `worker_id`, `key_id`, `signature`; both identities equal the snapshot; the public key passes the unsafe-encoding check; Ed25519 verifies over the §13.1.1 message with the raw nonce. The shared vector `tests/fixtures/g1_signer_proof_v1.json` stays the cross-runtime check.
- **KL-32** Only a verified, fresh response yields `SignerReadiness(worker_id, key_id, public_key_fingerprint, proof_expires_at)`, in Manager memory only. Any `401`, `404`, `422`, `503`, timeout, transport fault, late reply or mismatch yields none: no allocation transaction, no business mutation, no penalty.
- **KL-33** The cached value is dropped on expiry, Manager restart, any key lifecycle change, a stale under-lock check or a failed proof. `TX-ALLOCATE` rechecks the exact key, fingerprint and expiry against database time under the lock; time equal to `proof_expires_at` is expired. The residual risk of a Simulator restart inside the TTL remains as documented.
- **KL-34** `proof_expires_at` = trusted PostgreSQL time read with the same active-key snapshot, before the HTTP request, plus the approved TTL (KL-D05). Elapsed time and timeouts use a monotonic clock; the response time never extends the TTL. The Manager also takes a monotonic mark before the snapshot read and refuses to send, or to grant readiness, once the time since that mark reaches the TTL (equal is expired); this check only refuses and never changes `proof_expires_at`. A late reply, mismatch or fault yields no readiness. TTL, timeouts, concurrency and budgets are `PENDING_PARAMS`; tests use explicit test profiles and no default is allowed. TV1 owns wiring, HTTP client, token and scheduling.

## 9. Responsibilities

| Owner | Delivers |
|---|---|
| TV1 | Deployment authorization, identities, Manager G1 wiring (#111), incident authorization |
| TV2 | SQL, UoW, role, grants, guards, `uq_worker_public_keys_raw`, writer persistence under section 4, active-key snapshot port, native denial and concurrency evidence |
| TV3 | This contract, provisioning CLI, lifecycle service rules, key admission and writer error mapping, pure G1 verification and `SignerReadiness` issuance |
| TV5 | Committed secret-bundle consumption, quiesce, resolver integration, self-check, restart behavior |
| TV4 | Rotation and allocation acceptance with the real provider, locked allocation checks, rotation and incident race cases (`TV4_P2D_14_SIGNER_ROTATION_CASES.md`) |

## 10. Test mapping

| Clauses | Tests |
|---|---|
| KL-01..05, KL-35 | `N-06`, `N-07` (premises today); native denial under each runtime login; allowed and refused columns, `DELETE` and `TRUNCATE` refused under the real provisioning login (new, TV2); CLI redaction (new) |
| KL-06..11, KL-36 | Test-first admission negatives with no write: length, off-curve, non-canonical, small order, wrong key, wrong Worker, `key_id` or domain, malformed signature; immutability refusals; unknown `COMMIT`; concurrent inserts of one raw key (at most one commits), fresh and lagging upgrade, downgrade safety (new) |
| KL-12..15 | `N-02..N-05`, `N-08` (premises); `N-10`; **`N-13`** provisioning writer under its own login, both orders against a real rejection; **`N-14`** killed lock holder, saturation, Gate B `T1`/`T2` composition; `P2B-DRT-24..29` |
| KL-16..19 | `P2C-KEY-05`, `-06`, `-10`, `-11`; TV4-P2D-14 cases |
| KL-20..21 | Retired key still verifies, including a `PENDING`-only reference; no deletion path (new) |
| KL-22..25 | `P2C-KEY-09`; both commit orders of hold against allocation, finalization and fallback, restart, stale version, unknown `COMMIT`, ingress and repair races: `NOT_RUN` until the fenced paths exist; migration `0013` is landed, schema only, with TV2's own native tests (FEN-DB-01..20, FEN-SEC-01..07) |
| KL-26..28 | `P2C-SIGN-01`, `-02`; #157 provider and #160 issuance cases against the real resolver |
| KL-29..34 | `P2C-SIGN-03..10`; `P2B-DRT-29` fingerprint vector |

## 11. PENDING_PARAMS

Proof TTL; nonce lifetime; proof HTTP connect and total timeout; proof retry spacing; proof concurrency and rate per Worker; signer executor and request body limits; signer quiesce drain budget; rotation drain alert age; writer `lock_timeout` and `statement_timeout`; incident alert and escalation times. Tests inject explicit values; none is a production default.

## 12. Questions for TV1 (all answered)

1. **Incident hold (KL-25):** answered, [CLOSEOUT-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7429273789) KL-D01 and [CLOSEOUT-02](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7429321476) KL-D01-FENCE-01: option C; three-column direction approved and Q1..Q10 answered ([#159 comment 7430402200](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7430402200)); the final delta direction accepted (`DEC-P2C-FENCE-FINAL-04`, [#159 comment 7432985035](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159#issuecomment-7432985035)). Normal retirement is refused while a Job is `RUNNING` (KL-17).
2. **Deletion (KL-03, KL-21):** answered, [CLOSEOUT-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7429273789) KL-D02: no `DELETE` and no offline deletion.
3. **Writer execution (KL-35):** answered, [CLOSEOUT-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7429273789) KL-D03: provisioning CLI, owners as in section 9.
4. **Reused key material (KL-36):** answered, [CLOSEOUT-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7429273789) KL-D04 and [CLOSEOUT-02](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7429321476) KL-D04-UNIQUE-01: refused by a global `UNIQUE` constraint.
5. **Expiry time domain (KL-34):** answered, [CLOSEOUT-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/167#issuecomment-7429273789) KL-D05: accepted.

Decided by `DEC-P2C-GA6-ISSUANCE-CLOSEOUT-04`, so not a question: pending-row liveness, including a poison `PENDING` row (SF-7), stays fail-closed and is alerted and escalated to TV1 with exact evidence. There is no timeout-based rejection, fallback or release, and no new recovery subsystem.
