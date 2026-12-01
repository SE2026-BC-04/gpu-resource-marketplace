# Phase 3 Task Ownership and Dependency Plan

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV1  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

Proposed owner assignments; no actual coding permission. Each work package in A–E documents is split by bounded task (one task/branch/PR, not one huge branch per member); maintain existing L1/L2/L3 reviews and test-first evidence. Scope estimates require owner review, no fabricated dates.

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
  A[Stakeholder CR + design decisions] --> B[Cross-owner docs ACK + reviews]
  P[Phase 2 accepted dependency evidence] --> C[Slice coding gate]
  B --> C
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
Design parallel with Phase 2; implementation only after respective stable dependency and separately authorized slice. Do not require all Phase 2 tasks before isolated approved contract tests if owner gate explicitly allows; never merge runtime relying on open PR. First TV1 scope review, then per-owner docs/cross-review. Priority critical path: Phase 2 DB/finalization -> dispute/retention + escrow ABI -> funding/admission + indexer -> UI E2E -> load/security/release. Use exact commit/tree, no stale approval. CI-only branches explicitly DO_NOT_MERGE; no test fixture secrets or mainnet config.

## Gate ledger
G0 DESIGN_AUTHORIZED for draft. G1 stakeholder CR + normative docs synchronization PENDING. G2 owner/cross-owner ACK and two independent human L2/L3 reviews PENDING. G3 slice CODE_AUTHORIZED HOLD. G4 runtime integration HOLD. G5 acceptance/release HOLD. Phase 4 deployment HOLD. Source/consumer ACK record for each IF in interface doc: owner, consumers, scope, decision, reviewed SHA, evidence, unresolved actions. All pending.
