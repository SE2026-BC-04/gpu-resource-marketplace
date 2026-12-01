# Phase 3 Release Readiness / Phase 4 deployment-only

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV1  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

## Release gates
| Gate | Required evidence | State |
|---|---|---|
| G-RC1 Scope | approved L3 CR, revised FR/NFR/ADR/API/DB/test and phase docs, all decisions/ACK | HOLD |
| G-RC2 Phase2 | accepted dependency commits, migrations/grants, execution E2E | HOLD |
| G-RC3 Features | all 21 FR + approved extension FR, complete role UI | HOLD |
| G-RC4 Correctness | DB races, receipt verification, dispute/retention, escrow conservation, reorg | HOLD |
| G-RC5 Security | RBAC, oracle isolation, wallet/contract tests, secrets/dependency scan; no unresolved critical/high issue without explicit disposition | HOLD |
| G-RC6 Performance | 736 VUs and recovery evidence per ADR-007/NFR, chain latency separately | HOLD |
| G-RC7 Operations | backup/restore, evidence holds, metrics, bounded shutdown, external config, rollback rehearsal | HOLD |
| G-RC8 Release | versioned images, SBOM/dependency lock, Compose, migration plan, ABI/address deployment manifest, CI exact SHA, docs, owner sign-off | HOLD |

## Candidate manifest
Record git SHA/tree/tag, backend/frontend/simulator/container digests, migration head, contract source/bytecode/ABI hash, chain IDs and address manifest per env, configuration schema, secret inventory (names not values), storage version and bucket policies, tests/logs, rollback compatibility and known limits. Local disposable Anvil profile and approved public testnet rehearsal; no mainnet. Contract deployment must be scripted/idempotent, verify bytecode/address/roles/chain ID and funding policy. Seed data synthetic, no committed private keys. Freeze artifacts and release docs at Phase 3 exit.

## Phase 4 only
Provision target host/network/volumes, domain/DNS/TLS, secrets and allowed chain RPC; deploy exact RC images and reviewed migration/scripts; configure approved contract addresses or run already-reviewed deployment script, verify hashes and roles, backup, smoke test, observe, go-live/rollback. No new feature, API schema, contract logic, UI redesign or untested migration. If blocker found, stop rollout, restore safe state, return defect to release engineering, rebuild/retest/reapprove RC before retry. Smart contracts non-upgradeable v1 selected: rollback app does not undo finalized transfers; drain/reconcile old version, never redeploy silently against existing balances. Production wording means deployed simulation application on approved test chain, not actual compute/payment service.

## Limits
No verified hardware computation, no financial value, no unconditional recovery during DB loss or deep reorg, chain metadata permanent; retention policy exceptions documented. Local/testnet availability and operator trust limitations disclosed. All release gates HOLD; no deployment or runtime tests performed.

## Requirements alignment
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
G-RC3 includes all 30 candidate FR and G-RC6 all applicable 37 candidate NFR after normative approval; bounded eligible test-credit faucet/gas preparation, priced listings and confirmed Provider reference, dual storage with demo-v1 unchanged, and independent mandatory anchor and settlement are release capability requirements. Prove legacy cutover/no retrocharge, both anchor and settlement under failure/retry, funded benchmark alongside baseline regression, approved D15 retention, role-scoped history/explorer and actual testnet rehearsal. Exact threshold/profile, specialist contracts and evidence pending; all release gates HOLD.

## Technical alignment
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
Release manifest must pin four contract addresses/bytecodes/ABI per Anvil and Sepolia, role grants/keys (no values), finalized-chain configuration, reviewed old-version drain/rollback, SeaweedFS version/image/compatibility and restore results, EVM toolchain/dependency lock and Foxism UI artifacts. Local 736-VU funded/regression tests separate from public testnet rehearsal; fail closed if selected network/storage compatibility fails, return to decision review rather than silent fallback. No mainnet, real-value payment or new Phase4 features.

## Interface alignment
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
RC evidence includes exact versioned ABI/DTO/DB/role manifest, EIP-712 vectors, distinct deadline and legacy cutover tests, durable stable action and canonical projection fencing, independent anchor/settlement recovery, rebind/refund and immutable storage compatibility. Full global lock-order/race proof and every source/consumer ACK required; no normative change or runtime permission from this alignment. All gates HOLD.

## Phase 3A alignment and DEVOPS-05 dependency
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
Observed main@8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5 merged #97 (docs/devops/COMPOSE_CD_DESIGN.md); #96 retired foundation workflow. Preserve single primary ci-cd.yml and specialized concurrency workflow, exact tested archive/digest pull-back, main-only separately authorized publication, separate deployment activation, host lock through migration/update/smoke/rollback/outcome, protected secrets and encrypted off-host restore policy. Five-service/three-app-image CD design requires reviewed Phase3 topology/manifest delta: 11 local/10 Sepolia application services proposed, shared exact backend digest across six backend processes (API, Manager and four new), pinned Anvil/SeaweedFS/external images and four ABI manifests. No assumption CD has been implemented/activated. RC includes separate finalized/pending verification, independent RPC disagreement/freshness proof, durable signer/nonce/unknown recovery and offline admission, process health/drain/fault isolation, measured final budgets and funded profile. Candidate 30/60min expiry and 30/45s drain/grace are not deployment defaults; no rebase or normative/CD source edit. All gates HOLD.

## Phase 3B alignment
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
RC manifest includes reviewed 18+18 candidate physical schema/migration graph, real role grants and lock-race proof, approved D15 field/expiry/tombstone and atomic funded cutover; preserve no retrocharge and no destructive downgrade. Pinned SeaweedFS compatibility, global/owner quota sizing, immutable copy and guarded cleanup. Encrypted off-host coordinated PostgreSQL/object manifest backups, 24h cadence/7d retention and RPO24h/RTO4h rehearsal candidates (not safe loss guarantee). Restore keeps financial sending/admission and destructive cleanup HOLD until chain/nonce/consumption/hold/object reconciliation; missing off-chain records cannot prove no admission/dispute/refund, quarantine affected scope until proven safe. Align #97 CD backup policy and final measured release parameters. No deployment permission.

## Phase 3C alignment
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
RC pins compiler/OZ/Foundry/EVM target/ABI and bytecode, deploymentId, chain/contract versions, FXTC metadata/cap and final measured faucet policy, role ownership/governance and private key custody evidence, SIWE/EIP712/commitment vectors, Foundry fuzz/invariant/static and cross-system proof. Reviewed 2-of-3 governance dependency preference not deployment approval; old contract drain and compatible token reuse, no supply reset, emergency revoke/quarantine and safe exits proven. Separate approved Anvil E2E and Sepolia rehearsal, no mainnet, no public load proof. D15 field/retention and exact release constants pending; Phase4 only deploy exact approved RC.

## Phase 3D alignment
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
RC includes accepted P2 scheduler/DB/role dependencies, exact price/cap and commercial versions, canonical Provider readiness vs signer gate, strict FIFO at DB admission, bounded scan/pool proof, shared versioned Listing API/v1 read compatibility and fenced incompatible writers with legacy no retrocharge/no unfunded new Job. Role-correct Provider/Marketplace/Network and lifetime reputation, truthful stale/unknown/privacy, actual backend browser E2E. 5s/15s polling and scan sizing candidates measured; unchanged PERF-736-V1 and separately approved funded profile, actual chain confirmation separately. Independent anchor and settlement confirmations, no compulsory dispute. No release constants or deployment approval.
