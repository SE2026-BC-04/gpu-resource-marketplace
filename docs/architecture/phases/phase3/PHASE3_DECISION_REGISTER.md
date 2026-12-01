# Phase 3 Decision Register

**Version:** v0.5 / 2026-12-01 (RM direction alignment; technical review pending)  
**Owner proposed:** TV1  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

Direction recorded from team lead conversation: prepare Phase 3 as feature-complete; include blockchain and closely follow Inferix UI; Phase 4 deploy only. On 2026-12-01 TV1 explicitly chose A for all six Master Architecture review questions on PR #95 @ `3f54b71b9f7b54d8fc7aa85a2224514c361b9fa8` (MA-D1..MA-D6, see Master Architecture §0). These are direction-level selections, not approval of this entire register or specific implementation contracts. TV1 subsequently approved Master v0.2 at `80020aa821abd28b065373db20edceed4a8999b9` and selected CR-D01..04 A at that HEAD. See CR v0.2 for exact record. TV1 explicitly confirmed CR v0.2 on 2026-12-01 @ e1b7fa5a7f85af28206119c5a7f3e97be3fc9ac6 and selected RD-D01..04 (see README, written clarification controls RD-D02). TV1 scope approval is not independent stakeholder L3 acceptance; revised Requirements Matrix text, normative-source synchronization, affected-owner ACK, two independent human reviews and separate code/merge gates remain pending. Review must record decision, rationale, approver/date and exact source HEAD; no inferred approval.

| ID | Proposal | Alternative / risk to resolve | State |
|---|---|---|---|
| P3-D01 | Hybrid off-chain execution / on-chain settlement | baseline no blockchain; fully on-chain rejected for queue/privacy/latency | TV1_DIRECTION_APPROVED (MA-D2); L3 pending |
| P3-D02 | EVM Solidity + pinned OpenZeppelin/Foundry, Anvil | Solana/Fabric; tooling compatibility | PROPOSED L3 |
| P3-D03 | Local + approved testnet (Sepolia candidate); no mainnet | local-only if testnet infeasible; chain finality policy | TV1_DIRECTION_APPROVED (MA-D1); exact chain/config pending |
| P3-D04 | ERC-20 test credit, bounded faucet, zero financial value | non-transferable internal credits; abuse controls | Test-credit direction (MA-D3); bounded eligible faucet and test-gas capability selected RM-D03; ERC-20, limits/gas source pending |
| P3-D05 | Keep simulation only; no real GPU or public onboarding | real GPU is a separate CR; preserve trust disclaimer | BASELINE preserved; TV1_DIRECTION_APPROVED (MA-D1) |
| P3-D06 | Quote/fund/bind/admit saga; mandatory funded release path | optional legacy mode only during migration, no bypass | TV1_DIRECTION_APPROVED (MA-D3/CR-D02); retain legacy Jobs, no retrocharge; saga/cutover L2/L3 pending |
| P3-D07 | Private S3-compatible storage (MinIO candidate) | DB/local files; quota, TTL, licensing/image selection | Dual storage selected (MA-D4); S3/MinIO selection L3 pending |
| P3-D08 | Domain-separated salted commitment; V1 remains unchanged | raw receipt on-chain conflicts with privacy | Mandatory independent anchor direction RM-D07; encoding, retry and retention pending |
| P3-D09 | Inferix reference layout/style, own assets/brand | exact screenshot-derived targets pending permission and capture | DIRECTION / details pending |
| P3-D10 | Modular monolith + bounded chain adapter, separate privileges | separate service; avoid lock/budget coupling | Centralized Manager selected (MA-D6); adapter topology L3 pending |
| P3-D11 | Phase 3 release ready, Phase 4 deploy only | earlier P2A-DEC-04 timing needs supersession | TV1_DIRECTION_APPROVED (CR-D01/D04); stakeholder and normative sync pending |
| P3-D12 | fixed-price simulation escrow; dispute-gated full payout/refund | pro-rata/fees/slashing deferred; effective oracle outcome policy | TV1_DIRECTION_APPROVED (MA-D5 timing, RM-D04 exact pricing, RM-D07 independent anchor); economics/ABI pending |
| P3-D13 | JWT plus one EOA wallet binding per chain/account | wallet-only auth / contract wallets; replay and rebind risk | PROPOSED L2 |
| P3-D14 | Separate narrow adjudicator capability, not Manager-wide oracle SELECT | security-definer function vs separate DB role; exact grants/SQL pending | PROPOSED L2 |
| P3-D15 | Chain metadata permanence exception, no direct identifiers; local detail purge | public wallet/amount/time linkability; no erasure/anonymity guarantee | TV1_SCOPE_DIRECTION_APPROVED (CR-D03); exact minimization/retention/backup policy and stakeholder L3 pending |
| P3-D16 | Chain safe/finalized policy + deep-reorg fail-closed financial state | numeric confirmations/timeouts pending chain/RPC test | PROPOSED |
| P3-D17 | Durable user storage separate from job history; quota/delete; backup expiry | alternative restricted storage; exact limits pending | TV1_DIRECTION_APPROVED (MA-D4 dual storage); quota/delete/backup L3 pending |
| P3-D18 | Non-upgradeable v1 contracts; versioned redeploy/drain; restricted authority | proxy/multisig governance; key rotation/emergency refund runbook | Mandatory Provider reference RM-D06; optional reputation snapshot; contract topology and governance pending |

## Blocking review decisions
Before schema/contracts/code: CR v0.2 accepted by TV1; follow README publication/owner-docs review sequence, obtain stakeholder scope acceptance and complete full design review then normative sync per CR-D04; settle D06/12 state transitions and timeouts; D14 least privilege; D15 retention and wallet privacy; D16 chain and reconciliation; D17 quotas and storage lifecycle; D18 role/upgrade policy. Confirm affected owners including Phase 2 contract owners. No numbers are implied by choice of library.

## Master Architecture direction rationale
- MA-D1/D2/D6: reuse Phase 2 and avoid real GPU/consensus scope; execution authority remains DB/Manager, not chain.
- MA-D3: prevent unfunded new Jobs; requires reviewed admission/abort/refund saga, canonical confirmation, legacy compatibility and idempotency.
- MA-D4: distinguish Job-scoped retention from durable Client data; quotas, permitted artifact copying and delete/backup policy pending.
- MA-D5: preserve the seven-day half-open filing rule and unique-dispute semantics while allowing earlier settlement eligibility after the unique timely dispute resolves; no early payout on OPEN dispute. Economic outcome mapping and chain finality still pending.

Six MA directions and four CR decisions have been reviewed by TV1; Master v0.2 accepted at `80020aa821abd28b065373db20edceed4a8999b9`. CR-D01..04 mapping: scope/phase boundary (D01/D11 and selected dual storage/UI); legacy compatibility (D06); metadata permanence in principle (D15); design-first normative sync (all affected decisions). D02, precise D03 network, D04 token implementation, D07 storage implementation, D08, D09 details, D10 topology, D12 economics, D13/D14, D15 exact policy, D16, D17 limits and D18 remain open as applicable. CR v0.2 confirmation by TV1 recorded at e1b7fa5; stakeholder acceptance and specialist reviews pending; no human ACK is fabricated.

## README governance decisions (not technical P3-D approvals)
RD-D01 initial TV1 review all 15 files; RD-D02 written clarification overrides form B: #95 proposal publication merge under separate normal gates before member docs branches from updated main; RD-D03 full review and normative sync before per-task authorization with accepted dependencies; RD-D04 one bounded task/branch/PR in dependency order. Selected by TV1 @ e1b7fa5a7f85af28206119c5a7f3e97be3fc9ac6 (2026-12-01). README v0.2 accepted by TV1 at cf804c1. No merge authorization, code gate or stakeholder acceptance implied. PUB distinct from G1/G2/G3. Existing no-self-merge and independent review requirements remain.

## Requirements review ledger
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
RM-D01 candidate 30 FR/37 NFR; RM-D02 preserve 736 and API goals with separate funded profile; RM-D03 bounded faucet/test gas (D04/D13); RM-D04 valid exact price (D06/D12); RM-D05 opaque simulated artifacts, demo-v1 unchanged (D07/D17); RM-D06 mandatory Provider reference, optional reputation snapshot (D18/D13); RM-D07 required anchor independent of settlement (D08/D12/D15/D16). None selects EVM network, library, token decimal count, chain finality, quota, faucet amount or payout matrix.
