# Worker signing key lifecycle and provisioning contract (TV3)

- **Decision:** `DEC-P2C-D03-S10-01` (TV3 leads this contract; TV2 builds role, grants, guard and native denial tests from it). Change class L2.
- **Base:** `main` at `3705c44b9a2ea6acc36a96e25d21c9701fe99ca3`.
- **Status:** contract for test-first work. Nothing here is implemented or accepted by this document; every test named below is `NOT_RUN` for acceptance unless its own record says otherwise. Production and activation stay on HOLD.
- **No** migration, role, grant, trigger, credential, wire change, new table or numeric production value is made or chosen here.

**Authority:** D01-D05 ([#143 comment 7372707971](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/143#issuecomment-7372707971)); `DEC-P2B-GA6-SEAM-ACCEPT-03` ([#140 comment 7368891546](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/140#issuecomment-7368891546)); `DEC-P2C-GA6-ISSUANCE-CLOSEOUT-04` ([#141 comment 7371079960](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/141#issuecomment-7371079960)); [#159](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159); API Contract §13.1.1; Database Design §11.1 (D-18) and §11.1.2; Phase 2C §2.4, §6.6.5, §7; the provider port of #157; TV2's GA-6 note on #140 (lock matrix, `N-01..N-15`). Where this text and an accepted source differ, the accepted source wins and the difference goes to TV1.

"Writer" means any code or person that changes `worker_public_keys`. MUST, MUST NOT and MAY are normative.

## 1. Provisioning identity

- **KL-01** Registry facts MUST be written only by one dedicated provisioning identity, distinct from the Manager, API and Simulator identities. It is not reachable from a user route or the browser.
- **KL-02** Its privileges on the registry are limited to: read; `INSERT` of a new key; `UPDATE` of `retired_at` only. It MUST NOT hold `UPDATE` on `key_id`, `worker_id`, `public_key_raw` or `registered_at`, nor `TRUNCATE`, schema ownership or superuser rights. Any further read it needs (Worker existence; `worker_id` and `status` of Jobs for KL-17) is column-limited.
- **KL-03** `DELETE` exists only for retention (KL-21). It is not part of registration, rotation, repair or incident handling.
- **KL-04** `gpm_api_rw`, `gpm_api_app`, `gpm_manager_rw`, `gpm_manager_app` and `PUBLIC` MUST be refused every registry write natively with SQLSTATE `42501`. No `SECURITY DEFINER` path may give them one.
- **KL-05** Role name, login, credential, secret delivery and real grants are not chosen here. TV2 and TV1 own them, and real ones need a separate deployment authorization. Owner or superuser work is an explicit offline maintenance procedure with no runtime path; it bypasses this contract and MUST take the locks of section 4.

## 2. Key facts and admission

- **KL-06** `key_id`, `worker_id`, `public_key_raw` and `registered_at` are immutable after insert. `retired_at` changes once, from `NULL` to database time, and is never cleared or rewritten. A wrong row is repaired by retiring it and registering a new key under a new `key_id`.
- **KL-07** Admission MUST refuse, before any write, unless all hold: `key_id` and `worker_id` are UUIDv4; the Worker exists; the public key is exactly 32 bytes; its encoding is canonical (`y < p`); it is not one of the small-order encodings; and the registration self-check passes. For the self-check the provisioning step signs this fixed, domain-separated message with the private key, and backend code verifies the signature against the submitted public key with the existing Ed25519 primitive:

  ```text
  UTF-8 "GPU-MARKETPLACE:KEY-REGISTRATION:V1\n" + worker_id + "\n" + key_id   (canonical lowercase UUID text)
  ```

  The self-check is what establishes that the key is usable: a 32-byte string that is not a curve point cannot pass it, so it cannot be registered through this path (SF-4). No curve arithmetic is written and no dependency is added (`DEC-P2C-GA6-ISSUANCE-CLOSEOUT-04`). The verifier keeps its KNOWN LIMITATION, an ordinary signature mismatch is not reclassified as a key fault, and present-key durable rejection stays on HOLD. A refusal writes nothing and echoes no key or signature bytes.
- **KL-08** Registration needs zero active keys (first key) or exactly one (rotation, KL-16). A third active key is refused.
- **KL-09** The private key never enters the database, the repository, logs, test evidence or the Manager. The controlled provisioning step creates the pair and delivers the bundle `{worker_id, key_id, private key}` to the Simulator's untracked secret storage (Phase 2C §6.6.5 item 1). Real custody is not authorized here.
- **KL-10** A key MUST NOT be used for allocation until the Manager has verified a G1 proof of possession (API Contract §13.1.1) for exactly that `(worker_id, key_id, public_key_raw)`. Passing admission (including the registration self-check), or the Simulator's startup self-check, is not proof of possession by the registered key.
- **KL-11** The bundle is published to the Simulator only after the registration `COMMIT` is positively known. An unknown `COMMIT` is reconciled by reading the same `key_id`; the writer does not blindly retry or mint a second key.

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
- **KL-15** Lock matrix:

| Path | Worker advisory | Key advisory | Domain rows | Registry row |
|---|---|---|---|---|
| `TX-ALLOCATE` | shared | none | Listing, Job, inserts | read |
| Register (first key, or K2) | exclusive | exclusive, the new key | none | insert |
| Retire | exclusive | none | none (plain read for KL-17) | update `retired_at` |
| Rotate K1 to K2 | one Register transaction, later one Retire transaction (KL-16) | K2 only, at registration | as above | as above |
| Retention delete (KL-21) | exclusive | exclusive | none; never inside a Job purge | delete |
| GA-6 rejection write | none | **try** shared, never waits | Listing, Job, attempt, Inbox | plain read |
| `finalize_one` | none | none | Listing, Job, allocation, Inbox | foreign-key `KEY SHARE` on insert |

  A failed try-lock gives `KEY_BUSY` and no business write. Durable rejection stays on HOLD; this table does not lift it. Any identity or deletion repair done offline takes both exclusive locks.

## 5. Rotation, quiesce and history

- **KL-16** Planned rotation is: (1) register K2 under KL-07 and KL-08; the committed second active row is the durable fence, so `TX-ALLOCATE` answers `Blocked(SIGNER_NOT_READY)`; (2) drain until no attempt of the Worker is non-terminal, K1 signing and verification continuing; (3) quiesce the Simulator signer (refuse new leases, drain issued ones), install K2, pass the startup self-check; (4) retire K1 per KL-17; (5) obtain a fresh G1 proof for K2 before allocating.
- **KL-17** The retire transaction MUST recheck under the Worker lock that the active rows are exactly the expected `{K1, K2}`, that the trusted step 3 self-check result was supplied, and that the Worker has no `RUNNING` Job. Otherwise it writes nothing.
- **KL-18** Abort: if step 3 fails, restore the K1 bundle, then retire K2 under the same lock after rechecking the pair. K2 is not deleted and its `key_id` is not reused. Any other state with two active rows stays blocked and raises an alert.
- **KL-19** Retired keys remain usable for historical verification. Retirement never makes a stored candidate `UNKNOWN_KEY` or invalid. The number of active keys is not a verification input.
- **KL-20** A key MUST NOT be deleted while any retained evidence names it: `signed_results`, open-Dispute evidence, or any `result_inbox` row, **including `PENDING`**. The Inbox stores no `key_id` column and a foreign key protects only `signed_results`, so the database does not enforce this today. A receipt of one Worker may name another Worker's key.
- **KL-21** The MVP has no runtime deletion path. A deletion, if ever needed, is an authorized offline retention procedure: key already retired, both exclusive locks, and a positive proof of KL-20. If any reference cannot be determined, do not delete.

## 6. Compromise incident (D04)

- **KL-22** On suspected compromise: block new allocation for the affected Worker; stop planned rotation; keep every key row and all evidence; use the D-18 two-key quiesce for the replacement.
- **KL-23** Record the incident window and the affected in-flight and retained results. A valid signature inside the suspect window is not by itself proof of trust. Ambiguous evidence stays `PENDING` or held. The incident MUST NOT by itself reject, settle, release a GPU, change or delete evidence, or assign `WORKER_FAULT` or a reputation effect.
- **KL-24** Resume only after verified remediation, a fresh G1 proof of the replacement key and explicit TV1 incident authorization.
- **KL-25** **Not covered by current code:** nothing on `main` holds an on-time `PENDING` candidate from normal finalization because of an incident, or keeps an incident allocation block across a Manager restart before K2 is registered. Until TV1 decides both mechanisms, incident handling is not implementable and no operator may claim that evidence is held.

## 7. Committed signer resolver (Simulator, for TV5)

- **KL-26** The resolver implements `ActiveSignerProvider.acquire_active(worker_id)` and returns `ActiveSignerBundle` from the provisioned secret bundle of KL-09 and KL-11. It MUST NOT connect to PostgreSQL or hold database credentials. "Committed, registered" is established by the publication rule KL-11 and proven to the Manager by G1.
- **KL-27** The lease pins one immutable bundle until signing and verification finish. Quiesce refuses new leases and drains old ones; a new key is a new bundle with a new `key_id`, never a replacement of private material under an existing one.
- **KL-28** Faults: definitively no bundle for the Worker gives `WorkerKeyBundleNotFound` (404). Unreadable, permission denied, malformed, identity or public-key mismatch, quiescing, more than one candidate bundle, or unknown gives `ActiveSignerUnavailable` (503). Faults carry no path, key or secret. There is no default, created-on-demand or fallback signer; test keys stay test-only.

## 8. Manager-side G1

- **KL-29** TV2 provides a short read-only port returning the Worker's active rows (`worker_id`, `key_id`, `public_key_raw`) as plain immutable values, enough to detect more than one. The Manager closes the database Session before any HTTP. Zero, two or more rows, or a read fault give no proof.
- **KL-30** Each attempt uses a fresh 32-byte CSPRNG nonce, once. It is never resent, retried or cached, whatever the outcome.
- **KL-31** Verification is a pure TV3 function: strict response with exactly `worker_id`, `key_id`, `signature`; both identities equal the snapshot; the public key passes the unsafe-encoding check; Ed25519 verifies over the §13.1.1 message with the raw nonce. The shared vector `tests/fixtures/g1_signer_proof_v1.json` stays the cross-runtime check.
- **KL-32** Only a verified, fresh response yields `SignerReadiness(worker_id, key_id, public_key_fingerprint, proof_expires_at)`, in Manager memory only. Any `401`, `404`, `422`, `503`, timeout, transport fault, late reply or mismatch yields none: no allocation transaction, no business mutation, no penalty.
- **KL-33** The cached value is dropped on expiry, Manager restart, any key lifecycle change, a stale under-lock check or a failed proof. `TX-ALLOCATE` keeps its locked recheck of key, fingerprint and database-time expiry. The residual risk of a Simulator restart inside the TTL remains as documented.
- **KL-34** TV1 owns wiring, HTTP client, token and scheduling. TTL and the Manager-to-database time domain are `PENDING_PARAMS`; no default is allowed.

## 9. Responsibilities

| Owner | Delivers |
|---|---|
| TV1 | Deployment authorization, identities, Manager G1 wiring, incident authorization and the decisions of section 12 |
| TV2 | Role, grants, guard, writer persistence under section 4, active-key snapshot port, native denial and concurrency evidence |
| TV3 | This contract, key admission, lifecycle service rules, pure G1 verification and `SignerReadiness` issuance, committed resolver (with TV5 review) |
| TV5 | Mounting and lease consumption in the Simulator, quiesce and self-check, restart behavior, bundle delivery validation |

TV4 keeps the locked allocation checks and rotation race cases (`TV4_P2D_14_SIGNER_ROTATION_CASES.md`).

## 10. Test mapping

| Clauses | Tests |
|---|---|
| KL-01..05 | `N-06`, `N-07` (premises today); native denial under each runtime login; allowed and refused columns under the real provisioning login (new, TV2) |
| KL-06..11 | Admission negatives: length, non-canonical, small order, self-check failure (off-curve key, wrong key, wrong `worker_id` or `key_id`, other domain); immutability refusals; unknown `COMMIT` (new) |
| KL-12..15 | `N-02..N-05`, `N-08` (premises); `N-10`; **`N-13`** provisioning writer under its own login, both orders against a real rejection; **`N-14`** killed lock holder, saturation, Gate B `T1`/`T2` composition; `P2B-DRT-24..29` |
| KL-16..19 | `P2C-KEY-05`, `-06`, `-10`, `-11`; TV4-P2D-14 cases |
| KL-20..21 | `P2C-ACC-06`; deletion refused with `PENDING`-only reference (new) |
| KL-22..25 | `P2C-KEY-09`; BLOCKED on the KL-25 decisions |
| KL-26..28 | `P2C-SIGN-01`, `-02`; #157 provider and #160 issuance cases against the real resolver |
| KL-29..34 | `P2C-SIGN-03..10`; `P2B-DRT-29` fingerprint vector |

## 11. PENDING_PARAMS

Proof TTL; nonce lifetime; proof HTTP connect and total timeout; proof retry spacing; proof concurrency and rate per Worker; Manager-to-database time domain for `proof_expires_at`; signer executor and request body limits; signer quiesce drain budget; rotation drain alert age; writer `lock_timeout` and `statement_timeout`; incident alert and escalation times. Tests inject explicit values; none is a production default.

## 12. Questions for TV1

1. **Incident hold (KL-25):** which mechanism holds suspect on-time `PENDING` candidates and the deadline fallback, and which keeps allocation blocked across a Manager restart? May a suspected key be retired while its Worker has `RUNNING` Jobs?
2. **Deletion (KL-03, KL-21):** should the provisioning identity hold `DELETE` at all in the MVP? TV3 proposes no grant until an offline retention procedure is approved.
3. **Writer execution:** who runs the provisioning step (operator and tool), and who owns the lifecycle service entrypoint?
4. **Reused key material:** must registration refuse a `public_key_raw` already registered under another `key_id`? No constraint or approved rule exists.
5. **Expiry time domain (KL-34):** TV3 proposes `proof_expires_at` = database time read with the key snapshot, before the request, plus the approved TTL. Accept?

Decided by `DEC-P2C-GA6-ISSUANCE-CLOSEOUT-04`, so not a question: pending-row liveness, including a poison `PENDING` row (SF-7), stays fail-closed and is alerted and escalated to TV1 with exact evidence. There is no timeout-based rejection, fallback or release, and no new recovery subsystem.
