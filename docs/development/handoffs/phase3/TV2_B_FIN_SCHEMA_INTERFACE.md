# TV2 handoff: B-FIN-SCHEMA interface (B04A, B04B, B04D)

**Status: PROPOSED. Interface only.** TV1 accepted landing this design document within the scope of [DEC-P3-BFIN-INTERFACE-04](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/215) (§2.2.1 direction D1, version semantics D2, `PATCH` direction D3); everything else stays PROPOSED or HOLD for its own implementation. No migration, role, grant or consumer code exists here, and this file authorizes none. It is not a frozen port and not FIN acceptance. Change class L3. Every acceptance oracle in section 7 is `NOT_RUN`.

**Read against:** C-ABI proposal [#198](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198) at `7ab0304f6a5220ae604b264def977690a6985d7b` and [DEC-P3-CABI-03](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7593063902) (D15-01..05). If #198 changes, this file follows it. Its later head `40a29ab` changes no contract, signing, ABI, schema or vector file; the TV2 artifact hashes are in its `LANDING_HANDOFF.md` section 3.2.

**Consumers:** B04D to A-RELAY, B04B to A-IDX, B04A to C-WALLET and C-FAUCET.

**Implementation gate:** B-BASE (accepted, [#189](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189)) and C-ABI accepted, scoped G3 recorded. This revision answers TV1's R215-01..08 on [#215](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/215) (DEC-P3-BFIN-INTERFACE-02: direction accepted). One migration revision; its parent is fixed at implementation time, as below. Constraint and index names are explicit in that revision, because adapters map errors by name. Downgrade refuses while any table below holds a row.

**Migration parent (R215-08).** `down_revision` is the single accepted Alembic head of `main` when the revision is implemented, verified then; no id is reserved here. The lane is shared and serial: ACL-A `0017` ([#224](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/224)), ACL-B `0018` ([#225](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/225)), both merged, then B-STORE (`0019`, Draft [#233](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/233)) and this revision. A revision that has not landed does not hold its place: whoever lands next takes the current head, and the others are re-parented and renumbered before review. Two heads never exist on `main`, and each new head is approved by name in readiness.

## 1. Column types

| Value | Type and check |
|---|---|
| `bytes32` | `bytea`, `octet_length = 32`; identifiers also not all zero |
| `address` | `bytea`, `octet_length = 20`, not all zero |
| selector | `bytea`, `octet_length = 4` |
| `uint64`, nonce, chain ID, block number, log index | `bigint >= 0`. A larger value read from chain is quarantined, never truncated |
| amount | `numeric` **without** scale, `CHECK (v = trunc(v) AND v > 0 AND v <= 2^256 - 1)`. `numeric(78,0)` would round a fraction before any check sees it |
| database time | `timestamptz(6)`, set with `clock_timestamp()` |
| chain time | `bigint` seconds, never compared with a database default |
| row version | `bigint >= 1`, incremented by every update (compare-and-set) |

A "deployment key" below means `(chain_id, <contract>, deployment_id)`, all three immutable.

## 2. Tables

Foreign keys to `users` and `workers` are `RESTRICT`. No role below receives `DELETE` or `TRUNCATE` in the first migration.

### 2.1 B04A: wallet, provider, faucet

**`wallet_bindings`**: `id`; `user_id`; `chain_id`; `address`; `version`; `state` (`ACTIVE`, `REVOKED`); `verified_at`; `revoked_at` (null exactly while `ACTIVE`).

- Unique `(user_id, chain_id, version)`; unique `(user_id, chain_id)` where `ACTIVE`; unique `(chain_id, address)` where `ACTIVE`.
- Only `ACTIVE` to `REVOKED`; every other column is immutable.
- Rebind revokes and inserts `version = previous + 1` in one transaction.

**`wallet_challenges`**: `id`; `user_id`; `chain_id`; `address`; `domain`; `purpose` (`BIND`, `REBIND`); `binding_version` (current at issue, 0 when none); `message` (the exact text to sign); `nonce_digest` (unique); `issued_at`; `expires_at > issued_at`; `consumed_at`.

- `consumed_at` goes from null to a value once, and only while `clock_timestamp() < expires_at`.
- The stored `message` contains the nonce, as C-ABI `SIGNING.md` section 2 requires; there is no separate nonce column, and `nonce_digest` is the lookup key. The message is never logged. The lifetime is `PENDING_PARAMS` (candidate 5 minutes).
- Consumption requires the stored `binding_version` to equal the current one.

**`provider_registrations`**: `id`; `worker_id`; deployment key (registry); `provider_ref`; `wallet_binding_id`; projection `wallet`, `chain_version` (0 until a finalized event), `chain_active`, `block_number`, `tx_hash`, `log_index`; `version`.

- Unique (deployment key, `provider_ref`); unique (deployment key, `worker_id`).
- `chain_version` only increases (INV-14). The projection columns are written from finalized events only.
- The database stays the authority for capacity and reputation.

**`faucet_claims`**: `id`; `user_id`; `request_key uuid`; `request_fingerprint bytes32`; `wallet_binding_id`; deployment key (token); `claim_id`; `recipient`; `amount`; `claim_epoch`; `expires_at`; `action_ref`; `state` (`RESERVED`, `MINTED`, `RELEASED`); `created_at`; `version`.

- Unique `(user_id, request_key)`; unique (deployment key, `claim_id`); unique `action_ref`.
- `CHECK`: `claim_epoch * 86400 < expires_at <= (claim_epoch + 1) * 86400`.
- Only `RESERVED` to `MINTED` (its action is `SUCCEEDED`) or to `RELEASED` (its action is `NOT_APPLICABLE`). A `CONFLICT` or unresolved action keeps the reservation. Expiry alone never releases it.
- **Cap and cooldown:** every `RESERVED` and `MINTED` row counts. Reservation takes one transaction-scoped advisory lock per token deployment key, then checks the account cooldown, the wallet cooldown and the day's sum, then inserts, in `READ COMMITTED`. The lock uses a key space disjoint from the Worker locks. No extra counter table.

### 2.1.1 B04A wallet binding as implemented by `0021_wallet_binding_schema`

PROPOSED: built on the B04A port and the tables of §2.1, ahead of TV3's confirmation and of a G3 decision for this DDL and ACL (DEC-P3-BFIN-B04B-G3-01 covers B04B only). It is not for landing until both exist. `provider_registrations` and `faucet_claims` are not part of it.

- `wallet_bindings` and `wallet_challenges` with the columns and unique keys of §2.1, grants as in the matrix of §3. No runtime role holds `DELETE`.
- Guards (`SECURITY INVOKER`): a binding is inserted `ACTIVE` with version one above the account's highest and only changes to `REVOKED`; a challenge is consumed once, while `clock_timestamp() < expires_at`, and nothing else in it changes.
- `issued_at` and `expires_at` are whole milliseconds (`CHECK`), the precision of the signed message; the adapter truncates the lifetime to milliseconds too.
- Adapter `repositories/wallet.PostgresWalletStore(unit_of_work)` as `API_IDENTITY`. Lock order: nonce advisory lock, account-and-chain advisory lock, challenge row. `read_challenge` and `read_binding` take those locks, so they settle an unknown COMMIT.
- An address already `ACTIVE` for another account gives `AddressInUse` and leaves the challenge unused. A disabled or foreign account gives `NotFound`.
- `consume_and_bind` requires purpose `BIND` when the account has no `ACTIVE` binding on the chain and `REBIND` when it has one; otherwise `PurposeMismatch`, with the challenge unused and no binding changed.
- `read_challenge` of a consumed challenge returns the binding that consumption made (account, chain, address, version = stored `binding_version` + 1), even if it was revoked later. It is commit evidence; `read_binding` gives the current state. This relies on a binding being revoked only by the rebind that replaces it; an unbind path would have to revisit it.
- The downgrade refuses while either table holds a row. No cleanup or retention of expired challenges is implemented.

### 2.2 B04B: finalized projection (A-IDX)

**`indexer_checkpoints`**: primary key = deployment key (emitting contract); `block_number`; `block_hash`; `generation`; `quarantine_reason` (null when healthy).

**`chain_blocks`**: primary key (deployment key, `block_number`); `block_hash`; `parent_hash`; `block_timestamp`. Empty blocks included. Compaction is `PENDING_PARAMS`.

**`chain_events`**: primary key `(chain_id, tx_hash, log_index)`; `contract`; `deployment_id`; `block_number`; `block_hash`; `topics bytea[]` (1 to 4 words); `data`; `action_id` and `action_digest` (decoded, both null where the event has none). Append-only.

**`chain_escrows`**: primary key (deployment key, `escrow_id`); `payer`; `payee`; `amount`; `expires_at`; `state smallint` (1 `FUNDED`, 2 `BOUND`, 3 `PAID`, 4 `REFUNDED`); event key of funding, binding and the terminal event; `version`.

- Terms are immutable. Allowed: insert as `FUNDED`; `FUNDED` to `BOUND`; `BOUND` to `PAID` or `REFUNDED`; `FUNDED` to `REFUNDED` (reclaim). Events of one block apply in log order.
- A deposit with no intent is still projected: it is a real obligation.
- The event keys here and in `provider_registrations` are foreign keys to `chain_events`: no projection without its event.
- Provider reference and version are not in `EscrowFunded`; they come from the intent, or from a finalized `getEscrow` read.

**`escrow_intents`** (backend terms, so a projection can be compared with what was quoted): `intent_id`; deployment key; `escrow_id` (unique with the key); `payer`; `payee`; `amount`; `expires_at`; `provider_ref`; `provider_version`; `payer_binding_id`. Written once and immutable after (see open point 2 on the pre-quote row). A mismatch with `chain_escrows` quarantines; neither row is rewritten.

**`indexer_initialization_changes`**: primary key `(chain_id, tx_hash, log_index)`; deployment key; `escrow_id`; `change` (`FUNDED`, `BOUND`, `PAID`, `REFUNDED`); `payer`, `payee`, `amount`, `expires_at`, all set for `FUNDED` and all null otherwise; foreign key (deployment key, `tx_hash`, `log_index`) to `chain_events`. The original projection changes of the deployment block, append-only.

### 2.2.2 B04B as implemented by `0020_chain_index_schema`

Authorized by TV1 decision DEC-P3-BFIN-B04B-G3-01 on [#252](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/252), for this escrow-only slice. It accepts no B-FIN-SCHEMA or A-IDX runtime, creates no login and authorizes no deployment. The status text at the top of this file still applies to every other part.

`checkpoints` below is `indexer_checkpoints`, which also holds the fixed `deploy_block_number`.

| Table | `gpm_indexer_rw` | `gpm_api_rw`, `gpm_manager_rw` |
|---|---|---|
| `indexer_checkpoints` | S, I, U(`block_number`, `block_hash`, `generation`, `quarantine_reason`) | S |
| `chain_blocks` | S, I | - |
| `chain_events` | S, I | - |
| `chain_escrows` | S, I, U(`state`, `binding_tx_hash`, `binding_log_index`, `terminal_tx_hash`, `terminal_log_index`, `version`) | S |
| `indexer_initialization_changes` | S, I | - |

- All grants are column grants. `gpm_indexer_rw` also has `CONNECT` and schema `USAGE`. No role has `DELETE` or `TRUNCATE`.
- The `gpm_relay_rw` read grants of section 3 come with B04D, which creates that role. Provider registration stays in B04B-P.
- **Serialization.** One transaction advisory lock per deployment key: `pg_advisory_xact_lock(hashtextextended('chain_index:' || chain_id || ':' || encode(contract, 'hex') || ':' || encode(deployment_id, 'hex'), 0))`. The insert guards of blocks, events, initialization changes and checkpoints and the escrow guard take it. The adapter takes it before it writes, and `read_initialization` takes it before it reads, so "absent" means rolled back.
- **Sealing.** `start_stream` inserts the deployment block, its ordered events, the initialization changes, the initial escrows and the generation-0 checkpoint in one transaction. The checkpoint seals the proof: afterwards no initialization change, and no event or block at or below the checkpoint, is accepted. At `COMMIT`, a deferred guard refuses a change whose event is not in the block named by `deploy_block_number`.
- **Proof reconstruction** (`InitializationProof`, [#242](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/242)): the block is `chain_blocks` at `deploy_block_number`; the events are `chain_events` of that block in `log_index` order; the changes are `indexer_initialization_changes` of the deployment key in `log_index` order; the deployment-time escrow snapshots are derived from those changes. The live `chain_escrows` rows are never used.
- A stream that was never initialized has no checkpoint row, so there is nothing to quarantine.
- **Adapter** (`repositories/chain_index.py`, identity `gpm_indexer_app`; runtime wiring is not part of it). Behind a checkpoint, `apply_finalized` returns `STALE_CHECKPOINT` when the stored blocks and events equal the batch up to the checkpoint and `CONFLICT` when they differ; ahead of it, or with a wrong parent hash, `GAP`. Quarantining a quarantined stream at its current generation returns `QUARANTINED` and keeps the first reason. A lost `COMMIT` raises `CommitOutcomeUnknown`; any other database failure raises `ChainIndexUnavailable` with nothing durable.
- **Downgrade** refuses while any of the five tables holds a row.

### 2.2.1 `escrow_intents` with its pre-quote row (PROPOSED)

TV4 answered `ACK_WITH_ACTIONS` on #215 at `7cfa475`: `escrow_intents` is the single authoritative off-chain intent record, no `job_intents` table exists, an owned `PENDING` row may exist before an attachment is pinned, and the escrow terms are set together once, at quote publication, with a one-to-one deployment-scoped `escrow_id`. It does not approve DDL, grants, admission or runtime. The proposal below answers TV4's actions and needs TV4's confirmation.

| Group | Columns | Written |
|---|---|---|
| Identity and request | `intent_id` (server UUIDv4), `client_id` (`users`, `RESTRICT`), `request_key`, `listing_id`, `requested_gpu_count`, `duration_seconds`, `attachment_object_id` (nullable, the client's chosen object), `created_at`, `admit_by` | at insert, immutable |
| Quote | `quoted_at`, `request_sha256`, `price_per_gpu_second_base_units`, `price_version`, `listing_version`, deployment key, `escrow_id`, `payer`, `payee`, `amount`, `expires_at`, `provider_ref`, `provider_version`, `payer_binding_id` | all null, then all set once |
| Decision | `state` (`PENDING`, `ADMITTED`, `ABORTED_NO_JOB`), `decided_at`, `job_id` | once, from `PENDING` |

- Unique `(client_id, request_key)`; unique (deployment key, `escrow_id`) where quoted; unique `job_id` where set. A replay compares **every** pre-quote request field, `attachment_object_id` included, before the row is reused; any difference is `IDEMPOTENCY_CONFLICT`. The later pin must name that same object.
- `request_sha256` is the quote request fingerprint and includes the attachment key (`null` or the pinned identity, B-STORE handoff section 5). It is written with the quote, after the server has pinned and resolved the reference; the order stays intent, pin, fingerprint, quote. The insert-time fields are a separate replay guard, not an early fingerprint.
- **Price snapshot.** `price_per_gpu_second_base_units` is the positive funded unit price from D-PRICE, in base units, and `amount` is the total in base units. `price_version` and `listing_version` are commercial versions: allocation, release and edits of the mock price do not change them. `mock_price_per_hour` is never converted into a funded price, and `updated_at` is not a version. The version rules are below; the version columns on `gpu_listings` come in a later TV2 revision.
- `admit_by` is database time plus a configured lifetime (`PENDING_PARAMS`). A quote and an `ADMITTED` decision are refused at or after it. Passing it decides nothing by itself and releases no pin.
- `decided_at` is null exactly while `PENDING`; `job_id` is set exactly when `ADMITTED`. A decided row never changes.
- **Transaction and lock.** Quote publication, pin, admission and abort each take the intent row `FOR UPDATE` first, then re-read the deadline from the database clock. Where admission also needs the Worker fence, Listing and Job locks, their order against the intent row is **open** and is fixed with B-ADMIT before any code.
- **ACL.** API: `INSERT` identity and request columns, `SELECT`, `UPDATE` of the quote group under a once-only guard. The decision columns are granted only with B-ADMIT, to the role that owns admission. Indexer, Relayer and Manager: `SELECT`, as in section 3.
- **Lock order with the Worker fence, Listing and Job blocks the admission transaction** until B-ADMIT fixes it.
- **TV4 re-ACK** on `dd6138d`: the consumer-facing intent and quote seam above is **confirmed**. Quote DTO fields are not defined here, and the DDL, constraints and ACL remain TV2's to propose.
- **Version contract, approved by TV1 (D2 of DEC-P3-BFIN-INTERFACE-04, as TV4 proposed):**
  - `listing_version` and `price_version` are positive `BIGINT`, only increasing, 1 at creation and backfill, with checked overflow; the new funded DTO carries them as decimal strings.
  - The funded unit price is null on a legacy Listing and, when set, an exact positive integer in base units within `uint256`, validated strictly before any cast, with no rounding, coercion or conversion from the mock price (section 1 uses `numeric` without scale for this reason).
  - `listing_version` increases only on a real change of model, VRAM, total, FXTC price or status; `price_version` only when the FXTC price is set, changed or cleared. Allocation, release, mock-price edits and `updated_at` change neither.
  - Version check and increase share the Listing lock and unit of work; a stale commercial write rejects every field.
  - **`PATCH` direction (D3):** the new versioned commercial write takes `expected_listing_version` as a canonical decimal string. It is not mandatory for v1 Create or `PATCH`, and the mock price is not reinterpreted. A legacy edit that really changes a commercial field also bumps `listing_version`. API-LIST-01..08 and authorization are unchanged.
  - **Open for TV4 and TV2:** exact DTO, routing, error mapping and coexistence tests, before the public API is implemented.

**As implemented by `0023_escrow_intent_schema` (PROPOSED, no G3).** Port: `escrow_intents/ports.py`; adapter: `repositories/escrow_intents.py`; pins: `storage_attachment_pins` with `pin_attachment` in the storage repository. Differences from the table above and still open:

- The quote group is written in two steps (`SIGNING.md` section 1.3): `commit_quote` sets `quote_committed_at` and the terms, which now include `payer_binding_version`; TV4 signs outside any transaction; `publish_quote` sets `signature` (65 bytes) and `quote_published_at`. Both are written once. "Quoted" in the rules above means committed.
- `commit_quote`, `publish_quote` and `release_quote` refuse alike (`NOT_PENDING`, `DEADLINE_PASSED`, `PAYER_BINDING_STALE`) and then return no quote, so a signature is never handed out for an expired, decided or stale intent. The deadline and the binding are read after every lock wait; the binding under the account lock of `consume_and_bind`. `read_intent` never carries the signature. The re-check at admission belongs to B-ADMIT, and the payee side is TV4's.
- `attachment_object_id` is the client's chosen object. The pin names it, or a `TEMP_JOB` snapshot whose `source_object_id` is it; `find_snapshot` recovers a finished snapshot after the original is deleted.
- Open: `gpu_listings` has no version or funded price columns yet, so nothing in these calls re-checks `listing_version` or `price_version`. TV4's Listing comparison runs before `publish_quote` without a fence until that revision exists.
- `listing_id` has no foreign key, so deleting a legacy Listing behaves as before; `create_intent` checks that it exists.
- Only `gpm_api_rw` has grants. Reads for the Indexer, Relayer and Manager and `UPDATE` of the decision columns wait for their consumers and B-ADMIT.

### 2.3 B04D: actions, attempts, nonce lanes (A-RELAY)

**`chain_actions`** (D15-01, D15-02, D15-03, D15-05): `id`; deployment key (target); `action_id` (for `mintClaim` it is `claimId`); `kind`; `selector`; `calldata`; `call_fingerprint bytes32`; `decision` (1 or 2 exactly when `kind = 'SETTLE'`); `expected_digest`; `business_id` (`escrowId`, `anchorId`, `claimId` or `providerRef`); `obligation_id`; `state`; `quarantine_reason`; `due_at`; `close_block_number`; `close_block_hash`; `close_digest`; `precondition_code`; `event_tx_hash`; `event_log_index`; `version`; `purged_at`.

- Unique (deployment key, `action_id`); unique `(id, chain_id, target_contract)` for the attempt foreign key; unique `(kind, obligation_id)` for `BIND`, `SETTLE` and `PUBLISH`. Everything the call is made of is immutable.
- **`call_fingerprint` (R215-07)** is set by the insert guard from the stored row and no role can insert or update it: `SHA256("GPM:CHAIN-ACTION:V1" || 0x0A || F)`, `F` = for each of `chain_id`, `target_contract`, `deployment_id`, `action_id`, `kind`, `selector`, `calldata`, `decision`, `expected_digest`, `business_id`, `obligation_id`, in that order, `uint32_be(len(v)) || v`. Integers are 8 bytes big-endian, `kind` is its ASCII name, byte values are stored bytes, null is length 0. The enqueuer computes the same value from what it meant to write, so equality is exact without reading `calldata`.
- `kind`: `MINT_CLAIM`, `REGISTER_PROVIDER`, `UPDATE_PROVIDER`, `DEACTIVATE_PROVIDER`, `REACTIVATE_PROVIDER`, `BIND`, `SETTLE`, `PUBLISH`.
- A row is inserted only as `PENDING`, `version = 1`, with every close column null.

**Close proof.** The only producer is A-RELAY's reconciliation step. It reads the pinned contract at one finalized block, by block hash, and passes a typed `FinalizedProof`: deployment key, `action_id`, block number and hash, `digest_at_block` (zero allowed), and either an event key or a `precondition_code`.

| From `PENDING` to | Proof | Further condition |
|---|---|---|
| `SUCCEEDED` | `digest_at_block = expected_digest` and an event key | the indexed event has the same contract, deployment, `action_id` and `action_digest`, at or below the proof block |
| `NOT_APPLICABLE` | `digest_at_block` zero at that block and a `precondition_code` | the precondition can never be true again; every attempt is `MINED_REVERTED` or `CANNOT_TAKE_EFFECT`, or there is none |
| `CONFLICT` | `digest_at_block` non-zero and different | sets `quarantine_reason` |

- `precondition_code` is a closed list: `ESCROW_STATE_PASSED`, `ESCROW_EXPIRED` (`BIND`), `CLAIM_EXPIRED`, `PROVIDER_VERSION_PASSED`.
- Allowed per kind, enforced by the database: `BIND` takes `ESCROW_STATE_PASSED` or `ESCROW_EXPIRED`; `SETTLE` takes `ESCROW_STATE_PASSED`; `MINT_CLAIM` takes `CLAIM_EXPIRED`; update, deactivate and reactivate take `PROVIDER_VERSION_PASSED`. `REGISTER_PROVIDER` and `PUBLISH` have none, so they are never `NOT_APPLICABLE`; one that cannot succeed stays `PENDING` and quarantined. Whether the precondition holds is the adapter's finding.
- The proof block is at or below the stream's checkpoint, and at or above every mined or `cleared_block_number` recorded for the action.
- No other transition exists and none leaves `SUCCEEDED`, `NOT_APPLICABLE` or `CONFLICT`.
- `CONFLICT` is a quarantine, not a settlement. It releases no reservation, marks nothing paid or refunded and leaves the obligation open. Unresolved attempts stay as they are.
- The database checks the shape of the proof and its agreement with indexed rows: the proof block is a `chain_blocks` row of that stream, the stream is not quarantined, and the event row matches. It cannot establish chain truth, so a close waits until the indexer has reached the proof block.
- A matching digest without its event stays `PENDING` with a `quarantine_reason`.

**Tombstone:** replay protection is not detail retention. The tombstone is the same row reduced to the D15-03 minimum with `purged_at` set, so the unique key keeps refusing a reuse. How long `calldata`, `signed_tx`, `salt` and the tombstone are kept is `PENDING_PARAMS`; the first migration deletes and nulls nothing.

**`chain_tx_attempts`**: `id`; `action_ref`; `chain_id`; `target_contract`; `signer`; `nonce`; `signed_tx`; `tx_hash`; `replaces`; `cleared_block_number`; `cleared_block_hash`; `outcome` (`UNRESOLVED`, `MINED_SUCCESS`, `MINED_REVERTED`, `CANNOT_TAKE_EFFECT`); `block_number`; `block_hash`; `receipt_status`; `event_tx_hash`; `event_log_index`.

- Foreign key `(action_ref, chain_id, target_contract)` to the action; foreign key `(chain_id, signer)` to the lane. Unique `(chain_id, tx_hash)`. At most one `MINED_*` per `(chain_id, signer, nonce)`.
- Inserted only as `UNRESOLVED`, with `nonce` equal to the lane's `open_nonce` after the same transaction.
- **Signed bytes are bound before they are stored.** The A-RELAY adapter decodes `signed_tx` and requires: chain ID, recovered signer and nonce equal the columns; recipient equals `target_contract`; data equals the action's `calldata`; value zero; `tx_hash = keccak256(signed_tx)`. It also recomputes `expected_digest` from `calldata`. PostgreSQL cannot decode a transaction, so this check is the adapter's and has its own oracle.
- A replacement has the same action, signer and nonce as `replaces`.
- **A new nonce** for an action is allowed only when every earlier attempt is `MINED_REVERTED` or `CANNOT_TAKE_EFFECT`, none is `MINED_SUCCESS`, and the caller records the finalized block at which the digest was still zero (`cleared_block_*`), as CONTRACTS.md section 10.3 requires.
- `outcome` leaves `UNRESOLVED` once. Signed bytes are immutable.

**`chain_nonce_lanes`**: primary key `(chain_id, signer)`; `signer_role` (immutable); `next_nonce`; `open_nonce` and `open_action_ref` (both null or both set); `lease_owner`; `lease_expires_at`; `lease_generation`; `quarantine_reason`; `version`.

- One row per signer gives one unresolved nonce across all targets. `next_nonce` and `lease_generation` never decrease.
- **Nonce consumption is not action completion.** A finalized receipt of our transaction frees the lane (`open_nonce` null) and leaves the action `PENDING` until its close proof.
- A nonce consumed by a transaction the record does not know quarantines the lane; `open_nonce` and the attempts stay. Expiry of a lease releases the lease only, never a nonce or an attempt.
- **One signer, one role** (ROLES_DEPLOYMENT.md section 1): `signer_role` is `FAUCET_MINTER`, `REGISTRAR`, `BINDER`, `SETTLEMENT` or `ANCHOR_PUBLISHER`. An attempt is refused unless its action's `kind` belongs to the lane's role (`MINT_CLAIM`; the four provider kinds; `BIND`; `SETTLE`; `PUBLISH`).
- Enforced by guard, not only by the port: `open_nonce` and `open_action_ref` are cleared only together, and only when an attempt with exactly that `(chain_id, signer, nonce = open_nonce, action_ref = open_action_ref)` is `MINED_*`; an attempt becomes `CANNOT_TAKE_EFFECT` only when a sibling of the same chain, signer, nonce and action is `MINED_*`.
- A new lease needs the previous one to be null or expired by the database clock, and increments `lease_generation`.
- **Expiry fences by itself (R215-06).** A lane write or an attempt write is accepted only while `lease_owner` and `lease_generation` match and `clock_timestamp() < lease_expires_at`, checked under the lane row lock. An expired holder gets `StaleLane` even if nobody has claimed the lane; it claims again, which raises the generation. A guard enforces the expiry check, not only the port.

### 2.3.1 B04D as implemented by `0022_chain_relay_schema`

PROPOSED: built on the A-RELAY port and the tables of §2.3, ahead of a G3 decision for this DDL and ACL (DEC-P3-BFIN-B04B-G3-01 covers B04B only). It is not for landing until that decision exists.

- `chain_actions` (row level security), `chain_nonce_lanes`, `chain_tx_attempts`, with `SECURITY INVOKER` guards for the rules of §2.3. The insert guard computes `call_fingerprint`. No runtime role holds `DELETE`.
- New group `gpm_relay_rw` for the login `gpm_relay_app` (identity `RELAY_IDENTITY`). The migration creates no login. The group also gets the deferred reads on `indexer_checkpoints`, `chain_blocks`, `chain_events` and `chain_escrows`.
- Inserts: API `MINT_CLAIM`, Manager the four provider kinds. `BIND`, `SETTLE` and `PUBLISH` have no inserting role yet. `gpm_anchor_rw`, the anchor tables and `escrow_intents` are not part of it.
- A writer enqueues inside its own transaction with `repositories.chain_relay.enqueue_action(tx, action)`; `PostgresChainActionStore(unit_of_work)` is the stand-alone writer and readback. A key already used by an action the writer cannot see answers `ActionConflict`.
- Adapter `PostgresRelayStore(unit_of_work, signed_bytes_match=...)`. It checks that `tx_hash` is Keccak-256 of `signed_tx`. The rest of the binding (chain, signer, nonce, recipient, data, value, digest) is the injected `signed_bytes_match(action, lane_key, nonce, signed_tx)`, because no transaction decoder is an approved backend dependency. **Open:** which component owns that decoder; proposed: the adapter, once C-WALLET's `coincurve` is on `main`.
- Lock order: lane advisory lock, action advisory lock, transaction-hash advisory lock, then rows. Every readback takes the lock of the write it settles.
- A lane owner may renew its own live lease; another owner waits for expiry, as the port states. Every claim raises the generation, so this narrows the sentence of §2.3 about a new lease.
- `close_action` also requires a checkpoint of the stream at or above the proof block that is not quarantined, and a proof block not older than any block recorded on the action's attempts.
- A stored `tx_hash` presented again to `open_attempt` answers `BytesMismatch`; the readback is `read_attempt`.
- The downgrade refuses while any of the three tables holds a row.

### 2.4 Anchor obligation and salt (D15-01, D15-04)

**`anchor_obligations`**: `id`; `job_id` (unique, nullable); `anchor_id`; `publish_action_id`; `scheme_version`; deployment key (anchor); `evidence_digest`; `commitment`.

**`anchor_salts`**: `obligation_id` (primary key and foreign key); `salt bytes32`. A separate table, so the isolation is a table grant that no `SELECT *` elsewhere reaches.

- **Eligibility:** a funded Job with an accepted, verified V1 receipt. A legacy or unfunded Job gets no obligation. The insert guard requires the Job's `signed_results` row and the funded marker. That marker arrives with B-ADMIT, so until its migration the guard refuses every insert.
- Both rows are inserted by the terminal-result writer in the transaction that accepts the result. Deferred foreign keys in both directions refuse a commit with one row and not the other, without giving the writer any `SELECT`.
- A `PUBLISH` action is refused unless its `action_id` is the obligation's `publish_action_id` and its deployment key is the obligation's. Before enqueueing, the anchoring path recomputes the commitment from the salt, the evidence digest and the target, and refuses a difference; the adapter binds `calldata` to the same values.
- **Evidence digest** as in SIGNING.md section 3: `SHA256("FOXISM:EVIDENCE:V1" || 0x0A || uint32_be(len(M)) || M || signature_raw)`, `M` = signed-result prefix followed by `payload_jcs_raw`, both parts from `extract_signed_parts_v1` over the accepted envelope. If they differ from the stored parts the transaction is aborted.
- `anchor_id`, `salt` and `publish_action_id` are three independent non-zero 32-byte CSPRNG draws, fixed at insert. Unique (deployment key, `anchor_id`). Identity, target and commitment never change, so every retry sends the same values.
- `job_id` can only go from a value to null, through `ON DELETE SET NULL` when the authorized purge deletes the Job. No role has `UPDATE`, so there is no other detach and no relink.

## 3. Roles and grants

New `NOLOGIN` groups `gpm_relay_rw`, `gpm_indexer_rw`, `gpm_anchor_rw`, each with its own login (`gpm_relay_app`, `gpm_indexer_app`, `gpm_anchor_app`; reserved names, no migration creates a login). Nothing is granted to `PUBLIC`. Each runtime login is a member of exactly one of the five groups below and no group is a member of another; the role bootstrap and the readiness probe refuse anything else. `S` select, `I` insert, `U(...)` column update, `-` none, `S(read set)` = `id`, deployment key, `action_id`, `kind`, `expected_digest`, `obligation_id`, `call_fingerprint`, `state`.

| Table | `gpm_api_rw` | `gpm_manager_rw` | `gpm_relay_rw` | `gpm_indexer_rw` | `gpm_anchor_rw` |
|---|---|---|---|---|---|
| `wallet_bindings` | S, I, U(state, revoked_at) | S | - | S | - |
| `wallet_challenges` | S, I, U(consumed_at) | - | - | - | - |
| `provider_registrations` | S | S, I | - | S, U(projection, version) | - |
| `faucet_claims` | S, I | S, U(state, version) | - | S | - |
| `indexer_checkpoints` | S | S | S | S, I, U | - |
| `chain_blocks`, `chain_events` | - | - | S | S, I | - |
| `chain_escrows` | S | S | S | S, I, U(state, event keys, version) | - |
| `escrow_intents` | S, I | S | S | S | - |
| `chain_actions` | S(read set), I | S(read set), I | S, U(state, quarantine, due, close columns, version) | - | S(read set), I |
| `chain_tx_attempts` | - | - | S, I, U(outcome, finality) | - | - |
| `chain_nonce_lanes` | - | - | S, I, U | - | - |
| `anchor_obligations` | - | I | - | - | S |
| `anchor_salts` | - | I | - | - | S |

**`chain_actions` has row level security**, because a column grant cannot limit rows:

| Group | Rows it may read | Rows it may insert |
|---|---|---|
| `gpm_api_rw` | `MINT_CLAIM` | `MINT_CLAIM` |
| `gpm_manager_rw` | `MINT_CLAIM`, provider kinds, `BIND`, `SETTLE` | provider kinds, `BIND`, `SETTLE` |
| `gpm_anchor_rw` | `PUBLISH` | `PUBLISH` |
| `gpm_relay_rw` | all (and the only group that updates) | none |

- No policy for any other role. The table owner bypasses row security, and no runtime uses the owner.
- Inserts are column grants that leave out the quarantine, close and purge columns. A unique violation against a row the caller cannot read is `ActionConflict`.
- None of the three enqueuing groups can read `calldata`, signed bytes or, except `gpm_anchor_rw` through `anchor_salts`, a salt.
- The terminal-result writer has no `SELECT` on `anchor_salts`, so `INSERT ... RETURNING salt` fails. The anchoring path reads no receipt: digest and commitment are computed by the writer.
- No other role receives anything on these tables.
- `signed_tx`, `salt` and `calldata` are never logged and never appear in an exception.
- The `escrow_intents` insert grant is final only with D-QUOTE; `BIND` and `SETTLE` inserts only with B-ADMIT and B-SETTLE; provider inserts by the Manager only once TV3 confirms that the Manager owns them.

## 4. Transactions, errors and readback

All ports run on the existing unit of work, `READ COMMITTED`. Arguments and results are immutable values. No RPC call, signing or send runs inside a database transaction.

**Lock order:** existing domain tiers, then faucet advisory lock, then lanes (sorted by chain ID and signer), then the action, then its attempts. A relayer or indexer transaction takes no domain row lock. The Manager moves `faucet_claims` to `MINTED` or `RELEASED` in its own transaction that only reads the closed action. Every lane and action write is a compare-and-set on `version` with a bounded retry; a transaction that finds an attempt on a lane it did not lock rolls back and starts again.

**Atomic enqueue.** The domain writer inserts the obligation and its action in one transaction, with the stable `action_id` drawn once. `PUBLISH` is the exception: the writer commits the obligation, with `publish_action_id`, together with the accepted result, and the anchoring path enqueues the action later from that row. "Already recorded" means the stored deployment key, `action_id`, `kind`, `expected_digest`, `obligation_id` and `call_fingerprint` are all identical to the intended ones, all readable with the read set; anything else is `ActionConflict`. `due_at`, state and quarantine are not part of the identity.

| Outcome | Rule for the caller |
|---|---|
| `Committed` | the only outcome after which bytes may be sent or a reply may claim success |
| `CommitRolledBack` | nothing is durable. `40001` or `40P01`: retry the whole transaction with the same IDs, bounded |
| `CommitUnknown` | read back by the key in section 5. Never resend, never mint a new ID |
| dependency failure before `COMMIT` | nothing is durable; retry is safe |
| unique violation | read the existing row; identical content (for an action: the identity above) is "already recorded", otherwise conflict |
| guard or check violation | a defect or a stale caller: no retry, sanitized error naming no value |

**Readback must be conclusive.** An in-doubt transaction still holds its row or advisory lock. The readback takes the same lock first (lane row, claim advisory lock, challenge row, binding row) and only then reads, so "absent" means rolled back, not "not yet visible". Where the key is only a new row (`enqueue`, `apply_finalized` event), insert again with the same identity and treat the unique violation as above.

## 5. Ports

### 5.1 A-RELAY

| Call | Results | Readback key |
|---|---|---|
| `enqueue(action)`, by the writing role of section 3 | `Created`, `AlreadyRecorded`, `ActionConflict` | deployment key and `action_id` |
| `ensure_lane(chain_id, signer, observed_nonce)` | `Ready`, `Behind` (chain nonce past the lane with nothing open: quarantine) | `(chain_id, signer)` |
| `claim_lane(chain_id, signer, owner, ttl)` | `Claimed(generation)`, `Held` | `lease_owner`, `lease_generation` |
| `next_pending(kinds, limit)` | read only, `PENDING`, unquarantined, `due_at` reached | none |
| `open_attempt(lane_claim, action_ref, expected_lane_version, nonce, signed_tx, tx_hash, replaces, retry_clearance)` | `Opened`, `LaneBusy`, `StaleLane`, `LaneQuarantined`, `ActionClosed`, `NotCleared`, `BytesMismatch` | `(chain_id, tx_hash)` |
| `authorize_send(lane_claim, attempt_id)`, before every send and rebroadcast | `Authorized(signed_tx)`, `StaleLane`, `LaneQuarantined`, `ActionQuarantined`, `StreamQuarantined`, `ActionClosed`, `Superseded` | none, safe to repeat |
| `record_outcome(lane_claim, attempt_id, finality)` | `Recorded`, `AlreadyRecorded`, `Stale` | `attempt_id` |
| `close_action(action_ref, state, FinalizedProof, expected_version)` | `Closed`, `Stale`, `Refused`, `IndexerBehind` | `action_ref` |
| `quarantine_lane(chain_id, signer, reason)`, `quarantine_action(action_ref, reason)` | `Quarantined` | same |

- Bytes are sent only after the attempt is `Committed` (or a conclusive readback finds the **same** `signed_tx`) **and** `authorize_send` has just answered `Authorized` in a committed transaction.
- `authorize_send` locks the lane and requires: a live lease; lane, action and the target's indexer stream not quarantined; the action `PENDING`; the lane's `open_nonce` and `open_action_ref` equal to the attempt's; the attempt `UNRESOLVED` and not replaced by another. It returns the stored bytes and writes nothing else.
- Limit: authorization cannot recall bytes already sent, and a quarantine set after it does not stop that one send. It stops the next one, and no send is reused: every rebroadcast asks again.
- A first attempt or a new nonce needs `open_nonce` null and `nonce = next_nonce`. A replacement needs `nonce = open_nonce` and the same action.
- `record_outcome` with a mined result also marks the other attempts of that nonce `CANNOT_TAKE_EFFECT` and clears the open nonce, in one transaction. It does not close the action.
- Every write checks `lease_owner`, `lease_generation` and expiry, so a stale or expired worker gets `StaleLane`.

### 5.2 A-IDX

| Call | Results |
|---|---|
| `read_checkpoint(stream)` | the row, or none |
| `start_stream(stream, deployment_block, ordered_events, projection_changes)` | `Created`, `AlreadyRecorded`, `Conflict` |
| `apply_finalized(stream, expected_generation, expected_block, blocks, events, projection_changes)` | `Applied`, `StaleCheckpoint`, `Gap` (not contiguous or parent hash differs), `Conflict` (same key, other content), `Quarantined` |
| `quarantine(stream, expected_generation, reason)` | `Quarantined`, `StaleCheckpoint` |

- A stream is one deployment key. `chain_events` has a foreign key (deployment key, `block_number`, `block_hash`) to `chain_blocks`, so an event cannot name another block or deployment.
- Initial deployment state is an atomic batch. `start_stream` receives the complete finalized deployment `FinalizedBlock`, all its ordered events, and all escrow projection changes from that block. Under a serialization lock keyed by deployment, the adapter inserts generation-0 checkpoint, block, events and escrow rows in one transaction; commit or rollback covers all of them. Block number 0 is valid. An exact repeat returns `AlreadyRecorded` without replaying projections; different initialization facts return `Conflict`.
- For `apply_finalized`, blocks, events, projections and checkpoint commit together with the checkpoint row locked first.
- Readback of initialization is one locking snapshot: `read_initialization(stream, deploy_block, escrow_ids)` returns the current checkpoint and an immutable `InitializationProof` for that deployment, including the exact block, ordered events, original projection changes, and deployment-time escrow snapshots for exactly the requested ids. The proof is written in the same transaction as generation-0 checkpoint, block, events and live escrow projections, and later binding/settlement transitions never rewrite it. Readback uses this immutable proof, not current escrow rows. `Created` and `AlreadyRecorded` are accepted only when the proof exactly matches all expected initialization facts and the current checkpoint is healthy at or beyond deployment. Unknown COMMIT is reconciled against the same proof; checkpoint height/hash alone is insufficient. An empty checkpoint/proof snapshot proves no initialization; partial or differing facts are a conflict and quarantine. No projection is replayed by reconciliation.
- For every write, the database adapter must realize the port's transaction guarantee; readback alone cannot substitute for the native PostgreSQL atomicity regression.
- The Indexer's `UPDATE` on checkpoints is limited by guard: `block_number` and `generation` only increase, `quarantine_reason` goes only from null to a value, and a quarantined stream accepts no block, event or projection.
- A block is refused unless its `parent_hash` is the stored hash of the previous block.
- Readback of `apply_finalized`: a checkpoint ahead of the batch is not enough. Read the `chain_blocks` hash at **each** block of the batch and compare every event column; applied only if all match.
- A repeated key counts as a duplicate only after the content compares equal.
- A finalized fact that changes is a quarantine, never an update. Releasing a quarantine is an operator procedure that no runtime role can perform. `generation` increases on every quarantine.
- Only finalized facts are stored; pending observations stay in process memory.

### 5.2.1 Consumer handoff for B04B (TV1-approved port amendment; TV2 adapter handoff)

Answers TV1's A-IDX preparation follow-up on #215 and the approved atomic deployment-initialization amendment. It names paths and value types for the calls below. This does not grant G3 or authorize adapter, schema, grants or runtime implementation.

| Item | Proposal |
|---|---|
| Port and value types | `backend/src/gpu_marketplace/chain_index/ports.py`, owner TV2 |
| Pure batch, projection and quarantine decisions | other modules in `chain_index/`, owner TV1 (A-IDX); they import the port only, no database or RPC client |
| PostgreSQL adapter, tables, grants | `backend/src/gpu_marketplace/repositories/chain_index.py` and one migration, owner TV2, after G3 |
| Pure tests | `backend/tests/test_chain_index_batch.py`, owner TV1 |
| Native tests (FIN-08, 09, 10, 21, 25) | `backend/tests/test_chain_index_postgres.py`, owner TV2 |

Value types, all frozen dataclasses. `bytes32` and `address` are `bytes` of exactly 32 and 20; integers are `int` (not `bool`) in the ranges of section 1.

| Type | Fields |
|---|---|
| `StreamKey` | `chain_id: int`, `contract: bytes`, `deployment_id: bytes` (the deployment key) |
| `Checkpoint` | `stream: StreamKey`, `block_number: int`, `block_hash: bytes`, `generation: int`, `quarantine_reason: str \| None` |
| `EscrowProjection` | `escrow_id: bytes32`, immutable `payer/payee: address`, `amount/expires_at: int`, `state: FUNDED \| BOUND \| PAID \| REFUNDED`, `funding_event: (tx_hash: bytes32, log_index: int)`, optional `binding_event` and `terminal_event` of the same type, and exact row `version: int` |
| `InitializationProof` | `stream: StreamKey`, exact `block: FinalizedBlock`, ordered `events: tuple[FinalizedEvent, ...]`, original `projection_changes: tuple[EscrowChange, ...]`, and immutable deployment-time `escrow_projections: tuple[EscrowProjection, ...]` for the requested ids |
| `InitializationReadback` | `checkpoint: Checkpoint \| None`, `proof: InitializationProof \| None`; proof remains immutable after current projection advances |
| `FinalizedBlock` | `number: int`, `block_hash: bytes`, `parent_hash: bytes`, `timestamp: int` |
| `FinalizedEvent` | `tx_hash: bytes`, `log_index: int`, `block_number: int`, `block_hash: bytes`, `topics: tuple[bytes, ...]` (1 to 4), `data: bytes`, `action_id: bytes \| None`, `action_digest: bytes \| None` |
| `EscrowChange` | `escrow_id: bytes`, `event: tuple[bytes, int]` (`tx_hash`, `log_index`), and one of `Funded(payer, payee, amount: int, expires_at: int)`, `Bound()`, `Paid()`, `Refunded()`; in #231 the event key is the two fields `tx_hash` and `log_index` |

- `start_stream(stream, block: FinalizedBlock, events: tuple[FinalizedEvent, ...], projection_changes: tuple[EscrowChange, ...]) -> StartResult`. It initializes the complete deployment block including empty blocks. Events are ordered by `(block_number, log_index)`; every projection change references exactly one event in that block and changes are in event order. Start generation is exactly 0. The adapter serializes starts by deployment key and atomically persists checkpoint, block, events and escrow projections. Exact duplicate initialization is idempotent and must not apply projection changes twice.
- `read_initialization(stream, deploy_block: int, escrow_ids: tuple[bytes, ...]) -> InitializationReadback` returns the current checkpoint and immutable initialization proof for that deployment in one locking snapshot. The proof contains exactly those escrow ids and their initial terms/state/event references/version as committed at deployment; it is independent of mutable current escrow rows. The consumer compares a healthy generation-0 checkpoint at or beyond deployment (and the deployment hash if still at that height) plus exact proof equality for `CREATED`, `ALREADY_RECORDED` and unknown COMMIT. The proof must be durable and atomically committed with the initial checkpoint, block, events and live projections. No current row is used to reconstruct the proof.
- `apply_finalized(stream, expected_generation: int, expected_block: int, blocks: tuple[FinalizedBlock, ...], events: tuple[FinalizedEvent, ...], projection_changes: tuple[EscrowChange, ...]) -> ApplyResult`. `expected_block` is the checkpoint the batch was built on; `blocks` starts at `expected_block + 1` and is contiguous; events are in `(block_number, log_index)` order.
- `ApplyResult` is the `StrEnum` `APPLIED`, `STALE_CHECKPOINT`, `GAP`, `CONFLICT`, `QUARANTINED`. `StartResult` is `CREATED`, `ALREADY_RECORDED`, `CONFLICT`. `QuarantineResult` is `QUARANTINED`, `STALE_CHECKPOINT`.
- Quarantine reason values are not fixed; the port takes a `str`, A-IDX proposes the values and TV2 adds the column check.
- **Provider-registration projection is a separate slice, B04B-P.** The B04B port above is the escrow projection only and does not wait for it. Until B04B-P lands, no provider change is carried, so the indexer must not advance the registry stream.

**Compatibility with A-RPC (#221, `aa35e22`, not merged).** `BlockRef` carries `block_hash` as a string, `get_logs` returns raw mappings and the verifier reports finality as `NOT_ESTABLISHED`. This port therefore takes its own byte types: A-IDX converts and validates, and decides finality before it builds a batch. The port does not import A-RPC.

### 5.3 C-WALLET and C-FAUCET

| Call | Results |
|---|---|
| `issue_challenge(user, chain, address, domain, purpose, binding_version, nonce_digest, render, ttl)` | `Issued` with the stored message |
| `load_challenge(challenge_id, user)`; `read_binding(user, chain)` | the stored challenge; the active binding, or none |
| `consume_and_bind(challenge_id, user)` | `Bound(version)`, `NotFound`, `Expired`, `Consumed` (every second submission), `AddressInUse`, `StaleVersion`, `PurposeMismatch` (proposed) |
| `reserve_claim(user, request_key, fingerprint, binding_id, recipient, claim_epoch, expires_at, limits, action)` | `Reserved`, `AlreadyReserved`, `KeyReused` (other fingerprint), `Cooldown(until)`, `CapReached`, `BindingStale` (also a recipient or chain that does not match the binding) |
| `finish_claim(claim_id, expected_version)` | `Minted`, `Released`, `StillOpen` |

- Signature verification happens before `consume_and_bind`, outside the transaction; the call re-checks expiry, ownership and consumption under lock.
- `reserve_claim` inserts the claim and enqueues `MINT_CLAIM` atomically.
- `limits` (amount, cooldown, daily cap, in base units) are the caller's configuration, not constants of this schema; amount is at most the daily cap and the cooldown is positive.
- The claim id is the `action_id` and the `business_id` of the `MINT_CLAIM`.
- Eligibility is a pure C-FAUCET rule over the facts the adapter gathers, called inside the faucet lock, so it exists once.
- `read_claim` takes the token deployment key, whose lock the in-doubt reservation holds.

### 5.4 Typed ports and ACK ledger

The signatures live in code, in [#231](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/231): `chain_accounts/ports.py` (B04A), `chain_index/ports.py` (B04B), `chain_relay/ports.py` (B04D), with `common/chain_values.py`. Where §5.1 to §5.3 list an operation's arguments, the code bundles them into value types (`LaneClaim` carries the lane version, `SignedAttempt` the attempt fields); the results and invariants are those above.

**Unknown COMMIT, typed.** Each write has a read on its port; a readback takes the lock the in-doubt transaction would hold and then reads.

| Write | Readback in #231 |
|---|---|
| `start_stream` | `read_initialization`, compared with healthy checkpoint plus exact immutable initialization proof; unknown COMMIT never compares checkpoint hash alone |
| `apply_finalized` | `read_batch`, compared with `batch_applied` |
| `quarantine` | `read_checkpoint` |
| `enqueue` | `read_action`; `StoredAction.records` decides already recorded or conflict |
| `ensure_lane`, `claim_lane`, `quarantine_lane` | `read_lane` |
| `open_attempt`; `record_outcome` | `read_attempt`; `read_attempt_by_id` |
| `close_action`, `quarantine_action` | `read_action_state` |
| `issue_challenge`, `consume_and_bind` | `read_challenge` |
| `reserve_claim`; `finish_claim` | `read_claim`; `read_claim_by_id` |

| Slice | Source | Consumer ACK | Still missing |
|---|---|---|---|
| B04A | TV2 (path and port) | TV3: `ACK_WITH_ACTIONS` at `3e5a2da`, corrections applied | TV3 confirmation, G3, DDL and ACL |
| B04B | TV2 (path and port) | TV1: port direction and pure preparation accepted (DEC-P3-B04B-B04D-PORT-01) | G3, DDL and ACL, B04B-P as a separate delivery |
| B04D | TV2 (path and port) | TV1: port direction and pure preparation accepted (DEC-P3-B04B-B04D-PORT-01) | durable adapter proof of outcome and restart recovery, G3, DDL and ACL |
| `escrow_intents` | TV2 proposal (§2.2.1) | TV4: seam confirmed at `dd6138d`; TV1: direction and version semantics accepted | exact DDL and ACL from TV2, `PATCH` DTO, lock order with B-ADMIT, G3 |

## 6. Outside this interface

| Interface | Owner | Depends on |
|---|---|---|
| Quote snapshot columns (price and listing versions, admission deadline), quote identity and signing | TV4 (`D-QUOTE`) | `D-PRICE`, `C-ESCROW` |
| Admission control, funded Job link, `BIND` obligation | TV2 (`B-ADMIT`) | `B-FIN-SCHEMA`, `B-STORE`, `D-PRICE` |
| Settlement decisions and `SETTLE` obligation | TV2 (`B-SETTLE`) | `B-ADMIT`, `B-DIS`, `C-ANCHOR` |
| Storage quotas and objects | TV2 (`B-STORE`) | `B-S3` |
| SIWE message, signature check, rebind policy, challenge lifetime | TV3 (`C-WALLET`) | `C-ABI` |
| Faucet eligibility and limits | TV3 (`C-FAUCET`) | `C-TOKEN`, `PENDING_PARAMS` |
| Registrar policy: when a provider action is enqueued | TV3 | `C-ABI` |
| Finality rule, polling, fee and replacement policy, ABI decoding | TV1 (`A-RELAY`, `A-IDX`) | `A-RPC` |
| Retention, purge, tombstone lifetime, backup coverage | stakeholders, TV1 and TV3 | `PENDING_PARAMS`; does not block the first migration |

## 7. Native acceptance oracles (all `NOT_RUN`)

PostgreSQL 16, real login per group, barriers rather than sleeps.

| ID | Package | Oracle |
|---|---|---|
| FIN-01 | all | fresh install and upgrade from the accepted parent head give one head; downgrade with a row present refuses and changes nothing |
| FIN-02 | all | the matrix of section 3 holds for every login, inherited membership and `PUBLIC` included; every `-` is denied |
| FIN-03 | all | fraction, `NaN`, zero, `2^256` and a 19 or 21 byte address are refused, never rounded |
| FIN-04 | B04A | two concurrent consumes of one challenge: one binding; an expired one never binds |
| FIN-05 | B04A | two concurrent binds of one address, and a rebind race: one `ACTIVE` row, versions strictly increase |
| FIN-06 | B04A | concurrent claims by account, by wallet and at the daily cap: no overshoot, pending counted |
| FIN-07 | B04A | no `RELEASED` unless the action is `NOT_APPLICABLE`, no `MINTED` unless `SUCCEEDED` |
| FIN-08 | B04B | replayed batch is idempotent; changed content, gap or wrong parent leaves projection and checkpoint unmoved |
| FIN-09 | B04B | two indexers on one stream: one `Applied`, the other `StaleCheckpoint` |
| FIN-10 | B04B | every forbidden escrow transition and term change is refused |
| FIN-11 | B04D | duplicate action identity never creates a second row, tombstone included |
| FIN-12 | B04D | two relayers on one signer: one open nonce; a stale lease generation writes nothing |
| FIN-13 | B04D | connection lost at `COMMIT` of `open_attempt`, both outcomes: readback is conclusive and nothing is sent unseen |
| FIN-14 | B04D | no insert other than `PENDING`; no `SUCCEEDED` or `NOT_APPLICABLE` without its typed proof; `NOT_APPLICABLE` refused with an `UNRESOLVED` attempt; no terminal state ever changes |
| FIN-15 | B04D | with each real login, rows of a foreign `kind` can be neither read nor inserted; `calldata` is unreadable to the three enqueuers; a login in two groups is refused |
| FIN-16 | anchor | the terminal writer cannot read `salt` by `SELECT` or `RETURNING`; only `gpm_anchor_rw` can |
| FIN-17 | anchor | the authorized purge of the Job succeeds with an open obligation, which survives with `job_id` null; no role can null or relink it |
| FIN-18 | B04D | signed bytes with another chain, signer, nonce, recipient, data, value or hash are refused before any write |
| FIN-19 | B04D | a mined revert frees the lane and keeps the action `PENDING`; a new nonce without clearance is refused; a foreign nonce quarantines and lease expiry frees nothing |
| FIN-20 | B04D | a proof with a wrong block hash, deployment, action or event, or from a quarantined stream, closes nothing; `CONFLICT` releases nothing |
| FIN-21 | B04B | an event with another block hash or deployment is refused; readback with the checkpoint ahead detects changed content at an old block |
| FIN-22 | anchor | no obligation for a legacy or unfunded Job; digest matches the C-ABI vectors; retries reuse `anchor_id`, `salt` and action ID; enqueueing twice makes one action |
| FIN-23 | B04D | a lane of one role refuses another role's `kind`; `open_nonce` cannot be cleared and an attempt cannot be marked `CANNOT_TAKE_EFFECT` without a mined sibling |
| FIN-24 | B04D | a `precondition_code` foreign to the `kind`, a proof block above the checkpoint or below a recorded block, closes nothing |
| FIN-25 | B04B | the Indexer cannot clear a quarantine, move a checkpoint back or write to a quarantined stream; a projection without its event is refused |
| FIN-26 | anchor | a commit with an obligation and no salt, or the reverse, fails; a `PUBLISH` with another action ID or target is refused |
| FIN-27 | B04D | an expired but unclaimed lease writes nothing and gets no authorization; the lane is not released by a mined attempt of another action, chain, signer or nonce |
| FIN-28 | B04D | `authorize_send` is refused for a quarantined lane, action or stream, a closed action and a replaced attempt; a quarantine committed before it always wins the race |
| FIN-29 | B04D | same identity with another `calldata`, `selector`, `decision` or `business_id` is `ActionConflict`; the database fingerprint equals the adapter's for fixed vectors; no enqueuer can write it or read `calldata` |

## 8. Decisions and open points

TV1 decided on [#215](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/215): `anchor_obligations.job_id` is `ON DELETE SET NULL`, subject to FIN-17; Relayer, Indexer and Anchor run with separate native logins and disjoint groups; `anchor_salts` stays a separate table. DEC-P3-BFIN-INTERFACE-02 also confirms: A-RELAY `close_action` waits until the indexer has reached the finalized proof block and verifies matching evidence; A-RELAY may read `chain_blocks`, `chain_events`, `chain_escrows` and the checkpoints within this ACL boundary; atomic projection, quarantine, exact signed bytes and the separate nonce and action lifecycles are preserved. None of this approves a migration, a grant or implementation.

Open, not yet confirmed:

1. **Provider actions: ownership decided** (DEC-P3-PARALLEL-EXECUTION-01, #189, confirming TV3's proposal). The Manager enqueues the action row in the same transaction as the provider state change, with a stable `actionId`, fingerprint, wallet and version; A-RELAY owns the Gateway registrar lease, `authorize_send`, nonce, stored signed bytes and rebroadcast; TV3 owns the contract invariants and writes no provider row. This is not approval of a grant or of the DDL.
2. **Intent and version contract: decided** (TV4 at `dd6138d`, TV1 D1 to D3). Open: the funded DTO, routing and error mapping, exact DDL, constraints and ACL, and the lock order against Worker fence, Listing and Job, fixed with B-ADMIT.
3. **B04A:** TV3's `ACK_WITH_ACTIONS` corrections are applied in #231 and here; TV3's confirmation is pending.
