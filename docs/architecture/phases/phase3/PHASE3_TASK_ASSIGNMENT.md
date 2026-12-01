# Phase 3 Task Ownership and Dependency Plan

**Version:** v0.2 / 2026-12-01 (README governance alignment only; detailed task review pending)  
**Owner proposed:** TV1  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

Proposed owner assignments; no actual coding permission. Follow [README governance](README.md): TV1 review all 15 initial docs, separately approved proposal-publication merge of #95 first, then member docs PRs from updated main. No stacked member docs PRs from unmerged #95. Publication does not establish normative or code authority. RD-D01..04 recorded at e1b7fa5; detailed assignment still pending. Each work package in A–E documents is split by bounded task (one task/branch/PR, not one huge branch per member); maintain existing L1/L2/L3 reviews and test-first evidence. Scope estimates require owner review, no fabricated dates.

| Owner | Primary | Consumers |
|---|---|---|
| TV1 | runtime, blockchain gateway/indexer, shell/landing/admin, release | all |
| TV2 | schema/UoW, dispute/retention, financial projection, storage | all |
| TV3 | verification/security, Solidity/ABI, wallet, narrow adjudication | TV1/2/4/5 |
| TV4 | scheduler/listings, provider/marketplace UI, pricing | TV1/2/3/5 |
| TV5 | job/Simulator integration, client UI, disputes/artifacts | TV1/2/3/4 |

## Dependency graph
```mermaid
flowchart TD
  A[TV1 initial review + proposal publication gates] --> PUB[PR 95 merged proposal on main]
  PUB --> M[Member docs branches from updated main]
  M --> B[Specialist and cross-owner review]
  B --> N[Stakeholder acceptance + normative sync]
  P[Phase 2 accepted dependency evidence] --> C[Slice coding gate]
  N --> C
  C --> D[TV2 schema/roles + TV3 contract ABI]
  C --> E[TV1 shell / local tooling, approved isolated tests]
  D --> F[TV3 contracts + TV2 transactions]
  F --> G[TV1 gateway/indexer]
  F --> H[TV4 marketplace/provider + TV5 client flows]
  G --> H
  H --> I[Cross-module E2E/retention/dispute]
  I --> J[Load/security/restore + RC]
  J --> K[Phase 4 deployment]
```
Design parallel with Phase 2; initial TV1 review before assignment of specialist docs. PR #95 must pass its own publication gates and be merged by a non-author eligible maintainer under separately recorded authorization; no such merge is authorized now. Verify updated main before owner docs branches. Complete specialist review and normative synchronization (CR-D04) and required independent reviews/ACK before any Phase 3 coding. Implementation only after respective stable dependency and separately authorized slice. Do not require all unrelated Phase 2 tasks before isolated approved contract tests if owner gate explicitly allows; never merge runtime relying on open PR. Priority critical path: Phase 2 DB/finalization -> dispute/retention + escrow ABI -> funding/admission + indexer -> UI E2E -> load/security/release. Use exact commit/tree, no stale approval. CI-only branches explicitly DO_NOT_MERGE; no test fixture secrets or mainnet config.

## Gate ledger
G0 DESIGN_AUTHORIZED for draft. PUB proposal-publication merge gate #95 HOLD. G1 specialist design + stakeholder CR + normative docs synchronization PENDING. G2 owner/cross-owner ACK and applicable independent human reviews (two for L2/L3) PENDING. G3 slice CODE_AUTHORIZED HOLD. G4 runtime integration HOLD. G5 acceptance/release HOLD. G6 Phase 4 deployment HOLD. Source/consumer ACK record for each IF in interface doc: owner, consumers, scope, decision, reviewed SHA, evidence, unresolved actions. All pending.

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
Six packages P3B-01..06 and 17 candidate task rows in Phase3B v0.2 §9: 01A/B/C,02A,03A,02B,03B,04A/B/D,05A/B/C,04C/E,06A/B. Dependency order not suffix order. 04A mint persistence does not enable delivery before 04D; 04C no funded activation before 04E and integration, 03B no expanded purge before 04E/06A. Independent real-role port tests before full runtime avoid circular dependency; 05A separate compatibility test gate. 36 candidate tables, full lock graph/DDL/grants and D15 stakeholder exception pending. One task/branch/PR with test-first/ACK, no authorization.

## Phase 3C alignment — File13 detailed assignment pending
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
Five packages P3C-01..05 and 16 candidate task rows in Phase3C v0.2 §12: 01A/B,02A/B,03A/B,02C/D,03C/D,04A/B/C,05A/B/C. Test-first role guards and local vectors in each slice, no partial live escrow/claim activation before complete exits/recovery and separately approved runtime gate. Independent harnesses avoid circular TV1/2/3 implementation dependency; exact ABI/manifest/vectors ACK before consumers. Foundry calibration, 4 contracts, no extra core contract. No branch or coding permission.

## Phase 3D alignment — File13 detailed assignment pending
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
Six packages P3D-01..06 and 16 candidate task rows in Phase3D v0.2 §12: 01A/B,03A,04A,05A,02A/B,03B/C,02C,04B/C,05B,06A/B/C. Dependency order not suffix order; 01A accepted P2 closure, 02B versioned UoW before live quote integration, no activation until escrow exits/DB cutover and runtime gates. Pure policies and TV2 ports independently test accepted contracts, avoid circular dependencies; 06C handoff benchmark, 06A/B do not replace test-first. TV1/2/3/4 totals 19+17+16+16=68 candidate task PRs; TV5/File13 pending. No task/branch/coding authority.

## Phase 3E alignment — File13 detailed assignment pending
TV1 accepted Phase 3D v0.2 and selected P3E-D01..12 option A on 2026-12-01 at PR #95 @ `27d0d218ac30fc056efaa179cd087b2d7fb17c53`. See [Phase 3E v0.2](PHASE3E_JOBS_WORKER.md). This approves Client workflow, execution reuse, durable decisions, storage/report/proof/dispute and API/task directions including calibration candidates, not final DTO/DDL/SQL/encoding/retention/access policy, implementation evidence, stakeholder or independent human approval, cross-owner ACK, code, runtime activation or merge.
Six packages P3E-01..06 and 18 candidate task rows in Phase3E v0.2 §12: 01A/B,04A/B,02A/B/C/D,03A/B,04C,03C,04D,05A/B/C,06A/B. Isolated approved typed ports before composition, no P3A-05D prerequisite for all isolated slices; 06B integrated E2E after separately authorized P3A-05D runtime, feeds TV1 07C. Full P2 closure, attachment, cancel/refund, settlement/anchor and recovery/cutover before live funded activation. Five-owner totals 30 packages/86 candidate task PRs (19+17+16+16+18); no branches created or code authorized. File13 must reconcile task edges/owners and acceptance once all file reviews complete.

## UI Design alignment — File13 detailed assignment pending
TV1 accepted Phase 3E v0.2 and selected UI-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. See [UI Design v0.2](PHASE3_UI_DESIGN.md). This approves visual, UX, frontend architecture and ownership directions, not revised-text acceptance, actual asset/font/dependency licenses, visual reference capture, accessibility conformance, exact API/DTO, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
No additional task PRs: TV1 P3A-06A brand/primitives, 06B role shell/landing/docs/public Explorer directory (TV3 approved manifest), 06C Admin; TV4 P3D-02C catalog, 04B resources, 04C Provider dashboard, 05B network; TV5 P3E-02D funding/wallet UI, 03C lifecycle/evidence, 04D storage, 05C dispute, 06A dashboard/private history. TV3 existing wallet/security tasks shared adapter and privacy; TV2 authorized read models. P3D-06A/P3E-06B browser and accepted runtime evidence, TV1 07B/C integration. 06A/B foundation before feature layout, exact TV3 adapter/read-contract edges and route freeze File13; isolated approved ports/tests not blocked by full E2E. 30 work packages/86 tasks candidate unchanged; U01-A..J no new requirement IDs. No branch/code/runtime authorization.
