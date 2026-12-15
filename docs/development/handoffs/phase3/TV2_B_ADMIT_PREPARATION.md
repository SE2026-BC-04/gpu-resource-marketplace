# TV2 proposal: B-ADMIT preparation (atomic funded admission)

**Delivery ID:** B-ADMIT (preparation). **Change class:** L3 (schema, grants, transaction order).

**Status: PROPOSED, preparation only. This document authorizes nothing.** It is not acceptance of B-ADMIT, D-LIST, D-QUOTE or E-INTENT. Admission, abort, `BIND` enqueue, settlement or refund, pin transfer or release on expiry alone, new grants or roles, migration execution and runtime activation are **not** authorized by it (`DEC-P3-EINTENT-PERSISTENCE-G3-FINAL-02`, `DEC-P3-DLIST-COMMERCIAL-FENCE-02`). Any DDL or ACL named below, and any code, needs its own scoped G3 on exact SQL or exact code. No migration, grant, port or adapter change exists for this proposal.

**Reads against:** `origin/main` at `112a42ab` (the merge of #273) and, for the D-LIST text, `origin/docs/p3-d-list-persistence` at `9aa97816`, which is a proposal and not on `main`. Where this file cites a path it names the file read at that revision. Anything not verified is marked `UNVERIFIED` and listed in section 10.

## 1. Scope and non-scope

In scope (as a design the later implementation must follow):

- the single admission transaction: what it reads, locks, checks and writes, and what makes it exactly-once (section 4);
- how the Job, the `BIND` obligation and the intent link, and how an unknown `COMMIT` is read back (sections 4.4 to 4.6);
- the decision states `ADMITTED` and `ABORTED_NO_JOB` as `0023` already defines them, abort and expiry behaviour and the pin consequences (sections 5 and 6);
- what the database must enforce and what the application checks (section 7), the grants and DDL that would be forced, listed as `needs-G3` (section 8);
- a native test plan with IDs (section 9) and the open questions (section 10).

Out of scope: any code, migration, grant or test file; the provider registry projection (B04B-P) and the Listing versions (D-LIST), which are separate deliveries; the wallet challenge flow (C-WALLET); the quote path and signing (D-QUOTE, `SIGNING.md`); `BIND` and `SETTLE` signing and relay (A-RELAY); settlement and refund (B-SETTLE); the public route, DTO and error mapping (TV4, TV5); a second intent, pin, wallet or relay store; a new table, role or service; any parameter value (`admit_by` lifetime stays `PENDING_PARAMS`).

Reused stores, not duplicated:

| Concern | Store reused | Source |
|---|---|---|
| intent, quote terms, decision columns | `escrow_intents`, `PostgresEscrowIntentStore`, port `EscrowIntentStore` | `backend/migrations/versions/0023_escrow_intent_schema.py`, `backend/src/gpu_marketplace/repositories/escrow_intents.py`, `backend/src/gpu_marketplace/escrow_intents/ports.py` |
| attachment pin | `storage_attachment_pins` (one pin per intent, never rewritten) | `0023_escrow_intent_schema.py`, `repositories/storage.py` |
| payer binding | `wallet_bindings` and its account lock | `0021_wallet_binding_schema.py`, `repositories/wallet.py` |
| finalized escrow state, `BIND` action | `chain_escrows` (0020), `chain_actions` (0022, `BIND` kind and unique obligation) | `0020_chain_index_schema.py`, `0022_chain_relay_schema.py` |
| Job, reference, FIFO, cancel | `jobs`, `simulation_references`, TX-SUBMIT recipe, `fn_jobs_guard_update` | `repositories/job_submit.py`, `jobs/reference.py`, `0003_phase1b_jobs_guard_update.py`, `docs/design/database-design.md` section 11 |
| Worker fence | `repositories/worker_fence.py` | same path |

## 2. Dependencies and order

B-ADMIT is a later position on TV2's single migration lane, after the revisions it depends on. The order below is the one the existing documents imply; this file does not reserve a revision id (the parent is verified against the single accepted head at implementation time, as in `TV2_B_FIN_SCHEMA_INTERFACE.md` section "Migration parent").

| Predecessor | Why B-ADMIT needs it | State (as read) |
|---|---|---|
| `0023_escrow_intent_schema` (#273) | intent, terms, decision columns, pin | on `main` |
| D-LIST Listing slice, provisionally `0024_listing_versions` | `listing_version`, `price_version`, funded price, Listing commit guard; admission step 4.1 | proposal only (`TV2_D_LIST_PERSISTENCE.md` sections 2 to 5); implemented by a separate session, not on `main` |
| B04B-P provider registration projection | payee and `provider_ref`/`provider_version` check of D-LIST section 6; the registry stream | proposal being written by a separate session; no table on `main` |
| C-WALLET (#280) | wallet binding flow that produces `wallet_bindings` rows | other owner's PR; `0021` store is on `main` |
| #281 / #282 quote path | commit and publish of terms that admission re-reads | other owners' PRs; the quote calls already exist in `repositories/escrow_intents.py` |
| A-IDX / A-RELAY | finalized `BOUND` rows in `chain_escrows`, the `BIND` action lifecycle | schemas on `main` (0020, 0022); no runtime wired |
| D-PRICE (merged calculator) | `amount = price x count x duration`, checked at commit | per D-LIST section 1 |

Until D-LIST and B04B-P land, a funded admission cannot be complete: the Listing version and payee fences it must apply do not exist. Anything built earlier is an inert slice (compare D-LIST section 6.1: "every funded quote refuses").

## 3. Facts the design rests on

All read at `112a42ab` unless noted.

| # | Fact | Path |
|---|---|---|
| F1 | `escrow_intents.state` is `PENDING`, `ADMITTED` or `ABORTED_NO_JOB`; `ck_escrow_intents_decision` ties `decided_at` to a non-`PENDING` state and `job_id` to `ADMITTED` exactly; `uq_escrow_intents_job` makes `job_id` unique | `0023_escrow_intent_schema.py` (`ck_escrow_intents_state`, `ck_escrow_intents_decision`, `uq_escrow_intents_job`) |
| F2 | The update guard freezes any row whose `OLD.state <> 'PENDING'`, the request columns, committed terms and the signature. It does **not** check what a `PENDING` row may change into | `0023_escrow_intent_schema.py` (`fn_escrow_intents_guard_update`) |
| F3 | `job_id` has no foreign key to `jobs` | `0023_escrow_intent_schema.py` (DDL: only `fk_escrow_intents_client`) |
| F4 | `gpm_api_rw` holds `UPDATE` only on quote and signature columns; the decision columns (`state`, `decided_at`, `job_id`) are `SELECT`-only; no other role has any grant on `escrow_intents` | `0023_escrow_intent_schema.py` (`RUNTIME_GRANTS`); test `test_the_api_cannot_decide_or_rewrite_an_intent` in `backend/tests/test_escrow_intent_store_postgres.py` |
| F5 | The port has no admission or abort call and `Intent` carries no `job_id` or `decided_at`; `QuoteResult` lacks `LISTING_UNAVAILABLE`, `LISTING_CHANGED`, `PROVIDER_STALE` | `escrow_intents/ports.py` |
| F6 | Quote calls lock the request-key advisory lock or the intent row, then the account lock `wallet:{user}:{chain}`, then the `escrow_id` lock, then read the clock; refusal order is `INTENT_NOT_FOUND`, `QUOTE_CONFLICT`, `NOT_PENDING`, `DEADLINE_PASSED`, `PAYER_BINDING_STALE` | `repositories/escrow_intents.py` (`_lock_intent`, `_refusal`, `_binding_current`, `_escrow_lock`) |
| F7 | The Worker fence is `lock_worker_shared` (advisory, shared), then row locks and the locator recheck, then `worker_is_held` in a later statement. TX-ALLOCATE uses exactly that order | `repositories/worker_fence.py`, `repositories/allocation.py` |
| F8 | TX-SUBMIT locks the Listing `FOR UPDATE`, reads idempotency, takes the time from the database after the lock, inserts the Job, inserts the single `simulation_references` row from `create_simulation_reference`, appends an audit event, commits once. It does not take the Worker fence today | `repositories/job_submit.py`, `jobs/reference.py` |
| F9 | `jobs` INSERT is granted to the API on nine columns (`client_id`, `listing_id`, `worker_id`, `requested_gpu_count`, `duration_seconds`, `submitted_at`, `idempotency_key`, `request_sha256`, `correlation_id`). `enqueue_seq` is `GENERATED ALWAYS AS IDENTITY`. `(client_id, idempotency_key)` is unique (`uq_jobs_client_idempotency`). There is no funding column on `jobs` | `0002_phase1b_grants.py`, `0001_phase1b_baseline.py` |
| F10 | `fn_jobs_guard_update` allows only `QUEUED>RUNNING`, `QUEUED>CANCELLED`, `RUNNING>COMPLETED`, `RUNNING>FAILED`; the API owns only `QUEUED>CANCELLED` | `0003_phase1b_jobs_guard_update.py` |
| F11 | `gpm_api_rw` has column-level `SELECT` on every column of `chain_escrows` (finalized facts only) | `0020_chain_index_schema.py` (`RUNTIME_GRANTS`) |
| F12 | `chain_actions` has a unique `(kind, obligation_id)` for `BIND`, `SETTLE`, `PUBLISH`, `obligation_id` is a `uuid`; the Manager is the group with insert rights on `BIND` rows by row level security, but "no inserting role yet" for `BIND` and `SETTLE`; `BIND` takes `ESCROW_STATE_PASSED` or `ESCROW_EXPIRED` as a close precondition | `0022_chain_relay_schema.py` (header, `uq_chain_actions_obligation`, precondition CASE); `TV2_B_FIN_SCHEMA_INTERFACE.md` section 3 |
| F13 | A pin is attached to an intent and is never rewritten. `_pinned` counts a pin as holding its object while the intent is not `ABORTED_NO_JOB`; `check_pinnable` returns `ATTACHMENT_TRANSFERRED` for an `ADMITTED` intent and `ATTACHMENT_RELEASED` for an aborted one. "Moves to the Job" therefore means the intent state, not a pin row change | `repositories/storage.py` (`_pinned`), `storage/policy.py` (`check_pinnable`) |
| F14 | Passing `admit_by` decides nothing and releases no pin or refund | `escrow_intents/ports.py` (module text); `B-STORE_attachment_port_PROPOSED.md` section 5 |
| F15 | Lock order D-LIST section 5 (TV1 P7): Worker fence, request-key lock or intent row, Listing, provider registration (after B04B-P), wallet advisory locks of payer and provider sorted by key text, `escrow_id`, Job | `TV2_D_LIST_PERSISTENCE.md` section 5 (read at `9aa97816`) |
| F16 | Chain facts for the sequence: funded `expiresAt` is chain time, `admit_by` is database time, they are never compared; `bind` needs `FUNDED` and `block.timestamp < expiresAt`; a bind made in time may be admitted after `expiresAt` if finalized and before the admission deadline; a `BOUND` escrow with a proven no-Job outcome exits only through `settle(.., 2, ..)`; an unbound one is reclaimed by the payer from `expiresAt` | `docs/architecture/phases/phase3-mvp/c-abi/SIGNING.md` sections 4 and 5; `c-abi/CONTRACTS.md` sections 5.2 (function table) and 11.2 |

## 4. The admission transaction

### 4.1 Reading of the sequence, and a discrepancy to settle first

The sources I read put `BIND` **before** admission:

- the phase plan: "Canonical finalized BOUND and locked recheck of listing/version/wallet/provider/attachment/deadline before exactly one QUEUED Job/reference" (`docs/architecture/phases/phase3-mvp/README.md`, scope paragraph);
- TV5's confirmed S22 semantics: "finalized `BOUND` before admission" (`NORMATIVE_DELTA_C_ABI.md`, TV5 line);
- `SIGNING.md` section 4: the backend "never admits a Job for a stale or aborted intent and should not bind it"; section 5: "A bind made in time can be admitted after `expiresAt`".

The same plan assigns "Admission control, funded Job link, `BIND` obligation" to B-ADMIT (`TV2_B_FIN_SCHEMA_INTERFACE.md` section 6). The brief for this document spoke of one transaction in which the Job and a `BIND` intent link. Read together, the sources give **two** TV2 write points that must not be merged:

| Write point | What it writes | When |
|---|---|---|
| **BIND-ENQUEUE** | one `chain_actions` row of kind `BIND` (`obligation_id` = intent, `business_id` = escrow) | after the escrow is finalized `FUNDED` in `chain_escrows`, under the fence of section 4.3 |
| **ADMIT** (this section) | Job, reference, audit, intent decision `ADMITTED` with `job_id` | after the escrow is finalized `BOUND`, under the same fence |

This is open question Q1 for TV1. If TV1 instead intends the Job and the `BIND` row to be created together, that contradicts the three sources above and changes the RLS and the inserting role; this file does not design it. Everything below assumes the two write points.

### 4.2 ADMIT: the one atomic transaction

`READ COMMITTED`, login `gpm_api_app` (the identity `API_IDENTITY` of `repositories/unit_of_work.py`; the role question is Q4). One unit of work, one `COMMIT`. No signing, RPC, HTTP, sleep or independent nested unit of work while a lock is held.

Input: `intent_id` and the authenticated `client_id` (never from a request body; F6 pattern). A correlation id for the audit event.

**Locks, in the decided order (F15), each taken once:**

| Order | Lock | Notes |
|---|---|---|
| 0 | unlocked locator read: `listing_id` from the intent, `worker_id` from the Listing | immutable columns; every condition is rechecked under the locks (`database-design.md` section 11.1, "unlocked locator read") |
| 1 | `lock_worker_shared(worker_id)` | F7 |
| 2 | `escrow_intents` row `FOR UPDATE` by `(intent_id, client_id)` | the same helper pattern as `_lock_intent`; the request-key advisory lock belongs to create and readback by key only |
| 3 | `gpu_listings` row `FOR UPDATE`; `worker_id` compared with the locator | |
| 4 | provider registration row | only after B04B-P; absent until then |
| 5 | wallet advisory locks of the payer (`wallet:{client}:{chain}`) and of the provider's account, identical keys once, sorted by key text | the payer key is the one `consume_and_bind` takes (F6) |
| 6 | `escrow_id` advisory lock | the decided order lists it; admission does not assign an `escrow_id` (the unique index `uq_escrow_intents_escrow` already protects it), so the lock is for order uniformity. See Q8 |
| 7 | Job rows | admission inserts one new Job and locks no existing one |

The database clock and every read of a binding, projection or Worker hold come **after the last lock wait**. The Job's `submitted_at` is `clock_timestamp()` taken after the Listing lock, as in TX-SUBMIT (F8), so `enqueue_seq` and `submitted_at` are assigned under the Listing lock and FIFO is unchanged.

**Checks, in refusal order** (reusing the E-INTENT order of F6, extended as in D-LIST section 4.3):

1. intent missing or another client's: `INTENT_NOT_FOUND`;
2. `ADMITTED`: replay, return the stored decision and re-check nothing (D-LIST section 4.2 last line); `ABORTED_NO_JOB`: `NOT_PENDING`;
3. `admit_by` reached by the database clock: `DEADLINE_PASSED`;
4. payer binding current by id, version, address and `ACTIVE` state: `PAYER_BINDING_STALE`;
5. terms not committed: `NOT_COMMITTED`; no signature stored: `NOT_PUBLISHED`. (Admission of an unpublished quote is not possible on chain; this is a guard against a caller fault.)
6. Worker held: typed `LISTING_UNAVAILABLE`, so the hold flag is not exposed (D-LIST P7);
7. Listing not `ACTIVE`, or funded price null: `LISTING_UNAVAILABLE`; `listing_version`, `price_version` or unit price different from the stored terms, or `requested_gpu_count` above `total_gpu_count`: `LISTING_CHANGED` (T7: any changed commercial version refuses, even after funding);
8. provider and payee fence of D-LIST section 6: `PROVIDER_STALE`;
9. pin differs from `terms.attachment`: `PIN_MISMATCH`;
10. escrow evidence: a `chain_escrows` row for `(chain_id, contract, deployment_id, escrow_id)` in state `BOUND` (2) whose `payer`, `payee`, `amount` and `expires_at` equal the stored terms. Not present or not `BOUND`: not admissible yet (a retryable outcome, not a decision). Present but with other terms: an integrity failure (`IntentStoreUnavailable` family, D-LIST section 9 "503 for an integrity failure"), never a Client validation error and never a decision.

Refusals 1 to 10 write nothing and leave the intent `PENDING` (a permanent refusal is not an abort; abort is its own decision, section 5).

**Writes, in this order, inside the same transaction:**

1. `INSERT INTO jobs` with the nine granted columns (F9). `worker_id` comes from the locked Listing row, never from the caller; `requested_gpu_count` and `duration_seconds` come from the intent; `idempotency_key` and `request_sha256`: see Q5.
2. `INSERT INTO simulation_references` from `create_simulation_reference(job_id=..., listing_id, worker_id, requested_gpu_count, duration_seconds)`, with `simulation_input` unchanged (`{"workload_profile":"demo-v1"}`, `jobs/reference.py`).
3. `append_audit_event` for the Job, as TX-SUBMIT does (`repositories/audit.py`).
4. `UPDATE escrow_intents SET state = 'ADMITTED', decided_at = clock_timestamp(), job_id = :job` where `state = 'PENDING'`. Zero rows updated is an integrity failure and rolls back everything.

Nothing else is written: no allocation, no capacity change, no `BIND` row, no pin row, no chain action. Admission reserves no GPU: the Job is `QUEUED` and the Manager's TX-ALLOCATE allocates by FIFO as before (F7).

### 4.3 BIND-ENQUEUE (named, not designed)

The same fence (items 1 to 9 of section 4.2, with the escrow finalized `FUNDED` instead of `BOUND`) must hold before a `BIND` action is written, because `SIGNING.md` section 4 says a stale intent should not be bound. Its write is one `chain_actions` row, inserted with the existing atomic-enqueue identity rules (`TV2_B_FIN_SCHEMA_INTERFACE.md` section 4): `kind = BIND`, `business_id` = `escrow_id`, `obligation_id` = `intent_id` (proposed; a `uuid` column, F12), exactly once by `uq_chain_actions_obligation`. The inserting role, the reads that role needs and the shape of the transaction are open (Q2, Q3). No `BIND` insert is authorized by this file.

### 4.4 What makes it exactly-once

| Effect | Mechanism | Source |
|---|---|---|
| one decision per intent | intent row lock first, `WHERE state = 'PENDING'`, once-only transition checked by the guard (section 7), frozen after | F1, F2 |
| one Job per intent | `uq_escrow_intents_job`; the Job insert and the decision share one `COMMIT`; the replay path returns the stored `job_id` | F1 |
| one intent per escrow | `uq_escrow_intents_escrow` on committed terms | `0023` |
| one reference per Job | one insert in the same transaction; `simulation_references.job_id` is the key | F8 |
| one Job per admission request even under a second admission path | `(client_id, idempotency_key)` if the key is chosen (Q5) | F9 |
| one `BIND` per intent | `uq_chain_actions_obligation` | F12 |
| no Job for a stale commercial state | locked reads after the last wait; the commit guard of D-LIST section 2.3 does not cover admission (section 7, option E3) | D-LIST section 4.2 |

### 4.5 Where the Job links

`escrow_intents.job_id` is the link, and `chain_actions.obligation_id = intent_id` gives the `BIND` row's side. There is no column on `jobs`. A "funded Job" is one that some intent references; the anchor obligation's "funded marker" (B-FIN section 2.4, which says "that marker arrives with B-ADMIT") can be that same join, so no `jobs` column is forced. Whether the project prefers an explicit marker is Q6. `job_id` has no foreign key (F3); the effect of a Job purge on it is Q7.

### 4.6 Unknown COMMIT and readback

The admission call raises `CommitOutcomeUnknown` when the unit of work cannot confirm the commit (the `_write` pattern in `repositories/escrow_intents.py`). The caller never resends blindly. The readback is `read_intent`, which locks the intent row, the lock the in-doubt transaction holds, so "absent" means rolled back:

| Readback shows | Meaning | Next step |
|---|---|---|
| `ADMITTED` with `job_id` | the transaction committed | return that decision; the Job is read by `job_id` |
| `PENDING` | rolled back, nothing durable | repeat the admission with the same ids; every check runs again |
| `ABORTED_NO_JOB` | an abort won the race | no Job exists; the refund path is B-SETTLE |

This needs `IntentRecord` to expose the decision (F5): `job_id` and `decided_at` are not on `Intent` today. That is a port amendment, not a new store (Q9).

A crash after `COMMIT` and before the reply leaves a `QUEUED` Job and an `ADMITTED` intent; a repeat returns the same decision. A crash before `COMMIT` leaves nothing. Both are test oracles (section 9).

## 5. Decision states reached

No new state is proposed. `0023` already has the three, and nothing in the sources read requires a fourth.

| Transition | Reached by | Guard conditions needed beyond today's (section 7) |
|---|---|---|
| `PENDING -> ADMITTED` | the transaction of section 4.2 | quote committed and signature stored; `job_id` set; `decided_at` set |
| `PENDING -> ABORTED_NO_JOB` | an abort decision (not authorized; section 6) | `job_id` null (already forced by `ck_escrow_intents_decision`) |
| any decided state -> anything | never | frozen by `fn_escrow_intents_guard_update` (F2) |

Open: whether `ABORTED_NO_JOB` may be reached for an intent whose terms were never committed (an intent with no quote has no escrow; abort then only releases a pin). This follows from the state machine as written and I propose to keep it, but it is Q10.

## 6. Abort, expiry and pin lifecycle

Abort is described so that its consequences are fixed, not so that it can be built.

- **Expiry alone decides nothing.** An intent past `admit_by` stays `PENDING`; its pin stays; the object stays undeletable (F13, F14). Admission refuses it with `DEADLINE_PASSED`. A sweeper or an operator that turns expired intents into `ABORTED_NO_JOB` does not exist and is not proposed here (Q11: owner and trigger).
- **Abort lock order.** An abort takes the intent row `FOR UPDATE` and nothing from the Worker fence, Listing or Job rows: a Worker hold must never block a safe exit (D-LIST section 5, last bullets). Because admission takes the fence **before** the intent row and abort never takes the fence, there is no cycle; both serialize on the intent row, and exactly one decision commits. A binding rule for the later slice: abort takes no Worker, Listing or Job lock after the intent lock.
- **Pin.** After `ABORTED_NO_JOB`, `_pinned` stops counting the pin, so the object becomes deletable and a same-ref replay of the pin returns `ATTACHMENT_RELEASED` (F13). The pin row stays as history. After `ADMITTED`, the pin stays and means "attached to the Job through `job_id`"; a same-ref replay returns `ATTACHMENT_TRANSFERRED`. Neither case rewrites a pin row, so B-ADMIT writes no pin DDL or grant. (Whether the Worker or the Manager ever needs the attachment through the Job is a consumer question, Q12.)
- **Funds after abort.** An abort moves no money and calls no chain. A signed quote can still be funded after an abort (`SIGNING.md` section 4). A funded and unbound escrow is reclaimed by the payer from `expiresAt`; a `BOUND` escrow of an intent proven to have no Job exits only through `settle(.., 2, ..)` (F16). The durable `ABORTED_NO_JOB` is the "proof that no Job exists" B-SETTLE needs; the settlement itself is B-SETTLE.
- **A pending `BIND` after abort.** `authorize_send` of the relay checks the action, lane and stream, not the intent (`TV2_B_FIN_SCHEMA_INTERFACE.md` section 5.1). Nothing in `0022` withdraws a `PENDING` `BIND` when its intent is aborted; the only closes are by finalized proof (F12). So an aborted intent can still end with a `BOUND` escrow and no Job, which the settle path then refunds. Whether that is acceptable or an abort must also stop a `BIND` is Q3.
- **Cancel after admission.** A Client can cancel its own `QUEUED` Job (F10). A funded Job's refund on cancel is B-SETTLE and is not changed here.

## 7. Database enforcement versus application checks

Database side, forced or strongly indicated (all `needs-G3`, none designed beyond the condition):

| ID | Condition | Why it cannot be application-only |
|---|---|---|
| E1 | The `PENDING -> ADMITTED` transition requires `quote_committed_at` and `signature` not null, `job_id` and `decided_at` set; `PENDING -> ABORTED_NO_JOB` requires `job_id` null (the last is already a check) | the current guard only freezes decided rows (F2), so any role that later receives `UPDATE` on the decision columns could write an `ADMITTED` state for an unquoted intent |
| E2 | `job_id` names a Job of the same client, Listing, GPU count and duration as the intent | cross-row condition; F3 shows no foreign key. A foreign key `ON DELETE SET NULL` is **not** an option, because it would violate `(state = 'ADMITTED') = (job_id IS NOT NULL)` when the Job is purged (Q7) |
| E3 | Optional backstop: extend the D-LIST commit guard (`fn_escrow_intents_guard_listing`, section 2.3 there) to the decision transition, so that no writer can admit against a changed Listing | D-LIST section 4.2 says admission relies on the locked checks alone; a backstop like the quote one is possible but is a choice for TV1, not forced |
| E4 | Decision columns `UPDATE` for the admission login only | grants are the one enforcement a bug in the adapter cannot bypass (F4) |

Application side:

- every comparison of stored terms with the locked Listing, binding, provider row and `chain_escrows` row (section 4.2 checks 4 to 10);
- the deadline read after the last lock wait, the Worker hold read after the Listing lock, the refusal order;
- the `simulation_input` shape, the reference computation and the audit event;
- readback and the unknown-`COMMIT` handling.

Reuse of the E-INTENT helpers keeps these in one place: `_lock_intent`, `_binding_current` and `_refusal` of `repositories/escrow_intents.py`. The admission method belongs on the same adapter class, not a second store.

## 8. Grants and DDL that would be forced (needs-G3, not designed)

Listed so the G3 request is exact; none is requested or granted here.

| ID | Item | Basis |
|---|---|---|
| G-1 | `UPDATE (state, decided_at, job_id)` on `escrow_intents` for the one role that owns admission. Q4: the API login (the `jobs` and `simulation_references` insert grants of F9 are the API's, and TX-SUBMIT is an API transaction) is the obvious owner, but the decision is TV1's | F4; `TV2_B_FIN_SCHEMA_INTERFACE.md` section 2.2.1 ("granted only with B-ADMIT, to the role that owns admission") |
| G-2 | Guard extension E1 (and optionally E2, E3) | section 7 |
| G-3 | For BIND-ENQUEUE (if the Manager is the inserter, F12): `SELECT` on `escrow_intents`, `wallet_bindings`, the provider registrations and Listing columns for the Manager, plus a `BIND` insert policy and grant. The `gpm_manager_rw` read of `escrow_intents` is already listed in the B-FIN section 3 matrix but not granted by `0023` | F12; `0023` header text |
| G-4 | ADMIT reads `chain_escrows`: already granted to the API (F11); no change | F11 |
| G-5 | A readiness pin for the new head, the new guard and the new grants; downgrade refuses while a row would be lost, as `0023` does | pattern of `0023` |
| G-6 | If TV1 wants an explicit funded marker on `jobs` (Q6) | S24 in `NORMATIVE_DELTA_C_ABI.md` |

No new role, login, table or service is proposed. Applying any migration to a deployment stays unauthorized.

## 9. Native test plan (all `NOT_RUN`)

Real PostgreSQL 16 on the disposable cluster that passes `db_safety.py`, real login `gpm_api_app` for the API path, barriers rather than sleeps, both commit orders for every race, as in `backend/tests/test_escrow_intent_store_postgres.py`. Fixtures need real priced Listings (D-LIST) and a provider row (B04B-P) before the funded cases can run. The existing test `test_the_api_cannot_decide_or_rewrite_an_intent` currently asserts that `UPDATE escrow_intents SET state = 'ADMITTED'` is refused; the G3'd slice must replace it with the narrower statement that only the admission path may.

| ID | Oracle |
|---|---|
| BA-01 | upgrade from `0023` (or the then-head) gives one head; the guard rejects a `PENDING -> ADMITTED` for an unquoted or unsigned intent; downgrade refuses with a decided row |
| BA-02 | a successful admission writes exactly one Job (`QUEUED`), one reference, one audit event and the `ADMITTED` decision with that `job_id`, in one commit; nothing else changes (no allocation, no pin row, no chain action) |
| BA-03 | double admission, two sessions on one intent: one Job; the other returns the stored decision; `jobs` count is 1 |
| BA-04 | admission replay after commit returns the same `job_id` and re-checks nothing, even after the Listing changed afterwards |
| BA-05 | Listing price edit, pause or resume, and capacity edit against admission, both orders: admission refuses with `LISTING_CHANGED` or `LISTING_UNAVAILABLE` and no Job when the edit committed first; a committed admission is not undone by a later edit |
| BA-06 | payer wallet rebind against admission, both orders: `PAYER_BINDING_STALE` and no Job when the rebind committed first |
| BA-07 | provider wallet rebind and a registry write against admission, both orders; both wallet keys in both lock orders; no deadlock (after B04B-P) |
| BA-08 | Worker hold set against admission, both orders: no Job when the hold committed first; readback and an already decided intent stay available |
| BA-09 | `admit_by` boundary: the clock is read after the intent and Listing lock waits; an admission that waited past the deadline refuses `DEADLINE_PASSED` |
| BA-10 | escrow evidence: no row, `FUNDED` only, and a `BOUND` row with another payer, payee, amount or `expires_at` each write nothing; the mismatch is an integrity failure, not a decision |
| BA-11 | admission against abort, both orders, with the barrier on the intent row: exactly one of `ADMITTED` and `ABORTED_NO_JOB`; never a Job with an aborted intent |
| BA-12 | admission against `pin_attachment` and against object delete: a pin is either taken before the decision or refused after it; a pinned object cannot be deleted while the intent is `ADMITTED` |
| BA-13 | crash before `COMMIT` (connection lost, rolled back) and crash after `COMMIT` (lost reply), the unknown-`COMMIT` fixtures of `test_an_unknown_commit_is_settled_by_the_readback`: readback is conclusive, no second Job, no lost Job |
| BA-14 | admission against TX-SUBMIT and TX-ALLOCATE on the same Listing: FIFO by `enqueue_seq` holds, no GPU over-allocation, no deadlock; the admitted Job is allocated only through the normal path |
| BA-15 | the API login cannot write the decision columns outside the admission statement shape; no other login can; no login can rewrite a decided row |
| BA-16 | an `ABORTED_NO_JOB` intent releases the object for delete and refuses a same-ref pin with `ATTACHMENT_RELEASED`; an `ADMITTED` one refuses with `ATTACHMENT_TRANSFERRED` |
| BA-17 | one `BIND` per intent: a second enqueue of the same obligation is `AlreadyRecorded`, not a second row (only when BIND-ENQUEUE has its own G3) |

## 10. Open questions and what is unverified

For TV1 (decisions), TV3 (C-WALLET, registrar policy), TV4 (D-LIST, D-QUOTE), TV5 (E-INTENT, API):

| # | Question | Owner |
|---|---|---|
| Q1 | Is the sequence two write points (BIND-ENQUEUE after finalized `FUNDED`, ADMIT after finalized `BOUND`, section 4.1), or one transaction that writes the Job and the `BIND` row together? The sources I read say the former | TV1 |
| Q2 | Which role inserts `BIND`? `0022` gives the Manager the policy but "no inserting role yet" for `BIND`; the fence needs Listing, wallet and intent reads that the Manager does not hold today | TV1, TV3 |
| Q3 | Must an abort stop a pending `BIND` (no transition for that exists in `0022`), or is a late `BOUND` with no Job acceptable and refunded by `settle`? | TV1, TV3 |
| Q4 | Which login owns the decision columns: the API login (my proposal, as TX-SUBMIT already is one) or a dedicated one? No new role without a decision | TV1 |
| Q5 | What is the Job's `idempotency_key`/`request_sha256` for an admitted Job: the intent `request_key` (same character set as Job submission, `ports.py`), a derived value, or null? Reuse would collide with a Client's legacy `POST /jobs` key in `uq_jobs_client_idempotency`; null leaves exactly-once to the intent alone | TV1, TV5 |
| Q6 | Is a join through `escrow_intents.job_id` enough as the "funded Job" marker for the anchor guard and for legacy classification (S24), or does TV1 want a column on `jobs`? | TV1 |
| Q7 | `job_id` has no foreign key. How does a Job purge (`0015_job_purge`) interact with an intent that names it, given that `ON DELETE SET NULL` is impossible under the decision check? `UNVERIFIED`: I did not read the purge path against this column | TV1 |
| Q8 | Is the `escrow_id` lock taken at admission only for order uniformity? I see no hazard in taking it and none in omitting it | TV1 |
| Q9 | Port amendment: `IntentRecord`/`Intent` must expose `job_id` and `decided_at`; an admission result type and a typed "escrow not yet bound" outcome are needed. Names and shape are TV4's and TV5's to align; working labels in this file are not a proposal. `LISTING_UNAVAILABLE`, `LISTING_CHANGED`, `PROVIDER_STALE` come from D-LIST section 4.3 and are not in `ports.py` at `112a42ab` | TV4, TV5, TV1 |
| Q10 | May `ABORTED_NO_JOB` apply to an intent with no committed terms (it then only releases a pin)? | TV1 |
| Q11 | Who aborts an intent that stays `PENDING` past `admit_by` and when? Nothing may release its pin until then. No sweeper is proposed | TV1 |
| Q12 | Does any consumer need the attachment through the Job (Worker, Manager) rather than through the intent? This design adds no such path | TV1, TV5 |
| Q13 | Does admission add an audit event type beyond `JOB_SUBMIT`, and does its metadata carry the intent id? TX-SUBMIT's event is `JOB_SUBMIT` with GPU count and duration only | TV1 |
| Q14 | `admit_by` lifetime, and the margin between `expires_at` (chain time) and `admit_by` (database time) are `PENDING_PARAMS` and are not decided here | TV1 |

Not verified:

- the exact row level security text for `BIND` inserts and the Manager's present grants beyond what the `0022` header and `TV2_B_FIN_SCHEMA_INTERFACE.md` section 3 say (I did not read the policy bodies);
- the interaction of `0015_job_purge` with `escrow_intents.job_id` (Q7);
- the contents of #280, #281, #282 and the B04B-P proposal, which were not read; their only use here is the dependency order of section 2;
- `TV2_D_LIST_PERSISTENCE.md` is read from its proposal branch, not from `main`; if it changes before it lands, sections 4.2 and 7 follow it;
- whether `admit_by` and the deployment's `MAX_QUOTE_TTL` margin can ever make a finalized `BOUND` arrive after `admit_by` (`SIGNING.md` section 5 says "at the deadline or later there is no admission"; the practical rate is a parameter question, Q14);
- no test was run and no command was executed against a database for this file.

## 11. Authority and next gate

This document is documentation only. It authorizes no admission, abort, `BIND` enqueue, settlement or refund, pin transfer or release on expiry alone, no new grant or role, no migration execution and no runtime activation. The next gate is TV1's answer to Q1 to Q4, then a scoped G3 naming the exact DDL and ACL for the first B-ADMIT slice (section 8), after the D-LIST Listing slice and B04B-P have landed. Code starts only after that G3.
