# P3A-01A — TV1 Phase 2 Baseline Evidence Ledger

- **Snapshot date:** 2026-12-08 (Asia/Saigon)
- **Task:** A-BASE / P3A-01A — Phase 2 baseline evidence ledger
- **Owner:** TV1
- **Status:** PARTIAL — latest main and exact CI, landed provider sources, and the #111 B9 E2E subflow are recorded; full Phase 2 closure and P3A-ACC-01 are not established.

## Scope and authority

This is the TV1 L0 evidence ledger for A-BASE. It records observed source and test evidence; it does not accept Phase 2, declare P3A-ACC-01 or PERF-736-V1 passed, change an accepted contract, authorize runtime activation, or make a landing decision. The selected Phase 3 MVP plan is the merged lean package in `docs/architecture/phases/phase3-mvp/README.md`; PR #95 remains an extended reference only. PR #111 and the Phase 2 acceptance matrix remain separate integration/acceptance boundaries.

Only this Markdown ledger is in the #142 diff. No application, backend, database, Solidity, ABI, dependency, CI workflow, or runtime code is changed. No public deployment or gate activation is authorized.

## Exact source revisions

| Source | Revision | Tree / status | Evidence |
|---|---|---|---|
| Latest accepted `main` | `a2bf38ce2b7efc56d5bab4f6d927af2b9f3069cc` | `6da1a26e2979a79a91034f661903eb5f541a9f81` | Includes merged #187; exact-main Compose CI is run [#48066015118](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/48066015118). |
| Lean MVP README and handoffs | #188 merge `f780c28675357fdc6fbe059232fc697a5971f6c4` | Merged to `main` | Selected lean MVP; preserves all mandatory requirements, contracts, acceptance groups and security/release obligations. |
| Shared Definition of Done | #190 merge `2933f9ac19be473eaab2a6ae12828f367cea762b` | Merged to `main`; document still labels itself DRAFT / TV1 REVIEW REQUIRED | Apply its evidence discipline; the merge does not mark deliveries accepted. |
| Delivery tracker | Issue [#189](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189) | OPEN; initial snapshot 0/46 | Tracker snapshot says IN_PROGRESS / NO_RUNTIME_AUTHORIZATION. Its line saying #188 is OPEN/Draft is stale; #188 is merged. |
| Extended reference | PR #95 at `752aa307357312ae92324584cfef30d7e3f7c9e0` | Reference only | Not modified or adopted as a competing implementation baseline. |
| PR #142 remote tip before this reconciliation | `402a4fb85ef2ae9696d3414b062c292c062813ee` | Tree `deea36e6b3f097f24fc482ab3ac23117762915a3` | Six-commit L0 PR; its prior description used an obsolete main baseline. |
| Ordinary merge of latest main into #142 branch | `022c12a384f1162c61bba6931ee6df9457e36a9a` | Tree `f1ab6cdc71e17e9887eef163f403c571454088ed`; parents `9d71f88375d700dfe664ba36b1f0c7fa42b91251` and `a2bf38ce2b7efc56d5bab4f6d927af2b9f3069cc` | Normal `ort` merge. Remote #142 tip was an ancestor; no rebase, reset or force-push. The subsequent ledger update remains a documentation-only commit on this branch. |

## R142-01..06 — evidence reconciliation

| Finding | Current evidence | Disposition |
|---|---|---|
| R142-01 — latest main and branch sync | `main@a2bf38c`, tree `6da1a26`; #142 branch includes it by ordinary merge `022c12a`, tree `f1ab6cd`. | PASS — history preserved; no force-push. |
| R142-02 — current Phase 3 plan | #188 is merged (lean MVP README/handoffs); #190 is merged (shared DoD); #189 is still open. #189's initial #188 status is stale. | PASS — use README/DoD on main and #189 as tracker; #95 is reference only. No contract or business acceptance changed. |
| R142-03 — actual latest-main CI | [Run #48066015118](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/48066015118) tested source `a2bf38c` / tree `6da1a26`: 9 jobs succeeded, including the required technical quality gate; only publish/deploy jobs were skipped. | PASS — general main regression evidence, not integrated Phase 2 acceptance. |
| R142-04 — landed Phase 2 providers | Main contains the Outbox/Result-Ingress, readiness/finalization, allocation/reconciliation, trusted-read/deadline, cleanup and D-19 provider/test work listed below. | LANDED — provider landing is not proof of composed production behavior or acceptance. |
| R142-05 — #111 B9 E2E | [Run #47907304101](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/47907304101) succeeded on source `2c1005886a190d50fb1cb0611fb2ff562f8a9d89`, base `b7a6fe4abe4f97271a2f36fb0dcfff182d1d0556`, tested merge `0ca6dc55619f41ee1c14c80a38a9bcc4c34e4e40`, tree `446aac5389dbd1d6067267fcc4967925db7a24b6`. The successful Five-service Compose job ran “Provisioned-signer Manager to Backend Finalization E2E.” | PASS — B9 subflow for this exact older-base trial only; it does not prove T16 or current-main integration. |
| R142-06 — remaining acceptance gates | #111 remains OPEN / Draft / HOLD; its latest recorded source is `2c10058`, based on `b7a6fe4`, before current `main@a2bf38c`. The Phase 2 acceptance matrix still records full T16 as NOT_RUN/BLOCKED. | BLOCKED — A-BASE stays PARTIAL; no Phase 2 or Phase 3 acceptance is claimed. |

The #111 Compose run above reports 8 applicable technical jobs successful with release/deploy jobs skipped. The separate [concurrency run #47907304176](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/47907304176) reports 370 tests in each of three rounds (1,110 total, no skip/fail/error). Those exact-PR checks do not retarget the trial to the newer `a2bf38c` main base.

## Landed Phase 2 providers and boundary

Current main contains the previously landed Phase 2 provider and native-test sources: #121/#123 cleanup ownership; #126/#130 Outbox and Result Ingress; #127/#128 readiness and Finalization/housekeeping; #131/#132 allocation reconciliation and TX-ALLOCATE; #133/#134/#138/#141 read/ownership follow-ups; #136/#137 trusted discovery and deadline reconciliation; #144/#146/#147 closeout and native allocation-race tests; plus #166 D-19 discovery/reconciliation, #168–#177 Gate B/key/UoW work, #180/#182/#183 provider/security/purge work, #184/#186/#187 fence and key-hardening work. The relevant merges are ancestors of `main@a2bf38c`.

Main CI #48066015118 exercised the current integrated main tree and passed. A component merge or green isolated provider suite does not establish that #111 wires all production ports, cleanup ownership, scheduler ordering, native-role behavior or restart/failure paths together. `manager_composition_incomplete` remains fail-closed until that composition is complete.

## Remaining Phase 2 / A-BASE gates

- **#111 / Phase 2 composition:** OPEN / Draft / HOLD. B9's provisioned-signer Manager→Backend→Finalization scenario passed in its exact CI run, but the PR's tested base predates current main. The passing subflow is not the full T16 flow.
- **Full Phase 2 E2E:** the acceptance matrix still records TV1-T16 as NOT_RUN / BLOCKED: a current compatible five-service run must exercise Listing → Submit → Allocate → signed receipt → Finalize → Job read with required native roles and composed ports.
- **Safety and recovery:** exact-head native PostgreSQL role/lock/race, committed restart, cleanup ownership, Gate A/B recovery and durable GA-6 rejection evidence remain required where the acceptance matrix marks them open. #111's Draft status is not waived by the B9 run.
- **Operational readiness:** approved production parameters and the six-run PERF-736-V1 campaign remain absent; candidate values or general CI are not acceptance.
- **Phase 3:** P3A-ACC-01 and integrated Phase 3 acceptance remain NOT_RUN. No tokenomics, ABI, settlement authority, deployment configuration or activation was inferred.

## TV1 ownership and dependencies

| Delivery | Owner | Status | Boundary |
|---|---|---|---|
| A-BASE / P3A-01A | TV1 | PARTIAL | This ledger records current main, CI, landed sources and exact #111 B9 subflow; full Phase 2 closure evidence remains outstanding. |
| A-RPC / A02A–A02C | TV1 | BLOCKED_CONTRACT | Requires TV3 accepted C01A ABI/config freeze; A02C also requires the C01B deployment contract. No ABI, chain ID, token configuration, version or manifest is guessed. |
| A-SUP / P3A-05A | TV1 | BLOCKED_IMPLEMENTATION | Depends on A-BASE and accepted lifecycle/capability contracts; reuse #111 only after its owner completes and acceptance gates permit integration. |
| A-RELAY / A-IDX | TV1 | BLOCKED_IMPLEMENTATION | Depend on A-RPC and accepted persistence/action/projection/signing/event boundaries. |
| A-RUN / A-COMP | TV1 | BLOCKED_IMPLEMENTATION | Depend on accepted A-RPC, TV2–TV5 contracts and implementations, complete Phase 2 composition and separate verification/activation gates. |
| A-UI | TV1 | PARTIAL | #163 is a landed UI foundation; full UI delivery still depends on accepted canonical data and route/runtime integration. |
| A-ADMIN | TV1 | BLOCKED_IMPLEMENTATION | Depends on A-IDX, A-OPS, A-UI and B-CLEAN. |
| A-OPS | TV1 | BLOCKED_IMPLEMENTATION | Depends on A-IDX, A-RELAY, A-RPC, A-SUP, B-S3 and C-TOKEN. |
| A-ACC / A-RC | TV1 | NOT_RUN / BLOCKED | Require integrated dependencies, complete acceptance evidence and exact RC/release gates. |
| C-ABI, C-TOKEN, C-FAUCET, C-ESCROW | TV3 | NOT_TV1_SCOPE | ABI/security freeze, Foundry/token, faucet and escrow/safe exits remain TV3-owned. |

## Next evidence needed

1. Agent C completes #111's missing production-port/composition work, synchronizes against compatible latest main, and supplies exact-head tests including the full required flow; do not change #111 from this ledger.
2. TV2–TV5 complete their remaining provider, cleanup, contract and acceptance evidence; TV1 refreshes the Phase 2 matrix only from exact compatible artifacts.
3. TV3 publishes accepted C01A and C01B before dependent A-RPC implementation. No speculative ABI/config choice is allowed.

**Decisions required from TV1:** NONE for this evidence update. A-BASE remains PARTIAL until the Phase 2 baseline and required acceptance are actually accepted.
