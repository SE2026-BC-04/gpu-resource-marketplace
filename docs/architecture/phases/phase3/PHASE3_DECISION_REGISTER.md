# Phase 3 Decision Register

**Version:** v0.2 / 2026-12-01 (Master Architecture direction ledger)  
**Owner proposed:** TV1  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

Direction recorded from team lead conversation: prepare Phase 3 as feature-complete; include blockchain and closely follow Inferix UI; Phase 4 deploy only. On 2026-12-01 TV1 explicitly chose A for all six Master Architecture review questions on PR #95 @ `3f54b71b9f7b54d8fc7aa85a2224514c361b9fa8` (MA-D1..MA-D6, see Master Architecture §0). These are direction-level selections, not approval of this entire register or specific implementation contracts. Stakeholder L3 CR, normative-source synchronization, affected-owner ACK, two independent reviews, revised-text review and separate code/merge gates are pending. Review must record decision, rationale, approver/date and exact source HEAD; no inferred approval.

| ID | Proposal | Alternative / risk to resolve | State |
|---|---|---|---|
| P3-D01 | Hybrid off-chain execution / on-chain settlement | baseline no blockchain; fully on-chain rejected for queue/privacy/latency | TV1_DIRECTION_APPROVED (MA-D2); L3 pending |
| P3-D02 | EVM Solidity + pinned OpenZeppelin/Foundry, Anvil | Solana/Fabric; tooling compatibility | PROPOSED L3 |
| P3-D03 | Local + approved testnet (Sepolia candidate); no mainnet | local-only if testnet infeasible; chain finality policy | TV1_DIRECTION_APPROVED (MA-D1); exact chain/config pending |
| P3-D04 | ERC-20 test credit, bounded faucet, zero financial value | non-transferable internal credits; abuse controls | Test-credit direction selected (MA-D3); ERC-20/faucet pending |
| P3-D05 | Keep simulation only; no real GPU or public onboarding | real GPU is a separate CR; preserve trust disclaimer | BASELINE preserved; TV1_DIRECTION_APPROVED (MA-D1) |
| P3-D06 | Quote/fund/bind/admit saga; mandatory funded release path | optional legacy mode only during migration, no bypass | TV1_DIRECTION_APPROVED (MA-D3); saga/compatibility L2/L3 pending |
| P3-D07 | Private S3-compatible storage (MinIO candidate) | DB/local files; quota, TTL, licensing/image selection | Dual storage selected (MA-D4); S3/MinIO selection L3 pending |
| P3-D08 | Domain-separated salted commitment; V1 remains unchanged | raw receipt on-chain conflicts with privacy | PROPOSED |
| P3-D09 | Inferix reference layout/style, own assets/brand | exact screenshot-derived targets pending permission and capture | DIRECTION / details pending |
| P3-D10 | Modular monolith + bounded chain adapter, separate privileges | separate service; avoid lock/budget coupling | Centralized Manager selected (MA-D6); adapter topology L3 pending |
| P3-D11 | Phase 3 release ready, Phase 4 deploy only | earlier P2A-DEC-04 timing needs supersession | DIRECTION / CR pending |
| P3-D12 | fixed-price simulation escrow; dispute-gated full payout/refund | pro-rata/fees/slashing deferred; effective oracle outcome policy | TV1_DIRECTION_APPROVED (MA-D5 timing only); economics/ABI pending |
| P3-D13 | JWT plus one EOA wallet binding per chain/account | wallet-only auth / contract wallets; replay and rebind risk | PROPOSED L2 |
| P3-D14 | Separate narrow adjudicator capability, not Manager-wide oracle SELECT | security-definer function vs separate DB role; exact grants/SQL pending | PROPOSED L2 |
| P3-D15 | Chain metadata permanence exception, no direct identifiers; local detail purge | no permanent linkability claim; public wallet/amount risk | PROPOSED L3 |
| P3-D16 | Chain safe/finalized policy + deep-reorg fail-closed financial state | numeric confirmations/timeouts pending chain/RPC test | PROPOSED |
| P3-D17 | Durable user storage separate from job history; quota/delete; backup expiry | alternative restricted storage; exact limits pending | TV1_DIRECTION_APPROVED (MA-D4 dual storage); quota/delete/backup L3 pending |
| P3-D18 | Non-upgradeable v1 contracts; versioned redeploy/drain; restricted authority | proxy/multisig governance; key rotation/emergency refund runbook | PROPOSED |

## Blocking review decisions
Before schema/contracts/code: approve scope CR; settle D06/12 state transitions and timeouts; D14 least privilege; D15 retention and wallet privacy; D16 chain and reconciliation; D17 quotas and storage lifecycle; D18 role/upgrade policy. Confirm affected owners including Phase 2 contract owners. No numbers are implied by choice of library.

## Master Architecture direction rationale
- MA-D1/D2/D6: reuse Phase 2 and avoid real GPU/consensus scope; execution authority remains DB/Manager, not chain.
- MA-D3: prevent unfunded new Jobs; requires reviewed admission/abort/refund saga, canonical confirmation, legacy compatibility and idempotency.
- MA-D4: distinguish Job-scoped retention from durable Client data; quotas, permitted artifact copying and delete/backup policy pending.
- MA-D5: preserve the seven-day half-open filing rule and unique-dispute semantics while allowing earlier settlement eligibility after the unique timely dispute resolves; no early payout on OPEN dispute. Economic outcome mapping and chain finality still pending.

Only the six MA directions were reviewed. D02, precise D03 network, D04 token implementation, D07 storage implementation, D08, D09 details, D10 topology, D12 economics, D13–D16, D17 limits and D18 remain open as applicable. D11 remains previously stated direction with CR pending. CR and specialist documents will be reviewed separately; no human ACK is fabricated.
