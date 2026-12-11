# TV2 handoff: B-FIN-SCHEMA interface (B04A, B04B, B04D)

**Status: PROPOSED. Interface only.** No migration, role, grant, port or consumer code exists, and this file authorizes none. Change class L3. Merging it does not accept B-FIN-SCHEMA. Every acceptance oracle in section 7 is `NOT_RUN`.

**Read against:** C-ABI proposal [#198](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198) at `7ab0304f6a5220ae604b264def977690a6985d7b` and [DEC-P3-CABI-03](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7593063902) (D15-01..05). If #198 changes, this file follows it.

**Consumers:** B04D to A-RELAY, B04B to A-IDX, B04A to C-WALLET and C-FAUCET.

**Implementation gate:** B-BASE and C-ABI accepted, scoped G3 recorded. One migration revision, after `0016_dispute_schema` ([#206](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/206)). Constraint and index names are explicit in that revision, because adapters map errors by name. Downgrade refuses while any table below holds a row.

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

**`wallet_challenges`**: `id`; `user_id`; `chain_id`; `address`; `domain`; `purpose` (`LINK`, `REBIND`); `nonce_digest` (unique); `issued_at`; `expires_at > issued_at`; `consumed_at`.

- `consumed_at` goes from null to a value once, and only while `clock_timestamp() < expires_at`.
- The nonce itself is never stored. The lifetime is `PENDING_PARAMS` (candidate 5 minutes).

**`provider_registrations`**: `id`; `worker_id`; deployment key (registry); `provider_ref`; `wallet_binding_id`; projection `wallet`, `chain_version` (0 until a finalized event), `chain_active`, `block_number`, `tx_hash`, `log_index`; `version`.

- Unique (deployment key, `provider_ref`); unique (deployment key, `worker_id`).
- `chain_version` only increases (INV-14). The projection columns are written from finalized events only.
- The database stays the authority for capacity and reputation.

**`faucet_claims`**: `id`; `user_id`; `request_key uuid`; `request_fingerprint bytes32`; `wallet_binding_id`; deployment key (token); `claim_id`; `recipient`; `amount`; `claim_epoch`; `expires_at`; `action_ref`; `state` (`RESERVED`, `MINTED`, `RELEASED`); `created_at`; `version`.

- Unique `(user_id, request_key)`; unique (deployment key, `claim_id`); unique `action_ref`.
- `CHECK`: `claim_epoch * 86400 < expires_at <= (claim_epoch + 1) * 86400`.
- Only `RESERVED` to `MINTED` (its action is `SUCCEEDED`) or to `RELEASED` (its action is `NOT_APPLICABLE`). A `CONFLICT` or unresolved action keeps the reservation. Expiry alone never releases it.
- **Cap and cooldown:** every `RESERVED` and `MINTED` row counts. Reservation takes one transaction-scoped advisory lock per token deployment key, then checks the account cooldown, the wallet cooldown and the day's sum, then inserts, in `READ COMMITTED`. The lock uses a key space disjoint from the Worker locks. No extra counter table.

### 2.2 B04B: finalized projection (A-IDX)

**`indexer_checkpoints`**: primary key = deployment key (emitting contract); `block_number`; `block_hash`; `generation`; `quarantine_reason` (null when healthy).

**`chain_blocks`**: primary key (deployment key, `block_number`); `block_hash`; `parent_hash`. Empty blocks included. Compaction is `PENDING_PARAMS`.

**`chain_events`**: primary key `(chain_id, tx_hash, log_index)`; `contract`; `deployment_id`; `block_number`; `block_hash`; `topics bytea[]` (1 to 4 words); `data`; `action_digest` (null where the event has none). Append-only.

**`chain_escrows`**: primary key (deployment key, `escrow_id`); `payer`; `payee`; `amount`; `expires_at`; `state smallint` (1 `FUNDED`, 2 `BOUND`, 3 `PAID`, 4 `REFUNDED`); event key of funding, binding and the terminal event; `version`.

- Terms are immutable. Allowed: insert as `FUNDED`; `FUNDED` to `BOUND`; `BOUND` to `PAID` or `REFUNDED`; `FUNDED` to `REFUNDED` (reclaim). Events of one block apply in log order.
- A deposit with no intent is still projected: it is a real obligation.
- Provider reference and version are not in `EscrowFunded`; they come from the intent, or from a finalized `getEscrow` read.

**`escrow_intents`** (backend terms, so a projection can be compared with what was quoted): `intent_id`; deployment key; `escrow_id` (unique with the key); `payer`; `payee`; `amount`; `expires_at`; `provider_ref`; `provider_version`; `payer_binding_id`. All immutable. A mismatch with `chain_escrows` quarantines; neither row is rewritten.

### 2.3 B04D: actions, attempts, nonce lanes (A-RELAY)

**`chain_actions`** (D15-01, D15-02, D15-03, D15-05): `id`; deployment key (target); `action_id` (for `mintClaim` it is `claimId`); `kind`; `selector`; `calldata`; `decision` (1 or 2 exactly when `kind = 'SETTLE'`); `expected_digest`; `business_id` (`escrowId`, `anchorId`, `claimId` or `providerRef`); `obligation_id`; `state`; `quarantine_reason`; `due_at`; `final_block_number`; `final_block_hash`; `event_tx_hash`; `event_log_index`; `version`; `purged_at`.

- Unique (deployment key, `action_id`). Everything the call is made of is immutable.
- `kind`: `MINT_CLAIM`, `REGISTER_PROVIDER`, `UPDATE_PROVIDER`, `DEACTIVATE_PROVIDER`, `REACTIVATE_PROVIDER`, `BIND`, `SETTLE`, `PUBLISH`.

| From | To | Needs |
|---|---|---|
| `PENDING` | `SUCCEEDED` | all four finality columns; no `UNRESOLVED` attempt |
| `PENDING` | `NOT_APPLICABLE` | finalized block number and hash; no `UNRESOLVED` attempt |
| `PENDING` | `CONFLICT` | finalized block number and hash; sets `quarantine_reason` |
| terminal | anything | refused |

A matching digest without its event stays `PENDING` with a `quarantine_reason`. The proof itself (CONTRACTS.md section 10.3) is A-RELAY's; the database checks only that the columns exist and the transition is allowed.

**Tombstone:** the same row with `calldata`, `obligation_id` and other detail nulled and `purged_at` set, so the unique key keeps refusing a reuse. The first migration has no purge.

**`chain_tx_attempts`**: `id`; `action_ref`; `chain_id`; `signer`; `nonce`; `signed_tx`; `tx_hash`; `replaces`; `outcome` (`UNRESOLVED`, `MINED_SUCCESS`, `MINED_REVERTED`, `CANNOT_TAKE_EFFECT`); `block_number`; `block_hash`; `receipt_status`; `event_tx_hash`; `event_log_index`.

- Unique `(chain_id, tx_hash)`. At most one `MINED_*` per `(chain_id, signer, nonce)`.
- A replacement has the same action, signer and nonce as `replaces`.
- `outcome` leaves `UNRESOLVED` once. Signed bytes are immutable.

**`chain_nonce_lanes`**: primary key `(chain_id, signer)`; `next_nonce`; `open_nonce` and `open_action_ref` (both null or both set); `lease_owner`; `lease_expires_at`; `lease_generation`; `quarantine_reason`; `version`.

- One row per signer gives one unresolved nonce across all targets.
- `next_nonce` and `lease_generation` never decrease.

### 2.4 Anchor obligation and salt (D15-01, D15-04)

**`anchor_obligations`**: `id`; `job_id` (unique, nullable); `anchor_id` (unique); `scheme_version`; deployment key (anchor); `evidence_digest`; `commitment`. All immutable except the detach of `job_id`.

**`anchor_salts`**: `obligation_id` (primary key and foreign key); `salt bytes32`. A separate table, so the isolation is a table grant that no `SELECT *` elsewhere reaches.

Both rows are inserted in the transaction that accepts the terminal result.

## 3. Roles and grants

New `NOLOGIN` groups `gpm_relay_rw`, `gpm_indexer_rw`, `gpm_anchor_rw`, created by the role bootstrap. No migration creates a login. Nothing is granted to `PUBLIC`; none of the five groups below is a member of another. `S` select, `I` insert, `U(...)` column update, `-` none.

| Table | `gpm_api_rw` | `gpm_manager_rw` | `gpm_relay_rw` | `gpm_indexer_rw` | `gpm_anchor_rw` |
|---|---|---|---|---|---|
| `wallet_bindings` | S, I, U(state, revoked_at) | S | - | S | - |
| `wallet_challenges` | S, I, U(consumed_at) | - | - | - | - |
| `provider_registrations` | S | S, I | - | S, U(projection, version) | - |
| `faucet_claims` | S, I | S, U(state, version) | - | S | - |
| `indexer_checkpoints` | S | S | - | S, I, U | - |
| `chain_blocks`, `chain_events` | - | - | - | S, I | - |
| `chain_escrows` | S | S | S | S, I, U(state, event keys, version) | - |
| `escrow_intents` | S, I | S | S | S | - |
| `chain_actions` | S(identity, `kind`, `expected_digest`, `state`), I | S(same), I | S, U(state, quarantine, due, finality, version) | - | S, I |
| `chain_tx_attempts` | - | - | S, I, U(outcome, finality) | - | - |
| `chain_nonce_lanes` | - | - | S, I, U | - | - |
| `anchor_obligations` | - | I | - | - | S |
| `anchor_salts` | - | I | - | - | S |

- Which `kind` a role may insert is not a table grant, so a guard trigger classifies the caller as the Job lifecycle trigger does: `gpm_api_rw` only `MINT_CLAIM`; `gpm_manager_rw` the four provider kinds, `BIND` and `SETTLE`; `gpm_anchor_rw` only `PUBLISH`.
- The terminal-result writer has no `SELECT` on `anchor_salts`, so `INSERT ... RETURNING salt` fails.
- No other role receives anything on these tables.
- `signed_tx`, `salt` and `calldata` are never logged and never appear in an exception.
- The `escrow_intents` insert grant is final only with D-QUOTE; `BIND` and `SETTLE` inserts only with B-ADMIT and B-SETTLE.

## 4. Transactions, errors and readback

All ports run on the existing unit of work, `READ COMMITTED`. Arguments and results are immutable values. No RPC call, signing or send runs inside a database transaction.

**Lock order:** existing domain tiers, then faucet advisory lock, then lane, then action, then attempts. A relayer or indexer transaction takes no domain row lock. The Manager moves `faucet_claims` to `MINTED` or `RELEASED` in its own transaction that only reads the closed action.

| Outcome | Rule for the caller |
|---|---|
| `Committed` | the only outcome after which bytes may be sent or a reply may claim success |
| `CommitRolledBack` | nothing is durable. `40001` or `40P01`: retry the whole transaction with the same IDs, bounded |
| `CommitUnknown` | read back by the key in section 5. Never resend, never mint a new ID |
| dependency failure before `COMMIT` | nothing is durable; retry is safe |
| unique violation | read the existing row; identical content is "already recorded", otherwise conflict |
| guard or check violation | a defect or a stale caller: no retry, sanitized error naming no value |

**Readback must be conclusive.** An in-doubt transaction still holds its row or advisory lock. The readback takes the same lock first (lane row, claim advisory lock, challenge row, binding row) and only then reads, so "absent" means rolled back, not "not yet visible". Where the key is only a new row (`enqueue`, `apply_finalized` event), insert again with the same identity and treat the unique violation as above.

## 5. Ports

### 5.1 A-RELAY

| Call | Results | Readback key |
|---|---|---|
| `enqueue(action)`, inside the transaction that creates the obligation | `Created`, `AlreadyRecorded`, `ActionConflict` | deployment key and `action_id` |
| `ensure_lane(chain_id, signer, observed_nonce)` | `Ready`, `Behind` (chain nonce past the lane with nothing open: quarantine) | `(chain_id, signer)` |
| `claim_lane(chain_id, signer, owner, ttl)` | `Claimed(generation)`, `Held` | `lease_owner`, `lease_generation` |
| `next_pending(kinds, limit)` | read only, `PENDING`, unquarantined, `due_at` reached | none |
| `open_attempt(lane_claim, action_ref, expected_lane_version, nonce, signed_tx, tx_hash, replaces)` | `Opened`, `LaneBusy`, `StaleLane`, `LaneQuarantined`, `ActionClosed` | `(chain_id, tx_hash)` |
| `record_outcome(lane_claim, attempt_id, finality)` | `Recorded`, `AlreadyRecorded`, `Stale` | `attempt_id` |
| `close_action(action_ref, state, finalized_proof, expected_version)` | `Closed`, `Stale`, `Refused` | `action_ref` |
| `quarantine_lane(chain_id, signer, reason)`, `quarantine_action(action_ref, reason)` | `Quarantined` | same |

- A new attempt needs `open_nonce` null and `nonce = next_nonce`. A replacement needs `nonce = open_nonce` and the same action.
- `record_outcome` with a mined result also marks the other attempts of that nonce `CANNOT_TAKE_EFFECT` and clears the open nonce, in one transaction.
- Every write checks `lease_owner` and `lease_generation`, so a stale worker gets `StaleLane`. An expired lease does not make a sent transaction safe to forget.

### 5.2 A-IDX

| Call | Results |
|---|---|
| `read_checkpoint(stream)` | the row, or none |
| `start_stream(stream, deploy_block, block_hash)` | `Created`, `AlreadyRecorded`, `Conflict` |
| `apply_finalized(stream, expected_generation, expected_block, blocks, events, projection_changes)` | `Applied`, `StaleCheckpoint`, `Gap` (not contiguous or parent hash differs), `Conflict` (same key, other content), `Quarantined` |
| `quarantine(stream, expected_generation, reason)` | `Quarantined`, `StaleCheckpoint` |

- Blocks, events, projections and the checkpoint commit together. The checkpoint row is locked first.
- Readback of `apply_finalized` is the checkpoint: at or past the new block with the same hash means applied.
- A finalized fact that changes is a quarantine, never an update. Releasing a quarantine is an operator procedure that no runtime role can perform. `generation` increases on every quarantine.
- Only finalized facts are stored; pending observations stay in process memory.

### 5.3 C-WALLET and C-FAUCET

| Call | Results |
|---|---|
| `issue_challenge(user, chain, address, domain, purpose, nonce_digest, ttl)` | `Issued` |
| `consume_and_bind(challenge_id, user, expected_version)` | `Bound(version)`, `AlreadyBound` (same challenge, same user), `Expired`, `Consumed`, `AddressInUse`, `StaleVersion` |
| `reserve_claim(user, request_key, fingerprint, binding_id, limits, action)` | `Reserved`, `AlreadyReserved`, `KeyReused` (other fingerprint), `Cooldown(until)`, `CapReached`, `BindingStale` |
| `finish_claim(claim_id, expected_version)` | `Minted`, `Released`, `StillOpen` |

- Signature verification happens before `consume_and_bind`, outside the transaction; the call re-checks expiry, ownership and consumption under lock.
- `reserve_claim` inserts the claim and enqueues `MINT_CLAIM` atomically.
- `limits` (amount, cooldown, daily cap) are the caller's configuration, not constants of this schema.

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
| FIN-01 | all | fresh install and upgrade from `0016` give one head; downgrade with a row present refuses and changes nothing |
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
| FIN-14 | B04D | no terminal state with an `UNRESOLVED` attempt (except `CONFLICT`); no terminal state ever changes |
| FIN-15 | B04D | each role inserting a foreign `kind` is refused |
| FIN-16 | anchor | the terminal writer cannot read `salt` by `SELECT` or `RETURNING`; only `gpm_anchor_rw` can |
| FIN-17 | anchor | the 23-day Job purge succeeds with an open obligation, which survives without the link |

## 8. Open points

1. **Job purge and `anchor_obligations.job_id`.** Proposed `ON DELETE SET NULL`, so the purge keeps working and the obligation survives without the link. D15 grants no new retention, so `RESTRICT` is not proposed. TV1 and TV3 to confirm.
2. **Which logins run the relayer, indexer and anchoring paths.** Separate logins give the isolation of section 3; one login holding several groups would not. TV1 to decide.
3. **Who enqueues provider actions.** Section 3 assumes the Manager. TV3 to confirm.
4. **Table count.** The `#95` candidate catalog has no separate `escrow_intents` or `anchor_salts`. TV1 to accept the two, or fold `escrow_intents` into `job_intents` with D-QUOTE.
