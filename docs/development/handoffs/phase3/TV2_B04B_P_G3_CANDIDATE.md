# TV2 candidate: B04B-P exact DDL, ACL, guards and readiness (G3 candidate)

**Delivery ID:** B04B-P. **Change class:** L3. **Status: PROPOSED G3 candidate. Not a migration, not accepted DDL, no revision id reserved.**

Prepared under `DEC-P3-B04BP-PREPARATION-01` (TV1, comment on [#285](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/285)): "TV2 may prepare and implement the bounded provider slice ... and present exact DDL/ACL/guards/readiness + native test packet for scoped G3." That comment also says this is preparation authority, not exact SQL G3, source landing approval, deployment, funded activation or B-FIN acceptance. Nothing here changes that. The design it implements is `TV2_B04B_P_PROVIDER_REGISTRATION.md` (#285, head `66d39d48`); lock order is section 5 of `TV2_D_LIST_PERSISTENCE.md` as amended by #277 (`e4ee0b0e`).

**Written, not verified.** No test was run locally; CI on the exact head is the test run. Until it passes, every claim below about behavior is "written", not "verified".

## 1. What is in this packet

| File | What it is |
|---|---|
| `docs/development/handoffs/phase3/b04b_p/candidate_upgrade.sql` | exact SQL: two tables, two guard functions, two triggers, all grants |
| `docs/development/handoffs/phase3/b04b_p/candidate_downgrade.sql` | exact downgrade: refuses while any row exists, then removes everything |
| `backend/tests/test_provider_registrations_candidate_postgres.py` | native tests BP-01 to BP-17 on real PostgreSQL; they apply the two SQL files to a disposable database at `0023_escrow_intent_schema` |

Not in this packet, on purpose: an Alembic revision (a revision id is assigned at G3, after the accepted `0024`), a readiness probe change, a store or adapter (the A-IDX port amendment is not agreed, section 8), any new role or login.

## 2. Objects

Tables: `provider_registrations` (one provider store, as accepted) and `indexer_stream_verifications` (freshness evidence). **The second table is a new-table decision for TV1** (AGENTS.md: never add a table without explicit permission). The alternative that adds no table is four nullable columns on `indexer_checkpoints`; that would change a `0020` table and its fingerprinted guard, so the candidate chose the companion table. TV1 picks.

`provider_registrations`:

- identity (immutable): `id`, `worker_id` (FK `workers`, `RESTRICT`), `chain_id`, `contract` (registry), `deployment_id`, `provider_ref`; unique (deployment key, `provider_ref`) and unique (deployment key, `worker_id`);
- finalized projection (Indexer only, from a verified event): `chain_version`, `chain_active`, `wallet`, `wallet_binding_id`, `wallet_binding_version`, `block_number`, `tx_hash`, `log_index` (composite FK to `chain_events`, so no projection without its event), `version`;
- pending intent (Manager sets; the Indexer clears with the matching event): `pending_action_id` (composite FK to `chain_actions`, so a pending action is a real action of the same registry deployment), `pending_kind`, `pending_action_digest`, `pending_expected_version`, `pending_binding_id`, `pending_binding_version`, `pending_wallet`.

Checks: `ck_provider_registrations_identity`, `_projection` (all-or-none finalized set, no active version 0, address and 32-byte shapes), `_pending` (all-or-none; `REGISTER` only at expected version 0; a `DEACTIVATE` carries no binding or wallet, every other kind carries all three).

`indexer_stream_verifications`: one row per stream; the verified head number, hash and checkpoint generation, and `verified_at`, which the guard sets from `clock_timestamp()` and which no caller can write.

## 3. Guards (exact text is in the SQL file)

`fn_provider_registrations_guard` runs before every insert and update, `SECURITY INVOKER`, `search_path = pg_catalog`. It first takes the exclusive registry stream fence (the `0020` key text), reads the checkpoint without a row lock, and refuses everything while the stream is quarantined. Then exactly two row changes are legal:

- **Prepare** (insert, or an update that sets a pending action on a row that has none): the finalized columns are untouched; the kind is legal for the current state (`UPDATE` and `DEACTIVATE` need an active version, `REACTIVATE` an inactive one, `REGISTER` only at insert); `pending_expected_version` equals `chain_version`; a `chain_actions` row exists for this registry deployment with the same action id, the same digest and the matching `*_PROVIDER` kind; for every kind except `DEACTIVATE` the Worker has no security hold and the pending binding is the Worker's account's `ACTIVE` binding on the same chain, at the pending version and address.
- **Apply** (an update that clears the pending action): the new `chain_version` is exactly the old plus one and equals the version in the event data; the event exists in the same stream and is later than the previous one; its `topic0` matches the pending kind, its `ref` topic equals `provider_ref`, its action id and digest equal the pending ones, its data is the 64-byte ABI head encoding of `uint64 version` and `bytes32 actionDigest`; the wallet topic equals `pending_wallet` and the row takes `pending_binding_id` and version, never an address match; `DEACTIVATE` keeps wallet and binding and turns the row inactive.

Everything else is refused (a second pending action while one is open, a clear without an event, an update with no pending action on either side, any change of an immutable column). The refusal is `integrity_constraint_violation` with the trigger name as the constraint, the `0020` convention, so the adapter can map it.

`fn_indexer_stream_verifications_guard` takes the same fence, requires the stream to be unquarantined and the written head, hash and generation to equal the checkpoint, forbids going backwards, and sets `verified_at` itself.

A value beyond signed `bigint` cannot be written, so it is refused, never truncated. Exact replay of a committed event is for the adapter to recognize and skip; the table refuses a second apply (BP-05).

## 4. Grant matrix

Column grants only; nobody holds `DELETE`, `TRUNCATE`, `REFERENCES` or `TRIGGER`; nothing is granted to `PUBLIC`; no function is executable by `PUBLIC`.

| Group | `provider_registrations` | `indexer_stream_verifications` |
|---|---|---|
| `gpm_api_rw` | `SELECT` all | `SELECT` all |
| `gpm_manager_rw` | `SELECT` all; `INSERT` identity and pending columns; `UPDATE` `version` and pending columns | `SELECT` all |
| `gpm_indexer_rw` | `SELECT` all; `UPDATE` finalized columns, `version`, pending columns | `SELECT` all; `INSERT` stream key and the three verified columns; `UPDATE` the three verified columns |
| relay, provision, purge | none | none |

Outside those tables: `gpm_manager_rw` gets `SELECT (user_id)` on `workers` (section 7, item 6).

No dummy `UPDATE` grant for the API: the shared stream fence is an advisory lock and needs no table privilege (BP-16 checks it under the real API login). The API cannot take a row lock on provider state, and the candidate does not rely on one.

## 5. Lock order and typed refusals

Position 4 is the registry stream fence: shared for quote, publish, release and admission; exclusive for the projection, quarantine and every Manager write (taken by the guard itself, so it cannot be forgotten). Indexer: fence, checkpoint, provider row, no Worker, Listing, intent or wallet lock. Manager: Worker fence (shared), stream fence, wallet lock. The quote path reads provider, checkpoint, evidence and bindings in statements after the fence and, for bindings and the deadline, after the wallet locks. No RPC, signing or nested unit of work under a lock.

`PROVIDER_STALE` for a stale, absent, quarantined, open-pending or unverifiable provider state; `DEPENDENCY_UNAVAILABLE` for an unreadable or malformed store or configuration. The reference read (`CURRENT_READ` in the test file; it is not a port, a DTO or a route) returns a row only when: the row is active at the quoted version, payee and provider reference for this Worker; no pending action is open; the binding is `ACTIVE`, the Worker's account's, on the chain, at the stored version and address; the checkpoint is unquarantined and at or above the row's block; the evidence matches the checkpoint's head, hash and generation; and its age is within the configured bound, by the database clock, with an absent bound refusing. The bound is `PENDING_PARAMS`; the tests pass test values only, and no production value is chosen.

## 6. Readiness pins and downgrade

A later revision pins by name, as `0020` and `0021` do: both tables; every constraint named in the SQL; the two guard functions with a fingerprint of their bodies and `SECURITY INVOKER`, `search_path = pg_catalog` and no `PUBLIC` execute; the two triggers, enabled, `BEFORE ROW`, with no other trigger on the tables; the exact grant matrix of section 4 read back from the catalog (a table-wide entry on either table is a finding); the `workers.user_id` grant; the configured freshness bound present before funded quotes are served. The funded quote path fails closed when any pin is missing, disabled or drifted.

Downgrade (`candidate_downgrade.sql`): lock both tables `ACCESS EXCLUSIVE`, refuse while either holds a row ("evidence, no override"), revoke the one extra grant, drop the tables and functions. The tables start empty.

## 7. New authority this candidate asks for (each needs an explicit G3 decision)

1. Manager `UPDATE` on `version` and the pending columns of `provider_registrations` (the accepted matrix gave the Manager `S, I`). Without it a registered provider could never be updated, deactivated or reactivated. The guard stops the Manager from clearing pending state or touching any finalized or identity column.
2. Indexer `UPDATE` on the pending columns (to clear them with the matching event) and, by the same column grant, the ability to attempt a prepare. A prepare by the Indexer is refused anyway: the guard reads `chain_actions` and `workers`, which the Indexer cannot read (BP-16 pins this).
3. `indexer_stream_verifications` as a new table (section 2), its grants, and the rule that the database sets `verified_at`. There is no clock-skew term to choose: the stored time and the check both use the database clock. The Indexer's claim that it verified the chain before writing is trusted at the role level; the database cannot tell a verified head from a heartbeat, it only refuses evidence that does not match the checkpoint. That distinction is Agent C's to keep in the adapter (section 8).
4. The shared stream fence is taken by the API login with `pg_advisory_xact_lock_shared`, which that login already uses for the Worker fence (`repositories/worker_fence.py`). Nothing new is granted; BP-16 confirms it for this key.
5. Cross-table agreement with `wallet_bindings` is a **guard** (prepare), not a foreign key, because `wallet_bindings` has no unique key that includes the chain. Decided here in the candidate, for TV1 to confirm.
6. `gpm_manager_rw` gets `SELECT (user_id)` on `workers`. Revision `0013` pins the Manager's `workers` reads to `id`, `security_hold` and `security_hold_version`, and the guard needs the Worker's account to compare it with the binding's account. Adding the grant means the rollout readiness read-back must learn it. The alternative is to drop that comparison from prepare and rely on the read path's account join, which weakens "no binding from caller input" to a later check. TV1 picks.

## 8. Open items by owner (nothing here is decided by this file)

For **TV3** (ABI, registrar, security):

- the ABI head encoding of the event data (`uint64` then `bytes32`, 64 bytes) and the indexed-topic positions, as the guard hard-codes them from `abi/signatures.json`;
- whether the digest in a `chain_actions` row (`expected_digest`) is exactly the `actionDigest` the contract will emit, as the guard assumes;
- the incident policy for a safe deactivation (the guard lets it through with a hold and a revoked wallet);
- **how a pending action ends when no event comes.** `chain_actions` already reaches a canonical `NOT_APPLICABLE` (`PROVIDER_VERSION_PASSED`) or `CONFLICT` state, but the Indexer cannot read it, so the candidate clears pending state only on the matching event; an action that resolves without one leaves the row open, which fails closed but never recovers. Needs a decided mechanism and who runs it.

For **TV1 / Agent C**:

- the typed provider change in `apply_finalized`, `start_stream` and the readback, and the **registry-stream initialization proof**. `indexer_initialization_changes` is escrow-only. **BP-07 is skipped with that named dependency; it is not passed.**
- the adapter must take the stream fence before it writes a checkpoint (`repositories/chain_index.py` `_lock` does today). The `0020` checkpoint guard takes the fence only on insert, not on update, so a quarantine update that skipped the adapter's lock would not wait for a quote. BP-15 pins the adapter order; it is not enforced by the database. Whether to add the fence to the checkpoint update guard is a `0020` change, not made here;
- that the Indexer writes evidence only after a real verification of the chain against the stored head, never on a heartbeat;
- the freshness bound (`PENDING_PARAMS`).

For **TV4**: that the typed preparation snapshot (separate registry and escrow keys, exact Listing and Worker, provider ref, version and payee, binding identity) is built from this store and then revalidated fenced at the store's own write. No store or snapshot code is in this packet.

For **TV5**: nothing beyond the names already used.

For the **G3 owner**: the choices in section 7 (items 1 to 6), the revision id after the accepted `0024`, and the readiness pins of section 6.

## 9. Test map

All tests are in `test_provider_registrations_candidate_postgres.py`. Status of every one: **written, not verified**.

| ID | What it checks | Note |
|---|---|---|
| BP-01 | upgrade empty; downgrade refuses each table's rows; clean removal incl. the extra grant | |
| BP-02 | exact matrix for groups and real API and Manager logins; no `DELETE`, `TRUNCATE`, `REFERENCES`, `TRIGGER`; no `PUBLIC` entry or function; the one outside grant | the Indexer login does not exist, so the group is used |
| BP-03 | every check refuses (guard disabled inside one rolled-back transaction) | |
| BP-04 | per-deployment uniqueness | |
| BP-05 | four events in order with exact +1; each wrong event refused and the row stays open; no apply without pending | |
| BP-06 | quarantined stream refuses prepare and apply; clearing refused; the read refuses | |
| BP-07 | initialization proof | **SKIPPED**: named dependency, section 8 |
| BP-08 | checkpoint, projection and pending clear commit together or not at all | |
| BP-09 | immutable columns for owner, Manager, Indexer; finalized columns only through an event | |
| BP-10 | the reference read: every refusal case, absent bound, escrow key, open pending, binding, evidence staleness | |
| BP-11 | freshness: renewal, database-clock expiry, forged head, quarantined stream, wrong generation | uses one short `pg_sleep` for the expiry; no sleep in any barrier |
| BP-12 | same-address rebind ABA; an old binding cannot be adopted | |
| BP-13 | pending success, no second action, no Manager clear, unrelated event, action must exist with same digest and kind | an RPC acknowledgement has no database effect by construction |
| BP-14 | pending fails the read closed; escrow readback unaffected | safe exits and incident, dispute and settlement guards belong to B-ADMIT, B-SETTLE and B-DIS and are not covered here |
| BP-15 | shared fence against apply, quarantine and Manager prepare in both orders; Manager, quote and rebind in all six start orders with a barrier | quarantine and the lock order of the adapter are enforced by the adapter, section 8 |
| BP-16 | real-role denials; API reads and takes the fence without a table `UPDATE` | |
| BP-17 | Worker hold and binding preconditions for register, update and reactivate; deactivate never blocked; nothing created from caller input | the hold is one-way (`0013`), so each scenario holds its own Worker |

## 10. What this packet does not do

It adds no migration, no revision id, no role or login, no port, adapter, store or consumer code, no readiness change, no workflow. It does not grant G3, approve source landing, activate funded quotes, deploy, or accept B-FIN. It does not decide any item in section 7 or 8.
