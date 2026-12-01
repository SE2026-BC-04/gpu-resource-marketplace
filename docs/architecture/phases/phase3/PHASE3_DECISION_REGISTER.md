# Phase 3 Decision Register — Foxism

**Version:** v0.6 / 2026-12-01  
**Owner:** TV1 — team lead  
**Status:** DRAFT / TV1_REGISTER_V0.6_APPROVED / STAKEHOLDER_PENDING / CODE_HOLD / DO_NOT_MERGE  
**Evidence:** design decisions only; all new compatibility, contract, runtime, migration and acceptance tests NOT_RUN.  
**Accepted baseline (unchanged):** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).  
**Reviewed proposal:** PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`, 2026-12-01. TV1 explicitly accepted Requirements Matrix v0.3 at that HEAD and selected all eighteen A options. Written addition: product name Foxism, not Inferix. This records the supplied TV1 decisions, not a GitHub independent PR approval, independent stakeholder acceptance or approval of the revised v0.6 text.

## 1. Decision authority and provenance
| Review | Accepted by TV1 / exact reviewed revision |
|---|---|
| Master Architecture v0.2 | 80020aa821abd28b065373db20edceed4a8999b9 |
| CR-P3-BLOCKCHAIN-01 v0.2 | e1b7fa5a7f85af28206119c5a7f3e97be3fc9ac6 |
| README v0.2 | cf804c13277dc843ed6fa0ee5db67559c7e1e221 |
| Requirements Matrix v0.3 | fa751de84a965b93e633969e0039fa174b854225 |
| Decision Register v0.5 options P3-D01..D18 | fa751de84a965b93e633969e0039fa174b854225; all A selected; v0.6 accepted by TV1 at d53e058 |

MA-D1..D6 were selected at 3f54b71b9f7b54d8fc7aa85a2224514c361b9fa8; CR-D01..04 at 80020aa; RD-D01..04 at e1b7fa5 (written clarification controls RD-D02); RM-D01..07 at cf804c1. See Master, CR, README and Matrix for exact rationales. Review-question IDs are not interchangeable with P3-D IDs. Original 21 FR/33 NFR and 9/4 extensions = 30/37 candidate requirements; no new normative baseline until CR-D04. #95 proposal publication under separate PUB gate, member docs from verified updated main, then detailed review/normative synchronization before individual code gates. Unrelated Phase 2 work continues.

## 2. Selected technical directions (18/18)
All rows are TV1_DIRECTION_APPROVED on the reviewed HEAD above; L2/L3 source/consumer ACK, applicable independent review, stakeholder scope acceptance, specific parameters and normative changes remain pending. Alternatives recorded for rationale only.

| ID | Selected A | Rejected/deferred alternative and rationale | Primary owners / impact |
|---|---|---|---|
| P3-D01 | Hybrid off-chain execution / on-chain settlement and commitments | Fully on-chain queue/capacity harms latency/privacy; off-chain-only misses scope | TV1/all; DB/job authority retained |
| P3-D02 | EVM, Solidity, OpenZeppelin Contracts, Foundry (Forge/Cast/Anvil) | Solana/Rust and Fabric add stack/change burden; EVM wallet/contract testing ecosystem fits | TV3/1/4/5; pinned compatible dependencies and toolchain gate |
| P3-D03 | Anvil local + Ethereum Sepolia public testnet; no mainnet | local-only lacks public rehearsal; mainnet/real value excluded | TV1/3; chain allowlist, RPC/gas/finality and rehearsal |
| P3-D04 | ERC-20 test credits + bounded eligible faucet, separate test gas, zero intended financial value | nontransferable/DB credits do not fit selected escrow workflow | TV3/1/2/5; mint/claim/allowance/conservation |
| P3-D05 | Deterministic Simulator, centralized Manager; no physical GPU or public Worker onboarding | real CUDA/Docker workloads and distributed execution require separate CR | TV5/all; preserve demo-v1 and Signed Result V1 |
| P3-D06 | Quote -> Fund -> Bind -> Admit durable saga; mandatory confirmed funding | create-before-pay or pre-reserve GPU permits unpaid jobs or capacity starvation | TV5/2/3/4/1; atomic admission, retry/abort/refund, legacy cutover |
| P3-D07 | SeaweedFS via private S3-compatible adapter, compatibility gate | MinIO Community no longer default; filesystem requires more custom object lifecycle; hosted S3 dependency | TV2/1/5; verify chosen release/image/license and required S3 operations |
| P3-D08 | Salted domain-separated versioned commitment for accepted eligible V1 evidence | direct unsalted hash or full receipt increases linkability/privacy exposure | TV3/5/2/1; independent anchor retry, no V1 modification |
| P3-D09 | Foxism original brand/design system, Inferix-referenced layout and interaction | generic admin UI misses goal; copying proprietary brand/assets not authorized | TV1/4/5/3; reference capture and visual/role UI approval |
| P3-D10 | Modular monolith with isolated bounded background processes/capabilities | all-in-one process couples RPC to scheduling; microservices add operational consistency complexity | TV1/2/3/5; resource/credential isolation |
| P3-D11 | Phase 3 feature-complete, verified release-ready; Phase 4 deploy exact RC only | new Phase 4 feature work conflicts with scope | TV1/all; supersede only future EVM timing after CR/normative approval |
| P3-D12 | Fixed-price integer quote; effective SUCCESS full payout; failures/cancel/no-Job abort full refund | pro-rata metering, protocol fees, staking/slashing deferred | TV3/2/4/5/1; explicit dispute-gated outcome matrix |
| P3-D13 | JWT HS256/900s retained + EOA wallet proof, one active wallet/account/chain and unique active wallet/chain | wallet-only bypasses accepted identity/RBAC; contract wallets deferred | TV3/2/5/4; challenge/rebind and immutable payee snapshot |
| P3-D14 | Dedicated adjudicator + scoped DB capability, no broad oracle SELECT | Manager-wide oracle privilege or on-chain reference breaks trust | TV2/3/1; least privilege, eligible evidence only |
| P3-D15 | Minimal permanent chain metadata + off-chain retention | permanent detailed history violates baseline; erasure from public chain impossible to guarantee | TV2/3/1; separate necessary obligation data and policy |
| P3-D16 | Canonical confirmation + finalized policy; deep-reorg financial quarantine | mined-only/hash-only insufficient for funded admission | TV1/3/2; chain-specific finality, recovery and fail-closed |
| P3-D17 | Private TEMP_JOB and DURABLE_USER + quota and explicit lifecycle | temporary-only contradicts approved scope; unlimited unsafe | TV2/5/1; quotas/size/TTL/delete/backup at File08 |
| P3-D18 | Four non-upgradeable v1 contracts, restricted roles and versioned redeploy/drain | six contracts increase interactions; upgradeable proxy introduces admin/storage-layout risk | TV3/1/2; ABI, roles, invariant tests, drain old versions |

## 3. Stack and compatibility boundaries
Retain React 19/TypeScript/Vite, FastAPI/Pydantic2, SQLAlchemy2/psycopg3, PostgreSQL16/Alembic, centralized Manager and deterministic Simulator, Ed25519/JCS, Docker Compose and GitHub Actions. EVM additions: Solidity/OpenZeppelin/Foundry; web3.py backend and wagmi/viem + MetaMask frontend are proposed integration defaults from D02 review, exact versions and compatibility still gated. Anvil chain ID 31337 candidate, Sepolia 11155111 (validate configuration and network availability at rehearsal); local deterministic CI/load and explicit reorg tests, public testnet smoke not 736-VU benchmark. No fallback to mainnet or silent chain substitution; if testnet availability changes, revisit D03. No commitment to unverified dependency releases.

ERC-20 test token names/symbol/decimals not frozen (TGPU and 18 decimals were examples). Use exact integer base units, positive bounded quote, safe allowance/transfers. Mint/faucet policy and gas source, caps, cooldowns, role eligibility, anti-abuse and token name/symbol require File09 review. No financial promise, redemption, listing of tradable assets or real payment. Foxism is the product display name, not an instruction to rename repository, service identifiers, package names, token symbol, DNS or deployment resources. Those require reviewed compatibility or naming choices.

SeaweedFS is selected **conditional on compatibility gate**, not claimed tested. TV2/TV1 must demonstrate pinned image/version/license, actual S3 API/SDK, private buckets/credentials, object keys/metadata/hash, bounded upload/download, presigned URL expiry and revocation limitations, ACL and quota enforcement, deletion/idempotent cleanup/hold, persistence across restart and backup/restore. DB authorization and quota remain authoritative; object-store capability never bypasses owner checks. Do not silently substitute another storage engine after failure; HOLD and return D07 for review. Validation plans reviewed before coding; any test-only execution requires separate authorization. No cluster/distributed deployment required for the MVP.

## 4. Transaction and evidence decision boundaries
### D06 funded admission
Use immutable server quote (payer/payee, chain/contract, opaque ID, listing and binding versions, exact integer units, expiry). IF-D02 selects EIP-712 signed quote; exact typed fields/nonce/signature and ABI pending IF02/03/04 and File09. No on-chain quote preregistration selected. Confirm canonical deposit, bind before expiry, confirm binding under D16, atomically recheck quote/listing/Provider/wallet/ownership and cutover; create one QUEUED Job/reference or persist mutually exclusive ABORTED_NO_JOB plus refund instruction. Quote/funding never reserves GPUs or enqueue order. Expired unbound reclaim is safe contract branch; bound orphan refunds require durable proof of no admission. No automatic timeout refund of potentially admitted bound escrow. Preserve legacy Jobs, no retrocharge or mandatory retro-anchor, no new unfunded path. IF-D04 selects separate chain fund/bind expiry and fixed DB admission deadline; timely bind may admit after chain expiry if finalized and valid before DB deadline. Exact deadline parameters, lock ordering, recovery and ABI pending. IF-D09 rebind invalidates unadmitted quote, safe refund/reconciliation; admitted payer/payee unchanged.

### D12 economic policy (selected, implementation pending)
| Durable effective outcome / eligibility | Escrow action |
|---|---|
| No admitted Job with durable abort; or expired unbound escrow per guarded contract path | full refund to original payer |
| Committed QUEUED cancellation | full refund |
| Effective SUCCESS, settlement eligible | full payout to immutable payee |
| Effective WORKER_FAULT, JOB_FAULT or SYSTEM_FAULT, settlement eligible | full refund |
| Terminal invalid/no accepted receipt with reviewed bounded failure path | full refund; no artificial dispute hold |
| OPEN eligible dispute, not yet eligible, unsafe/unconfirmed funding or financial reorg quarantine | hold, no final transfer |

Fixed quote = price per GPU-second in integer base units × count × requested duration; no fees, partial payout, pro-rata or slashing. For every eligible accepted verified receipt (including a claimed failure), wait for half-open DB-clock 7d filing window to end with no OPEN dispute, or earlier unique timely dispute RESOLVED. Timely OPEN always blocks even after cutoff. UPHELD does not itself imply refund: use corrected effective classification, not raw receipt claim. Serialize filing and settlement instruction under reviewed Job lock, persist immutable idempotent action with outbox. No contract payout based solely on callback, wallet or anchor. RM-D07: anchor and settlement confirmations independent; GPU release at terminal is independent of both. Exact outcome/eligibility SQL, ABI, timing/retry/escalation pending.

### D08/D15 evidence and retention
V1 bytes unchanged; precompute salted domain-separated commitment from accepted canonical signed evidence while retained; P3C-D08 selects SHA-256 length/domain-encoded exact V1 signing bytes + raw signature and Keccak-256 abi.encode including domain/version, chain, anchor contract, deploymentId, independent random anchorId and 32-byte salt; exact constants and vectors pending. Review exact encoding and test vectors with TV3/5. Publish required anchor for eligible funded-mode receipts independently of settlement. Public wallet/amount/tx/time/opaque references may remain linkable; no raw receipt, internal Job ID, personal data, oracle or dispute reason on-chain. Preserve terminal+23d detailed retention, 23d audit, OPEN hold, lifetime reputation and legacy compatibility. Separate minimal pending settlement/anchor action payload and financial reconciliation records from detailed history; no blanket indefinite retention. D15 exact field inventory/access, legal/retention exception, linkage/salt/proof expiry, backup and retry horizons must be approved in File08/09; after proof expires do not claim full evidence remains verifiable. Do not reconstruct from deleted receipts.

### D13/D14 identity and adjudication
Use existing authenticated role and prove EOA ownership off-chain (P3C-D07 ERC-4361/SIWE + ERC-191 direct EOA, purpose/account/domain/chain/nonce/expiry, >=128-bit nonce, 5min TTL candidate, atomic consume). One active binding per account/chain, one active address per chain; rebind after fresh proof, invalidates unadmitted quotes through binding-version fencing, cannot redirect admitted escrow. Signed stale quote may still fund before on-chain expiry; safe refund/reconciliation required. No EIP-1271 in v1, no seed/private key handling, no JWT change. Separate adjudicator process/credential with scoped eligible-dispute capability; security-definer function is a candidate, not approved SQL: fixed safe search_path, no PUBLIC execute, narrow owner/grants and transaction/lock proof. Do not expand Manager/Finalizer, API, Client/Worker/Admin/Simulator oracle SELECT. Exact output/eligibility/roles reviewed by TV2/3.

### D16 finality and trust
Canonical receipt/event/state verification against configured chainId, contract address/version, block hash and successful receipt; on Sepolia funded admission requires the reviewed finalized canonical policy for Provider and bound escrow, not transaction hash or mined-only. Safe/latest may inform pending display, not substitute for required finality. RPC failure, inconsistent/stale finality or wrong chain fails closed for new affected funding/actions. Exact RPC trust source, acceptable lag, polling, timeout/replacement and deep-reorg runbook pending. Anvil has explicit deterministic test confirmation/reorg policy; do not claim public consensus finality from local mining. Quarantine affected financial state on deep reorg, reconcile idempotently; never roll back committed terminal execution or double release GPU.

## 5. Four contract topology (D18)
| Contract | Required responsibility |
|---|---|
| ComputeToken.sol | ERC-20 test credits, restricted mint and cap/claim controls; bounded faucet via approved authorized mechanism |
| GPURegistry.sol | mandatory canonical opaque Provider reference, verified wallet/version, registrar authorization; no capacity or reputation authority |
| JobEscrow.sol | authenticated quote terms, fund/bind, guarded expired-unbound reclaim, authorized abort/terminal refund or payout; includes DisputeSettlement responsibility |
| ResultAnchor.sol | independent versioned eligible receipt commitment, authorized publisher, stable uniqueness; no dependency on payout/settlement confirmation |

Exactly four core non-upgradeable v1 contracts; no separate DisputeSettlement or required ReputationAnchor contract. Optional on-chain reputation snapshot deferred from core v1; PostgreSQL authoritative. Do not introduce a fifth faucet or proxy contract without explicit design review. Split quote signer, binder, registrar, mint/faucet, anchor publisher, settlement and governance authority; application Admin read-only, no arbitrary withdrawal of locked funds. Pause new funding/binding without blocking reviewed safe exits/existing obligations. Pin source/bytecode/ABI/chain/address/version; versioned redeploy requires drain/reconciliation/ongoing settlement and anchor recovery for old contracts. Key rotation, role grant/revoke, emergency pause/refund policy, and multi-signature governance details pending File09. Solidity/ABI implementation not authorized.

## 6. Remaining specialist decisions / evidence
| Review | Blocking detail / evidence |
|---|---|
| File06 IF contracts | DTOs, signed quote/ABI/registry/faucet handoffs, action IDs, all actual source/consumer ACKs, admission/settlement/anchor state and lock contracts |
| File07 system | P3A-D01..08 selected at 319af509e; revised v0.2 confirmation, exact grants/RPC trust and finality lag/nonce/reorg/health/benchmark evidence pending |
| File08 DB/storage | P3B-D01..10 selected at 5f4ac462; 36 candidate tables, 17 tasks, selected quota/TTL/backup calibration; revised v0.2 and exact DDL/locks/grants/D15 policy/compatibility proof pending |
| File09 security | P3C-D01..12 selected at 5661791f; four candidate ABIs, FXTC/faucet, SIWE/EIP712/commitment, role/governance and Foundry calibration; revised v0.2 and exact ABI/vectors/evidence pending |
| Files10/11 marketplace/jobs | integer price bounds and version, readiness, client flow, legacy retries, opaque attachments unchanged demo-v1 |
| File12 UI | Foxism brand, original/authorized assets, reference captures and route/role design, responsive/accessibility review |
| Files13–15 | bounded task/dependency ownership, actual tests, 736-VU funded profile and baseline regression, release/restore/rollback evidence |

No final numeric quota, test-credit cap, confirmation count, quote/intent TTL, RPC SLA or deployment versions inferred. Selected P3A calibration values (including 30/60min deadlines) are not release defaults. Specialist documents remain drafts, all implementation/test evidence NOT_RUN. Independent stakeholder acceptance and source/consumer ACK pending, L2/L3 reviews pending; PUB, CODE_AUTHORIZED, RUNTIME_INTEGRATION and MERGE HOLD. No normative docs modified. Decision Register v0.6 accepted by TV1 at d53e058; Interface Contracts v0.2 accepted at 319af509e; Phase 3A v0.2 accepted at 5f4ac462; Phase 3B v0.2 accepted at 5661791f; revised Phase 3C v0.2 pending. Next file: Phase 3D Marketplace & Resource.

## Subsequent interface review ledger
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
IF-D01 12 IDs; IF-D02 EIP-712; IF-D03 separate versioned funded admission; IF-D04 distinct deadlines; IF-D05 stable IDs and unknown reconciliation; IF-D06 atomic canonical projection fencing; IF-D07 atomic obligation/decision outbox with independent anchor and settlement; IF-D08 staging/immutable finalize and conditional presign/proxy; IF-D09 rebind invalidates unadmitted quotes. Detailed schema, exact deadlines and compatibility parameters not yet approved.

## Phase 3A review ledger
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
P3A-D01 four separate backend worker processes (D10/D14); D02 independent finalized verification source on Sepolia (D03/D16), Anvil one; D03 one durable unresolved signer nonce lane signed-before-broadcast (IF05); D04 separate finalized cursor/pending observer with atomic generation fence; D05 calibration profile; D06 30/60min candidate chain/DB deadlines (IF-D04); D07 fatal fail-fast/heartbeat and 30s/45s candidate drain/grace; D08 7 packages/19 task PRs, extend current ci-cd.yml and reconcile #97 CD design. No new top-level P3-D IDs or unreviewed exact values approved.

## Phase 3B review ledger
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
P3B-D01 18+18 candidate schema; D02 exact NUMERIC integer/opaque IDs/separate price; D03 READ COMMITTED and reviewed lock tiers; D04 four role groups/scoped verified capability; D05 pending minimal obligations/tombstones and completed detail 23d candidate; D06 private SeaweedFS copy/snapshot/guarded saga; D07 1 GiB durable/512 MiB temp/50 MiB file/5min URL/30min reservation/24h unattached calibration plus global guard; D08 encrypted off-host DB+object backups 24h/7d and RPO24h/RTO4h candidates, mandatory reconciliation; D09 additive expand/verify/cutover atomic guard; D10 six packages/17 tasks. Numeric settings not release defaults; physical count/DDL, field-level retention exception, actual role/lock/compatibility evidence and stakeholder approval pending.

## Phase 3C review ledger
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
P3C-D01 FXTC 18 decimals/zero initial/1M cap candidates; D02 verified CLIENT bounded 100 FXTC/24h/100k UTC-day/30min claim calibration and native gas separate; D03 registry active/version/payee at fund/bind and DB admit; D04 EIP712 typed provider/version/deploymentId; D05 half-open fund/bind/reclaim and immutable full settlement; D06 single trusted scoped settlement authority with incident revoke/quarantine; D07 SIWE/ERC191 direct EOA; D08 SHA256+Keccak domain/length/32-byte salt, independent anchor ID; D09 role-specific lanes and separate governance prefer reviewed 2-of-3, no new core contract; D10 non-upgradeable version drain and compatible token reuse; D11 candidate Foundry profiles; D12 5 packages/16 tasks. No new top-level P3-D IDs, release constants, exact executable ABI/role grants or stakeholder approval.
