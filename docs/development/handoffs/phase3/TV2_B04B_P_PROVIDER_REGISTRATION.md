# TV2 proposal: B04B-P provider registration projection

**Delivery ID:** B04B-P. **Change class:** L3 (schema, grants, transaction order, a fence on funded quotes).

**Status: PROPOSED, for a scoped G3. This file authorizes nothing.** No migration, table, grant, role, port, adapter or consumer code exists for it, and none may be derived from it. Exact DDL and ACL need a scoped G3 decision on exact SQL, which this document does not grant. Where an accepted decision does not fix a value, it is listed in section 9 as an open question and not chosen here. Every test in section 8 is `NOT_RUN`.

**Asked for by:** `DEC-P3-DLIST-COMMERCIAL-FENCE-02` (TV1, [#277](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/277)): a funded quote needs a provider and payee currentness check, and that check needs a finalized provider-registration projection that does not exist yet. `TV2_D_LIST_PERSISTENCE.md` section 6 (read at `origin/docs/p3-d-list-persistence`, #277, not yet on `main`) states the requirement; this file proposes how the projection that supports it could be persisted.

**Read against:** `origin/main` at `112a42ab` (migration head `0023_escrow_intent_schema`). Statements below cite the file they come from. Anything not verified is marked **UNVERIFIED**.

## 0. Sources

| Source | What it fixes here |
|---|---|
| `docs/development/handoffs/phase3/TV2_B_FIN_SCHEMA_INTERFACE.md` §1, §2.1, §2.2, §3, §5.2.1, §5.4, §8 | column types; the designed `provider_registrations` row (§2.1); grant matrix (§3); "Provider-registration projection is a separate slice, B04B-P" and "the indexer must not advance the registry stream" (§5.2.1); provider action ownership (§8 point 1) |
| `TV2_D_LIST_PERSISTENCE.md` §5, §6, §6.1, §7 DL-09, §8 (branch `docs/p3-d-list-persistence`, #277) | the decided check (TV1), the lock order with position 4 for the provider row, "until B04B-P lands every funded quote refuses" |
| `backend/migrations/versions/0020_chain_index_schema.py` | stream key, checkpoint, `chain_blocks`, `chain_events`, guards, per-stream advisory lock, `APPROVED_HEADS`, preflight and downgrade pattern |
| `backend/migrations/versions/0021_wallet_binding_schema.py`, `backend/src/gpu_marketplace/repositories/wallet.py` | `wallet_bindings` columns and guards; `wallet:{user}:{chain}` advisory lock; `read_binding` |
| `backend/migrations/versions/0022_chain_relay_schema.py` | `gpm_relay_rw` reads on the chain tables; the four provider action kinds |
| `backend/migrations/versions/0023_escrow_intent_schema.py`, `backend/src/gpu_marketplace/escrow_intents/ports.py` | `provider_ref`, `provider_version`, `payee`, `payer_binding_*` on the intent |
| `backend/src/gpu_marketplace/chain_index/ports.py` | the escrow-only `apply_finalized` and `start_stream` port |
| `backend/src/gpu_marketplace/domain/identity.py` | `workers.user_id` is unique and is the Worker's account |
| `docs/architecture/phases/phase3-mvp/c-abi/CONTRACTS.md` §1, §4, §5.2, §8 (INV-12, INV-14), §10, §11.1; `abi/signatures.json`; `ROLES_DEPLOYMENT.md` §6; `MANIFEST_SEMANTICS.md` (registry and deployment id bindings) | `GPURegistry` records, events, errors, version rules, action binding |

## 1. Scope

In: one table, `provider_registrations`, with its guards and column grants; the way finalized `GPURegistry` events feed it; one locked read the quote path uses; typed refusals; readiness and downgrade; a native test plan.

Out, and not decided here: admission (B-ADMIT), the funded quote route and DTO, quote signing, the Registrar policy of when an action is enqueued (TV3, `TV2_B_FIN_SCHEMA_INTERFACE.md` §6), the A-IDX decoder and finality rule (TV1), a new role or login, any second provider store, any table other than the one above, any change to `chain_escrows`, `escrow_intents` or `wallet_bindings`.

The B04B port and `0020` are the escrow projection only and do not wait for this slice (`TV2_B_FIN_SCHEMA_INTERFACE.md` §5.2.1; `chain_index/ports.py` module docstring).

## 2. Migration lane position

One revision on TV2's single lane. At `112a42ab` the head is `0023_escrow_intent_schema`. `TV2_D_LIST_PERSISTENCE.md` §2 provisionally gives `0024_listing_versions` to the D-LIST Listing slice, so this revision would follow it, provisionally `0025`, and **no id is reserved by this file**. `TV2_B_FIN_SCHEMA_INTERFACE.md` (migration parent paragraph) says the parent is the single accepted head of `main` when the revision is implemented, verified then; whoever lands next takes the current head and the others are re-parented and renumbered.

The revision would follow the `0020` to `0023` pattern: live preflight, offline SQL refused, `lock_timeout`, exact parent check, privilege read-back before and after (`0020_chain_index_schema.py` `upgrade`). Each prior revision names its descendants in `APPROVED_HEADS` (`0020` lists `0021` to `0023`); a new head would need to be added by name in each earlier revision that checks it. **UNVERIFIED:** whether the D-LIST revision will do that for `0024`, so the exact edit list is left to implementation.

## 3. Table

Column types follow `TV2_B_FIN_SCHEMA_INTERFACE.md` §1. The columns are those of its §2.1 row; this section adds only what is needed to make them checkable and does not add a column the design does not name, except where a question is raised in section 9.

| Column | Type | Written by | Notes |
|---|---|---|---|
| `id` | `uuid` | Manager, at insert | primary key |
| `worker_id` | `uuid`, foreign key to `workers`, `RESTRICT` | Manager | immutable. §2 of the interface says foreign keys to `users` and `workers` are `RESTRICT` |
| deployment key | `chain_id bigint`, `contract bytea` (registry, 20 bytes), `deployment_id bytea` (32 bytes) | Manager | immutable; shape checks as `0020` (`ck_*_stream`: non-zero, 20 and 32 bytes) |
| `provider_ref` | `bytea` 32, non-zero | Manager | immutable; random, independent of any internal Worker id (`CONTRACTS.md` §4) |
| `wallet_binding_id` | `uuid`, foreign key to `wallet_bindings`, `RESTRICT` | Manager | the account binding the registration was prepared for. See open question Q3 on how it changes |
| `wallet` | `bytea` 20, null until finalized | Indexer | projected wallet |
| `chain_version` | `bigint >= 0`, default 0 | Indexer | 0 until a finalized event (`getProvider` uses version 0 for unknown, `CONTRACTS.md` §11.1) |
| `chain_active` | `boolean`, default false | Indexer | projected |
| `block_number`, `tx_hash`, `log_index` | `bigint`, `bytea` 32, `bigint`; null until finalized | Indexer | event key of the last applied change; composite foreign key (deployment key, `tx_hash`, `log_index`) to `chain_events`, as `TV2_B_FIN_SCHEMA_INTERFACE.md` §2.2 requires ("no projection without its event") |
| `version` | `bigint >= 1` | Manager at insert; Indexer on every projection update | row version for compare-and-set (§1 of the interface) |

Constraints:

- Unique (deployment key, `provider_ref`) and unique (deployment key, `worker_id`) (§2.1 of the interface). The second means one provider reference per Worker per registry deployment. `0021` already gives at most one `ACTIVE` binding per account and chain (`uq_wallet_bindings_active_user`).
- All-or-none: `wallet`, `block_number`, `tx_hash`, `log_index` are all null exactly while `chain_version = 0`, and all set otherwise. `chain_active` is false while `chain_version = 0`.
- Address and 32-byte checks as in `0020` (`_address`, non-zero 32 bytes).
- Event foreign key `block_number` must equal the event's block; the exact composite is left to DDL review (the `0020` `chain_events` key is `(chain_id, tx_hash, log_index)` with a unique `(stream, tx_hash, log_index)`).
- Cross-table agreement of `chain_id` with `wallet_bindings.chain_id` cannot be a plain foreign key unless `wallet_bindings` exposes a unique key that includes it. **UNVERIFIED** against `0021`: its unique keys are `(user_id, chain_id, version)` and partial indexes, so a guard, not a foreign key, would be needed. Left to DDL review.

Not stored here, because the data exists elsewhere: the Worker's account (`workers.user_id`, unique, `identity.py`), the binding's address, version and state (`wallet_bindings`), and finality (checkpoint, section 5).

## 4. Feed from finalized indexed chain events

### 4.1 What "finalized" means in the existing schema

- `chain_blocks` and `chain_events` hold finalized facts only: "Only finalized facts are stored; pending observations stay in process memory" (`TV2_B_FIN_SCHEMA_INTERFACE.md` §5.2). The decision of finality is the caller's (A-IDX), outside any database transaction (`chain_index/ports.py` docstring).
- A finalized fact that changes is a quarantine, never an update; releasing a quarantine is an operator procedure no runtime role can perform (same §5.2). A quarantined stream accepts no block, event or projection (`0020` guards `fn_chain_events_guard_insert` and `fn_chain_escrows_guard`).
- The Indexer's checkpoint for the stream (`indexer_checkpoints`, key = deployment key) records the highest applied block, its hash and `quarantine_reason`. A projection row is only as current as the checkpoint of the **registry** stream. The checkpoint and the projection commit together (`apply_finalized`, §5.2).
- The registry stream is its own deployment key, `contract` = registry address. `JobEscrow` events are another stream; the two share a chain and a `deployment_id` but have distinct contracts (`MANIFEST_SEMANTICS.md` `E_DEPLOYMENT_ID`, `E_REGISTRY_BINDING`; `TV2_D_LIST_PERSISTENCE.md` §6). Events carry no `deploymentId`, so the stream key from the pinned manifest is what ties an event to a deployment (`CONTRACTS.md` §1).

### 4.2 Events and the projection rule

The four registry events (`abi/signatures.json`; `CONTRACTS.md` §4):

| Event | Topics (after topic0) | Data | Projection |
|---|---|---|---|
| `ProviderRegistered` | `ref`, `wallet`, `actionId` | `version`, `actionDigest` | `chain_version = 1`, `chain_active = true`, `wallet` |
| `ProviderUpdated` | `ref`, `wallet`, `actionId` | `version`, `actionDigest` | new `wallet`, `chain_version + 1`, active |
| `ProviderDeactivated` | `ref`, `actionId` | `version`, `actionDigest` | `chain_active = false`, `chain_version + 1`, `wallet` unchanged (the event carries none) |
| `ProviderReactivated` | `ref`, `wallet`, `actionId` | `version`, `actionDigest` | `chain_active = true`, `wallet`, `chain_version + 1` |

`topic0` values are in `signatures.json`. Rules from `CONTRACTS.md` §4: a `ref` is registered once and its version only increases and never resets (INV-14); `updateProvider` only on an active record; `reactivateProvider` only on an inactive one.

Proposed guard rules (for review, not decided): a projection update is accepted only from an event row of the same stream whose `ref` topic equals `provider_ref`; the event's `version` equals the stored `chain_version + 1` for every change after the first (the contract increments by one, `CONTRACTS.md` §4); the transition matches the table above (for example no update of an inactive record); `block_number`, `tx_hash` and `log_index` move forward in `(block_number, log_index)` order. `actionId` and `actionDigest` are already decoded into `chain_events.action_id` and `action_digest` (`0020`). The row is never deleted and the projection never goes back.

### 4.3 Consequences for the existing port (not changed here)

- `chain_index/ports.py` `EscrowChange` carries `Funded`, `Bound`, `Paid`, `Refunded` only; `indexer_initialization_changes.change` is `CHECK IN ('FUNDED','BOUND','PAID','REFUNDED')` (`0020`). So neither the port nor the initialization-proof table can carry a provider change today. A registry-stream `start_stream` and `apply_finalized` would need a typed provider change and a readback, and `read_initialization` would need to say what the proof of a registry stream is. This is a TV1 (A-IDX) and TV2 port amendment and is open question Q5. Until then the indexer must not advance the registry stream (`§5.2.1`).
- Provider reference and version are not in `EscrowFunded`; they come from the intent (`§2.2`). B04B-P does not change that.

### 4.4 Rows the Manager did not create

The Manager inserts the row in the same transaction that enqueues the provider action, with a stable `actionId` (`TV2_B_FIN_SCHEMA_INTERFACE.md` §8 point 1, `chain_actions` kinds in `0022`). The Indexer can then update only an existing row. A finalized provider event whose `ref` has no row, or whose wallet differs from what the Manager intended, is not something the Indexer can resolve. By the rule "a finalized fact that changes is a quarantine" the stream would be quarantined, but the exact trigger (unknown `ref`, `wallet` different from the row's binding address, an `actionId` with no matching `chain_actions` row) is open question Q6.

## 5. The currentness read for a funded quote

This section describes the read B04B-P must make possible; it defines no port, no DTO and no route. The requirement is `TV2_D_LIST_PERSISTENCE.md` §6 as decided by TV1 in `DEC-P3-DLIST-COMMERCIAL-FENCE-02`:

1. The registry deployment key of the row is the pinned GPURegistry key, distinct from the JobEscrow key of the terms; both come from one validated manifest. The manifest pin is supplied by trusted configuration to the store, never by a caller (§6.1 of that file).
2. The Worker is the locked Listing's Worker; its account is `workers.user_id`, never caller input.
3. The row is finalized and active (`chain_version >= 1`, `chain_active`), and matches `provider_ref`, `provider_version` (= `chain_version`) and the quoted `payee` (= projected `wallet`).
4. `wallet_binding_id` names the account's `ACTIVE` binding on the same chain, and the binding's id, version and address agree with the quoted payee. A rebind creates a new binding id with `version + 1` (`0021` guard `fn_wallet_bindings_guard`), so a stale `wallet_binding_id` fails (no ABA).
5. The registry stream has a checkpoint that is not quarantined and is at or above the row's block.
6. Anything missing, quarantined, stale or unverifiable refuses with `PROVIDER_STALE`.

Sketch of one statement, for the shape only: the row, its checkpoint, its event and the binding are read together after the row lock, so the result is consistent under `READ COMMITTED`, because the Indexer commits row and checkpoint in one transaction (`§5.2`). Write-time column lists, joins and the exact predicate are for DDL review.

Limits that this file cannot close:

- **How far behind the checkpoint may be.** Chain time is `bigint` seconds and is never compared with a database default (`TV2_B_FIN_SCHEMA_INTERFACE.md` §1), and the checkpoint has no database-time column (`0020`). So the database cannot say "the checkpoint is too old". Open question Q2.
- **An open provider action.** A pending `UPDATE_PROVIDER` or `DEACTIVATE_PROVIDER` that the Manager enqueued but that is not yet finalized leaves the projection showing the old state. The on-chain check at `fund` and `bind` (`CONTRACTS.md` §5.2) still stops the funding, and `SIGNING.md` §4 table says a wallet change or deactivation stops `fund` "only until the registry transaction takes effect on chain". Whether the quote path should also refuse while such an action is open is open question Q4.
- **After admission.** An escrow already admitted keeps its payer and payee snapshot; a changed registry or binding after admission does not strand a safe exit (`TV2_D_LIST_PERSISTENCE.md` §6; `CONTRACTS.md` §5.2 "`BOUND` exits do not depend on the registry").

## 6. Lock order

Relative to `TV2_D_LIST_PERSISTENCE.md` §5, accepted by TV1 (T5, P7):

| Order | Lock | Taken by |
|---|---|---|
| 1 | Worker fence, shared advisory `gpm:worker-key:` | commit, publish, release, admission (unchanged) |
| 2 | intent request-key advisory lock, else intent row | unchanged |
| 3 | `gpu_listings` row | unchanged |
| **4** | **`provider_registrations` row** | **same calls; this slice** |
| 5 | wallet advisory locks `wallet:{user}:{chain}` for payer and provider account, sorted by key text | unchanged |
| 6, 7 | `escrow_id` advisory lock; Job and later rows | unchanged |

Writers of the new table and where they sit:

- **Indexer** (`apply_finalized` on the registry stream): per-stream advisory lock first, then the checkpoint row, then the provider row, and it takes no Worker, Listing, intent or wallet lock (`TV2_B_FIN_SCHEMA_INTERFACE.md` §4: "A relayer or indexer transaction takes no domain row lock"; `0020` takes `chain_index:{chain}:{contract}:{deployment}` advisory lock in every guard). It never waits on position 1 to 3, so it cannot form a cycle with the quote path.
- **Manager** (insert with the action): TV2 §8 point 1 says the Manager writes the row and the action together. Which existing locks it takes (Worker fence, `wallet:` lock for the binding it names) is open question Q7, because `D-LIST` §5 binds registry writers to take no intent, Listing or Worker lock after a wallet lock.
- **Quote path:** reads the checkpoint **in the same statement as the row, without locking it**. Locking the checkpoint after the row (`FOR SHARE`, as the `0020` guards do) would take the Indexer's order backwards (checkpoint then row) and could deadlock; reading it unlocked in one statement avoids that and is consistent because row and checkpoint commit together. **UNVERIFIED:** the lock mode and privilege the quote path needs on the row. PostgreSQL documents that `SELECT ... FOR UPDATE/SHARE` also requires an `UPDATE` privilege on at least one column; under the matrix of `TV2_B_FIN_SCHEMA_INTERFACE.md` §3 `gpm_api_rw` has `S` only on `provider_registrations`, which would not allow a row lock. To be confirmed on PostgreSQL 16 in the native tests and raised as open question Q1. The alternative of an advisory lock on the provider reference is also not chosen here.

`TV2_D_LIST_PERSISTENCE.md` §7 DL-09 already requires both competing orders for registry write against quote, and payer and provider rebind against the same calls.

## 7. Grants, typed refusals, readiness and downgrade

### 7.1 Grants

From the matrix of `TV2_B_FIN_SCHEMA_INTERFACE.md` §3, row `provider_registrations` (the only source; unchanged here):

| Group | Privilege |
|---|---|
| `gpm_api_rw` | `S` |
| `gpm_manager_rw` | `S`, `I` |
| `gpm_indexer_rw` | `S`, `U(projection, version)` |
| `gpm_relay_rw`, `gpm_anchor_rw` | none |

- All grants are column grants and no role holds `DELETE` or `TRUNCATE` (§2 of the interface; `0020`). "projection" means `wallet`, `chain_version`, `chain_active`, `block_number`, `tx_hash`, `log_index`; the exact column list is for DDL review.
- No new role and no login. `gpm_indexer_rw` already exists (`0020`) and `gpm_manager_rw` and `gpm_api_rw` are existing groups. Each runtime login stays in exactly one group (§3 of the interface). The matrix does not give the Indexer `INSERT`: the Manager creates every row.
- Two gaps the matrix leaves, raised as questions and **not filled here**: the quote path's row lock needs a privilege the API does not have (Q1); the Manager has no `UPDATE`, yet `wallet_binding_id` must follow a rebind (Q3).
- The `wallet_bindings` reads the check needs are already granted: `gpm_api_rw` has `SELECT`, `INSERT`, `UPDATE(state, revoked_at)`, `gpm_manager_rw` and `gpm_indexer_rw` have `SELECT` (`0021` `RUNTIME_GRANTS`, `INDEXER_GRANTS`). The `workers` read the check needs (account of a Worker) is in `identity.py`; the current API grants on `workers` are **UNVERIFIED** here.
- The privilege matrix read-back gains the new rows, as `0020` and `0021` do with their own.

### 7.2 Typed refusals

Public name for every unfit provider state: `PROVIDER_STALE` (`TV2_D_LIST_PERSISTENCE.md` §4.3 order, §8 payee row, §9 mapping `409`). That file places `PROVIDER_STALE` after `LISTING_CHANGED` and before `PIN_MISMATCH`. This proposal adds no other public name. Internally the store should keep the cause apart for logs, without values, but the cause set is not defined here.

Table-level refusals are the guards' own (`integrity_constraint_violation` with the trigger as constraint, as in `0020`): backwards `chain_version`, a transition the contract cannot make, a projection from a foreign stream or event, any write to an immutable column, any write while the stream is quarantined. An unreadable store, checkpoint or projection is a dependency failure, not a validation error (§9 of that file: `503`).

### 7.3 Readiness and downgrade

- Readiness gains the new head by name, the table, its guards and their body fingerprints, and the grant read-back, as for `0020` and `0021`. The funded quote path must fail closed when the table, a guard or a grant is missing or disabled (same principle as D-LIST §2.5). The concrete pins are for implementation.
- **Downgrade** refuses while the table holds any row, with the table locked `ACCESS EXCLUSIVE` (the `0020`, `0021`, `0022` pattern). A row is evidence of a registration and an escrow quote may refer to it. The revision revokes only its own grants.
- `provider_registrations` stays empty after upgrade; the Manager and the Indexer fill it. Until a row exists and the registry stream has a checkpoint, every funded quote refuses (`TV2_D_LIST_PERSISTENCE.md` §6.1).

## 8. Native test plan

PostgreSQL 16, a real login per group, barriers rather than sleeps, as `TV2_B_FIN_SCHEMA_INTERFACE.md` §7. All `NOT_RUN`. IDs are proposed and are not in any accepted list.

| ID | Oracle |
|---|---|
| BP-01 | upgrade from the accepted parent head gives one head and an empty table; downgrade with a row refuses and changes nothing; downgrade of an empty table succeeds |
| BP-02 | the matrix of section 7.1 holds for every real login, inherited membership and `PUBLIC` included; every non-grant is denied (FIN-02 pattern); no `DELETE` anywhere |
| BP-03 | shape checks: wrong-length or zero `provider_ref`, wallet, `tx_hash`; version below 0 or 1; partial projection (some of `wallet`, event key set and the rest null) are refused |
| BP-04 | uniqueness: same (deployment key, `provider_ref`) or same (deployment key, `worker_id`) twice is refused; a second row for another registry deployment is allowed |
| BP-05 | projection from a finalized event: register, update, deactivate, reactivate in order give the expected `wallet`, `chain_active`, `chain_version`; each wrong order, a skipped version, a repeated version, a foreign `ref`, a foreign stream or an event not in `chain_events` is refused (INV-14) |
| BP-06 | a quarantined registry stream accepts no projection write; the Indexer cannot clear it or move a checkpoint back |
| BP-07 | an Indexer batch commits checkpoint and projection together; rollback leaves neither. A concurrent quote read sees both or neither (single-statement read) |
| BP-08 | immutable columns (`worker_id`, deployment key, `provider_ref`, `wallet_binding_id` as decided by Q3) cannot change by any role |
| BP-09 | currentness read: refuses (`PROVIDER_STALE`) for no row, `chain_version = 0`, inactive, wrong `provider_version`, wrong `payee`, a non-`ACTIVE` binding, a rebound account (new binding id, same address), a different binding address, another chain, a registry key equal to the JobEscrow key, a missing or quarantined checkpoint, a checkpoint below the row's block |
| BP-10 | rebind ABA: revoke and re-bind the same address; the old `wallet_binding_id` no longer passes even though the address is equal |
| BP-11 | competing locks with barriers, both commit orders: Indexer `apply_finalized` against commit, publish, release and admission; payer and provider rebind against the same calls (both wallet keys in both orders); Manager insert against a quote; no deadlock. This is `TV2_D_LIST_PERSISTENCE.md` DL-09 |
| BP-12 | the quote path's row lock works under the real `gpm_api_app` login, or the alternative chosen for Q1 does (resolves the privilege question above) |

Static and unit checks that need no database (for the later code slice, not this one): the event decoder and the projection rule table against `abi/signatures.json` and the vectors under `docs/architecture/phases/phase3-mvp/c-abi/vectors/`.

## 9. Open questions

For **TV1** (decider, A-IDX owner):

- **Q2.** Staleness. The database cannot compare chain time with its clock (`§1`) and the checkpoint has no database-time column. Does a bound on checkpoint lag exist (a `PENDING_PARAMS` value), who measures it (the Indexer writing a heartbeat, or the store given a configured maximum), and is a new column in the matrix acceptable? Until answered, "stale" in the TV1 decision can only mean what the schema can show: no row, not yet finalized, quarantined, checkpoint below the row.
- **Q4.** Should the quote path also refuse while a provider action of kind `UPDATE_PROVIDER`, `DEACTIVATE_PROVIDER` or `REACTIVATE_PROVIDER` for this `provider_ref` is open? That needs `chain_actions` rows, which are row-level-secured, and `gpm_api_rw` may read only `MINT_CLAIM` (`0022`, §3 of the interface). A different mechanism (a flag on the projection row set by the Manager) would need a column and an `UPDATE` grant the matrix does not have.
- **Q5.** Port amendment for the registry stream: typed provider changes in `apply_finalized` and `start_stream`, what the immutable initialization proof of a registry stream is (a freshly deployed registry has no providers, but `indexer_initialization_changes` is escrow-only), and readback rules. Who writes it (TV1 for the pure part, TV2 for the adapter, per `§5.2.1`)?
- **Q6.** Which events quarantine the registry stream: an unknown `ref`, a wallet different from the one the Manager intended, an `actionId` with no `chain_actions` row, a version gap.
- Does the `+1` version rule of `CONTRACTS.md` §4 become a database guard, or only a `>` check (INV-14 says "only increases")?

For **TV3** (contract invariants, registrar policy, ABI review):

- **Q3.** `wallet_binding_id` and the grants. The Manager has `S, I` only and the Indexer `U(projection, version)`, so no role can change `wallet_binding_id` on an existing row, yet a rebind followed by `UPDATE_PROVIDER` (new wallet) must end with the row naming the new binding, and a deactivate and reactivate may name another. Options not chosen here: a Manager `UPDATE` on that column under a guard; one row per (provider, binding) instead of one per provider; the binding carried only in `chain_actions` and checked there. The unique (deployment key, `worker_id`) in §2.1 forbids a second row for the same Worker, so the second option changes the accepted design.
- **Q1.** Row lock privilege for the quote path (section 6): a new `UPDATE` column grant to `gpm_api_rw` on an inert column behind a guard that refuses any change, or an advisory lock keyed by registry key and `provider_ref`, or reading without a row lock and relying on the checkpoint read plus the on-chain check. Needs TV1 to confirm the position-4 lock in `D-LIST` §5 is a row lock.
- **Q7.** Registrar policy: which locks the Manager's "insert row and enqueue action" takes, whether a Worker may have a registration before it has an `ACTIVE` binding, and whether the Manager owns provider inserts only once TV3 confirms it (`TV2_B_FIN_SCHEMA_INTERFACE.md` §3 last bullet).
- Are the indexed-topic positions of the four events final? `CONTRACTS.md` §4 marks indexing `[new]`; the ABI artifact in this repository shows them as in section 4.2 but the freeze status is `PROPOSED. NOT FROZEN` (`FREEZE_RECORD.md`).

For **TV4**: confirm that a quote store which cannot read provider state from any caller input, and refuses with `PROVIDER_STALE` on every unavailable case, matches the funded quote seam (`TV2_D_LIST_PERSISTENCE.md` §6.1); and the order of refusal (`§4.3` there).

For **TV5** (consumers): no consumer-facing change is proposed beyond `PROVIDER_STALE` already named in `D-LIST` §9. Admission needs the same fence for B-ADMIT, with no change here.

For the **decision owner of G3**: whether this slice and the D-LIST Listing slice are reviewed and landed in the order of the lane (`0024`, then this), and whether B04B-P must land before funded activation (TV1 T4: yes, `TV2_D_LIST_PERSISTENCE.md` §8).

## 10. What could not be verified from the repository

- Whether `workers` has a current column grant for `gpm_api_rw` that allows the check to read `workers.user_id` (`identity.py` shows the model; grants not read).
- PostgreSQL 16 behavior of `SELECT ... FOR SHARE` privilege for a role with `SELECT` only. Stated from the PostgreSQL documentation, not run.
- Whether the A-IDX decoder (TV1) already exists in a branch for registry events. Only `chain_index/ports.py` and the pure batch tests named in `§5.2.1` were read.
- The final text of `DEC-P3-DLIST-COMMERCIAL-FENCE-02` itself: this proposal relies on its restatement in `TV2_D_LIST_PERSISTENCE.md` (#277), which is not merged.
- Any `0024` file. It is described only by `TV2_D_LIST_PERSISTENCE.md` §2; the parent and head list of this revision depend on it.
- Exact byte layout of event data (`version`, `actionDigest`) beyond the parameter list in `abi/signatures.json`.

## 11. What this file does not do

It adds no migration, grant, role, login, table, port, adapter, test or workflow. It does not accept B04B-P, G3, the C-ABI freeze or any decision above. A scoped G3 on exact DDL and ACL, TV3's confirmation of the registrar and ABI points, TV1's answers to section 9 and TV4's ACK are all still needed before any code.
