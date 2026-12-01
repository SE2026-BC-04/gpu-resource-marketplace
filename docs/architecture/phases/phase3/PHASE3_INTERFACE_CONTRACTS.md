# Foxism Phase 3 — Cross-owner Interface Contracts

**Version:** v0.2 / 2026-12-01  
**Owner:** TV1 coordinates TV2–TV5  
**Status:** DRAFT / TV1_INTERFACE_V0.2_APPROVED / CODE_HOLD / DO_NOT_MERGE  
**Evidence:** documentation review only; all new contract, compatibility, race, migration and runtime tests NOT_RUN.  
**Accepted baseline (unchanged):** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).  
**Reviewed proposal:** PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`, 2026-12-01. TV1 explicitly accepted Decision Register v0.6 at this HEAD and selected IF-D01..09 all A; no additional requirements stated. TV1 accepted revised v0.2 at PR #95 @ 319af509e091e655a1e1dcc4710d65fe5c22fe5d on 2026-12-01; subsequent Phase3A alignment does not independently approve changed text. No independent approval inferred.

## 1. Authority and selected decisions
[Master Architecture](PHASE3_MASTER_ARCHITECTURE.md), [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md), [Decision Register](PHASE3_DECISION_REGISTER.md), [README](README.md) and [CR](../../../development/change-requests/CR-P3-BLOCKCHAIN-01.md) govern proposed scope. Existing [API](../../../design/api-contract.md), [DB](../../../design/database-design.md), [Phase 2B–2E](../phase2/) and [oracle source sync](../../decisions/DEC-P2-L2-SOURCE-SYNC-01.md) remain normative until CR-D04. Existing JWT, V1 signed result, exact demo-v1, FIFO, trusted time, role/lock boundaries and 7d/23d policies preserved. No implementation, migration, runtime or merge authority from this file.

| Decision | Selected A / implication |
|---|---|
| IF-D01 | Exactly 12 top-level interface IDs; faucet/gas, registry and other sub-contracts inside these IDs |
| IF-D02 | EIP-712 signed quote binds opaque escrow ID, payer/payee, exact amount, chain, contract and expiry |
| IF-D03 | Separate Quote/Intent flow and versioned admission contract; no new unfunded Job path after cutover |
| IF-D04 | Separate chain fund/bind expiry and fixed persisted DB admission deadline; timely bind may admit after chain expiry if finalized and otherwise valid before DB deadline |
| IF-D05 | Stable business/action identity, payload fingerprint, durable mapping and unknown-outcome reconciliation; minimum retention D15 |
| IF-D06 | Atomic event/projection/checkpoint, generation fencing, locked admission recheck; fail closed on stale/reorg |
| IF-D07 | Durable anchor obligation in accepted terminal commit; settlement decision/outbox atomic; independent chain actions |
| IF-D08 | Reserve quota, staging upload, immutable finalize; conditional presigned URLs and backend proxy where access needs immediate authorization |
| IF-D09 | Client or Provider wallet rebind invalidates unadmitted quotes, safe refund; admitted escrow payer/payee unchanged |

## 2. Interface inventory and contract conventions
Source owners maintain contract semantics, not necessarily runtime caller. TV2 owns DB UoW/SQL/grants; TV1 orchestration; TV3 cryptographic/ABI/security contract; TV4 marketplace policy; TV5 Jobs/Simulator/UI. All actual source and consumer ACKs pending. Added consumers require confirmation in specialist review; no ACK fabricated.

| ID | Source -> consumers | Handoff and candidate acceptance groups |
|---|---|---|
| P3-IF-01 | TV3 -> TV2/5/4/1 | EOA wallet binding, bounded faucet/test gas; B01/B03/B07 |
| P3-IF-02 | TV4/5 -> TV2/3/1 | Quote/Intent, exact authenticated terms; R03/B02 |
| P3-IF-03 | TV3 -> TV1/2/4/5 | Four-contract ABI, manifest and canonical event envelope; B03/B04/B05 |
| P3-IF-04 | TV1 -> TV2/5/4/3 | Finalized funding and versioned atomic admission; R02/R03/B02 |
| P3-IF-05 | TV2 -> TV1/3 | Durable action/outbox, nonce and lease reconciliation; B05/R11 |
| P3-IF-06 | TV3/5 -> TV2/1 | Accepted V1 receipt and independent durable anchor; R05/B04/B05 |
| P3-IF-07 | TV5 -> TV2/3/1 | Open dispute and scoped adjudication; R06/R07/R08/B06 |
| P3-IF-08 | TV2/3 -> TV1/4/5 | Immutable effective settlement decision, outbox and projection; B03/B06 |
| P3-IF-09 | TV2 -> TV5/4/1 | Dual-storage manifest/quota/ACL, immutable object lifecycle; S01/S02/R08 |
| P3-IF-10 | TV1/2 -> TV4/5/3 | Role-scoped independent status/read models; R09/U01 |
| P3-IF-11 | TV3 -> TV1/4/2/5 | Canonical Provider reference and wallet version/readiness; B01/B05/R01 |
| P3-IF-12 | TV1 -> TV2/3/4/5 | Bounded process lifecycle and subsystem readiness; R11/R13/R14/B05 |

Below are logical DTO names/fields and error families, not frozen routes, JSON casing, Solidity signatures, physical columns or grants. Version every public/internal contract and chain deployment manifest. Reject unknown version, unexpected fields and unsafe type conversions; additive change only if reviewed compatible, otherwise explicit versioned migration. IDs are opaque and namespace-scoped; distinguish internal account/job UUIDs from random public opaque chain IDs. Canonical addresses/bytes, bounded positive integer count/duration, exact uint256-compatible amount base units encoded as decimal string over JSON (no floats/JS Number for money), checked arithmetic/ranges. Timestamps UTC with explicitly named authority; chain expiry in block time, DB deadlines from trusted clock, client clock display only. Authentication/authorization before expensive work and again at mutation under applicable locks. No credentials, raw oracle/receipt/PII on chain or in public error logs.

## 3. Twelve detailed logical interfaces

### IF-01 Wallet Binding, Faucet and Test Gas
- Call: JWT-authenticated API requests WalletChallenge; browser signs EOA proof; TV3 verifies exact signed message/context outside locks; TV2 rechecks and consumes challenge and updates binding atomically. Request context derived from auth, not caller-supplied account authority.
- Input WalletChallengeRequest(chainId, address, purpose); WalletProof(challengeId, signature, message). Stored challenge binds account/domain/URI/chain/address/purpose/nonce/expiry. Output WalletBinding(bindingId, chainId, address, version, verifiedAt, status). Unique active account/chain and address/chain. SIWE-style schema still File09.
- Sub IF01-a: rebind fresh proof; version change invalidates unadmitted payer or payee quotes; logical version fencing is mandatory, eager mass update not required. Concurrent rebind/admit serializes. Existing admitted escrow immutable; do not revoke owed payout/refund. No claim that a signed but stale quote is instantly revoked on chain: it may fund until chain expiry; discover and safely refund through IF04.
- Sub IF01-b: FaucetClaim(auth account, active binding version, stable claim key), output durable claim/action ID and pending/finalized/rejected status. Atomic eligibility, cap/cooldown reservation and mint obligation; replay same claim returns existing result, changed payload conflicts; unknown outcome reconciled before another claim. Token mint role independent. Sub IF01-c: TestGasReadiness(chainId, wallet, observedAt, status, supported provisioning path); native gas distinct from ERC-20, no guaranteed public gas or real-money payment. If a gas provisioning action exists, same durable identity and bounded authorization principles apply. Limits/eligible roles/source pending.
- Errors: INVALID_WALLET_PROOF, CHALLENGE_EXPIRED, NONCE_REUSED, WALLET_ALREADY_BOUND, WRONG_CHAIN, FAUCET_LIMIT_REACHED, GAS_UNAVAILABLE. Dependencies: Phase1 JWT/RBAC, D04/D13, IF03/05/11; acceptance: challenge replay/expiry, concurrent bindings/rebind, claim races and separate gas.

### IF-02 Quote and Job Intent
- Call: TV5 authenticated Client -> TV4 pricing/readiness policy -> TV2 persisted immutable intent/quote -> TV3 quote signing capability -> Client. No Job or GPU reservation. Price = positive checked integer base units per GPU-second * count * requested duration. Validate Listing ACTIVE, owner role, count/duration bounds, canonical Provider readiness, active payer/payee bindings; snapshot pricing/listing/registry/binding versions.
- Input QuoteRequest(listingId, gpuCount, durationSeconds, optional authorized opaque attachment reference, requestKey). Output JobQuote(intentId, quoteId, escrowId, listingId/version, providerReference/version, payer/payee binding versions and addresses, count, duration, unitPrice, amountBaseUnits, chainId, escrowContract/version, chainExpiry, admissionDeadline, quoteStatus, authenticatedTerms). Internal IDs/versions remain off-chain unless explicitly approved opaque encoding; never disclose raw Job UUID. Exact optional attachment/quote API pending.
- TV2 persists intent and quote snapshot in short UoW, TV3 signs outside locks, recheck version/deadline and publish usable signed quote only after durable state; no external signing service under DB locks. Quote immutable once issued; retry same request fingerprint, no silent price changes.
- IF-D02 selects EIP-712, not on-chain pre-registration. Typed domain includes chainId and verifyingContract, protocol name/version; message binds random opaque escrow ID, payer, payee, exact amount, chain expiry and any additional nonprivate version/nonce terms required by reviewed ABI. ComputeToken fixed/allowlisted by contract configuration; exact typed schema, digest, signatures, rotation and test vectors File09. Backend must independently verify computed amount and domain, contract must enforce signed terms and caller. EIP-712 domain separation alone does not prevent replay: unique escrow and expiry/role checks required.
- Errors: LISTING_PAUSED, PRICE_NOT_CONFIGURED, PROVIDER_NOT_READY, PRICE_VERSION_CHANGED, QUOTE_EXPIRED, IDEMPOTENCY_CONFLICT. Dependencies IF01/03/11; acceptance altered signed field/domain, stale quote, rebind and concurrent quote retries.

### IF-03 Four-contract ABI and canonical events
- Source TV3 publishes versioned source/ABI/bytecode hash, chain ID, contract address/version, allowed functions/events, roles and deployment manifest for ComputeToken, GPURegistry, JobEscrow, ResultAnchor. TV1/2 index/relay, TV4/5 UI wallet calls. Candidate operation names (not ABI): token claim/mint/approve/balance; register/update Provider; fund/bind/reclaim/refund/payout; publish/query commitment.
- Input RawChainObservation(chainId, contractAddress/version, txHash, successful receipt status, blockNumber/hash, logIndex, event signature, decoded bounded fields, observedAt, finality context); output ValidatedEvent or pending/rejected/quarantined observation. Verify manifest, receipt/log association, typed payload, canonical block and required finality via approved RPC; never trust browser tx hash or decode alone.
- RPC outside UoW. Atomically persist event identity, projection and contiguous checkpoint advancement for the same validated batch/generation. Identity scopes chain/contract/version/blockHash/txHash/logIndex; semantic action ID separate. Duplicate replay no effect; conflicting same identity/payload quarantined. Verify parent continuity/common ancestor, no advancing past unprocessed events. Unfinalized display cannot grant admission.
- Errors: WRONG_CHAIN, UNKNOWN_CONTRACT_VERSION, INVALID_EVENT, TX_REVERTED, FINALITY_PENDING, RPC_UNAVAILABLE, REORG_DETECTED. Dependencies D02/03/16/18, IF05/11; acceptance wrong ABI/address, duplicates, gaps, stale worker and reorg.

### IF-04 Finalized funding and admission
- Call: Client fund against IF02 signed terms -> TV1 canonical deposit verification -> authorized bind while chain-valid -> finalized canonical BOUND projection -> TV2 funded variant of TX-SUBMIT -> TV5 read result. No chain or storage RPC under domain locks. Public Sepolia requires finalized canonical Provider and funding; explicit Anvil test policy, not public consensus claim.
- Input ConfirmedFunding(intentId, escrowId, chain/contract/version, payer/payee, amount, deposit and bind event identities, chainGeneration, projectionVersion, finalizedBlock context, observedAt); output AdmissionResult(intentId, ADMITTED / ALREADY_ADMITTED / PENDING / ABORTED_NO_JOB, retained jobId if authorized and present, reason, refundActionId if applicable). Do not accept funding flags from browser.
- One reviewed short UoW rechecks durable cutover mode, unique intent, funding generation/version, canonical readiness/freshness, current Listing/price/Provider and wallet versions, auth, quote/expiry rules, attachment ownership if used. Commit exactly one QUEUED Job, immutable reference and intent->Job/admitted marker, or durable mutually exclusive no-Job abort with applicable refund obligation. Same intent cannot both admit and abort. Preserve baseline Listing-before-Job and Worker advisory where required; TV2 designs complete order. No capacity reservation or FIFO entry before commit; existing TX-ALLOCATE unchanged.
- Separate versioned Quote/Intent and funded admission contracts; exact URL/DTO delta pending. At cutover all new create paths fail closed unless funded; pre-cutover identical retained retries return existing Job (not a new unfunded Job). Legacy no retrocharge or fake chain record; old execution unaffected. After purge no recreated Job from consumed funded escrow.
- Errors: FUNDING_NOT_FINALIZED, ESCROW_NOT_BOUND, ADMISSION_EXPIRED, LISTING_PAUSED, STALE_FUNDING, WALLET_VERSION_CHANGED, IDEMPOTENCY_CONFLICT. Transient inability to establish funding/readiness is pending/blocked, not automatically permanent abort. Definitive refusal or fixed deadline yields durable abort only after reconciling ambiguous commit; refunds depend on canonical escrow branch (Section 4). Dependencies IF01/02/03/05/09/11; acceptance atomic admission/abort/rebind/reorg/cutover and crash recovery.

### IF-05 Durable chain action and outbox
- Input ChainAction(actionId, kind, opaque subject, chainId, contract/version, immutable payload + fingerprint, generation); kinds include bind, abort refund, payout/refund, anchor, registry and mint as applicable. Output claim(actionId, leaseOwner, leaseVersion, leaseUntil), submission attempts and canonical effect status. Different action IDs for anchor vs settlement; one terminal settlement action per escrow/version, not one per retry.
- Business transaction creates durable obligation/action atomically. Claim locks outbox only; CAS fence on every owner update; no subsequent domain lock under claim transaction. Durable nonce reservation/serialization per chain/signer account, persist exact intent and signed tx identity before broadcast; protect signed tx data/keys. Sign/RPC outside UoW. Replacement same authorized action, nonce and semantics, fee policy reviewed; never send different payment for ambiguous nonce. No exactly-once network promise.
- Separate transaction observations (broadcast pending, unknown, mined, reverted, replaced, finalized, reorg) from immutable action state (pending/claimed/retry/confirmed/quarantined candidate). Reconcile unknown DB commit or broadcast using stable action and canonical contract state before retry; stale lease/generation updates affect zero rows. Receipt success alone is not verified business effect. Preserve old-version obligations across redeploy.
- Errors: LEASE_LOST, NONCE_CONFLICT, BROADCAST_UNKNOWN, TX_REVERTED, ACTION_CONFLICT, REORG_QUARANTINED. Dependencies IF03 and producers IF01/04/06/08/11; acceptance unknown commit/broadcast, duplicate delivery, replacement and lease takeover.

### IF-06 Accepted receipt and mandatory independent anchor
- TV5/TV3 provide exact Signed Result V1 canonical bytes/signature and V-OUT result; TV2 rechecks locked current Job/Attempt/key/context, accepted-result uniqueness and terminal rules. A cryptographically valid claim is not proof of oracle correctness.
- Input AcceptedEvidence(receiptId, immutable accepted evidence fingerprint/bytes, locked context, chain/anchorContract/version, opaque anchorId, commitment preparation context); output durable AnchorObligation(actionId, stable versioned commitment or immutable preparation descriptor, status). Only eligible accepted verified funded-mode receipt, never invalid/unaccepted receipt or mandatory legacy backfill. Salt/domain/encoding vectors pending D08/File09.
- In same TX-FINALIZE commit as accepted receipt, terminal state, once-only release and applicable reputation effect, persist lightweight durable anchor obligation and sufficient immutable preparation material/locator. If commitment not yet computed, idempotent durable preparation must create fixed salt/digest before evidence expiry; no RPC/remote signer dependency under domain locks. External anchor failures cannot hold allocated GPU or alter terminal truth. Failed DB commit rolls back all its effects; normal DB recovery applies. No generic catch that silently drops obligation.
- Anchor retry independent of settlement and dispute, original V1 never modified. D15 requires explicit minimum retry/proof policy before code; prepare commitment while evidence retained, keep only approved minimum payload across expiry; no reconstruction from deleted evidence or indefinite full-history hold.
- Errors: RECEIPT_NOT_ACCEPTED, CONTEXT_CHANGED, COMMITMENT_CONFLICT, ANCHOR_PENDING/RETRY. Dependencies accepted Phase2 V1/V-OUT, IF03/05; acceptance terminal crash, replay, independent anchor/settlement, expiry and no raw data exposure.

### IF-07 Dispute filing and scoped adjudication
- Input OpenDispute(auth Client, retained Job ID, command identity); output DisputeView(disputeId, OPEN/RESOLVED, deadline, resolution/effective classification as authorized). TV5 calls TV2 TX-OPEN-DISPUTE (TX-FILE-DISPUTE is an alias only; use baseline name); TV3 supplies dedicated adjudicator comparison policy/capability, TV1 schedules bounded work.
- Lock Listing then Job per baseline, then capture DB clock, require owner, terminal eligible accepted retained receipt/evidence, unique dispute and terminal_at <= decision_at < terminal_at+604800s. No client or chain clock. Commit OPEN atomically; never reopen/replace. Scoped adjudicator reads only eligible immutable evidence under reviewed capability, compares receipt with protected reference; UPHELD mismatch, REJECTED match. TX-RESOLVE-DISPUTE rechecks identity/state/eligibility and atomically commits resolution and applicable contribution/aggregate correction once; if settlement eligible create decision/outbox in same commit or a separate reviewed serialized eligibility operation. Do not resolve against mutable or expired evidence.
- Manager/Finalizer, API general role, Client/Worker/Admin/Simulator have no broad oracle SELECT. demo-v1-public1 publicly reproducible; row isolation is integrity/access control, not anti-cheat or hardware proof. Preserve OPEN hold, retry/alert and cleanup semantics.
- Errors: DISPUTE_NOT_ELIGIBLE, DISPUTE_WINDOW_EXPIRED, DISPUTE_ALREADY_EXISTS, EVIDENCE_UNAVAILABLE. Dependencies IF06, D14, IF08; acceptance exact cutoff, filing/settlement race, restart/duplicate correction, role tests.

### IF-08 Settlement decision and delivery
- Input SettlementContext(escrowId, immutable payer/payee/amount, effective outcome, accepted receipt eligibility, dispute state, trusted cutoff/decision instant, chain generation); output SettlementInstruction(actionId, escrowId, PAYOUT/REFUND, amountBaseUnits, recipient, decisionVersion, chain/contract/version, payload fingerprint). TV2/3 decide, TV1 relays, TV4/5 read through IF10. Browser/Simulator never chooses recipient or outcome.
- For eligible accepted receipt, serialize on the same Listing-before-Job lock order as IF07, read fresh DB clock: at/after cutoff with no OPEN dispute OR earlier after unique timely dispute RESOLVED. OPEN always holds. Use corrected effective classification; UPHELD is not automatically refund. Effective SUCCESS pays all to immutable payee; faults refund all to original payer. Committed QUEUED cancel, durable no-Job abort and terminal no eligible receipt refund via separate safe eligibility without artificial seven-day hold. Unsafe finance/reorg blocks delivery, not existing execution/reputation.
- Unique immutable decision and outbox same transaction; if resolution makes eligible, can commit decision with correction under approved lock order. No duplicate terminal instruction or contradictory action. Contract rechecks legal escrow state/role and unique terminal effect; anchor confirmation neither required nor blocked by settlement. No blind bound timeout refund. Preserve D15 minimum obligations independent of purged Job.
- Errors: DISPUTE_OPEN, SETTLEMENT_NOT_ELIGIBLE, SETTLEMENT_CONFLICT, ALREADY_SETTLED, FINANCIAL_QUARANTINE. Dependencies IF04/05/07; acceptance simultaneous cutoff filing, corrected result, all outcomes, duplicate payouts/refunds and reorg.

### IF-09 Dual storage and immutable artifacts
- Input ReserveUpload(auth owner, purpose TEMP_JOB/DURABLE_USER, declared size/type/digest, scoped reference, requestKey), output UploadReservation(objectId, reservationId/version, server-selected staging key, allowed transfer/expiry). FinalizeUpload(reservationId, observed immutable object version/digest/size), output ObjectManifest(objectId, owner/purpose, immutable content identity, lifecycle, integrity, authorization scope). User object names never authority/path. Attach/export/delete/download are owner-scoped commands; exact DTOs/size/quota/TTL pending.
- TX-STORAGE-RESERVE atomically checks used+reserved quota, creates reservation. Upload to unique staging key outside DB lock; size/hash verified against actual bytes, not browser metadata. Move/copy to backend-controlled immutable object or use validated immutable version; validate the exact final content and reference that version, not a mutable key that a still-valid upload URL can overwrite. TX-STORAGE-FINALIZE rechecks reservation/version/ownership/quota and atomically records manifest, consumes reservation once. Handle crash at each transfer/finalize boundary by reconciliation, bounded orphan cleanup and release.
- Use presigned access only when compatible with ACL/expiry/size/integrity requirements; private buckets/credentials; short TTL. A previously issued presigned URL is a capability and may remain valid to expiry. Stop issuing new access on revoke/delete/hold restrictions; for immediate authorization at access time use bounded backend streaming/proxy (cannot recall bytes already delivered or guarantee cancellation of in-flight transfer). No arbitrary path, raw oracle, public bucket or cross-tenant URL.
- TEMP_JOB follows retention and OPEN-dispute evidence hold; durable storage separate quota/delete. Race attach/finalize/delete/hold with locked eligibility/version. Delete saga mark/restrict new access -> object delete outside transaction -> confirm exact object/version deletion -> complete/tombstone/accounting once. Preserve OPEN evidence; no irreversible delete until legal eligibility established and hold/deletion protocol serialized. Pending failure not reported as deleted. D15/D17 exact backup, copy policy and quota accounting timing File08; SeaweedFS compatibility gate required.
- Attachment only opaque authorized metadata; internal simulation_input remains exactly {"workload_profile":"demo-v1"}; no executable workload and no unapproved binding to signed digest.
- Errors: QUOTA_EXCEEDED, OBJECT_NOT_FOUND, DIGEST_MISMATCH, UPLOAD_EXPIRED, STORAGE_UNAVAILABLE, OBJECT_HELD, OBJECT_VERSION_CONFLICT. Dependencies IF04/06, D07/15/17; acceptance overwrite race, quota concurrency, orphan/delete retry, access revocation and hold.

### IF-10 Role-scoped read models and API
- Input authenticated role/owner, resource locator, validated pagination/filters; output versioned projection containing independent intent/funding, execution, verification, anchor, dispute, settlement, storage states plus source observedAt, projection version/finality/freshness and safe explorer link when allowed. Include role-scoped transaction history, wallet/faucet/gas/readiness. No fake execution percent or combined SUCCESS. Preserve legacy visibility and no fictitious escrow.
- SQL query enforces role/ownership, consistent snapshot where fields need one transaction, no mutation or RPC per dashboard refresh. Distinguish unknown/pending/stale/quarantined/not-applicable and expired retained history; only label finalized when policy satisfied. Public aggregate view sanitized; no internal IDs/PII in public explorer links; allowlisted chain explorer. No secrets/oracle/raw service error in output.
- Errors follow API policy (401/403/404, validation, dependency not ready). RPC unavailable is truthful chain freshness/status where DB read remains valid; don't fail whole read merely because anchor pending. Dependencies IF01/03/04/06/07/08/09/11/12; acceptance role leaks, independent statuses and stale/reorg/legacy cases.

### IF-11 Provider Registry/readiness
- Input ProviderRegistration(auth Worker, active verified EOA binding/version, random opaque providerReference, registry/chain version, command identity); output ProviderProjection(reference, payee/address, binding/registry version, canonical event/finality/generation, observedAt, readiness). TV3 registrar/ABI, TV1 relay/index, TV2 persistence, TV4 Listing policy and TV5 admission. No public Worker signup.
- Durable register/update request with role/version recheck; on-chain call outside UoW. IF03 event/projection/checkpoint atomic; IF04 locked recheck of canonical finalized readiness, wallet/registry version and priced ACTIVE Listing. Rebind invalidates old unadmitted quotes; admitted escrow immutable. No registry or wallet change cancels already admitted execution. Projection not ready/stale/wrong chain/reorg blocks affected new admission. Capacity, FIFO, ACTIVE/PAUSED and lifetime reputation remain DB authority; no mandatory reputation snapshot.
- Errors: WALLET_NOT_VERIFIED, PROVIDER_NOT_REGISTERED, REGISTRY_PENDING, REGISTRY_STALE, PROVIDER_VERSION_CHANGED. Dependencies IF01/03/05; acceptance wrong role, binding update races, reorg and no retargeting old escrow.

### IF-12 Runtime lifecycle and resource isolation
- Input validated config, dependency/ABI/schema/chain manifest, separate bounded budgets (executor/pool/queue/cadence/timeouts), component lifecycle identity; output handle, readiness/liveness, bounded cycle result and drain status. TV1 supervisor/orchestration, TV2 UoW/leases, TV3 capabilities, TV4/5 policies/execution. Manager Phase2 scheduler/dispatch/inbox loops preserved.
- Each unit of work owns short UoW, no shared concurrent Session; external RPC/object transfer/HTTP outside locks. Separate chain/adjudication/cleanup credentials and budgets; no broad Manager oracle access. Stop new work, bounded drain/cancel, persist unfinished durable actions; recovery reclaims leases, checks ambiguous outcomes and fences stale workers. Subsystem-specific readiness; no external RPC liveness dependency for running Job finalization. DB unavailable fails closed.
- Errors: INVALID_CONFIG, DEPENDENCY_NOT_READY, WORKER_SATURATED, LEASE_LOST, SHUTDOWN_TIMEOUT. Metrics queue age, finality lag, orphan/hold/backlog, timeouts, retries, no sensitive data. P3A-D01 selects Gateway, Admission Worker, Adjudicator, Maintenance as four separate shared-backend processes; P3A-D05/D07 select calibration budgets and process-local heartbeat/fail-fast with bounded drain candidates. Exact grants, retry/escalation, health transport and measured release values pending. Acceptance restart/shutdown/saturation, independent failure and release.

## 4. Admission deadlines, rebind and reconciliation
Three separate authorities: chain block timestamp enforces signed fund/bind expiry (candidate strict half-open before expiry; equality reserved for expired-unbound reclaim, exact ABI proof File09); chain finality is an observed canonical state, not another deadline; DB admissionDeadline is fixed persisted and checked with trusted DB time after required locks. Proposed creation-time policy: persist deadline with issued intent/quote, not recompute on retry or start timer at finality; P3A-D06 selects calibration chain fund/bind expiry 30min and fixed DB admission deadline 60min from intent; exact derivation, expiry semantics and release values pending TV2/3/5 validation. Do not compare DB wall clock directly with blockchain timestamp as if synchronized. If bind occurred in time, chain expiry passing while awaiting finality alone does not invalidate it. Admit only with finalized BOUND and otherwise valid current prerequisites before DB admissionDeadline; at/equal/after deadline no new admission. Earlier definitive invalidity (pause, binding/version change, price/version, ownership) may abort after locked decision. Transient readiness failure can remain pending until deadline; no premature blind refund.
```mermaid
flowchart TD
  Q[Persist immutable quote and fixed deadlines] --> F[Fund signed terms]
  F --> B[Bind within chain expiry]
  B --> C[Observe canonical finalized bound state]
  C --> D[Locked DB admission checks]
  D -->|Valid before DB deadline| J[Commit ADMITTED and QUEUED Job and reference]
  D -->|Definitive refusal or deadline| A[Commit ABORTED_NO_JOB and durable refund/reconcile obligation]
  D -->|Transient or unknown commit| R[Reconcile durable intent and canonical state]
  R --> D
  F -->|Expired unbound| U[Guarded on-chain reclaim by original payer]
  A --> X[Resolve canonical escrow branch before refund]
```
Durable abort prevents all later admission for that intent. If deposit/bind visibility is delayed or signed quote funds after rebind/abort, continue discovery through expiry/finality and reconcile; no assumption of immediate on-chain revocation. No funds: no transfer; unbound expired: guarded payer reclaim; canonical BOUND and proven durable no-Job abort: authorized full refund; ambiguous/reorg: quarantine/reconcile before transfer. If already ADMITTED, return existing result and never take no-Job refund path. Unknown outcome is not rollback. Need durable anti-reuse/late-funding mapping until approved replay/obligation horizon; D15 exact horizon and contract guards must preserve non-reuse after 23-day detail purge. No indefinite detail retention. Binding versions for payer and payee serialize with admission; admitted payer/payee immutable.

## 5. Transaction boundary and lock-order review
TV2 owns UoW and commit; no repository autonomous commits, shared concurrent Session or network I/O under DB locks. Preserve accepted Phase2 ordering (Worker advisory first where required -> Listing -> Job -> attempt/allocation -> Inbox -> contribution -> aggregate; exact operation-specific approved locks prevail). Outbox-only claim/ACK never acquires later domain locks. New locks require Global Lock Order Matrix with all mutation/read-for-update edges, isolation, uniqueness/CAS, timeout/deadlock/unknown-commit policy and real PostgreSQL race proofs before code. No new global order inferred here.
| Logical operation (names provisional except baseline) | Atomic committed effects / serialization requirement |
|---|---|
| TX-WALLET-BIND / REBIND | challenge consume + unique active binding version; coordinate quote/admit/readiness fence |
| TX-FAUCET-CLAIM | eligibility/cap reservation + unique claim + durable mint action |
| TX-QUOTE | validated versioned intent/immutable quote; separately fenced signature publish |
| TX-CHAIN-PROJECTION | validated contiguous event/projection/checkpoint + generation; serialize invalidation and admission fence |
| TX-SUBMIT (funded variant) | cutover/intent/funding/version checks + Job/reference/admitted mapping OR durable abort/refund-reconcile obligation |
| TX-ALLOCATE / TX-CANCEL | existing Listing/Job locks and effects; cancel winner creates eligible refund obligation atomically or durable decision work, exact handoff proof pending |
| TX-FINALIZE / deadline fallback | existing once-only terminal/release/effects; eligible accepted result adds durable anchor obligation; no chain calls |
| TX-OPEN-DISPUTE | Listing then Job lock then DB clock + unique OPEN, serialize settlement |
| TX-RESOLVE-DISPUTE | eligible scoped reference, immutable receipt, resolution + once-only correction |
| TX-SETTLEMENT-DECISION | serialized eligibility + immutable decision + outbox, same transaction; may combine with resolution |
| TX-STORAGE-RESERVE / FINALIZE | quota reservation / manifest and quota consumption; immutable content identity, CAS |
| TX-STORAGE-DELETE | durable mark/hold guard, then external delete and separately fenced confirm/accounting |
| TX-OUTBOX-CLAIM / ACK | outbox-only lease/version CAS; nonce/transaction records in separately reviewed short UoW |

Indexer generation and freshness: validate chain snapshot outside DB transaction, publish only against expected generation/checkpoint; on detected stale/inconsistent/reorg fence affected projections/commands, rollback reversible observations and rescan common ancestor or quarantine deep reorg. Admission serializes with DB projection invalidation and rechecks generation/freshness under reviewed locks. A DB lock cannot make external chain state atomic or prevent a newly occurring undetected reorg; D16 finalized trust assumptions, freshness limits, reorg quarantine and reconciliation are explicit. Never roll back terminal execution/release. Unknown commit (connection loss/timeout/cancellation) reconcile durable identity first; do not reexecute as known rollback. Retry only safe transient failures with bounded budgets and stable IDs.

## 6. Versioning, error and idempotency conventions
Preserve existing error envelope {"error":{"code","message","request_id"}} and safe X-Request-ID. New errors above are candidate families; TV2/3/5 and affected owners freeze exact API mapping later, not normative changes now.
| Status | Proposed mapping |
|---|---|
| 200 | authorized read or identical retained successful retry |
| 201 | newly committed resource, with Location where contract requires |
| 202 | accepted durable asynchronous intent/action, not created Job or confirmed transfer |
| 400/422 | malformed/unknown fields or typed validation per existing API |
| 401/403/404 | authentication/role/visibility per existing contract, no resource existence leak |
| 409 | incompatible reuse, state/version conflict, invalid eligibility per reviewed mapping |
| 429 | bounded rate limit/faucet policy when approved |
| 503 | unsafe/unavailable dependency, no false success or unspecified commit claim |

Scope idempotency by authenticated principal + operation + request key; compare normalized payload fingerprint (not part of uniqueness allowing changed-payload reuse); same key/same payload returns durable outcome, changed conflicts. Distinguish request correlation, intent/escrow ID, action ID, lease generation, nonce and tx hash/log event; tx hash can change under replacement, never business identity. Legacy baseline retains submit key while Job retained only; funded escrow/action consumption and minimum mapping must prevent reused escrow or financial command after detail purge; contract uniqueness/terminal guards and D15 reviewed policy, no indefinite generic request tombstones inferred. Auth on every replay. For purged history return safe retained/expired outcome per future API, never create new Job from consumed escrow. DB and chain transport at-least-once delivery handled by idempotent effect, no exactly-once delivery guarantee.

## 7. Interface acceptance and evidence matrix (candidate subcases)
All NOT_RUN; precise test IDs/fixtures/commands, ABI/DTO versions, base/HEAD, role/grant proof and CI evidence pending File14/specialists. These supplement existing acceptance groups, no new FR/NFR or top-level interface IDs.
| Interface | Positive and adversarial proof |
|---|---|
| IF01 | correct EOA, replay/expiry/domain/chain, concurrent rebind/admit, faucet duplicate/cap, native gas distinct |
| IF02 | checked amount, EIP-712 altered payer/payee/amount/expiry/chain/contract/opaque ID rejection, price/version/ownership, quote signing crash/retry |
| IF03 | exact ABI/manifest, duplicate/conflicting event, gap/checkpoint atomicity, stale generation, shallow/deep reorg |
| IF04 | funded success, bound before chain expiry but finalized late within DB deadline, equality/after DB deadline abort, old signed quote late deposit/refund, pause/rebind/reorg/cutover/unknown commit/duplicate admission, no FIFO bypass |
| IF05 | crash before/after business commit, unknown broadcast/replacement, nonce conflict, lease takeover, stable action replay and old version drain |
| IF06 | V-OUT locked recheck, accepted terminal/obligation same commit, crash/invalid/no receipt, independent anchor retry after settlement/expiry |
| IF07 | exact half-open 7d, owner/unique, no broad oracle SELECT, correction race and OPEN retention |
| IF08 | effective outcomes, resolved early vs cutoff, OPEN after cutoff, durable abort/cancel/no receipt, double payout/refund prevention and anchor independence |
| IF09 | quota race, staging overwrite and immutable version, actual digest mismatch, expired/unauthorized URL, proxy ACL, attach/delete/hold/cleanup/restart/restore |
| IF10 | role and tenant negatives, stale/reorg/legacy/expired display, independent statuses and truthful pending |
| IF11 | wrong role/chain, finalized registry, rebind/funding race, immutable admitted payee, DB capacity/reputation authority |
| IF12 | independent budgets and readiness, bounded drain, stale leases/recovery, RPC/storage outage during terminal release, 736-VU funded and baseline regression |

## 8. Inter-Phase Impact & Dual Acknowledgement
CONFIRMED_IMPACT to Phase1 auth/listings/submit/API, Phase2 DB lock/finalization, signer/verification, scheduler, Simulator and runtime; normative baseline unchanged. Follow [interphase policy](../../../development/interphase-change-control.md). All 12 source-owner and listed consumer ACKs PENDING; proposed extra consumers subject to actual dependency verification. Each records name, date, exact reviewed SHA, affected FR/NFR/API/DB/ABI/ADR/test IDs, evidence link, ACK_COMPATIBLE / ACK_WITH_ACTIONS / REJECTED/BLOCKED and required actions. Gate AWAITING_CROSS_PHASE_ACK; unresolved required ACK or conflict blocks affected merge/integration. TV1 decisions not independent approvals. Before coding: full 15-file initial review, separate PUB, owner docs from merged main, specialist review/ACK, stakeholder acceptance and normative sync per CR-D04, independent human reviews, accepted dependencies and explicit task-specific gate.

## 9. Findings ledger
| Finding | v0.2 design response | Still pending |
|---|---|---|
| IF-P1-01 | logical versioned I/O, validation and authority per IF | exact DTO/ABI/DDL and compatibility |
| IF-P1-02 | 12 IDs, extra consumers and faucet/gas/rebind sub-contracts | actual source/consumer ACK and eligibility |
| IF-P1-03 | separate versioned intent/admission, no unfunded cutover path | exact API/migration and race tests |
| IF-P1-04 | independent chain/DB deadlines, late finality and safe abort/reclaim | durations/derivation/ABI boundary |
| IF-P1-05 | baseline preserved, operation lock constraints | TV2 full global matrix and PostgreSQL proof |
| IF-P1-06 | stable action/escrow identity, payload conflict, reconcile/purge policy | D15 exact minimum fields/horizon |
| IF-P1-07 | terminal+anchor obligation atomic, independent settlement/outbox | preparation/expiry policy and crash proof |
| IF-P1-08 | event/projection/checkpoint generation fence, unknown reconciliation | RPC trust/freshness, deep reorg and nonce tests |
| IF-P1-09 | staged immutable finalize, quota, hold/delete and URL limitation | SeaweedFS compatibility, lock/lifecycle proof |
| IF-P2-01 | error envelope/status and candidate error families | exact mapping/version delta |
| IF-P2-02 | role-scoped independent states/freshness | exact read DTOs and UI tests |
| IF-P2-03 | per-interface candidate acceptance | test IDs, actual evidence |

TV1 nine directions approved; v0.2 accepted by TV1 at 319af509e. Phase3A v0.2 accepted at 5f4ac462; revised Phase3B v0.2 pending. No stakeholder/independent human approval, technical ACK, test run, normative change, runtime or merge authorization. Next file: Phase 3C Security & Blockchain.

## Phase 3A alignment
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
IF03/05/12: Sepolia primary plus independent common finalized-block verification and approved event/state verification, fail closed on disagreement/unavailable; separate pending observer, contiguous finalized cursor with atomic generation/checkpoint. IF05 one unresolved transaction per chain/signer, protected exact signed bytes/hash persisted before broadcast, nonce ownership/reconciliation. IF04 durable offline admission without reused JWT, 30/60min candidate distinct chain/DB deadlines; role/binding/quote/attachment/current projection checks. IF07/08/09 separate Adjudicator and Maintenance capabilities, no broad oracle/signing grants; IF06 preparation from accepted evidence only. IF10/12 readiness/freshness truthful and process-specific; Manager terminal recovery independent of chain/storage. Exact schemas/grants/lock/health transport and calibration evidence pending.

## Phase 3B alignment
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
IF01/02/04 exact NUMERIC integer validation, wallet/Provider/price versions, durable admission_control guard and Escrow/Intent consumption; IF03/05 atomic finalized cursor/chain instance, action/lane/signed attempts and pending separation; IF06/08 independent anchor obligation and settlement decision/outbox survive detail purge; IF07 retain Listing-before-Job then DB clock and scoped adjudicator, correction/hold clocks from detection; IF09 global and owner quota, verified immutable final content, explicit durable-to-temp snapshot/pin before use, guarded delete/reconcile and no false deletion; selected quota/TTL candidates in Phase3B §7.1. Restore absent row not proof of no Job; quarantine if uncertainty. Global L0-L5 tiers provisional proof including implicit FK/unique/trigger locks; exact DTO/DDL/SQL and all ACKs pending.
