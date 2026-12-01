# Phase 3C — Blockchain Smart Contracts and Security

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV3  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

## Proposal
EVM Solidity, pinned reviewed OpenZeppelin and Foundry/Anvil, explicit local/testnet chain allowlist; no mainnet or valuable asset. Responsibilities may be combined into fewer contracts (D18). No deployed contract or code in this package. Preserve Ed25519/JCS 11-field receipt, verifier context, signer rotation and V-OUT recheck. EVM wallet signatures are distinct from worker signing keys; on-chain anchor proves commitment publication, not compute truth.

| Logical contract | Responsibility |
|---|---|
| ComputeToken | ERC-20 test credits, capped mint/faucet controls, no redemption |
| GPURegistry | allowlisted provider wallet and opaque registry references, no live capacity |
| JobEscrow | exact integer amount, authenticated terms, one deposit/bind, single settlement/refund |
| ResultAnchor | opaque escrow id + versioned salted commitment after verified result |
| DisputeSettlement | enforce authorized settlement action and escrow transition; DB adjudication trusted |
| ReputationAnchor | optional periodic aggregate commitment, no per-job public attribution |

D02/04/12/18 must decide contract topology; RM-D06 requires on-chain Provider reference and allows optional reputation snapshot (not release blocker); no extra token economics, staking, governance or slashing. Use least-privilege named registrar, quote signer, binder, anchor publisher, settlement authority; separate faucet/admin. User Admin role read-only, contract operational roles are service credentials, never browser Admin. Non-upgradeable v1 proposed; pause blocks new funding/binding, preserves safe exits and existing obligations under reviewed policy; versioned migration/drain, no arbitrary admin withdrawal. Role rotation and compromised signer runbook, test-only secrets never Git.

## Proposed escrow state machine
```mermaid
stateDiagram-v2
  [*] --> FUNDED
  FUNDED --> BOUND: authorized bind before expiry
  FUNDED --> REFUNDED: expired unbound reclaim
  BOUND --> REFUNDED: authorized abort or terminal refund
  BOUND --> PAID: authorized terminal payout
```
FUNDED/BOUND amounts held; PAID/REFUNDED terminal; exactly one terminal transfer. Authenticated quote binds chainId, verifying contract/version, random escrow id, payer, payee, exact units, deadline; domain-separated typed signature or registration, nonce/replay guard. Verify actual transferred amount, standard non-fee-on-transfer test token; reject zero, overflows, duplicates, wrong caller, chain/contract replay, expired bind. Use safe ERC20 transfer, checks-effects-interactions/reentrancy guard; no arbitrary token address. Stable payout recipients set at funding, no rebind of existing payee. Expired unbound refunds and bind mutually exclusive even at boundary; define expiry in contract clock; reconcile DB clock independently. No autonomous bound timeout refund that races admitted jobs. Bound orphan goes through durable abort/refund; operator outage liveness limitation documented.

## Proposed economic decision table (D12, review required)
| DB authority outcome | Proposed token outcome |
|---|---|
| No admitted job, confirmed abort | full payer refund |
| QUEUED cancelled | full payer refund |
| Verified effective SUCCESS after dispute resolution/cutoff | full payee payout |
| Effective WORKER_FAULT / JOB_FAULT / SYSTEM_FAULT | full payer refund (simplified demo; no penalty/slashing) |
| Invalid/no receipt, timeout | full payer refund after terminal |
| OPEN dispute or unconfirmed/reorg | no final financial transfer |
No partial fee, no protocol fee; fixed quote = integer price per GPU-second × count × requested duration, bounded, rounded only via approved policy. Dispute correction uses oracle effective classification, not worker claim. Any accepted receipt with possible timely dispute must wait for window closure or resolved single dispute. Contract trusts authorized DB decision; no independent on-chain adjudication. Review D12 including JOB_FAULT economics and release SLA.

## Security
Wallet linking: logged-in JWT account requests server nonce bound to account, domain/URI, chain, purpose and expiry; user signs structured message; verify EOA address and atomic one-time consume, replay/wrong origin/chain reject. No seed/private key request. Rebind requires fresh proof and approved policy; existing quotes immutable. Do not put JWT in URL or localStorage if baseline forbids. Contract wallet EIP-1271 deferred pending decision. Browser guards not authority. Secret roles: user wallet, relayer, quote signer, Ed25519 worker, API/Manager DB creds all distinct; dev keys only disposable.
Commitment candidate: hash domain/version + chainId + contract + random 32-byte salt + digest of accepted canonical signed evidence with unambiguous fixed encoding. Exact ABI/algorithm/test vectors pending. Store salt/link only off-chain per retention; public chain wallet/amount/timing remains linkable, commitment not proof of privacy or computation. No raw receipt, internal Job UUID, oracle, PII or full dispute reason on chain. Public explorer sanitized, explicit permanence disclosure.

Threats: replay/cross-domain signature, unauthorized mint/payout, double settlement, allowance abuse, fee/token mismatch, reentrancy, malformed event, malicious RPC/reorg, relayer compromise, oracle access, chain metadata linkage. Test unit, fuzz, invariant conservation, negative roles, replay, expiry boundary, event version and local integration; static analysis review with pinned tools, all NOT_RUN.

Packages P3C-01 threat/ABI and decisions; P3C-02 token/escrow; P3C-03 wallet/registry/anchor; P3C-04 dispute trust/settlement; P3C-05 security and contract test evidence. ACK TV1/2/4/5 before code.

## Requirements alignment
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
RM-D03 bounded authenticated eligible faucet and separately prepared native test gas: reject unauthorized/excess/duplicate claims, isolate mint/gas roles, review limits and allowed network funding source. No valuable asset or real payment. RM-D04 exact integer base units, positive escrow amount required by proposed contract; final limits/denomination pending. RM-D06 mandatory confirmed Provider reference for new admissions, reputation snapshot optional; registry ABI/readiness/rebind/reorg pending. RM-D07 eligible verified funded-mode receipt anchor is mandatory but independent of settlement; neither confirmation gates the other, separate retry and action IDs, no retroactive mandatory legacy anchor; D15 minimal commitment persistence pending. Outcome-to-payout table remains proposal.
