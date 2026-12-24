# TV2 G3 proposal: anchor obligations and per-attempt gas/fee persistence (PROPOSED)

Owner: TV2 (schema, ACL). Decision: TV1. Consumers: TV3 (C-ANCHOR, A-RELAY), TV5 (terminal writer). Delivery IDs: B-FIN-SCHEMA (B04D),
B-SETTLE, C-ANCHOR. Base: Alembic head `0031_dispute_evidence_version` on #337.

**Proposal only. No migration, role, grant or login is created by this document, no revision number is taken, and nothing was run.** The
two parts are independent and can be decided separately.

If a part is outside the MVP, the affected delivery is: part A, C-ANCHOR (`PUBLISH` stays unavailable; no Job is anchored); part B, A-RELAY
live signing (every signed transaction is refused, because there is no approved fee to compare it with).

## Part A. Anchor obligation and salt

### A1. Why it is blocked now

`0022` creates `chain_actions` with the kind `PUBLISH` and the lane role `ANCHOR_PUBLISHER`, but no policy lets any role insert a `PUBLISH`,
and no table holds an obligation or a salt. TV3's port `anchoring/ports.py` (#338) has a fake store only.

### A2. Tables (from `TV2_B_FIN_SCHEMA_INTERFACE.md` 2.4, D15-01, D15-04)

`anchor_obligations`

| Column | Type | Rule |
|---|---|---|
| `id` | `uuid` | primary key |
| `job_id` | `uuid` null | unique; foreign key to `jobs`, `ON DELETE SET NULL` |
| `chain_id`, `contract`, `deployment_id` | `bigint`, `bytea(20)`, `bytea(32)` | the ResultAnchor deployment; non-zero |
| `anchor_id` | `bytea(32)` | non-zero; unique with the deployment |
| `publish_action_id` | `bytea(32)` | non-zero; unique with the deployment |
| `scheme_version` | `smallint` | `= 1` |
| `evidence_digest` | `bytea(32)` | non-zero |
| `commitment` | `bytea(32)` | non-zero |
| `created_at` | `timestamptz` | database clock |

`anchor_salts`: `obligation_id uuid` (primary key, foreign key to `anchor_obligations`), `salt bytea(32)` non-zero. A separate table, so
isolation is a table grant.

A deferred constraint trigger on each table refuses a COMMIT that leaves one row without the other. The status of TV3's port (`RESERVED`,
`PUBLISHED`, `FAILED`, `DUPLICATE`) is **not** stored here: it is read from the one `chain_actions` row of `publish_action_id`. A second
copy could disagree with the finalized action. See question 3.

### A3. Guards

- **Insert:** the Job has an accepted `signed_results` row and an `escrow_intents` row in state `ADMITTED` with that `job_id` (the funded
  marker). A legacy, unfunded, cancelled or `SYSTEM_FAULT` Job is refused.
- **Update:** refused, except `job_id` from a value to null by the foreign key action of an authorized purge.
- **Delete:** refused; no role holds it.
- **`PUBLISH` action:** `action_id`, deployment and `business_id` equal the obligation's `publish_action_id`, deployment and `anchor_id`, and
  `obligation_id` equals its `id`. Checked in the insert guard of `chain_actions`.

### A4. Roles and effective ACL

| Role | `anchor_obligations` | `anchor_salts` | `chain_actions` |
|---|---|---|---|
| `gpm_manager_rw` | `INSERT` | `INSERT`, never `SELECT` or `RETURNING` | unchanged |
| `gpm_anchor_rw` (new `NOLOGIN` group) | `SELECT` | `SELECT` | read set and `INSERT`, policy `kind = 'PUBLISH'` only |
| `gpm_relay_rw`, `gpm_api_rw`, `gpm_indexer_rw`, others | none | none | unchanged |

The insert guard runs with the writer's rights and needs only reads the Manager already has (`signed_results` since 0007, `escrow_intents
(job_id, state)` since 0027). The reserved login `gpm_anchor_app` follows the evidence reader rule: never created by a
migration or the bootstrap; the group is empty or has exactly that compliant member. `0031` accepted that rule for its own login only, so this
needs its own approval.

### A5. Transaction and recovery

- Both rows are inserted in the terminal-result transaction, after `signed_results` and before the COMMIT, under the locks that writer
  already holds. No new lock is taken. TV5 owns the call site in the terminal writer; TV2 owns the SQL.
- `anchor_id`, `salt` and `publish_action_id` are three independent random draws made before the transaction, and the commitment is computed
  once from them. A replay finds the obligation by `job_id` and draws nothing.
- Unknown COMMIT: the writer already reads the terminal Job back; the obligation is present exactly when that COMMIT was durable.
- Enqueueing the `PUBLISH` action is a later, separate transaction of the anchor identity, idempotent on `publish_action_id`.

This differs from TV3's `AnchorStore.reserve`, which stores an obligation in a transaction of its own. With the terminal writer storing it,
that port needs `read` and the action enqueue only.

### A6. Migration, downgrade, tests

The upgrade refuses any drift of the parent and any pre-existing object. The downgrade refuses while an obligation, a salt or a `PUBLISH`
action exists, or while the group has a member. No backfill: Jobs that ended earlier get no obligation.

Native tests: FIN-16, FIN-17, FIN-22 and FIN-26 of the interface document, plus one race (two terminal writers make one obligation), one
unknown COMMIT in both outcomes, the exact ACL matrix with `PUBLIC` and inherited paths, upgrade, refused downgrade and re-upgrade. All NOT_RUN.

## Part B. Gas and fee of a signed attempt

### B1. Why it is blocked now

`chain_relay/transaction_validation.py` compares each decoded transaction with an `AttemptFeeAuthority` (gas limit, max fee, max priority
fee, nonce, action, replaced attempt). Only tests build one. `chain_tx_attempts` stores the signed bytes and no approved figures. TV1 decision
7727467784 forbids comparing decoded bytes with themselves, so live signing has no lawful source.

### B2. Schema

New columns of `chain_tx_attempts`, written by the Relay with the attempt, in the same INSERT as the signed bytes, before any send:

| Column | Type | Rule |
|---|---|---|
| `gas_limit` | `numeric(20,0)` | integer, 1 to 2^64 - 1 |
| `max_fee_per_gas` | `numeric(78,0)` | integer, 0 to 2^256 - 1 |
| `max_priority_fee_per_gas` | `numeric(78,0)` | integer, 0 to `max_fee_per_gas` |

- All three are set or all three are null. Null marks an attempt that existed before the revision: it can be reconciled, never replaced and
  never sent again. A new attempt without them is refused by the insert guard. There is no backfill from the signed bytes.
- Immutable: they join the identity list of `fn_chain_tx_attempts_guard`.
- A replacement must have both fees strictly higher than the attempt it replaces (guard). How much higher is a value (B4).

### B3. Where the approval comes from

Columns written by the signer's own caller are a durable record, not an approval. Proposal: the approved ceilings are deployment
configuration that the Relay composition reads (pinned like the manifest), never a request value. The composition derives the figures under those ceilings,
stores them with the attempt, and the validator compares the decoded bytes with the **configured plan before** the INSERT. After a restart the
stored row is the authority for a resend and for the next replacement.

Readback: TV2 adds `read_attempt_fees(attempt_id)` returning the six fields of `AttemptFeeAuthority`, and an obligation readback for
`VerifiedActionObligation` of `BIND`, `SETTLE` and `PUBLISH`. The Relay group reads both; for `BIND` and `SETTLE` its read of the owning
rows must be checked against the cumulative matrix first and may add columns to this G3.

### B4. Values that stay `PENDING_PARAMS` (TV1)

Gas limit per action kind, maximum fee and priority fee, minimum bump of a replacement, maximum replacements per nonce, and a native-coin
budget per signer. This proposal picks none of them.

### B5. ACL, migration, tests

`gpm_relay_rw` gains `SELECT` and `INSERT` on the three columns and no `UPDATE`. No other role gains anything. The downgrade refuses while any
row holds a figure.

Native tests: exact integers at both ends of each range; priority over max refused; partly null refused; an UPDATE refused; a replacement
with one equal fee refused; the figures and the bytes are both present or both absent after an unknown COMMIT; a restart rebuilds an equal
`AttemptFeeAuthority`; a transaction decoded with other figures is refused before the INSERT; the exact ACL matrix. All NOT_RUN.

## Order and dependencies

| Step | Owner | Waits for |
|---|---|---|
| decide A and B, assign revision numbers after `0031` | TV1 | this proposal |
| migrations, readiness pins, adapters, native tests | TV2 | the decision |
| anchor identity composition; Relay use of the fee readback | TV3 | TV2 adapters |
| obligation insert call in the terminal writer | TV5 | TV2 adapter |

## Questions for TV1

1. Is part A in the MVP? If not, please record C-ANCHOR as deferred.
2. Is part B approved, and who supplies the B4 values?
3. May the obligation status be derived from `chain_actions` (A2) instead of being stored, with TV3 adapting `AnchorStore`?
4. May `gpm_anchor_app` follow the evidence reader login rule (A4)?
