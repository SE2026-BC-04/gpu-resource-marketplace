# Phase 3C — Blockchain Smart Contracts and Security

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV3  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

## Selected direction (specialist review pending)
EVM Solidity, pinned compatible OpenZeppelin and Foundry/Anvil; Sepolia public testnet and local Anvil only, no mainnet or valuable asset. D18 selects four core non-upgradeable contracts. No deployed contract or code in this package. Preserve Ed25519/JCS 11-field receipt, verifier context, signer rotation and V-OUT recheck. EVM wallet signatures are distinct from worker signing keys; on-chain anchor proves commitment publication, not compute truth.

| Core v1 contract | Responsibility |
|---|---|
| ComputeToken | ERC-20 test credits, capped mint/faucet controls, no redemption |
| GPURegistry | allowlisted provider wallet and opaque registry references, no live capacity |
| JobEscrow | exact integer amount, authenticated terms, one deposit/bind, guarded refund/payout; includes DisputeSettlement responsibility |
| ResultAnchor | opaque escrow id + versioned salted commitment after verified result |

D18 selected exactly four core contracts; no separate DisputeSettlement or required ReputationAnchor; optional reputation snapshot deferred from core v1. RM-D06 requires on-chain Provider reference; no extra token economics, staking, governance or slashing. Use least-privilege named registrar, quote signer, binder, anchor publisher, settlement authority; separate faucet/admin. User Admin role read-only, contract operational roles are service credentials, never browser Admin. Non-upgradeable v1 selected; pause blocks new funding/binding, preserves safe exits and existing obligations under reviewed policy; versioned migration/drain, no arbitrary admin withdrawal. Role rotation and compromised signer runbook, test-only secrets never Git.

## Proposed escrow state machine
```mermaid
stateDiagram-v2
  [*] --> FUNDED
  FUNDED --> BOUND: authorized bind before expiry
  FUNDED --> REFUNDED: expired unbound reclaim
  BOUND --> REFUNDED: authorized abort or terminal refund
  BOUND --> PAID: authorized terminal payout
```
FUNDED/BOUND amounts held; PAID/REFUNDED terminal; exactly one terminal transfer. Authenticated quote binds chainId, verifying contract/version, random escrow id, payer, payee, exact units, deadline; EIP-712 signed quote (IF-D02), typed domain and nonce/unique escrow replay guard; no on-chain pre-registration. Verify actual transferred amount, standard non-fee-on-transfer test token; reject zero, overflows, duplicates, wrong caller, chain/contract replay, expired bind. Use safe ERC20 transfer, checks-effects-interactions/reentrancy guard; no arbitrary token address. Stable payout recipients set at funding, no rebind of existing payee. Expired unbound refunds and bind mutually exclusive even at boundary; define expiry in contract clock; reconcile DB clock independently. No autonomous bound timeout refund that races admitted jobs. Bound orphan goes through durable abort/refund; operator outage liveness limitation documented.

## Selected economic decision table (D12; detailed implementation review required)
| DB authority outcome | Proposed token outcome |
|---|---|
| No admitted job, confirmed abort | full payer refund |
| QUEUED cancelled | full payer refund |
| Verified effective SUCCESS after dispute resolution/cutoff | full payee payout |
| Effective WORKER_FAULT / JOB_FAULT / SYSTEM_FAULT | full payer refund (simplified demo; no penalty/slashing) |
| Invalid/no receipt, timeout | full payer refund after terminal |
| OPEN dispute or unconfirmed/reorg | no final financial transfer |
No partial fee, no protocol fee; fixed quote = integer price per GPU-second × count × requested duration, bounded, rounded only via approved policy. Dispute correction uses oracle effective classification, not worker claim. Any accepted receipt with possible timely dispute must wait for window closure or resolved single dispute. Contract trusts authorized DB decision; no independent on-chain adjudication. D12 selects full JOB_FAULT refund, no protocol fee; exact eligibility/ABI/race proof and release SLA pending. UPHELD alone does not determine payout: use effective outcome. Eligible verified receipt requires cutoff/no OPEN or unique timely dispute resolved, regardless of raw outcome.

## Security
Wallet linking: logged-in JWT account requests server nonce bound to account, domain/URI, chain, purpose and expiry; user signs structured message; verify EOA address and atomic one-time consume, replay/wrong origin/chain reject. No seed/private key request. Rebind requires fresh proof; IF-D09 invalidates unadmitted quotes by binding version, never mutates immutable signed terms or admitted payer/payee. Old signed quote may still fund on chain before expiry; reconcile/refund safely. Do not put JWT in URL or localStorage if baseline forbids. EOA-only v1 selected, contract wallet EIP-1271 deferred. One active wallet per account/chain and unique active address per chain; exact binding/rebind challenge proof pending. Browser guards not authority. Secret roles: user wallet, relayer, quote signer, Ed25519 worker, API/Manager DB creds all distinct; dev keys only disposable.
Commitment candidate: hash domain/version + chainId + contract + random 32-byte salt + digest of accepted canonical signed evidence with unambiguous fixed encoding. Exact ABI/algorithm/test vectors pending. Store salt/link only off-chain per retention; public chain wallet/amount/timing remains linkable, commitment not proof of privacy or computation. No raw receipt, internal Job UUID, oracle, PII or full dispute reason on chain. Public explorer sanitized, explicit permanence disclosure.

Threats: replay/cross-domain signature, unauthorized mint/payout, double settlement, allowance abuse, fee/token mismatch, reentrancy, malformed event, malicious RPC/reorg, relayer compromise, oracle access, chain metadata linkage. Test unit, fuzz, invariant conservation, negative roles, replay, expiry boundary, event version and local integration; static analysis review with pinned tools, all NOT_RUN.

Packages P3C-01 threat/ABI and decisions; P3C-02 token/escrow; P3C-03 wallet/registry/anchor; P3C-04 dispute trust/settlement; P3C-05 security and contract test evidence. ACK TV1/2/4/5 before code.

## Requirements alignment
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
RM-D03 bounded authenticated eligible faucet and separately prepared native test gas: reject unauthorized/excess/duplicate claims, isolate mint/gas roles, review limits and allowed network funding source. No valuable asset or real payment. RM-D04 exact integer base units, positive escrow amount required by proposed contract; final limits/denomination pending. RM-D06 mandatory confirmed Provider reference for new admissions, reputation snapshot optional; registry ABI/readiness/rebind/reorg pending. RM-D07 eligible verified funded-mode receipt anchor is mandatory but independent of settlement; neither confirmation gates the other, separate retry and action IDs, no retroactive mandatory legacy anchor; D15 minimal commitment persistence pending. Outcome-to-payout policy selected by TV1 in D12; exact ABI/eligibility and tests pending.

## Technical alignment
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
Four contracts: ComputeToken.sol, GPURegistry.sol, JobEscrow.sol, ResultAnchor.sol. No fifth faucet/proxy contract without explicit design review; faucet service/role mechanism pending. EIP-712 signed quote selected; SIWE-style wallet proof and Keccak-256 commitment are implementation candidates; exact schema/vectors pending. Confirm canonical finalized funding on Sepolia, explicit local Anvil test policy; separate anchor and settlement; no mint/gas key or service role in browser. Foxism product name does not freeze token name/symbol/decimals. Versioned redeploy/drain must support old escrow and pending anchor; no arbitrary withdrawal. All tests NOT_RUN.

## Interface alignment — File09 design review pending
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
Freeze EIP-712 domain chainId/verifyingContract/version and opaque escrow ID/payer/payee/amount/expiry message schema, signed-field tamper/rotation/replay tests. Define strict fund/bind expiry and expired-unbound reclaim mutually exclusive; DB deadline separate, never autonomous bound timeout. Stale signed quote after wallet rebind can fund until expiry; DB no-admission fence and authorized canonical abort/refund. Four ABI/manifest/events and mint claim role/limits; native gas separate. Anchor and settlement independent stable IDs, accepted terminal obligation atomic and decision/outbox atomic; D15 minimal records and least privilege oracle. Exact contract methods/errors/caps/expiry and role tests pending.

## Phase 3A alignment
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
TV3 provides versioned four-contract ABI/manifest, signed EIP-712 terms and role-specific signing capability for Gateway (one unresolved nonce per signer; exact signed bytes persisted securely before broadcast, no external account writer or blind replacement). Sepolia primary+independent finalized verification, exact event/state validation and trust policy; one RPC Anvil test policy. Candidate fund/bind expiry 30min and DB admission 60min distinct clocks, no bound timeout refund; exact expiry/fee/cap/role and reorg proof pending. Adjudicator scoped capability separate from Gateway, Admission and Maintenance; no broad Manager oracle SELECT. Role grants and signed transaction retention/access reviewed in File08/09.

## Phase 3B alignment — File09 review pending
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
TV3 must ACK exact NUMERIC bounds/integer validation and opaque chain IDs with TV2; wallet/provider rebind/cap, EIP-712 immutable quote and late-funding/refund; 36-table candidate persistence includes chain_signer_lanes/tx_attempts and separate anchor/settlement records. Four runtime identity groups, prefer verified scoped SECURITY DEFINER for eligible adjudication, no direct broad oracle SELECT, exact privileges/owner/SQL proof. D15 minimal pending obligations/consumed markers, completed detail TTL23d candidate; exact horizon, salt/commitment vectors and signed attempt confidentiality/retirement proof. Restore missing row cannot prove no admission/dispute, financial quarantine until verified. No ABI or SQL approved by this alignment.
