# Foxism Phase 3C — Security, EVM Contracts and Evidence

**Version:** v0.2 / 2026-12-01  
**Package revision:** FPC-D01..06 A remediation (2026-12-02); resulting exact revision pending TV1 re-review. Historical approval labels apply only to pinned texts.
**Owner:** TV3 — security and blockchain  
**Status:** DRAFT / TV1_P3C_V0.2_APPROVED / CODE_HOLD / DO_NOT_MERGE  
**Evidence:** design only; all new compiler, unit, fuzz, invariant, static, integration and deployment tests NOT_RUN.  
**Accepted design baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659), unchanged.  
**Reviewed proposal:** PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`, 2026-12-01. TV1 accepted Phase3B v0.2 and selected P3C-D01..12 all A; no additional requirements. TV1 accepted revised v0.2 at PR #95 @ 5f97586096e3089040d06d631ffd780ec918e28d on 2026-12-01; subsequent Phase3D alignment does not approve changed text or independent review.

## 1. Scope and decision ledger
See [Master](PHASE3_MASTER_ARCHITECTURE.md), [Decisions](PHASE3_DECISION_REGISTER.md), [Interfaces](PHASE3_INTERFACE_CONTRACTS.md), [Phase3A](PHASE3A_SYSTEM_INTEGRATION.md), [Phase3B](PHASE3B_DATABASE_STORAGE.md), [Phase2C](../phase2/Phase_2C_v0.9.md), [ADR-004](../../decisions/ADR-004-signed-result.md) and [oracle source sync](../../decisions/DEC-P2-L2-SOURCE-SYNC-01.md). Preserve existing JWT HS256/900s, strict Ed25519/JCS V1, V-OUT locked context recheck, Worker key rotation, protected oracle, FIFO, immutable terminal/release and 7d/23d retention. Observed main@8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5 includes identity and wire_v1.py but no Solidity implementation. PR #72 pure verifier observed OPEN/Draft @ fb58642c9db16b0498956f808effb371e96d3459; requires accepted dependency for integrated proof. No rebase or Phase2 closure inferred.
| ID | Selected A | Review boundary |
|---|---|---|
| P3C-D01 | Foxism Test Credit / FXTC, 18 decimals, initial zero, 1,000,000 FXTC cap candidates, no public burn | TV2/3/4 bounds, release fixture and supply proof pending |
| P3C-D02 | CLIENT verified wallet; 100 FXTC/claim, 24h cooldown, 100,000/day UTC/chain, max 30min expiry calibration; bounded mintClaim and separate gas | exact cap/clock/claim reconciliation and sizing |
| P3C-D03 | Opaque Provider ref/active/version/wallet, verify ref/version/payee at fund AND bind, recheck DB readiness at admit | registry compatibility and version/role proof |
| P3C-D04 | EIP-712 typed Quote incl. providerRef/providerVersion/deploymentId, immutable token config and vectors | exact ABI/type hash and cross-language proof |
| P3C-D05 | NONE/FUNDED/BOUND/PAID/REFUNDED, fund/bind before expiry, original payer reclaim expired-unbound, immutable recipient/amount settlement, no arbitrary withdrawal | state/time/transfer invariants |
| P3C-D06 | One scoped SETTLEMENT_ROLE, immutable DB decision and effective outcome, explicit trusted authority, revoke/quarantine | DB-to-signer authorization and incident proof |
| P3C-D07 | ERC-4361 SIWE + ERC-191 direct EOA, existing JWT, nonce >=128 bits entropy, 5min TTL candidate, atomic consume/rebind version | exact message encoding/eligibility/role proof |
| P3C-D08 | SHA-256 exact V1 signing bytes + raw signature domain/length encoding, Keccak-256 abi.encode commitment, random 32-byte salt/deployment context and independent anchorId | exact constants, test vectors and D15 field/access/horizon |
| P3C-D09 | Separate signer roles/lanes and governance, prefer reviewed 2-of-3 on Sepolia, pause fund/bind, revoke compromised roles and preserve safe exits | governance mechanism/role rotation/runbook pending |
| P3C-D10 | Four non-upgradeable core contracts, redeploy/drain, reuse compatible ComputeToken, no automatic supply reset | old obligations and token migration review |
| P3C-D11 | CI fuzz 1024, invariant 256x64; RC fuzz 10000, invariant 1000x128 calibration; unit/static/vectors/Anvil E2E/Sepolia rehearsal | actual coverage, CI time and evidence pending |
| P3C-D12 | Five packages, 16 proposed task PRs, test-first and source/consumer ACK | File13 task confirmation and independent coding/activation gates |

## 2. Architecture and ownership
EVM/Solidity with pinned compatible OpenZeppelin Contracts 5.x, Foundry/Forge and Anvil; Sepolia only public testnet. web3.py integration by TV1, wagmi/viem candidate frontend adapter coordinated TV1/3/4/5. Pin compiler, dependency commits/version, EVM target, optimizer and build/toolchain manifest after compatibility review; no latest/unverified bytecode. No mainnet, real payments, redemption, bridge, staking, DEX, slashing, protocol fee or real GPU workload.
| Exactly four core v1 contracts | Scope |
|---|---|
| ComputeToken.sol | Standard ERC-20 capped test credit, bounded durable claim mint |
| GPURegistry.sol | Opaque Provider ref, wallet/active/version, authorized updates; no capacity/reputation |
| JobEscrow.sol | Fixed immutable token and reviewed registry/deployment, authenticated terms, fund/bind/reclaim/settle; incorporates dispute settlement transfer responsibility |
| ResultAnchor.sol | Independent opaque anchor ID and immutable versioned commitment; authorized publication only |
No fifth Foxism faucet/proxy/dispute/reputation contract. Optional on-chain reputation snapshot deferred; PostgreSQL is authoritative. External reviewed governance dependency is not a new core contract. User wallet signs its own approval/fund/reclaim; Gateway relays only authorized durable service actions; quote signer signs terms, not user's spending transaction. TV2 owns SQL/UoW and grants, TV3 crypto/ABI/policy, TV1 delivery/finality, TV4 price/Provider/FIFO, TV5 intent/accepted evidence. JWT, Worker Ed25519 and Ethereum secp256k1 keys distinct. No RPC or remote signing service inside domain locks.
```mermaid
flowchart TD
  C[Client EOA] --> T[ComputeToken approval]
  C --> E[JobEscrow fund and reclaim]
  API[JWT API and immutable quote] --> Q[EIP712 quote signer]
  Q --> C
  DB[(PostgreSQL authoritative domain and outbox)] --> G[Gateway role-specific signer lanes]
  G --> T
  G --> R[GPURegistry]
  G --> E
  G --> A[ResultAnchor]
  E --> T
  E --> R
  G --> DB
  M[Manager accepted V1 terminal commit] --> DB
  D[Scoped adjudicator] --> DB
```
ABI below is the selected logical candidate, not frozen Solidity, selectors/topics or deployed artifact. TV3 to publish exact parameter types/order, enum numeric codes, indexed event fields, custom errors, access controls, generated ABI/bytecode hashes, storage layout and deployment manifest; TV1/2/4/5 ACK before consuming. Read models distinguish pending/finalized and legacy no escrow.

## 3. ComputeToken and bounded faucet
| Candidate parameter | Value |
|---|---|
| Name / symbol | Foxism Test Credit / FXTC |
| Decimals | 18 |
| Initial supply | 0 |
| Supply cap per approved token deployment | 1,000,000 FXTC = 1000000000000000000000000 base units |
| Mint amount | 100 FXTC = 100000000000000000000 base units per claim |
| Daily global cap | 100,000 FXTC = 100000000000000000000000 base units per UTC day per chain |
| Eligibility | JWT CLIENT with active verified wallet |
| Cooldown | 24h per account AND wallet, including unresolved reservations |
| Claim expiry | <=30min, within its UTC epoch |
| Transfer / burn / fees | standard exact ERC-20; no public burn, redemption or protocol fee |

Use ERC20Capped, AccessControl and no arbitrary mint/burn or cap setter. Standard ERC20 views/approve/transfer/transferFrom and events. Candidate additional ABI:
```solidity
mintClaim(bytes32 claimId, address recipient, uint64 claimEpoch, uint64 expiresAt)
event FaucetClaimMinted(bytes32 indexed claimId, address indexed recipient, uint256 amount)
```
Contract enforces authorized FAUCET_MINTER_ROLE, nonzero recipient/claimId, one consumed claim ID, immutable amount, chain-time UTC epoch (floor(block.timestamp/86400)), expiry strictly future and no later than epoch end, remaining daily cap and supply cap. Proposed additional validity guard expiresAt <= block.timestamp+1800 at mint is not proof of issuance age: enforce original <=30min validity from issuance at backend, never extend immutable claim. Exact issued-at/epoch format and optional on-chain wallet cooldown still TV2/3 review; contract cannot know JWT account or DB binding. Do not promise on-chain enforcement of account cooldown; backend atomic account/wallet/global reservation includes pending claims. Validate chain-time epoch vs trusted DB clock separately, no client time. Epoch/cap rollover must not permit unresolved duplicate or reuse; expired claim reconciliation confirms whether minted before releasing reservation. One approved active token per chain for v1; reuse it across compatible versions so per-chain cap is not reset. Multiple deployments on same chain require coordinated cap/supply policy and explicit approval; contract cap alone is per contract.

IF01 authenticated claim -> TV2 reserve cap/claim and durable action atomically -> TV1 role-specific signer lane persist signed bytes before broadcast -> canonical mint event and reconciliation. Immutable recipient/amount/claim fingerprint, same retry returns existing state, changed payload conflicts. Rebind cannot silently redirect already-authorized mint; stale pending action handled under reviewed policy and reconcile original recipient; no blind second mint. On-chain role holder is trusted to use DB-approved claims; cap bounds harm, not an account eligibility proof. Token is transferable, not redeemable, no real-money functionality.

For 552 Client VUs one initial 100 FXTC claim each = 55,200 FXTC (illustrative fixture, not sufficient funding of arbitrary workload). Prepare allowed mint fixtures on disposable Anvil, respect actual cap and epoch/quote costs; no release bypass, no privileged balance cheat in end-to-end proof. Sepolia native test ETH separately prepared from approved sources; Anvil pre-funded dev gas. No paymaster, purchase of real ETH or promise of free gas. Claim/fee/fixture sizing and throughput (one unresolved signer tx per lane) must be measured before release.

## 4. GPURegistry
Candidate ProviderRecord(address wallet,uint64 version,bool active), keyed by random nonzero bytes32 providerRef independent of internal Worker UUID. TV3 registrar policy and TV2 wallet/Worker authorization; no public Worker signup.
| Candidate ABI | Caller / effect |
|---|---|
| registerProvider(bytes32 ref,address wallet,bytes32 actionId) | REGISTRAR_ROLE, new unique ref, initial version candidate 1, active |
| updateProvider(bytes32 ref,address wallet,uint64 expectedVersion,bytes32 actionId) | REGISTRAR_ROLE, exact current version, increment |
| deactivateProvider(bytes32 ref,uint64 expectedVersion,bytes32 actionId) | REGISTRAR_ROLE, active -> inactive, increment |
| getProvider(bytes32 ref) | public read, wallet/version/active |
Candidate events ProviderRegistered(ref,wallet,version,actionId), ProviderUpdated(ref,wallet,version,actionId), ProviderDeactivated(ref,version,actionId). Reactivation requires explicit reviewed expected-version operation/authorization, not re-register same ref/reset version; exact method pending ABI freeze. Idempotent semantic action guard/reconcile before retry; stale version/duplicate ref/invalid wallet/action denied. Registry update and active status are checked at BOTH escrow fund and bind, against immutable configured registry address/version. Race after bind handled by DB canonical projection and current wallet/provider version locked recheck at admission. Registry deactivation/rebinding does not alter or block valid exits of existing bound escrows; admitted payer/payee immutable. No authority to mutate Listing capacity, FIFO, mock price or reputation. No mandatory reputation anchor.

## 5. EIP-712 quote and escrow ABI
EIP-712 domain candidate name "Foxism Job Escrow", version "1", configured chainId, verifyingContract escrow address. Exact canonical primary type (field order part of digest):
```solidity
struct Quote {
    bytes32 escrowId;
    address payer;
    address payee;
    uint256 amount;
    uint64 expiresAt;
    bytes32 providerRef;
    uint64 providerVersion;
    bytes32 deploymentId;
}
```
Type string Quote(bytes32 escrowId,address payer,address payee,uint256 amount,uint64 expiresAt,bytes32 providerRef,uint64 providerVersion,bytes32 deploymentId). Fixed token address and registry, nonzero immutable deploymentId pinned in deployment manifest. Anvil resets/reuse of chainId/address must use fresh deployment identity; do not reuse old signed terms. TV4 integer per-GPU-second price * count * requested duration, positive checked exact uint256 and DB NUMERIC bounds. TV2 immutable snapshot includes listing/price, binding versions, count/duration and DB deadline; do not publish internal IDs. TV3 signer validates authoritative snapshot and eligibility, signs typed terms outside locks, fenced publish/recheck. Contract recovers authorized current QUOTE_SIGNER_ROLE using reviewed ECDSA canonicality checks, verifies payer == msg.sender, exact domain/deployment, amount >0, unique unused escrowId, correct active Provider version/payee, unexpired chain clock, funding enabled. No tx.origin, no arbitrary token, no pre-registration or replay assumption from EIP712 alone. Golden vectors in Solidity/Python/TS; cross-network/deployment/contract/field and low-s/invalid signature negatives.

Client views exact token units and gas; approve exact necessary allowance (handle stale nonzero allowance safely with reviewed UI flow), then fund. No unlimited allowance as default, no signing on behalf of payer, no hidden permit/gasless feature. The signed quote may still fund after DB rebind/abort until chain expiry if contract checks still hold; monitor and reclaim/refund safely, never admit stale binding.

| Candidate method | Caller / effect |
|---|---|
| fund(Quote quote,bytes signature) | original payer, NONE -> FUNDED, exact token transfer |
| bind(bytes32 escrowId,bytes32 actionId) | BINDER_ROLE, FUNDED -> BOUND before expiry and registry recheck |
| reclaimExpired(bytes32 escrowId) | original payer, FUNDED -> REFUNDED at/after expiry |
| settle(bytes32 escrowId,uint8 decision,bytes32 actionId) | SETTLEMENT_ROLE, BOUND -> PAID/REFUNDED using immutable terms |
| getEscrow(bytes32 escrowId) | public view, state/terms |
| totalHeld() | public view, outstanding locked amount |
| pauseFunding() | PAUSER_ROLE, prevents fund and bind |
| resumeFunding() | separately authorized governance/resume capability |

Event candidates EscrowFunded(escrowId,payer,payee,amount,expiresAt), EscrowBound(escrowId,actionId), EscrowPaid(escrowId,payee,amount,actionId), EscrowRefunded(escrowId,payer,amount,actionId); distinguish expired-unbound reclaim through explicit event/discriminator (not fabricated service action). Include needed registry/deployment context via validated getter/event manifest; exact event indexed fields, enum values, errors and action replay mapping pending. Use nonzero action IDs, immutable action fingerprint/state checks; replacement hash is not business identity. Repeated action has no duplicate effect and conflicting reuse fails closed. Preserve versioned ABI manifests including older versions.

```mermaid
stateDiagram-v2
 [*] --> NONE
 NONE --> FUNDED: fund signed terms before expiry
 FUNDED --> BOUND: authorized bind before expiry
 FUNDED --> REFUNDED: payer reclaim at or after expiry
 BOUND --> PAID: authorized full payout
 BOUND --> REFUNDED: authorized full refund
```
Fund and bind require block.timestamp < expiresAt; reclaim requires >= expiresAt and FUNDED, mutually exclusive; terminal states irreversible, consumed ID never refunder/deposit reuse. BOUND is a chain state, not DB admission. P3A-D06 30min chain expiry and 60min fixed DB admission deadline candidates; separate clocks, bind timely but finalized late can admit only before DB deadline with locked recheck. No blind BOUND timeout reclaim. Expired unbound original payer can reclaim even funding paused; bound abort/refund requires durable proof no Job or eligible terminal decision. No service redirect to new wallet. If original payer loses key, no arbitrary recovery withdrawal; operator outage/key loss is liveness limitation. State/held accounting updated before external token calls with reentrancy protection and atomic revert; SafeERC20 and fixed non-fee/non-rebasing token, verify exact transfer balance delta as appropriate; zero/overflow/insufficient balance or allowance fail closed. No arbitrary sweep of surplus/other assets or admin drain. Direct unsolicited transfer is not a deposit and can be stuck; UI warns.
For each escrow deployment: sum valid deposited = outstanding held + paid + refunded; token balance >= held (unsolicited transfer can exceed held); each funded escrow terminal transfer at most once, amount and payer/payee immutable. No PAID and REFUNDED together. Track conservation across old/new deployments with same token.

## 6. Settlement and adjudication trust
| DB authority condition | Authorized effect |
|---|---|
| Effective SUCCESS after eligibility | full payout to immutable payee |
| Effective WORKER_FAULT / JOB_FAULT / SYSTEM_FAULT | full refund to original payer once eligible |
| QUEUED cancel or durable no-Job abort (canonical bound escrow) | full refund via distinct safe decision |
| Terminal without eligible accepted receipt | full refund via terminal/fallback decision |
| Eligible accepted receipt, filing window still open and no resolved unique timely dispute | no final transfer |
| OPEN dispute, reorg or unsafe/unknown finance | hold affected transfer |

No fees, partial/pro-rata, penalty, slashing. For ALL eligible accepted receipts (including claimed failure), after 7d half-open DB cutoff with no OPEN, or earlier unique timely dispute RESOLVED. Filing/decision serialize Listing before Job and trusted DB time after required locks. UPHELD means proven mismatch; REJECTED means match; payout/refund determined by corrected/current effective classification, not verdict label or raw receipt. Digest-only mismatch may have zero reputation delta. A raw invalid receipt is rejected at Inbox, does NOT itself cause immediate terminal/refund; preserve Phase2 deadline/finalization. V1 receipt never edited; once-only correction in resolution UoW. Scoped adjudicator (TV2/3 verified SECURITY DEFINER candidate) reads eligible evidence only, no broad Manager/Finalizer/API/Gateway/Maintenance/Simulator oracle SELECT. Return minimal comparison/classification; no public dispute reason/receipt. DB immutable settlement instruction + outbox same commit; TV1 relays via SETTLEMENT_ROLE, recipient/amount derived from escrow, no caller-provided amount/address. Contract cannot read DB, verify dispute truth or force policy correctness; one authorized signer can choose wrong outcome if compromised. Explicit trusted backend/settlement authority assumption, no trustless or hardware attestation claim. No automatic refund from absent restored Job row; reconcile or quarantine after backup/reorg.

## 7. Wallet proof
Use ERC-4361 SIWE message format and ERC-191 personal-sign direct EOA; existing JWT/RBAC unchanged, no login replacement or EIP-1271 support. Server generates exact expected message with trusted configured domain/URI, wallet, version 1, chainId, issuedAt, expirationTime, >=128-bit CSPRNG nonce (candidate 32 hex characters satisfying SIWE alphanumeric format), requestId or resources binding opaque challenge/account purpose/context; canonical syntax and exact string verification required. Account is bound through persisted server challenge and authenticated principal, never caller authority. BIND/REBIND purpose explicit and not interchangeable. Challenge TTL 5min candidate; verify recovered address, domain/URI/chain/nonce/expiry/purpose/message and current authenticated account. Expensive verification outside locks then atomic TV2 recheck/consume and unique active account/chain + address/chain version update. Concurrent proof, duplicate nonce, changed context fail closed. Reject malformed signatures and unsupported contract-wallet proof; direct EOA signature policy cannot rely on address.code.length alone (delegated-code EOAs); no tx.origin or delegation/account-abstraction flow. Rebinding fresh proof of new wallet plus valid JWT and reviewed authorization; version fence invalidates unadmitted quote, preserves admitted escrow and handles late funding. Recovery/old-wallet proof and compromised-account rules need specialist review; no silent arbitrary wallet overwrite. Never ask for or store seed phrase/private key. Wallet challenge signature is not token approval or spending consent.

## 8. Result commitment and ResultAnchor
Preserve exact 11 fields ADR-004 V1: schema_version,result_id,job_id,attempt_id,worker_id,listing_id,outcome,failure_reason,result_digest,finished_at,key_id. M = exact ASCII prefix GPU-MARKETPLACE:SIGNED-RESULT:V1 plus LF, followed by UTF-8 RFC8785 JCS payload. Raw Ed25519 signature exactly 64 bytes decoded from canonical base64url-no-padding. No extra wallet/escrow/anchor fields in signed payload. Use accepted V-OUT plus locked context recheck; syntactically valid or merely signed claim not enough.
Selected construction (candidate exact constants to review/freeze before implementation):
```text
evidenceDomain = ASCII("FOXISM:EVIDENCE:V1") || LF
evidenceDigest = SHA256(evidenceDomain || uint32_be(len(M)) || M || signature64)
commitmentDomain = Keccak256(UTF8("FOXISM:RESULT-ANCHOR:V1"))
schemeVersion = 1
commitment = Keccak256(abi.encode(
    bytes32 commitmentDomain,
    uint16 schemeVersion,
    uint256 chainId,
    address anchorContract,
    bytes32 deploymentId,
    bytes32 anchorId,
    bytes32 salt,
    bytes32 evidenceDigest))
```
Domain strings above are proposed instantiation of selected construction, not separately frozen constants. Exact bounds/endian/type order, Keccak (not NIST SHA3), JCS/signature vectors across Python/Solidity/TS pending ACK. CSPRNG random 32-byte salt and independent random nonzero 32-byte anchorId, not escrowId and no public mapping to escrow/Job; collision/duplicate guarded. Persist stable ID/salt/commitment or sufficient immutable prep obligation in same eligible accepted funded receipt terminal transaction (IF-D07); prefer local prep before evidence expiry, no chain call or external storage prerequisite to release. Reuse exact material on retry; no new salt per attempt. D15 minimum retry material independent of Job purge, proof/authorized disclosure and salt/link TTL review; no infinite raw receipt retention, no reconstruction after purge. No mandatory legacy retro-anchor.
```solidity
publish(bytes32 anchorId, bytes32 commitment, uint16 schemeVersion, bytes32 actionId)
getAnchor(bytes32 anchorId) returns (bytes32 commitment,uint16 schemeVersion)
event ResultAnchored(bytes32 indexed anchorId, bytes32 commitment, uint16 schemeVersion, bytes32 indexed actionId)
```
ANCHOR_PUBLISHER_ROLE only; reject unsupported version, zero IDs/commitment, conflicting duplicate; same replay cannot create second publication or change commitment (exact return/revert semantics pending). Contract cannot validate accepted Job/Ed25519/oracle directly; trusts authorized publisher and off-chain eligibility. Independent anchor and settlement action IDs, confirmations neither gates other; old anchor obligations survive redeploy. Publication proves a commitment was recorded, not receipt truth, physical execution or full proof after retention. Public amounts/wallets/timing/action IDs remain linkable; disclose permanence and no raw receipt, internal Job UUID, oracle, user PII or dispute reason. D15 exact field allowlist and linkage/access/retention exception require stakeholder/normative review.

## 9. Signer roles, governance, emergency and version lifecycle
| Role/capability | Authority and restriction |
|---|---|
| Governance | role grants/revokes and reviewed resume, not arbitrary token withdrawal |
| FAUCET_MINTER_ROLE | bounded mintClaim only |
| REGISTRAR_ROLE | Provider reference/version operations only |
| QUOTE_SIGNER_ROLE | typed terms signature (not user tx) |
| BINDER_ROLE | bind eligible FUNDED escrow before expiry |
| SETTLEMENT_ROLE | scoped BOUND payout/refund |
| ANCHOR_PUBLISHER_ROLE | immutable anchor publication |
| PAUSER_ROLE | stop fund/bind, no arbitrary unpause or transfer |

Separate role-specific signer accounts/nonce lanes (one unresolved chain/signer), durable exact signed tx before send per P3A; quote signing separate capability from tx signers, user and Worker keys. Local disposable keys only; Sepolia protected secret injection and governed access, no keys/mnemonics/JWT/signed tx bytes in logs/Git/UI/artifact. No unmanaged external signer writes. Same process holding multiple keys is not strong compromise isolation: document trust/limit key access and signing policy; verify privileged operation cannot select arbitrary recipient/ABI/contract. Governance distinct from hot service keys; prefer 2-of-3 Sepolia via separately reviewed compatible external governance dependency, not approval to deploy/install new core contract. Alternative/threshold/admin transfer delay (e.g. compatible AccessControlDefaultAdminRules) and role admin graph require review; do not grant default admin to relayer or app ADMIN. Test loss of one key, grant/revoke and separation. No mainnet credentials.

Pause stops NEW fund/bind, not ordinary token transfers, expired-unbound reclaim or otherwise authorized safe exits/old obligations. Compromised role requires revoke affected key, quarantine ambiguous actions/lanes and reconcile canonical outcomes before rotation/restart; pause funding alone insufficient for settlement key incident. On-chain role revocation cannot undo already finalized effects; mempool/ordering races and governance liveness must be tested. Do not silently restore compromised role or use arbitrary admin payout/refund bypass. Review authority to resume, signer rotation, old signed quote validity and in-flight key-revoke behavior, emergency runbook and evidence/notifications before release. If safe recovery cannot be shown, remain HOLD. Preserve existing separate Phase2 Ed25519 rotation/compromise procedure.

Non-upgradeable four contracts. Deploy verified new compatible version, pin new manifest/deploymentId, stop issuing new old-version quotes and pause old fund/bind when safe; existing FUNDED may reclaim at expiry; do not strand bound escrow. Route new quote only after readiness; old authorized settlement/refund and independent anchor continue until reconciled. Keep old ABI/address/role/signer lanes and minimal obligations/anti-replay markers, do not overwrite manifests. Reuse compatible ComputeToken, no automatic reset of supply cap/day cap. If new token required, explicit token migration/supply-conservation/cap and outstanding allowances/escrow policy review, not authorized here. Retirement only after proof all obligations drained or reviewed recovery; no arbitrary withdraw/downgrade of chain state.

## 10. Threats and testing
| Threat | Required defense and proof |
|---|---|
| Cross-domain/deployment replay, tamper/front-run | EIP712 domain, deploymentId, caller payer, fixed token/registry, unique escrow/expiry, cross-language vectors |
| Double/excess mint, cap rollover | unique claim, supply/day caps, DB account/wallet pending reservations, epoch/expiry and canonical reconciliation |
| Stale Provider/wallet/listing | fund/bind active/version/payee, locked DB generation/version, rebind/late fund safe refund |
| Bind/reclaim/settlement races | half-open chain boundary, terminal once-only, recipient/amount immutable, pause safe exits |
| Reentrancy/token mismatch/surplus | safe fixed token, exact accounting, CEI/guard, no sweep, balance >= held |
| Wrong DB decision/compromised signer | scoped authority, truthful trust assumption, locked eligibility, revoke/quarantine, no false trustless claim |
| RPC disagreement/reorg/unknown tx | P3A independent finalized verification, separate pending, lane fencing/reconcile, no terminal rollback |
| Wallet replay/oracle leak | strict SIWE server context/nonce consume, scoped DB roles, no broad oracle SELECT |
| Commitment linkability | independent opaque anchor, random salt, versioned domain, no raw evidence/PII, D15 expiry/access |
| Supply reset/version drift | manifest/ABI pins, same token where compatible, drain old obligations |

Candidate invariant IDs:
| ID | Property |
|---|---|
| INV-01 | totalSupply <= cap, zero initial supply and bounded daily mint |
| INV-02 | one claim ID at most one mint |
| INV-03 | escrow ID cannot fund again |
| INV-04 | deposited = held + paid + refunded per escrow deployment |
| INV-05 | token balance of escrow >= held |
| INV-06 | never both PAID and REFUNDED; terminal at most once |
| INV-07 | payer/payee/amount immutable after fund |
| INV-08 | BOUND cannot reclaimExpired |
| INV-09 | anchor ID immutable commitment and scheme |
| INV-10 | unauthorized actor cannot cause privileged effect |
| INV-11 | funding pause preserves eligible safe exits |
| INV-12 | registry rebind/update does not retarget admitted escrow |

| Profile | CI candidate | RC candidate |
|---|---:|---:|
| Fuzz runs | 1024 | 10000 |
| Invariant runs | 256 | 1000 |
| Invariant depth | 64 | 128 |
Unit/negative roles and boundary tests, Solidity/Python/TS golden vectors, static analysis (pinned Slither or reviewed equivalent), Anvil integration required. Sepolia rehearsal at RC separately authorized, no public load benchmark. Use handler-based multi-actor invariant and ghost accounting, test successful transitions and track revert/call coverage to avoid vacuous PASS. Include cap/supply/epoch/expiry exact boundaries, randomized amounts and domain/field mutations, wrong signer/role/replay/nonce/key revoke/pause, registry version and rebind, unauthorized/duplicate anchor, unsolicited transfer/failed transfers/reentrancy, old-version exits. Candidate commands forge fmt --check, forge build, forge test -vvv, forge coverage under contracts; exact pinned profiles, static findings triage, seed/report/command and CI evidence pending. Security-critical unresolved findings block RC; coverage alone not proof. Cross-system real PostgreSQL role/lock/cutover and TV1 Gateway restart/reorg/unknown-commit + browser/wallet flow required; Foundry alone cannot prove DB integrity. PERF-736-V1 and PERF-736-FUNDED-V1 local preserved, measured confirmation separately, public testnet smoke not load evidence. All NOT_RUN.

## 11. Source layout (candidate)
```text
contracts/
  foundry.toml remappings.txt
  src/ ComputeToken.sol GPURegistry.sol JobEscrow.sol ResultAnchor.sol
  src/interfaces/ src/libraries/
  test/unit/ test/fuzz/ test/invariant/handlers/
  test/integration/ test/fixtures/
  script/Deploy.s.sol script/ConfigureRoles.s.sol
  lib/
backend/src/gpu_marketplace/
  identity/wallet_binding.py wallet_challenge.py wallet_verification.py
  result_verification/wire_v1.py commitment.py
  blockchain/quote_signing.py abi_validation.py   # TV3 coordinated with TV1 ports
  disputes/comparison.py                         # TV2/3/5 scoped capability
backend/tests/
frontend/src/web3/wallet.ts typedData.ts network.ts abi/
configs/chains/ tools/chain/
```
Existing identity and wire_v1.py retained. Candidate paths, no files created. Generated or verified common ABI from exact compiled artifact, no handwritten drift between Solidity/Python/TS; pinned dependency source/license/build manifest. No cache/private secret committed. Exact ownership File13.

## 12. Five packages and 16 bounded task PRs
| Package | Objective | Dependencies |
|---|---|---|
| P3C-01 | threat model, ABI/role/manifest/toolchain specification | TV1/2/4/5 contract review |
| P3C-02 | token, bounded mint and escrow fund/bind/reclaim | IF01/02/03/04/05/11, TV2/4 |
| P3C-03 | EOA wallet, Provider Registry, commitment and anchor | IF01/06/11, TV2/5, accepted V1 |
| P3C-04 | dispute comparison, settlement and governance/recovery | IF07/08, TV2/1/5 |
| P3C-05 | contract and cross-system security acceptance | all accepted slices |

| Task | Proposed branch | Dependencies and bounded result |
|---|---|---|
| P3C-01A | docs/p3c-01a-security-abi | full design review and dependency contracts; exact ABI/threat/roles/vectors docs; File13 hard predecessors: none; review L3 |
| P3C-01B | feat/p3c-01b-foundry-foundation | 01A; pinned build/test foundation; File13 hard predecessors: C01A; review L2 |
| P3C-02A | feat/p3c-02a-compute-token | 01B; ERC20/cap, no arbitrary mint or live deployment; File13 hard predecessors: C01B; review L3 |
| P3C-02B | feat/p3c-02b-bounded-faucet | 02A + accepted TV2 claim contract; cap/replay/epoch and durable handoff; File13 hard predecessors: C02A, B04A, B04D; review L3 |
| P3C-03A | feat/p3c-03a-wallet-binding | IF01 + TV2 persistence; exact SIWE/rebind proof; File13 hard predecessors: B04A, C01A; review L2 |
| P3C-03B | feat/p3c-03b-provider-registry | 01A/B + IF11; isolated registry, bind integration requires 03A; File13 hard predecessors: C01B; review L3 |
| P3C-02C | feat/p3c-02c-eip712-escrow-fund | 02A/03B + TV4 quote/TV2 terms; isolated fund/guard tests; File13 hard predecessors: C02A, C03B, D03A; review L3 |
| P3C-02D | feat/p3c-02d-escrow-bind-reclaim | 02C + IF04; time boundary and safe unbound exit; File13 hard predecessors: C02C; review L2 |
| P3C-03C | feat/p3c-03c-result-commitment | accepted V1 parser/verifier and TV2/5 contract; deterministic vectors; File13 hard predecessors: C01A; review L2 |
| P3C-03D | feat/p3c-03d-result-anchor | 03C + IF06; immutable publish/replay; File13 hard predecessors: C03C, C01B; review L3 |
| P3C-04A | feat/p3c-04a-dispute-comparison | accepted D14 scoped capability contract TV2/5; no broad oracle grant; File13 hard predecessors: B01C, C01A; review L2 |
| P3C-04B | feat/p3c-04b-escrow-settlement | 02D + D12/IF08 accepted policy; state/conservation/eligibility handoff; File13 hard predecessors: C02D; review L2 |
| P3C-04C | feat/p3c-04c-role-recovery-policy | role guards from first slice, 02B/03B/03D/04B; governance/revoke/pause/drain/runbook; File13 hard predecessors: C02B, C03B, C03D, C04B; review L2 |
| P3C-05A | test/p3c-05a-abi-golden-vectors | accepted typed interfaces; consolidated cross-language vectors; File13 hard predecessors: C02D, C03D, C03A, C04B, C02B, B04C, D03A; review L1* |
| P3C-05B | test/p3c-05b-contract-invariants | all four contracts + 04C; multi-actor and static proof; File13 hard predecessors: C04C; review L1* |
| P3C-05C | test/p3c-05c-chain-security-integration | 05A/B + 03A/04A + accepted TV1/2/4/5 integrations; Anvil E2E and approved Sepolia rehearsal; File13 hard predecessors: A05D, C05A, C05B, E02C, E03B, B04E; review L1* |

Each task one branch/PR from verified accepted main, test-first incl. negative role checks and needed local vectors in each slice, not defer to 05A/B. 02A/B/02C/02D isolated tests only until complete exits/settlement/recovery and explicit activation; no partial live escrow that locks funds with no safe exit. Registry/anchor/claim not activated before their dependency/runtime gates. Avoid circular dependency: TV1/2 adapters/SQL and TV3 Solidity tests use accepted typed ports and independent harnesses before full integration, no reliance on open PR. File13 finalizes task split, separate test/code/runtime/publication/deploy gates; no branch or coding authorized by this document.

## 13. Acceptance and ACK
| Acceptance | Required proof |
|---|---|
| P3C-ACC-01 | exact ABI/domain/manifest/role and pinned chain/build compatibility, mainnet refusal; B01/B07 |
| P3C-ACC-02 | bounded mint/cap/epoch, EIP712 replay/field and registry, escrow state/expiry/accounting/recipient/safe exit invariants; B02/B03 |
| P3C-ACC-03 | SIWE atomic proof/rebind, Provider canonical version and V1 commitment/golden vectors/independent anchor with D15 privacy; B01/B04/B07 |
| P3C-ACC-04 | scoped adjudication and effective-classification payout/refund, invalid raw receipt not premature refund, role revoke/quarantine/pause/drain and old supply/obligations; B03/B05/B06 |
| P3C-ACC-05 | unit/fuzz/invariant/static/negative tests, real-role PostgreSQL/Gateway reorg/restart and Anvil E2E, approved Sepolia RC rehearsal; R12/R14/B01..B07 |

TV1 ACK IF03/05/06/08/11/12: manifest, roles, signer lane, canonical verification, recovery; TV2 ACK IF01/02/03/04/05/06/07/08/11: exact bounds/nonce/claim/quote/escrow/commitment, scoped adjudication and retention/lock/atomicity; TV4 ACK IF02/03/04/11: price/base units/Provider version readiness; TV5 ACK IF01/02/03/04/06/07/08: wallet/intent/admission, V1 accepted evidence and UI. Actual source and each consumer per interface ledger must confirm exact reviewed SHA/version, affected normative IDs and test evidence; no ACK inferred. CONFIRMED_IMPACT Phase1 auth and Phase2 verifier/DB/Simulator; preserve existing normative until CR-D04. Stakeholder acceptance, normative sync and independent human L2/L3 reviews pending.

## 14. Findings ledger
| Finding | v0.2 response | Still required |
|---|---|---|
| C-P1-01 | FXTC metadata, zero supply, cap/no burn candidate | final sizing/pin and cap tests |
| C-P1-02 | bounded claim ABI, eligibility/epoch/cooldown/cap and reconcile, gas separate | exact clock/reservation/role and fixture proof |
| C-P1-03 | versioned opaque registry, fund/bind and DB recheck | exact ABI/version race and reactivation |
| C-P1-04 | EIP712 typed schema, deployment identity, replay vectors | frozen digest/signature/ABI and test vectors |
| C-P1-05 | state/ABI, half-open expiry and conservation | implementation/fuzz/real token proof |
| C-P1-06 | scoped trusted settlement, immutable decision, incident quarantine | exact eligibility/authority and DB race proof |
| C-P1-07 | SIWE/nonce/TTL/atomic proof and rebind | exact message/recovery policy and role tests |
| C-P1-08 | exact-construction candidate, independent anchorId, D15 limits | constants/vectors/privacy field allowlist and proof expiry |
| C-P1-09 | role separation/governance preference/revoke/safe exit | governance dependency, key custody/role admin and runbook |
| C-P1-10 | versioned redeploy/drain and token reuse/cap conservation | old-version manifest/retirement and migration proof |
| C-P2-01 | B06 corrected effective classification, invalid raw receipt no early refund | actual scenario tests |
| C-P2-02 | Foundry candidate profile, 12 invariants, static/E2E | pinned toolchain and actual evidence |
| C-P2-03 | paths, 5 packages/16 tasks and cross-owner ACK | File13 assignment and real ACK |

13 findings addressed at design level, not technically closed. TV1 accepted Phase3B v0.2 at 5661791f; 12 Phase3C directions selected at that HEAD. Phase3C v0.2 accepted by TV1 at 5f975860; revised Phase3D v0.2 pending. No normative docs, code, deployment, tests or rebase; PUB, CODE_AUTHORIZED, RUNTIME_INTEGRATION, DEPLOYMENT and MERGE HOLD. Next file: Phase3E Jobs & Worker.

## Phase 3D alignment
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
TV4 exact positive FXTC base-unit price/checked quote total <= uint256 and configured token cap (not balance guarantee); commercial/price versions off-chain, EIP712 typed schema unchanged. Registry active/version/payee checked fund and bind, current finalized projection and binding/listing/price version at admit. No allocation/release version bump; pause/resume invalidate unadmitted quote, monitor late funding; admitted escrow immutable. EVM financial readiness does not replace Ed25519 allocation readiness or impose new chain execution gate. TV3 review public aggregate allowlist/privacy and exact v2 readiness/quote handoff; no new contract or release cap approved.

## Phase 3E alignment
TV1 accepted Phase 3D v0.2 and selected P3E-D01..12 option A on 2026-12-01 at PR #95 @ `27d0d218ac30fc056efaa179cd087b2d7fb17c53`. See [Phase 3E v0.2](PHASE3E_JOBS_WORKER.md). This approves Client workflow, execution reuse, durable decisions, storage/report/proof/dispute and API/task directions including calibration candidates, not final DTO/DDL/SQL/encoding/retention/access policy, implementation evidence, stakeholder or independent human approval, cross-owner ACK, code, runtime activation or merge.
EIP712/escrow unchanged; signed terms can still fund until expiry despite owner abandon/invalidated quote; no new bind for known abort, track in-flight, original payer expired-unbound reclaim or durable proven BOUND no-Job refund. No admit/abort duplication or retarget after admitted. Accepted V1 bytes/Ed25519 and SHA256+Keccak independent anchor unchanged; owner-authorized retained proof package only after D15 exact allowlist/access/TTL, no public salt/raw evidence/escrow-Anchor mapping or private oracle. Ordinary synthetic report separate digest, not V1 preimage; export allowed fields only, no protected evidence retention bypass. Scoped unique trusted7d adjudication, early resolution/settlement delta review, no anchor prerequisite, effective classification and immutable receipt. Exact proof/export DTO and privacy ACK pending.

## UI Design alignment
TV1 accepted Phase 3E v0.2 and selected UI-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. See [UI Design v0.2](PHASE3_UI_DESIGN.md). This approves visual, UX, frontend architecture and ownership directions, not revised-text acceptance, actual asset/font/dependency licenses, visual reference capture, accessibility conformance, exact API/DTO, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
Single TV3 reviewed wallet/ABI/network adapter consumed by TV1/4/5: JWT separate from SIWE, explicit chain/binding/rebind checks, exact allowance and distinct FXTC/native test gas/faucet; no seed/private key or privileged signer methods. UI shows canonical status distinct from submitted/mined/202, no auto-retry unknown transactions. Public /explorer approved four-contract deployment directory only, /transactions role-scoped, no public Job/escrow/anchor mapping, raw evidence or salt. Owner retained proof and report export gated by D15 exact allowlist/TTL; Admin read-only. Wallet mobile/browser compatibility, dependency versions/license, exact DTO and privacy/security ACK pending, no contract changes.

## Task Assignment alignment — canonical task ordering
TV1 accepted UI Design v0.2 and selected TA-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`. See [Task Assignment v0.3](PHASE3_TASK_ASSIGNMENT.md). This approves task/dependency/reviewer-routing/governance directions only, not revised-text acceptance, final specialist contracts, actual stakeholder/human approval, ACK, evidence, merge or code/runtime permission.
[File13 §5](PHASE3_TASK_ASSIGNMENT.md) is the selected 86-node/225-edge graph; task rows above record the same short-ID predecessors and provisional review class, while original contract and runtime conditions remain applicable. A/B/C/D/E map to P3A/P3B/P3C/P3D/P3E. No implicit reverse hard dependency from full integration; any discovered incompatible prerequisite requires recorded graph revision. C01A exact ABI/threat/role docs before source implementation; C03A owns shared frontend web3 adapter and SIWE proof consuming B04A; C02C owns offchain quote signer plus reviewed EIP712 fund contract, no duplicate signer in TV4/5. C04A narrow compare after B01C, not full B02B; B02B uses accepted compare. C03C accepted V1 prerequisite outside DAG. C05A/B isolated vectors/invariants before A05D; C05C integration after authorized A05D, separately approved Sepolia rehearsal only. Exact ABI/role/adapter and source/consumer ACK pending. Default one task/branch/PR (or approved coherent group under AC-ADD-01) from accepted main, one primary active implementation PR per owner; no code, branch or merge authorization. Specialist and actual evidence review pending.

## Acceptance Criteria alignment
TV1 accepted Task Assignment v0.3 and selected AC-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`, with additional direction permitting task grouping to optimize time. See [Acceptance Criteria v0.2](PHASE3_ACCEPTANCE_CRITERIA.md). This records TV1 direction and exact previous-text acceptance, not acceptance of revised text, actual test results, specialist/independent/stakeholder approval, ACK, code, runtime, merge or deployment permission.
24 system acceptance groups/30 specialist groups, 67 requirement IDs, 86 logical task IDs/300 task-to-group links, original 225-edge/17-layer graph unchanged. Default one task/branch/PR or separately approved coherent grouping under AC-ADD-01; preserve all member IDs, external dependency order, highest risk/review, tests, owner/ACK, gate/rollback boundaries. 80 delivery PR is a selected planning reference only; no concrete group authorized and actual delivery count not frozen. Structural checks only; all new tests NOT_RUN.
TV3 B01–B07/R05/R12: four contracts, exact V1/EIP712/SIWE/commitment vectors, Foundry CI1024 fuzz/256x64 invariant and RC10000/1000x128 calibration, positive reachability and nonvacuous handler evidence, actual Anvil/authorized Sepolia; no duplicate transfer/anchor or mainnet, D15/role/ABI pending.
See File14 canonical per-task acceptance crosswalk; no mandatory case removed by delivery grouping. Specialist test IDs/fixtures/ACK and evidence pending.

## Release Readiness alignment
TV1 explicitly accepted Acceptance Criteria v0.2 and AC-ADD-01 controlled task grouping and selected RR-D01..12 option A, with no additional requirements, on 2026-12-02 (Asia/Bangkok) at PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`. This records approval of the pinned File14 text and grouping policy, and release-design directions only. Historical record at d55db49d: the revised File15 text and final package had not yet been accepted; see the current FPC ledger in File15.
[Release Readiness v0.2](PHASE3_RELEASE_READINESS.md) defines G-RC1..8/G5 exact accepted RC and G6 target-specific authorization. Phase3 feature-complete and release-ready; Phase4 deploy-only. Preserve 30 FR/37 NFR, 24 system acceptance groups/30 specialist groups, 86 logical task IDs/300 task-to-group links, 30 packages, 225-edge/17-layer DAG, 12 interfaces and 18 architecture decisions. AC-ADD-01 policy accepted; 80-PR scenario selected for planning only, no concrete group authorized. All new tests NOT_RUN. PUB/G3/G4/G5/G6, registry publication, deployment and MERGE HOLD.
TV3 four non-upgradeable contracts, Anvil/approved Sepolia only, exact source/compiler/ABI/bytecode/address/deploymentId/role/chain manifest and idempotent script with interrupted outcome reconciliation, prefer separately reviewed 2-of-3 governance; no extra core/proxy or mainnet. Target actual contract verification before affected activation, versioned drain and safe exits, no reset supply or undo transfers. Scoped signer secrets, security/Foundry/role/static/SBOM/license and incident proof pending.
Prior review/next-file statements in historical ledgers describe their original revisions; latest ledger governs current gates. Specialist contracts, review/ACK and actual evidence pending.

## Final consistency handoff
P3-D16 finality is distinct from Phase 2 D-16 retained-cache policy and PR #60 FAILED_NO_RECEIPT handling. C02C/C02D is a planning candidate only; preserve individual role/invariant/exit tests, no required independent checkpoint lost, separate AC-ADD-01 approval. Exact ABI/roles/golden vectors/D15 privacy and deployment governance pending applicable G3/G4. No registry/contract deployment activation.

## Current package review status
TV1 explicitly accepted Release Readiness v0.2 at PR #95 @ `90bfee86459ffe28bec76dad821c59800074e448` and selected FPC-D01..06 Option A on 2026-12-02 (Asia/Bangkok), without additional requirements. This authorizes proposal-only remediation and an 80-delivery-PR planning reference, not acceptance of the resulting exact diff, stakeholder acceptance, independent review, actual source/consumer ACK, code, runtime, registry/deployment activation or merge. All 15 original pinned document reviews are recorded; subsequent alignment diff remains subject to TV1 re-review. Current package: DESIGN_REVIEW_ONLY / CODE_HOLD / DO_NOT_MERGE.
Canonical current ledger: [File15](PHASE3_RELEASE_READINESS.md).
