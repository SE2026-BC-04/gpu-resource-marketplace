# Phase 3 Task Ownership and Dependency Plan

**Version:** v0.3 / 2026-12-02
**Package revision:** FPC-D01..06 A remediation (2026-12-02); resulting exact revision pending TV1 re-review. Historical approval labels apply only to pinned texts.
**Owner:** TV1 — team lead
**Status:** DRAFT / TV1_TASK_V0.3_APPROVED_AT_37a3af56 / AC_ADD_01_APPROVED_AT_d55db49d / CODE_HOLD / DO_NOT_MERGE
**Evidence:** design only; graph structurally checked; all new application, migration, runtime, CI, security, load and acceptance tests NOT_RUN.
**Accepted design baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659), unchanged.
**Reviewed proposal:** PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`, 2026-12-02 Asia/Bangkok. TV1 explicitly accepted UI Design v0.2 and selected TA-D01..12 all A at that HEAD, no additional requirements. TV1 accepted v0.3 at PR #95 @ 37a3af5632bb6dd8f35d538e809d6c5c1a02c105 on 2026-12-02. Subsequent grouping/acceptance alignment requires revised-diff review; no independent human/stakeholder review inferred.

## 1. Purpose and decisions
30 work packages, 86 logical tasks (default 86 delivery PRs; 80-PR planning reference only), no task created or authorized by this document. Five owner packages are unchanged. This is a proposed execution plan after specialist design, not permission to change normative sources. [README](README.md), [Interfaces](PHASE3_INTERFACE_CONTRACTS.md), [Acceptance](PHASE3_ACCEPTANCE_CRITERIA.md), [Release](PHASE3_RELEASE_READINESS.md), [CR-P3-BLOCKCHAIN-01](../../../development/change-requests/CR-P3-BLOCKCHAIN-01.md), [Team Contribution Rules](../../../development/team-contribution-rules.md), [Change Control](../../../development/change-control.md) and [Inter-phase Change Control](../../../development/interphase-change-control.md) govern; do not silently change accepted behavior.

| ID | Selected A | Remaining proof |
|---|---|---|
| TA-D01 | retain 30 packages/86 tasks; split or combine only on separate specialist decision | owner scope/effort review; controlled grouping clarified by later AC-ADD-01 |
| TA-D02 | distinguish contract, implementation and runtime prerequisites; select 86-node/225-edge graph | actual accepted contracts/implementation and graph recheck on changes |
| TA-D03 | 17 topological layers and five reference waves; ready task may proceed without waiting for whole layer | owner availability, merge serialization, schedule |
| TA-D04 | parallel Phase2 and Phase3 design; accepted Phase2 closure before funded runtime; isolated slices only with own gate | exact dependency heads/trees and real execution proof |
| TA-D05 | one primary implementation owner per capability; TV2 migration lane, TV3 shared wallet and quote signer | agreed boundaries/ports and ACK |
| TA-D06 | RD-D01..04, publication before member docs, task from accepted main, no stacked/self-merge | applicable publication and per-task gates |
| TA-D07 | IF01..12 actual source/consumer ACK at exact revision, required actions/evidence; unresolved required action HOLD | real named ACKs |
| TA-D08 | L0/L1 >=1, L2/L3 >=2 independent humans; provisional task class, reclassify actual diff, prefer formal GitHub Approve | active ruleset and reviews |
| TA-D09 | domain reviewer routing; replace coauthors, TV1 no self-approve/merge | eligible actual reviewers and maintainer |
| TA-D10 | G4 verification and activation checkpoints, separate A05D test authorization, full E2E after composition, no activation without safe exits | explicit environment-scoped permission and integration safety proof |
| TA-D11 | retain owners, one primary implementation PR per person, review/handoff priority TV1/2, effort estimates before sprint | estimates and capacity |
| TA-D12 | test-first per slice, exact HEAD/base evidence and applicable CI; domain evidence consolidated A07C; no fake PASS | real tests and acceptance |

## 2. Ownership and packages
| Owner | Primary domain | Packages | Task PRs |
|---|---|---:|---:|
| TV1 | integration, chain gateway/indexer, process orchestration, shared UI/Admin/Explorer, CI/RC | 7 | 19 |
| TV2 | schema/UoW/roles, financial persistence, dispute/retention/storage and read SQL | 6 | 17 |
| TV3 | security/verifier, four Solidity contracts/ABI, wallet/quote signer, narrow compare | 5 | 16 |
| TV4 | FIFO policy, pricing/listings/provider/network and UI | 6 | 16 |
| TV5 | Simulator/Jobs, Client intent/attachment/evidence/dispute/report application and UI | 6 | 18 |
| Total | unchanged | 30 | 86 |

Package inventory and scope in specialist documents A–E. Exact package IDs below; third column preserves source summary/owner dependency, not a hard task edge.
| Package | Scope | Source notes |
|---|---|---|
| P3A-01 | Phase2 accepted baseline | accepted SHA/tree, migration/grants, ACK and execution/recovery E2E |
| P3A-02 | Chain RPC/config/manifest/local tooling | TV3 ABI, D02/03/16, IF03 |
| P3A-03 | Durable Relayer and nonce lanes | TV2 IF05, TV3 role/ABI |
| P3A-04 | Finalized Indexer and reorg recovery | TV2 event/projection/checkpoint, IF03/04/11 |
| P3A-05 | Runtime composition | accepted P2 and P3 source/consumer contracts, IF04/06/07/08/09/12 |
| P3A-06 | Foxism design system, shell, landing, Admin | File12 UI, IF10 role read model |
| P3A-07 | Observability, CI/CD, load/recovery/RC | integrated features, gates and exact tested artifacts |
| P3B-01 | Accepted baseline, original disputes/retention schema, grants/guards | all |
| P3B-02 | Dispute filing and scoped adjudication | TV3/5/1 |
| P3B-03 | Reputation correction and retention | TV1/3/4/5 |
| P3B-04 | Wallet/Provider/intent/escrow, chain persistence, admission and independent settlement/anchor | TV1/3/4/5 |
| P3B-05 | SeaweedFS compatibility, quota/manifests and artifact lifecycle | TV1/5 |
| P3B-06 | Integrated cleanup/restore and real-role/race acceptance | all |
| P3C-01 | threat model, ABI/role/manifest/toolchain specification | TV1/2/4/5 contract review |
| P3C-02 | token, bounded mint and escrow fund/bind/reclaim | IF01/02/03/04/05/11, TV2/4 |
| P3C-03 | EOA wallet, Provider Registry, commitment and anchor | IF01/06/11, TV2/5, accepted V1 |
| P3C-04 | dispute comparison, settlement and governance/recovery | IF07/08, TV2/1/5 |
| P3C-05 | contract and cross-system security acceptance | all accepted slices |
| P3D-01 | accepted Phase2 baseline and scheduler race/integration proof | TV1/2/5 |
| P3D-02 | catalog, search/filter, Listing management and Marketplace UI | TV1/2/5 |
| P3D-03 | exact FXTC pricing and quote eligibility/integration | TV2/3/5 |
| P3D-04 | Provider Registry readiness and Provider UI/dashboard | TV1/2/3 |
| P3D-05 | reputation and sanitized public network read model | TV1/2/3 |
| P3D-06 | browser, concurrency and performance handoff | all |
| P3E-01 | accepted Phase2 execution closure/regression | TV1/2/3/4 and Simulator |
| P3E-02 | Quote/Funding/Intent, abandon and admission | IF01/02/04/09/11, TV1/2/3/4 |
| P3E-03 | Job reads/cancel/refund, accepted evidence/anchor | IF04/06/08/10, TV1/2/3 |
| P3E-04 | private dual storage, immutable attachment and report | IF09 TV2, Maintenance |
| P3E-05 | dispute filing/status and settlement read flow | IF07/08 TV1/2/3 |
| P3E-06 | Client dashboard/history, browser and full acceptance | all |

## 3. Phase 2 closure and non-graph gates
Read-only observation 2026-12-02 main@8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5 (tree 5b6b2da9e5eadff54c8402c43293abf5e970e00c), not an accepted Phase2 closure or rebase.
| Owner | PR | Observed HEAD prefix | State / dependency |
|---|---|---|---|
| TV1 | #65 | 5fed7168a9e6 | OPEN draft; Inbox/finalization |
| TV1 | #86 | 035b5f95a78b | OPEN; scheduler lifecycle |
| TV1 | #87 | efd1b7dcb562 | OPEN; outbox executor |
| TV1 | #91 | f30b0a5c5a3b | OPEN; supervisor/executor |
| TV1 | #92 | 3ae754cce655 | OPEN; outbox lifecycle |
| TV2 | #70 | f4f9a5905bfa | MERGED; schema-only, not complete transactions |
| TV2 | #66 | 8e86dfff5574 | OPEN; discovery/cycle contract |
| TV3 | #72 | fb58642c9db1 | OPEN draft; pure V1 verifier |
| TV4 | #64 | b54480b90f84 | OPEN draft; FIFO |
| TV4 | #76 | 52d05effe6ac | OPEN draft; stacked TX-ALLOCATE contract |
| TV5 | #59 | 065518fcd023 | OPEN draft; callback |
| TV5 | #60 | 6eb520d8dd2b | OPEN draft; stacked dispatch/cache |
| TV5 | #73 | cbe12f1ab441 | OPEN draft; stacked Stage A test-only composition |
Nonexhaustive observed dependencies, recheck exact current SHA/tree/merge and accepted evidence or successors. A01A master closure ledger; B01A/D01A/E01A domain appendices, each links to shared exact baseline. No duplicate implementation or assumption that Phase2 CI-only/local proof means full Backend/Manager/PostgreSQL/Simulator accepted runtime. Reconcile #60/#73 after #58 merge and accepted parser/callback ownership. Preserve Phase2 signed V1, FIFO, TX-CANCEL, timeout, cache, recovery and DB role contracts. C03C/E03B require accepted V1 parser/verifier evidence, not #72 assumed merged. D01B/E01B require their accepted Phase2 domain integration. A05D funded composition requires actual complete Phase2 execution closure plus safe exit/retention/security/storage and all relevant accepted implementation dependencies. Independent isolated slices may proceed only after G1/G2 and explicit G3 for their accepted relevant dependencies; unrelated open P2 PR is not automatic global stop. No live funded runtime until all applicable closure and G4 gates. B05A actual pinned SeaweedFS compatibility, D15 exact privacy, reference capture/approved exception and font/dependency license review for UI, approved chain/ABI/roles and numeric calibration are external/non-graph conditions. No mainnet or real GPU.

## 4. Dependency model
Short IDs A01A = P3A-01A etc; letters A/B/C/D/E are TV1/2/3/4/5. Three classes of prerequisite:
- Contract: accepted exact ABI/DTO/DDL/port/test oracle, applicable source/consumer ACK and normative synchronization; does not require all consumer code or full runtime.
- Hard task predecessor: row below names predecessor task(s) whose relevant deliverable must be accepted on main before the dependent implementation branch begins. For docs predecessors, accepted reviewed artifact suffices as specified by publication/design policy. Transitive dependencies apply; a dash means no other Phase3 task predecessor, NOT code permission.
- Runtime: separate approved test environment, composition/migration/grants and appropriate G4 verification/activation prerequisites. Full acceptance cannot be required as a prerequisite to the authorized isolated verification that produces it.
The table is the selected task graph and controls planning order; specialist task rows retain scope and additional external contract/gate conditions, not implicit reverse implementation dependencies. If new or conflicting hard edges are found during specialist review, stop, record decision and recompute acyclicity/layers before authorization. Do not silently change accepted edges or weaken gates. Current graph: 86 unique nodes, 225 directed edges (predecessor -> task), no unknown IDs, no cycles. Task-level dependency order is necessary but not sufficient; owner WIP, shared-file/migration serialization, active reviews, P2/contract gates and environment permissions can further delay start. No invented effort estimates or dates.

## 5. Canonical task graph and review matrix
### TV1 — System Integration
Source: [PHASE3A_SYSTEM_INTEGRATION.md](PHASE3A_SYSTEM_INTEGRATION.md). Task scope and additional non-graph contract/gate conditions remain in specialist table.
| Task | Proposed branch | Hard task predecessors (short IDs) | Review candidate |
|---|---|---|---|
| P3A-01A | docs/p3a-01-baseline-evidence | — | L0 |
| P3A-02A | feat/p3a-02a-chain-config-manifest | C01A | L2 |
| P3A-02B | feat/p3a-02b-rpc-adapter | A02A | L2 |
| P3A-02C | feat/p3a-02c-anvil-local-profile | A02A, C01B | L2 |
| P3A-03A | feat/p3a-03a-chain-outbox-relayer | A02B, B04D | L2 |
| P3A-03B | feat/p3a-03b-nonce-reconciliation | A03A | L2 |
| P3A-04A | feat/p3a-04a-finalized-indexer | A02B, B04B | L2 |
| P3A-04B | feat/p3a-04b-reorg-recovery | A04A | L2 |
| P3A-05A | feat/p3a-05a-runtime-supervision | A01A | L2 |
| P3A-05B | feat/p3a-05b-admission-runtime | A03B, A04B, A05A, E02C, D03C | L3 |
| P3A-05C | feat/p3a-05c-adjudication-maintenance | A05A, B06A, C04A, C04B, E03B, E04C, E05B | L3 |
| P3A-05D | feat/p3a-05d-runtime-composition | A01A, A02C, A05B, A05C, A07A, A07B, C05A, C05B, D01B, E01B, E03A, C03A, C02B, C03D, C04C | L3 |
| P3A-06A | feat/p3a-06a-foxism-design-system | — | L1 |
| P3A-06B | feat/p3a-06b-app-shell-landing | A06A, A02A | L2 |
| P3A-06C | feat/p3a-06c-admin-dashboard | A06B, A07A, A04B, B06A | L2 |
| P3A-07A | feat/p3a-07a-observability | A05A, A04A | L2 |
| P3A-07B | ci/p3a-07b-integrated-pipeline | A02C, A07A, B05A, C01B, A03B, A04B | L2 |
| P3A-07C | test/p3a-07c-load-recovery | A05D, A06C, A07B, B06B, C05C, D06C, E06B | L1* |
| P3A-07D | chore/p3a-07d-release-candidate | A07C | L2 |

### TV2 — Database & Storage
Source: [PHASE3B_DATABASE_STORAGE.md](PHASE3B_DATABASE_STORAGE.md). Task scope and additional non-graph contract/gate conditions remain in specialist table.
| Task | Proposed branch | Hard task predecessors (short IDs) | Review candidate |
|---|---|---|---|
| P3B-01A | docs/p3b-01-baseline-evidence | — | L0 |
| P3B-01B | feat/p3b-01b-dispute-schema | B01A | L2 |
| P3B-01C | feat/p3b-01c-dispute-grants-guards | B01B | L2 |
| P3B-02A | feat/p3b-02a-open-dispute-tx | B01C | L2 |
| P3B-03A | feat/p3b-03a-reputation-correction | B01C | L2 |
| P3B-02B | feat/p3b-02b-scoped-adjudication | B02A, B03A, C04A | L2 |
| P3B-03B | feat/p3b-03b-retention-policy | B02B, B03A | L2 |
| P3B-04A | feat/p3b-04a-wallet-provider-db | B01A, C01A | L3 |
| P3B-04B | feat/p3b-04b-chain-projection-schema | B04A, C01A | L3 |
| P3B-04D | feat/p3b-04d-action-nonce-persistence | B04B | L3 |
| P3B-05A | test/p3b-05a-seaweedfs-compatibility | — | L1* |
| P3B-05B | feat/p3b-05b-storage-quota-manifest | B05A | L3 |
| P3B-05C | feat/p3b-05c-artifact-lifecycle | B05B | L2 |
| P3B-04C | feat/p3b-04c-funded-admission-tx | B04A, B04B, B04D, B05C, D03A | L3 |
| P3B-04E | feat/p3b-04e-settlement-anchor-db | B02B, B03A, B04C, B04D, C03C | L3 |
| P3B-06A | feat/p3b-06a-cleanup-restore | B03B, B04E, B05C | L2 |
| P3B-06B | test/p3b-06b-db-role-race-acceptance | A05D, B06A, C04C, D03C, E02C, E03A, E04C | L1* |

### TV3 — Security & Blockchain
Source: [PHASE3C_SECURITY_BLOCKCHAIN.md](PHASE3C_SECURITY_BLOCKCHAIN.md). Task scope and additional non-graph contract/gate conditions remain in specialist table.
| Task | Proposed branch | Hard task predecessors (short IDs) | Review candidate |
|---|---|---|---|
| P3C-01A | docs/p3c-01a-security-abi | — | L3 |
| P3C-01B | feat/p3c-01b-foundry-foundation | C01A | L2 |
| P3C-02A | feat/p3c-02a-compute-token | C01B | L3 |
| P3C-02B | feat/p3c-02b-bounded-faucet | C02A, B04A, B04D | L3 |
| P3C-03A | feat/p3c-03a-wallet-binding | B04A, C01A | L2 |
| P3C-03B | feat/p3c-03b-provider-registry | C01B | L3 |
| P3C-02C | feat/p3c-02c-eip712-escrow-fund | C02A, C03B, D03A | L3 |
| P3C-02D | feat/p3c-02d-escrow-bind-reclaim | C02C | L2 |
| P3C-03C | feat/p3c-03c-result-commitment | C01A | L2 |
| P3C-03D | feat/p3c-03d-result-anchor | C03C, C01B | L3 |
| P3C-04A | feat/p3c-04a-dispute-comparison | B01C, C01A | L2 |
| P3C-04B | feat/p3c-04b-escrow-settlement | C02D | L2 |
| P3C-04C | feat/p3c-04c-role-recovery-policy | C02B, C03B, C03D, C04B | L2 |
| P3C-05A | test/p3c-05a-abi-golden-vectors | C02D, C03D, C03A, C04B, C02B, B04C, D03A | L1* |
| P3C-05B | test/p3c-05b-contract-invariants | C04C | L1* |
| P3C-05C | test/p3c-05c-chain-security-integration | A05D, C05A, C05B, E02C, E03B, B04E | L1* |

### TV4 — Marketplace & Resource
Source: [PHASE3D_MARKETPLACE_RESOURCE.md](PHASE3D_MARKETPLACE_RESOURCE.md). Task scope and additional non-graph contract/gate conditions remain in specialist table.
| Task | Proposed branch | Hard task predecessors (short IDs) | Review candidate |
|---|---|---|---|
| P3D-01A | docs/p3d-01a-baseline-evidence | — | L0 |
| P3D-01B | test/p3d-01b-scheduler-policy-integration | D01A | L1 |
| P3D-03A | feat/p3d-03a-exact-pricing-policy | C01A | L1 |
| P3D-04A | feat/p3d-04a-provider-readiness | A04A, C03A, B04A, C03B | L2 |
| P3D-05A | feat/p3d-05a-reputation-read-model | B03A | L1 |
| P3D-02A | feat/p3d-02a-marketplace-catalog | D03A, D04A, D05A, B04C | L1 |
| P3D-02B | feat/p3d-02b-versioned-listing-management | D03A, B04C | L2 |
| P3D-03B | feat/p3d-03b-quote-eligibility-policy | D03A, D04A, B04C | L2 |
| P3D-03C | feat/p3d-03c-funded-quote-integration | D03B, D02B, C02D, C03A | L2 |
| P3D-02C | feat/p3d-02c-marketplace-ui | D02A, D02B, A06B, D03C | L1 |
| P3D-04B | feat/p3d-04b-provider-resource-ui | D02B, D04A, A06B | L1 |
| P3D-04C | feat/p3d-04c-provider-dashboard | D04B, D05A, E03A, A04B | L1 |
| P3D-05B | feat/p3d-05b-public-network-overview | A06B, D04A, D05A, B04B | L2 |
| P3D-06A | test/p3d-06a-browser-acceptance | D02C, D04C, D05B, A05D, E02D | L1 |
| P3D-06B | test/p3d-06b-funded-listing-races | D01B, D02B, D03C, D04A, A05D, E02C | L1* |
| P3D-06C | test/p3d-06c-marketplace-performance-handoff | D06A, D06B | L1 |

### TV5 — Jobs & Worker
Source: [PHASE3E_JOBS_WORKER.md](PHASE3E_JOBS_WORKER.md). Task scope and additional non-graph contract/gate conditions remain in specialist table.
| Task | Proposed branch | Hard task predecessors (short IDs) | Review candidate |
|---|---|---|---|
| P3E-01A | docs/p3e-01a-baseline-evidence | — | L0 |
| P3E-01B | test/p3e-01b-execution-regression | E01A | L1* |
| P3E-04A | feat/p3e-04a-storage-client-ports | B05B | L1 |
| P3E-04B | feat/p3e-04b-immutable-job-attachment | E04A, B05C | L2 |
| P3E-02A | feat/p3e-02a-quote-intent-api | D03C, B04C, C03A, E04B | L2 |
| P3E-02B | feat/p3e-02b-funding-projections | E02A, A04B | L2 |
| P3E-02C | feat/p3e-02c-funded-admission-handoff | E02A, E02B, E04B, B04C | L2 |
| P3E-02D | feat/p3e-02d-client-funding-ui | E02C, C03A, A06B | L2 |
| P3E-03A | feat/p3e-03a-job-read-cancel-refund | E02C, B04E | L2 |
| P3E-03B | feat/p3e-03b-accepted-evidence-handoff | E01B, B04E, C03C | L2 |
| P3E-04C | feat/p3e-04c-synthetic-result-artifact | E03B, E04B | L2 |
| P3E-03C | feat/p3e-03c-job-lifecycle-ui | E03A, E03B, E04C, A06B | L1 |
| P3E-04D | feat/p3e-04d-client-storage-ui | E04C, A06B | L1 |
| P3E-05A | feat/p3e-05a-dispute-filing-api | B02A | L2 |
| P3E-05B | feat/p3e-05b-dispute-settlement-projections | E05A, B02B, B04E, C04B, A04B | L2 |
| P3E-05C | feat/p3e-05c-dispute-ui | E05B, E03C | L1 |
| P3E-06A | feat/p3e-06a-client-dashboard-history | E02D, E03C, E04D, E05C, A06B | L1 |
| P3E-06B | test/p3e-06b-integrated-client-acceptance | E06A, A05D | L1* |
L0/L1/L2/L3 are provisional classifications of the selected scope, actual diff and active policy govern. L1* = L1 if purely tests/evidence within accepted contract, with planned additional independent second reviewer for important safety/integration evidence; not permission to change oracle or lower L2/L3. The whole scope CR is L3; L3 risk candidates require the already approved/synchronized scope decision and any new stakeholder decision if actual change exceeds it. A07D additionally requires G5 acceptance/release gates; treat A07D as assembling the exact RC candidate and evidence, not circularly requiring its own final sign-off before preparation. Publication/release sign-off follows actual artifact review.

## 6. Structural verification and sequencing
Topological sort: repeatedly remove all nodes with zero remaining predecessors; all 86 visited, 0 missing/duplicate/unknown nodes, no residual cycle; 225 edges, 17 layers. One maximum-length path by number of tasks ending A07D: C01A -> A02A -> A02B -> A04A -> D04A -> D03B -> D03C -> E02A -> E02B -> E02C -> E03A -> E03C -> E05C -> E06A -> E06B -> A07C -> A07D. Not duration-weighted CPM; effort and resource availability unknown. Do not claim calendar critical path or completion forecast.
| Layer | Tasks | Count | Wave |
|---|---|---:|---|
| 1 | A01A, A06A, B01A, B05A, C01A, D01A, E01A | 7 | W1 |
| 2 | A02A, A05A, B01B, B04A, B05B, C01B, C03C, D01B, D03A, E01B | 10 | W1 |
| 3 | A02B, A02C, A06B, B01C, B04B, B05C, C02A, C03A, C03B, C03D, E04A | 11 | W1 |
| 4 | A04A, B02A, B03A, B04D, C02C, C04A, E04B | 7 | W2 |
| 5 | A03A, A04B, A07A, B02B, B04C, C02B, C02D, D04A, D05A, E05A | 10 | W2 |
| 6 | A03B, B03B, B04E, C04B, D02A, D02B, D03B, D05B | 8 | W2 |
| 7 | A07B, B06A, C04C, C05A, D03C, D04B, E03B, E05B | 8 | W3 |
| 8 | A06C, C05B, D02C, E02A, E04C | 5 | W3 |
| 9 | A05C, E02B, E04D | 3 | W3 |
| 10 | E02C | 1 | W3 |
| 11 | A05B, E02D, E03A | 3 | W3 |
| 12 | A05D, D04C, E03C | 3 | W4 |
| 13 | B06B, C05C, D06A, D06B, E05C | 5 | W4 |
| 14 | D06C, E06A | 2 | W4 |
| 15 | E06B | 1 | W4 |
| 16 | A07C | 1 | W5 |
| 17 | A07D | 1 | W5 |
W1 foundation layers1–3; W2 core4–6; W3 feature integration7–11; W4 system integration12–15; W5 release16–17. Reference groups, not timeboxed sprints or mandatory full-layer barriers. Ready tasks can advance whenever their actual prerequisites and authorization close. Do not create all 86 branches at once. Five owners, one primary active implementation PR/person, docs and independent review alongside; migration-writing PRs share TV2 one lane and recompute parent/upgrade proof on accepted main before next mutation. Acyclic graph does not itself model resource serialization. Prefer early C01A ABI, B01A/01B schema, B05A compatibility, A06A design system and Phase2 closure, subject to their respective gates. Four docs baseline tasks and C01A are docs deliverables, not implementation permission. Specialist contract documentation may be completed/reviewed before G3 without circular dependence on itself.

```mermaid
flowchart TD
 P[Accepted relevant Phase2 evidence] --> B[TV2 schema and transactions]
 P --> S[TV1 supervision]
 C[TV3 ABI specification] --> B
 C --> R[Chain config and RPC]
 C --> T[Smart Contracts]
 B --> G[Gateway and Indexer]
 R --> G
 T --> Q[TV4 pricing and readiness]
 B --> Q
 G --> Q
 B --> ST[Private storage ports]
 Q --> J[TV5 Intent and funded handoff]
 ST --> J
 G --> J
 B --> E[Evidence and dispute handoffs]
 T --> E
 J --> X[A05D authorized composition verification]
 E --> X
 G --> X
 S --> X
 UI[Design system and shell] --> F[Feature UI]
 J --> F
 E --> F
 X --> V[Domain E2E in authorized verification scope]
 F --> V
 V --> K{Applicable activation evidence complete?}
 K -->|No| HOLD[HOLD]
 K -->|Yes| ACT[Separate G4 activation decision]
 ACT --> L[A07C integrated acceptance and rehearsal]
 L --> RC[A07D exact RC candidate]
 RC --> G5[G5 final sign-off]
 G5 --> DEP[Phase4 G6 deployment only]
```
Package-level illustration; exact task edges are section 5. Independent paths may overlap; no graph edge grants live authority.

## 7. Single ownership and overlap resolution
| Capability | Primary implementation | Handoff / consuming scope |
|---|---|---|
| FIFO | TV4 D01B / accepted P2 policy | TV2 allocation TX, TV1 scheduler loop |
| Price/quote eligibility | TV4 D03A/B/C | TV2 immutable version/snapshot UoW, TV5 E02A orchestration, TV3 signer |
| Funded admission | TV2 B04C | TV5 E02C application port, TV1 A05B durable loop |
| Escrow state | TV3 C02C/D/C04B | TV2 B04E decision, TV1 A03A/B relay, TV5 projections |
| Wallet and quote signer | TV3 C03A shared backend proof + frontend adapter; C02C EIP712 signer/typed contract | TV2 B04A/D persistence; TV4/5 reuse, never a second signer/adapter |
| V1 verification and commitment | TV3 accepted V1 + C03C/D | TV5 producer/transport and E03B proof view, TV2 B04E atomic obligation, TV1 gateway |
| Terminal/reputation | TV2 B04E/03A + accepted Phase2 TX | TV1 sole finalizer orchestration, TV3 verdict, TV5 handoff |
| Scoped dispute | TV3 C04A comparison capability, TV2 B02A/B/03A resolution UoW | TV5 E05A/B/C filing/read/UI, TV1 A05C loop; no alternate resolver |
| Storage | TV2 B05A/B/C, B06A | TV5 E04A/B ports and preparation, A05C maintenance |
| Synthetic report | TV5 E04C permitted report materialization | TV2 B04E/05C durable descriptor/manifest, TV1 A05C bounded work scheduling |
| Read SQL and projections | TV2 B03A/B04A/B/C/E/B05B/C/B06A, TV1 canonical/telemetry source | TV4/5/1 role-safe API and UI; exact query ownership freeze |
| Public Explorer | TV1 A06B | TV3 approved manifest and privacy, TV4 network aggregates, TV5 private history |
| Shared UI | TV1 A06A/B | TV4/5 feature UI, TV3 wallet adapter |
| Integrated CI/load | TV1 A07B/C | TV2/3/4/5 domain evidence; no competing release benchmark |
A01A master baseline with B01A/D01A/E01A domain evidence only. TV2 single migration owner: serialize schema changes even if graph-independent; no competing Alembic heads or duplicate tables/constraints. Reconcile accepted P2 migrations before expansion. TV3 C03A includes one shared web3 adapter consumed by TV1/4/5; C02C owns offchain EIP712 quote signer and exact fund contract under review, signing outside locks and no arbitrary signer methods. D03C exposes pricing/eligibility port, E02A composes Intent; neither duplicates sign or DB ownership. C04A can implement reviewed narrow capability against accepted guards B01C, B02B composes afterward; no dependency on complete resolution runtime. B04C consumes D03A pure policy, D02B consumes B04C versioned persistence, not reverse.
Scope risk A05D, B04C/E, C02C and E02C review actual effort/testability; retain 86 tasks until separately approved split/merge. Do not split atomic changes into incompatible main commits. Handoff source code can be dormant until activation gates; no unsafe partial writers. Exact signer/role/port and shared-file ownership must be acknowledged in specialist review.

## 8. Governance, branch and review procedure
```mermaid
flowchart TD
 A[TV1 all 15 initial docs] --> PUB[Separate PUB approval and independent merge]
 PUB --> M[Specialist docs from updated main]
 M --> N[Specialist review and stakeholder scope acceptance]
 N --> S[Approved normative sync CR-D04]
 S --> G[Applicable G1 and G2 closed]
 G --> T[Task-specific G3 authorization]
 T --> B[One branch from accepted main]
 B --> P[Test-first Draft PR]
 P --> R[Review, fixes, ACK, actual CI]
 R --> H{Current diff and all gates pass?}
 H -->|No| HOLD[HOLD]
 H -->|Yes| I[Separate merge decision]
 I --> J[Independent maintainer merge]
 J --> K[Post-merge verification and accepted SHA]
 K --> D[Dependent task eligible]
```
RD-D01..03 unchanged; RD-D04 default clarified by later AC-ADD-01. #95 publication only after full initial review, applicable L3 stakeholder/source/consumer/independent reviews and CI, explicit separate merge decision by eligible non-author maintainer. No stacked specialist docs before publication. Proposal is not normative acceptance or code authorization. Complete specialist review and actual L3 acceptance then approved normative sync and applicable independent review/ACK before implementation. If publication itself requires earlier stakeholder decision/ACK, obtain it before publication; later final scope/contract review still required. No direct push/force push or self-approve/self-merge.
Default one task / one branch / one PR, or separately approved coherent task group under AC-ADD-01, from latest accepted main; every task ID, Muc tieu/Quy trinh thuc hien, exact base/dependency SHA and affected paths, FR/NFR/ADR/API/DB/test IDs, prior authorization, test-first, actual commands/logs/results, impact/ACK, unresolved actions. Use branch names in section5; CI-only verification branches explicitly DO_NOT_MERGE and separate authorization. Fix findings in same PR; re-review latest diff after new commit, run affected tests on current HEAD and compatible main base/trial merge, no stale approvals. Separate explicit merge decision and independent eligible maintainer. After merge verify exact merge SHA/tree, applicable main CI and dependent baseline; stop downstream if unexpected failure. No test-only branch used as accepted implementation. No automatic permission from topological readiness or planning review.
| Level | Scope | Minimum independent humans | Prior decision |
|---|---|---:|---|
| L0 | non-normative docs, no contract change | 1 | authorized docs |
| L1 | implementation/test within accepted contract | 1 | task-specific code authorization |
| L2 | normative design/compatibility, risk-sensitive security/lock/auth/retention/capacity/deadline | 2 | team-lead recorded decision, impact/sync |
| L3 | scope/architecture expansion | 2 | stakeholder/owner decision and synchronized normative baseline |
Risk overrides label; L1* second reviewer planned as above. Owner direction, source/consumer ACK and actual independent PR review distinct, none replaces another. AI review is advisory, not independent human approval. On observed main, team-contribution-rules.md and change-control.md headers still describe v1.1 as proposed amendment; reconcile active policy/branch rules before relying on comment-only approval. Prefer formal submitted GitHub Approve against latest diff; no bypass of required technical rule, no branch protection or permission change here. Actual reviewer eligibility verified at review time.
| Author | L1 default | L2/L3 default | Domain routing override |
|---|---|---|---|
| TV1 | TV2 or TV3 | TV2 + TV3 | TV4 scheduler/UI, TV5 execution/client |
| TV2 | TV1 or TV3 | TV1 + TV3 | affected TV4/5 transaction consumers |
| TV3 | TV1 or TV2 | TV1 + TV2 | affected TV4/5 wallet/proof/quote |
| TV4 | TV5 or TV2 | TV1 + TV2 | TV3 financial readiness/ABI |
| TV5 | TV4 or TV2 | TV2 + TV3 | TV1 callback/runtime ownership |
Defaults not fixed assignments; choose qualified independent humans, replace any author/coauthor, include actual impacted consumer ACKs even if not selected PR reviewers. TV1 PR merge only by another eligible maintainer with permission and separate approval; TV2/3/4/5 PRs may merge by TV1 or other eligible non-author maintainer only after gates. No actual account approval, delegation, settings or merge granted.

## 9. Cross-owner ACK matrix
| Interface | Source | Actual affected consumer candidates | Contract |
|---|---|---|---|
| IF01 | TV3 | TV2/5/4/1 | wallet, faucet, gas |
| IF02 | TV4/5 | TV2/3/1 | quote/intent/pricing |
| IF03 | TV3 | TV1/2/4/5 | ABI/manifest/events |
| IF04 | TV1 | TV2/5/4/3 | finality and admission |
| IF05 | TV2 | TV1/3 | durable action/nonce |
| IF06 | TV3/5 | TV2/1 | accepted evidence/anchor |
| IF07 | TV5 | TV2/3/1 | dispute/scoped adjudication |
| IF08 | TV2/3 | TV1/4/5 | effective settlement |
| IF09 | TV2 | TV5/4/1 | storage/quota/manifest |
| IF10 | TV1/2 | TV4/5/3 | role read model |
| IF11 | TV3 | TV1/4/2/5 | Provider readiness |
| IF12 | TV1 | TV2/3/4/5 | runtime lifecycle |
All concrete source/consumer ACKs PENDING. Each task confirms actual source and all impacted consumers; do not omit impacted owner not listed in candidate row, do not require unrelated owner by rote. Record named source/consumer, task/PR, exact reviewed base/HEAD and contract version, NO_IMPACT/POTENTIAL_IMPACT/CONFIRMED_IMPACT rationale, affected FR/NFR/ADR/API/DB/tests, verification command/status/evidence, ACK_COMPATIBLE / ACK_WITH_ACTIONS / REJECTED/BLOCKED, action owner/date/closure condition and real comment link. Source confirms compatibility/migration; consumer tests boundary. ACK_WITH_ACTIONS does not remove HOLD for unresolved required action absent accepted verifiable transition per policy. Rejected/blocked keeps gate; renewed ACK for affected revised contract/diff. Do not claim CLOSED without actual evidence and applicable independent reviews.

## 10. Gate ledger and test-first evidence
| Gate | Required | Status |
|---|---|---|
| G0 DESIGN_AUTHORIZED | initial docs only | AUTHORIZED design only |
| PUB | all 15 TV1 reviews, applicable stakeholder/source/consumer/human/CI and separately approved non-author merge of proposal #95 | HOLD |
| G1 DESIGN_SCOPE | specialist review, stakeholder acceptance, reviewed normative synchronization | PENDING |
| G2 CROSS_OWNER | actual source/consumer ACK and applicable independent humans | PENDING |
| G3 CODE_AUTHORIZED | G1/G2 and accepted relevant dependencies, explicit task permission | HOLD |
| G4 RUNTIME_INTEGRATION | separate verification/activation checkpoints below | HOLD |
| G5 RELEASE_ACCEPTANCE | all acceptance and G-RC1..8, exact RC artifact/evidence and sign-off | HOLD |
| G6 DEPLOYMENT | Phase4 exact accepted RC, approved target and deployment permission | HOLD |
G4 verification: separately authorized A05D composition and isolated integration tests on specified disposable/local or separately approved environment, accepted merged prerequisites, correct migrations/grants/manifest, bounded runtime and complete applicable safe exits. Default runtime stays disabled; test configuration may exercise actual funded path on permitted test chain only under scoped permission with necessary safety guards and isolation. No public/release activation, mainnet, real GPU or unapproved Sepolia deployment. Local test evidence must not be represented as public integration. G4 activation: separate explicit decision for the intended runtime/environment after applicable integration/safety evidence and accepted contracts/safe exits, recovery/hold and cutover prerequisites; release/public exposure still needs G5/G6. Full B06B/C05C/D06A/B/E06B domain E2E follows authorized A05D composition, not prerequisite of the isolated verification needed to produce it. No activation based solely on graph completion or green isolated suite; any unsafe/unknown finance remains held. G4 checkpoints do not add gate IDs or weaken README/P2 gates. C05C public testnet rehearsal requires separately authorized environment and current availability; no public load.
Test-first in each slice: state expected behavior and negative/race/security oracle, reproduce failure or missing behavior, implement minimal authorized change, run targeted regression and applicable full suite, evidence exact head/base/tree/test environment and reviewer. Real PostgreSQL roles/transactions, actual compatible storage and actual local chain when required; no mock-only safety claim, fake DB funding, fake finality or unreviewed assertion weakening. CI-only evidence not runtime permission. Domain acceptance B06B/C05C/D06A/B/C/E06B plus TV1 UI/integration/ops evidence feed A07C integrated load/recovery/security/restore, preserving separate domain test IDs and independent review. A07B extends existing primary workflow, no duplicated foundation workflow. 736 VUs baseline unchanged and separate canonical-funded profile; 202 not successful admission, funding E2E separately; no fabricated PASS. New tests NOT_RUN. A07D assembles immutable RC manifest, final G5 release sign-off only against exact evidence; Phase4 deployment only.

## 11. Capacity and sprint planning
Task share: TV1 19/86 (22.1%), TV2 17/86 (19.8%), TV3 16/86 (18.6%), TV4 16/86 (18.6%), TV5 18/86 (20.9%). Average17.2, range3; not equal effort. TV1 high implementation/very high integration and review burden; TV2 very high DB/storage/transaction and review burden; TV3 high/very high financial/security risk; TV4 high feature and domain test work; TV5 very high execution/client/storage integration work. No measured person-days or promised schedule. One primary implementation PR per owner at a time; reserve capacity for reviews/handoffs; docs and independent review may proceed in parallel. Prioritize TV2 persistence and TV3 ABI early, protect TV1 integration/review capacity. TV4/5 may assist domain tests/fixtures/read-model verification without taking over schema ownership. Before sprint each owner estimates effort, external blockers, risk/affected paths, review capacity and ready dependencies; team lead revises scheduling based on actual evidence. No ownership reassignment or task split without recorded decision.

## 12. Findings ledger
| Finding | Design response | Remaining action |
|---|---|---|
| TA-P1-01 | C01A contract before B04A/B and contract code; no TV2/3 mutual full implementation wait | actual frozen ABI/DDL/ACK |
| TA-P1-02 | D03C pricing/eligibility port before E02A Intent; signer TV3 | exact quote port and integration tests |
| TA-P1-03 | D03A pure pricing before B04C persistence before D02B versioned Listing | schema/UoW/version tests |
| TA-P1-04 | E02C handoff -> A05B -> A05D -> E06B | scoped activation and real integration |
| TA-P1-05 | C04A narrow compare after B01C, then B02B resolution | role/race proof |
| TA-P1-06 | isolate slice tests, G4 verification before full domain E2E, safe activation separate | explicit environment decision/evidence |
| TA-P1-07 | C05A/B isolated vectors/invariants, C05C after composition | real contract evidence |
| TA-P1-08 | A07B pipeline for accepted testable slices before A05D; integrated tests later | CI configuration/evidence |
| TA-P2-01 | A01A master ledger and domain appendices | exact P2 SHA/tree acceptance |
| TA-P2-02 | TV2 migration lane, current parent/reuse | actual migration serialization/proof |
| TA-P2-03 | C03A owns shared wallet adapter, E02D consumes | dependency/connector/ABI review |
| TA-P2-04 | C02C TV3 quote signer, D03C/E02A not duplicates | signing boundary/typed vectors |
| TA-P2-05 | TV2 read SQL ownership, source/consumer APIs/projections | actual read-port/ACL/telemetry contracts |
| TA-P2-06 | domain tests feed one A07C integrated benchmark | File14 actual test allocation |
| TA-P2-07 | review large slices without unapproved split | owner effort/scope estimates |
All 15 findings addressed at design level; 8 circular-dependency risks, not 8 proven code cycles. Graph structurally validated only. Governance v1.1 header ambiguity remains a policy verification action, formal Approve preferred. Specialist contract revisions may change graph with separate decision. No runtime/safety tests or actual ACKs closed.

## 13. Historical alignment record
The following retained sections record prior decisions at their original reviewed revisions. Their earlier pending-review wording and historical task estimates are not current gate status; sections1–12 and the latest ledger govern current planning.
## Requirements alignment
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
TV1 funded benchmark/gateway/independent chain retry; TV2 cutover, minimal D15 records and artifact/quota; TV3 bounded faucet/test gas, mandatory Provider reference/anchor, escrow/security; TV4 exact listing price/Provider readiness; TV5 opaque attachments, funded admission, status/history UI. Coordinate shared handoffs; no new task authorization or finalized assignment implied.

## Technical alignment
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
TV1 isolated gateway/finality, Anvil+Sepolia manifest, Foxism shell and release; TV2 SeaweedFS S3 compatibility, scoped DB roles/retention/migration/quotas; TV3 four Solidity contracts, ERC-20/faucet, EOA, D12 and commitment; TV4 price/readiness/Provider UI; TV5 funded saga/artifacts/client status. Ownership and dependencies subject to File13 review; no task authorization.

## Interface alignment
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
Keep 12 IDs; TV1 coordinates actual source/consumer ACKs and IF03/04/05/12 runtime/finality; TV2 global lock order/transaction, durable identity and storage; TV3 EIP-712/EOA/faucet/ABI/security; TV4 quote price/Provider version; TV5 separate admission, receipt/anchor and dispute/UI integration. Cross-owner dependencies and test cases reviewed before coding, no task assigned or authorized by this alignment.

## Phase 3A alignment — File13 detailed assignment pending
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
Retain seven packages P3A-01..07 and exactly 19 candidate TV1 task rows in Phase3A v0.2 §9 (01A; 02A/B/C; 03A/B; 04A/B; 05A/B/C/D; 06A/B/C; 07A/B/C/D). Pin accepted P2 dependencies before runtime; isolated RPC/local tooling and UI only after own approved dependencies and task gate; 03A no live send before signed-before-broadcast 03B, 04A no admission before reorg proof 04B, 05D full integration separately gated. Four new process boundaries, TV2 UoW/grants/lock matrix, TV3 ABI/roles, TV4 readiness, TV5 intent/receipt; candidate sizing subject to ACK. Extend existing ci-cd.yml, #97 CD design reviewed extension not a deployment grant. No branch created, no task coding authorization.

## Phase 3B alignment — File13 detailed assignment pending
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
Six packages P3B-01..06 and 17 candidate task rows in Phase3B v0.2 §9: 01A/B/C,02A,03A,02B,03B,04A/B/D,05A/B/C,04C/E,06A/B. Dependency order not suffix order. 04A mint persistence does not enable delivery before 04D; 04C no funded activation before 04E and integration, 03B no expanded purge before 04E/06A. Independent real-role port tests before full runtime avoid circular dependency; 05A separate compatibility test gate. 36 candidate tables, full lock graph/DDL/grants and D15 stakeholder exception pending. Default one task/branch/PR (or approved coherent group under AC-ADD-01) with test-first/ACK, no authorization.

## Phase 3C alignment — File13 detailed assignment pending
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
Five packages P3C-01..05 and 16 candidate task rows in Phase3C v0.2 §12: 01A/B,02A/B,03A/B,02C/D,03C/D,04A/B/C,05A/B/C. Test-first role guards and local vectors in each slice, no partial live escrow/claim activation before complete exits/recovery and separately approved runtime gate. Independent harnesses avoid circular TV1/2/3 implementation dependency; exact ABI/manifest/vectors ACK before consumers. Foundry calibration, 4 contracts, no extra core contract. No branch or coding permission.

## Phase 3D alignment — File13 detailed assignment pending
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
Six packages P3D-01..06 and 16 candidate task rows in Phase3D v0.2 §12: 01A/B,03A,04A,05A,02A/B,03B/C,02C,04B/C,05B,06A/B/C. Dependency order not suffix order; 01A accepted P2 closure, 02B versioned UoW before live quote integration, no activation until escrow exits/DB cutover and runtime gates. Pure policies and TV2 ports independently test accepted contracts, avoid circular dependencies; 06C handoff benchmark, 06A/B do not replace test-first. TV1/2/3/4 totals 19+17+16+16=68 logical tasks at that historical review checkpoint; TV5/File13 pending. No task/branch/coding authority.

## Phase 3E alignment — File13 detailed assignment pending
TV1 accepted Phase 3D v0.2 and selected P3E-D01..12 option A on 2026-12-01 at PR #95 @ `27d0d218ac30fc056efaa179cd087b2d7fb17c53`. See [Phase 3E v0.2](PHASE3E_JOBS_WORKER.md). This approves Client workflow, execution reuse, durable decisions, storage/report/proof/dispute and API/task directions including calibration candidates, not final DTO/DDL/SQL/encoding/retention/access policy, implementation evidence, stakeholder or independent human approval, cross-owner ACK, code, runtime activation or merge.
Six packages P3E-01..06 and 18 candidate task rows in Phase3E v0.2 §12: 01A/B,04A/B,02A/B/C/D,03A/B,04C,03C,04D,05A/B/C,06A/B. Isolated approved typed ports before composition, no P3A-05D prerequisite for all isolated slices; 06B integrated E2E after separately authorized P3A-05D runtime, feeds TV1 07C. Full P2 closure, attachment, cancel/refund, settlement/anchor and recovery/cutover before live funded activation. Five-owner totals 30 packages/86 logical tasks (default 86 delivery PRs; 80-PR planning reference only) (19+17+16+16+18); no branches created or code authorized. File13 must reconcile task edges/owners and acceptance once all file reviews complete.

## UI Design alignment — File13 detailed assignment pending
TV1 accepted Phase 3E v0.2 and selected UI-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. See [UI Design v0.2](PHASE3_UI_DESIGN.md). This approves visual, UX, frontend architecture and ownership directions, not revised-text acceptance, actual asset/font/dependency licenses, visual reference capture, accessibility conformance, exact API/DTO, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
No additional task PRs: TV1 P3A-06A brand/primitives, 06B role shell/landing/docs/public Explorer directory (TV3 approved manifest), 06C Admin; TV4 P3D-02C catalog, 04B resources, 04C Provider dashboard, 05B network; TV5 P3E-02D funding/wallet UI, 03C lifecycle/evidence, 04D storage, 05C dispute, 06A dashboard/private history. TV3 existing wallet/security tasks shared adapter and privacy; TV2 authorized read models. P3D-06A/P3E-06B browser and accepted runtime evidence, TV1 07B/C integration. 06A/B foundation before feature layout, exact TV3 adapter/read-contract edges and route freeze File13; isolated approved ports/tests not blocked by full E2E. 30 work packages/86 tasks candidate unchanged; U01-A..J no new requirement IDs. No branch/code/runtime authorization.

## Latest Task Assignment review ledger
TV1 accepted UI Design v0.2 and selected TA-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`. See [Task Assignment v0.3](PHASE3_TASK_ASSIGNMENT.md). This approves task/dependency/reviewer-routing/governance directions only, not revised-text acceptance, final specialist contracts, actual stakeholder/human approval, ACK, evidence, merge or code/runtime permission.
30 packages/86 tasks; 225 edges/17 layers/five waves, structural acyclicity checked. UI Design v0.2 accepted at 4620145c. Task Assignment v0.3 accepted at 37a3af56; Acceptance Criteria v0.2 and AC-ADD-01 accepted at d55db49d; RR-D01..12 selected; revised Release Readiness v0.2 pending. All specialist contract/effort/ACK, stakeholder acceptance, normative synchronization, review, implementation and evidence conditions remain open. PUB, CODE_AUTHORIZED, RUNTIME_INTEGRATION, RELEASE, DEPLOYMENT and MERGE HOLD. No normative sources modified. Next step: TV1 exact-revision re-review of this remediation, then separate publication checklist. No code or merge authorization.

## Acceptance Criteria alignment and controlled grouping (AC-ADD-01)
TV1 accepted Task Assignment v0.3 and selected AC-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`, with additional direction permitting task grouping to optimize time. See [Acceptance Criteria v0.2](PHASE3_ACCEPTANCE_CRITERIA.md). This records TV1 direction and exact previous-text acceptance, not acceptance of revised text, actual test results, specialist/independent/stakeholder approval, ACK, code, runtime, merge or deployment permission.
24 system acceptance groups/30 specialist groups, 67 requirement IDs, 86 logical task IDs/300 task-to-group links, original 225-edge/17-layer graph unchanged. Default one task/branch/PR or separately approved coherent grouping under AC-ADD-01; preserve all member IDs, external dependency order, highest risk/review, tests, owner/ACK, gate/rollback boundaries. 80 delivery PR is a selected planning reference only; no concrete group authorized and actual delivery count not frozen. Structural checks only; all new tests NOT_RUN.
AC-ADD-01 (TV1 additional direction; controlled task grouping): retain 86 logical task IDs, 30 packages, original 225-edge/17-layer DAG and 300 task-to-acceptance-group links as the traceability baseline. Default one bounded task / one branch / one PR; an explicitly reviewed and separately authorized coherent group of tasks may share one branch/PR from accepted main. This clarifies RD-D04 and TA-D01/D06 without removing task IDs, tests, ownership, or gates. Prefer same owner and closely related scopes; cross-owner grouping only with explicit owner agreement, lead and independent reviewers, and recorded handoffs. No automatic grouping or reduction of task count. Before grouping, document all member IDs, rationale/time saved vs delayed handoffs/review risk, exact external accepted dependencies, internal topological/test-first sequence, paths, requirement/test coverage, maximum review class (risk may raise it), all source/consumer ACKs, rollback/atomicity and per-task evidence. Contract and runtime prerequisites remain separate. Contract the selected group into a delivery node, preserve every external incoming/outgoing edge, reject cycles (including a path via an outside task back into the group), recompute delivery order and wave/effort plan; no implied approval from graph validity. Every external predecessor required for the group must be accepted before the branch; internal implementation order may be proved inside the same PR only if no independently accepted intermediate checkpoint is required. No grouping across a required compatibility, normative, migration acceptance, separately authorized composition/activation, domain E2E or release sign-off boundary merely to save time. Keep TV2 migration lane, WIP one primary implementation PR/person, no stacked/mega branch, no self-review/merge. Each task keeps its own test oracle/status and impact record; aggregate PR inherits the union of mandatory tests and highest applicable review/ACK/gate. If one task is blocked, whole group HOLD or separately replan; never mark all tasks PASS from one green CI. Separate task-group approval before branch/code, explicit merge decision after current exact-head/base reviews and CI. No group approved or created here; actual PR count may be less than 86 only after approved grouping register. Historical one-task rule is default, not a ban on this controlled exception; reconcile active governance/normative policy before implementation.
Illustrative candidates only: E04A+E04B and D04B+D04C (same-owner related scopes). Both simultaneously contracted as a hypothetical delivery graph yield 84 delivery nodes and 17 layers with no cycle; this is structural feasibility only, not a selected grouping, effort gain or authorization. Need accepted B05B/B05C for E04A/B and D02B/D04A/A06B/D05A/E03A/A04B for D04B/C, exact contract/gates and independent review; do not skip an independently required intermediate approval. Any actual grouping plan requires written task IDs, lead, external dependencies, internal sequence, risk, ACK, per-task evidence, expected savings and graph validation. No new graph changes today. See File14 canonical task-to-group matrix, G4/G5 and evidence rules.

## Release Readiness and PUB handoff alignment
TV1 explicitly accepted Acceptance Criteria v0.2 and AC-ADD-01 controlled task grouping and selected RR-D01..12 option A, with no additional requirements, on 2026-12-02 (Asia/Bangkok) at PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`. This records approval of the pinned File14 text and grouping policy, and release-design directions only. Historical record at d55db49d: the revised File15 text and final package had not yet been accepted; see the current FPC ledger in File15.
[Release Readiness v0.2](PHASE3_RELEASE_READINESS.md) defines G-RC1..8/G5 exact accepted RC and G6 target-specific authorization. Phase3 feature-complete and release-ready; Phase4 deploy-only. Preserve 30 FR/37 NFR, 24 system acceptance groups/30 specialist groups, 86 logical task IDs/300 task-to-group links, 30 packages, 225-edge/17-layer DAG, 12 interfaces and 18 architecture decisions. AC-ADD-01 policy accepted; 80-PR scenario selected for planning only, no concrete group authorized. All new tests NOT_RUN. PUB/G3/G4/G5/G6, registry publication, deployment and MERGE HOLD.
TV1 accepted AC-ADD-01 at d55db49d; no specific task grouping authorized. All baseline hard predecessors and review classes retained. File15 PUB-01..09 then five specialist docs from accepted main. Reconcile DEVOPS-05 consolidated CD scope with A07B; reuse accepted publisher/controller if present, otherwise separate approved scope/grouping, no duplicate or extra task IDs. A07D candidate and G5 final sign-off distinct; exact RC/target G6 only, automation under prior explicit activation not per-run Human Review job. B05A, actual migration/compatibility and separate G4/G5 gates cannot be grouped away. Next step: TV1 exact-revision re-review of this remediation, then separate publication checklist. No code or merge authorization.

## FPC-D02/D03 — controlled grouping reference (not group authorization)
Canonical 86 logical nodes/225 edges/17 layers unchanged, all task IDs/acceptance links/owners/classes preserved. D04A isolated policy before A04B only if reviewed port permits; actual financial readiness needs A04B canonical recovery/fencing. No new hard edge. C01A and A01A/B01A/D01A/E01A are design deliverables under separate docs authorization after publication, not code or circular G3 prerequisites. Before code, pin approved contracts and close applicable G1/G2/G3. A07B tested operations mechanisms; A07C rehearsal and integrated evidence; A07D candidate assembly only.

| Candidate (internal order) | Owner | Minimum review | External logical predecessors | External logical consumers | Status |
|---|---|---|---|---|---|
| A03A + A03B | TV1 | L2 | A02B, B04D | A05B, A07B | CANDIDATE_ONLY |
| C02C + C02D | TV3 | L3 | C02A, C03B, D03A | C04B, C05A, D03C | CANDIDATE_ONLY |
| E04A + E04B | TV5 | L2 | B05B, B05C | E02A, E02C, E04C | CANDIDATE_ONLY |
| D04B + D04C | TV4 | L1 | A04B, A06B, D02B, D04A, D05A, E03A | D06A | CANDIDATE_ONLY |
| E02A + E02B + E02C | TV5 | L2 | A04B, B04C, C03A, D03C, E04B | A05B, B06B, C05C, D06B, E02D, E03A | CANDIDATE_ONLY |

| Scenario | Delivery nodes | Edges | Layers | Cycles |
|---|---:|---:|---:|---:|
| Baseline default | 86 | 225 | 17 | 0 |
| Four pairs | 82 | 221 | 17 | 0 |
| Four pairs + funded intent triple | 80 | 216 | 15 | 0 |

TV1 19 logical/18 delivery, TV2 17/17, TV3 16/15, TV4 16/15, TV5 18/15. Total 86/80; not a sprint schedule/time guarantee. A03A/B preserve durable signing/nonce proof; C02C/D preserve escrow transitions/invariants/safe exits; E04A/B preserve storage-port/immutable attachment proof; D04B/C preserve provider UI/dashboard handoff; E02A/B/C preserve intent, canonical projection and admission intermediate contracts/tests. Accept all external predecessors before group branch; preserve consumers and independent intermediate checkpoints. D03B/C not selected due to delayed pricing/quote handoff. No grouping across B05A compatibility, independent migration/role/normative/contract approvals, runtime activation, domain E2E or release sign-off. Require AC-ADD-01 per-group owner/TV1/independent review, highest class, contracted DAG, external deps, internal test-first sequence, per-task evidence, atomicity/rollback, separate authorization and merge. If checkpoint required or handoff delay unacceptable, retain individual PRs. No group or implementation branch authorized.

## Current package review status
TV1 explicitly accepted Release Readiness v0.2 at PR #95 @ `90bfee86459ffe28bec76dad821c59800074e448` and selected FPC-D01..06 Option A on 2026-12-02 (Asia/Bangkok), without additional requirements. This authorizes proposal-only remediation and an 80-delivery-PR planning reference, not acceptance of the resulting exact diff, stakeholder acceptance, independent review, actual source/consumer ACK, code, runtime, registry/deployment activation or merge. All 15 original pinned document reviews are recorded; subsequent alignment diff remains subject to TV1 re-review. Current package: DESIGN_REVIEW_ONLY / CODE_HOLD / DO_NOT_MERGE.
Canonical current ledger: [File15](PHASE3_RELEASE_READINESS.md).

## FPR-D04 final planning clarification
TV1 explicitly selected FPR-D01..04 Option A at PR #95 @ `ce2d292ce2745e6ad4228d9cf95b060c68fda7ab` on 2026-12-02 (Asia/Bangkok), without additional requirements: preserve endpoint-specific existing contracts; record exact publication provenance and complete inter-phase ACK template/PR description; record the separate main dependency security blocker and proposed remediation scope only; preserve publication governance and the 86-task canonical DAG/80-PR planning reference. This authorizes this bounded docs-only revision and PR description update, not acceptance of the resulting exact diff, independent stakeholder/owner acceptance, human review, actual ACK, code, merge, runtime, registry or deployment activation.
Retain 30 packages, 86 logical task IDs, 225 canonical edges, 17 layers, 300 task-to-acceptance links and all selected owner/dependency/review rows. Five candidate groups yield 80 delivery nodes /216 edges/15 layers, no cycle; each needs separate AC-ADD-01 authorization. No delivery group, implementation branch or code authorized. Any new main dependency is an external contract/evidence gate unless an explicit task graph revision is separately approved.
