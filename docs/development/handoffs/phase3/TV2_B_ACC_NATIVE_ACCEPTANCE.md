# TV2 B-ACC: native acceptance matrix for modules already merged

**Status: slice 1 and slice 2 of B-ACC, written but not verified.** No test in this slice has run. CI on the exact PR head is the only test run. B-ACC stays `NOT_RUN` in the tracker until all of its landing prerequisites exist; this document does not change a checkbox, a gate or a status.
**Owner:** TV2. **Base:** `main@112a42ab4c17378986af63592a11f6910ec798ce`. **Change class:** L1* (tests and documentation only; no migration, grant or role change).

## 1. What B-ACC is, and where it is defined

There is no standalone B-ACC specification file. The definition is spread over these places on `main` and in the tracker:

| Source | What it says |
|---|---|
| Phase 3 tracker, issue [#189](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189), TV2 list, B-ACC row | "Native PostgreSQL16 real-role ACL, migration/upgrade, deterministic races, no double admission/release/correction/transfer, hold/retention/restore, integrated DB+chain proof." Legacy ID `B06B`. Acceptance groups R02, R03, R05, R06, R07, R08, R12, B01, B02, B05, B06, S01. Landing prerequisites A-COMP, B-CLEAN, C-ESCROW, D-QUOTE, E-INTENT, E-JOB. Type V, class L1*. |
| [`docs/architecture/phases/phase3-mvp/README.md`](../../../architecture/phases/phase3-mvp/README.md) rows 57 and 111, section 10 row `B06B` | Same groups; conservative landing edges; legacy `B06B` depends on `A05D, B06A, C04C, D03C, E02C, E03A, E04C`. |
| [`docs/architecture/phases/phase3-mvp/DEFINITION_OF_DONE.md`](../../../architecture/phases/phase3-mvp/DEFINITION_OF_DONE.md) line 65 | "retention 23d and OPEN hold, lifetime reputation not reduced by purge, DB+S3 restore coordination, and real-role/race evidence matching the test scope." |
| [`docs/architecture/phases/phase3-mvp/handoff/TV2.md`](../../../architecture/phases/phase3-mvp/handoff/TV2.md) | Wave 3: "real-role/race acceptance"; handoff is one message to TV1 with the PR/HEAD, the real interfaces, the tests and what is missing. |
| Closure gate G-RC4 and G-RC5 in the tracker | B-ACC contributes native races, FIFO/capacity/exactly-once, dispute/retention, and real role/ACL/oracle evidence. |
| [`TV2_B_FIN_SCHEMA_INTERFACE.md`](TV2_B_FIN_SCHEMA_INTERFACE.md) section 7 | Oracles FIN-01 to FIN-29. FIN-01 (upgrade, refusing downgrade), FIN-02 (grant matrix for every login, inherited membership and `PUBLIC`) and FIN-03 (exact integers and fixed-length bytes) apply to **all** new tables. |

Searched and found nothing about B-ACC: `docs/design/test-design.md`, `tools/check_r11_bundle.py`, `tools/rc_inventory.py` and their tests, and `.github/workflows/ci-cd.yml`. The CI workflow runs the whole `backend/tests` tree against a disposable PostgreSQL 16 (`compose.yaml` pins `postgres:16.15-bookworm`) in four shards and uploads JUnit; it has no B-ACC-specific job. `tools/verify_junit_evidence.py` rejects skips only for the focused suites it is called on (backend unit, S3 compatibility, B-STORE real-backend), not for the PostgreSQL shards.

The acceptance group definitions (R02 ... S01) live in the pinned reference `PHASE3_ACCEPTANCE_CRITERIA.md` of #95 (File14), which is not on `main`. This document therefore does not restate their sub-cases; see open question Q1.

## 2. Evidence base

Exact-main Full CI [#49508091602](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/49508091602) is `SUCCESS` at `112a42ab`; its four PostgreSQL shard JUnit artifacts are listed in the tracker. The test files named below are in `backend/tests`, run in those shards, and were collected by that run. This document does not claim a per-test result: the JUnit files were not extracted for it. Function counts are the number of `def test_` in the file at `112a42ab` (parametrization not expanded).

## 3. Inventory of merged modules and native evidence

"Native" means a disposable PostgreSQL 16 cluster guarded by `backend/tests/db_safety.py`, reported `NOT_RUN` when the environment variables are absent. "Real login" means the test connects as `gpm_api_app` or `gpm_manager_app` (or the provisioning/purge logins), not as the owner.

| Module (merged) | Accepted source | Existing native evidence (path, functions) | Real login | Races / unknown COMMIT | Gap found |
|---|---|---|---|---|---|
| 0015 job purge, purge runtime | B-BASE accepted; revision docstring | `test_job_purge_migration_postgres.py` (4), `test_job_purge_postgres.py` (41), `test_dispute_purge_postgres.py` (4), `test_purge_hold_order_postgres.py` | yes | yes | none found |
| 0016 dispute schema (B-DIS-SCHEMA) | accepted 2026-12-15, #206, CI `48729901017`, 42 native cases | `test_dispute_schema_postgres.py` (28), `test_dispute_schema_migration_postgres.py` (14) | yes | guards only | none for schema; dispute **logic** needs B-DIS |
| 0017 admin aggregate grants | revision docstring (A-ADMIN read) | `test_admin_aggregate_grants_postgres.py` (8) | yes | n/a | none |
| 0018 signed-result read grants | revision docstring | `test_signed_result_grants_postgres.py` (4), `test_signed_result_read_postgres.py` (4) | yes | n/a | none |
| 0019 storage schema, B-STORE repository, snapshot | `B-STORE_attachment_port_PROPOSED.md`; B-S3 accepted | `test_storage_schema_postgres.py` (9), `test_storage_repository_postgres.py` (16), `test_storage_artifact_store_postgres.py` (17, fake and real SeaweedFS; real-backend CI job) | yes (API login matrix) | yes (quota, snapshot vs delete) | none; B-STORE itself is not accepted, PARTIAL |
| 0020 chain index schema, A-IDX store | `TV2_B_FIN_SCHEMA_INTERFACE.md` 2.2.2, FIN-08/09/10/21/25 | `test_chain_index_schema_postgres.py` (18), `test_chain_index_postgres.py` (21) | yes (grant matrix) | yes (two indexers, unknown COMMIT) | none |
| 0021 wallet binding schema and store | FIN-04, FIN-05 | `test_wallet_store_postgres.py` (17) | yes (grant matrix) | yes | none |
| 0022 chain relay schema and store | FIN-11..15, 18..20, 23..24, 27..29 | `test_chain_relay_postgres.py` (29) | yes | yes | none |
| **0023 escrow intent schema** (E-INTENT persistence, #273) | `TV2_B_FIN_SCHEMA_INTERFACE.md` 2.2.1 "As implemented by 0023"; `DEC-P3-EINTENT-IMPLEMENTATION-01`; FIN-01/02/03 | adapter only: `test_escrow_intent_store_postgres.py` (15), `test_escrow_intent_ports.py`; metadata only: `test_schema_metadata.py` | one case (API cannot decide or rewrite) | yes (create, pin, quote, unknown COMMIT) | **real gap**: no native upgrade/downgrade, no exact grant matrix, no `PUBLIC` check, no constraint-name or numeric-bound check, no guard-trigger check, no Manager denial. Closed by slice 2. |
| Jobs submit, cancel, read | `docs/design/api-contract.md`; Phase 2 closeout | `test_jobs_submit_adapter_postgres.py` (7), `test_jobs_cancel_adapter_postgres.py` (22), `test_jobs_cancel_d2_postgres.py`, `test_jobs_read_adapter_postgres.py` (3) | yes | yes (cancel vs allocation) | none |
| Dispute read, reputation read | `docs/design/api-contract.md` | `test_admin_dispute_read_api.py` (4, native API login), `test_worker_reputation_api_postgres.py` (5), `test_disputes_repository.py` | yes | n/a | none |
| Phase 2 fences, allocation, finalization, listing races | B-BASE accepted | `test_domain_fence_*_postgres.py`, `test_job_allocation_races_postgres.py` (7), `test_listing_allocation_races_postgres.py` (5), `test_listing_submit_concurrency_postgres.py`, `test_finalization_repository_*_postgres.py` | yes | yes | none; owned by Phase 2 closeout |
| Role bootstrap, rollout readiness | B-BASE accepted | `test_rollout_readiness_postgres.py`, `test_db_roles_bootstrap.py`, `test_grants.py`, `test_key_provisioning_role_postgres.py` | yes | n/a | see Q4 (probe is pinned at `0015_job_purge`) |
| PostgreSQL major version | tracker B-ACC row, AGENTS.md stack | CI image pin only; the readiness probe checks a supported range for its own purpose | n/a | n/a | **real gap**: nothing asserts the cluster that produced evidence is major 16. Closed by slice 2. |

## 4. Acceptance matrix

`New` = added by slice 2 in `backend/tests/test_b_acc_native_acceptance_postgres.py`. `Skip` = explicit skip that names the missing delivery; a skip is `NOT_RUN`, never a pass. `Existing` = covered elsewhere, not duplicated.

| ID | Module | Accepted source | Existing evidence | Native test (this PR) | Depends on unfinished module |
|---|---|---|---|---|---|
| BACC-01 | environment | tracker B-ACC row ("PostgreSQL16") | none | New: `test_bacc_the_disposable_cluster_is_postgresql_16` | no |
| BACC-02 | 0023 | FIN-01 | none for 0023 | New: `test_fin01_0023_downgrade_refuses_data_changes_nothing_then_removes_everything`, `test_fin01_a_pin_row_also_blocks_the_downgrade` | no |
| BACC-03 | 0023 | FIN-02, interface 2.2.1 "Only `gpm_api_rw` has grants" | partial (one denial) | New: `test_fin02_the_api_holds_exactly_the_listed_columns_and_nobody_else_holds_anything`, `test_fin02_no_login_holds_delete_truncate_or_trigger_and_public_holds_nothing`, `test_fin02_the_api_login_cannot_decide_delete_or_rewrite` (12 statements), `test_fin02_the_manager_login_has_no_access_until_its_consumer_names_it` (5 statements) | no |
| BACC-04 | 0023 | FIN-03, DDL contract in the revision docstring | none | New: `test_fin03_the_largest_uint256_amount_is_stored_exactly`, `test_fin03_a_quote_term_that_is_not_exact_is_refused_never_rounded` (25 cases) | no |
| BACC-05 | 0023 | interface 2.2.1 (unique `(client_id, request_key)`, unique `job_id`, unique escrow id once quoted, state and decision rules) | metadata names only | New: request, key, quote-together, escrow, signature, decision tests | no |
| BACC-06 | 0023 | interface 2.2.1 ("immutable", "set once", "A decided row never changes") | adapter-level only | New: `test_the_request_never_changes`, `test_the_quote_is_written_once_and_the_signature_once`, `test_a_decided_row_is_frozen` | no |
| BACC-07 | 0023 pins | B-STORE handoff section 5 (pin names a stored object, digest, `RESTRICT`) | adapter-level only | New: `test_a_pin_is_a_digest_of_a_stored_object_for_a_stored_intent`, `test_one_intent_has_one_pin_and_neither_side_of_a_pin_can_be_deleted` | no |
| BACC-08 | admission | tracker R03/B02; AGENTS.md lock order and atomic capacity | none | Skip: `test_bacc_r03_b02_concurrent_admission_of_one_intent_creates_exactly_one_queued_job` | **B-ADMIT** (lock order against the intent row is open) |
| BACC-09 | admission | tracker R02; AGENTS.md FIFO head, capacity | Phase 2 allocation races cover allocation only | Skip: `test_bacc_r02_admission_of_competing_intents_never_exceeds_listing_capacity` | **B-ADMIT** |
| BACC-10 | listing versions | interface 2.2.1 version contract D2 | none | Skip: `test_bacc_b02_admission_rechecks_listing_and_price_versions_under_the_listing_lock` | **D-LIST** (revision after 0023) and B-ADMIT |
| BACC-11 | dispute | tracker R06/R07; AGENTS.md half-open 168h, one correction | schema only (0016) | Skip: `test_bacc_r06_r07_dispute_cutoff_race_and_one_effective_correction` | **B-DIS**, C-COMPARE |
| BACC-12 | settlement | tracker R05/B06; AGENTS.md one terminal, one release, one transfer | Phase 2 finalization covers terminal and release | Skip: `test_bacc_r05_b06_terminal_obligations_are_atomic_and_nothing_transfers_or_releases_twice` | **B-SETTLE**, C-ANCHOR |
| BACC-13 | retention | tracker R08; DoD line 65 | purge tests cover 0015 purge only | Skip: `test_bacc_r08_retention_open_hold_and_restore_keep_lifetime_reputation` | **B-CLEAN** (also B-DIS, B-SETTLE, B-STORE acceptance) |
| BACC-14 | integrated DB and chain proof | tracker B-ACC row | none | not started | A-COMP, C-ESCROW, D-QUOTE, E-JOB; not a test this slice can write |
| BACC-15 | **B04B-P** proposal | n/a | n/a | not started | B04B-P has not landed; no accepted contract to test |

Not duplicated on purpose: everything in section 3 marked "none", and the files of sibling deliveries (B-ADMIT proposal, B-SETTLE and B-CLEAN preparation, D-LIST Listing slice, B04B-P).

## 5. Slices

1. **This document.**
2. **`backend/tests/test_b_acc_native_acceptance_postgres.py`**: 7 groups of new native tests for 0023 plus BACC-01, and 6 explicit skips (BACC-08 to BACC-13). No change to `escrow_intents.py`, `0023_escrow_intent_schema.py`, any migration, grant or role.
3. **Not started, needs dependencies or TV1 input:** BACC-08 to BACC-15 as real tests once their modules land (replace the skip, do not add a second test); a head-wide ACL sweep (see Q4).

## 6. Open questions for TV1

1. **Oracle source.** Groups R02, R03, R05, R06, R07, R08, R12, B01, B02, B05, B06 and S01 are defined only in the pinned #95 File14, not on `main`. Which sub-cases are B-ACC's? Until answered, this PR derives tests only from FIN-01/02/03 and the 0023 interface text, and writes the rest as skips.
2. **0023 is `PROPOSED`.** Its exact DDL and ACL still need G3. The new tests pin the shape that merged in #273 (31 columns of `escrow_intents`, the listed grants, the constraint names). If G3 changes any of it, these tests must change in the same PR. Is that acceptable, or should they wait for G3?
3. **Skips in PostgreSQL shards.** The six skips will show as `skipped` in the shard JUnit. `verify_junit_evidence.py` does not run on those shards, so CI stays green. Do you want B-ACC to be a separate evidence job that fails on any skip when B-ACC is declared ready?
4. **Head-wide ACL evidence.** `PHASE2_ROLLOUT_REVISION` is `0015_job_purge`, so the readiness probe does not check the Phase 3 revisions (0016 to 0023) together; each revision is tested alone (and `test_rollout_readiness.py` pins the cumulative grant map as data). A sweep of every table at head (runtime roles, `PUBLIC`, `DELETE`/`TRUNCATE`/`TRIGGER`) would be a real B-ACC test, but it must classify every table, and the classification is an accepted decision I cannot derive. Is a head matrix owed to B-ACC, and who approves its table list?
5. **FIN-02 for 0019 to 0022.** Their tests use `has_column_privilege`, which includes inherited membership, but only 0023 now also checks `PUBLIC`, table-level `DELETE`/`TRUNCATE`/`TRIGGER` and the trigger function's ACL. Extending the same checks to 0019 to 0022 would modify tests owned by other deliveries. Should that be a later slice with the owners' agreement?
6. **Evidence record.** Which exact run should B-ACC cite: the PR head run now, or a post-merge exact-main run? The tracker says CI green alone is not acceptance.
