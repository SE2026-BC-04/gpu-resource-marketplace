# TV2 proposal: B04B-P provider registration projection

**Delivery ID:** B04B-P. **Change class:** L3 (schema, grants, transaction order, a fence on funded quotes).

**Status: design direction accepted with decisions (`DEC-P3-B04BP-PREPARATION-01`, TV1, on this PR). Implementation preparation is authorized. This file is not an exact-SQL G3, not source-landing approval, not a deployment, not funded activation and not B-FIN acceptance.** No migration, table, grant, role, port, adapter or consumer code exists for it. Exact DDL, ACL, guards, readiness and the native test packet still go to a scoped G3 as a separate candidate. Where a value is not fixed by an accepted decision it is listed in section 9 and is not chosen here. Every test in section 8 is `NOT_RUN`.

**Asked for by:** `DEC-P3-DLIST-COMMERCIAL-FENCE-02` (TV1, [#277](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/277)): a funded quote needs a provider and payee currentness check, and that check needs a finalized provider-registration projection that does not exist yet. `TV2_D_LIST_PERSISTENCE.md` section 6 (read at `origin/docs/p3-d-list-persistence`, #277) states the requirement; this file records how the projection that supports it is to be prepared.

**Decided by TV1 on this PR (`DEC-P3-B04BP-PREPARATION-01`, agent-assisted review at head `57cc40db`, main `112a42ab`):** the Q1 to Q7 answers are folded into sections 3 to 9 below. The C-ABI is frozen per TV1 decision and accepted #189 evidence, notwithstanding the historical `PROPOSED` text in `FREEZE_RECORD.md`; the freeze is not reopened here. One provider store and one migration lane after the accepted `0024`; no revision number is reserved until its parent lands. Where this file says "decided", the source is that comment.

**Read against:** `origin/main` at `112a42ab` (migration head `0023_escrow_intent_schema`). Statements cite the file they come from. Anything not verified is marked **UNVERIFIED**.

## 0. Sources

| Source | What it fixes here |
|---|---|
| `docs/development/handoffs/phase3/TV2_B_FIN_SCHEMA_INTERFACE.md` §1, §2.1, §2.2, §3, §5.2.1, §5.4, §8 | column types; the designed `provider_registrations` row (§2.1); grant matrix (§3); "Provider-registration projection is a separate slice, B04B-P" and "the indexer must not advance the registry stream" (§5.2.1); provider action ownership (§8 point 1) |
| `TV2_D_LIST_PERSISTENCE.md` §5, §6, §6.1, §7 DL-09, §8 (branch `docs/p3-d-list-persistence`, #277) | the decided check, the lock order, "until B04B-P lands every funded quote refuses" |
| `DEC-P3-B04BP-PREPARATION-01` (TV1 comment on this PR) | the Q1 to Q7 decisions and the consumer seam |
| `backend/migrations/versions/0020_chain_index_schema.py`, `backend/src/gpu_marketplace/repositories/chain_index.py` | stream key, checkpoint, `chain_blocks`, `chain_events`, guards; the per-stream exclusive advisory lock `pg_advisory_xact_lock(hashtextextended('chain_index:{chain_id}:{contract hex}:{deployment_id hex}', 0))` that every guard and the adapter take; `APPROVED_HEADS`, preflight and downgrade pattern |
| `backend/migrations/versions/0021_wallet_binding_schema.py`, `backend/src/gpu_marketplace/repositories/wallet.py` | `wallet_bindings` columns and guards; `wallet:{user}:{chain}` advisory lock; `read_binding` |
| `backend/migrations/versions/0022_chain_relay_schema.py` | `gpm_relay_rw` reads on the chain tables; the four provider action kinds; `chain_actions` row-level security |
| `backend/migrations/versions/0023_escrow_intent_schema.py`, `backend/src/gpu_marketplace/escrow_intents/ports.py` | `provider_ref`, `provider_version`, `payee`, `payer_binding_*` on the intent |
| `backend/src/gpu_marketplace/chain_index/ports.py` | the escrow-only `apply_finalized` and `start_stream` port |
| `backend/src/gpu_marketplace/repositories/worker_fence.py` | the shared Worker advisory lock pattern (`pg_advisory_xact_lock_shared`) |
| `backend/src/gpu_marketplace/domain/identity.py` | `workers.user_id` is unique and is the Worker's account |
| `docs/architecture/phases/phase3-mvp/c-abi/CONTRACTS.md` §1, §4, §5.2, §8 (INV-12, INV-14), §10, §11.1; `abi/signatures.json`; `ROLES_DEPLOYMENT.md` §6; `MANIFEST_SEMANTICS.md` | `GPURegistry` records, events, errors, version rules, action binding |

## 1. Scope

In: one provider store, `provider_registrations`, with its guards and column grants; pending-action metadata inside that same store; the way finalized `GPURegistry` events feed it; the registry-stream fence the quote, publish, release and admission paths take; freshness evidence for the registry stream; typed refusals; readiness and downgrade; the typed preparation snapshot for TV4; a native test plan.

Out, and not decided here: admission (B-ADMIT), the funded quote route and DTO, quote signing, the Registrar's policy of when an action is enqueued (TV3, `TV2_B_FIN_SCHEMA_INTERFACE.md` §6), the A-IDX decoder and finality rule (TV1 / Agent C), a new role or login, a second provider store, a second indexer, any table other than the one named, any change to `chain_escrows`, `escrow_intents` or `wallet_bindings`.

Ownership (decided): TV1 / Agent C owns the typed registry events and changes, the decoder, the initialization and readback contract and the A-IDX integration (the existing indexer is reused). TV2 owns the PostgreSQL projection, exact event provenance, the initialization proof and the atomic adapter. TV3 owns ABI, registrar and action semantics. The smallest port amendment is agreed by those three together.

The B04B escrow port and `0020` are the escrow projection only and do not wait for this slice (`TV2_B_FIN_SCHEMA_INTERFACE.md` §5.2.1).

## 2. Migration lane position

One revision on TV2's single lane, after the accepted `0024`. At `112a42ab` the head is `0023_escrow_intent_schema`, and `TV2_D_LIST_PERSISTENCE.md` §2 provisionally gives `0024_listing_versions` to the D-LIST Listing slice. **No revision id is reserved by this file** and none is reserved until its parent lands. `TV2_B_FIN_SCHEMA_INTERFACE.md` (migration parent paragraph): the parent is the single accepted head of `main` when the revision is implemented, verified then; whoever lands next takes the current head and the others are re-parented and renumbered.

The revision follows the `0020` to `0023` pattern: live preflight, offline SQL refused, `lock_timeout`, exact parent check, privilege read-back before and after. Each prior revision names its descendants in `APPROVED_HEADS`; a new head would be added by name where an earlier revision checks it. **UNVERIFIED:** whether the D-LIST revision does that for `0024`, so the exact edit list is left to implementation.

## 3. Table

Column types follow `TV2_B_FIN_SCHEMA_INTERFACE.md` §1. This section is a **candidate for G3 drafting with TV3** (decided: TV2 drafts exact columns, invariants and grants with TV3, and TV3 checks registrar and ABI semantics). It is not accepted DDL.

The decision separates two kinds of data and the table must keep them apart:

- **Pending intent:** what the Manager durably decided to do (an action that may or may not have happened on chain).
- **Verified event facts:** what a finalized, verified event proved.

A pending intent is never read as a verified fact, and an unrelated event or an uncertain old action can never make the row adopt a newer wallet.

### 3.1 Identity columns (written once, immutable)

| Column | Type | Written by | Notes |
|---|---|---|---|
| `id` | `uuid` | Manager | primary key |
| `worker_id` | `uuid`, foreign key to `workers`, `RESTRICT` | Manager | immutable |
| deployment key | `chain_id bigint`, `contract bytea` (registry, 20 bytes), `deployment_id bytea` (32 bytes) | Manager | immutable; shape checks as `0020` |
| `provider_ref` | `bytea` 32, non-zero | Manager | immutable; random, independent of any internal Worker id (`CONTRACTS.md` §4) |

Unique (deployment key, `provider_ref`) and unique (deployment key, `worker_id`): one registration per Worker per deployment (decided; `TV2_B_FIN_SCHEMA_INTERFACE.md` §2.1). There is no second row to carry a rebind, so a rebind changes the finalized binding on the one row, and only through a verified event (3.3).

No registration and no binding is ever created from caller input. The Worker, its account (`workers.user_id`), the binding and the deployment come from the server's own authoritative state (Q7).

### 3.2 Finalized projection (written only by the Indexer, from a verified finalized event)

| Column | Type | Notes |
|---|---|---|
| `chain_version` | `bigint >= 0`, default 0 | exact contract version; 0 until the first finalized event (`getProvider` uses 0 for unknown, `CONTRACTS.md` §11.1) |
| `chain_active` | `boolean`, default false | |
| `wallet` | `bytea` 20, null until finalized | payee address |
| `wallet_binding_id`, `wallet_binding_version` | `uuid`, `bigint`, null until finalized | the binding that the verified event's wallet was matched to (3.3); the Indexer sets them only on a matching pending action, never by address |
| `block_number`, `tx_hash`, `log_index` | `bigint`, `bytea` 32, `bigint`; null until finalized | event key of the last applied change; composite foreign key (deployment key, `tx_hash`, `log_index`) to `chain_events` ("no projection without its event", §2.2) |
| `version` | `bigint >= 1` | row version for compare-and-set |

All-or-none: `wallet`, `wallet_binding_*`, `block_number`, `tx_hash`, `log_index` are null exactly while `chain_version = 0`, and set otherwise. Values that do not fit a signed `bigint` are refused, never truncated (Q6).

### 3.3 Pending action (the Manager's durable intent)

Candidate columns, set in the same transaction as the provider action enqueue (decided, Q3 and Q4):

| Concept | Notes |
|---|---|
| pending action id and kind | the exact `chain_actions` action (register, update, deactivate, reactivate) and its stable `actionId` |
| intended binding id, version and address | what the Manager prepared; for deactivate, none required (Q7) |
| expected registry version | the `chain_version` the action was prepared against; the next legal version is `expected + 1` |
| action digest | the digest that the on-chain event must carry (`actionDigest`) |

Rules (decided):

- Pending state is recorded atomically with the action enqueue. A provider row with an unresolved pending action is "open".
- The Indexer applies a finalized event only if it matches the pending action: same row, same `actionId` and `actionDigest`, the event version equals `expected + 1`, and the transition is legal. For register, update and reactivate the wallet in the event must also equal the intended address, and on a match the Indexer sets the finalized columns (including the binding id and version from the pending intent). `ProviderDeactivated` carries no wallet, and a deactivate intent carries no binding or address, so its rule is wallet-free: it matches the action identity, the digest and the next version, keeps the existing finalized wallet and binding unchanged (the all-or-none projection constraint still holds), turns the row inactive, and updates only the event key. In every case the pending state is cleared in one transaction with the checkpoint. A binding is never inferred from an address, so a same-address rebind cannot cause ABA.
- Clearing happens only on canonical verified resolution of that exact action. An RPC acknowledgement or a successful broadcast does not clear it.
- Unknown COMMIT or unknown outcome keeps the same action identity and the unresolved fence. No blind new action is created; the Registrar re-reads state first.
- The pending metadata lives in the canonical provider store. `gpm_api_rw` does not get wider `chain_actions` access (`0022` row-level security stays). The Indexer needs a narrow authoritative correlation to the pending action; this is the seam in 5.3.

This section creates new authority and is listed as a new decision in section 9.

### 3.4 Registry-stream freshness evidence

Decided (Q2): a checkpoint's existence and non-quarantine are not enough. The design needs trusted Indexer evidence tied to:

- the exact manifest-pinned deployment,
- a verified finalized head number and hash,
- the checkpoint generation it matches,
- a database-clock time recorded only after the Indexer has actually verified the chain against that head and the stored checkpoint matches it. A genuinely verified unchanged head counts as an observation. A heartbeat alone cannot renew it.

The store checks expiry with the database clock after any lock wait, and refuses on missing, stale or unverifiable evidence or when the configured bound is absent. The numeric bound is `PENDING_PARAMS`: no production value is invented here. Exact metadata columns, ACL, clock-skew handling and native verification belong to the G3 candidate. Whether this evidence lives on the checkpoint row or beside it is not decided.

### 3.5 Constraints common to the table

- Address and 32-byte checks as in `0020` (`_address`, non-zero 32 bytes).
- `block_number` must equal the event's block; the exact composite is left to DDL review.
- Cross-table agreement of `chain_id` with `wallet_bindings.chain_id` cannot be a plain foreign key unless `wallet_bindings` exposes a unique key that includes it. **UNVERIFIED** against `0021`: its unique keys are `(user_id, chain_id, version)` and partial indexes. Left to DDL review.

Not stored here: the Worker's account (`workers.user_id`), the binding's address, version and state (`wallet_bindings`).

## 4. Feed from finalized indexed chain events

### 4.1 What "finalized" means in the existing schema

- `chain_blocks` and `chain_events` hold finalized facts only (`TV2_B_FIN_SCHEMA_INTERFACE.md` §5.2). Finality is decided by the caller (A-IDX), outside any database transaction (`chain_index/ports.py`).
- A finalized fact that changes is a quarantine, never an update; releasing a quarantine is an operator procedure no runtime role can perform. A quarantined stream accepts no block, event or projection (`0020` guards).
- The registry stream is its own deployment key, `contract` = registry address; `JobEscrow` is another stream with the same chain and `deployment_id` but another contract (`MANIFEST_SEMANTICS.md`). Events carry no `deploymentId`, so the stream key from the pinned manifest ties an event to a deployment (`CONTRACTS.md` §1).

### 4.2 Events and the projection rule

The four registry events (`abi/signatures.json`; `CONTRACTS.md` §4):

| Event | Topics (after topic0) | Data | Projection |
|---|---|---|---|
| `ProviderRegistered` | `ref`, `wallet`, `actionId` | `version`, `actionDigest` | `chain_version = 1`, active, `wallet` |
| `ProviderUpdated` | `ref`, `wallet`, `actionId` | `version`, `actionDigest` | new `wallet`, `chain_version + 1`, active |
| `ProviderDeactivated` | `ref`, `actionId` | `version`, `actionDigest` | inactive, `chain_version + 1`, `wallet` unchanged (the event carries none) |
| `ProviderReactivated` | `ref`, `wallet`, `actionId` | `version`, `actionDigest` | active, `wallet`, `chain_version + 1` |

Rules from `CONTRACTS.md` §4: a `ref` is registered once, its version only increases and never resets (INV-14), update only on an active record, reactivate only on an inactive one.

### 4.3 Version and contradiction rules (decided, Q6)

- Every legal transition is exactly `+1` (decided; the earlier "only a `>` check" alternative is closed). The first event is version 1.
- A finalized-fact contradiction fails closed and quarantines the registry stream through the canonical stream path, keeping the first reason and the history, with no partial batch, projection or checkpoint advance. The contradictions are: an unknown registration or `ref`; a wrong `actionId`, `actionDigest` or intended wallet; a wrong deployment or event provenance; an illegal transition; a version gap or repeat that is not an exact replay.
- Only an exact replay of an already committed event and identity is accepted (it changes nothing).
- A transient transport failure that has not been verified against the chain is not a contradiction and must not quarantine and must not invent finalized state; it leaves the checkpoint as it is.

### 4.4 Port and initialization (decided, Q5)

- `chain_index/ports.py` `EscrowChange` carries `Funded`, `Bound`, `Paid`, `Refunded` only, and `indexer_initialization_changes.change` is `CHECK IN ('FUNDED','BOUND','PAID','REFUNDED')` (`0020`). A registry stream needs a typed provider change in `apply_finalized` and `start_stream` and a readback. TV1 / Agent C owns the typed events, decoder, initialization and readback contract and A-IDX integration; TV2 owns the projection, event provenance, the initialization proof and the atomic adapter; TV3 owns ABI and action semantics. They agree the smallest amendment together.
- Do not assume deployment-block events are absent. Verify the actual initialization proof against the frozen ABI and persist it, with replay equality, in the same way as the escrow stream.
- The registry stream must not advance until the provider changes are implemented, and there is no second indexer. Until then the Indexer must not advance the registry stream (`§5.2.1`).

## 5. The currentness read and the typed preparation snapshot

This section describes what B04B-P must make possible; it defines no port, DTO or route.

### 5.1 The check (unchanged requirement, `TV2_D_LIST_PERSISTENCE.md` §6)

1. The registry key is the pinned GPURegistry key, distinct from the JobEscrow key; both come from one validated manifest supplied by trusted configuration, never by a caller.
2. The Worker is the locked Listing's Worker; its account is `workers.user_id`.
3. The row is finalized and active, and its `provider_ref`, version (= `chain_version`) and payee (= projected `wallet`) match the quote.
4. The row's `wallet_binding_id` and version name the account's `ACTIVE` binding on the same chain, and its address agrees with the payee. A rebind makes a new binding id with `version + 1`, so a stale id fails.
5. The registry stream has a non-quarantined checkpoint at or above the row's block, and fresh verified evidence (3.4).
6. **No pending provider action is open** for the row (3.3, Q4).
7. Anything missing, quarantined, stale, open or unverifiable refuses (5.2).

All of these are read in statements issued after the registry-stream fence is held (section 6), so a wait cannot leave a stale read behind: after every relevant wait the facts are read again in a later `READ COMMITTED` statement. The binding id, version and address (item 4) and the current deadline are read after the wallet locks of position 5, not only after the stream fence (DEC-02 P7; `TV2_D_LIST_PERSISTENCE.md` §5). The caller's `provider_ref`, `provider_version` and `payee` are compare-only against the locked row and never a source of it.

### 5.2 Refusals (decided)

- `PROVIDER_STALE`: stale, absent, quarantined, open-pending or unverifiable trusted provider state.
- `DEPENDENCY_UNAVAILABLE`: unreadable or malformed store or configuration, per the agreed public mapping.

Unusable provider state is never reported as Client validation. This adds no other public name.

What an open pending action does not block (decided): authorized signature-free readback and safe exits for already admitted escrows, and the incident, dispute and settlement guards. An admitted escrow keeps its payer and payee snapshot (`CONTRACTS.md` §5.2: `BOUND` exits do not depend on the registry).

What it blocks: a new usable quote commit, publish and release, and a new funded `BIND` or admission, all fail closed while an unresolved provider change exists.

### 5.3 Consumer seam (decided)

Follow #189 comment 7735341464 and the #277 closeout: the store offers one typed provisional trusted preparation snapshot for TV4 with separate registry and escrow deployment keys, the exact Listing and Worker, the provider ref, version and payee, and the binding identity. The store then revalidates authoritatively and fenced at its own write. There is no second provider store and no caller authority over any of it.

The Indexer's correlation with the pending action is narrow: it reads only what 3.3 lists for the matched action, not broad `chain_actions` access.

## 6. Lock order (decided, Q1)

The earlier proposal of a provider-row lock at position 4 with an unlocked checkpoint read is replaced. A provider-row lock with an unlocked checkpoint snapshot would not serialize a quote against quarantine, because quarantine changes only `indexer_checkpoints`. The position-4 protection is now the **registry stream fence**, the existing advisory namespace `chain_index:{chain}:{contract}:{deployment}`:

- **Shared** transaction fence for quote, publish, release and admission reads (`pg_advisory_xact_lock_shared` on the same key text).
- **Exclusive** for registry projection, quarantine and Manager provider mutation (the existing `pg_advisory_xact_lock`, which `0020` and the adapter already take, so a shared reader conflicts with it).

No reverse checkpoint-then-provider locking and no dummy `UPDATE` grant.

| Order | Lock | Taken by |
|---|---|---|
| 1 | Worker fence, shared advisory `gpm:worker-key:` | commit, publish, release, admission (unchanged) |
| 2 | intent request-key advisory lock, else intent row | unchanged |
| 3 | `gpu_listings` row | unchanged |
| **4** | **registry stream fence (shared for readers, exclusive for writers)** | **same calls; this slice** |
| 5 | wallet advisory locks `wallet:{user}:{chain}`, sorted and deduplicated | unchanged |
| 6, 7 | `escrow_id` advisory lock; Job and later rows | unchanged |

Writers:

- **Indexer** (`apply_finalized`, quarantine): takes the exclusive stream fence first, then the checkpoint, then the provider row. It takes no Worker, Listing, intent or wallet lock (`TV2_B_FIN_SCHEMA_INTERFACE.md` §4). It never waits on positions 1 to 3, so it forms no cycle with the quote path.
- **Manager** (provider preparation and action enqueue): takes the Worker fence (position 1) in shared mode (`worker_fence.lock_worker_shared`) before the exclusive stream fence, then the wallet lock, and never the reverse. It reads the security hold (`worker_is_held`) in a statement after the Worker fence, so the hold setter (exclusive Worker lock) and the registrar cannot interleave on a stale read. The Indexer takes no Worker lock, so a hold never stalls the projection of an already finalized event. It takes no domain row lock after a wallet lock.
- **Quote, publish, release, admission:** take the shared stream fence at position 4 and then read the provider row, checkpoint and evidence in later statements. No RPC, signing or nested unit of work under any of these locks.

If any auxiliary lock turns out to be needed, the complete lock graph must be proved first. `repositories/worker_fence.py` already calls `pg_advisory_xact_lock_shared` under the API login, so the API can execute it today; BP-16 still checks it under the real login for this key. The advisory function lock does not need a table privilege, so no `UPDATE` grant is needed for the fence.

Native both-order barriers are required for: quote versus projection, quote versus quarantine, quote versus the Manager registrar, and quote versus rebind (section 8).

## 7. Grants, typed refusals, readiness and downgrade

### 7.1 Grants

From `TV2_B_FIN_SCHEMA_INTERFACE.md` §3, row `provider_registrations`: API `S`; Manager `S, I`; Indexer `S, U(projection, version)`; relay and anchor none.

Decided: API stays read-only to provider state, no broad role grants, no new login and no additional table without explicit G3 review. What the decisions above need beyond the matrix is **not granted here** and is listed as a new decision in section 9:

- the Manager's provider preparation changes pending state on an existing row (register is an insert, but update, deactivate and reactivate are updates), so a narrow Manager `UPDATE` on the pending columns only, behind a guard that forbids changing identity and finalized columns;
- the Indexer's clearing of pending state when it applies the matching event (an Indexer `UPDATE` on the pending columns, in the same guarded transaction);
- the Indexer's narrow read of the pending-action correlation (3.3, 5.3);
- the freshness-evidence columns and who may write them (3.4).

All grants are column grants and no role holds `DELETE` or `TRUNCATE`. Each runtime login stays in exactly one group. The `wallet_bindings` reads the check needs are already granted (`0021` `RUNTIME_GRANTS`, `INDEXER_GRANTS`). The `workers` read for `user_id` is **UNVERIFIED** (section 10).

### 7.2 Table-level refusals

The guards refuse (integrity violation with the trigger as constraint, as in `0020`): backwards or non-`+1` `chain_version`, a transition the contract cannot make, a projection from a foreign stream or event or one that does not match the pending action, any write to an immutable column, a write of a value beyond signed `bigint`, any write while the stream is quarantined.

### 7.3 Readiness and downgrade

- Readiness gains the new head by name, the table, its guards and their body fingerprints, the freshness evidence and the grant read-back, as for `0020` and `0021`. The funded quote path fails closed when any is missing or disabled, when the configured freshness bound is absent, or when the manifest-pinned deployment does not match.
- **Downgrade** refuses while the table holds any row, with the table locked `ACCESS EXCLUSIVE`. The revision revokes only its own grants.
- The table starts empty. Until a row exists, the registry stream has a checkpoint and fresh evidence, every funded quote refuses (`TV2_D_LIST_PERSISTENCE.md` §6.1).

## 8. Native test plan

PostgreSQL 16, a real login per group, barriers rather than sleeps, as `TV2_B_FIN_SCHEMA_INTERFACE.md` §7. All `NOT_RUN`. IDs are proposed and are not in any accepted list.

| ID | Oracle |
|---|---|
| BP-01 | upgrade from the accepted parent head gives one head and an empty table; downgrade with a row refuses and changes nothing; downgrade of an empty table succeeds |
| BP-02 | the matrix of section 7.1 holds for every real login, inherited membership and `PUBLIC` included; every non-grant is denied; no `DELETE`; API cannot write provider state |
| BP-03 | shape checks: wrong-length or zero `provider_ref`, wallet, `tx_hash`; version below 0 or 1; a value beyond signed `bigint`; a partial projection are refused |
| BP-04 | uniqueness: same (deployment key, `provider_ref`) or same (deployment key, `worker_id`) twice is refused; another registry deployment is allowed |
| BP-05 | projection from a finalized event: register, update, deactivate, reactivate give the expected state and exact `+1` versions; a skipped version, a repeated version that is not an exact replay, a foreign `ref`, a foreign stream, an event not in `chain_events`, a wrong `actionId`, `actionDigest` or wallet is refused and quarantines |
| BP-06 | a quarantined registry stream accepts no projection write; the Indexer cannot clear it or move a checkpoint back; the first quarantine reason and history are kept |
| BP-07 | exact initialization replay: the initialization proof of a registry stream is persisted and an exact replay is accepted without change; a different replay quarantines. Deployment-block events are handled, not assumed absent |
| BP-08 | an Indexer batch commits checkpoint, projection and pending-state clear together; rollback leaves none |
| BP-09 | immutable columns (`worker_id`, deployment key, `provider_ref`) cannot change by any role; finalized columns change only through a matching event |
| BP-10 | currentness read refuses (`PROVIDER_STALE`) for: no row, `chain_version = 0`, inactive, wrong version or payee, non-`ACTIVE` binding, a rebound account, a different binding address, another chain, a registry key equal to the JobEscrow key, a missing or quarantined checkpoint, a checkpoint below the row's block, missing or expired freshness evidence, a missing configured bound; an unreadable or malformed store or configuration gives `DEPENDENCY_UNAVAILABLE` |
| BP-11 | freshness: a heartbeat alone does not renew the evidence; a verified unchanged head does; expiry is checked with the database clock after a lock wait; evidence for another deployment, head or checkpoint generation is rejected |
| BP-12 | rebind ABA and same-address rebind: revoke and re-bind the same address; a pending action prepared against the old binding cannot make the row adopt the new one; an unrelated event cannot either |
| BP-13 | pending action: success (matching event clears it), refusal (the action fails and the state resolves canonically), ambiguous outcome and unknown COMMIT (same action identity kept, unresolved fence kept, no new blind action); an RPC acknowledgement alone does not clear it |
| BP-14 | while a pending action is open: new quote commit, publish, release and funded `BIND` or admission refuse; authorized readback and safe exits for an already admitted escrow, and the incident, dispute and settlement guards, still work |
| BP-15 | both-order barriers for the stream fence: quote versus projection, versus quarantine, versus the Manager registrar, versus payer and provider rebind (both wallet keys in both orders); Indexer against commit, publish, release and admission; no deadlock; facts re-read after each wait, with bindings and deadline read after the wallet locks. Under the real logins |
| BP-16 | real-role denials: a role without the grant cannot write pending, projection, immutable or evidence columns; the shared fence works under the real API login without a table `UPDATE` grant |
| BP-17 | Manager preconditions: register, update and reactivate need an eligible Worker, no security hold, a current `ACTIVE` binding and the exact deployment and expected version; deactivate succeeds without an active wallet or a cleared hold; no registration or binding is created from caller input |

Static checks that need no database (later code slice): the event decoder and the projection rule table against `abi/signatures.json` and the vectors under `docs/architecture/phases/phase3-mvp/c-abi/vectors/`.

## 9. Decisions and what remains open

### 9.1 Decided by TV1 on this PR

| Item | Decision | Where it lands |
|---|---|---|
| Q1 | registry stream fence replaces the provider-row lock at position 4; no dummy `UPDATE` grant | §6 |
| Q2 | trusted freshness evidence; bound is `PENDING_PARAMS` | §3.4, §5.1 |
| Q3 | Manager cannot rewrite finalized binding identity; the Indexer sets it only on a matching verified event; no address inference | §3.2, §3.3 |
| Q4 | atomic pending state; fail closed on new quote, publish, release and funded `BIND`; clear only on canonical verified resolution; readback and safe exits not blocked | §3.3, §5.2 |
| Q5 | interface and ownership split; no second indexer; initialization proof verified, not assumed | §1, §4.4 |
| Q6 | exact `+1`; contradictions quarantine; no truncation; exact replay only | §4.3 |
| Q7 | Manager owns preparation and enqueue under Worker then stream then wallet order; deactivation independent of a still-active wallet or security hold | §3.1, §6, BP-17 |
| Consumer seam | one typed provisional snapshot for TV4, then fenced revalidation at store; `PROVIDER_STALE` vs `DEPENDENCY_UNAVAILABLE` | §5.3, §5.2 |
| C-ABI | frozen; not reopened | header |

### 9.2 New authority decisions this file surfaces (not decided; each needs explicit G3 review)

1. A narrow Manager `UPDATE` on the pending-action columns of `provider_registrations` (the matrix gives the Manager `S, I`).
2. An Indexer `UPDATE` on the pending-action columns, and its narrow read of the pending-action correlation (the matrix gives the Indexer `U(projection, version)`).
3. Freshness-evidence storage: new columns or a companion record, who writes them, and the clock-skew rule.
4. Whether the shared stream fence needs any explicit `EXECUTE` handling for the API login (the API already calls the shared advisory function in `worker_fence.py`; BP-16 confirms it for this key).
5. Whether the cross-table agreement with `wallet_bindings` (chain agreement) is a guard or a key.

### 9.3 Still open, by owner

For **TV3**: the pending-action columns and invariants of 3.3 (exact set, what a deactivate needs, whether `actionDigest` is fully known when the action is enqueued); the registrar and ABI semantics of 3.1 and BP-17; the incident policy for safe deactivation; confirmation that the indexed-topic positions in 4.2 match the frozen ABI.

For **TV1 / Agent C**: the smallest port amendment of 4.4 and the typed provider changes; the finality rule and the verified-head observation that feeds the evidence of 3.4.

For **TV4**: that the typed snapshot of 5.3 and the refusal order match the funded quote seam (`TV2_D_LIST_PERSISTENCE.md` §6.1, §4.3).

For **TV5**: no consumer-facing change beyond the public names already used; admission needs the same fence for B-ADMIT.

For the **G3 owner**: scope of the exact-SQL candidate, and its order after `0024`.

## 10. What could not be verified from the repository

- The exact `workers` read for `gpm_api_rw`: `0002` `API_SELECT_TABLES` gives whole-table `SELECT` on `workers` in this checkout (TV3 review of this PR), so the read exists today; the G3 ACL packet must still pin it.
- Whether the A-IDX decoder (TV1) already exists in a branch for registry events. Only `chain_index/ports.py` and the pure batch tests named in `§5.2.1` were read.
- The final text of `DEC-P3-DLIST-COMMERCIAL-FENCE-02` itself: this file relies on its restatement in `TV2_D_LIST_PERSISTENCE.md` (#277), and on the comment text of `DEC-P3-B04BP-PREPARATION-01` as posted on this PR.
- Any `0024` file. It is described only by `TV2_D_LIST_PERSISTENCE.md` §2.
- Exact byte layout of event data (`version`, `actionDigest`) beyond the parameter list in `abi/signatures.json`.
- The initialization proof content of a registry stream at its deployment block.

## 11. What this file does not do

It adds no migration, grant, role, login, table, port, adapter, test or workflow. It does not grant G3 or accept exact DDL and ACL, and it does not approve source landing, deployment, funded activation or B-FIN. A scoped G3 on exact DDL, ACL, guards, readiness and the native test packet is still needed, with TV3's confirmation of the registrar and ABI points, Agent C's port interface and TV4's ACK, before any code.
