# Phase 3 Master Architecture — Foxism Hybrid Blockchain GPU Marketplace

**Version:** v0.2 / 2026-12-01  
**Package revision:** FPC-D01..06 A remediation (2026-12-02); resulting exact revision pending TV1 re-review. Historical approval labels apply only to pinned texts.
**Owner proposed:** TV1  
**Status:** DRAFT / TV1_MASTER_V0.2_APPROVED / STAKEHOLDER_PENDING / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

## 0. TV1 review record — Master Architecture

Reviewed source: PR #95 @ `3f54b71b9f7b54d8fc7aa85a2224514c361b9fa8`, 2026-12-01. Team lead explicitly selected all six A options in the Master Architecture review and requested revision before the next file. No additional requirements stated. This records direction approval only, not stakeholder acceptance of L3, independent review, cross-owner ACK, revised-text approval, merge or coding authorization. The six review-question labels below are not the P3-D register IDs.

| Review item | TV1-selected direction | Register mapping |
|---|---|---|
| MA-D1 | Simulated GPU, actual blockchain on local/testnet; no mainnet/value-bearing payments | P3-D03, D05 |
| MA-D2 | Hybrid: off-chain execution, on-chain transactions and evidence | P3-D01 |
| MA-D3 | Mandatory test-token escrow before creation of every new Phase 3 funded-mode Job | P3-D06, D04 (test-credit direction only) |
| MA-D4 | Both temporary Job storage and separate durable Client storage | P3-D07 SeaweedFS selected subject to compatibility; D17 limits pending |
| MA-D5 | For eligible accepted receipts: settle at/after seven-day filing cutoff with no OPEN dispute, or earlier after resolution of the unique timely dispute | P3-D12 (timing only) |
| MA-D6 | Centralized Manager and on-chain transactions; no distributed execution-manager network | P3-D10 (runtime placement details pending) |

On 2026-12-01 TV1 explicitly approved Master Architecture v0.2 at PR #95 @ `80020aa821abd28b065373db20edceed4a8999b9` and selected all four CR-D01..04 options A (scope, legacy compatibility, metadata permanence in principle, deferred normative sync). See [CR-P3-BLOCKCHAIN-01](../../../development/change-requests/CR-P3-BLOCKCHAIN-01.md) v0.2. This subsequent record confirms the reviewed v0.2 text, not independent stakeholder acceptance, specialist decisions or code/merge authorization. TV1 scope decision APPROVED. TV1 subsequently confirmed CR v0.2 on 2026-12-01 @ e1b7fa5a7f85af28206119c5a7f3e97be3fc9ac6; stakeholder acceptance remains PENDING. Governance directions RD-D01..04 selected at the same HEAD, with written clarification RD-D02: #95 proposal publication first, then member docs branches from updated main, subject to normal gates. See README; no merge or code authorization. Reconcile FR/NFR, ADRs and affected owners after design-package review and before any Phase 3 coding gate. Subsequent P3-D01..18 selections recorded at fa751de in Decision Register v0.6; exact specialist contracts pending.

## 1. Outcome and authority
Deliver Foxism, a reproducible web-based GPU **simulation** marketplace with all original requirements complete, mandatory confirmed blockchain-backed test-credit funding for new Jobs in the Phase 3 release mode, role-specific product UI, separate temporary Job and durable Client storage, and operational readiness. Phase 4 only deploys the exact candidate. No real GPU workload, payment, valuable token, public provider registration, distributed hardware attestation, multi-listing allocation, advanced scheduler, or decentralized consensus implementation. Do not claim a decentralized execution network: Manager and oracle remain trusted centralized services.
 
Sources at pinned baseline: [vision](../../../project-vision-and-scope.md), [FR](../../../functional-requirements.md), [NFR](../../../non-functional-requirements.md), [ADR-001..008](../../decisions/), [Phase 2](../phase2/), [database design](../../../design/database-design.md), [API](../../../design/api-contract.md), [change control](../../../development/change-control.md). Existing vision/FR/ADR-008 exclude blockchain; P2A-DEC-04 documents future Phase 4 EVM integration. CR-P3-BLOCKCHAIN-01 proposes superseding only that timing/scope, not Phase 2 execution behavior. No normative source edited yet.

## 2. Reference architecture
Inferix references reviewed 2026-12-01: [docs repository](https://github.com/inferixgpu/docs), [whitepaper](https://docs.inferix.io/inferix-whitepaper), [distributed visual computing](https://docs.inferix.io/inferix-whitepaper/decentralized-visual-computing), [rendering flow](https://docs.inferix.io/inferix-whitepaper/introduction/rendering-network-using-crowdsourced-gpu), [verifier](https://docs.inferix.io/verifier-node-guide/what-is-verifier-node/how-do-the-verifier-node-work), [current website](https://inferix.io/). Inferix separates coordination, execution and verification with storage and on/off-chain verification. Adapt the separation and transaction transparency, not its PoR/IFX economics, task splitting or physical GPU claims. Current homepage emphasizes infrastructure and links legacy dashboards; UI screenshot inspection is pending.

## 3. Logical architecture
```mermaid
flowchart TD
  U[Client / Worker / Admin] --> WEB[Foxism React app]
  WEB --> API[FastAPI JWT / RBAC]
  WEB --> W[User wallet]
  API <--> DB[(PostgreSQL)]
  API --> OBJ[(Private SeaweedFS S3 - conditional B05A)]
  M[Manager - Phase 2 supervisor] <--> DB
  M --> SCH[Scheduler / TX-ALLOCATE]
  M --> SIM[Worker Simulator]
  SIM --> API
  M --> V[Pure verifier + finalizer]
  V --> DB
  ADM[Admission Worker - separate process] <--> DB
  ADJ[Adjudicator - scoped oracle] <--> DB
  MAINT[Maintenance Worker - separate process] <--> DB
  MAINT --> OBJ
  GW[Chain Gateway - relayer / indexer] <--> DB
  GW <--> CH[Anvil or Sepolia - four contracts]
  W --> CH
```
Backend modular monolith remains; existing API, Manager and Simulator process boundaries retained. P3A-D01 selects four separate new backend processes (Gateway, Admission Worker, Adjudicator, Maintenance), shared image/codebase; detailed capability grants and process configuration pending. RPC and object I/O outside DB locks/UoW. Three Phase 2 manager loops remain independently supervised; extra work cannot consume scheduler/finalizer budgets unchecked.

## 4. Authority boundaries
| Domain | Authority | Not authoritative |
|---|---|---|
| Roles, ownership, listings, capacity, job FIFO and terminal state | PostgreSQL transactions + server policy | wallet, chain |
| Signed receipt | Ed25519 canonical V1 + historical registry key/context | transaction inclusion alone |
| Simulated outcome truth | immutable preexisting reference, narrow adjudicator only | receipt signature, chain |
| Test balances, escrow and settlement | confirmed canonical chain contract state | DB projection, browser |
| Effective reputation | durable lifetime DB counters, atomic corrections | optional on-chain snapshot |
| Job artifacts | private object store + DB ACL/manifest | public IPFS, arbitrary URLs |
| Time | trusted DB clock for filing/retention; chain timestamp for its own protocol limits | browser time |

## 5. Core use cases and lifecycle

### 5.1. Provider registration and resource management
Existing authenticated Worker links a verified wallet, creates/edits/pauses a simulated Listing. PostgreSQL remains authority for ownership, listing state and capacity. RM-D06 requires a confirmed canonical on-chain opaque Provider reference for new funded admission; PostgreSQL remains capacity/reputation authority. Exact registry ABI, lifecycle/rebind and readiness policy remain P3-D18/IF11 pending. A ready listing must have a valid integer-unit price (RM-D04). Public provider registration and physical GPU attestation remain out of scope.

### 5.2. Funded admission and execution
1. Authenticated Client links wallet, chooses one Listing, count and duration, prepares server-generated expiring quote with immutable payer/payee, units and version. Quote/intent does not create a Job or reserve GPUs.
2. Client locks test credits in escrow. The proposed IF-04 saga validates canonical deposit and bound escrow under a reviewed chain finality policy; a submitted/pending transaction or a browser claim is not confirmed funding. No unfunded new Job in release mode.
3. In one reviewed DB admission UoW, revalidate authenticated ownership, quote, Listing ACTIVE, version and limits, and atomically create exactly one QUEUED Job plus protected simulation reference. FIFO begins at actual accepted Job admission (not quote time or blockchain submission time); preserve Phase 2 lock-order and capacity rules. A confirmed deposit does not guarantee Job admission or allocation.
4. Manager schedules, dispatches, receives V1 signed receipt, verifies and finalizes via existing Phase 2 contracts. Terminal transition, GPU release and effective reputation apply at most once. Chain or storage outage must not keep a terminal Job holding GPU; exact storage failure classification and artifact recovery are pending. Existing historical Jobs without escrow are never retroactively charged. Legacy admission path may remain for migration/testing only, not a release-mode bypass.
5. Publish verified result commitment via durable outbox, asynchronous to Job finalization. Anchor pending/failure is a separate state; must not rewrite original receipt or delay the existing DB-based dispute filing window. RM-D07: anchor required for eligible accepted verified funded-mode receipts, but neither its confirmation nor failure gates settlement; both have independent durable work and acceptance. Legacy Jobs have no mandatory retroactive anchor. Retention-crossing minimum precomputed commitment/retry data requires D15 approval.

### 5.3. Dispute and settlement
For an eligible Job with accepted verified receipt, the existing filing window is the half-open interval [terminal_at, terminal_at + 604800 seconds), using the trusted DB decision instant after the Job lock. At most one timely dispute per Job. A resolved unique dispute cannot be reopened or replaced. Settlement may become eligible at/after the cutoff with no OPEN dispute, or earlier after that unique timely dispute has been resolved. OPEN disputes block settlement until resolution even after seven days. Filing and settlement decisions must serialize under reviewed locks. The original receipt remains immutable; upheld adjudication atomically adjusts the effective reputation classification once. Outcome-to-payout/refund policy, settlement instruction, chain confirmation and liveness bounds remain P3-D12/D16 design review items. Cancellation/no eligible receipt and no-Job abort use the separately reviewed refund path, not an artificial seven-day dispute hold. No dispute or escrow dependency holds GPU capacity after terminal commit.

### 5.4. Two storage lifecycles
TEMP_JOB stores authorized synthetic inputs/outputs and Job-linked evidence; follow 23-day detailed-history eligibility and OPEN-dispute hold. DURABLE_USER is a separate private Client-owned quota domain, with explicit persistence and owner deletion, not implicitly deleted at Job expiry. Never automatically copy protected references, receipts or dispute evidence into durable storage to evade retention. Define the permitted explicit user artifact export/copy policy, access controls, limits, orphan cleanup, backup and expiry before code; storage technology and exact quota/TTL remain open. No real workload execution.

### 5.5. User and operational experience
Show independent intent/funding, execution, verification, anchor, dispute, settlement and storage statuses. Provide transparent pending/failed/refundable states rather than fake success. Admin remains read-only; contract/service privileges are separate from user roles. Foxism is the product name. Inferix-inspired visual fidelity must be reviewed against permitted reference captures; no Inferix branding, affiliation or live GPU claim.

## 6. Non-negotiable invariants
One listing/job; FIFO per listing; never exceed capacity; pause blocks new submissions/allocations; only QUEUED cancel; terminal immutable; stable attempt and V1 bytes; V-OUT plus locked recheck; existing signer fence and proof gate; exactly-once release/effective reputation. JWT HS256/900s and role ownership unchanged. Phase 2 Manager has no oracle SELECT; separate L2 reviewed adjudicator access. Retention 23d with OPEN evidence hold; no on-chain personal data or full receipt; explicit immutable financial metadata exception needed. No live credentials or actual value.

## 7. Failure and trust boundaries (proposed safeguards; detailed design pending)

| Failure | Required architectural behavior / proof obligation |
|---|---|
| Escrow funded/bound but admission rejected or process crashes | Durable intent, unique admission mapping and mutually exclusive ADMITTED vs ABORTED_NO_JOB decisions under reviewed locks. Resume admission or persist abort + refund instruction; no duplicate Job or premature refund of an admitted Job. Unbound expiry reclaim only after safe contract guard. Bound-orphan refund requires durable proof of no admission, not blind timeout. Operator/RPC outage may delay refund; bounded retry, alert, escalation and recovery SLA pending. |
| Chain/RPC unavailable while Job runs | Continue trusted DB/Phase 2 execution, finalization and release; persist anchor/settlement requests and reconcile after recovery. Block new funded admission when canonical funding cannot be established. Never invent confirmation. |
| Reorganization affects previously confirmed funding or settlement | Quarantine affected financial state and reconcile confirmed contract/projection; no rollback of committed terminal execution history or double release. Finality parameters and deep-reorg response pending. |
| Filing races with settlement | Lock Job before trusted DB clock, enforce one dispute, atomically record eligibility/instruction and durable outbox. No early or duplicate settlement. |
| Oracle access | Preserve Phase 2 Manager/Finalizer no SELECT. Adjudication obtains only separately approved least-privilege access to necessary immutable reference/evidence; API roles, Simulator, Worker, Client and Admin cannot retrieve oracle. |
| Retention vs permanent chain history | Do not publish full receipts, private data or internal Job IDs. Use opaque identifier and proposed salted versioned commitment. Public wallet/address/amount/timing may remain linkable forever; no anonymity or erasure guarantee. Separate minimal financial obligation/projection state from detailed evidence; D15 exception and cleanup boundaries require stakeholder approval. Do not keep all Job detail indefinitely for unresolved chain actions. Preserve OPEN dispute hold and lifetime counters. |
| Storage outage or partial deletion | Durable object-manifest/cleanup saga and owner ACL; coordinate DB/object lifecycle and evidence hold; no false deletion or false success. Exact failure and backup policy pending. |

## 8. Runtime and deployment boundaries (selected logical topology; implementation and activation pending)
- Browser React: untrusted input, no service/signing secrets; wallet signs user transactions directly against allowlisted chain/contract.
- API FastAPI: JWT/RBAC and request validation; existing API DB privileges; no arbitrary oracle read or contract settlement role.
- Manager: centralized Phase 2 supervisor and bounded execution; Scheduler/Verifier/Finalizer remain existing logical modules; no RPC or object I/O inside a DB transaction.
- Worker Simulator: isolated process and Ed25519 signer, no protected oracle access and no wallet/relayer secret.
- Admission Worker: independent process for durable admission through reviewed TV2 transactions.
- Adjudicator: independent process, scoped protected evidence; exact SQL/grants require specialist and applicable L2/L3 review.
- Maintenance Worker: independent bounded settlement/anchor/report preparation and cleanup; no Manager-owned lifecycle or broad oracle access.
- Chain Gateway: separate backend process with bounded relayer/indexer workers, dedicated minimal service credentials and durable DB outbox/projection; specialist review of budgets/grants/trust model pending. All four new processes share the Backend image, not identities or lifecycle ownership.
- PostgreSQL: transaction authority; private object storage: authorized bytes and manifests; EVM: test-credit/escrow/commitment state. Wallet and authorized gateway reach EVM directly; database does not call RPC. Runtime readiness is subsystem-specific; no external RPC liveness dependency for running-job finalization.

## 9. Implementation approach and dependency gates
Keep Phase 1/2 stable until affected owners ACK; local deterministic EVM and private object-store profiles; feature gating for rollout only, not permanent acceptance bypass; no direct branch stacking without documented base/dependency. Contract addresses/chain IDs/ABI versions pinned. No chain call in TX-SUBMIT/TX-ALLOCATE/TX-FINALIZE.
1. Follow README governance: complete all 15 initial TV1 reviews, separately close proposal-publication gates for #95 before any merge, verify merged proposal on main, then owner docs PRs from updated main and specialist design review. Proposal publication is not normative activation. Obtain/confirm stakeholder L3 scope acceptance, synchronize and review affected normative sources per CR-D04, obtain affected-owner ACKs and independent reviews; pin and verify accepted Phase 2 dependency SHA, migration and runtime evidence.
2. Review interfaces and test oracles first: original Dispute/Retention/Dashboard completion, escrow/quote admission and settlement race, wallet/ABI, schema/grants, storage lifecycle and quota.
3. After separate slice CODE_AUTHORIZED, develop isolated contract/schema/storage work and UI design system against approved interfaces; then gateway/indexer and funded admission/marketplace integration. Do not require all Phase 2 work before independently authorized isolated slices, but no runtime integration with unaccepted dependencies.
4. Integrate full role UI, test successful/failure/refund/reorg/dispute paths, retention, security, 736 active-user workload and recovery; package exact RC with deployment/rollback rehearsal. Phase 4 deploys only approved artifacts.
 
## 10. Review findings and closure ledger
| File 01 finding | v0.2 treatment | Remaining owner review |
|---|---|---|
| P1-01 | Durable admission/abort/refund and crash/retry described | TV1/2/3/5 IF-02/04/05, ABI/lock proof and refund SLA |
| P1-02 | Chain outage isolation described | TV1/2/3/5 budgets, finality and recovery tests |
| P1-03 | MA-D5 settlement timing clarified against IF-08 | TV2/3/5 exact atomic close/filing protocol and economic matrix |
| P1-04 | Data boundary and minimal financial metadata exception flagged | TV1/2/3 stakeholder D15 retention/chain privacy |
| P1-05 | Narrow adjudicator access required | TV2/3/1 D14 role/grant proof |
| P2-01 | Dual storage mandatory direction recorded | TV2/5 D07/D17 quota, TTL, copy/delete/backup |
| P2-02 | Contract responsibilities still logical | TV3 ABI/minimal contract topology D18 |
| P2-03 | Logical runtime/trust boundaries added | TV1/2/3/5 process/container placement and sizing |
| P2-04 | Reference capture/visual fidelity explicitly pending | TV1/4/5 UI review |

Inter-phase impact: CONFIRMED_IMPACT to Phase 1 submit/read/auth and Phase 2 DB/finalization/dispute handoffs in the proposed Phase 3 release mode. TV1 approved Master v0.2 at 80020aa and four CR scope decisions; source/consumer ACKs and independent stakeholder/human reviews remain PENDING. No normative baseline changes. All implementation/test evidence NOT_RUN. CR v0.2 accepted by TV1 at e1b7fa5; README v0.2 accepted at cf804c1. RM-D01..07 selected at cf804c1; Matrix v0.3 accepted at fa751de; all 18 P3-D directions and Foxism name selected; Decision Register v0.6 accepted at d53e058; IF-D01..09 selected; Interface Contracts v0.2 accepted at 319af509e; P3A-D01..08 selected; Phase 3A v0.2 accepted at 5f4ac462; P3B-D01..10 selected; Phase 3B v0.2 accepted at 5661791f; P3C-D01..12 selected; Phase 3C v0.2 accepted at 5f975860; P3D-D01..10 selected; Phase 3D v0.2 accepted at 27d0d218; P3E-D01..12 selected; Phase 3E v0.2 accepted at a9bb4a47; UI-D01..12 selected; UI Design v0.2 accepted at 4620145c; TA-D01..12 selected, Task Assignment v0.3 accepted at 37a3af56; Acceptance Criteria v0.2 and AC-ADD-01 accepted at d55db49d; revised Release Readiness v0.2 and final package review pending. Proposal publication and coding gates remain distinct. Coding and merge HOLD.

## 11. Requirements alignment record
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
Bounded test-credit faucet and test-gas preparation, mandatory valid pricing, opaque attachment-only demo-v1 storage, mandatory Provider reference and independent anchor/settlement are requirement-level constraints. Readiness/chain confirmation and benchmark details remain specialist decisions; no new runtime grant.

## 12. Selected architecture constraints
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
EVM/Solidity/OpenZeppelin/Foundry; Anvil local and Sepolia public testnet (no mainnet); ERC-20 bounded faucet and distinct test gas; SeaweedFS via private S3 adapter conditional on compatibility; four non-upgradeable core contracts ComputeToken, GPURegistry, JobEscrow (including settlement), ResultAnchor. Reputation stays in DB. JWT + EOA, dedicated scoped adjudicator, isolated background processes; canonical finalized public-testnet funding. Fixed-price effective SUCCESS full payout and all faults/cancel/no-Job abort full refund subject to approved eligibility; anchor independent of settlement. Exact versions, encoding, role grants, finality/retry, schema, quotas and cutover still specialist-gated.

## 13. Interface alignment
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
EIP-712 signed quote, separate fixed DB admission deadline and chain fund/bind expiry; confirmed timely bind may admit after chain expiry only before DB deadline and if all locked checks hold. Rebind invalidates unadmitted quote versions but cannot redirect admitted escrow; stale signed terms may fund until chain expiry, so reconcile/refund. Atomic canonical projection/checkpoint generation fencing and admission/abort, durable anchor obligation in terminal commit and atomic settlement instruction/outbox, independent actions. DB does not provide atomicity with external chain; D16 finality and reorg quarantine apply. Stage/verify immutable storage content, quota and conditional access; immediate access check via backend proxy if required. Exact ABI/DTO/locks/parameters pending.

## 14. Phase 3A alignment
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
Four new shared-image process services plus private SeaweedFS and local Anvil (11 local / 10 Sepolia proposed application services, excluding operator tooling). Manager three execution loops remain independent. Admission consumes durable intent even if browser offline; no reused JWT. Sepolia primary and independent finalized verification, separate authoritative finalized cursor and pending observer, durable signer lanes and signed-before-broadcast. Candidate calibration 30/60min chain/DB deadlines and 30/45s drain/grace; no final defaults. Process-specific readiness and no chain/storage startup dependency for Manager; scoped grants and exact capacity/recovery proof pending. Existing five-service CD design #97 needs reviewed extension; no publication/deployment activation.

## 15. Phase 3B alignment
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
Complete original 18 business tables and 18 proposed additions (36 candidate, DDL pending); separate chain action/nonce/escrow/obligation persistence from execution outbox and expiring history. Exact integer price, atomic cutover and Listing-before-Job preserved for dispute/settlement/cleanup. Scoped runtime identities, no broad oracle SELECT; global lock graph proof required. Private SeaweedFS staged immutable finalize, explicit durable-to-temp snapshot/pin and atomic quota/global guard, external delete saga; preserve OPEN evidence and terminal release. D15 pending obligation/minimal anti-replay tombstone and completed detail 23d candidate; encrypted off-host coordinated backup and mandatory post-restore financial quarantine/reconciliation (missing row not proof). No approval of retention exception or numeric release values.

## 16. Phase 3C alignment
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
Four non-upgradeable core contracts, FXTC and bounded claim calibration, immutable configured token/registry and EIP712 providerRef/version/deploymentId at fund/bind; finalized DB recheck remains. SIWE/ERC191 direct EOA, no JWT change. Independent random anchorId and salted SHA256+Keccak commitment of exact accepted V1 evidence, not public escrow linkage; independent settlement, effective classification and explicit trusted scoped signer. Separate governance prefers reviewed 2-of-3; pause new fund/bind while preserving safe exits, compromised role revoke/quarantine. Reuse compatible token across versioned redeploy; no automatic cap reset or arbitrary withdrawal. Final ABI, calibration, D15 privacy, dependency/toolchain and governance proofs pending.

## 17. Phase 3D alignment
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
Listings remain ACTIVE/PAUSED; unpriced/unregistered can exist but not admit new funded Jobs. Positive FXTC/GPU-second exact base units and checked cap; separate commercial and price versions, strict pre-admission invalidation, no allocation/release bump. Registry/EOA finalized readiness is finance gate only; Phase2 Ed25519 allocation guard remains, chain outage not execution gate. Quote no GPU reserve, enqueue_seq at atomic DB admission, strict per-Listing FIFO, one Listing/TX and bounded rotating 2s scan (numeric work budget pending). V2 Listing/quote/readiness shared domain UoW, v1 compatible reads/fenced incompatible writes, optimistic PATCH. Role-scoped Provider and lifetime DB reputation, public sanitized simulated aggregates and polling calibration. No release defaults or schema/table addition approved.

## 18. Phase 3E alignment
TV1 accepted Phase 3D v0.2 and selected P3E-D01..12 option A on 2026-12-01 at PR #95 @ `27d0d218ac30fc056efaa179cd087b2d7fb17c53`. See [Phase 3E v0.2](PHASE3E_JOBS_WORKER.md). This approves Client workflow, execution reuse, durable decisions, storage/report/proof/dispute and API/task directions including calibration candidates, not final DTO/DDL/SQL/encoding/retention/access policy, implementation evidence, stakeholder or independent human approval, cross-owner ACK, code, runtime activation or merge.
Reuse accepted Phase2 execution; durable pending/admitted/no-Job decisions and serialized abandon, late fund safe exits, QUEUED-only cancel. One optional immutable TEMP_JOB attachment pinned before usable quote; no file execution/demo-v1 or V1 changes. Accepted evidence terminal+release+anchor obligation atomic; bounded post-terminal synthetic JSON report via durable work with independent digest, quota/storage errors do not alter Job or hold GPU. Explicit allowed input/report export only, no protected evidence auto-copy; exact allowlist/retention review. Independent anchor/settlement and owner-authorized retained proof, unique trusted 7d scoped automatic dispute and OPEN hold. Stage-based Client UI, v2 shared UoW, 2s/5s polling candidates. No new table, service or release defaults approved.

## 19. UI Design alignment
TV1 accepted Phase 3E v0.2 and selected UI-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. See [UI Design v0.2](PHASE3_UI_DESIGN.md). This approves visual, UX, frontend architecture and ownership directions, not revised-text acceptance, actual asset/font/dependency licenses, visual reference capture, accessibility conformance, exact API/DTO, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
Public and role application Foxism Obsidian Orange/Fox Core, English UI, original assets and reference gate; route SPA, existing volatile JWT/backend authorization, shared design/typed APIs/web3. TV1 shared foundation/landing/Explorer/Admin read-only, TV4 marketplace/provider/network, TV5 Client/intent/job/storage/dispute/history, TV3 wallet/security and TV2 data. Independent authoritative status, no fake metrics/progress or real GPU/monetary claim, sanitized public aggregate/directory and role-scoped history/proof. Responsive 1440/768/390, 320 reflow and WCAG2.2 AA target, U01-A..J; 27 route candidates/86 task plan unchanged. Actual reference/asset/dependency/capture/accessibility evidence pending.

## 20. Task Assignment alignment
TV1 accepted UI Design v0.2 and selected TA-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`. See [Task Assignment v0.3](PHASE3_TASK_ASSIGNMENT.md). This approves task/dependency/reviewer-routing/governance directions only, not revised-text acceptance, final specialist contracts, actual stakeholder/human approval, ACK, evidence, merge or code/runtime permission.
30 packages/86 candidate tasks, canonical graph225 edges/17 layers/five waves; retain single-owner boundaries, no duplicate schema/wallet/signer/quote/transaction engines. TV2 one migration lane, TV1 integration/CI/RC, independent human reviews and actual cross-owner ACK. Contract vs accepted implementation vs runtime prerequisites distinct. G4 separately authorized composition verification before domain E2E, safe activation separately approved, no public exposure before release/deploy gates. Accepted Phase2 execution closure before funded runtime, isolated authorized slices only. No new scope or gate grant.

## Acceptance Criteria alignment
TV1 accepted Task Assignment v0.3 and selected AC-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`, with additional direction permitting task grouping to optimize time. See [Acceptance Criteria v0.2](PHASE3_ACCEPTANCE_CRITERIA.md). This records TV1 direction and exact previous-text acceptance, not acceptance of revised text, actual test results, specialist/independent/stakeholder approval, ACK, code, runtime, merge or deployment permission.
24 system acceptance groups/30 specialist groups, 67 requirement IDs, 86 logical task IDs/300 task-to-group links, original 225-edge/17-layer graph unchanged. Default one task/branch/PR or separately approved coherent grouping under AC-ADD-01; preserve all member IDs, external dependency order, highest risk/review, tests, owner/ACK, gate/rollback boundaries. 80 delivery PR is a selected planning reference only; no concrete group authorized and actual delivery count not frozen. Structural checks only; all new tests NOT_RUN.
Retain mandatory real role/chain/storage, deterministic race/crypto and recovery proof, independent anchor/settlement and D15, full Foxism UI. ADR007 regression and separate canonical funded benchmark 6+6 planned runs, no old-writer bypass or 202 success. G-RC1..8/G5 HOLD; no changed architecture IDs or normative scope.

## Release Readiness alignment
TV1 explicitly accepted Acceptance Criteria v0.2 and AC-ADD-01 controlled task grouping and selected RR-D01..12 option A, with no additional requirements, on 2026-12-02 (Asia/Bangkok) at PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`. This records approval of the pinned File14 text and grouping policy, and release-design directions only. Historical record at d55db49d: the revised File15 text and final package had not yet been accepted; see the current FPC ledger in File15.
[Release Readiness v0.2](PHASE3_RELEASE_READINESS.md) defines G-RC1..8/G5 exact accepted RC and G6 target-specific authorization. Phase3 feature-complete and release-ready; Phase4 deploy-only. Preserve 30 FR/37 NFR, 24 system acceptance groups/30 specialist groups, 86 logical task IDs/300 task-to-group links, 30 packages, 225-edge/17-layer DAG, 12 interfaces and 18 architecture decisions. AC-ADD-01 policy accepted; 80-PR scenario selected for planning only, no concrete group authorized. All new tests NOT_RUN. PUB/G3/G4/G5/G6, registry publication, deployment and MERGE HOLD.
Single-host 11 local/10 Sepolia, 3 app images and 6 shared-backend processes; 8vCPU/16GiB reference SUT, 8vCPU/32GiB pilot calibration, actual target measured. Four non-upgradeable contracts, exact RC and deployment manifests, private SeaweedFS, coordinated encrypted offhost restore, safe exits and compatible digest rollback. Registry/deploy activation independent, automatic deploy only accepted RC and approved target. No architecture or normative source change.

## Current package review status
TV1 explicitly accepted Release Readiness v0.2 at PR #95 @ `90bfee86459ffe28bec76dad821c59800074e448` and selected FPC-D01..06 Option A on 2026-12-02 (Asia/Bangkok), without additional requirements. This authorizes proposal-only remediation and an 80-delivery-PR planning reference, not acceptance of the resulting exact diff, stakeholder acceptance, independent review, actual source/consumer ACK, code, runtime, registry/deployment activation or merge. All 15 original pinned document reviews are recorded; subsequent alignment diff remains subject to TV1 re-review. Current package: DESIGN_REVIEW_ONLY / CODE_HOLD / DO_NOT_MERGE.
Canonical current ledger: [File15](PHASE3_RELEASE_READINESS.md).
