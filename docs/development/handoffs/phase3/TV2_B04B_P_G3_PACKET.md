# TV2 packet: B04B-P migration `0025_provider_registrations` (scoped G3 implementation)

**Delivery ID:** B04B-P. **Status: PROPOSED, written, not verified.** CI on the exact head is the only test run. Applying the revision to a deployment, accepting B-FIN and activating funded quotes are not authorized by this packet.

Authority: `DEC-P3-B04BP-PREPARATION-01` (Q1 to Q7), `DEC-P3-B04BP-CANDIDATE-02` (Q1 to Q6, R295-01..06) and `DEC-P3-B04BP-G3-03` (scoped G3 implementation) on [#295](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/295); TV3's handoff of 2026-12-16 for the frozen ABI inputs. Design: `TV2_B04B_P_PROVIDER_REGISTRATION.md` (#285, including the wallet-free deactivation rule) and `TV2_D_LIST_PERSISTENCE.md` section 5 (#277).

## 1. What is in the change

| Path | What |
|---|---|
| `backend/migrations/versions/0025_provider_registrations.py` | the revision: parent `0024_listing_versions`, single head; preflight, `lock_timeout`, exact grant read-back before and after, downgrade |
| `backend/src/gpu_marketplace/common/rollout_readiness.py` | `0025` added as an approved descendant; guard pins, column, constraint and index read-back |
| `backend/src/gpu_marketplace/repositories/provider_registrations.py` | typed Manager preparation store, Indexer projection adapter, the reference current read |
| `backend/migrations/versions/0008` to `0024` | `APPROVED_HEADS` names `0025` (the same change #289 made for `0024`) |
| tests | `test_provider_registrations_postgres.py` (BP-01..17, R295 regressions), `test_provider_registration_store_postgres.py`, `test_provider_registrations_handoff04_postgres.py` (clear and fence), `test_provider_action_vectors_postgres.py` (TV3 vectors), updated head pins and the forked-graph fixture |

No role, login, extension, `DELETE` grant or new service. Two tables, three functions, three triggers (one of them a forward fence trigger on the existing `indexer_checkpoints`), one partial unique index.

## 2. Objects

`provider_registrations`: identity (`id`, `worker_id`, stream, `provider_ref`; immutable), finalized projection (`chain_version`, `chain_active`, `wallet`, `wallet_binding_id/version`, event key; Indexer only, from a verified event), pending intent (seven columns; Manager sets, the matching event clears). Unique per stream on `provider_ref` and on `worker_id`; a partial unique index keeps one pending action per row and per stream. Composite foreign keys tie the event to `chain_events` and the pending action to `chain_actions`.

`indexer_stream_verifications`: one row per stream, the verified head number, hash and generation, and `verified_at` set by the database clock.

Every CHECK is wrapped in `coalesce(..., false)`, so an UNKNOWN result refuses (R295-01).

## 3. Guards (`SECURITY INVOKER`, `search_path = pg_catalog`)

None of the guards takes the registry stream fence. Each **requires that the writer already holds it** (read from `pg_locks`, the way `0015` proves the Worker lock) and then extends it to the transaction. A direct SQL writer that did not take the locks first is refused, not blocked, so no reverse edge Worker/stream/wallet vs row can form (R295-03). The Manager prepare also requires the Worker fence (shared) and, except for a deactivation, the account wallet lock (exclusive). Every refusal condition is `coalesce(..., true)`; the final `ELSE` refuses (R295-01).

- **Prepare** (insert, or update that sets pending on a row with none): kind legal for the stored state, `pending_expected_version = chain_version`, finalized columns untouched, a `chain_actions` row of this registry deployment with the same id, digest and `<kind>_PROVIDER`, `obligation_id` equal to the registration row id and `state = 'PENDING'`; for register, update and reactivate a clear Worker and the Worker's account's ACTIVE binding at the stated version and address. Deactivation needs neither (safe exit).
- **Apply** (update that clears pending): exact `+1` version, the event is the one stored under the new event key, strictly later than the previous one, topic0 and topic positions as in `abi/signatures.json`, the 64-byte data layout, action id and digest of the pending intent; wallet and binding come from the pending intent, never from an address; deactivation keeps the finalized wallet and binding. It also requires the stream's verification to equal the current checkpoint head, hash and generation and to be at or above the event (R295-04).
- **Clear (no event)**: an update that clears pending and changes no finalized column (null-safe row comparison) is accepted only when the pending kind is not register and the `chain_actions` row of this stream with the same action id, digest, `<kind>_PROVIDER` and `obligation_id` = the registration row has `state = 'NOT_APPLICABLE'` and `precondition_code = 'PROVIDER_VERSION_PASSED'`. It needs the stream fence like any provider write and refuses a quarantined stream. A clear that also moves a finalized column is not this branch and is judged by the apply branch (and refused). See section 16.
- **Evidence guard**: stream unquarantined, head, hash and generation equal to the checkpoint, never backwards, `verified_at` overwritten by the database clock.

## 4. ACL delta (cumulative over `0024`)

| Role group | `provider_registrations` | `indexer_stream_verifications` | other |
|---|---|---|---|
| `gpm_api_rw` | SELECT (all columns) | SELECT | none |
| `gpm_manager_rw` | SELECT; INSERT identity and pending; UPDATE `version` and pending | SELECT | `SELECT (user_id)` on `workers`; `SELECT (precondition_code)` on `chain_actions` |
| `gpm_indexer_rw` | SELECT; UPDATE finalized, `version`, pending | SELECT; INSERT stream and the three verified columns; UPDATE the three | none |

Nobody holds `DELETE`, `TRUNCATE`, `REFERENCES`, `TRIGGER`; nothing for `PUBLIC`; both functions revoked from `PUBLIC`. The API takes the shared stream fence with `pg_advisory_xact_lock_shared`, as it already does for the Worker fence: no row-lock or dummy `UPDATE` grant. The downgrade revokes exactly the two column grants it added (`workers.user_id`, `chain_actions.precondition_code`); predecessor privileges are untouched.

## 5. Lock order

Worker fence (shared) -> intent -> Listing -> registry stream fence -> account wallet locks -> escrow, Job. Manager: Worker, stream, wallet. Indexer: stream fence first and nothing else. Quote, publish, release and admission readers take the stream fence shared. No RPC, signing or nested unit of work under a lock. The adapter and the tests take the locks in exactly this order.

## 6. Readiness and migration

The probe accepts `0025` only by its exact id, in an unbroken chain, and adds its `RUNTIME_GRANTS` to the matrix. It pins the function bodies (SHA-256 derived from the migration files in a unit test: the two guards, the checkpoint fence function, and the body `0020` created for the checkpoint guard), attributes, `search_path`, no `PUBLIC` execute, trigger timing, events and enabled state with no bystander trigger, every column (type, nullability, default), every constraint (kind, columns, referenced table and columns, delete action, validated) and the partial index. Upgrade: preflight, single head, parent and graph checks, grant read-back before and after, `lock_timeout = 10s`, post-install readback. Downgrade: refuses while either table holds a row ("evidence, no override"), then removes the fence trigger and function, the guards, the tables and the two column grants.

## 7. R295 to test map

| Finding | Where it is proven (CI result: pending) |
|---|---|
| R295-01 NULL safety | `test_r295_01_*` (eight malformed shapes under the real Manager login, UNKNOWN CHECKs), BP-03 |
| R295-02 canonical action, atomic enqueue and pending | `test_r295_02_*`, adapter tests: one transaction, failed enqueue leaves nothing, digest mismatch refused |
| R295-03 lock graph | `test_r295_03_*` (no locks refused at once, each missing lock refused, direct Indexer and evidence writers), BP-15 (both orders, six-permutation barrier test) |
| R295-04 verified boundary | `test_r295_04_*` (projection needs the observation of the current checkpoint), BP-11 |
| R295-05 no-event reconciliation | `test_r295_05_*`: no role clears without the event; pending stays closed. Since HANDOFF-04: `test_provider_registrations_handoff04_postgres.py` (the guarded clear, section 16) |
| R295-06 readiness, migration | BP-01 (upgrade, downgrade preserving rows, re-upgrade, single head), `test_r295_06_*` (nine same-name drifts), unit fingerprint test, updated head pins |

## 8. Not implemented, and why (targeted deltas for TV1)

1. **Lawful no-event reconciliation (R295-05).** Now implemented (section 16).
2. **Direct checkpoint writers.** Now implemented (section 16).
3. **Exact CHECK text pins.** Done in a later revision: the four CHECKs are pinned to their PostgreSQL 16 `pg_get_constraintdef` text, taken from the CI output of the first run that applied the migration (`PROVIDER_CHECK_DEFINITIONS`); a same-name CHECK with another body is drift.
4. **Relay identity beyond what the Manager can read.** The Manager reads `chain_actions` columns `kind, expected_digest, obligation_id, state` and, for the clear only, `precondition_code`, so selector, calldata and `business_id = providerRef` are the relay builder's. `obligation_id = registration row id` is this packet's definition of the canonical correlation (TV3 asked for the vector). No further read was added.
5. **Orphan action.** An action inserted outside the store is not tied to a pending intent by the database; the relay's first-attempt authorization (its own dependency) must require the pending intent.

## 9. External dependencies and NOT_RUN (never PASS)

- BP-07 (registry-stream initialization proof): TV1/Agent C A-IDX port amendment. Skipped with that name.
- Authenticated `gpm_indexer_app` login proof: the login does not exist; the group role switch is not login evidence. The Indexer adapter test is NOT_RUN.
- Integrated BP-14 (safe exits, incident, dispute, settlement guards): B-ADMIT, B-SETTLE, B-DIS.
- TV3: ABI vectors for the four `NewAction` kinds against `0xca027f5d`, `0x43f716d4`, `0x609f33fb`, `0xbfaf3972` and the digest formula; the relay builder; the no-event closing. TV1/Agent C: typed registry observations, initialization, verified-only observation writes (the database cannot tell a verified head from a heartbeat). TV4: typed snapshot consumer. All are fixtures here; none is integrated evidence.
- Freshness bound: `PENDING_PARAMS`. The store refuses without an approved positive finite bound.

## 10. For TV3: the `NewAction` the adapter's `enqueue` must write, and the proposed no-event path

Inputs are TV3's frozen ones (C-ABI `CONTRACTS.md` sections 4 and 10, `abi/signatures.json`). Nothing here invents an ABI value. Numeric vectors (a concrete `calldata` and `expected_digest` per kind) are **not** supplied: this environment has no Keccak-256 and the position of `actionId` among the call arguments is not stated in TV3's comment. They are requested from TV3 as the fixed vectors the adapter test will then pin.

| Field | Value, all four kinds |
|---|---|
| `chain_id`, `deployment_id` | the registry stream's (`DeploymentKey`) |
| `target_contract` | the registry address of that stream |
| `kind` | `REGISTER_PROVIDER`, `UPDATE_PROVIDER`, `DEACTIVATE_PROVIDER`, `REACTIVATE_PROVIDER` |
| `action_id` | 32 random bytes minted by the Manager; not hashed |
| `business_id` | `providerRef` (32 bytes) |
| `obligation_id` | the `provider_registrations.id` of the row (the guard requires it) |
| `decision` | NULL |
| `state` | `PENDING` (default) |

| Kind | `selector` | Digest arguments, in order (`expected_digest = keccak256(abi.encode(keccak256("FOXISM:ACTION:V1"), deploymentId, registry, selector, ...arguments))`) | `pending_expected_version` |
|---|---|---|---|
| `REGISTER_PROVIDER` | `0xca027f5d` | `providerRef`, `wallet` | 0 |
| `UPDATE_PROVIDER` | `0x43f716d4` | `providerRef`, `wallet`, `expectedVersion` | current `chain_version` |
| `REACTIVATE_PROVIDER` | `0x609f33fb` | `providerRef`, `wallet`, `expectedVersion` | current `chain_version` |
| `DEACTIVATE_PROVIDER` | `0xbfaf3972` | `providerRef`, `expectedVersion` | current `chain_version` |

`calldata` is the selector followed by the ABI-encoded call arguments including `actionId` (position per TV3); `calldata[0:4] = selector` is already a CHECK of `chain_actions`. The `0025` guard compares `kind`, `expected_digest`, `obligation_id`, `state` and the stream; the Manager cannot read `selector`, `calldata` or `business_id`, so those three are checked by the builder's tests, not by the database.

**Clear on `NOT_APPLICABLE`.** Implemented in this revision; see section 16 for the exact rule and its tests.

## 11. Obligation identity: what the single store guarantees, and the gaps

Accepted direction (A-RELAY): `chain_actions.obligation_id` is the `provider_registrations.id` of the row the action acts on; no second store.

What `0025` already guarantees:

- `provider_registrations.id` is part of the immutable identity; the guard refuses any change to it, so the row id is stable for the life of the action.
- While an action is open, `uq_provider_registrations_pending_action` allows at most one registration row per `pending_action_id` and per stream, and the guard requires the action to match the row's stream, action id, digest and `<kind>_PROVIDER`, with `obligation_id` equal to the row id and `state = 'PENDING'`. Borrowing, replaying or re-pointing an action is refused (R295-02 tests).
- Prepare and the relay-action insert commit together, so a committed pending intent always has its action.

Gaps, stated rather than closed (no schema change is planned for them):

1. **No foreign key** from `chain_actions.obligation_id` to the row: `0022` types it as an opaque obligation identity shared with other kinds. An action inserted outside the store has no pending row. The relay's first-attempt gate must therefore require exactly one registration row with that id, the same stream, and `pending_action_id` and `pending_action_digest` equal to the action's. `0025` cannot enforce this from the registry side.
2. **After the pending intent clears**, the row no longer names the action; the action keeps `obligation_id = row id`, so it stays resolvable by row id, but nothing in `0025` proves the pair afterwards. Auditing a finished action relies on `chain_actions` plus the event key stored on the row.
3. **Selector, calldata and `business_id`** are not readable by the Manager and are not compared by the guard; the relay builder and TV3's vectors own them (pending the exact TV3 consumer vector confirmation).

## 12. Projection input and open HANDOFF-04 items

`PostgresProviderProjection.apply_finalized` takes a `FinalizedProviderEvent` keyed only by what a decoded log carries: kind, `provider_ref`, `action_id`, `action_digest`, version, block number, `tx_hash`, `log_index`. The adapter resolves the registration row inside its own transaction after the stream fence, requires the row's pending action id, digest and kind to equal the event's, and writes the pending intent's wallet and binding (deactivate keeps the finalized ones). No match returns `False` and changes nothing; a contradiction is refused by the `0025` guard. The Indexer gets no `chain_actions` access.

The two HANDOFF-04 items that were deferred from the first pushes are in this revision (section 16).

## 13. Replay after the commit boundary: `reconcile_pending`

The chain index store commits events, escrow projections and the checkpoint in one transaction; the provider projection commits separately. A crash between them leaves the event stored, the checkpoint advanced and the pending intent set, and the next bounded cycle resumes after the checkpoint, so the event is never emitted again. The intent then stays pending (fail closed): a liveness gap, not a safety gap.

`PostgresProviderProjection.reconcile_pending(stream)` closes it without a second store, a port change, a grant or a guard change. Under the exclusive stream fence it selects the pending rows of the stream whose `pending_action_id` and `pending_action_digest` equal an already stored `chain_events` row, in log order, and re-applies each with the same guarded `UPDATE` as `apply_finalized`. The kind is the row's `pending_kind`, the version is `pending_expected_version + 1`, and block, `tx_hash` and `log_index` come from the stored event, so no ABI decoding is repeated; the `0025` guard re-verifies topic0, reference, action id, digest, data layout, version, wallet and binding. A cleared row is not selected, so a second call is a no-op. A pending row with no matching stored event stays pending; an event stored under another stream is not matched. The guard still refuses until `indexer_stream_verifications` equals the checkpoint head, so the consumer calls `observe` for the current head first.

Tests (the adapter's SQL run as the Indexer group role; the authenticated login stays NOT_RUN): stored event with a pending intent refused before the observation, applied once after it, a second call is a no-op; all kinds in order with deactivation keeping the wallet; no stored event stays pending; an event under another stream is not used.

**Still open, TV1's design decision (BP-07 port amendment):** an atomic consumer path that runs the provider projection in the same transaction as the events and checkpoint. Not implemented here; `reconcile_pending` is the replay guarantee until then.

## 14. Relay send gate: `verify_provider_obligation`

`PostgresProviderPreparationStore.verify_provider_obligation(...)` is the typed read behind the Relay's send gate (HANDOFF-04). It runs as the Manager's existing database identity, under the shared stream fence, in one read, with no grant or schema change of its own (the single new grant of section 16 serves the clear, not this read). It never raises.

Inputs, all bound to the same single row: registration row id, deployment (`DeploymentKey`), `provider_ref`, expected Worker, pending kind, action id, expected digest and expected version. Candidates are the rows matching the id, or the stream with that provider reference or pending action id; the count must be exactly one.

| Result | When |
|---|---|
| `VerifiedProviderObligation` (row id, stream, provider reference, Worker, kind, action id, digest, expected version) | the one row is pending on exactly this action |
| `NotVerified(NOT_FOUND)` | no candidate row |
| `NotVerified(NOT_PENDING)` | the row matches the identity but its intent is cleared (terminal) |
| `NotVerified(CONTRADICTORY)` | more than one candidate, a row under another stream, or any field differing; malformed input |
| `NotVerified(UNAVAILABLE)` | a read failure, a lock timeout or any other error |

Only a verified result for that exact action makes a send eligible; every other result is zero sends.

The caller must pass `expected_version` as decoded from the action's calldata (the third argument word for update and reactivate, the second for deactivate, zero for register), never a value read back from the registration row; otherwise the calldata's version word would not be compared with the pending intent. A row and calldata that disagree return `CONTRADICTORY` and nothing is sent (the Manager-side test passes version 1 for a pending REGISTER at version 0).

**Wiring is not in this PR.** The proposed internal operation needs, from the composition owner: Relay service identity only (no other caller), an authenticated internal transport (the existing direction-specific service token, never the public API), a bounded timeout shorter than the send attempt so a timeout is `UNAVAILABLE`, and a read-only route that returns the result type above. No route, caller authentication or timeout exists in this change, so the gate stays closed until that proposal is accepted.

## 15. HANDOFF-04 status

Both required items are in this revision (section 16). Not done, still NOT_RUN: BP-07 (the single-transaction provider projection in `PostgresChainIndexStore.apply_finalized`, its own topic PR after this one lands, no second consumer and no migration); the authenticated `gpm_indexer_app` login proof; integrated BP-14; TV3's relay first-attempt authorization and builder; TV4's snapshot consumer; the freshness bound (`PENDING_PARAMS`). The unwired send and projection paths stay inert: no route, caller or scheduler uses `verify_provider_obligation`, `reconcile_pending` or the clear.

## 16. HANDOFF-04: the guarded no-event clear and the forward checkpoint writer fence

**Clear.** Only the relay's close of the registration's own action as `NOT_APPLICABLE` / `PROVIDER_VERSION_PASSED` ends a pending Update, Deactivate or Reactivate without its event (`0022` admits that code for those three kinds only, with a verified close block at or below an unquarantined checkpoint and no unresolved or mined attempt). The guard compares the action's stream, action id, digest, `<kind>_PROVIDER`, `obligation_id` = row id and the two close columns. A register is never cleared this way, and `CONFLICT`, a pending action, another action or another kind never clear. The Manager performs it with its existing pending-column UPDATE under the same lock order as a prepare (Worker shared, stream exclusive; no wallet lock is needed to clear). The only new privilege is `SELECT (precondition_code)` on `chain_actions` for `gpm_manager_rw`; the existing row policy shows it provider kinds only, and the Manager still holds no `UPDATE` on `chain_actions`, so it cannot mutate a finalized or action column.

*Accepted property: the clear branch checks evidence, not a role.* Whoever writes the UPDATE (Manager, Indexer, owner) gets the same answer for the same evidence. In practice a role must be able to read `chain_actions` to be evaluated: the Indexer holds no grant on it and therefore fails closed with a privilege error rather than clearing. The test `test_the_clear_branch_is_role_agnostic_and_the_evidence_decides` proves both: the owner role clears only with the matching closed action, and the Indexer role never clears.

**Fence.** `trg_indexer_checkpoints_fence` (`BEFORE UPDATE` on `indexer_checkpoints`, function `fn_indexer_checkpoints_fence`, created by `0025`; `0020` is not rewritten) refuses any checkpoint UPDATE, advance or quarantine, from any role or direct SQL, unless the writer holds the registry stream advisory fence **exclusively** (read from `pg_locks`, as the provider and evidence guards do). A shared fence is not enough. The store's `_lock` already takes that fence before every checkpoint write, so no production writer changes. `0020`'s own guard (monotonic head, final quarantine) still runs after it. Race orders, both proven with a barrier on `pg_stat_activity` rather than sleeps: the advance holds the fence and a concurrent quarantine waits and then applies (head advanced, stream quarantined, no provider write accepted afterwards); the quarantine holds the fence and a later advance, or a same-height write, is refused by `0020`'s frozen-history guards after it waits, never accepted.

**Readiness.** Judging `indexer_checkpoints` makes the existing trigger of `0020` a bystander unless it is known, so `PROVIDER_GUARDS` lists both: `trg_indexer_checkpoints_guard` (`BEFORE INSERT OR UPDATE`, function `fn_indexer_checkpoints_guard`) with the body fingerprint `0020` created, derived from the `0020` file in the unit test, and the new fence trigger (`BEFORE UPDATE`). Any further trigger on that table is `UNEXPECTED_TRIGGER`.

**Fingerprints** (SHA-256 of `pg_proc.prosrc`): `fn_provider_registrations_guard` changed (the clear branch); `fn_indexer_checkpoints_fence` is new; `fn_indexer_stream_verifications_guard` and the `0020` checkpoint guard are unchanged. The CHECK-text pins are unchanged and still compared whitespace-collapsed.

**Tests that now take the fence.** Every direct test write to `indexer_checkpoints` in `test_provider_registrations_postgres.py` takes the stream fence first, as the store does; the tests of `0020` and `0022` run at their own revisions, where the trigger does not exist.

**Not covered.** TV3's vector tests (`test_provider_action_vectors_postgres.py`) prove the intent, the stored action row and the apply for the four fixed vectors; the database cannot say that a selector belongs to its kind, that `actionId` is the last call argument, or which expected version the calldata carries. Those stay the relay builder's and validator's checks, with the version compared through the calldata-decoded word (section 14).
