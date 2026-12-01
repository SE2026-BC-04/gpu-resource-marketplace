# Phase 3E — Job Experience, Simulation and Disputes

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV5  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

## Goal
Reuse accepted Phase 2 Simulator-local stack and Stage A only after gates; no redesign of cache, dispatch or callback semantics. Job submission funded by approved chain escrow, client full lifecycle and dispute UI, private artifact delivery. All GPU execution remains deterministic simulation. Worker signed claim != ground truth; verification and finalization remain authoritative Manager/TV3/TV2 path.

## Packages
| ID | Scope |
|---|---|
| P3E-01 | Phase 2 execution closure and E2E regression (confirm #59/#60/#73 status at gate) |
| P3E-02 | Quote/funding/intent UI and idempotent admission integration |
| P3E-03 | Job list/details, progress projection, terminal output and cancellation |
| P3E-04 | Storage upload/manifest/download, quota and temp/durable distinction |
| P3E-05 | Dispute filing/status/evidence view, correction and escrow status |
| P3E-06 | Client dashboard, history, transaction links, browser E2E |

## Lifecycle
Before job: wallet binding, quote, fund, bind, confirm, admission; browser retries reuse stable intent. Pending funding is NOT QUEUED and does not occupy capacity. After job: unchanged QUEUED -> RUNNING -> COMPLETED/FAILED, QUEUED -> CANCELLED only; no invented execution states. Separate progress stages for chain and result anchoring. On wrong network, wallet rejection, expired quote, listing paused, rejected admission, RPC failure and reorg show truthful pending/error/refund state. No wait in submission HTTP for simulator or chain confirmations; use asynchronous intent status. Existing TX-SUBMIT job creation/reference atomic. Job cancellation race only DB winner; refund only after committed CANCELLED. No refund while RUNNING; no UI action that manually forces terminal.

Simulator receives only approved dispatch fields, never protected oracle or user private wallet. Generated output is synthetic; upload only supported opaque synthetic data, no real code execution. V1 receipt bytes unchanged; do not append storage or blockchain fields without versioned CR. Artifact integrity manifest must not be represented as part of V1 unless actual existing result_digest binding proven; expose separate verified scope. Job detail displays result signature status, chain commitment status, failure taxonomy and timestamps; chain lag does not alter terminal status. If no accepted receipt, dispute not eligible. 
Dispute form only owner/eligible job within 7d, backend decides trusted time; display deadline and read-only OPEN/RESOLVED decision, no client chosen oracle outcome. Keep original receipt visible while retained; after upheld dispute show effective reputation/outcome separately. Do not disclose hidden reference or arbitrary raw evidence. Settlement awaits decision/cutoff, independent of GPU capacity. Expired history UI clearly reports retention and permanent chain link policy.

Dependencies TV1/2/3/4 IF02/04/06/07/08/09/10; R03/R04/R05/R06/R09/B02/B06/S01/U01. Exact Phase 2 dependencies and callback compatibility must be rechecked at coding gate. All NOT_RUN.

## Requirements alignment
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
Client UI exposes eligible test-credit faucet/test gas preparation, validated quote and confirmed Provider/funding admission. Input attachment is owner-authorized opaque artifact metadata only; exact internal simulation_input remains {workload_profile: demo-v1}; no arbitrary compute, no execution of uploaded file, no fake signed digest binding. Separate authoritative progress, verified receipt, anchor, dispute and settlement states; anchor retry independent of settlement, legacy exception; no chain delay changes execution state. Transaction history/explorer role-scoped and truthful. Cutover/retry and no-retrocharge scenarios mandatory; exact DTO/API pending.

## Technical alignment
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
D06 funded saga with confirmed bound escrow, D16 canonical finalized Sepolia state and explicit local policy; no legacy bypass. JWT + EOA, exact integer quote, D12 full payout/refund subject to dispute eligibility; independent anchor and settlement, no retrocharge/mandatory legacy anchor. SeaweedFS via S3 adapter after compatibility gate; opaque files, exact demo-v1 unchanged. Foxism Client UI and truthful independent states. Exact input/manifest/DTO/ABI/locks pending.

## Interface alignment
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
TV5 separate versioned Quote/Intent + funded admission; no old create bypass. Stable request/intent/escrow IDs, immutable signed terms; fixed DB admission deadline separate from chain expiry; timely bind finalized late may admit if all checks hold before DB deadline. Rebind invalidates unadmitted quote, safe reconciliation/refund; never redirect admitted funds. Preserve TX-SUBMIT/ALLOCATE/CANCEL and V1; accepted receipt and anchor obligation atomic; TX-OPEN-DISPUTE baseline name; settlement independent. Stage/immutable object attachment only, demo-v1 exact. Truthful 202 pending vs 201 committed, distinct status/expiry and replay. Exact route/DTO/status mapping pending.

## Phase 3A alignment
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
Admission Worker continues authorized durable intent when Client offline, rechecks account/role/ownership/binding without storing/replaying JWT; exact TX-SUBMIT/abort and idempotent unknown outcome TV2/5. Chain expiry 30min/DB deadline 60min calibration, timely bind late finality permitted before fixed DB deadline only, safe abort/refund. Manager/Simulator three existing loops/deadlines, V1 and demo-v1 unchanged; RPC/storage outage not global execution blocker. Maintenance prepares anchor from accepted evidence via scoped capability, independent settlement; no oracle or signer access. Pending #59/#60/#73 and other P2 dependencies require accepted evidence, not open PR baseline. TV5 UI uses independent pending/finalized/freshness projections.

## Phase 3B alignment
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
TV5 uses durable Quote/Intent, consumed escrow and atomic funded cutover, no legacy bypass; preserve Listing-before-Job for submit/cancel/dispute/finalization and accepted receipt/anchor obligation same commit. Explicit durable-to-temp immutable snapshot/copy before attachment admission, separate quota, live intent/job pin and guarded hold/delete; no file execution, demo-v1 unchanged, no storage outage blocks GPU release. Show actual pending/refund/expired/deletion status, no claim purged object or missing restore row proves no admission. Exact DTO/transaction/attachment and D15 field proof pending.

## Phase 3C alignment
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
TV5 wallet SIWE/ERC191 direct proof while JWT unchanged, exact FXTC approval/fund with signed EIP712 provider/version/deployment terms, finalized bound admission not mere tx receipt. Original payer reclaims expired-unbound; bound abort/refund only durable decision, immutable payer/payee. Accepted V1 unchanged; SHA256 length/domain encoding of exact signing bytes/raw signature and salted Keccak with independent anchorId, terminal obligation atomic, anchor independent from settlement. Invalid raw receipt does not immediately terminal/refund; preserve fallback. Effective classification determines transfer, not UPHELD/REJECTED label. UI separate test token/gas and pending/finalized/expired/quarantine; exact ABI/DTO/vectors pending.

## Phase 3D alignment — File11 review pending
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
TV5 owns v2 Quote/Intent and Client funding flow, consumes TV4 exact price/eligibility and TV2 immutable commercial/price/Provider/binding snapshot. Count <= total not current free, no quote reserve, FIFO enqueue_seq only in atomic funded admission. Strict version invalidation incl pause/resume and late signed funding; no silent reprice; durable no-Job/refund only if proven, reconcile unknown COMMIT. Registry/wallet canonical readiness gate separate from Ed25519 allocation guard; admitted jobs continue under P2 even if chain/price changes. Candidate v2 routes and shared legacy fencing, assigned Jobs role projection for TV4, truthful independent anchor/settlement/dispute and no compulsory filing; exact API/DTO/status/ownership/ACK pending.
