# Phase 3A — Runtime Integration, Chain Gateway and Operations

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV1  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

## Goal
Integrate accepted Phase 2 Manager runtime with Phase 3 modules without replacing supervisor/executor or mixing chain I/O with transaction logic. Own architecture, runtime release gates, UI shell and landing implementation; contract semantics TV3, schema/UoW TV2.

## Work packages
| ID | Scope | Precondition / evidence |
|---|---|---|
| P3A-01 | Pin Phase 2 accepted SHA, migration head, grants, interface and full E2E evidence | P2 gate, no open PR assumed |
| P3A-02 | Chain RPC port, versioned ABI/config, local node profile | D02/03/16 + IF03 |
| P3A-03 | Durable outbox relayer; nonce serialization per chain/account | TV2 IF05, TV3 ABI |
| P3A-04 | Canonical event indexer and reconciliation | IF03/04; crash, reorg fixtures |
| P3A-05 | Runtime wiring; dispute/cleanup/chain isolated bounded cycles | IF07/08/12 |
| P3A-06 | Design system, public shell, landing, Admin dashboard | UI review |
| P3A-07 | Metrics, CI, release package, integration/load/recovery | RC gates |

## Runtime
Keep accepted scheduler, dispatch and inbox/finalization loops; use separate bounded admission for chain/dispute/cleanup work. Pin executor budgets, queue depth, DB pools and cadence in sizing review. No waiting RPC under SQL locks, no shared Session across tasks, no endless retries. Stop admission, drain within reviewed budget, persist unfinished work; restart reclaims leases and resumes from durable state. Chain not-ready only blocks funded admission and chain commands, not running job finalization, release or existing dispute evidence. Database unready fails closed.

Relayer reserves nonce under durable lease before signing, persists transaction intent and signed hash before broadcast where feasible, checks receipt and canonical chain state after timeout before replacement; same business action across replacement. Never send arbitrary different payment with same nonce. Redact credentials and signed secret material. Event indexer scans bounded ranges, persists canonical checkpoint and logs transactionally, uses chainId/contract/version/blockHash/txHash/logIndex identity; duplicate no effect. Reorg: roll back only unconfirmed/reversible projection, rescan common ancestor; deep reorg affecting admitted job or settled escrow quarantines affected finance records, alerts and reconciles without mutating terminal execution history. No claim exactly-once transport.

Metrics: queue age, executor saturation, DB contention, outbox pending/oldest, chain head lag, confirmation age, RPC failure, nonce stalls, reorg depth, unresolved holds, object purge backlog. Readiness per subsystem; liveness no external RPC requirement; no secrets/PII in logs. Admin read-only; operational emergency procedures outside user role.

Tests: P3 acceptance B05/R11/R14; fault injection before/after commit, broadcast unknown, duplicate event, replacement, restart, shallow/deep reorg, chain outage during finalization, shutdown saturation. All NOT_RUN.

## Requirements alignment
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
Independent registry/anchor/settlement durable actions and reconciliation, no shared success flag or settlement waiting on anchor. Required confirmed Provider projection gates new funded admission only; preserve running execution during RPC outage/reorg. Review bounded faucet/test gas operational provisioning, separately credentialed. Preserve PERF-736-V1 regression and design versioned funded workload with 736 VUs, API p95 goals and separate E2E quote/chain/confirmation/admission measurements; no production legacy admission bypass, no 202 counted as admitted. Exact sizing and chain targets pending.

## Technical alignment
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
D02/03 select EVM, Anvil local/CI/736-VU funded benchmark and Sepolia public rehearsal only; version-pinned web3.py candidate, validate chain ID/contracts and RPC. D16 public-testnet canonical finalized policy for Provider/funding/binding, explicit local deterministic test policy, fail closed on stale/inconsistent finality; deep-reorg financial quarantine. D10 isolated bounded gateway/adjudicator/cleanup processes within shared modular backend, exact placement/budget pending; no Manager oracle access. Four versioned contracts and independent anchor/settlement; persist old-version obligations through redeploy. SeaweedFS compatibility and failure isolation, release scripts and Foxism shell; exact RPC/nonce/pool/deadline policies pending.

## Interface alignment — File07 design review pending
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
TV1 to define IF03/04/05/12 canonical contiguous event/projection/checkpoint generation and freshness fence, RPC trust and deep-reorg quarantine, per-signer/chain durable nonce lease and unknown-broadcast/commit reconciliation, stable action IDs and independent anchor/settlement retries. Fixed persisted DB admission deadline separate from chain expiry; timely bind late finality valid only before DB deadline with locked recheck. Keep RPC/HTTP/storage outside locks, bound pools/drain, no exactly-once network claim; D15 minimum old-version obligations. TV2 lock-matrix, TV3 ABI, TV4 pricing/readiness and TV5 admission dependencies remain pending; exact timeouts/process placement/budgets File07.
