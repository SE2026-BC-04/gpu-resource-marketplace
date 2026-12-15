# TV2 proposal: B-ADMIT preparation (atomic funded admission)

**Delivery ID:** B-ADMIT (preparation). **Change class:** L3 (schema, grants, transaction order). **Revision 2**, which applies `DEC-P3-BADMIT-PREPARATION-01` (TV1, PR comment on #286 at head `616ec8ba`).

**Status: PROPOSED, preparation only. This document authorizes nothing.** It is not acceptance of B-ADMIT, D-LIST, D-QUOTE or E-INTENT, and it is not exact-SQL G3, source landing approval, production migration authority or B-ADMIT acceptance. Admission, abort, `BIND` enqueue, settlement or refund, pin transfer or release on expiry alone, new grants or roles, migration execution, funded activation and runtime activation are **not** authorized by it. Any DDL or ACL named below, and any code, needs its own scoped G3 on exact SQL or exact code, on a candidate based on the accepted predecessor. No migration, grant, port or adapter change exists for this proposal. Runtime activation stays HOLD.

**Reads against:** `origin/main` at `112a42ab` (the merge of #273). D-LIST text is read from `origin/docs/p3-d-list-persistence` (#277, proposal, not on `main`). The decisions recorded on #277 (`DEC-P3-DLIST-COMMERCIAL-FENCE-02`, `DEC-P3-DLIST-DESIGN-CLOSEOUT-03`), #285 (`DEC-P3-B04BP-PREPARATION-01`) and #289 (`DEC-P3-DLIST-0024-REVIEW-01`) are cited by their decision ids. Where this file cites a path it names the file read at that revision. Anything not verified is marked `UNVERIFIED` and listed in section 14.

B-ADMIT and B-SETTLE remain separate deliveries. This file designs admission and the no-Job decision only.

## 1. Scope and non-scope

In scope (as a design the later implementation must follow):

- the funded cutover and the database backstop that stops a Job being created without an admitted intent (section 5);
- the two TV2 write points, the domain-authorized `BIND` attempt boundary and the late-`BOUND` no-Job exit (section 6);
- the single admission transaction: reads, locks including both stream fences, checks, writes, exactly-once mechanisms, linkage and unknown-`COMMIT` readback (section 7);
- decision states, abort and its discovery (section 8);
- the admitted pin lifecycle and Job purge (section 9);
- the typed port contract (section 10);
- database enforcement versus application checks, grants and DDL as `needs-G3` (sections 11 and 12);
- a native test plan with IDs (section 13) and the questions that remain (section 14).

Out of scope: any code, migration, grant or test file; the Listing versions (D-LIST), the provider registration projection (B04B-P), the wallet challenge flow (C-WALLET), the quote path and signing (D-QUOTE, `SIGNING.md`), relay signing and broadcast (A-RELAY), settlement and refund execution (B-SETTLE), cleanup execution (B-CLEAN), the public route, DTO and error mapping (TV4, TV5); a second intent, pin, wallet or relay store; a new table, role or service; any parameter value (`admit_by` lifetime and the chain-expiry margin stay `PENDING_PARAMS`).

Reused stores, not duplicated:

| Concern | Store reused | Source |
|---|---|---|
| intent, quote terms, decision columns | `escrow_intents`, `PostgresEscrowIntentStore`, port `EscrowIntentStore` | `backend/migrations/versions/0023_escrow_intent_schema.py`, `backend/src/gpu_marketplace/repositories/escrow_intents.py`, `backend/src/gpu_marketplace/escrow_intents/ports.py` |
| attachment pin | `storage_attachment_pins` (one pin per intent, never rewritten) | `0023_escrow_intent_schema.py`, `repositories/storage.py` |
| payer binding | `wallet_bindings` and its account lock | `0021_wallet_binding_schema.py`, `repositories/wallet.py` |
| finalized escrow state, stream fence, `BIND` action | `chain_escrows`, `indexer_checkpoints` (0020); `chain_actions` (0022) | `0020_chain_index_schema.py`, `0022_chain_relay_schema.py`, `repositories/chain_index.py` |
| Job, reference, FIFO, cancel, purge | `jobs`, `simulation_references`, TX-SUBMIT recipe, `fn_jobs_guard_update`, `fn_jobs_guard_delete` | `repositories/job_submit.py`, `jobs/reference.py`, `0003`, `0004`, `0015_job_purge.py`, `docs/design/database-design.md` section 11 |
| Worker fence | `repositories/worker_fence.py` | same path |

## 2. Dependencies and order

B-ADMIT is a later position on TV2's single migration lane, after the revisions it depends on. This file reserves no revision id (the parent is verified against the single accepted head when the candidate is made, as in `TV2_B_FIN_SCHEMA_INTERFACE.md` section "Migration parent").

| Predecessor | Why B-ADMIT needs it | State (as read) |
|---|---|---|
| `0023_escrow_intent_schema` (#273) | intent, terms, decision columns, pin | on `main` |
| D-LIST Listing slice, provisionally `0024` (#289) | `listing_version`, `price_version`, funded price, Listing commit guard | candidate on HOLD for G3 (`DEC-P3-DLIST-0024-REVIEW-01`); not on `main` |
| B04B-P provider registration projection (#285) | payee, `provider_ref` and version, provider binding, the registry stream, pending-provider-change fence | proposal, preparation authorized (`DEC-P3-B04BP-PREPARATION-01`); no table on `main` |
| C-WALLET (#280) | wallet binding flow that produces `wallet_bindings` rows | other owner's PR; the `0021` store is on `main` |
| #281 / #282 quote path | commit and publish of terms that admission re-reads | other owners' PRs |
| A-IDX / A-RELAY | finalized `FUNDED` and `BOUND` rows in `chain_escrows`, `BIND` action lifecycle, relay authorization seam (R286-02) | schemas on `main` (0020, 0022); no runtime wired; the relay seam is Agent B's |
| B-STORE / B-CLEAN | attachment authority and lawful cleanup after a Job (R286-04) | B-STORE in Draft; B-CLEAN separate |
| D-PRICE (merged calculator) | `amount = price x count x duration` checked at commit | per D-LIST section 1 |

TV1's direction is not to wait for every dependency: independent pure preparation, the `BIND` action factory integration and transaction scaffolding can start now, and B-DIS, FaucetStore and settlement preparation proceed in parallel. A funded admission is still not complete or activatable until D-LIST, B04B-P and the cutover mechanism of section 5 land.

## 3. Facts the design rests on

All read at `112a42ab` unless noted.

| # | Fact | Path |
|---|---|---|
| F1 | `escrow_intents.state` is `PENDING`, `ADMITTED` or `ABORTED_NO_JOB`; `ck_escrow_intents_decision` ties `decided_at` to a non-`PENDING` state and `job_id` to `ADMITTED` exactly; `uq_escrow_intents_job` makes `job_id` unique | `0023_escrow_intent_schema.py` |
| F2 | The update guard freezes any row whose `OLD.state <> 'PENDING'`, the request columns, committed terms and the signature. It does **not** check what a `PENDING` row may change into | `0023_escrow_intent_schema.py` (`fn_escrow_intents_guard_update`) |
| F3 | `job_id` has no foreign key to `jobs` | `0023_escrow_intent_schema.py` (only `fk_escrow_intents_client`) |
| F4 | `gpm_api_rw` holds `UPDATE` only on quote and signature columns; the decision columns are `SELECT`-only; no other role has a grant on `escrow_intents` | `0023_escrow_intent_schema.py` (`RUNTIME_GRANTS`); `test_the_api_cannot_decide_or_rewrite_an_intent` in `backend/tests/test_escrow_intent_store_postgres.py` |
| F5 | The port has no admission or abort call; `Intent` carries no `job_id` or `decided_at`; `QuoteResult` lacks `LISTING_UNAVAILABLE`, `LISTING_CHANGED`, `PROVIDER_STALE` | `escrow_intents/ports.py` |
| F6 | Quote calls lock the request-key advisory lock or the intent row, then the account lock `wallet:{user}:{chain}`, then the `escrow_id` lock, then read the clock; refusal order is `INTENT_NOT_FOUND`, `QUOTE_CONFLICT`, `NOT_PENDING`, `DEADLINE_PASSED`, `PAYER_BINDING_STALE` | `repositories/escrow_intents.py` |
| F7 | The Worker fence is `lock_worker_shared` (advisory, shared), then row locks and the locator recheck, then `worker_is_held` in a later statement. TX-ALLOCATE uses that order. `fn_jobs_guard_delete` refuses a non-owner delete without that shared lock | `repositories/worker_fence.py`, `repositories/allocation.py`, `0015_job_purge.py` |
| F8 | TX-SUBMIT locks the Listing `FOR UPDATE`, reads idempotency, takes the time from the database after the lock, inserts the Job, inserts the one `simulation_references` row from `create_simulation_reference`, appends an audit event, commits once. It does not take the Worker fence today | `repositories/job_submit.py`, `jobs/reference.py` |
| F9 | `jobs` INSERT is granted to the API on nine columns (`client_id`, `listing_id`, `worker_id`, `requested_gpu_count`, `duration_seconds`, `submitted_at`, `idempotency_key`, `request_sha256`, `correlation_id`). `enqueue_seq` is `GENERATED ALWAYS AS IDENTITY`. `(client_id, idempotency_key)` is unique. The pair `idempotency_key`/`request_sha256` has a CHECK permitting both NULL (TV1, Q5). There is no funding column on `jobs` | `0002_phase1b_grants.py`, `0001_phase1b_baseline.py` |
| F10 | `fn_jobs_guard_update` allows only `QUEUED>RUNNING`, `QUEUED>CANCELLED`, `RUNNING>COMPLETED`, `RUNNING>FAILED`; the API owns only `QUEUED>CANCELLED` | `0003_phase1b_jobs_guard_update.py` |
| F11 | `gpm_api_rw` has column-level `SELECT` on `chain_escrows` (finalized facts only) | `0020_chain_index_schema.py` (`RUNTIME_GRANTS`) |
| F12 | `chain_actions` has a unique `(kind, obligation_id)` for `BIND`, `SETTLE`, `PUBLISH`; `obligation_id` is a `uuid`; the Manager group has the insert policy but "no inserting role yet" for `BIND`/`SETTLE`; the relay lock order is lane, action, transaction hash, then rows | `0022_chain_relay_schema.py` (header, `uq_chain_actions_obligation`); `repositories/chain_relay.py` (module text, `_lock_lane`, `_lock_action`); `TV2_B_FIN_SCHEMA_INTERFACE.md` section 3 |
| F13 | A pin is attached to an intent and never rewritten. `_pinned` counts a pin as holding its object while the intent is not `ABORTED_NO_JOB`, so an `ADMITTED` intent retains it even after the Job is gone; `check_pinnable` returns `ATTACHMENT_TRANSFERRED` for `ADMITTED` and `ATTACHMENT_RELEASED` for aborted | `repositories/storage.py` (`_pinned`), `storage/policy.py` (`check_pinnable`) |
| F14 | Passing `admit_by` decides nothing and releases no pin or refund | `escrow_intents/ports.py` (module text); `B-STORE_attachment_port_PROPOSED.md` section 5 |
| F15 | Canonical lock order after `DEC-P3-DLIST-COMMERCIAL-FENCE-02` P7 and `DEC-P3-B04BP-PREPARATION-01` Q1: Worker fence (shared, first), intent row, Listing, **registry stream fence**, sorted and deduplicated wallet locks, escrow identity, Job and later rows. `READ COMMITTED`; the Worker hold and every currentness fact are re-read in later statements after the waits | decisions on #277 and #285; `TV2_D_LIST_PERSISTENCE.md` section 5 |
| F16 | Chain facts: funded `expiresAt` is chain time, `admit_by` is database time, never compared; `bind` needs `FUNDED` and `block.timestamp < expiresAt`; a bind made in time may be admitted after `expiresAt` if finalized and before the admission deadline; a `BOUND` escrow with a proven no-Job outcome exits only through `settle(.., 2, ..)`; an unbound one is reclaimed by the payer from `expiresAt` | `docs/architecture/phases/phase3-mvp/c-abi/SIGNING.md` sections 4 and 5; `c-abi/CONTRACTS.md` sections 5.2 and 11.2 |
| F17 | The stream fence is the transaction advisory lock `chain_index:{chain}:{contract}:{deployment}`, taken **exclusively** (`pg_advisory_xact_lock`) by the indexer adapter, by `close_action` and by the `0020` guard functions. A reader takes `pg_advisory_xact_lock_shared` on the same hashed key; shared and exclusive on one key already conflict, so **no DDL and no second namespace** is needed (see G-5). A checkpoint can be quarantined with only `indexer_checkpoints` changing | `repositories/chain_index.py` (`_lock`), `repositories/chain_relay.py` (`close_action`), `0020_chain_index_schema.py` (`_LOCK_STREAM`, `quarantine_reason`) |
| F18 | `repositories/job_purge.py` and `0015_job_purge.py` read `jobs`, `allocations`, `execution_attempts`, `workers`; neither names `escrow_intents`. Purging a Job that an intent names is therefore not blocked and leaves `job_id` dangling | `repositories/job_purge.py`, `0015_job_purge.py` (`READ_NAMES`, grants) |
| F19 | `authorize_send` of the relay checks action, lane and stream, not intent eligibility | `TV2_B_FIN_SCHEMA_INTERFACE.md` section 5.1 (not re-read in code at `112a42ab`; `UNVERIFIED` against `chain_relay.py`, see section 14) |

## 4. Record of TV1 decisions applied

Every item of `DEC-P3-BADMIT-PREPARATION-01` is applied once. Nothing here changes an accepted decision.

| Item | Applied in | Short form |
|---|---|---|
| R286-01 (P2) | section 5 | funded cutover with a database backstop, no unfunded bypass |
| R286-02 (P2) | section 6 | domain-authorized first or new `BIND` attempt; reconcile in-flight; late `BOUND` keeps a refund obligation |
| R286-03 (P2) | section 7 | both stream fences, finalized escrow and attachment authority re-proved under locks |
| R286-04 (P2) | section 9 | admitted pin lifecycle and purge, with B-CLEAN |
| Q1 | sections 6, 7 | two write points; one ADMIT transaction creates one Job, one reference, one `JOB_SUBMIT` audit event, one immutable decision; no allocation, no second `BIND` |
| Q2 | sections 6, 12 | Manager owns `BIND` enqueue; narrow read/insert grants and RLS on existing `chain_actions`; no broad relay access; frozen C-ABI action identity; one `BIND` per intent |
| Q3 | section 6 | see R286-02 |
| Q4 | sections 7, 12 | Client ADMIT through the existing API/Admission unit of work with DB-enforced decision and Job consistency; abort maintenance may need a separately scoped existing Manager/Maintenance capability |
| Q5 | section 7.4 | NULL for both `jobs.idempotency_key` and `jobs.request_sha256`; the intent and its immutable committed quote are the exactly-once key |
| Q6 | sections 5, 7.5 | `escrow_intents.job_id` is the funded marker; no duplicate marker |
| Q7 | section 9 | decided state immutable; no `ON DELETE SET NULL`; B-CLEAN defines cleanup and minimal readback |
| Q8 | section 7.2 | escrow identity lock retained in the approved order |
| Q9 | section 10 | typed port extension; retryable not-finalized distinguished from mismatch, quarantine, dependency failure; decided replay without fresh commercial checks |
| Q10 | section 8 | durable atomic `ABORTED_NO_JOB` on an uncommitted intent allowed |
| Q11 | section 8 | Manager/Maintenance owns abort discovery; `admit_by` is a candidate predicate only |
| Q12 | section 9.3 | existing pin provided through the admitted Job to the authorized identity; TV5 owns consumer wiring |
| Q13 | section 7.3 | reuse `JOB_SUBMIT` audit event, minimal correlation metadata |
| Q14 | section 14 | `admit_by` lifetime and chain-expiry margin stay `PENDING_PARAMS` |

## 5. Funded cutover and the database backstop (R286-01)

### 5.1 The gap

TX-SUBMIT and the nine-column API `INSERT` on `jobs` (F8, F9) can create a `QUEUED` Job with no escrow. A new admission route does not change that: any API-login statement can still insert a Job. A column grant lists columns, not statement shape, so it cannot say "only as part of an admission". The S22 and S24 rules (a Job in funded mode has exactly one admitted intent) therefore cannot rest on HTTP routing, on a convention, or on the grant alone.

### 5.2 Required behaviour (decided by TV1; mechanism is a G3 matter)

- **Before the approved cutover:** existing Phase 2 behaviour is preserved exactly. The backstop is inert and `POST /jobs` is unchanged.
- **After the cutover:** every **new** Job has exactly one canonical admitted intent (`escrow_intents.job_id = jobs.id`, `state = 'ADMITTED'`) and matching finalized escrow evidence, and it can only be created through the authorized atomic admission path.
- **Legacy Jobs** created before the cutover stay as they are and are never retro-charged or retro-funded.
- **No funded activation** before safe exits, cutover verification and G4.

### 5.3 Proposed backstop (all `needs-G3`, named so the G3 request is exact)

| ID | Element | Intent |
|---|---|---|
| CUT-1 | A deferred commit-time check on `jobs` `INSERT` (a `DEFERRABLE INITIALLY DEFERRED` constraint trigger, the pattern `0010_settlement_fence.py` already uses) that, in funded mode, requires at commit exactly one `escrow_intents` row with `job_id = NEW.id`, `state = 'ADMITTED'`, matching client, Listing, GPU count and duration, and a `chain_escrows` row in state `BOUND` equal to the intent's committed terms | closes the direct-`INSERT` bypass for every login that can insert a Job; it fires at `COMMIT`, so the Job insert and the decision of the same transaction satisfy it, and a Job inserted alone fails the commit |
| CUT-2 | The mirror: a deferred check on the `ADMITTED` transition that requires the Job to exist, with the intent's client, Listing, GPU count, duration and a non-purged Job | closes the other direction (an intent that claims a Job that was never created); this is condition E2 of section 11 |
| CUT-3 | A funded-mode marker the API login **cannot write** and the check reads. Where the marker lives and how legacy Jobs are separated (for example a one-time boundary on `jobs.enqueue_seq`, which is database-owned and monotonic) is **not decided here**. A new table is not allowed; an existing owned object or catalog setting must carry it | the mode must not be a request-time or caller-supplied value |
| CUT-4 | A readiness pin for the exact deferred-trigger definition, its `WHEN` predicate and the marker, in the style `DEC-P3-DLIST-0024-REVIEW-01` R289-01 demands: exact deparsed definition, not just a name | a same-name substituted trigger must not pass readiness |
| CUT-5 | Downgrade refuses while any funded Job, `ADMITTED` intent or `BIND` exists; restore from a backup is checked by the same readiness pin | the safe-exit and no-retro-fund properties must survive downgrade and restore |

The check must not depend on a role: it is a database-boundary rule that applies to the admission login, the API login's `POST /jobs` statement, and any other login that can insert into `jobs`. The deferred form is chosen because the Job must exist **before** the intent's `job_id` can point at it (ordering of section 7.2), and an immediate trigger would refuse the Job insert.

Native negatives under **real runtime logins** (section 13, BA-18 to BA-21): after the cutover a direct `INSERT INTO jobs` by `gpm_api_app` with no intent fails at `COMMIT`; an insert with an intent of another client, another Listing, another count or another duration fails; two Jobs named by one intent fail (also by `uq_escrow_intents_job`); a Job whose escrow is not `BOUND` or not equal to the terms fails; before the cutover the same insert succeeds as today; a legacy Job is untouched.

Open: the exact marker, the exact legacy boundary, and whether CUT-1 runs `SECURITY INVOKER` (the API holds `SELECT` on `chain_escrows`, F11) or `SECURITY DEFINER`; all in Q15 and Q16.

## 6. The two write points, the `BIND` attempt boundary and late `BOUND`

### 6.1 Sequence (Q1, accepted)

The sources put `BIND` before admission (phase plan README scope paragraph; TV5's S22 confirmation in `NORMATIVE_DELTA_C_ABI.md`; `SIGNING.md` sections 4 and 5). TV1 confirms two separate write points and no merged transaction:

| Write point | Condition | What it writes |
|---|---|---|
| **BIND-ENQUEUE** | canonical finalized `FUNDED` in `chain_escrows` plus the complete fence of section 7 | one `chain_actions` row of kind `BIND`, `obligation_id` = intent, `business_id` = escrow, frozen C-ABI action identity |
| **ADMIT** | canonical finalized `BOUND` plus full locked revalidation | one `QUEUED` Job, one `simulation_references`, one `JOB_SUBMIT` audit event, one immutable `ADMITTED` decision with `job_id` |

ADMIT does not allocate and does not enqueue a second `BIND`. Existing FIFO allocation stays authoritative.

### 6.2 Manager owns `BIND` enqueue (Q2)

The Manager is the owner. It needs only what the fence reads: narrow `SELECT` on the intent, binding, Listing, provider and escrow evidence columns it checks, plus the `BIND` insert policy and grant on the existing `chain_actions` (F12). No broad relay access, no new role or login. One `BIND` per intent comes from `uq_chain_actions_obligation`; the action identity follows the frozen C-ABI encoding and is not designed here.

### 6.3 New attempt versus reconciliation of an existing attempt (R286-02)

The relay's `authorize_send` does not inspect intent eligibility (F19), so enqueue under the fence alone is necessary but not sufficient: a `PENDING` `BIND` row can outlive the intent state that made it legitimate. Two cases are distinguished and must not be merged:

| Case | Rule |
|---|---|
| **A first or new attempt** (an action with no persisted attempt yet, or a request for a fresh attempt) | A domain-authorized boundary must refuse a stale, expired, held or aborted intent **before** any new binding work starts (before signing or broadcasting). This boundary is a read decision made from the domain fence, not a lock held across the relay |
| **Reconciliation of an existing attempt** (an unknown, in-flight or broadcast attempt) | Uses its **original action id, nonce and persisted bytes** under the existing relay rules. No blind cancellation, no nonce release, no new action id, no domain refusal. The intent state is irrelevant to reconciling bytes already authorized |

Constraints on the seam, all from TV1's text:

- It runs **before** the relay lane and action locks. Domain locks are never acquired after a relay lane or action lock (F12 order), so the check is a separate short transaction in the domain order of section 7.2 and releases its locks before the relay starts.
- No database lock is held over signing or RPC.
- It promises no revocation of bytes already authorized or broadcast. The window between the check and signing is accepted and is covered by the refund obligation below.
- The smallest seam is coordinated by TV1/Agent B (relay), TV3 (ABI and security semantics) and TV2 (the read and its fence). This file names the requirement and the lock order only; it does not design `authorize_send`.

### 6.4 A late `BOUND` after a no-Job decision

Expiry proves neither a rollback nor the absence of funds, and an abort moves no money (F16, F13). If a `BIND` was authorized before an abort and finalizes `BOUND` after `ABORTED_NO_JOB` is durable:

- the intent is never admitted: the decision is immutable and admission refuses a decided intent;
- the escrow is `BOUND` with no Job, whose only exit is `settle(.., 2, ..)`; the **exactly-once refund obligation** must therefore exist and be derivable from the durable pair (`ABORTED_NO_JOB`, finalized `BOUND`), keyed by the intent so it is created once;
- creating the settle action and executing it is B-SETTLE and is not authorized here. B-ADMIT's contribution is that the aborted decision is durable, immutable, readable without a Job, and survives the cleanup of section 9.

If instead the `BIND` was never authorized and the escrow stays `FUNDED`, the payer reclaims it from `expiresAt`; nothing in B-ADMIT acts on that.

## 7. ADMIT: the one atomic transaction

### 7.1 Shape

`READ COMMITTED`, one unit of work, one `COMMIT`, login per Q4 (the API/Admission unit of work, sections 11 and 12). No signing, RPC, HTTP, sleep or independent nested unit of work while a lock is held. Input: `intent_id` and the authenticated `client_id` (never from a request body), and a correlation id for the audit event.

### 7.2 Locks, in the decided order, each taken once

The BIND-ENQUEUE check (section 6) takes the same locks 0 to 6 with the escrow in `FUNDED` and writes the `BIND` row instead of the Job.

| Order | Lock | Notes |
|---|---|---|
| 0 | unlocked locator read: `listing_id` from the intent, `worker_id` from the Listing | immutable columns; every condition is rechecked under the locks |
| 1 | `lock_worker_shared(worker_id)` | F7; the one `gpm:worker-key:` namespace, no second one |
| 2 | `escrow_intents` row `FOR UPDATE` by `(intent_id, client_id)` | the helper pattern of `_lock_intent` |
| 3 | `gpu_listings` row `FOR UPDATE`; `worker_id` compared with the locator | |
| 4 | **stream fences**, shared mode, for **both** streams the evidence comes from: the registry stream (provider, payee) and the JobEscrow stream (finalized escrow), keyed `chain_index:{chain}:{contract}:{deployment}` with each stream's own pinned deployment, taken in a **deterministic common order** (ascending by the key text, so two operations with the same two streams cannot cross). Registry and escrow deployment keys come from one validated manifest and are never compared with each other | R286-03; F15, F17. The shared mode needs no DDL (F17, G-5); the adapter of #292 takes it |
| 5 | wallet advisory locks of the payer (`wallet:{client}:{chain}`) and of the provider's account, identical keys once, sorted by key text | the payer key is the one `consume_and_bind` takes (F6) |
| 6 | the escrow identity advisory lock (`escrow_id`) | retained (Q8) for operations competing on the same escrow, in the approved order; the unique index `uq_escrow_intents_escrow` is the storage-level guard and the lock keeps the order uniform and the lock graph complete |
| 7 | Job rows | admission inserts one new Job and locks no existing one |

The indexer takes its stream fence first and no Worker, Listing, intent or wallet lock; `close_action` takes the stream fence after the relay lane and action locks and holds no domain lock (F12, F17); wallet rebind and registry writers take the stream fence before wallet locks and never an intent lock after a Listing or Job lock (`DEC-P3-B04BP-PREPARATION-01` Q1 graph). The complete graph, including the new shared mode, is proven in the G3 candidate and by BA-07, BA-22 and BA-23.

The database clock and every read of a binding, projection, checkpoint, Worker hold and escrow row come **after the last lock wait**, in later `READ COMMITTED` statements. The Job's `submitted_at` is `clock_timestamp()` taken after the Listing lock, as in TX-SUBMIT (F8), so `enqueue_seq` and `submitted_at` are assigned under the Listing lock and FIFO is unchanged.

### 7.3 Checks, in refusal order, and the evidence they need

After all waits, re-read and recheck. Refusals before 7 write nothing and leave the intent `PENDING`; a refusal is not an abort.

1. intent missing or another client's: `INTENT_NOT_FOUND`;
2. `ADMITTED`: **decided replay**, return the stored decision with **no fresh commercial checks**; `ABORTED_NO_JOB`: return the stored decision (a decided intent never re-enters admission, Q9). Both return before any of the checks below;
3. `admit_by` reached by the database clock: `DEADLINE_PASSED`;
4. payer binding current by id, version, address and `ACTIVE`: `PAYER_BINDING_STALE`;
5. terms not committed: `NOT_COMMITTED`; no signature stored: `NOT_PUBLISHED`;
6. Worker held, or its currentness cannot be established: `LISTING_UNAVAILABLE` (the hold flag is not exposed);
7. Listing not `ACTIVE`, funded price null, `listing_version` or `price_version` or unit price different from the stored terms, or `requested_gpu_count` above `total_gpu_count`: `LISTING_UNAVAILABLE` or `LISTING_CHANGED`;
8. provider and payee fence: registry deployment key, exact Worker identity, finalized active ref and version, wallet matching the terms, provider binding id matching the current `ACTIVE` binding, both streams not quarantined and their freshness evidence valid (`DEC-P3-B04BP-PREPARATION-01` Q2): `PROVIDER_STALE`; an unverifiable, missing or quarantined stream or projection is a trusted-state dependency failure and not a Client validation error;
9. **escrow evidence (R286-03).** A `BOUND` row alone is insufficient. Recheck, after the waits and under the JobEscrow stream fence: the pinned JobEscrow deployment (chain, contract, deployment id); the exact finalized event and projection provenance of the `BOUND` transition; the checkpoint is not quarantined and its finality and currentness evidence is verifiable; and the complete immutable escrow identity and terms (`escrow_id`, payer, payee, amount, `expires_at`, deployment) equal the intent's committed terms. Not yet present or not yet `BOUND`: **retryable, not finalized yet**. Present with other terms, or quarantined, or unverifiable: **verified integrity failure or dependency failure**, never a Client validation error and never a decision. No RPC under locks: the evidence is the already-indexed finalized row;
10. **attachment authority (R286-03).** Revalidate the actual pin authority, not the quote's reconstruction of it: the owner, the **immutable full object reference** (including the version the pin recorded), the expected content version, hash and size, and the source lineage, with the TEMP_JOB direct pin distinguished from the DURABLE_USER snapshot (`snapshot_to_temp`, `B-STORE_attachment_port_PROPOSED.md`, `attachments/consumer.py`). Comparing the quote's attachment terms with the same pin from which they were reconstructed proves nothing independent and is not accepted as validity: the check must read the object and lineage rows. Mismatch: `PIN_MISMATCH`. Pin and delete stay serialized through the existing object locks; **no object-store I/O under any lock**.

Refusal 8 uses the typed names of D-LIST section 4.3 and `DEC-P3-DLIST-COMMERCIAL-FENCE-02`; the final names and mapping are in section 10.

### 7.4 Writes, in this order, inside the same transaction

1. `INSERT INTO jobs` with the nine granted columns (F9). `worker_id` comes from the locked Listing, never from the caller; `requested_gpu_count` and `duration_seconds` come from the intent. **`idempotency_key` and `request_sha256` are both NULL** (Q5), which the existing pair CHECK permits. The Client's legacy request key is not reused and no second request fingerprint is invented. Exactly-once is the intent plus its immutable committed quote.
2. `INSERT INTO simulation_references` from `create_simulation_reference(job_id=..., listing_id, worker_id, requested_gpu_count, duration_seconds)`, with `simulation_input` unchanged (`{"workload_profile":"demo-v1"}`, `jobs/reference.py`).
3. `append_audit_event` for the Job as TX-SUBMIT does (`repositories/audit.py`): the existing `JOB_SUBMIT` type with GPU count and duration, plus only minimal approved correlation metadata (the intent id) if the G3 candidate needs one (Q13). No raw quote signature, wallet secret or sensitive storage detail in the event or any log; no new event type for naming.
4. `UPDATE escrow_intents SET state = 'ADMITTED', decided_at = clock_timestamp(), job_id = :job WHERE state = 'PENDING'`. Zero rows updated is an integrity failure and rolls back the whole transaction.

Nothing else is written: no allocation, no capacity change, no `BIND` row, no pin row, no chain action.

### 7.5 Exactly-once and linkage

| Effect | Mechanism | Source |
|---|---|---|
| one decision per intent | intent row lock first, `WHERE state = 'PENDING'`, frozen after | F1, F2 |
| one Job per intent | `uq_escrow_intents_job`; the Job insert and the decision share one `COMMIT`; replay returns the stored `job_id` | F1 |
| no Job without an admitted intent | deferred commit-time check CUT-1 | section 5 |
| no `ADMITTED` without a matching Job | deferred check CUT-2 | section 5 |
| one intent per escrow | `uq_escrow_intents_escrow` on committed terms | `0023` |
| one reference per Job | one insert in the same transaction; `simulation_references.job_id` is the key | F8 |
| no collision with the legacy request key | both Job idempotency columns NULL | Q5, F9 |
| one `BIND` per intent | `uq_chain_actions_obligation`, `obligation_id = intent_id` | F12 |
| no Job for a stale commercial or chain state | locked reads after the last wait (section 7.2) | F15 |

`escrow_intents.job_id` is the funded marker and the link (Q6); `chain_actions.obligation_id = intent_id` is the `BIND` side. No column on `jobs` and no second marker are added without a proven need. Anchor eligibility and cutover guards read this authority (S24; B-FIN section 2.4 "that marker arrives with B-ADMIT").

### 7.6 Unknown `COMMIT` and readback

The admission call raises `CommitOutcomeUnknown` when the unit of work cannot confirm the commit (the `_write` pattern of `repositories/escrow_intents.py`). The caller never resends blindly. The readback takes the intent row lock, the lock the in-doubt transaction holds, so "absent" means rolled back:

| Readback shows | Meaning | Next step |
|---|---|---|
| `ADMITTED` with `job_id` | the transaction committed | return that decision; the Job is read by `job_id` |
| `PENDING` | rolled back, nothing durable | repeat the admission with the same ids; every check runs again |
| `ABORTED_NO_JOB` | an abort won the race | no Job exists; the refund obligation of section 6.4 applies |

The same applies to an abort whose commit is unknown: the readback shows `ABORTED_NO_JOB` (committed; a Job cannot exist) or `PENDING` (rolled back). Both outcomes are test oracles (BA-13, BA-24). Readback is signature-free and owner-only, and a hold never blocks it.

## 8. Decision states, abort and discovery

No new state. `0023` has the three and nothing in the sources needs a fourth.

| Transition | Reached by | Guard conditions needed beyond today's (section 11) |
|---|---|---|
| `PENDING -> ADMITTED` | the transaction of section 7.4 | quote committed and signature stored; `job_id` and `decided_at` set; Job exists and matches |
| `PENDING -> ABORTED_NO_JOB` | an abort decision (not authorized here) | `job_id` null (already `ck_escrow_intents_decision`) |
| any decided state -> anything | never | frozen by `fn_escrow_intents_guard_update` (F2) |

- **Abort on an uncommitted intent (Q10):** allowed. A durable atomic `ABORTED_NO_JOB` on an intent whose terms were never committed or never signed is a lawful decision, taken under the same ownership and decision lock with a conclusive readback. No Job and no escrow are invented; the pin is released only through this authorized decision.
- **Lock order of abort:** the intent row `FOR UPDATE` and nothing from the Worker fence, Listing or Job rows, so a Worker hold never blocks a safe exit (`DEC-P3-DLIST-COMMERCIAL-FENCE-02`). It is serialized against ADMIT and against `BIND` authorization on the intent row and the shared stream state; the exact interaction with the first-attempt boundary (section 6.3) is part of the G3 candidate and BA-25. No Worker hold may prevent a lawful no-Job abort or its refund.
- **Discovery (Q11):** Manager/Maintenance owns bounded abort discovery and the decision path. `admit_by` expiry is a **candidate predicate only** and never an automatic release (F14): the sweeper selects intents past `admit_by` and runs the same decision transaction, which rechecks that no Job and no admissible state exist. The sweeper preserves committed terms, ongoing chain watch and reconciliation, and safe exits. Its capability is separately scoped and existing (Manager or Maintenance); no unrestricted state `UPDATE` and no arbitrary new login (Q4). The new eligibility and authority predicates need exact review in G3.
- **Cancel after admission:** a Client cancels its own `QUEUED` Job (F10); refund on cancel is B-SETTLE and unchanged here.

## 9. Admitted pin lifecycle and purge (R286-04)

### 9.1 The gap

`_pinned` counts every intent except `ABORTED_NO_JOB`, so an `ADMITTED` intent holds its pin for ever, even after the Job is lawfully purged (F13, F18). The purge neither reads `escrow_intents` nor is blocked by it, and `job_id` has no foreign key (F3, F18). So today the pin and the intent both outlive the Job with no lifecycle.

### 9.2 Required lifecycle (decided direction; mechanism is G3)

- An `ADMITTED` intent's pin is **durably transferred** to the Job (state meaning, not a pin row rewrite, F13). It is released by the **canonical durable path agreed with B-CLEAN**, after lawful Job cleanup, and **never** by expiry alone or by a silently missing Job.
- An `ADMITTED` row is **never rewritten into `ABORTED_NO_JOB`**, and no pin is silently released on expiry or on a missing Job.
- All independent holds survive: dispute or evidence hold, safe-exit and reconciliation evidence, and any other retention hold. Eligible attachment **cleanup is allowed** after lawful Job cleanup.
- What is retained after cleanup is the **approved minimal replay and obligation facts** only: the decided state, `decided_at`, the minimal identifiers needed to replay a decided result and to key the refund or settlement obligation. No indefinite new detail-retention policy is implied (D15). Whether even those can be pruned after the obligation closes is Q17.
- A decided replay after cleanup returns the canonical decision with explicit **retained/purged** semantics and **does not fabricate a live Job** (Q7, Q9): the intent can say a Job was admitted and has since been purged, not return a Job that is gone.
- The dangling `job_id` of F18 must be resolved by the G3 candidate without `ON DELETE SET NULL` (it would violate `(state = 'ADMITTED') = (job_id IS NOT NULL)`), for example by a purge-time step owned by B-CLEAN that moves the intent to an explicit retained marker the decision CHECK permits. The exact schema, ACL, the constraint change and the D15 retention bounds are **needs-G3 and are not designed here**.

### 9.3 Consumer access to the pinned attachment (Q12)

The existing pin is provided through the admitted Job to the **authorized** Client, Worker or execution identity as appropriate. It is not exposed by arbitrary Job lookup and not by public object access. TV5 owns the consumer wiring. The full object reference and lineage proof are kept, and no secret or public storage URL is exposed.

## 10. Typed port contract (Q9)

This extends the existing `escrow_intents` port. It is a proposal for TV4 and TV5 to align; working labels are not a final naming and no port change is made by this file.

| Need | Direction |
|---|---|
| `Intent` / record fields | add `job_id` and `decided_at` (F5); decided replay returns the canonical decision. **Implementation work in #292, not completed evidence:** the port on `main` still lacks them; #292 adds them and its CI result is the only evidence |
| admit | one call keyed by `(intent_id, client_id)` returning a typed result: admitted (with `job_id`), already admitted (replay), already aborted (replay), or a refusal |
| refusals | reuse `INTENT_NOT_FOUND`, `NOT_PENDING` (not used for a decided replay), `DEADLINE_PASSED`, `PAYER_BINDING_STALE`, `NOT_COMMITTED`, `NOT_PUBLISHED`, `PIN_MISMATCH`; adopt `LISTING_UNAVAILABLE`, `LISTING_CHANGED`, `PROVIDER_STALE` as D-LIST proposes (not in `ports.py` at `112a42ab`, F5) |
| escrow evidence | a typed **retryable "escrow not finalized yet"** outcome, distinct from a typed **verified mismatch, quarantine or dependency failure** (the latter maps to a trusted-state failure, not a Client validation error) |
| abort | an abort call and result, for the Manager/Maintenance capability only; not reachable from the Client API |
| readback | signature-free, owner-only; carries state, `decided_at`, `job_id` or the retained/purged marker |
| errors | `CommitOutcomeUnknown` remains the single unknown-outcome type; no SQL, private wallet or registry id, or incident detail leaks |

TV2 with TV4/TV5 aligns the smallest public mapping (precedence from `DEC-P3-DLIST-COMMERCIAL-FENCE-02`: owner, conflict, state, deadline, payer first; then Worker availability, Listing, provider, pin and publication). The Browser never calls the Manager or the database.

## 11. Database enforcement versus application checks

Database side (all `needs-G3`, none designed beyond the condition):

| ID | Condition | Why it cannot be application-only |
|---|---|---|
| E1 | `PENDING -> ADMITTED` requires `quote_committed_at` and `signature` not null, `job_id` and `decided_at` set; `PENDING -> ABORTED_NO_JOB` requires `job_id` null (already a check) | the guard only freezes decided rows (F2); any role later granted `UPDATE` on the decision columns could otherwise write `ADMITTED` for an unquoted intent |
| E2 | `job_id` names a Job of the same client, Listing, GPU count and duration, and a deferred check proves it at commit (CUT-2) | cross-row condition; no foreign key (F3); `ON DELETE SET NULL` is impossible |
| E3 | the funded-mode backstop on `jobs` insert (CUT-1) | column grants do not restrict statement shape; the admission login is the same login that can run TX-SUBMIT |
| E4 | decision columns `UPDATE` for the admission capability only, with no direct arbitrary state write by any role | grants are the one enforcement a bug in the adapter cannot bypass, **but** they are not enough on their own for E3 |
| E5 | extend the D-LIST commit guard to the decision transition as an optional backstop for a changed Listing | D-LIST section 4.2 relies on the locked checks alone; this is TV1's choice and is not forced |

Application side: every comparison of stored terms with the locked Listing, binding, provider row, stream evidence and attachment authority (section 7.3, checks 4 to 10); the deadline read after the last wait; the refusal order; the `simulation_input` shape and the reference computation; readback and unknown-`COMMIT` handling. Admission and abort may live in specialized adapters (#292 has `PostgresIntentAdmission` for ADMIT and `PostgresIntentAbort` for ABORT, two capabilities), provided they use the same canonical store and table (`escrow_intents`), the same transaction authority (`PostgresUnitOfWork`), the helpers of `repositories/escrow_intents.py` (`_lock_intent`, `_binding_current`, `_escrow_lock`, `_pinned`, `_terms`) and the same signature-free readback contract. There is no parallel source of truth. A decided replay is checked before any commercial check.

## 12. Grants and DDL that would be forced (needs-G3, not designed)

Listed so the G3 request is exact; none is requested or granted here. TV2 owns the serial migration lane, and the G3 is a candidate based on the accepted predecessor, not a revision reserved here.

| ID | Item | Basis |
|---|---|---|
| G-1 | the admission capability: `UPDATE (state, decided_at, job_id)` on `escrow_intents` for the unit of work that owns Client ADMIT (the API/Admission boundary, Q4), narrowed by the guard of E1 and the deferred checks of section 5; no new login | F4; `TV2_B_FIN_SCHEMA_INTERFACE.md` section 2.2.1 |
| G-2 | guard extension E1; deferred checks CUT-1 and CUT-2; exact readiness pin CUT-4; funded-mode marker CUT-3 (an existing owned object; no new table) | sections 5, 11 |
| G-3 | Manager `BIND` path: narrow `SELECT` on the intent, binding, Listing, provider and escrow evidence columns it reads, the `BIND` insert policy and grant on `chain_actions`, no broad relay access; read-grant check against the B-FIN section 3 matrix | F12; `0022` header |
| G-4 | Manager/Maintenance abort capability (Q4, Q11): the decision `UPDATE` for `ABORTED_NO_JOB` only, narrowed by E1, no unrestricted state `UPDATE` | section 8 |
| G-5 | Correction (no DDL needed): readers (admission, quote, publish, release) take `pg_advisory_xact_lock_shared` on the same hashed `chain_index:` key that the indexer, registry projection, quarantine and Manager provider mutation take exclusively; shared and exclusive on one key already conflict. Same key text, no second namespace (`DEC-P3-B04BP-PREPARATION-01` Q1). Implemented in the adapter of #292 | F17 |
| G-6 | admitted pin lifecycle and purge interaction with B-CLEAN: the retained/purged marker, the constraint that permits it, the purge-time step and its ACL, D15 retention bounds | section 9, F18 |
| G-7 | readiness pin for the new head, guards, deferred checks and grants; downgrade refuses while a funded Job, `ADMITTED` intent or `BIND` exists | pattern of `0023`, R289-01 |
| G-8 | ADMIT reads `chain_escrows` and the stream checkpoint under the stream fence. `0020_chain_index_schema.py` `RUNTIME_GRANTS` already gives `gpm_api_rw` and `gpm_manager_rw` column `SELECT` on **all** columns of both `indexer_checkpoints` and `chain_escrows`, so **no duplicate grant is requested**. The G3 candidate verifies the exact effective grants (readiness pin) instead. What is *not* granted, and not requested here, is any read of `chain_events`; the BIND-event provenance check is a separate narrow seam (G3 candidate C-6) | `0020_chain_index_schema.py` (`RUNTIME_GRANTS`, `_COLUMNS`), F11 |

No new role, login, table or service is proposed. Applying any migration to a deployment stays unauthorized.

## 13. Native test plan (all `NOT_RUN`)

Real PostgreSQL 16 on the disposable cluster that passes `db_safety.py`, **real runtime logins** for the API/Admission and Manager paths, barriers rather than sleeps, both commit orders for every race, as in `backend/tests/test_escrow_intent_store_postgres.py`. Fixtures need priced Listings (D-LIST) and a provider row and stream (B04B-P) before the funded cases can run. **No fake acceptance for unimplemented native tests:** a test with no implementation is `NOT_RUN` in every report. The existing `test_the_api_cannot_decide_or_rewrite_an_intent` currently asserts that an `UPDATE ... SET state = 'ADMITTED'` is refused; the G3'd slice must replace it with the narrower statement that only the authorized capability may and only through the guarded shape.

| ID | Oracle |
|---|---|
| BA-01 | upgrade from the then-head gives one head; the guard rejects `PENDING -> ADMITTED` for an unquoted or unsigned intent; downgrade refuses with a decided row, a funded Job or a `BIND` |
| BA-02 | a successful admission writes exactly one `QUEUED` Job, one reference, one `JOB_SUBMIT` audit event, the `ADMITTED` decision with that `job_id`, both Job idempotency columns NULL, in one commit; nothing else changes (no allocation, no pin row, no chain action, no second `BIND`) |
| BA-03 | double admission, two sessions on one intent: one Job; the other returns the stored decision; `jobs` count is 1 |
| BA-04 | replay after commit returns the same `job_id` with **no fresh commercial check**, even after the Listing, binding, provider or Worker hold changed afterwards |
| BA-05 | Listing price edit, pause or resume, capacity edit and version bump against admission, both orders: no Job when the edit committed first; a committed admission is not undone |
| BA-06 | payer wallet rebind against admission, both orders: `PAYER_BINDING_STALE`, no Job when the rebind committed first |
| BA-07 | provider wallet rebind, registrar and registry projection against admission, both orders, both wallet keys in both orders: no deadlock; same-address rebind (ABA) caught by binding id and version |
| BA-08 | Worker hold against admission, both orders: no Job when the hold committed first; readback and a decided intent stay available; a hold does not block abort |
| BA-09 | `admit_by` boundary: the clock is read after the intent and Listing waits; an admission that waited past the deadline refuses `DEADLINE_PASSED`; chain `expiresAt` and database time are never compared |
| BA-10 | escrow evidence: no row, `FUNDED` only, and a `BOUND` row with another payer, payee, amount, `expires_at`, deployment or provenance each write nothing; not-yet-finalized is retryable; mismatch is an integrity failure and not a decision |
| BA-11 | admission against abort, both orders, barrier on the intent row: exactly one of `ADMITTED` and `ABORTED_NO_JOB`; never a Job with an aborted intent |
| BA-12 | admission against `pin_attachment` and object delete: a pin is taken before the decision or refused after it; a pinned object cannot be deleted while the intent is `ADMITTED` |
| BA-13 | crash before `COMMIT` and crash after `COMMIT` for admission: readback conclusive; no second Job; no lost Job |
| BA-14 | admission against TX-SUBMIT and TX-ALLOCATE on the same Listing: FIFO by `enqueue_seq`, no GPU over-allocation, no deadlock; the admitted Job is allocated only through the normal path |
| BA-15 | the API login and no other login can write the decision columns outside the guarded shape; no login can rewrite a decided row |
| BA-16 | an `ABORTED_NO_JOB` intent releases the object for delete and refuses a same-ref pin with `ATTACHMENT_RELEASED`; an `ADMITTED` one refuses with `ATTACHMENT_TRANSFERRED` |
| BA-17 | one `BIND` per intent: a second enqueue of the same obligation is `AlreadyRecorded`; Manager enqueue only under the fence (stale, expired, held, aborted intent refuses) |
| BA-18 | **unfunded bypass:** after the cutover, a direct `INSERT INTO jobs` under the real API login with no intent fails at `COMMIT`; before the cutover the same insert succeeds as in Phase 2 |
| BA-19 | **bypass variants:** an intent of another client, another Listing, another count or another duration; a Job named by two intents; a Job whose escrow is not `BOUND` or differs from the terms: each fails at `COMMIT` under the real login |
| BA-20 | **legacy and cutover:** a Job created before the cutover is untouched and never retro-funded; downgrade and restore keep the exact trigger, `WHEN` predicate and marker (a same-name wrong trigger fails readiness) |
| BA-21 | **column grant is not statement shape:** the admission login cannot create an unfunded Job or an `ADMITTED` intent without a Job by any statement the grants allow |
| BA-22 | **both stream fences:** admission against registry projection, JobEscrow quarantine and registrar write in both orders; quarantine committed first means refusal; shared fences do not block each other; the key order is deterministic for two streams (no cross-order deadlock) |
| BA-23 | stale or unverifiable checkpoint evidence, missing manifest-pinned deployment, or a wrong deployment generation refuses; no RPC is made under a lock |
| BA-24 | unknown `COMMIT` of an **abort**: both outcomes (committed, rolled back) read back conclusively and a Job never exists with `ABORTED_NO_JOB` |
| BA-25 | **stale `BIND` and late finalization:** an intent held, expired or aborted before the first attempt refuses a new attempt; an in-flight or unknown attempt is reconciled with its original action id, nonce and bytes; a `BOUND` that finalizes after `ABORTED_NO_JOB` is never admitted and leaves exactly one refund obligation |
| BA-26 | **attachment authority:** owner, full object reference, content version, hash, size and lineage rechecked after waits; TEMP_JOB direct and DURABLE_USER snapshot distinguished; a changed or deleted object refuses; the check is independent of the quote's own reconstruction; no object I/O under locks |
| BA-27 | **admitted pin and purge:** after lawful Job cleanup the attachment becomes cleanable, independent holds survive, an `ADMITTED` row is never rewritten to `ABORTED_NO_JOB`, and a decided replay returns the retained/purged decision with no fabricated Job (needs B-CLEAN and its G3) |
| BA-28 | **abort on an uncommitted intent** is durable, atomic and readable; no Job, no escrow invented; a Worker hold does not prevent it |
| BA-29 | **expiry sweeper:** expired intents are candidates only; the decision transaction rechecks; no automatic release; it serializes against admission and `BIND` authorization (needs the Manager/Maintenance G3) |
| BA-30 | audit and logs: `JOB_SUBMIT` only, no quote signature, wallet secret, token or storage detail; no new event type |

## 14. Questions that remain and what is unverified

TV1's direction closes Q1 to Q14 as design direction. The items below are new or become exact only at the G3 candidate. They are for TV1, TV3, TV4 and TV5 and do not block pure preparation or scaffolding.

| # | Question | Owner |
|---|---|---|
| Q14 | `admit_by` lifetime and the margin between `expires_at` (chain time) and `admit_by` (database time) stay `PENDING_PARAMS`. Implement validated configuration and boundary tests without production values. A timely finalized bind may be admitted after `expiresAt` only while the DB deadline and all fences still hold | TV1 |
| Q15 | Where the funded-mode marker lives and how the legacy boundary is recorded (an existing owned object; no new table); who sets it and when | TV1, TV2 |
| Q16 | Whether CUT-1 runs `SECURITY INVOKER` or `SECURITY DEFINER`, and the exact check shape that survives restore and downgrade | TV1, TV2 |
| Q17 | After the refund or settlement obligation closes, which minimal replay facts of a decided intent may be pruned, and when (D15) | TV1, TV2, B-CLEAN owner |
| Q18 | The exact first-attempt authorization seam for the relay (`authorize_send` or a pre-signing read) | TV1/Agent B, TV3, TV2 |
| Q19 | The final typed port names and public mapping for the new refusals, abort and retained/purged readback | TV4, TV5, TV2 |
| Q20 | The exact capability for abort discovery (Manager or Maintenance) and its predicates | TV1 |

Not verified:

- `authorize_send` is described from `TV2_B_FIN_SCHEMA_INTERFACE.md` section 5.1 and not found by name in `repositories/chain_relay.py` at `112a42ab`; the relay authorization seam is Agent B's and unchanged by this file (F19);
- the RLS policy bodies for `BIND` inserts and the Manager's present grants beyond the `0022` header and `TV2_B_FIN_SCHEMA_INTERFACE.md` section 3;
- how `0015_job_purge` and B-CLEAN will write the retained/purged marker (F18 shows the gap; the mechanism is G3);
- the contents of #280, #281, #282, the D-LIST Listing slice (#289, HOLD) and the B04B-P provider store beyond the decision text cited; their use here is the dependency order of section 2 and the decision text;
- `TV2_D_LIST_PERSISTENCE.md` is read from its proposal branch, not from `main`; if it changes before it lands, sections 7 and 11 follow it;
- the shared mode of the stream fence needs no DDL (F17, G-5); its interaction with the `0020` guard functions and `close_action` is exercised by the native tests of #292 and is `NOT_RUN` evidence until CI reports on an exact head;
- no test was run and no command was executed against a database for this file.

## 15. Authority and next gate

This document is documentation only. It authorizes no admission, abort, `BIND` enqueue, settlement or refund, pin transfer or release on expiry alone, no new grant or role, no migration execution, no funded activation and no runtime activation. TV1's comment is a preparation and design decision, not exact-SQL G3, source landing approval, production migration authority or B-ADMIT acceptance.

Next steps allowed by `DEC-P3-BADMIT-PREPARATION-01`: independent pure preparation, `BIND` action factory integration and transaction scaffolding now, and parallel preparation of B-DIS, FaucetStore and settlement. TV4 and TV5 review the actual consumer seam; TV3 verifies registrar, `BIND`, ABI and security semantics; Agent B owns the relay authorization integration. The next gate for DDL and ACL is a scoped G3 naming the exact B-ADMIT DDL, ACL and cutover mechanism on a candidate based on the accepted predecessor. Code follows that G3.
