# TV2 handoff: B-FIN-SCHEMA early interface (D15, A-RELAY, A-IDX)

**Status: PROPOSED.** Interface only. No migration, role, grant or code exists, and none is authorized by this file. Change class L3.

**Read against:** C-ABI proposal [#198](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198) at `1d7626a85dea9d1b3aaaedc4e71c2784588597fe` and [DEC-P3-CABI-03](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7593063902) (D15-01..05). If #198 changes, this file follows it.

**Migration lane:** one revision, after `0016_dispute_schema` ([#206](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/206)). It is written once C-ABI is accepted.

**Not covered here:** wallet bindings and challenges, provider records, faucet reservations (rest of B04A).

## 1. Column types

| Value | Type and check |
|---|---|
| `bytes32` | `bytea`, `octet_length = 32`; IDs also not all zero |
| `address` | `bytea`, `octet_length = 20` |
| selector | `bytea`, `octet_length = 4` |
| `uint64`, nonce, chain ID, block number, log index | `bigint >= 0`; a larger value read from chain is quarantined, never truncated |
| amount | `numeric` **without** scale, `CHECK (v = trunc(v) AND v > 0 AND v <= 2^256 - 1)`. `numeric(78,0)` would round a fraction before any check sees it |

## 2. Tables

### 2.1 `chain_actions` (D15-01, D15-02, D15-03, D15-05)

| Column | Notes |
|---|---|
| `id uuid` | primary key |
| `chain_id`, `target_contract`, `deployment_id`, `action_id` | **unique together**; immutable. For `mintClaim`, `action_id` is `claimId` |
| `kind text` | `MINT_CLAIM`, `REGISTER_PROVIDER`, `UPDATE_PROVIDER`, `DEACTIVATE_PROVIDER`, `REACTIVATE_PROVIDER`, `BIND`, `SETTLE`, `PUBLISH`; immutable |
| `selector`, `calldata bytea` | the exact encoded call, so every typed argument is kept without a lossy form |
| `decision smallint` | `1` or `2` exactly when `kind = 'SETTLE'`, otherwise null |
| `expected_digest` | immutable |
| `business_id` | `escrowId`, `anchorId`, `claimId` or `providerRef` |
| `obligation_id uuid` | domain record, may be null after purge |
| `state text` | `PENDING`, `SUCCEEDED`, `NOT_APPLICABLE`, `CONFLICT` |
| `version bigint` | compare-and-set |
| finality | `final_block_number`, `final_block_hash`, `event_tx_hash`, `event_log_index` |
| `purged_at` | null until a later, approved purge |

Guard (trigger): identity and call columns never change; only `PENDING` moves to a terminal state; `SUCCEEDED` needs all finality columns; `NOT_APPLICABLE` needs a finalized block and no attempt left `UNRESOLVED`.

**Tombstone:** the same row with `calldata`, `obligation_id` and the other detail nulled and `purged_at` set. The unique key therefore keeps refusing a reuse without a second table. The first migration grants no `DELETE` and no purge.

### 2.2 `chain_tx_attempts` (D15-01)

| Column | Notes |
|---|---|
| `id uuid`, `action_ref uuid` | foreign key to `chain_actions` |
| `chain_id`, `signer`, `nonce` | |
| `signed_tx bytea` | exact bytes, immutable; only a later purge may null them |
| `tx_hash` | unique with `chain_id` |
| `replaces uuid` | same action, signer and nonce as the attempt it replaces |
| `outcome text` | `UNRESOLVED`, `MINED_SUCCESS`, `MINED_REVERTED`, `CANNOT_TAKE_EFFECT` |
| finality | `block_number`, `block_hash`, `receipt_status`, `event_tx_hash`, `event_log_index` |

### 2.3 `chain_nonce_lanes` (D15-01)

Primary key `(chain_id, signer)`; `next_nonce`; `open_nonce` and `open_action_ref`, both null or both set; `version`. One row per signer enforces one unresolved nonce across all targets. Lock order: **lane row first, then the action, then its attempts**. No domain row lock and no RPC call while a lane is locked.

### 2.4 `escrow_intents`

`intent_id uuid` primary key; `escrow_id` unique; `chain_id`, `escrow_contract`, `deployment_id`; `payer`, `payee`, `amount_base_units`, `expires_at`, `provider_ref`, `provider_version`, `payer_binding_version`, all immutable; `chain_state smallint 0..4`, written from finalized facts only. Quote snapshot columns (`price_version`, `listing_version`) are added with D-QUOTE.

### 2.5 `anchor_obligations` and `anchor_salts` (D15-01, D15-04)

`anchor_obligations`: `id uuid`; `job_id` unique, nullable; `anchor_id` unique; `scheme_version`; `chain_id`, `anchor_contract`, `deployment_id`; `evidence_digest`; `commitment`.

`anchor_salts`: `obligation_id` primary key and foreign key; `salt`. A separate table, so that the isolation is a table grant and no `SELECT *` elsewhere can reach it.

Both rows are inserted in the transaction that accepts the terminal result.

## 3. Roles and grants

New `NOLOGIN` groups, created by the role bootstrap. No login is created by a migration. Nothing is granted to `PUBLIC`, and no group below is a member of another.

| Table | `gpm_manager_rw` | `gpm_relay_rw` | `gpm_indexer_rw` | `gpm_anchor_rw` | `gpm_api_rw` |
|---|---|---|---|---|---|
| `chain_actions` | `INSERT` | `SELECT`, `UPDATE` of state, version, finality | none | `INSERT`, `SELECT` for `PUBLISH` | none |
| `chain_tx_attempts` | none | `SELECT`, `INSERT`, `UPDATE` of outcome, finality | none | none | none |
| `chain_nonce_lanes` | none | `SELECT`, `INSERT`, `UPDATE` | none | none | none |
| `escrow_intents` | `SELECT` | `SELECT` | `SELECT`, `UPDATE (chain_state)` | none | decided with B-ADMIT |
| `anchor_obligations` | `INSERT` | none | none | `SELECT` | none |
| `anchor_salts` | `INSERT` | none | none | `SELECT` | none |

- The terminal-result writer has no `SELECT` on `anchor_salts`, so `INSERT ... RETURNING salt` fails.
- "For `PUBLISH`" is not expressible as a table grant: a trigger refuses any other `kind` from `gpm_anchor_rw`.
- Required negative tests with real logins: every "none" above, inherited membership and `PUBLIC` included.
- `signed_tx` and `salt` are never logged and never appear in an exception.

## 4. Ports

All run on the existing unit of work. `CommitUnknown` is read back, never resent. Arguments and results are immutable values.

**A-RELAY** (`gpm_relay_rw`; `enqueue` is also called inside the domain transaction that creates the obligation)

| Call | Result |
|---|---|
| `enqueue(action)` | `Created`, `AlreadyRecorded` (identical), `ActionConflict` (same identity, other content) |
| `open_attempt(action_ref, signer, signed_tx, tx_hash, nonce, replaces, expected_lane_version)` | `Opened` only after a known `COMMIT`; send only then. `LaneBusy`, `StaleLane` |
| `record_outcome(attempt, finality, expected_action_version)` | `Recorded`, `Stale` |
| `close_action(action_ref, terminal_state, finalized_proof, expected_version)` | `Closed`, `Stale`, `Refused` (an attempt is still unresolved) |
| `next_unresolved(chain_id, signer)` | read only |

**A-IDX** (`gpm_indexer_rw`)

| Table | Keys |
|---|---|
| `chain_events` | primary key `(chain_id, tx_hash, log_index)`; contract, block number and hash, topic, data |
| `indexer_checkpoints` | primary key `(chain_id, contract, deployment_id)`; block number and hash, `generation`, `quarantined_reason` |

| Call | Result |
|---|---|
| `read_checkpoint(stream)` | read only |
| `apply_finalized(stream, expected_generation, expected_block, events, next_block)` | events, projection and checkpoint in one transaction: `Applied`, `StaleCheckpoint`, `Conflict` (same event key, other content) |
| `quarantine(stream, expected_generation, reason)` | `Quarantined`, `StaleCheckpoint` |

Only finalized facts are stored. Pending observations stay in process memory.

## 5. Open points

1. **Job purge and `anchor_obligations.job_id`.** Proposed: `ON DELETE SET NULL`, so the 23-day purge keeps working and the obligation survives without the link. D15 grants no new retention, so `RESTRICT` is not proposed. TV1 and TV3 to confirm.
2. **Which logins run the relayer and the indexer.** The groups above work with either one Manager login holding several memberships or separate logins. Separate logins are what gives the isolation. TV1 to decide.
3. Retention horizon, tombstone lifetime and backup coverage stay `PENDING_PARAMS`; none blocks the first migration.
