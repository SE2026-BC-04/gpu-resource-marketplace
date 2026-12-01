# Phase 3 Cross-owner Interfaces

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV1  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

Conceptual contracts only. Existing API paths, DTOs, JWT, Phase 2 wire, locks and transactions unchanged until approved delta. Names below are design identifiers, not implemented paths.

| ID | Source -> consumer | Proposed handoff / invariant |
|---|---|---|
| P3-IF-01 | TV3 -> TV2/5 | WalletChallenge(account, chain, nonce, domain, expiry), atomic one-use verification, binding version |
| P3-IF-02 | TV4/5 -> TV2/3 | Quote(intent UUID, opaque escrow id, listing version, payer/provider wallet snapshot, exact integer units, expiry); ownership/server-derived price |
| P3-IF-03 | TV3 -> TV1/2 | ABI, chainId, contract address/version, confirmed events with blockHash/logIndex and opaque id; no raw user/job id |
| P3-IF-04 | TV1 -> TV2/5 | ConfirmedFunding + bound state, canonical version, idempotent admission; TX-SUBMIT rechecks quote/listing/pause/ownership and atomically creates reference/job |
| P3-IF-05 | TV2 -> TV1/3 | Transactional chain outbox event (kind, immutable opaque id, payload digest, generation, lease fence); no RPC in transaction |
| P3-IF-06 | TV3/5 -> TV2/1 | Accepted verified terminal receipt commitment request; preserve original V1; no unverified anchor |
| P3-IF-07 | TV5 -> TV2/3 | TX-FILE-DISPUTE uses trusted locked DB clock, one/eligible/owner; adjudicator sees only scoped immutable evidence |
| P3-IF-08 | TV2/3 -> TV1 | SettlementDecision(effective classification, dispute state, cutoff, generation); atomic close decision + outbox; cannot race filing |
| P3-IF-09 | TV2 -> TV5/4 | Object manifest/ACL/upload and download authorization, bounded short-lived URL, no oracle exposure |
| P3-IF-10 | TV1/2 -> UI | Read models for separate job/escrow/anchor/dispute status, stale timestamp, sanitized public chain link |
| P3-IF-11 | TV3 -> TV1/4 | Confirmed canonical opaque Provider registry/wallet/version snapshot for new funded admission; DB capacity/reputation remain authoritative |
| P3-IF-12 | TV1 -> TV2/3/4/5 | Bounded worker lifecycle, readiness, retry/dead-letter, config and version gates |

## Proposed admission saga
1. Authenticated request creates expiring intent and server quote; validate listing/role, no capacity reservation. Snapshot payee and pricing/version. Use random opaque escrow ID (not UUID of Job).
2. User approves exact test-token allowance and deposits against intent terms authenticated by contract (EIP-712 signed quote candidate; exact authenticated terms mechanism under IF02/03 review). Contract forbids altered payer/payee/amount/chain/expiry and duplicate ID.
3. Indexer verifies canonical deposit. Relayer binds escrow before quote expiry; wait required confirmation. Unbound expired escrow may refund to original payer; bind/refund race mutually exclusive on-chain.
4. Only after canonical bound confirmation may TV2 TX-SUBMIT create a single QUEUED job and protected reference; revalidate listing/owner/price/version and role. Lock intent row, maintain existing listing/job lock order by explicit cross-review; no network I/O. Stable unique intent->job mapping. If admission refused, persist ABORTED and refund request; bind alone never guarantees capacity. Crash after binding resumes admission or durable abort; no second job.
5. No unilateral refund for bound escrow during admitted job. Terminal decision or durable no-job abort authorizes settlement/refund. If chain unavailable display pending; never bypass funded path. Deep reorg freezes affected financial commands and reconciles; no undoing terminal job or double release. Bound but no job recovery SLA and escalation pending.

## Settlement race
After terminal, derive eligibility and effective classification in DB. For accepted receipt, lock Job before trusted clock; filing allowed only t < terminal+7d. Settlement eligibility requires t >= cutoff and no OPEN dispute, or a resolved unique dispute with no possible new filing (selected D12). Effective SUCCESS pays immutable payee in full; effective faults, committed cancellation and durable no-Job abort refund original payer in full, subject to applicable eligibility. Persist unique immutable settlement instruction and outbox under same transaction as adjudication/eligibility decision. Chain rechecks escrow state and unique action. No execution callback can release tokens directly. For cancellation/no eligible receipt, refund only after durable terminal/no-job decision. Retention cannot erase OPEN dispute evidence or necessary pending obligation state; D15 must approve separate minimal financial/anchor retry data, not indefinite detailed Job evidence. Anchor confirmation is not a settlement precondition (RM-D07); separate idempotency, retry and status.

## State and error presentation
Independent intent, job, receipt verification, anchor, dispute, settlement states. Distinguish pending confirmation, rejected admission, refundable, tx reverted, RPC unavailable, reorg review; no fake success. Existing Phase 1/2 API behavior migration and versioning need explicit L2 delta. Idempotency keys scoped by authenticated account + operation + payload hash; conflicts reject. Stable operation IDs and lease fences; browser cannot choose terminal outcome/settlement.
 
ACK register: all P3-IF-01..12 PENDING; source and all listed consumers must ACK exact revised HEAD; no code before approved API/DB/ABI contracts.

## Requirements alignment (not final interface approval)
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
IF02/04 must validate integer base-unit quote, provider readiness and durable cutover; IF01/03/11 require reviewed bounded faucet/test gas handoffs and confirmed Provider reference for new admissions; IF06 must preserve eligible accepted-receipt anchor retry independent of IF08 settlement, including after detailed expiry under D15; IF09 attachment is opaque metadata only, no change to demo-v1 dispatch; IF10 independently projects progress, verification, anchor, settlement, storage and role-scoped history/explorer. Exact DTOs/ABI, gas/faucet interfaces and acceptance remain pending. All ACKs pending.

## Technical alignment — File06 review pending
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
IF01 JWT+EOA proof, active binding uniqueness/rebind; IF02/04 exact base-unit quote -> fund -> bind -> canonical finalized admission (Sepolia, explicit local policy), durable abort/refund and no legacy bypass; IF03 ABI/manifest of four non-upgradeable contracts; IF05/06/08 independent durable commitment and fixed-price settlement actions with minimal D15 retry records; IF07 dedicated scoped adjudication; IF09 SeaweedFS private S3 adapter gated compatibility; IF10 Foxism read models; IF11 mandatory canonical Provider reference; IF12 isolated bounded runtime. Exact DTO/ABI/locks/keys/roles/timeouts, compatibility tests and actual source/consumer ACKs pending; no new code contract approved.
