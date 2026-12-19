# D-CATALOG readiness projection: set-based statement, failure isolation and freshness numerics (PROPOSED)

Agent-assisted TV3 note, not a human review.

**Status: PROPOSED. Not production. PENDING_PARAMS for every number. No D-CATALOG acceptance.**
Delivery: D-CATALOG readiness (TV3, supports C-ESCROW / DEC-P3-CATALOG-READINESS-01). Branch `wip/tv3-w24-readiness`, base `ed92cb4b` (the TV3 final aggregate). Owners: TV3 owns the semantics and the freshness proposal; TV2 owns the real SQL, the ACL and the Listing unit of work; TV4 owns the DTO and UI; TV5 owns the runtime configuration of the Indexer; TV1 decides.

Inputs: `DEC-P3-CATALOG-READINESS-01` (comment 7866576505), `DEC-P3-DCATALOG-FRESHNESS-01` (comment 7868708595), my notes `catalog_freshness_proposal` and `catalog_provider_source`, TV2's Listing reader at `origin/feat/tv2-phase3-final:backend/src/gpu_marketplace/repositories/listings.py` (read only, 540 lines), and the code at this base. Paths are under `backend/` unless they start with `docs/`. Line numbers can drift.

This document changes no accepted contract, adds no grant, no migration, no table, no service and no activation. It does not choose between the two failure-isolation designs (section 2) and proposes no numeric parameter (section 3). The proof is `backend/tests/test_catalog_readiness_projection_postgres.py`; it runs on a disposable PostgreSQL 16 cluster only and is NOT_RUN elsewhere with the shared reason.

## 1. The readiness statement

### 1.1 Shape

One statement per page of Listings, keyed by the page's Worker ids (at most 101, the Listing page cap). It is a read: no `FOR UPDATE/SHARE`, no advisory lock, no call of `read_current`, no call of the owner-only `fn_registry_freshness_bound()`, one clock read. Per Worker it returns `state` (READY / NOT_READY / UNKNOWN), an internal `basis` (for tests and logs only; the DTO must not forward it, because a hold must not be exposed) and `evaluated_at` (the one database clock instant of the statement).

Inputs (all bound parameters):

| Parameter | Source | Missing or invalid |
|---|---|---|
| `chain_id`, `contract`, `deployment_id` | the registry identity pinned by the validated deployment manifest, never inferred and never taken from a Worker's other streams | NULL or no checkpoint row: every Worker is UNKNOWN, none is NOT_READY by absence |
| `bound_seconds` | the single configuration source of section 1.4 | NULL, 0, negative, NaN, infinity: every Worker is UNKNOWN (no READY, no authoritative absence) |
| `worker_ids` | the Worker ids of the page the baseline statement just returned | more than 101 ids: no rows, so the caller maps every Worker to UNKNOWN |

The statement (tested byte for byte: `test_document_embeds_the_tested_statement`):

<!-- READINESS_SQL:BEGIN -->
```sql
WITH clock AS (
    SELECT clock_timestamp() AS now_ts
), cfg AS (
    SELECT CAST(:chain_id AS bigint) AS chain_id, CAST(:contract AS bytea) AS contract,
           CAST(:deployment_id AS bytea) AS deployment_id,
           CASE WHEN CAST(:bound_seconds AS double precision) > 0
                 AND CAST(:bound_seconds AS double precision) < 'Infinity'::double precision
                THEN CAST(CAST(:bound_seconds AS double precision) AS numeric) END AS bound_seconds
), stream AS (
    SELECT cfg.chain_id, cfg.contract, cfg.deployment_id, cfg.bound_seconds, clock.now_ts,
           c.chain_id IS NOT NULL AS has_checkpoint,
           c.quarantine_reason IS NOT NULL AS quarantined,
           c.block_number AS checkpoint_block,
           COALESCE(v.chain_id IS NOT NULL
                    AND v.verified_block_number = c.block_number
                    AND v.verified_block_hash = c.block_hash
                    AND v.verified_generation = c.generation, false) AS evidence_matches,
           v.verified_at
    FROM cfg CROSS JOIN clock
    LEFT JOIN public.indexer_checkpoints AS c
        ON c.chain_id = cfg.chain_id AND c.contract = cfg.contract AND c.deployment_id = cfg.deployment_id
    LEFT JOIN public.indexer_stream_verifications AS v
        ON v.chain_id = c.chain_id AND v.contract = c.contract AND v.deployment_id = c.deployment_id
), authority AS (
    SELECT s.*, s.has_checkpoint AND NOT s.quarantined AS readable,
           COALESCE(s.has_checkpoint AND NOT s.quarantined AND s.bound_seconds IS NOT NULL
                    AND s.evidence_matches AND s.verified_at <= s.now_ts
                    AND EXTRACT(EPOCH FROM (s.now_ts - s.verified_at)) < s.bound_seconds, false) AS fresh
    FROM stream AS s
), basis AS (
    SELECT w.id AS worker_id, a.now_ts AS evaluated_at,
           CASE
               WHEN w.security_hold THEN 'HELD'
               WHEN p.id IS NULL AND a.fresh THEN 'ABSENT_AUTHORITATIVE'
               WHEN p.id IS NULL THEN 'ABSENT_UNVERIFIED'
               WHEN NOT a.readable THEN 'EVIDENCE_UNREADABLE'
               WHEN p.chain_version = 0 THEN 'NOT_FINALIZED'
               WHEN NOT p.chain_active THEN 'FINALIZED_INACTIVE'
               WHEN p.pending_action_id IS NOT NULL THEN 'PENDING'
               WHEN a.fresh AND a.checkpoint_block >= p.block_number THEN 'FRESH_ACTIVE'
               ELSE 'EVIDENCE_NOT_FRESH'
           END AS basis
    FROM public.workers AS w CROSS JOIN authority AS a
    LEFT JOIN public.provider_registrations AS p
        ON p.worker_id = w.id AND p.chain_id = a.chain_id AND p.contract = a.contract
       AND p.deployment_id = a.deployment_id
    WHERE w.id = ANY (CAST(:worker_ids AS uuid[])) AND cardinality(CAST(:worker_ids AS uuid[])) <= 101
)
SELECT worker_id, evaluated_at, basis,
       CASE basis
           WHEN 'FRESH_ACTIVE' THEN 'READY'
           WHEN 'HELD' THEN 'NOT_READY'
           WHEN 'ABSENT_AUTHORITATIVE' THEN 'NOT_READY'
           WHEN 'FINALIZED_INACTIVE' THEN 'NOT_READY'
           ELSE 'UNKNOWN'
       END AS state
FROM basis
```
<!-- READINESS_SQL:END -->

How it stays set-based and bounded: `workers` is read by primary key (`ANY` over at most 101 ids); `provider_registrations` is probed once per Worker through `uq_provider_registrations_worker (chain_id, contract, deployment_id, worker_id)`, which makes the join at most one row per Worker (no fan-out); the stream is one row of `indexer_checkpoints` and one of `indexer_stream_verifications` (both primary keyed), evaluated once in `stream` / `authority` and shared by every row. The plan was not measured (EXPLAIN and timing are NOT_RUN); the bound of 101 Workers is the only size claim.

### 1.2 Canonical predicate and state mapping

Canonical freshness predicate, identical in direction and strictness to `CURRENT_READ` (`repositories/provider_registrations.py`, `verified_at <= clock_timestamp()` and `verified_at > clock_timestamp() - bound`) and to `fn_registry_freshness_bound` use in `common/admission_capability.py`:

`fresh = verified_at <= now AND (now - verified_at) < bound`

with `now` the database `clock_timestamp()` read once per statement, `verified_at` the value written by the database (the trigger of `0025` sets it; the caller cannot), and the age taken as `EXTRACT(EPOCH FROM interval)` (numeric, so an oversized finite bound cannot raise as `make_interval` can). At exactly the bound, in the future, with a missing or invalid bound, with a different head, hash or generation than the checkpoint, with a quarantined stream, or with a missing checkpoint or evidence row, the answer is not fresh. No heartbeat renews evidence.

Mapping, evaluated top to bottom (the first matching row wins). `authoritative` means: pinned identity found, checkpoint present, no quarantine, valid bound, evidence head/hash/generation equal to the checkpoint, and fresh.

| # | Condition (basis) | State | Reason |
|---|---|---|---|
| 1 | `workers.security_hold` (HELD) | NOT_READY | held Worker is never READY; it needs no chain evidence, only the same-statement hold read; hold details are never exposed |
| 2 | no registration row in the pinned stream and authoritative (ABSENT_AUTHORITATIVE) | NOT_READY | authoritative fresh non-quarantined absence |
| 3 | no registration row, not authoritative (ABSENT_UNVERIFIED) | UNKNOWN | unknown evidence does not establish absence |
| 4 | row exists but checkpoint missing or stream quarantined (EVIDENCE_UNREADABLE) | UNKNOWN | quarantine active or stream unknown |
| 5 | `chain_version = 0` (NOT_FINALIZED) | UNKNOWN | pending or unfinalized never READY |
| 6 | finalized and not `chain_active` (FINALIZED_INACTIVE) | NOT_READY | finalized inactive |
| 7 | open `pending_action_id` (PENDING) | UNKNOWN | an in-flight change is not a settled fact |
| 8 | fresh, and the registration block is not past the verified checkpoint (FRESH_ACTIVE) | READY | the only READY |
| 9 | otherwise (EVIDENCE_NOT_FRESH): stale, future, drift, backlog, bad bound, registration newer than the evidence | UNKNOWN | never READY |

Quarantine that cannot be read at all is not decided inside the statement: a missing column privilege raises (SQLSTATE 42501), the whole statement fails, and section 2 turns that into UNKNOWN for the page. Same for a pre-0025 schema (undefined table) and for a lock or statement timeout.

Points for TV1 (the statement implements the literal reading, switchable by editing one `WHEN`):

- Row 6 (finalized inactive) requires a readable, non-quarantined stream but not fresh evidence, following the wording "finalized inactive may yield NOT_READY" without the "fresh" qualifier that absence carries. If TV1 wants freshness for it too, move row 6 below a `fresh` test.
- Row 7 puts a finalized inactive Worker with a pending reactivation at NOT_READY (row 6 before row 7), and an active Worker with a pending change at UNKNOWN.
- READY here is weaker than `read_current`: it does not check the payee, the wallet binding state or the quoted version, because the API's read of `wallet_bindings` is NOT_CONFIRMED and a display badge does not need it. READY remains an observed display snapshot, never a reservation, quote, admission or commit-success guarantee; a later transaction can still fail PROVIDER_STALE, LISTING_CHANGED or LISTING_UNAVAILABLE.
- No row is invented for READY from Listing status, capacity, price or reputation.

### 1.3 Tables, columns, role and the grant that proves it

The statement reads exactly these columns. The role is the API runtime group `gpm_api_rw` (login `gpm_api_app`, `common/db_roles.py`); the Manager group `gpm_manager_rw` can read the same chain columns, but the catalog runs in the API. "Proof" is the migration text on `origin/main` (`6f16290d`; the migration files, `chain_index/`, `a_rpc_readonly.py`, `composition.py` and `phase3_cycle_runtime.py` are identical in this branch). No new grant is needed.

| Table | Columns read | Used for | Role today | Proof (migration, grant) |
|---|---|---|---|---|
| `public.workers` | `id`, `security_hold` | page key, hold | `gpm_api_rw`, table-level `SELECT` (every column, including columns added later) | `0007_phase2b_r2_grants.py` `PHASE1_API_GRANTS` (`ALL = None`, table level), kept by `0013_worker_security_hold.py` (column added, API grant unchanged) |
| `public.provider_registrations` | `id`, `worker_id`, `chain_id`, `contract`, `deployment_id`, `chain_version`, `chain_active`, `pending_action_id`, `block_number` | registration state of the pinned stream | `gpm_api_rw` `SELECT` of `PROVIDER_COLUMNS` | `0025_provider_registrations.py` `RUNTIME_GRANTS` (`_grant(API_GROUP, "SELECT", "provider_registrations", PROVIDER_COLUMNS)`) |
| `public.indexer_checkpoints` | `chain_id`, `contract`, `deployment_id`, `block_number`, `block_hash`, `generation`, `quarantine_reason` | head, generation, quarantine | `gpm_api_rw` and `gpm_manager_rw` `SELECT` of those columns | `0020_chain_index_schema.py` `RUNTIME_GRANTS` (granted at upgrade by `grant()`, which iterates `INDEXER_GRANTS + RUNTIME_GRANTS`). This resolves the "not confirmed" of my earlier draft: the API does hold `quarantine_reason`. |
| `public.indexer_stream_verifications` | `chain_id`, `contract`, `deployment_id`, `verified_block_number`, `verified_block_hash`, `verified_generation`, `verified_at` | freshness evidence | `gpm_api_rw` `SELECT` of `EVIDENCE_COLUMNS` | `0025_provider_registrations.py` `RUNTIME_GRANTS` (`_grant(API_GROUP, "SELECT", "indexer_stream_verifications", EVIDENCE_COLUMNS)`) |

Proof in the test: `test_statement_reads_only_columns_the_api_group_is_granted_by_the_migration_files` reads those migration modules at test time and checks that every column in the table above is covered; `test_the_api_group_can_run_the_statement_with_only_the_migration_grants` applies exactly those grants to the test schema and runs the statement as `gpm_api_rw`, and shows an `UPDATE` of the evidence and a `DELETE` of registrations are refused.

NOT_CONFIRMED (cannot be proven from main, or not at all):

- That a deployed database actually carries these grants for the login (the rollout readiness probe of the real environment is the evidence; the disposable proof applies the declared grants to a test schema, it is not the real schema).
- TV2's Listing reader with the funded projection (`_select()`, `PostgresListingUnitOfWork`) is on `origin/feat/tv2-phase3-final`, not on main. The baseline statement in the test is a stand-in. The Listing UoW is READ COMMITTED per its docstring.
- A port that hands the API the manifest-pinned `DeploymentKey` for the catalog: `api/app.py` receives a `ValidatedDeploymentContext`, but I did not confirm that it exposes the GPURegistry stream key; until it does, the identity is missing and every Worker is UNKNOWN.
- `wallet_bindings`, `chain_actions`: not read and not claimed (the API row policy of `0022` shows no provider-kind actions).
- No index or plan measurement.

### 1.4 The single configuration source of the bound

The same number, in the same unit and with the same strict comparator, must feed the three consumers: the catalog (this statement, `bound_seconds`), the quote store (`registry_freshness_bound: timedelta`, `repositories/escrow_intents.py`) and admission (`fn_registry_freshness_bound() RETURNS interval`, owner-only, body ships `NULL`). Proposal for TV1/TV2 to decide: one validated runtime-configuration key (name proposed, not existing: `registry_stream_evidence_max_age_seconds`), a finite float of seconds greater than zero, read once at composition and passed to all three; a readiness check fails closed if the API value, the quote value and the database function body differ (units converted to seconds, strict `<`). Until it exists and is approved the catalog passes NULL and every Worker is UNKNOWN (the interim state TV1 set). The Python guard in front of the statement must reject `None`, `bool`, non-numeric, non-finite and `<= 0` before binding, as `read_current` does; the statement also refuses NULL, 0, negative, NaN and infinity by itself (`test_missing_or_invalid_bound_is_never_ready_and_never_authoritative_absence`). A ceiling for oversized values is a configuration-validation matter and is not invented here.

## 2. Failure isolation

The requirement (TV1): a SQL error inside the same statement aborts the statement and the transaction, so the Listing page must not rely on the readiness read sharing the baseline statement. An ancillary-only fault gives baseline Listing 200 and UNKNOWN; a true baseline fault gives 503; no N+1; no false READY.

Control, proved: `test_control_without_a_savepoint_the_same_fault_poisons_the_transaction` shows the failed readiness statement leaves SQLSTATE 25P02 for every later statement of the same transaction, including the already-read baseline.

Fault classes used (committed DDL or privilege changes on the disposable cluster, restored afterwards): a revoked column privilege on `quarantine_reason` (42501), a missing table (pre-0025 schema; 42P01), a missing column (42703), and a lock wait on `indexer_stream_verifications` ended by `lock_timeout` (55P03). A true baseline fault is a missing `gpu_listings`.

### 2.1 Design A: SAVEPOINT in the same read transaction

Baseline statement, then `SAVEPOINT`, the readiness statement, `RELEASE`. On error `ROLLBACK TO SAVEPOINT` and the page is returned with every Worker UNKNOWN. Demonstration: `page_with_savepoint`.

### 2.2 Design B: a second statement on its own connection after the baseline transaction ended

The baseline transaction is read and closed (its connection returned); the readiness statement then runs on a second connection and transaction. An error there cannot touch the baseline. Demonstration: `page_with_second_session`.

### 2.3 Comparison

| Aspect | A: SAVEPOINT | B: second session |
|---|---|---|
| Statements per page | 4 (baseline, SAVEPOINT, readiness, RELEASE); readiness is one statement for N Workers (`test_savepoint_design_healthy_page_is_one_baseline_plus_one_readiness_statement`) | 2 (baseline, readiness), plus a second transaction |
| Ancillary SQL fault (privilege, missing table or column, timeout) | page returned, UNKNOWN, same connection still usable (`test_savepoint_design_ancillary_fault_*`, `..._lock_wait_*`) | page returned, UNKNOWN (`test_second_session_design_ancillary_fault_*`) |
| Connection-level fault (the backend dies) in the readiness phase | kills the shared connection; the baseline rows are already in memory, but the UoW must treat any later commit/close error as ancillary, which is a change of its failure semantics (TV2) | cannot affect the baseline connection, already closed |
| True baseline fault | `BaselineFailure`, readiness never issued: 503 (`test_savepoint_design_true_baseline_fault_*`) | same (`test_second_session_design_healthy_page_and_true_baseline_fault`) |
| Snapshot | READ COMMITTED (the Listing UoW today): readiness has its own, later snapshot. With REPEATABLE READ both share one snapshot (`test_savepoint_design_snapshot_semantics_*`) | always a separate, later snapshot |
| Connections | one | two per page, in sequence; the first is released before the second is requested, so a pool of one still works (`test_second_session_design_needs_two_connections_*`); nesting them would risk hold-and-wait |
| Lock or timeout wait of the ancillary statement | holds the baseline transaction open until `lock_timeout` / `statement_timeout`; a local timeout must be set for the ancillary statement | holds only the second connection |
| Changes to the Listing UoW | a nested-transaction helper and an "ancillary" error class | a second UoW (or a plain read-only session) after the first closes |
| Locks taken | none beyond `AccessShareLock` (`test_the_statement_takes_no_advisory_row_or_stream_lock`, `test_readiness_is_not_blocked_by_a_stream_advisory_lock_or_row_locks`) | same |

Timeout values for the ancillary statement are PENDING_PARAMS; none is proposed.

### 2.4 Proof obligations and where they are shown

| Obligation | Evidence |
|---|---|
| Ancillary-only fault gives baseline 200 and UNKNOWN, never READY | A and B fault tests: every state UNKNOWN, `len(listings)` unchanged |
| True baseline fault gives 503 | `BaselineFailure` in both; no readiness statement issued in A |
| No N+1 | one readiness statement for a page of 101 Workers (`test_one_statement_for_a_page_of_n_and_the_page_cap`); the statement count in A is fixed, not a function of N |
| No inconsistent false READY | the only READY basis is `FRESH_ACTIVE`; a missing row, an error or an over-large page maps to UNKNOWN (`test_helpers_never_promote_a_missing_row_to_ready`). The readiness statement reads the hold, the registration and the evidence itself, so the only possible cross-statement difference is that it is newer than the baseline; a hold committed in between gives NOT_READY, never a stale READY (A under READ COMMITTED, and `test_ready_is_a_display_snapshot_and_a_later_statement_can_disagree`). The baseline carries no field READY depends on (the DTO must not tie READY to Listing status). Every row of one page carries the same `evaluated_at`, which is the explicit marker of when the badge was observed |
| No lock | `pg_locks` shows only `AccessShareLock` on relations; a held advisory stream lock and row locks do not block it |
| Concurrency | `test_concurrent_pages_do_not_block_each_other_or_a_stream_writer` |

### 2.5 What needs a decision

- Neither design needs a new grant or a different ACL.
- Design A under READ COMMITTED and design B need no change of snapshot contract: the readiness statement is newer than the baseline and carries `evaluated_at`. If TV1 wants both on one snapshot, that is a materially different contract (REPEATABLE READ for the Listing UoW, or an exported snapshot kept open across two connections) and needs a narrow TV1 decision before any change. This note does not request or assume it.
- Which design is implemented, and where the ancillary timeout is set, are TV2/TV4 choices to be confirmed with TV1.

## 3. Freshness numerics (symbolic; no numbers)

### 3.1 Operations per Indexer cycle, from the code

Every term is traced to a configuration key. "Cycle" is one `BoundedEscrowIndexer.run_once` (`chain_index/indexer.py:213`); the runner is `create_postgres_escrow_indexer_runner` (`manager/composition.py:809`).

Per-operation bounds:

- `T_rpc`: each RPC is wrapped by `asyncio.timeout(RpcPolicy.operation_timeout_seconds)` around all attempts, retry sleeps and the in-flight semaphore wait (`common/a_rpc_readonly.py:191`). So one RPC call is bounded by `RpcPolicy.operation_timeout_seconds`, and `max_attempts` and `retry_delay_seconds` are inside it, not additive. (This corrects my earlier proposal, which multiplied by `max_attempts`.)
- `D_db`: each store call is one Phase 3 DB operation submitted through the INDEXER lane (`composition.py` `_run_one`, `submit_phase3_db`) with `resource_vector` `(1,1,1)`. Its worst case is the admission wait plus `profile.database['lock_timeout_ms']` plus `profile.database['statement_timeout_ms']` plus commit (`manager/__main__.py:199-200`). The admission wait has no bound I could find: NOT_CONFIRMED (TV5/TV2). `observe` also waits for the exclusive stream advisory lock, which a Manager `read_current` holds shared.

Counts (steady state, checkpoint exists, provider projection configured):

| Path | RPC calls | DB operations |
|---|---|---|
| prefix of every cycle | `eth_chainId` (1), `latest` block (1), checkpoint block (1) = 3 (`indexer.py:214,216,286`) | `read_checkpoint` (1) (`:222`) |
| caught up (`finalized_height <= checkpoint.block_number`) | none more | `observe` (1), `reconcile_pending` (1) (`_recover_provider_projection`, `:424`) |
| per applied batch (up to `B = IndexerConfig.max_batches_per_cycle`) with span `S = max_block_span` and `L = max_logs_per_range` | `get_logs` at most `2S - 1` (range halving down to single blocks while a range returns more than `L` logs), block reads `S`, boundary recheck 1, post-apply head recheck at most 1: at most `3S + 1` | `apply_finalized` at most 2 (one resubmit after a proven rollback), `read_batch` at most 1, `read_checkpoint` 1: at most 4 |
| end of a cycle that consumed the whole finalized prefix | none more | `observe` (1), `reconcile_pending` (1) |

So, per attempt: `RPC_max = 3 + B(3S + 1)` and `DB_max = 1 + 4B + 2`; the caught-up attempt is `3` RPC and `3` DB operations. A fault path (quarantine) ends the attempt with at most 3 more DB operations. The first cycle of a new stream (no checkpoint) is a separate one-time path and is not part of steady freshness.

Time to the next evidence write, steady, caught up:

`T_to_observe = 3*T_rpc + 2*D_db` (RPC prefix, `read_checkpoint`, `observe`). After `observe` commits the cycle still spends `D_db` on `reconcile_pending`, then `W_c`.

Retry and wait terms (composition arguments, no value anywhere in the repo): `A = max_attempts_per_cycle`, `W_r = wait_before_retry`, `W_c = wait_after_cycle` (`composition.py:809` signature; `manager/phase3_cycle_runtime.py` retries on `TransientManagerDependencyError` up to `A`, sleeps `W_r` between attempts, then `W_c`). `context.heartbeat()` after a cycle does not write evidence.

A failed attempt costs at most `T_fail = 3*T_rpc + 3*D_db` in steady state (`RPC_max`/`DB_max` for a backlog attempt).

Gap between two consecutive evidence commits, healthy:

`G_1 = D_db + W_c + T_to_observe`

Gap if the next cycle needs `f` failed attempts first (`0 <= f <= A - 1`): `G_1 + f*(T_fail + W_r)`.

A missed cycle (all `A` attempts fail, the runner breaks, waits `W_c`, starts a new cycle): adds `M = A*T_fail + (A - 1)*W_r + W_c`.

There is no enforced end-to-end cycle deadline in the code: `cycle()` in `composition.py:886` is not wrapped in a timeout, so the totals above are sums of per-operation bounds, not a verified deadline, and Python scheduling delay is unbounded by code. A verified bound needs an enforced per-attempt deadline in the composition (owner TV5 / A-RUN), with cancellation-safety review (cancellation between a DB commit and its acknowledgement is the `CommitOutcomeUnknown` path). Not proposed as a number.

### 3.2 The bound as a formula

For the catalog to ever show READY the evidence age seen by the reader must stay below the bound in healthy operation:

`bound_seconds > G_1 + C_db`, and to tolerate `m` consecutive missed cycles, `bound_seconds >= G_1 + m*M + C_db`

`C_db` is the commit and read latency between the database clock stamp of `verified_at` (taken when the row is written, before commit) and the reader's `now`. `m` plays the role of the earlier `k - 1`. A missed-cycle margin is a calibration candidate for TV1, not permission to extend evidence age indefinitely; the larger the bound, the longer a stalled Indexer still shows READY, which is the harm the bound limits.

Backlog: `observe` is skipped while the finalized prefix is not consumed (`indexer.py:379-385`), so evidence ages although the Indexer runs. The cycles needed are `ceil(Lag / (S*B))`, with `Lag` the blocks between the checkpoint and `finalized_height`. It catches up only if `S*B` exceeds the blocks the chain produces during one full cycle period `G_1`; the block time is a chain property, not a configuration key here (NOT_CONFIRMED).

No finality term: finality depth and block propagation are separate from verification age and must not reuse the SETTLE block-time bound (`fn_settle_checkpoint_max_age_seconds`). A real deactivation reaches `chain_active = false` only after `IndexerConfig.finality_depth` blocks and one more cycle, about `finality_depth * block_time + G_1` (the badge is display only).

Configuration keys to supply (none has a value in the repo): `RpcPolicy.operation_timeout_seconds` (A-RPC), `IndexerConfig.finality_depth`, `max_block_span`, `max_logs_per_range`, `max_batches_per_cycle` (A-IDX), `max_attempts_per_cycle`, `wait_before_retry`, `wait_after_cycle`, `resource_vector` (A-RUN composition), `database.lock_timeout_ms`, `database.statement_timeout_ms` (Manager profile), and the policy values `m` and `C_db` (TV1/TV2). TV1 approves the bound; no production default or threshold changes now.

### 3.3 Measurement plan (all NOT_RUN)

Nothing was measured: no cadence, no verification age, no RPC or `observe` latency exists in the repo, and I ran no Indexer. TV1 asked for these measurements under representative conditions.

| Quantity | How | Conditions | Report | Who runs |
|---|---|---|---|---|
| Cadence: time between consecutive evidence commits | sample `indexer_stream_verifications.verified_at` read-only at a fixed interval on a staging database (the column keeps only the last value, so history needs sampling); a structured log line on `observe` commit would give exact values and is a TV5/TV2 request, not made here | idle chain; steady event load; Anvil and the target chain | p50, p95, p99, max of the gap, with the sampling interval stated (the sampler adds up to one interval of error) | TV5 runs on the staging stack; TV3 analyses |
| Verification age at the reader | age = `clock_timestamp() - verified_at`, sampled from the readiness statement's own clock | same | p95, p99, max | TV5 samples; TV3 analyses |
| Missed and backlogged cycles | count of attempts ending in `TransientManagerDependencyError` (`context.report_transient`) and of cycles whose `CycleResult.finalized_backlog_from` is not None | RPC latency and timeout injection; DB lock contention with `read_current` shared stream locks; Manager restart; chain burst above `S*B` | count and duration per cause | TV5 injects; TV2 confirms DB-side causes |
| Per-operation terms | `T_rpc` and `D_db` percentiles from the same runs | each condition above | p99, max per operation | TV5 |

Acceptance rule proposed: evaluate section 3.2 with the measured p99 and max of each term, state `m`, `C_db` and the margin, and submit the exact value, units, source, rationale and failure behavior to TV1. Until approval, freshness is PENDING_PARAMS and unverified readiness is UNKNOWN. The `60.0` seconds used in the tests is a test input only.

## 4. Test matrix (TV1's list)

Module `backend/tests/test_catalog_readiness_projection_postgres.py`. Result of the run is in the delivery report; without the disposable cluster the DB tests are NOT_RUN with the shared reason, and the four DB-free tests (static grant coverage, no-lock and one-clock text check, document embeds the statement, helpers never promote a missing row) run everywhere.

| TV1 item | Test |
|---|---|
| below / at / above the bound, future clock | `test_boundary_below_at_above_and_future_on_a_frozen_clock` (explicit test-only numeric inputs, frozen instant by replacing the single clock read) and `test_the_unfrozen_statement_uses_the_database_clock_for_age` |
| invalid or missing config | `test_missing_or_invalid_bound_*`, `test_oversized_but_finite_bound_*`, `test_non_numeric_bound_*`, `test_missing_stream_or_identity_*` |
| stale, stalled, backlog | `test_stalled_indexer_and_backlog_age_out_and_only_a_new_observation_renews` |
| checkpoint, hash, generation drift | `test_checkpoint_hash_or_generation_drift_*`, `test_registration_finalized_after_the_verified_checkpoint_*` |
| quarantine active or unreadable | `test_finalized_inactive_*`, `test_authoritative_absence_*` (active); `test_unreadable_quarantine_column_*` and the isolation fault tests (unreadable) |
| held, inactive, authoritative absence, pending | `test_held_worker_*`, `test_finalized_inactive_*`, `test_authoritative_absence_*`, `test_pending_unfinalized_*` |
| ancillary failure vs baseline 503 | the A and B fault tests and the two baseline-fault tests |
| statement count and locking | `test_one_statement_for_a_page_of_n_*`, `test_the_statement_takes_no_advisory_*`, `test_readiness_is_not_blocked_*`, `test_concurrent_pages_*` |
| UI-to-commit staleness | `test_ready_is_a_display_snapshot_*` shows the database side (a later statement disagrees, with a later `evaluated_at`); the DTO and UI side (the wording that READY is not a commit promise) is TV4: NOT_RUN here |
| ACL | `test_statement_reads_only_columns_*`, `test_the_api_group_can_run_*` |

Not covered: the real Listing `_select()` and its HTTP route (TV2/TV4), a real Indexer cycle, any measurement, the real deployed ACL, plan or timing of the statement.

## 5. Open items

For TV1: approve or change rows 6 and 7 of the mapping (finalized inactive without fresh evidence; inactive with a pending reactivation); decide the isolation design only if a shared snapshot is wanted (section 2.5); approve the single configuration key of section 1.4 and who validates equality of the three consumers; supply or delegate the keys of section 3.2 and `m`; decide whether an enforced per-attempt cycle deadline is wanted.
For TV2: confirm primary-only reads, `C_db`, the Listing UoW change for the chosen design, the ancillary timeout owner, and the admission wait bound of the INDEXER lane.
For TV4: the DTO maps a missing row, an error or more than 101 ids to UNKNOWN, does not forward `basis`, does not tie READY to Listing status, and shows `evaluated_at`.
For TV5: configuration values, an optional commit log line, and running section 3.3.
