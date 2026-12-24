# TV2 B-ACC: native acceptance matrix for modules already merged

**Status: slice 1 and slice 2 of B-ACC, revision 2 after TV1 review R288 (HOLD), written but not verified.** No test in this slice has run locally. CI on the exact PR head is the only test run. B-ACC stays `NOT_RUN` in the tracker until all of its landing prerequisites exist; this document does not change a checkbox, a gate or a status.
**Owner:** TV2. **Base:** `main@112a42ab4c17378986af63592a11f6910ec798ce`. **Change class:** L1* (tests and documentation only; no migration, grant or role change).

**Update on #337 (2026-12-24).** The base above and section 2 describe the first slice. Current state of the cases that were skips:

| ID | State | Where |
|---|---|---|
| BACC-08 | test written, no skip left | `test_bacc_r03_b02_competing_admissions_of_two_intents_make_one_job_each` in `test_escrow_admission_postgres.py`: two intents of one Listing, each admitted twice at once. The `workers (user_id)` grant and the installed pins are test fixtures, not production authority |
| BACC-09 | skip | admission allocates nothing; the capacity race over funded Jobs needs the integrated candidate and the G4 activation |
| BACC-10 | test exists | section 4 |
| BACC-11 | test written, no skip left | `test_bacc_r06_r07_a_filing_and_the_resolution_race_across_the_cutoff_and_correct_once` in `test_dispute_resolution_postgres.py`. The verdict there is a stand-in; the protected reader process is TV3's |
| BACC-12 | skip | anchor obligation tables: `TV2_ANCHOR_FEE_G3_PROPOSAL.md` part A |
| BACC-13 | partly covered, still a skip | `test_retention_policy_postgres.py`, `test_retention_markers_postgres.py`; storage cleanup and the DB and object restore are missing |

A test counts only through the CI run on the exact head. B-ACC is not accepted.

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
| BACC-03 | 0023 | FIN-02, interface 2.2.1 "Only `gpm_api_rw` has grants" | partial (one denial) | New: `test_fin02_the_api_holds_exactly_the_listed_columns_and_every_other_role_holds_nothing` (canonical `RoleNames` set plus a stranger role plus every other non-superuser role of the cluster; groups, native logins, inherited membership, table-level and column-level privileges, EXECUTE on the guard function), `test_fin02_public_holds_nothing_on_the_tables_their_columns_or_the_guard_function`, `test_fin02_the_server_refuses_every_group_login_and_stranger_other_than_the_api` (every role other than the API acting as itself, 8 statements, 42501), `test_fin02_the_api_login_cannot_decide_delete_or_rewrite` (12 statements), `test_fin02_the_manager_login_has_no_access_until_its_consumer_names_it` (5 statements) | no |
| BACC-04 | 0023 | FIN-03, DDL contract in the revision docstring | none | New: `test_fin03_the_largest_uint256_amount_is_stored_exactly`, `test_fin03_a_quote_term_that_is_not_exact_is_refused_never_rounded` (25 cases) | no |
| BACC-05 | 0023 | interface 2.2.1 (unique `(client_id, request_key)`, unique `job_id`, unique escrow id once quoted, state and decision rules) | metadata names only | New: request, key, quote-together, escrow, signature, decision tests | no |
| BACC-06 | 0023 | interface 2.2.1 ("immutable", "set once", "A decided row never changes") | adapter-level only | New: `test_the_request_never_changes`, `test_the_quote_is_written_once_and_the_signature_once`, `test_a_decided_row_is_frozen` | no |
| BACC-07 | 0023 pins | B-STORE handoff section 5 (pin names a stored object, digest, `RESTRICT`) | adapter-level only | New: `test_a_pin_is_a_digest_of_a_stored_object_for_a_stored_intent`, `test_one_intent_has_one_pin_and_neither_side_of_a_pin_can_be_deleted` | no |
| BACC-08 | admission | tracker R03/B02; AGENTS.md lock order and atomic capacity | none | See the update above | landed (#292) |
| BACC-09 | admission | tracker R02; AGENTS.md FIFO head, capacity | Phase 2 allocation races cover allocation only | Skip: `test_bacc_r02_admission_of_competing_intents_never_exceeds_listing_capacity` | **B-ADMIT** |
| BACC-10 | listing versions | interface 2.2.1 version contract D2 | BA-05b | `test_bacc_b02_the_version_recheck_waits_for_a_listing_writer_and_sees_its_change` in `test_escrow_admission_postgres.py` (fixture grant `workers (user_id)`, not production authority) | no |
| BACC-11 | dispute | tracker R06/R07; AGENTS.md half-open 168h, one correction | schema only (0016) | See the update above | C-COMPARE for the real reader |
| BACC-12 | settlement | tracker R05/B06; AGENTS.md one terminal, one release, one transfer | Phase 2 finalization covers terminal and release | Skip: `test_bacc_r05_b06_terminal_obligations_are_atomic_and_nothing_transfers_or_releases_twice` | **B-SETTLE**, C-ANCHOR |
| BACC-13 | retention | tracker R08; DoD line 65 | purge tests cover 0015 purge only | Skip: `test_bacc_r08_retention_open_hold_and_restore_keep_lifetime_reputation` | **B-CLEAN** (also B-DIS, B-SETTLE, B-STORE acceptance) |
| BACC-16 | all public tables | FIN-02 oracle; 0002/0015 posture; TV1 Q4/Q5 | per-revision tests only | New: `test_fin02_at_head_no_role_holds_truncate_trigger_references_or_an_unlisted_delete_and_public_holds_nothing` | no (per-column head matrix still open, Q4) |
| BACC-14 | integrated DB and chain proof | tracker B-ACC row | none | not started | A-COMP, C-ESCROW, D-QUOTE, E-JOB; not a test this slice can write |
| BACC-15 | **B04B-P** proposal | n/a | n/a | not started | B04B-P has not landed; no accepted contract to test |

Not duplicated on purpose: everything in section 3 marked "none", and the files of sibling deliveries (B-ADMIT proposal, B-SETTLE and B-CLEAN preparation, D-LIST Listing slice, B04B-P).

## 5. Slices

1. **This document.**
2. **`backend/tests/test_b_acc_native_acceptance_postgres.py`**: native tests for 0023, BACC-01 and the head-wide BACC-16, and 6 explicit skips (BACC-08 to BACC-13). No change to `escrow_intents.py`, `0023_escrow_intent_schema.py`, any migration, grant or role.
3. **Not started, needs dependencies or TV1 input:** BACC-08 to BACC-15 as real tests once their modules land (replace the skip, do not add a second test); the per-column head-wide ACL matrix (see Q4).

## 6. TV1 decisions on Q1 to Q6 (review of `afcf6dbb`) and what is still open

The questions below are kept as asked; each carries TV1's answer. Only the items marked **Open** still need a person.

1. **Oracle source.** *TV1: use File14 `PHASE3_ACCEPTANCE_CRITERIA.md` of #95 at pinned revision `752aa307`, plus the approved Phase 3 MVP deltas.* Section 7 maps the groups. Groups R02, R03, R05, R06, R07, R08, R12, B01, B02, B05, B06 and S01 are defined only in the pinned #95 File14, not on `main`. Which sub-cases are B-ACC's? Until answered, this PR derives tests only from FIN-01/02/03 and the 0023 interface text, and writes the rest as skips.
2. **0023 G3.** Resolved: TV1 approved the exact DDL and ACL at [#273 G3](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/273#issuecomment-7728978157) and it is on `main`. The tests pin that merged shape (31 columns of `escrow_intents`, the listed grants, the constraint names); no new G3 is asked for an unchanged contract.
3. **Skips in PostgreSQL shards.** *TV1: skips with a reason are allowed during preparation; when B-ACC is declared ready, the evidence gate must reject a missing or skipped required test, reusing existing CI before any new workflow.* **Open:** the gate itself is not written. Original question:  The six skips will show as `skipped` in the shard JUnit. `verify_junit_evidence.py` does not run on those shards, so CI stays green. Do you want B-ACC to be a separate evidence job that fails on any skip when B-ACC is declared ready?
4. **Head-wide ACL evidence.** *TV1: mandatory on the exact candidate, built by TV2 from the cumulative approved grant matrix, security-reviewed by TV3, closed by TV1.* Slice 2 now adds the derivable part (`test_fin02_at_head_...`: no runtime role holds TRUNCATE, TRIGGER or REFERENCES on any public table, the only table-level DELETE is the purge group's on `jobs`, PUBLIC holds nothing on a table or column). **Open:** the per-column SELECT/INSERT/UPDATE matrix of every table at head needs the cumulative matrix approved table by table (TV3 review, TV1 decision); it is not guessed here. Original question:  `PHASE2_ROLLOUT_REVISION` is `0015_job_purge`, so the readiness probe does not check the Phase 3 revisions (0016 to 0023) together; each revision is tested alone (and `test_rollout_readiness.py` pins the cumulative grant map as data). A sweep of every table at head (runtime roles, `PUBLIC`, `DELETE`/`TRUNCATE`/`TRIGGER`) would be a real B-ACC test, but it must classify every table, and the classification is an accepted decision I cannot derive. Is a head matrix owed to B-ACC, and who approves its table list?
5. **FIN-02 for 0019 to 0022.** *TV1: extend it inside B-ACC, reuse helpers, coordinate with the owners, no runtime change just for tests.* The head-wide test covers the `PUBLIC`, `TRUNCATE`, `TRIGGER`, `REFERENCES` and `DELETE` checks for the tables of 0019 to 0022 without editing their owners' test files. Original question:  Their tests use `has_column_privilege`, which includes inherited membership, but only 0023 now also checks `PUBLIC`, table-level `DELETE`/`TRUNCATE`/`TRIGGER` and the trigger function's ACL. Extending the same checks to 0019 to 0022 would modify tests owned by other deliveries. Should that be a later slice with the owners' agreement?
6. **Evidence record.** *TV1: PR-head CI is preparation and landing evidence only; final acceptance uses the exact integrated candidate or main, executed tests and the real JUnit, not a green check.* **Open:** the JUnit extraction for the candidate. Original question:  Which exact run should B-ACC cite: the PR head run now, or a post-merge exact-main run? The tracker says CI green alone is not acceptance.

## 7. Coverage by acceptance group (File14 groups at `752aa307`, as directed by TV1)

This table says what is covered natively **today**. Nothing here is accepted; a skip or a gap is not a pass. Group definitions are File14's, which this repository does not hold; the cells name the evidence, not a restatement of File14.

| Group | Meaning (tracker) | Covered natively now | Skipped or missing, and why |
|---|---|---|---|
| R02, R03 | FIFO, capacity, exactly-once admission | Phase 2 allocation and cancel races (section 3) | BACC-08, BACC-09: need B-ADMIT |
| R05 | Signed result, atomic effects | Phase 2 finalization tests (section 3), 0018 read grants | BACC-12: terminal obligations need B-SETTLE and C-ANCHOR |
| R06, R07 | Dispute, correction, lifetime reputation | 0016 schema tests, dispute read and reputation read tests | BACC-11: cutoff race and one correction need B-DIS and C-COMPARE |
| R08 | Retention, marker, hold, cleanup | 0015 purge tests | BACC-13: OPEN hold and restore need B-CLEAN |
| R12 | ACL, RBAC, oracle isolation | per-revision grant matrices, BACC-03, BACC-16 | per-column head matrix (Q4) |
| B01, B02 | Wallet, provider, escrow, admission, no unfunded bypass | 0021 and 0023 schema tests, BACC-02 to BACC-07 | BACC-10: version recheck under the Listing lock needs D-LIST and B-ADMIT; no admission path exists yet to prove "no unfunded bypass" |
| B05, B06 | Reconciliation, settlement, no double transfer | 0020 and 0022 schema and store tests | BACC-12: needs B-SETTLE and C-ANCHOR |
| S01 | Storage ownership, quota, pin-delete race, restore | 0019 and B-STORE tests, 0023 pin tests (BACC-07) | restore coordination needs B-CLEAN |

## 8. Landing packet for the independent native regression (revision 2)

Prepared for TV1 re-review. This is not an acceptance claim and B-ACC stays `NOT_RUN`.

| Item | Value |
|---|---|
| Base | `main@112a42ab4c17378986af63592a11f6910ec798ce` |
| Reviewed head | `afcf6dbb` (revision 1) |
| Revision 2 head and tree | recorded in the PR after the push; the exact head must then pass CI |
| Files | this document; `backend/tests/test_b_acc_native_acceptance_postgres.py`. No migration, grant, role or runtime change. |
| CI and JUnit | PR-head CI is preparation evidence only (Q6). The JUnit of the exact candidate has not been extracted. |

Finding to test mapping:

| Finding | Closed by |
|---|---|
| R288-01 (role matrix) | `test_fin02_the_api_holds_exactly_the_listed_columns_and_every_other_role_holds_nothing` and `test_fin02_the_server_refuses_every_group_login_and_stranger_other_than_the_api` use the full `RoleNames` set (API, Manager, provisioning, purge, Indexer, Relayer groups and logins, three recovery roles), create missing logins inside a rolled-back transaction so none is skipped, and judge every non-superuser role of the cluster. `OTHER_ROLES` is no longer used. |
| R288-02 (downgrade) | `assert_downgrade_refused_whole` compares revision, rows, relation and column ACLs, guard function text, trigger and constraint definitions and indexes before and after, and requires the guard's own refusal text; used by both FIN-01 tests. The pin case names `escrow_intents` because a pin needs its intent, so the guard meets that table first. |
| R288-03 (G3 wording) | Section 6 Q2 and the status line. |
| R288-04 (head-wide) | BACC-16 for the derivable part; the per-column matrix is Open under Q4. |

Remaining skips and dependencies: BACC-08, BACC-09, BACC-11 to BACC-13 (B-ADMIT, D-LIST, B-DIS, C-COMPARE, B-SETTLE, C-ANCHOR, B-CLEAN), BACC-14 and BACC-15. Source and test landing does not make B-ACC accepted.
