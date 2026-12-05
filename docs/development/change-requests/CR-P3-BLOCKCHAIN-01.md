# CR-P3-BLOCKCHAIN-01 — Phase 3 scope expansion and Phase 4 boundary

**Version:** v0.2 / 2026-12-01  
**Package revision:** FPC-D01..06 A remediation (2026-12-02); resulting exact revision pending TV1 re-review. Historical approval labels apply only to pinned texts.
**Requester / review owner:** TV1 (team lead, `@thangSy221105`); independent stakeholder/owner acceptance pending  
**Classification:** L3 — scope/architecture expansion  
**Status:** DRAFT / TV1_SCOPE_APPROVED / TV1_CR_V0.2_APPROVED / STAKEHOLDER_PENDING / CODE_HOLD / DO_NOT_MERGE  
**Evidence:** documentation review only; implementation, migration, runtime and acceptance tests NOT_RUN.  
**Accepted baseline (unchanged):** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).  
**Reviewed proposal:** PR #95 @ `80020aa821abd28b065373db20edceed4a8999b9`, UTC date 2026-12-01. TV1 explicitly accepted Master Architecture v0.2 at that exact HEAD before CR review. This records the supplied team-lead decisions, not an independent GitHub reviewer approval, stakeholder approval or acceptance of this revised CR text.

## 1. Problem and current baseline
The accepted project vision and functional scope exclude blockchain/smart contracts and valuable tokens/real payments. ADR-008 excludes blockchain from the accepted MVP stack. Phase 2A P2A-DEC-04 assigned future EVM integration to Phase 4. TV1 requested a feature-complete Phase 3 and deployment-only Phase 4, with actual test-chain transactions, hybrid execution, mandatory dual storage and an Inferix-referenced UI. The approved 18-table database design and existing API do not yet cover these additions. This is an L3 change, not an ordinary implementation task.

Authority: [change control](../change-control.md), [interphase change control](../interphase-change-control.md), [Master Architecture](../../architecture/phases/phase3/PHASE3_MASTER_ARCHITECTURE.md). Existing Phase 1/2 requirements, accepted ADRs and unrelated work remain effective until a separately accepted normative update. This draft has no automatic supersession effect.

## 2. Alternatives and TV1 scope decision
A — selected at scope level: actual local/approved public testnet blockchain, valueless test credits, mandatory confirmed escrow funding for new release-mode Jobs, wallet linking, settlement/refund, result commitments, chain gateway/indexer, private TEMP_JOB and DURABLE_USER storage, and complete role-based Inferix-referenced UI. Preserve centralized Manager and deterministic Simulator. At CR-D01 review, stack and storage technology were not yet approved. Subsequent TV1 selection at fa751de: EVM/Solidity/OpenZeppelin/Foundry, Anvil + Sepolia, ERC-20 and SeaweedFS via S3 adapter conditional on compatibility (see Decision Register v0.6). Foxism is the product display name; Inferix reference only. These do not change the approved scope or imply stakeholder acceptance.

B — no change: original simulation-only MVP, blockchain future; does not meet requested Phase 3 outcome.

C — actual GPU execution, mainnet, real payments, valuable assets or decentralized execution/consensus: outside selected scope; requires a separate CR. Public provider onboarding, multi-worker scheduling, advanced scheduler, real AI workloads and hardware attestation remain out of scope.

| Review item | TV1 decision (all A) | Rationale and remaining detail |
|---|---|---|
| CR-D01 | Approve L3 expansion direction: Blockchain, Web3, mandatory dual storage and complete UI | Matches MA-D1..D6; stakeholder acceptance and specialist decisions pending |
| CR-D02 | Keep existing Jobs, no retroactive fees; new Phase 3 release-mode Jobs require escrow | Protect existing history/obligations; no unfunded admission bypass; exact cutover/API/schema pending |
| CR-D03 | Accept potential permanent blockchain metadata; detailed history remains subject to retention; approve minimization separately | Public-chain immutability is not a privacy or erasure guarantee; D15 exact fields, purpose, access, expiry and backup policy pending |
| CR-D04 | Synchronize normative sources after full Phase 3 design review, before any Phase 3 coding gate | Avoid contradictory partial updates; accepted Phase 1/2 baseline remains effective |

Decision record: TV1 scope APPROVED at the reviewed HEAD above. On 2026-12-01 TV1 explicitly accepted CR v0.2 at PR #95 @ e1b7fa5a7f85af28206119c5a7f3e97be3fc9ac6. This acceptance is restricted to that reviewed text; no stakeholder, independent human or merge approval inferred. No additional requirements stated. MA-D1..D6 remain accepted directions. CR-D01..04 are not P3-D01..18 and do not approve unreviewed technical choices.

## 3. Impact and normative synchronization matrix
Preserve all original 21 FR and 33 NFR IDs and safety invariants; propose 9 additional FR and 4 additional NFR (30/37 candidate totals only). Some original requirements need scoped amendments, especially FR-JL-01 funded admission and NFR-P03 latency measurement; retaining IDs does not imply identical endpoint behavior. Final IDs and exact deltas require Requirements Matrix and Test Design review.

| Baseline source / impacted IDs | Proposed delta | Owners |
|---|---|---|
| [Vision/scope](../../project-vision-and-scope.md) and [requirements](../../requirements.md) | Replace blockchain exclusion only for test-chain scope; dual storage and full UI; no real GPU or money | all |
| [FR v1.2](../../functional-requirements.md) FR-WR-01..04, JL-01..06, SR-01..04, DP-01..03, RP-01..02, DB-01..02 | Wallet/provider linkage, quote/funded admission, terminal financial handoff, evidence/dispute settlement, reputation/dashboard visibility; add provisional P3-F01..09 | all |
| [NFR v1.2](../../non-functional-requirements.md) NFR-P01..05, R01..08, S01..07, D01..08, M01..04, O01 | Report chain latency separately; preserve ADR-007 workload and existing targets unless explicitly amended; extend recovery, access, privacy, retention and reproducibility; add P3-N01..04 | all |
| [System architecture](../../architecture/system-architecture.md), [ADR-001..008](../../architecture/decisions/) | New ADR(s) for hybrid chain/escrow, trust roles and storage; explicit limited supersession of ADR-008 exclusion; preserve modular/process/DB boundaries, transport, V1 signature, retry, dispute and benchmark policies | TV1/2/3/5 |
| [Phase 2A](../../architecture/phases/phase2/Phase_2A_v0.9.md) P2A-DEC-04 | Supersede only future Phase 4 EVM timing, not Phase 2 off-chain evidence/runtime | TV1 + affected owners |
| [Database Design](../../design/database-design.md) §9.2 18 tables, TX-SUBMIT, TX-RESOLVE-DISPUTE, cleanup; [DEC-P2-L2-SOURCE-SYNC-01](../../architecture/decisions/DEC-P2-L2-SOURCE-SYNC-01.md) | New logical entities, versioned migration, grants and lock proof; preserve no broad Manager oracle SELECT | TV2/1/3/4/5 |
| [API Contract](../../design/api-contract.md) §8 POST /api/v1/jobs, read/cancel, auth and callback contracts | Existing submit returns 201 (200 identical retry), accepts exactly listing_id/gpu_count/duration_seconds; review version/compatibility for quote/intent/funding/admission; add wallet/storage/transaction views; no bypass or silent DTO/error change | TV5/2/3/4/1 |
| [Module Design](../../design/module-design.md), [Test Design](../../design/test-design.md) | Update dependencies, owner interfaces, test IDs/oracles; preserve existing acceptance tests or explicitly review replacements | all |

These paths are future synchronization targets only. CR-D04: finish full Phase 3 design review (initial TV1 review, then proposal publication of #95 only after its applicable gates and separate merge authorization, then member docs from updated main and specialist review per [README](../../architecture/phases/phase3/README.md)); obtain/confirm independent stakeholder/owner scope acceptance; synchronize affected normative documents with reviewed decisions and traceability; obtain affected source/consumer ACKs and applicable independent human reviews of current diff; separately authorize bounded coding slices. Proposal publication is not normative sync or code authorization; do not bypass any required stakeholder/ACK/review gate for publication. Unrelated Phase 2 work continues. No implementation against conflicting main. Record CR links and supersession rationale in future normative PRs.

## 4. Compatibility and migration (CR-D02)
- Existing Jobs remain intact subject to normal retention, not indefinite history. Preserve QUEUED/RUNNING/terminal states, enqueue_seq, references, accepted receipts, contributions and dispute rules. No retroactive invoice, escrow, debit, settlement or mandatory anchor for legacy Jobs. Legacy execution/read/cancel/finalization/dispute behavior continues.
- Propose reviewed versioned funding/admission discriminator and unique stable intent-to-Job mapping. Classify historical rows as legacy, never fabricate chain evidence. Migration should be additive/backward compatible where possible, idempotent and rehearsed on representative pre-cutover records. Exact columns, API version and migration parent pending.
- Define a durable cutover boundary with transaction fencing (TV1/2/5 review). In-flight submits around cutover classify atomically: pre-cutover committed legacy Jobs preserved; new release-mode admission requires canonical confirmed escrow and reviewed binding. Identical retry of an old committed request may return its existing Job, never create a fresh unfunded Job.
- Enforce funding at every new Job-creation path, not only frontend, a new route or an outer precheck. Preserve Listing-before-Job lock order and atomically validate funding eligibility plus Job/reference creation. No chain/object I/O in DB transactions. No capacity reservation at quote/funding; FIFO begins at accepted admission. Expired/paused/invalid admission cannot create duplicate Jobs; funded but refused intents require durable no-Job abort/refund.
- If chain trust unavailable, new funded admission fails closed/pends; existing execution, cancel, terminal release and dispute processing remain independent. No rollback to production unfunded-create mode, manual DB edits or silent retroactive charges. Cutover retry, HTTP status/DTO, migration/grants and data classification require L2/L3 review.

## 5. Retention and privacy (CR-D03)
- Preserve trusted DB filing interval [terminal_at, terminal_at + 604800s), at most one eligible dispute/Job; OPEN evidence hold until RESOLVED even after day 23. Preserve 23-day detailed-history eligibility, independent 23-day audit TTL, lifetime reputation and existing warning/critical/retry/cleanup requirements.
- TEMP_JOB and DURABLE_USER are required release capabilities. TEMP_JOB follows Job-linked retention/hold. DURABLE_USER is separate private Client-owned data with quota/delete. Never automatically copy protected oracle, receipts or dispute evidence to evade expiry. Exact copy policy, quota, size, backup and delete remain D07/D17 pending.
- Accept unavoidable public-chain metadata persistence in principle (addresses, amounts, timestamps, transaction/opaque contract identifiers and commitments may be linkable); disclose to users. No raw internal Job IDs, usernames, private data, full receipts, dispute reasons, oracle or secrets on-chain. Salted/domain-separated commitment is a proposal, not anonymity guarantee.
- D15 must approve exact on-chain fields, off-chain linkage/access purposes, minimum financial reconciliation records and retention horizon, outstanding obligations, deletion of links/salts, backup lifecycle and disclosure before implementation. Separate necessary escrow recovery data from detailed evidence. Pending financial operations alone must not cause blanket indefinite retention of Job detail. No claim of on-chain erasure.
- Phase 2 Manager/Finalizer retains no oracle SELECT; narrow separately approved adjudicator access only. Preserve Signed Result V1 JCS/Ed25519 and immutable accepted receipt.

## 6. Acceptance and rollback evidence
See [requirements matrix](../../architecture/phases/phase3/PHASE3_REQUIREMENTS_MATRIX.md), [interface contracts](../../architecture/phases/phase3/PHASE3_INTERFACE_CONTRACTS.md), [acceptance](../../architecture/phases/phase3/PHASE3_ACCEPTANCE_CRITERIA.md), [release](../../architecture/phases/phase3/PHASE3_RELEASE_READINESS.md). All evidence NOT_RUN.

| Required proof | Candidate groups / owners |
|---|---|
| Legacy migration including queued/running/terminal and retained disputes; no retrocharge; retry/concurrent cutover; no unfunded create path | R02/R03/B02; TV1/2/5 |
| Confirmed escrow, abort/refund, restart/reorg, no double Job/payout, test-credit conservation | B02/B03/B05/B06; TV1/2/3/5 |
| Verified V1 commitment without raw evidence on-chain, key isolation, settlement vs filing cutoff race | R05/R06/B04/B06/B07; TV2/3/5 |
| Detailed history and artifact cleanup, OPEN hold, minimal chain reconciliation without full evidence, private durable quota/delete | R07/R08/S01/S02/B07; TV2/3/5 |
| Full role UI, original requirements + approved extensions, 736 concurrent active VUs and recovery, reproducible RC | R01–R14/U01; all |

Record fixture/command, code SHA/tree, migration revision, chain ID/contract version, environment, expected/actual, CI/log artifact and reviewer; add exact test IDs at specialist review. NFR-O01 initial substantive CR response within 18h is not a completion SLA; timestamp evidence separately pending.

Rollback: rehearse backups and compatible migration/restore on disposable data before cutover. On failure, stop new admission, preserve durable Jobs, escrow obligations and evidence holds, continue/recover allowed existing work, reconcile pending chain transactions and refund only authorized no-Job aborts or reviewed terminal outcomes. Roll back app/config only to compatible fail-closed version; no unfunded release bypass, destructive reset or reversal of finalized chain transfers. Contract version/drain, nonce/checkpoint recovery, restore/abort runbooks, RTO and precise migration downgrade/forward-fix remain pending. Phase 4 deploys approved exact RC only.

## 7. Finding and approval ledger
| Finding | v0.2 treatment | Remaining review |
|---|---|---|
| CR-P1-01 | Exact Master v0.2 and CR SHA, TV1 decisions recorded | CR v0.2 accepted by TV1 at e1b7fa5; other gates pending |
| CR-P1-02 | FR/NFR/ADR/API/DB/test impact mapping | Exact deltas during specialist review |
| CR-P1-03 | Legacy/no retrocharge and funded cutover invariants | TV1/2/5 migration/compatibility/race tests |
| CR-P1-04 | Metadata permanence in principle, retention/minimization boundaries | Stakeholder + D15 exact fields/retention/privacy policy |
| CR-P2-01 | P3-F07 required dual storage synchronized in draft matrix | TV2/5 quota, copy/delete, storage/test detail |
| CR-P2-02 | Rollback, fail-closed, evidence/versioning plan | R14 restore/rollback rehearsal, exact evidence |

TV1 scope decision: APPROVED, 2026-12-01 at reviewed HEAD `80020aa821abd28b065373db20edceed4a8999b9`, limited to four decisions above. Revised CR v0.2 confirmation: TV1_APPROVED, 2026-12-01 @ e1b7fa5a7f85af28206119c5a7f3e97be3fc9ac6. Independent stakeholder/owner acceptance: PENDING (not inferred). Source/consumer ACK TV1/2/3/4/5: PENDING, no ACK on behalf of another owner. Independent human L3 reviews: PENDING (two required on current diff). Normative synchronization: PENDING per CR-D04. CODE_AUTHORIZED, RUNTIME_INTEGRATION and MERGE: HOLD. This docs-only revision does not modify main or authorize code, migration, runtime activation or deployment.

## Subsequent technical selection record
TV1 accepted Requirements Matrix v0.3 and chose P3-D01..18 A at PR #95 @ fa751de84a965b93e633969e0039fa174b854225 (2026-12-01); [Decision Register v0.6](../../architecture/phases/phase3/PHASE3_DECISION_REGISTER.md). Foxism naming applies to product, not repository/service identifiers. CR v0.2 scope approval remains historical; this alignment is not normative synchronization. Stakeholder, specialist contracts, ACKs and human review pending; all gates HOLD.

## Final consistency and normative boundary
FPC-D05 A authorizes recording affected-source delta matrix in File15 only. Stakeholder L3 acceptance, exact consumer/owner ACKs, independent review and separate publication authorization pending. Future deltas include FR-DP-03 early unique timely dispute resolution, strict FIFO scoped Listing SKIP LOCKED restriction, preserved Phase 2 D-01/D-16, detected_at exception clock, quote/admission vs Listing creation, PERF-736-FUNDED-V1 and DEVOPS-05 topology/exact RC promotion. No automatic supersession or new requirement/task IDs. [File15](../../architecture/phases/phase3/PHASE3_RELEASE_READINESS.md).

## Current package review status
TV1 explicitly accepted Release Readiness v0.2 at PR #95 @ `90bfee86459ffe28bec76dad821c59800074e448` and selected FPC-D01..06 Option A on 2026-12-02 (Asia/Bangkok), without additional requirements. This authorizes proposal-only remediation and an 80-delivery-PR planning reference, not acceptance of the resulting exact diff, stakeholder acceptance, independent review, actual source/consumer ACK, code, runtime, registry/deployment activation or merge. All 15 original pinned document reviews are recorded; subsequent alignment diff remains subject to TV1 re-review. Current package: DESIGN_REVIEW_ONLY / CODE_HOLD / DO_NOT_MERGE.
Canonical current ledger: [File15](../../architecture/phases/phase3/PHASE3_RELEASE_READINESS.md).
