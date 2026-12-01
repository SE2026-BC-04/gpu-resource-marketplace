# CR-P3-BLOCKCHAIN-01 — Phase 3 scope expansion and Phase 4 boundary

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV1 / stakeholder  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

**Classification:** L3 — scope/architecture expansion. **Decision:** PROPOSED; lead authorized design exploration, not normative acceptance or code. Date 2026-12-01. Requester: team lead direction in project conversation; stakeholder decision required under change-control.

## Problem and baseline
Approved vision, FR v1.2, NFR v1.2 and ADR-008 exclude blockchain/smart contracts, real GPU, financial tokens/payment. ADR-001/002/003/004/005/006/007 define modular boundaries, DB roles, transport, Signed Result, timeout, dispute and load. Phase 2A P2A-DEC-04 placed EVM in future Phase 4; Phase 2B approves 18-table phased plan; DEC-P2-L2-SOURCE-SYNC-01 denies Manager oracle SELECT. User requests Phase 3 feature-complete, Phase 4 deploy only, blockchain and Inferix-like UI. Phase 2 must remain unaffected until explicit cross-owner change decisions.

## Proposal and alternatives
A (recommended): actual local/approved testnet EVM, test credits with no value, escrow/settlement, evidence anchor, wallet binding, chain indexer and private storage, full role UI. Preserve deterministic simulation and centralized DB authority. B: no change (baseline MVP, blockchain future). C: real GPU/mainnet/payment/decentralized execution — reject for current proposed scope, requires separate stakeholder change, hardware/security/economic work. Private object storage and durable user quota are also scope expansions; D07/D17 require explicit approval.
 
## Impact and migration
FR/NFR add provisional P3-F/P3-N IDs; original 21/33 preserved. Revise vision, requirements, FR/NFR, architecture/ADRs (new ADR(s) after approval), API/design/test and phase 2A timing note; cross-owner ACK. Additional logical tables/services beyond approved 18, new wallet/chain endpoints, new signed quote, new roles/grants, storage retention, funding admission compatibility, contract deployment/config. Exact DDL, ABI, API routes/error codes and recovery parameters not accepted. Existing jobs without escrow remain legacy records, no retroactive charging; release funded mode cannot be bypassed; migration strategy and version compatibility reviewed before code. No change to Signed Result V1, existing job states, 7d dispute, 23d retention or FIFO. Explicit D15 exception for unavoidable permanent public chain metadata and minimal financial reconciliation state; no claim of deletion on-chain. No broad Manager oracle SELECT; separate adjudicator design.
 
## Acceptance, rollback and decisions
See [Phase 3 package](../../architecture/phases/phase3/README.md), [decision register](../../architecture/phases/phase3/PHASE3_DECISION_REGISTER.md), [acceptance](../../architecture/phases/phase3/PHASE3_ACCEPTANCE_CRITERIA.md). Require original MVP + approved expansion E2E, contract invariants, chain failure/reorg, storage, role UI, 736 VUs, release rehearsal. Fail closed on funding/chain trust issue; no actual funds. Rollback code/config compatible with durable data, drain outstanding escrows, no reversal of finalized chain history; rehearsed restore. Phase 4 deploy approved RC only. No production change today.
 
Stakeholder: PENDING; TV1 exact decision/rationale/date/SHA: PENDING; affected owners TV1/2/3/4/5 ACK: PENDING; independent L3 reviews: PENDING. No implementation before approved CR, normative sync and coding gate.
