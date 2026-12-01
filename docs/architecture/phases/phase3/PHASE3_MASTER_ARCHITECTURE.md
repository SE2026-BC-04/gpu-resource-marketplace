# Phase 3 Master Architecture — Hybrid Blockchain GPU Marketplace

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV1  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

## 1. Outcome and authority
Deliver a reproducible web-based GPU **simulation** marketplace with all original requirements complete, blockchain-backed test-credit transactions, role-specific product UI, storage and operational readiness. Phase 4 only deploys the exact candidate. No real GPU workload, payment, valuable token, public provider registration, distributed hardware attestation, multi-listing allocation, advanced scheduler, or decentralized consensus implementation. Do not claim a decentralized execution network: Manager and oracle remain trusted centralized services.
 
Sources at pinned baseline: [vision](../../../project-vision-and-scope.md), [FR](../../../functional-requirements.md), [NFR](../../../non-functional-requirements.md), [ADR-001..008](../../decisions/), [Phase 2](../phase2/), [database design](../../../design/database-design.md), [API](../../../design/api-contract.md), [change control](../../../development/change-control.md). Existing vision/FR/ADR-008 exclude blockchain; P2A-DEC-04 documents future Phase 4 EVM integration. CR-P3-BLOCKCHAIN-01 proposes superseding only that timing/scope, not Phase 2 execution behavior. No normative source edited yet.

## 2. Reference architecture
Inferix references reviewed 2026-12-01: [docs repository](https://github.com/inferixgpu/docs), [whitepaper](https://docs.inferix.io/inferix-whitepaper), [distributed visual computing](https://docs.inferix.io/inferix-whitepaper/decentralized-visual-computing), [rendering flow](https://docs.inferix.io/inferix-whitepaper/introduction/rendering-network-using-crowdsourced-gpu), [verifier](https://docs.inferix.io/verifier-node-guide/what-is-verifier-node/how-do-the-verifier-node-work), [current website](https://inferix.io/). Inferix separates coordination, execution and verification with storage and on/off-chain verification. Adapt the separation and transaction transparency, not its PoR/IFX economics, task splitting or physical GPU claims. Current homepage emphasizes infrastructure and links legacy dashboards; UI screenshot inspection is pending.

## 3. Logical architecture
```mermaid
flowchart TD
  U[Client / Worker / Admin] --> WEB[React app]
  WEB --> API[FastAPI JWT / RBAC]
  WEB --> W[User wallet]
  API --> DB[(PostgreSQL)]
  API --> OBJ[(Private object storage)]
  DB <--> M[Manager supervisor]
  M --> SCH[Scheduler / TX-ALLOCATE]
  M --> SIM[Worker Simulator]
  SIM --> API
  M --> V[Pure verifier + finalizer]
  M --> D[Dispute adjudicator / cleanup]
  V --> DB
  D --> DB
  DB <--> B[Chain gateway / relayer / indexer]
  B <--> CH[EVM escrow / test token / commitments]
  W --> CH
```
Backend modular monolith remains; existing API, Manager and Simulator process boundaries retained. New isolated logical adjudication and chain workers; process placement and credentials pending. RPC and object I/O outside DB locks/UoW. Three Phase 2 manager loops remain independently supervised; extra work cannot consume scheduler/finalizer budgets unchecked.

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

## 5. Core use cases
Worker creates/pauses listing; Client searches then prepares expiring quote, links wallet, locks test credits, receives confirmed funding, submits job atomically via reviewed admission saga. Manager retains FIFO, assigns, dispatches, verifies, finalizes and releases exactly once. Eligible receipt opens existing seven-day dispute window; protected adjudication changes effective reputation, not original receipt. Settlement waits for eligible dispute cutoff and any timely OPEN dispute to resolve. No escrow dependency holds GPU after terminal. Failed/cancelled admission has explicit refund workflow. User sees independent execution, storage, chain and dispute statuses. Admin remains read-only.

## 6. Non-negotiable invariants
One listing/job; FIFO per listing; never exceed capacity; pause blocks new submissions/allocations; only QUEUED cancel; terminal immutable; stable attempt and V1 bytes; V-OUT plus locked recheck; existing signer fence and proof gate; exactly-once release/effective reputation. JWT HS256/900s and role ownership unchanged. Phase 2 Manager has no oracle SELECT; separate L2 reviewed adjudicator access. Retention 23d with OPEN evidence hold; no on-chain personal data or full receipt; explicit immutable financial metadata exception needed. No live credentials or actual value.

## 7. Implementation approach
Keep Phase 1/2 stable until affected owners ACK; local deterministic EVM and object-store profiles; feature gating for rollout only, not permanent acceptance bypass; no direct branch stacking without documented base/dependency. Contract addresses/chain IDs/ABI versions pinned. No chain call in TX-SUBMIT/TX-ALLOCATE/TX-FINALIZE. Phase 3 release requires original and approved extension requirements, end-to-end chain execution, role UI, restore, security, reproducible load and release artifacts. All design choices and evidence pending.
