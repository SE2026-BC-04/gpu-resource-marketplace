# Phase 3D — Marketplace, Provider and Resource Management

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV4  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

## Goal
Finish catalog, listing management and provider dashboards; maintain strict per-listing FIFO and PostgreSQL capacity. Blockchain registry is a reference to provider wallet/opaque resource identifier, not scheduling authority. Worker remains existing role; no public registration, real GPU detection, live prices, hardware attestation, auto-matching, multi-worker jobs, backfilling or fair-share.

## Packages
| ID | Scope |
|---|---|
| P3D-01 | Verify Phase 2 Scheduler integration and pause/cancel/allocate races |
| P3D-02 | Listing card/detail, filters/search, availability and owner-safe CRUD |
| P3D-03 | Exact simulated integer price/quote snapshot with TV2/3/5 |
| P3D-04 | Provider registry/wallet state, provider listing/assigned-job dashboard |
| P3D-05 | Reputation display and network overview from real DB/read models |
| P3D-06 | Role UI/browser/acceptance and handoff |

## Behaviors
Listing ACTIVE/PAUSED unchanged: pause blocks new submission and allocation, running finishes. Capacity edit cannot drop below allocated or largest queued request per baseline, model/VRAM edit guard preserved. Quote does not reserve capacity; funding confirmation requires fresh admission recheck. Price/worker address snapshot immutable in escrow; listing changes either invalidate stale quote before admission and refund or follow approved version policy; no silent reprice. UI show counts from backend and stale indicator; no hardcoded capacity or chain derived availability. Reputation N/A at denominator zero; lifetime aggregates remain after history purge; disclose cannot reconstruct deleted evidence. Exclude invalid receipt/noneligible outcomes. Provider sees only owned listings/assigned jobs and appropriate escrow status; no client file/secret/oracle.

## Pages
Marketplace list/detail (filters, cards, detail CTA), provider overview, create/edit listing, pause/resume confirmation, assigned jobs, reputation, wallet status, transaction links, public network aggregate view. Use shared Foxism design system with Inferix reference and test-only token labels. No false live network claims; all GPU data explicitly simulated. Verify responsive, loading/empty/error, 401/403, stale pending chain; keyboard accessible.

Dependencies TV1 runtime/indexer and shell, TV2 quote/schema/queries, TV3 wallet/registry/escrow, TV5 job admission. ACK IF02/10/11/12; R01/R02/R07/R09/B01/U01. All tests NOT_RUN.

## Requirements alignment
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
RM-D04 requires valid server-side integer-unit price for a listing to admit a new funded Job; quote derives from GPU count and requested duration, with immutable version and bounded arithmetic. Legacy listings without valid price cannot admit new funded Jobs until corrected, without cancelling existing work or inventing a new Listing state. RM-D06 confirmed on-chain opaque Provider reference/wallet version required for new funded admission; unavailable/stale/reorg state fails closed for affected admissions, DB remains authority on capacity and reputation. Exact readiness, price range and migration policy pending. Optional on-chain reputation snapshot not release blocker.

## Technical alignment
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
D13 JWT + verified EOA binding, D16 canonical finalized Provider readiness on Sepolia and explicit local policy. D12 fixed-price integer quote based on count/duration; immutable payer/payee/version, effective SUCCESS full payout and faults/cancel/abort refund subject to eligibility. GPURegistry is mandatory, capacity/reputation DB authority. No additional token economics or real GPU. Price denomination/range and cutover remain review items.

## Interface alignment
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
TV4 source IF02 exact price and versioned Listing/Provider snapshot for EIP-712 quote, consumer IF01/03/04/08/09/10/11. No quote capacity reserve; canonical finalized Provider readiness and valid price gate only new admission. Rebind payer/payee or stale versions invalidate unadmitted quote; admitted immutable escrow and DB Listing capacity/reputation unchanged. Exact price/version/locking and UI DTO review pending.

## Phase 3A alignment
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
TV4 source price/listing/Provider readiness versions and FIFO; Admission Worker consumes durable intent with locked recheck of canonical finalized Provider/funding generation and current price/binding. Rebind invalidates unadmitted quotes; no cancellation of admitted execution. 30/60min calibration candidates only; UI/status from IF10, no pending observer authority. Preserve Manager scheduler scan/default FIFO and capacity budget; TV4/2/1 joint pool/fairness sizing and accepted Phase2 dependency gate pending.

## Phase 3B alignment
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
TV4 supplies exact positive price in integer base units per GPU-second, price/listing version and Provider/wallet readiness; separate field from mock_price_per_hour (no auto conversion). READ COMMITTED preserve Worker advisory/Listing-before-Job and strict FIFO; rebind/pause/admission race proof with TV2. Lifetime reputation only DB, correction once and no decrement on purge. Exact DDL/price bounds/locking ACK pending.

## Phase 3C alignment — File10 review pending
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
TV4 quote price exact integer FXTC base units (18-decimal candidate); no auto conversion mock price. Immutable EIP712 includes Provider ref/version/payee and deploymentId, active/version/payee verified at fund and bind, current canonical readiness and listing/binding/price rechecked at admission. Registry not capacity/FIFO/reputation authority; rebind cannot retarget admitted payout. Provider receives full payout iff effective SUCCESS and eligible. Candidate faucet for verified CLIENT only, native gas separate; no real value. Exact price bounds, registry readiness/role UI and test evidence pending.
