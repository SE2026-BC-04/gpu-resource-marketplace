# D-CATALOG readiness projection: state mapping, isolation design B, shared bound and INDEXER deadline contract (PROPOSED)

Agent-assisted TV3 note, not a human review.

**Status: PROPOSED. Not production. PENDING_PARAMS for every number. No D-CATALOG acceptance.**
Delivery: D-CATALOG readiness (TV3, supports C-ESCROW / DEC-P3-CATALOG-READINESS-01). Branch `wip/tv3-w29-mapping`, base `6db2a86d` (the TV3 final aggregate). Owners: TV3 owns the semantics, the contract, the measurement and the numeric proposal; TV2 owns the real SQL, the read port, the ACL, the Listing unit of work and DB validation; TV4 owns the DTO, UNKNOWN fallback and UI; TV5 owns runtime composition, deployment injection and the actual Indexer configuration; TV1 decides.

Inputs: `DEC-P3-CATALOG-READINESS-01` (comment 7866576505), `DEC-P3-DCATALOG-FRESHNESS-01` (7868708595), **`DEC-P3-DCATALOG-READINESS-FINAL-02` (7872257849, binding, referred to below as FINAL-02)**, `DEC-P3-FRESHNESS-EXEC-01` (7872327114), my notes `catalog_freshness_proposal` and `catalog_provider_source`, TV2's Listing reader at `origin/feat/tv2-phase3-final:backend/src/gpu_marketplace/repositories/listings.py` (read only), and the code at this base. Paths are under `backend/` unless they start with `docs/`. Line numbers can drift.

This document changes no accepted contract, adds no grant, no migration, no table, no service and no activation, and proposes no numeric parameter (every number is PENDING_PARAMS; explicit disposable test values only). The proof is `backend/tests/test_catalog_readiness_projection_postgres.py`; it runs on a disposable PostgreSQL 16 cluster only and is NOT_RUN elsewhere with the shared reason. The statement below is a test-schema demonstration, not a real-schema, real-role or integration acceptance; the catalog stays UNKNOWN until the approved configuration, the real projection, real-role/integration evidence and authorized composition exist. READY is a display snapshot, never a wallet/payee verification, quote, reservation, admission or commit-success guarantee, and is never derived from Listing status, capacity, mock price or reputation.

Changes against the previous revision (`wip/tv3-w24-readiness`): the CASE ordering follows FINAL-02 section 1 (stale or unverified inactive is UNKNOWN; pending is UNKNOWN; an authoritative hold is NOT_READY); isolation design B is selected and design A is a rejected alternative; the bound key and its exact conversion are fixed; the INDEXER deadline is a contract (section 3.4); the bound is bound as exact decimal seconds, not as a binary double.

## 1. The readiness statement

### 1.1 Shape

One statement per page of Listings, keyed by the page's Worker ids (at most 101, the Listing page cap). It is a read: no `FOR UPDATE/SHARE`, no advisory lock, no call of `read_current`, no call of the owner-only `fn_registry_freshness_bound()`, one clock read. Per Worker it returns `state` (READY / NOT_READY / UNKNOWN), an internal `basis` (for tests and logs only; the DTO must not forward it, because a hold must not be exposed) and `evaluated_at` (the one database clock instant of the statement).

Inputs (all bound parameters):

| Parameter | Source | Missing or invalid |
|---|---|---|
| `chain_id`, `contract`, `deployment_id` | the registry identity pinned by the validated deployment manifest, never inferred and never taken from a Worker's other streams | NULL or no checkpoint row: every Worker is UNKNOWN, none is NOT_READY by absence |
| `bound_seconds` | the single configuration source of section 1.4, bound as exact decimal seconds (`numeric`), never as a binary double | NULL, 0, negative, NaN, infinity: every Worker is UNKNOWN (no READY, no authoritative absence) |
| `worker_ids` | the Worker ids of the page the baseline statement just returned | more than 101 ids: no rows, so the caller maps every Worker to UNKNOWN |

The statement (tested byte for byte: `test_document_embeds_the_tested_statement`):

<!-- READINESS_SQL:BEGIN -->
```sql
WITH clock AS (
    SELECT clock_timestamp() AS now_ts
), cfg AS (
    SELECT CAST(:chain_id AS bigint) AS chain_id, CAST(:contract AS bytea) AS contract,
           CAST(:deployment_id AS bytea) AS deployment_id,
           CASE WHEN CAST(:bound_seconds AS numeric) > 0
                 AND CAST(:bound_seconds AS numeric) < 'Infinity'::numeric
                THEN CAST(:bound_seconds AS numeric) END AS bound_seconds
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
               WHEN p.pending_action_id IS NOT NULL THEN 'PENDING'
               WHEN NOT COALESCE(a.fresh AND a.checkpoint_block >= p.block_number, false) THEN 'EVIDENCE_NOT_FRESH'
               WHEN NOT p.chain_active THEN 'FINALIZED_INACTIVE'
               ELSE 'FRESH_ACTIVE'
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

### 1.2 Canonical predicate and state mapping (FINAL-02 section 1)

Canonical freshness predicate, identical in direction and strictness to `CURRENT_READ` (`repositories/provider_registrations.py`, `verified_at <= clock_timestamp()` and `verified_at > clock_timestamp() - bound`) and to the `fn_registry_freshness_bound` use in `common/admission_capability.py`:

`fresh = verified_at <= now AND (now - verified_at) < bound`

with `now` the database `clock_timestamp()` read once per statement, `verified_at` the value written by the database (the trigger of `0025` sets it; the caller cannot), and the age taken as `EXTRACT(EPOCH FROM interval)` (numeric, so an oversized finite bound can neither raise nor wrap: `make_interval(secs => 1e300)` silently wraps to a negative interval and `now() - make_interval(...)` raises, `test_oversized_bound_is_unsafe_in_interval_arithmetic_*`). At exactly the bound, in the future, with a missing or invalid bound, with a different head, hash or generation than the checkpoint, with a quarantined stream, or with a missing checkpoint or evidence row, the answer is not fresh. No heartbeat renews evidence.

Definitions used by the table. `readable`: pinned identity has a checkpoint and the stream is not quarantined. `fresh`: readable, valid bound, evidence block/hash/generation equal to the checkpoint, and the predicate above. `authoritative for a registration`: `fresh` AND the registration block is not beyond the checkpoint block (`checkpoint_block >= registration.block_number`; a finalized row always has a block, a NULL is treated as not authoritative).

Mapping, evaluated top to bottom (the first matching row wins; this is the `CASE` order of the statement).

| # | Condition (basis) | State | Reason |
|---|---|---|---|
| 1 | `workers.security_hold` (HELD) | NOT_READY | an authenticated authoritative local hold establishes NOT_READY regardless of chain freshness, pending change or drift; it needs no chain evidence; hold details are never exposed (`basis` is not forwarded) |
| 2 | no registration row in the pinned stream and `fresh` (ABSENT_AUTHORITATIVE) | NOT_READY | fresh authoritative absence |
| 3 | no registration row, not fresh (ABSENT_UNVERIFIED) | UNKNOWN | unverified absence is not absence |
| 4 | row exists but checkpoint missing or stream quarantined (EVIDENCE_UNREADABLE) | UNKNOWN | quarantine active or stream unknown |
| 5 | `chain_version = 0` (NOT_FINALIZED) | UNKNOWN | a pending first activation is never READY |
| 6 | open `pending_action_id` (PENDING) | UNKNOWN | any pending activation, reactivation, deactivation or change; the local hold was already decided by row 1 |
| 7 | not authoritative for the registration (EVIDENCE_NOT_FRESH): stale, at the bound, future, missing evidence, checkpoint/hash/generation mismatch, invalid bound, registration block beyond the checkpoint | UNKNOWN | **applies to inactive too**: a previously observed inactive is not proof that a reactivation has not occurred |
| 8 | authoritative and not `chain_active` (FINALIZED_INACTIVE) | NOT_READY | finalized inactive on fresh authoritative evidence of the manifest-pinned stream, no pending change |
| 9 | authoritative and `chain_active` (FRESH_ACTIVE) | READY | the only READY: fresh authoritative finalized active registration, no pending change, no hold |

A missing or unreadable hold or readiness capability is not decided inside the statement: a missing column privilege raises (SQLSTATE 42501, for example on `workers.security_hold` or `indexer_checkpoints.quarantine_reason`), the whole statement fails, and section 2 turns that into UNKNOWN for the page (never NOT_READY, never READY). Same for a pre-0025 schema (undefined table), a denied evidence table and a lock or statement timeout. A Worker row that is not returned (missing from `workers`, or an over-large page) is mapped to UNKNOWN by the caller.

Notes:

- Rows 7 and 8 replace the previous literal reading (inactive without fresh evidence was NOT_READY; inactive with pending reactivation was NOT_READY). FINAL-02 reverses both.
- READY is weaker than `read_current`: it does not check the payee, the wallet binding state or the quoted version. A later transaction can still fail PROVIDER_STALE, LISTING_CHANGED or LISTING_UNAVAILABLE. No row is invented for READY from Listing status, capacity, price or reputation.
- Regression cases for every row are in section 4.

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

### 1.4 The single shared bound `registry_stream_evidence_max_age_seconds` (FINAL-02 section 2)

One validated configuration key, `registry_stream_evidence_max_age_seconds`, feeds the three consumers with the same number, unit and strict comparator: the catalog (this statement, `bound_seconds`), the quote store (`registry_freshness_bound: timedelta`, `repositories/escrow_intents.py`) and admission (`fn_registry_freshness_bound() RETURNS interval`, owner-only, body ships `NULL`).

Ownership: TV5 owns authoritative deployment injection into API, quote configuration and the owner-side function installation; TV2 owns the canonical equality and readiness verification across the API/quote configuration and the owner-controlled DB function; TV3 owns the semantics, the measurement and the numeric proposal. Runtime roles get NO `EXECUTE` on the owner-only admission configuration function (`REVOKE ALL ... FROM PUBLIC` stays; the catalog statement does not call it); equality is verified owner-side and recorded as validated readiness evidence, not by a runtime role calling the function. No numeric value and no production default is authorized; PENDING_PARAMS remains.

Representation and conversion (the reference in the test module is `bound_micros`, `agreed_bound_micros`):

- A finite number of seconds greater than zero, held as a whole number of microseconds. `timedelta`, `interval` and the catalog statement all resolve exactly there; the conversion is `Decimal(repr(seconds)) * 10^6` and must be integral.
- Rejected, fail closed (every Worker UNKNOWN, no authoritative absence): missing, `bool`, non-number, NaN, infinity, zero, negative, a value with a sub-microsecond part (two consumers would round it differently), and an unrepresentable or oversized value (above the `timedelta`/`interval` representability limit; a lower policy ceiling is PENDING_PARAMS and not invented here).
- The statement binds `numeric` seconds. A binary double is not bound: `CAST(double AS numeric)` keeps 15 significant digits and moves a 16-digit microsecond bound by up to a microsecond at the boundary (`test_a_double_bound_is_lossy_...`).
- Strict age `< bound` and `verified_at <= DB clock`; the statement also refuses NULL, 0, negative, NaN and infinity by itself, as the Python guard in front of it must (`None`, `bool`, non-numeric, non-finite, `<= 0`, as `read_current` does).
- Mismatch: if the API value, the quote value and the owner-only function body differ after conversion to microseconds, the readiness check fails closed and the catalog passes NULL, so every Worker is UNKNOWN (`agreed_bound_micros`).

## 2. Failure isolation: design B is selected (FINAL-02 section 4)

The requirement: a SQL error inside the same statement aborts the statement and the transaction, so the Listing page must not rely on the readiness read sharing the baseline statement. An ancillary-only fault gives baseline Listing 200 with UNKNOWN; a true baseline fault gives 503; no N+1; no false READY.

### 2.1 Selected design B

1. Read the baseline Listing page and release its connection (the baseline transaction ends).
2. Open a separate, bounded, read-only readiness session (a new unit of work after the first closed): `SET TRANSACTION READ ONLY`, an ancillary `statement_timeout`, then the single set-based statement for the page's Worker ids (at most 101).
3. No nested checkout, no N+1, no new grant, no advisory or row lock. The second connection is requested only after the first is back in the pool, so a pool of size one still works and no hold-and-wait exists.
4. READ COMMITTED: the readiness snapshot is later than the baseline snapshot. This is accepted for a display-only badge (no shared or repeatable-read snapshot requirement, no change to write transaction semantics). `evaluated_at` is the database clock of the evaluation and marks when the badge was observed.
5. Mapping of outcomes: ancillary-only failure (privilege, missing table or column, connection loss, timeout), a missing row or an over-large page gives every Worker UNKNOWN and no `evaluated_at`; a genuine baseline failure stays 503 and readiness is never consulted. `evaluated_at` is returned only for successfully evaluated states and is never fabricated, and `basis` and internal causes are never leaked.

Ownership: TV2 implements the canonical SQL and read port and the ancillary timeout contract with TV4; TV4 maps missing rows, invalid or oversized pages, timeout and ancillary-only failure to UNKNOWN while preserving the baseline 200; TV5 composes the validated timeout and configuration. Numeric resource bounds (including the ancillary timeout) are PENDING_PARAMS.

Fault classes exercised (committed DDL or privilege changes on the disposable cluster, restored afterwards): a revoked column privilege on `quarantine_reason` (42501), an unreadable `workers.security_hold` (42501), a denied evidence table (42501), a missing table (pre-0025 schema; 42P01), a missing column (42703), a lock wait ended by `statement_timeout` (57014), and a terminated backend (connection-level). A true baseline fault is a missing `gpu_listings`.

### 2.2 Proof obligations and where they are shown

| Obligation | Evidence |
|---|---|
| Ancillary-only fault gives baseline 200 and UNKNOWN, never READY | `test_design_b_denied_or_missing_ancillary_schema_*` (each fault class: all UNKNOWN, `evaluated_at` None, baseline rows identical to the healthy page) |
| Connection-level failure | `test_design_b_connection_level_failure_*`: the readiness backend is terminated; the baseline survives and the next page recovers |
| Timeout | `test_design_b_timeout_bounds_a_blocked_readiness_statement_*` (`statement_timeout`, test value only) |
| True baseline fault gives 503 | `test_second_session_design_healthy_page_and_true_baseline_fault` |
| Sequential pool behavior, pool size one | `test_design_b_sequential_pool_behaviour_*` (never more than one checkout at a time) and `test_second_session_design_needs_two_connections_*` |
| Bounded statement count, no N+1, read-only | `test_design_b_bounded_statement_count_*` (one baseline plus one readiness query for 101 Workers; `SET TRANSACTION READ ONLY` issued), `test_one_statement_for_a_page_of_n_and_the_page_cap` |
| Truthful `evaluated_at` | `test_design_b_evaluated_at_*` (between two DB clock readings; None for an over-large page and on every failure) |
| No inconsistent false READY | the only READY basis is `FRESH_ACTIVE`; a missing row, an error or an over-large page maps to UNKNOWN (`test_helpers_never_promote_a_missing_row_to_ready`); a hold committed between the two statements gives NOT_READY, never a stale READY (`test_ready_is_a_display_snapshot_and_a_later_statement_can_disagree`) |
| No lock | `pg_locks` shows only `AccessShareLock`; a held advisory stream lock and row locks do not block it |
| Concurrency | `test_concurrent_pages_do_not_block_each_other_or_a_stream_writer` |

Still to prove by TV2/TV4/TV5 on the actual migrated schema, the real API role and the canonical Listing HTTP path: the state cases, unchanged grants, sequential pool behavior including pool size one, connection-level failure, denied or missing ancillary schema, timeout, bounded query plan and statement count, unchanged baseline, and UI-to-commit staleness. This module is author evidence on a test schema only.

### 2.3 Rejected alternative: design A (SAVEPOINT in the same read transaction)

Baseline statement, `SAVEPOINT`, the readiness statement, `RELEASE`; on error `ROLLBACK TO SAVEPOINT`. Rejected by FINAL-02: the ancillary lock or timeout wait holds the baseline transaction open, a connection-level fault kills the shared connection and forces the Listing unit of work to treat later commit or close errors as ancillary (a change of its failure semantics), and it needs a nested-transaction helper in the Listing UoW. Its demonstration (`page_with_savepoint`) and tests remain in the module only as documented controls (`test_control_without_a_savepoint_the_same_fault_poisons_the_transaction` shows why the readiness statement must not share the baseline statement or transaction without isolation, and the `test_savepoint_design_*` tests show what the rejected alternative would have cost). They are not acceptance evidence.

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

There is no enforced end-to-end cycle deadline in the code today: `cycle()` in `composition.py:886` is not wrapped in a timeout, so the totals above are sums of per-operation bounds, not a verified deadline, and Python scheduling delay is unbounded by code. FINAL-02 section 3 approves implementing one; the contract is section 3.4. Not proposed as a number.

### 3.2 The bound as a formula

For the catalog to ever show READY the evidence age seen by the reader must stay below the bound in healthy operation:

`bound_seconds > G_1 + C_db`, and to tolerate `m` consecutive missed cycles, `bound_seconds >= G_1 + m*M + C_db`

`C_db` is the commit and read latency between the database clock stamp of `verified_at` (taken when the row is written, before commit) and the reader's `now`. `m` plays the role of the earlier `k - 1`. A missed-cycle margin is a calibration candidate for TV1, not permission to extend evidence age indefinitely; the larger the bound, the longer a stalled Indexer still shows READY, which is the harm the bound limits.

Backlog: `observe` is skipped while the finalized prefix is not consumed (`indexer.py:379-385`), so evidence ages although the Indexer runs. The cycles needed are `ceil(Lag / (S*B))`, with `Lag` the blocks between the checkpoint and `finalized_height`. It catches up only if `S*B` exceeds the blocks the chain produces during one full cycle period `G_1`; the block time is a chain property, not a configuration key here (NOT_CONFIRMED).

No finality term: finality depth and block propagation are separate from verification age and must not reuse the SETTLE block-time bound (`fn_settle_checkpoint_max_age_seconds`). A real deactivation reaches `chain_active = false` only after `IndexerConfig.finality_depth` blocks and one more cycle, about `finality_depth * block_time + G_1` (the badge is display only).

Configuration keys to supply (none has a value in the repo): `RpcPolicy.operation_timeout_seconds` (A-RPC), `IndexerConfig.finality_depth`, `max_block_span`, `max_logs_per_range`, `max_batches_per_cycle` (A-IDX), `max_attempts_per_cycle`, `wait_before_retry`, `wait_after_cycle`, `resource_vector` (A-RUN composition), `database.lock_timeout_ms`, `database.statement_timeout_ms` (Manager profile), and the policy values `m` and `C_db` (TV1/TV2). TV1 approves the bound; no production default or threshold changes now.

### 3.3 Measurement plan (all NOT_RUN)

Nothing was measured: no cadence, no verification age, no RPC or `observe` latency exists in the repo, and I ran no Indexer. TV3 owns the measurement design; TV5 supplies the actual Indexer configuration and runs the representative integrated measurements with TV3; TV2 validates the DB-side allowance.

Record, per run: the exact candidate (commit and image), the configuration (every key of section 3.2), cadence, RPC/DB/admission/retry bounds, the enforced cycle deadline and the cleanup/drain behavior (reported separately), the verification age p95/p99/max, the missed and backlogged cycles, and the rationale for a security-bounded freshness value.

| Quantity | How | Conditions | Report | Who runs |
|---|---|---|---|---|
| Exact candidate and configuration | commit, image digest, effective values of `RpcPolicy.operation_timeout_seconds`, `IndexerConfig.*`, `max_attempts_per_cycle`, `wait_before_retry`, `wait_after_cycle`, `resource_vector`, `database.lock_timeout_ms`, `database.statement_timeout_ms`, the cycle deadline, `registry_stream_evidence_max_age_seconds` | the measured environment | verbatim values | TV5 supplies, TV3 records |
| Cadence: time between consecutive evidence commits | sample `indexer_stream_verifications.verified_at` read-only at a fixed interval (the column keeps only the last value; a structured log line on `observe` commit would give exact values and is a TV5/TV2 request) | idle chain; steady event load; Anvil and the target chain | p50, p95, p99, max of the gap, with the sampling interval stated (the sampler adds up to one interval of error) | TV5 runs; TV3 analyses |
| Verification age at the reader | `clock_timestamp() - verified_at`, sampled from the readiness statement's own clock | same | p95, p99, max | TV5 samples; TV3 analyses |
| Missed and backlogged cycles | count of attempts ending in `TransientManagerDependencyError` (`context.report_transient`), cycles whose `CycleResult.finalized_backlog_from` is not None, and cycles that hit the deadline | RPC latency and timeout injection; DB lock contention with `read_current` shared stream locks; Manager restart; chain burst above `S*B` | count and duration per cause | TV5 injects; TV2 confirms DB-side causes |
| Per-operation terms | `T_rpc` and `D_db` percentiles from the same runs, plus the INDEXER-lane admission wait | each condition above | p99, max per operation | TV5 |
| Deadline versus cleanup | actual elapsed at expiry versus the time until ownership of in-flight work resolved | injected blocked RPC and blocked DB work | both numbers, never merged | TV5 runs; TV3 analyses |

Acceptance rule proposed: evaluate section 3.2 with the measured p99 and max of each term, state `m`, `C_db` and the margin, and submit the exact value, units, source, rationale and failure behavior as one evidence-backed numeric proposal to TV1. Until approval, freshness is PENDING_PARAMS and unverified readiness is UNKNOWN. The `60.0` seconds used in the tests is a test input only.

### 3.4 CONTRACT: explicit bounded end-to-end INDEXER cycle deadline (FINAL-02 section 3)

Scope. One work/admission deadline for the whole cycle: lane and pool admission, RPC and DB operations, attempts and retry waits. The configured post-cycle interval (`W_c`) is separate and is not part of the deadline. Ownership: TV5 owns runtime composition (where the budget is created and consulted); TV3 owns this contract and the measurement; TV2 verifies DB and unit-of-work safety. The deadline value, per-operation bounds, cadence, margin and the freshness value are PENDING_PARAMS until measured and independently approved. This document does not edit `indexer.py` or `composition.py`.

Rules (each is testable; the arithmetic is in `chain_index/cycle_budget.py`, a pure helper with an injected monotonic clock, no I/O and no default, tested by `tests/test_chain_index_cycle_budget.py`):

1. Monotonic remaining budget. A budget is created once per cycle from a required total and an injected monotonic clock; wall-clock steps never extend it. Every operation, attempt and retry first asks for the remaining time (`require_time`) and refuses to start when none remains (`CycleDeadlineExceeded`).
2. Per-operation timeouts and waits are clipped to what remains (`bound`): no operation or wait is allowed to outlive the cycle budget. Retry backoff and the INDEXER-lane admission wait are included.
3. Bounded stop-aware waits. Every wait is a stop-event wait with a finite timeout (the clipped value), so a stop request and the deadline both end it; there is no unbounded sleep.
4. No new work after expiry: no new RPC, DB operation, attempt, retry or next batch begins once the budget is spent.
5. No fresh evidence or heartbeat for uncompleted work. Evidence (`observe`) and any heartbeat are reported only for work that completed within its own commit; an expired or partly done cycle reports none and ages the evidence honestly. Nothing renews evidence at expiry.
6. Preserve proven committed outcomes: a commit that is proven stays accepted even if the deadline passed afterwards. Preserve unknown-COMMIT reconciliation (`CommitOutcomeUnknown` is resolved by the existing reconciliation, never by assuming either outcome), cancellation and cleanup ownership (the party that started a unit of work releases it), and quarantine (a quarantine decision is not undone or skipped by expiry).
7. Never overlap cycles while ownership is unresolved. If in-flight work cannot be proven finished, the next cycle does not start; an unresolved worker is never abandoned.
8. No claim of interrupting blocked synchronous DB work. The deadline bounds admission and waits and requests cancellation of what can be cancelled; blocking synchronous database calls are bounded only by `lock_timeout` and `statement_timeout`, and no forced interruption is claimed without proof.
9. Report separately: the actual deadline (when expiry was observed and new work stopped) versus the cleanup/drain duration (until ownership resolved). They are two measurements, never one number.

Test and acceptance obligations (NOT_RUN, TV5/TV2): cycle ends within deadline + the longest bounded in-flight operation; no evidence write after expiry; killed or blocked RPC and blocked DB work; unknown-COMMIT at expiry; cancellation at each await point; restart with an unresolved prior cycle.

## 4. Test matrix

Module `backend/tests/test_catalog_readiness_projection_postgres.py` (plus the pure `tests/test_chain_index_cycle_budget.py`). The result of the run is in the delivery report; without the disposable cluster the DB tests are NOT_RUN with the shared reason, and the DB-free tests (static grant coverage, no-lock and one-clock text check, document embeds the statement, helpers never promote a missing row, the bound conversion cases) run everywhere.

| Requirement | Test |
|---|---|
| FINAL-02 1: READY only fresh authoritative finalized active, no pending, no hold | `test_ready_only_for_fresh_*`, `test_only_a_fresh_authoritative_active_registration_without_pending_or_hold_is_ready` |
| below / exact bound / above / future clock (active and inactive) | `test_boundary_below_at_above_and_future_on_a_frozen_clock`, `test_finalized_inactive_is_not_ready_only_on_fresh_evidence_with_the_exact_bound`, `test_the_unfrozen_statement_uses_the_database_clock_for_age` |
| stale inactive | `test_finalized_inactive_is_not_ready_only_on_fresh_evidence_*` (a day old), `test_inactive_turns_unknown_as_the_same_evidence_ages_past_the_bound` |
| pending reactivation / deactivation / activation | `test_any_pending_change_is_unknown_including_reactivation_and_deactivation`, `test_pending_unfinalized_and_unregistered_never_ready` |
| checkpoint / hash / generation mismatch | `test_checkpoint_hash_or_generation_drift_*` (active), `test_inactive_with_checkpoint_hash_or_generation_mismatch_is_unknown` |
| registration newer than the checkpoint (block beyond) | `test_registration_finalized_after_the_verified_checkpoint_is_not_ready`, `test_inactive_and_active_registered_beyond_the_checkpoint_*` (equal block accepted) |
| hold with stale or drifted or missing chain evidence | `test_held_worker_is_never_ready_*`, `test_a_local_hold_is_not_ready_regardless_of_pending_staleness_drift_quarantine_or_missing_stream` |
| unreadable hold or readiness capability | `test_unreadable_hold_capability_is_an_error_that_isolation_maps_to_unknown`, `test_unreadable_quarantine_column_is_an_error_not_a_ready`, fault `hold column unreadable` |
| fresh authoritative absence vs unverified absence | `test_authoritative_absence_*`, `test_missing_stream_or_identity_is_unknown_not_absent`, `test_missing_evidence_row_or_invalid_bound_*` |
| quarantine active | `test_finalized_inactive_is_not_ready_and_quarantine_makes_it_unknown`, `test_authoritative_absence_*` |
| shared bound conversion: float seconds to interval, oversized, NaN, bool | `test_conversion_of_float_seconds_to_whole_microseconds_is_exact`, `test_conversion_rejects_invalid_nonfinite_bool_sub_microsecond_and_oversized`, `test_the_largest_representable_bound_*`, `test_mismatched_or_invalid_consumers_fail_closed`, `test_microsecond_bounds_agree_*`, `test_a_double_bound_is_lossy_*`, `test_oversized_bound_is_unsafe_in_interval_arithmetic_*`, `test_missing_or_invalid_bound_*`, `test_oversized_but_finite_bound_*` |
| stalled Indexer, backlog | `test_stalled_indexer_and_backlog_age_out_and_only_a_new_observation_renews` |
| isolation design B (pool of one, connection failure, denied or missing schema, timeout, statement count, unchanged baseline, evaluated_at) | the `test_design_b_*` tests of section 2.2 |
| statement count and locking | `test_one_statement_for_a_page_of_n_*`, `test_the_statement_takes_no_advisory_*`, `test_readiness_is_not_blocked_*`, `test_concurrent_pages_*` |
| UI-to-commit staleness | `test_ready_is_a_display_snapshot_*` shows the database side; the DTO and UI side (READY is not a commit promise) is TV4: NOT_RUN here |
| ACL | `test_statement_reads_only_columns_*`, `test_the_api_group_can_run_*` |
| cycle budget arithmetic | `tests/test_chain_index_cycle_budget.py` (pure) |

Not covered: the real Listing `_select()` and its HTTP route (TV2/TV4), actual migrated schema and real API role, a real Indexer cycle, any measurement, the deployed ACL, plan or timing of the statement.

## 5. Open items

For TV1: the numeric proposal will come only after the measurements of section 3.3; until then everything stays PENDING_PARAMS and the catalog stays UNKNOWN.
For TV2: the canonical SQL and read port on the real schema for the approved mapping, the ancillary timeout contract with TV4, equality verification of `registry_stream_evidence_max_age_seconds` across catalog/quote/admission and the owner-only function (no runtime `EXECUTE`), `C_db`, the admission wait bound of the INDEXER lane, DB/UoW safety of the deadline contract.
For TV4: the DTO maps a missing row, an error, a timeout or more than 101 ids to UNKNOWN with baseline 200, does not forward `basis`, does not tie READY to Listing status, shows `evaluated_at` only for evaluated states and the wording that READY is not a commit promise.
For TV5: injection of the shared bound, the validated ancillary timeout and configuration, composition of the cycle deadline (section 3.4), the actual Indexer configuration and the integrated measurements of section 3.3 with TV3.
