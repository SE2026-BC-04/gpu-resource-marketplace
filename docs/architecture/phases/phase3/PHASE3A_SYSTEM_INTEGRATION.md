# Foxism Phase 3A — Runtime Integration, Chain Gateway and Operations

**Version:** v0.2 / 2026-12-01  
**Package revision:** FPC-D01..06 A remediation (2026-12-02); resulting exact revision pending TV1 re-review. Historical approval labels apply only to pinned texts.
**Owner:** TV1 — system integration lead  
**Status:** DRAFT / TV1_P3A_V0.2_APPROVED / CODE_HOLD / DO_NOT_MERGE  
**Evidence:** design only; all new compatibility, runtime, fault, load and release tests NOT_RUN.  
**Accepted design baseline (unchanged):** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).  
**Reviewed proposal:** PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`, 2026-12-01. TV1 explicitly accepted Interface Contracts v0.2 and selected P3A-D01..08 all A; no additional requirements stated. TV1 accepted revised v0.2 at PR #95 @ 5f4ac462ac81731bfa98a7b6eacedd3317b21a75 on 2026-12-01; subsequent Phase3B alignment is not independent approval of changed text.

## 1. Scope, authority and selected directions
Integrate accepted Phase2 Manager and Simulator runtime, preserve supervisor/executor and existing three logical execution loops, add chain and maintenance capabilities without replacing core execution. TV1 owns orchestration/gateway/runtime adapters, shell/landing/read-only Admin and release coordination; TV2 owns SQL/UoW/migrations/grants/storage, TV3 ABI/cryptography/scoped adjudication, TV4 FIFO/listings/pricing/Provider policy, TV5 Jobs/Simulator/Client flows. See [Master](PHASE3_MASTER_ARCHITECTURE.md), [Requirements](PHASE3_REQUIREMENTS_MATRIX.md), [Decisions](PHASE3_DECISION_REGISTER.md), [Interfaces](PHASE3_INTERFACE_CONTRACTS.md), [README](README.md), [CR](../../../development/change-requests/CR-P3-BLOCKCHAIN-01.md), [Phase2A](../phase2/Phase_2A_v0.9.md) and [ADR-007](../../decisions/ADR-007-load-test-configuration.md). Accepted normative contracts remain binding until CR-D04 synchronization. TV1 decisions do not override L2/L3 rules or ACKs.

| ID | Selected A | Effect / outstanding detail |
|---|---|---|
| P3A-D01 | Four new backend processes: Gateway, Admission, Adjudicator, Maintenance; shared backend image | Separate capabilities, failure domains and bounded budgets; final grants/entrypoints pending |
| P3A-D02 | Anvil one RPC; Sepolia primary + independent finalized-block verification source, fail closed on disagreement | RPC trust and lag/freshness/quarantine; provider identity/config pending |
| P3A-D03 | Durable signer lane, one unresolved transaction per chain/signer; signed tx persisted before broadcast | Stable action, fenced nonce, reconcile unknown/replacement; fee/role policy pending |
| P3A-D04 | Finalized cursor separate from pending observer; atomic checkpoint and generation fencing | Pending UI cannot grant admission; index/reorg proof pending |
| P3A-D05 | Adopt Section 8 calibration profile | Candidate sizing only; measure, obtain ACKs and freeze release config |
| P3A-D06 | Chain fund/bind expiry 30 min, fixed DB admission deadline 60 min candidates | Separate clocks and late finality; validate durations/derivation with TV2/3/5 |
| P3A-D07 | Supervisor fail-fast on fatal; verifiable process-local heartbeat/readiness; 30s drain/45s Compose grace candidates | No false DB-only health; numeric/automatic restart policy pending |
| P3A-D08 | Retain 7 work packages and 19 proposed bounded task PRs; extend existing ci-cd.yml | No duplicate primary pipeline; assignments/activation/RC gates pending |

## 2. Phase 2 dependency closure (P3A-01)
Source inspection during File07 review: main@9461696aac110b567604345cdc657b44a4490ebe (tree c4c40b8dd7dca0dcfa4c8db57311f34b7f51d1a6), PR #96 retired foundation workflow. At update, main@8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5 (tree 5b6b2da9e5eadff54c8402c43293abf5e970e00c), PR #97 merged Compose CD design (docs only in that merge). These are observations, NOT a new accepted execution baseline, rebase or P2 closure. The design branch retains the original baseline above. At inspected runtime snapshot, Manager has supervisor/bounded_executor/scheduler/outbox/config/service and migration 0006_phase2b_schema.py; manager/__main__.py calls run_manager without complete group_runners; no integrated Manager acceptance inferred. Current five-service smoke/image checks and archived verified images are not execution E2E.

| Owner / dependency | Observed open PRs on 2026-12-01 | Closure evidence needed |
|---|---|---|
| TV1 Manager | #65, #86, #87, #91, #92 | accepted supervisor/executor ownership, scheduler/outbox/inbox wiring, callback/finalization and bounded lifecycle |
| TV2 DB | #66 (design contract), additional approved DB transactions still required | accepted B-IF-07A/discovery and schema/grants, TX-ALLOCATE/dispatch/inbox/finalization/commit-unknown proofs |
| TV3 verifier | #72 | accepted pure Ed25519 verifier/V-OUT, key/readiness and locked context handoff |
| TV4 scheduler | #64, #76 and other affected scheduler slices | strict FIFO and real PostgreSQL allocation/pause/race evidence |
| TV5 simulator | #59, #60, #73 | accepted dispatch/cache/callback and runtime composition including registration-handle and shutdown proof |

List is illustrative of observed blockers, not exhaustive or approval of other PRs. #60/#73 stacked bases must be reconciled to accepted main dependencies. Do not consume an open PR or CI-only branch as accepted runtime dependency. Before each task, pin source/merge SHA and tree, exact interface version, migration head, grants, independent approvals/ACKs and actual CI/real DB evidence. P3A-01A must capture full submit -> FIFO allocation -> signed callback -> verification -> terminal/release, timeout, cancel/allocate, duplicate, unknown commit, restart and resource isolation. Block runtime integration until accepted; independent RPC pure ports/local tooling or shell tasks may proceed only after their own approved contracts, G1/G2 and explicit slice gate. No automatic rebase, merge or authorization here.

## 3. Runtime and trust topology (D01)
Keep shared modular backend image/codebase, no new microservice HTTP hops, broker or Kubernetes. Five existing services frontend, api, manager, simulator, postgres. Four new backend process services (chain-gateway, admission-worker, adjudicator, maintenance-worker), private object-storage (SeaweedFS conditional D07), anvil only in local/CI profile: 11 proposed local application services, 10 in Sepolia profile excluding optional operator tooling/HTTPS ingress/one-shot migrations. Same tested backend digest for API, Manager and four process services. Migrations and contract deployments are controlled one-shot commands, not startup side effects. Existing deployment five-service design must be reviewed for Phase3 extension before release; do not silently alter current Compose or CD contract.

| Process | Required loops / capability | Explicit exclusions |
|---|---|---|
| manager | existing Scheduler, dispatch Outbox, Inbox/finalize; TV3 pure V1 verifier | no chain RPC dependency, no oracle SELECT |
| chain-gateway | Relayer, finalized Indexer, pending observer and reconciliation; separate signer-role capabilities, DB chain UoW | no arbitrary transfers, no broad Job/oracle reads, no TX-SUBMIT authority |
| admission-worker | durable authorized intent, canonical projected eligibility, TV2 funded TX-SUBMIT/admit/abort/reconcile | no private signer/relayer key, no oracle; never replay expired user JWT |
| adjudicator | bounded scoped eligible-dispute comparison and TV2 resolution UoW | no broad oracle table SELECT or arbitrary settlement signing |
| maintenance-worker | eligibility decision work, accepted-evidence anchor preparation, retention and storage cleanup as isolated logical loops | no oracle, no chain signer, no deletion of OPEN holds, no arbitrary access |
| api | JWT/RBAC, role-scoped reads and authorized commands | no bypass of admission/funding or direct private-key handling in browser |
| simulator | exact demo-v1, V1 sign/callback | no DB/chain/oracle credentials |

Maintenance operations use operation-specific least-privilege credentials/pools and scoped capabilities; co-location does not authorize a union of unrestricted DB grants. TV2/3 review grants and process-compromise trust assumptions; if capability separation cannot be proven, HOLD and revisit D01. Settlement decision is TV2/3 domain policy, TV1 only schedules; anchor prep uses accepted-evidence capability, never protected reference. TV2 owns all transaction units, TV5 intent policy, TV3 signer and ABI. Separate networks/egress: no public DB/Manager/Simulator/worker RPC, private object storage and controlled signed access/proxy, allowed chain RPC only for Gateway/appropriate user wallet; preserve existing local browser and DB network contracts and protect credentials per service.

```mermaid
flowchart TD
  UI[Foxism frontend and wallet] --> API[FastAPI]
  API --> DB[(PostgreSQL durable intent/domain/outbox)]
  DB --> AW[Admission Worker]
  AW --> DB
  DB --> M[Manager]
  M --> S[Simulator]
  S --> M
  M --> DB
  DB --> AD[Scoped Adjudicator]
  AD --> DB
  DB --> MW[Maintenance Worker]
  MW --> DB
  MW --> OS[Private SeaweedFS]
  DB --> G[Chain Gateway]
  G --> EVM[Anvil or Sepolia]
  EVM --> G
  G --> DB
```
Startup is dependency-local: validate each process config/schema/grants, recover durable work, start supervised loops, enable only that subsystem when ready. RPC/storage unavailable must NOT be a global prerequisite to Manager start or running-job recovery. New funded admission requires fresh authorized canonical Provider/escrow, listing/quote/versions, valid deadline and required attachment readiness; chain failure blocks affected financial operations only. DB unready fails closed. No auto-deployment/auto-migration on restart. Admission runs even if browser disconnects: original authenticated intent persisted, capability rechecks current account/role/ownership/binding, no stored/reused JWT as internal credential; one admit or durable abort with safe canonical refund.

## 4. Candidate source layout
Existing paths verified under backend/src/gpu_marketplace, frontend/src/ui, tools, compose.yaml and .github/workflows/ci-cd.yml. New paths are proposals; preserve accepted package names and service boundaries (Foxism product name is not repository/package rename).
```text
backend/src/gpu_marketplace/
  manager/                         # existing supervisor/executor/scheduler/outbox/config/service
  blockchain/                      # TV1 proposed
    ports.py config.py manifest.py rpc.py
    relayer.py nonce.py indexer.py finality.py reconciliation.py
    service.py __main__.py
  runtime/                         # TV1 proposed adapters
    admission.py adjudication.py maintenance.py lifecycle.py health.py
  observability/                   # TV1 proposed, shared metrics/logging
  domain/ repositories/            # TV2 SQL/UoW and models
  storage/ disputes/               # TV2/3/5 specialist modules, exact locations pending
  identity/ result_verification/   # TV3
  listings/ jobs/                  # TV4/TV5
backend/migrations/ backend/tests/
contracts/src/ contracts/test/ contracts/script/  # TV3 four contracts
frontend/src/ui/shell/ design-system/ landing/ admin/  # TV1 candidate paths
frontend/src/ui/listings/ frontend/src/ui/jobs/       # existing TV4/5
simulator/                         # TV5
configs/chains/ configs/release/   # manifests, nonsecret config only
tools/local_setup.ps1 tools/chain/ tools/release/
tests/performance/
compose.yaml compose.test.yaml .github/workflows/ci-cd.yml
```
Use versioned ports from IF03/04/05/12 and accepted DB capabilities; no SQL or Solidity business policy duplication in orchestration. New shared code reuse must not couple Manager's failure domain to Gateway.

## 5. Chain Gateway: relayer and durable signer lanes (D03)
1. Domain UoW persists immutable action identity and payload fingerprint, then commits. Claim in Outbox-only UoW after reserving bounded execution capacity, with lease/version and fencing. Do not take Listing/Job locks from claim/ACK.
2. Reserve durable lane/nonce for configured chain identity + signer address (including deployment/genesis identity in disposable local reset policy). One unresolved transaction per lane initially; different signer lanes parallel. Guard against other writers on same signer account, require exclusive ownership or HOLD. No external unmanaged transactions from service accounts.
3. Build validated ABI call and immutable action semantics, sign outside DB locks. Persist exact signed transaction bytes (protected/restricted storage), hash, nonce, chain/contract/version, action fingerprint and attempt before broadcast; if durable persist cannot be established, do not broadcast. Recover signed bytes after crash; never log them or keys.
4. Broadcast outside SQL lock. Mark submission observation with fenced CAS; timeouts/unknown results require lookup of same signed hash, nonce, replacement history and canonical contract effect. Unknown commit is not rollback. Restart reconciles before sending; rebroadcast exact bytes when appropriate. Replacement only after approved policy and same nonce/action semantics (fee fields may differ); never arbitrary payment or blind next nonce. A reverted consumed nonce is not business success; next attempt only after durable canonical reconciliation/role and retry eligibility. Bound pending nonce stalls and alert rather than dropping financial obligations. If an external signer/nonce conflict is detected, quarantine lane and reconcile.
5. Indexer confirms actual canonical business event/state, not merely mined receipt. Outbox ACK cannot turn an unfinalized action into finalized success. Same business action IDs across replacements, independent anchor/settlement IDs. Maintain old contract versions until drained/reconciled.

One unresolved transaction per signer favors safety over throughput; measure queue age, confirmation latency, signer bottleneck and actual 736-VU funded campaign. Multiple signers per role or pipelining require separately reviewed design/roles/nonce proof. No exactly-once transport claim. D15 minimal durable mappings, signed-tx retention/access and obligation horizons await TV2/3. Retry budgets bound each cycle, not erase unresolved obligations.

## 6. Canonical indexer and reorg (D02/D04)
Local Anvil uses one allowed RPC and explicit deterministic local confirmation/snapshot/revert policy; chain reset identity and manifests cannot silently reuse old financial records. Sepolia uses primary and independent verification RPC. Validate configured chain identity/ID, deployed manifest addresses/versions and bytecode, finalized block height/hash from both sources at same common finalized height; verify relevant receipt/log/block association and canonical state with reviewed cross-source policy (not compare two latest heads, and matching block hash alone is not proof that arbitrary decoded event data is correct). Verification unavailable, stale/inconsistent finality or disagreement blocks affected financial admissions/actions; no silent one-RPC fallback. Provider independence, trust assumption, exact receipt/log verification and source failover require specialist ACK. Never use pending observer as authority. This is trusted-RPC verification, not independently validating Ethereum consensus.

Bound RPC operations and block range; decode approved ABI and event identity (chain/contract/version/blockHash/txHash/logIndex); validate parent continuity and event contents. Finalized cursor persists contiguous events, projections and checkpoint atomically under expected generation; never skip blocks/logs when provider truncates or a block exceeds batch limits. Pending observer records non-authoritative observations separately with retraction/replacement. On shallow reorg discard/retract only reversible observations and rescan from common ancestor. Detected inconsistent finalized history/deep reorg advances affected generation/fences readiness, quarantines affected financial projections/actions/lanes, alerts and reconciles canonical obligations before resuming under reviewed operator policy. No rollback of committed Job terminal/once-only GPU release/reputation correction. Admission locks/rechecks projection generation, freshness and readiness against invalidation; DB locks cannot atomically lock external blockchain or exclude a not-yet-detected reorg.

Freshness candidate 30s since last successful canonical verification, distinct from finalized head lag and confirmation age. A fresh repeated old finalized head is not sufficient evidence of healthy finality; finality progress/lag thresholds and clock skew policy remain separate pending. Public Sepolia smoke separate from local benchmark.

## 7. Execution, deadline and failure handling
Chain fund/bind expiry candidate 30 minutes from reviewed chain time when quote issued, fixed DB admission deadline candidate 60 minutes from persisted intent creation. Exact time derivation/expiry equality, quote signing delay, validity skew and ranges reviewed with TV2/3/5. No extension on retry; chain time and DB time are distinct authorities. Timely bind finalized after chain expiry may admit only before DB deadline and all locked checks; stale wallet/Provider/listing/price/attachment or definitive refusal yields durable ABORTED_NO_JOB; ambiguous commit reconciled first. If stale signed quote funds after rebind/abort before chain expiry, continue discovery through canonical finality and refund safely. No blind bound timeout; guard expired unbound reclaim, admitted escrow never no-Job refund.

Preserve Phase2 Scheduler/dispatch/inbox loops and exact V1 + V-OUT; each complete synchronous SQLAlchemy UoW in one bounded executor context, no shared Session, no RPC/HTTP/object transfer under locks. Terminal commit includes accepted receipt and durable anchor obligation plus release/effects; independent settlement decision/outbox. Existing running execution not blocked on chain/storage/anchor or maintenance outage.
| Failure | Safe response |
|---|---|
| Chain unavailable/stale/disagreement | affected funding/admission and chain actions fail closed; pending intent recovery, existing jobs finalize/release |
| Storage unavailable | affected uploads/downloads or required attachment admission blocked; existing simulation completes, no fabricated artifact |
| Adjudicator unavailable | OPEN evidence hold and retry/alert; no settlement that requires resolution, execution continues |
| Maintenance unavailable | retain pending obligations and cleanup work; alerts, no hold violation, Manager unaffected |
| Manager unavailable | no new allocation/dispatch/finalize through Manager; independent safe reads/commands/obligation recovery, visible degraded |
| DB unavailable | no unauthenticated/fabricated mutations or financial send from stale work, liveness/static public only where safe |
| Fatal invalid config/grants/manifest | fail closed affected process, no claims; controlled stop |
| Deep reorg | affected finance quarantine, no execution reversal or duplicate transfer |

## 8. Technical parameters and calibration plan (D05/D06/D07)
### 8.1 Preserve accepted Phase2 parameters
Scheduler default configurable 2s; ADR-005 due scan 2s, execution outbox lease 30s, Simulator HTTP connect 2s / total 5s, persisted backoff 2/4/8/16/30s; missing receipt probe finish_due_at+10s, hard deadline finish_due_at+120s; NFR runnable work recovery target <=120s with DB intact. No chain-derived change to Job deadlines or existing 128-attempt ADR-007 load-fixture cap. Existing Manager numeric pool/drain policies still require Phase2 evidence/ACK.

### 8.2 Selected calibration profile, NOT release defaults
| Candidate | Value |
|---|---:|
| RPC connect timeout | 2s |
| RPC total operation deadline | 10s |
| concurrent RPC operations (aggregate Gateway instance) | 8 |
| local / Sepolia poll cadence | 2s / 6s |
| indexer starting block range | 128 blocks |
| chain outbox lease | 60s |
| lease renewal | 20s |
| unresolved tx per signer lane | 1 |
| last successful canonical verification freshness | 30s |
| retry backoff | 2/4/8/16/30s + bounded jitter |
| chain fund/bind expiry | 30 min candidate |
| fixed DB admission deadline | 60 min candidate from intent |
| new background drain | 30s candidate |
| Compose stop grace | 45s candidate |

Use monotonic bounded RPC total deadlines including retry handling, with per-source/call concurrency accounting; no unbounded SDK implicit retries. Lease renewal requires same owner/generation and DB-time policy, stops on lost fence; lease is not a network timeout or shutdown wait. Exact finality lag, event/log byte/count limit, claim batch, jitter bounds, replacement policy, retry/escalation/circuit-breaker, SQL lock/statement/connection timeouts, startup budget, heartbeat/stall and external restart policy pending. No new SLA for chain confirmation.

### 8.3 Executor and DB capacity
| New process | Active DB executor workers | Max pending | Initial DB connection budget |
|---|---:|---:|---:|
| chain-gateway | 4 | 8 | 4 |
| admission-worker | 2 | 4 | 2 |
| adjudicator | 2 | 2 | 2 |
| maintenance-worker | 2 | 4 | 2 |
| Total (one replica each) | 10 | 18 | 10 |

Candidate active+pending cap 28 across new DB units only; per-operation capability pools split within process total, no unbounded pool overflow; pending slots never authorize speculative over-claim. Separate RPC capacity (8 aggregate per Gateway instance) from DB workers; ensure reserved service capacity/fairness among relayer/indexer/reconciliation and maintenance subloops. API/Manager and DB pool budgets not included; TV2/4/5 must jointly size all engines, replicas, connection reserves, migration/monitoring and Postgres max_connections, CPU/memory/IO and actual resource contention. Apply no extra replica until total budget reviewed; do not equate 10 DB workers with 736 active VUs or throughput. Calibration values may change only through measured evidence and owner ACK before release; no production sizing promise.

### 8.4 Liveness, readiness, shutdown
Preserve Phase2 supervisor fail-fast for fatal required-group exit/stall; recoverable faults degraded/retry with bounded work, do not repeatedly restart loop in memory or mislabel an idle loop stalled. Track per-group heartbeat, last progress/work age and health from actual process, with testable redacted diagnostic channel if external probe needed (exact IPC/file/socket/endpoint mechanism pending, no existing Manager HTTP endpoint implied). A DB-only SELECT 1 is DB connectivity only, not Manager readiness. Liveness does not require chain/storage RPC; readiness per component and API capability, no global dependency lockout. Stale heartbeat cannot report healthy; distinguish idle, saturated, dependency unavailable and fatal. No unauthenticated diagnostic containing private data.
SIGINT/SIGTERM closes claims, drains bounded in-flight work, waits for synchronous UoW finish/rollback and Session close; cancelling coroutine does not stop thread. 30s/45s candidates for new processes, coordinate with SQL/RPC timeouts and separately review existing Manager numeric policy. On timeout report incomplete shutdown and recover via durable state/lease fencing after termination, not claim clean stop. Dispose engines only when safe; never assume unknown commit rolled back. Compose external restart policy/limits and health transport pending independent review, no auto-restart activation or runtime deployment authorization.

## 9. Seven work packages and 19 candidate task PRs (D08)
Each bounded task has objective, changed paths, test-first oracle and source/consumer evidence; split only by reviewed change if scope too large. One task / branch / PR from verified current main after accepted dependency and explicit coding gate; docs P3A-01A records evidence only. Do not implement financial effects in incomplete adapter slices. All below planned, no branches created.
| Package | Objective | Primary dependency / deliverable |
|---|---|---|
| P3A-01 | Phase2 accepted baseline | accepted SHA/tree, migration/grants, ACK and execution/recovery E2E |
| P3A-02 | Chain RPC/config/manifest/local tooling | TV3 ABI, D02/03/16, IF03 |
| P3A-03 | Durable Relayer and nonce lanes | TV2 IF05, TV3 role/ABI |
| P3A-04 | Finalized Indexer and reorg recovery | TV2 event/projection/checkpoint, IF03/04/11 |
| P3A-05 | Runtime composition | accepted P2 and P3 source/consumer contracts, IF04/06/07/08/09/12 |
| P3A-06 | Foxism design system, shell, landing, Admin | File12 UI, IF10 role read model |
| P3A-07 | Observability, CI/CD, load/recovery/RC | integrated features, gates and exact tested artifacts |

| Task | Proposed branch | Dependencies and bounded result |
|---|---|---|
| P3A-01A | docs/p3a-01-baseline-evidence | P2 accepted evidence ledger; no code; File13 hard predecessors: none; review L0 |
| P3A-02A | feat/p3a-02a-chain-config-manifest | approved TV3 ABI/config; validation, allowlist, manifests; File13 hard predecessors: C01A; review L2 |
| P3A-02B | feat/p3a-02b-rpc-adapter | 02A; typed bounded RPC and failure tests; File13 hard predecessors: A02A; review L2 |
| P3A-02C | feat/p3a-02c-anvil-local-profile | 02A + TV3 deployment contract; reproducible isolated local tooling; File13 hard predecessors: A02A, C01B; review L2 |
| P3A-03A | feat/p3a-03a-chain-outbox-relayer | 02B + accepted TV2 IF05/TV3 ABI; isolated claim/fencing orchestration, no live broadcast until 03B; File13 hard predecessors: A02B, B04D; review L2 |
| P3A-03B | feat/p3a-03b-nonce-reconciliation | 03A + accepted nonce persistence and signing capability; durable signed-before-broadcast, unknown/replacement proof; activation still HOLD; File13 hard predecessors: A03A; review L2 |
| P3A-04A | feat/p3a-04a-finalized-indexer | 02B + TV2/3 event/checkpoint; separate pending/finalized, atomic commit, no admission activation; File13 hard predecessors: A02B, B04B; review L2 |
| P3A-04B | feat/p3a-04b-reorg-recovery | 04A; generation invalidation, reorg and quarantine; File13 hard predecessors: A04A; review L2 |
| P3A-05A | feat/p3a-05a-runtime-supervision | 01A + IF12; reuse supervisor/executor and process-local health, isolated lifecycle tests; File13 hard predecessors: A01A; review L2 |
| P3A-05B | feat/p3a-05b-admission-runtime | 03B/04B + TV2/4/5 accepted funded policy + 05A runtime contract; durable offline admission/abort; File13 hard predecessors: A03B, A04B, A05A, E02C, D03C; review L3 |
| P3A-05C | feat/p3a-05c-adjudication-maintenance | 05A + TV2/3/5 accepted dispute/storage/settlement/anchor capabilities; isolated loops; File13 hard predecessors: A05A, B06A, C04A, C04B, E03B, E04C, E05B; review L3 |
| P3A-05D | feat/p3a-05d-runtime-composition | 01A, 02C, 03B, 04B, 05A/B/C + accepted P3 modules; exact composition, separately authorized activation/integration; File13 hard predecessors: A01A, A02C, A05B, A05C, A07A, A07B, C05A, C05B, D01B, E01B, E03A, C03A, C02B, C03D, C04C; review L3 |
| P3A-06A | feat/p3a-06a-foxism-design-system | File12 approval; shared primitives/tokens/accessible layouts; File13 hard predecessors: none; review L1 |
| P3A-06B | feat/p3a-06b-app-shell-landing | 06A; routes/role guards/landing; no fake metrics; File13 hard predecessors: A06A, A02A; review L2 |
| P3A-06C | feat/p3a-06c-admin-dashboard | 06A/B + IF10 accepted read API; read-only role/freshness; File13 hard predecessors: A06B, A07A, A04B, B06A; review L2 |
| P3A-07A | feat/p3a-07a-observability | reviewed runtime interfaces; redacted diagnostics and metrics; File13 hard predecessors: A05A, A04A; review L2 |
| P3A-07B | ci/p3a-07b-integrated-pipeline | accepted testable components, exact evidence; expand single primary workflow; File13 hard predecessors: A02C, A07A, B05A, C01B, A03B, A04B; review L2 |
| P3A-07C | test/p3a-07c-load-recovery | 05D, 06C, 07A/B + full integrated features; load/recovery/security/restore proof; File13 hard predecessors: A05D, A06C, A07B, B06B, C05C, D06C, E06B; review L1* |
| P3A-07D | chore/p3a-07d-release-candidate | 07C + all acceptance/gates; assemble immutable RC/evidence from already accepted scripts; File13 hard predecessors: A07C; review L2 |

Critical path: accepted P2 and accepted TV2 schema/capabilities + TV3 ABI -> gateway/indexer -> TV4/5 admission/marketplace flows -> runtime composition -> full load/recovery/RC. Chain foundation and UI shell may run parallel only with their own accepted contracts and coding gate. 03A isolated adapter cannot broadcast; 04A cannot enable admission absent 04B and integration gate. 05B/C use accepted 05A contract, 07A instrumentation/07B CI may be introduced incrementally as dependencies land; no circular requirement that a workflow or runtime must already be activated to test an isolated slice. Final task allocation reviewed in File13. All PRs current diff reviewed by eligible humans, L2/L3 >=2 where applicable, source+consumer ACK, no author self-approve/self-merge. No merge permission by this plan.

## 10. Cross-owner handoffs and evidence
| Source | TV1 dependency / TV1 output | IF |
|---|---|---|
| TV2 | UoW, unique intent/escrow/action, global lock matrix, generation/nonce/checkpoint, scoped roles, storage/retention; TV1 supplies bounded orchestration and recovery contract | 04/05/06/07/08/09/12 |
| TV3 | EIP-712, four ABI/manifest, wallet/registry, signer roles, commitment and oracle policy; TV1 supplies canonical event/relayer/finality interface | 01/03/05/06/07/08/11 |
| TV4 | valid price/listing/Provider versions, FIFO and readiness; TV1 supplies canonical projections and shared shell | 02/04/10/11 |
| TV5 | intent/admission, exact receipt and callback/Simulator, attachments, Client UI; TV1 supplies offline durable orchestration and status | 02/04/06/07/09/10/12 |

Actual affected source/consumer list per IF and TV2 global lock order need confirmation. Record review SHA, dependency SHA/tree, contract version, test/evidence links and required actions per interphase policy. All ACKs PENDING. No broad Manager oracle access or separate business-policy implementation in TV1 code.

## 11. UI, observability, CI/CD and release
Foxism shared React19/TypeScript/Vite design primitives, role guards, public landing/network, read-only Admin diagnostics (Manager/chain/storage/DB readiness, pending/lag/queue, sanitized aggregates), shared shell for TV4/5. UI details File12; no Inferix identity/asset reuse without rights, no fake live GPU data. IF10 projections independent, pending/stale/quarantine clearly labelled, actual timestamps. Admin cannot sign, pause chain, modify escrow or access raw oracle.

Redacted structured logs with correlation/action/intent IDs scoped to internal authorized diagnostics; no private keys, signed tx bytes, JWT, DSNs, raw protected evidence or PII. Metrics: loop heartbeat/progress, due queue age, executor/pool/DB contention, RPC latency/errors/saturation, finalized/pending lag, verification freshness, per-lane unresolved age, reorg depth, anchor/settlement backlog, holds/storage cleanup, admission latency and retry. Bounded cardinality (do not use user/job/wallet IDs as metric labels), alerts and thresholds reviewed.

Extend only existing .github/workflows/ci-cd.yml primary workflow, retain specialized test-concurrency.yml per current rules, do not restore retired foundation pipeline (#96). Respect #97 DEVOPS-05 design at main@8bb64a2: exact tested image archive/digests, main-only controlled publisher, no PR secrets/writes, separate publication and deployment activation, single host lock through deployment/migration/smoke/rollback/outcome, host-protected secrets, encrypted off-host backups and tested restore. Current five-service/three-app-image CD scope must be explicitly reviewed for Phase3 11/10-service topology, same backend digest for all backend processes, pinned external image/ABI/SeaweedFS manifests and compatibility. Do not assume #97 authorizes publication/deploy or that extended CD already works. No new workflow/Compose/config changes in this docs PR. Test release on disposable Anvil and approved Sepolia environment, never mainnet. Build once, verify/publish exact artifacts only under separate permission, no ungated deployment; Phase4 automatic deployment only for exact approved RC and target after separate G5/G6 and activation, including separately authorized promotion/retry. File15 resolves target host/domain, backup retention/RPO/RTO, rollback compatibility, governance, manifests and activation. 8vCPU/16GiB reference SUT is not a production minimum.

## 12. Acceptance and fault-injection matrix
All NOT_RUN; test IDs are candidate subcases of R/B/S/U and actual exact-HEAD CI/test fixtures/commands required. Preserve PERF-736-V1, 552 Client/147 Worker/37 Admin, 120s ramp/600s plateau, 5s think time, one outstanding HTTP action/VU, three runs each restored 1x/5x fixture, 8vCPU/16GiB/SSD SUT and separate 4vCPU/8GiB k6 generator. Maintain source workload mix/validity guard and 128 Simulator test cap. New versioned PERF-736-FUNDED-V1 on real local Anvil with canonical funding fixtures and separate actual funding/confirmation-to-QUEUED campaign; no simulated DB confirmation flag, no 202 counted as admitted, no unfunded release bypass, public Sepolia smoke not load proof. Read p95 <=2s, successful confirmed-funded Job admission p95 <=3s, unexpected 5xx <1%, zero invariant violations, original regression preserved. Record actual finality/signer queue, phase latency, pool/cpu/memory/IO saturation, failure/recovery; chain end-to-end target and funded profile still require ADR-007 normative review. One unresolved nonce lane may bottleneck; measure without silently relaxing benchmark or adding unsafe signers.
| Acceptance | Required pass evidence |
|---|---|
| P3A-ACC-01 | accepted P2 baseline, schema/grants, full execution, cancellation, deadlines, duplicate and restart; R02/R04/R05/R11 |
| P3A-ACC-02 | config/ABI/chain identity, wrong chain/version, bounded timeout, independent Sepolia RPC disagreement/unavailable/stalled finality, Anvil reset/reorg; B01/B02/B05/B07 |
| P3A-ACC-03 | crash before/after durable signature and broadcast, unknown commit, stale lease, nonce conflict/replacement, consumed revert, old-version obligations, no double action; B03/B05 |
| P3A-ACC-04 | contiguous atomic events/projection/checkpoint, duplicate/conflict/gap/batch limits, stale generation/admission race, reorg quarantine, pending not authority; B02/B05 |
| P3A-ACC-05 | browser offline, exact split deadlines/late finality/rebind refund, isolated real-role processes, no chain/storage/maintenance/adjudicator failure blocks terminal release; saturation, heartbeat/stall, SIGTERM/SIGKILL, DB timeout/unknown commit; R03/R11/R12/B02/B04/B06/S02 |
| P3A-ACC-06 | Foxism shell/landing/Admin, role guards and truthful independent freshness/read models; R09/U01 |
| P3A-ACC-07 | actual SeaweedFS compatibility, full E2E/Foundry/Compose/CI/PowerShell, 736-VU regression/funded profile, restart and restore, exact digest/ABI/manifest and safe RC rehearsal; R10/R13/R14/B03/B05/B07/S01/S02 |

## 13. Findings and review ledger
| Finding | v0.2 design response | Still required |
|---|---|---|
| A-P1-01 | P2 closure ledger and exact baseline/evidence gate | all required P2 dependencies accepted, actual E2E |
| A-P1-02 | four new process capabilities, 11 local/10 Sepolia services | actual grants/network/Compose compatibility |
| A-P1-03 | durable signer lane and signed-before-broadcast, reconcile/replacement | TV2/3 nonce schema, signing/fee/role tests |
| A-P1-04 | independent RPC trust, finalized/pending cursor and freshness/reorg | RPC provider/verification policy, lag and proof |
| A-P1-05 | selected calibration profile, per-process bounded pool and capacity | measured sizing/ACK and release values |
| A-P1-06 | offline admission worker and durable authorization | atomic TX-SUBMIT/abort, deadlines and race evidence |
| A-P1-07 | process-local heartbeat/readiness/fatal/drain policy | exact health channel/stall/SQL/restart budgets |
| A-P2-01 | candidate paths, 7 packages and 19 task PRs | specialist/task review and accepted dependency SHAs |
| A-P2-02 | cross-owner handoff/ACK matrix | actual source/consumer ACK |
| A-P2-03 | preserve ci-cd.yml and #96/#97 CD design, review expanded topology | reviewed CD delta, exact artifact/activation proof |
| A-P2-04 | seven acceptance groups and fault/load matrix | exact tests and actual evidence |

TV1 accepted Interface Contracts v0.2 at 319af509e; eight Phase3A directions selected at that HEAD. Phase3A v0.2 accepted by TV1 at 5f4ac462; revised Phase3B v0.2 pending. Candidate deadlines/budgets not production defaults; no rebase of #95 or normative source changes. CONFIRMED_IMPACT to Phase2 runtime/DB/verification/scheduler/Simulator and existing DevOps/CD design; all affected source/consumer ACKs and stakeholder/independent reviews PENDING. PUB, CODE_AUTHORIZED, RUNTIME_INTEGRATION, registry publication/deployment and MERGE HOLD. Next file: Phase3C Security & Blockchain.

## Phase 3B alignment
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
TV2 36-table candidate schema and proposed lock tiers preserving Worker-advisory/Listing-before-Job, exact SQL/DDL/grants pending; 04D durable chain action/nonce before live sending, 04C admission/cutover disabled until 04E/06A and integration gate. Preserve four process groups, scoped DB capabilities and pool totals. Gateway/Admission must reconcile restore with chain and durable evidence; missing restored row never proves no Job or permits refund. SeaweedFS copy/pin, global quota and guarded deletion; storage outage not Manager startup/release blocker. Independent port tests avoid circular runtime integration dependency. Backup 24h/7d and RPO24h/RTO4h candidates, not safe financial loss guarantee.

## Phase 3C alignment
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
TV1 consumes four versioned ABI manifests incl immutable token/registry/deploymentId; role-specific transaction signer lanes and separate quote signer, protected signed-before-broadcast, no unmanaged writers. Canonical verify actual mint/registry/fund/bind/settlement/anchor events, distinguish expired-unbound reclaim; independent Sepolia verification, deep-reorg/incident quarantine. Registry check fund/bind and current DB readiness admit; no assumption BOUND means Job. Old contract routes/roles/obligations retained during redeploy; same compatible token preserves cap. Separate governance prefer reviewed 2-of-3; no live action until complete exit/recovery and activation. Final role/ABI/health/nonce/rehearsal proof pending.

## Phase 3D alignment
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
TV1 consumes TV4 pure FIFO policy via TV2 one Listing short UoW, Worker advisory and actual enqueue_seq head, no GPU reserve before admission. 2s configurable nonoverlapping bounded rotating scan cursor, prove progress across blocked Listings, no numeric work/pool or extra table yet. Chain/registry/price readiness only financial admission, not Manager execution/release; retain Phase2 signer gates. Canonical generation/version recheck, stale vs definitive abort and late funding reconciliation. TV1 shell/IF10 reads and public aggregate no RPC per refresh; 5s/15s calibration measured separately from unchanged baseline VU mix. TV4 06C benchmark handoff and exact dependency closure pending.

## Phase 3E alignment
TV1 accepted Phase 3D v0.2 and selected P3E-D01..12 option A on 2026-12-01 at PR #95 @ `27d0d218ac30fc056efaa179cd087b2d7fb17c53`. See [Phase 3E v0.2](PHASE3E_JOBS_WORKER.md). This approves Client workflow, execution reuse, durable decisions, storage/report/proof/dispute and API/task directions including calibration candidates, not final DTO/DDL/SQL/encoding/retention/access policy, implementation evidence, stakeholder or independent human approval, cross-owner ACK, code, runtime activation or merge.
Admission Worker uses durable PENDING/ADMITTED/ABORTED_NO_JOB, owner abandon/admit and signature fence, offline continuation, fixed deadlines and late fund/unknown outcome reconcile; no new bind for known aborted intent, reconcile in-flight. Manager/Simulator accepted Phase2 closure incl #59/#60/#73 or successors and real Backend/DB, unchanged demo-v1/V1/D-16/ADR-005. Atomic accepted terminal/release/rep/anchor and durable bounded post-terminal report work; Maintenance/authorized scoped handler prepares report separate from proof and storage I/O, no storage/quota dependency in finalizer. Preserve four process topology, no extra process or table assumed. Independent anchor/dispute/settlement/read projections, 2s/5s calibration no RPC per poll; P3A-05D composition gate before P3E-06B E2E, no circular requirement on isolated ports. Actual resource/retry/role proof pending.

## UI Design alignment
TV1 accepted Phase 3E v0.2 and selected UI-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. See [UI Design v0.2](PHASE3_UI_DESIGN.md). This approves visual, UX, frontend architecture and ownership directions, not revised-text acceptance, actual asset/font/dependency licenses, visual reference capture, accessibility conformance, exact API/DTO, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
P3A-06A shared original Fox Core/Obsidian Orange English UI tokens/accessible primitives, 06B SPA/role shell/login/landing/docs and sanitized Explorer directory using TV3 manifests, 06C read-only Admin per-source diagnostics/health/holds. Retain existing in-memory JWT/backend scope, shared API/session/polling and TV3 wallet adapter, no dependency install until reviewed. Admin5s calibration; no per-refresh RPC, no fake READY or private telemetry. U01-A..J and actual visual/reference/role/keyboard/contrast evidence; 06A/B before shared layouts, 07B/C integration. No new task/role/process or normative change; exact API/dependency/sizing/ACK pending.

## Task Assignment alignment — canonical task ordering
TV1 accepted UI Design v0.2 and selected TA-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`. See [Task Assignment v0.3](PHASE3_TASK_ASSIGNMENT.md). This approves task/dependency/reviewer-routing/governance directions only, not revised-text acceptance, final specialist contracts, actual stakeholder/human approval, ACK, evidence, merge or code/runtime permission.
[File13 §5](PHASE3_TASK_ASSIGNMENT.md) is the selected 86-node/225-edge graph; task rows above record the same short-ID predecessors and provisional review class, while original contract and runtime conditions remain applicable. A/B/C/D/E map to P3A/P3B/P3C/P3D/P3E. No implicit reverse hard dependency from full integration; any discovered incompatible prerequisite requires recorded graph revision. TV1 A01A master baseline; B01A/D01A/E01A domain appendices. A05B consumes E02C and D03C after accepted A03B/A04B/A05A. A05C consumes B06A, C04A/B, E03B/04C/05B, A05A; A05D composition after accepted prerequisite list, A07B pipeline prepares testable slices before A05D, C05A/B isolated proof before A05D. B06B/C05C/D06/E06B after authorized composition; A07C integrates evidence then A07D candidate, G5 final sign-off. G4 verification/activation separate, no public activation or safe-exit bypass. TV1 UI/Explorer/read-only Admin ownership unchanged. Default one task/branch/PR (or approved coherent group under AC-ADD-01) from accepted main, one primary active implementation PR per owner; no code, branch or merge authorization. Specialist and actual evidence review pending.

## Acceptance Criteria alignment
TV1 accepted Task Assignment v0.3 and selected AC-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`, with additional direction permitting task grouping to optimize time. See [Acceptance Criteria v0.2](PHASE3_ACCEPTANCE_CRITERIA.md). This records TV1 direction and exact previous-text acceptance, not acceptance of revised text, actual test results, specialist/independent/stakeholder approval, ACK, code, runtime, merge or deployment permission.
24 system acceptance groups/30 specialist groups, 67 requirement IDs, 86 logical task IDs/300 task-to-group links, original 225-edge/17-layer graph unchanged. Default one task/branch/PR or separately approved coherent grouping under AC-ADD-01; preserve all member IDs, external dependency order, highest risk/review, tests, owner/ACK, gate/rollback boundaries. 80 delivery PR is a selected planning reference only; no concrete group authorized and actual delivery count not frozen. Structural checks only; all new tests NOT_RUN.
TV1 R10/R11/R13/R14 and B05: actual accepted P2 closure, bounded RPC/nonce/projection/reorg and isolation fault matrix, A05D authorized verification then domain E2E/A07C, unchanged ADR007 baseline and separate canonical funded 6+6 planned runs; actual fixture/action/timing and resource sizing pending; A07D candidate/G5 sign-off distinct.
See File14 canonical per-task acceptance crosswalk; no mandatory case removed by delivery grouping. Specialist test IDs/fixtures/ACK and evidence pending.

## Release Readiness alignment
TV1 explicitly accepted Acceptance Criteria v0.2 and AC-ADD-01 controlled task grouping and selected RR-D01..12 option A, with no additional requirements, on 2026-12-02 (Asia/Bangkok) at PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`. This records approval of the pinned File14 text and grouping policy, and release-design directions only. Historical record at d55db49d: the revised File15 text and final package had not yet been accepted; see the current FPC ledger in File15.
[Release Readiness v0.2](PHASE3_RELEASE_READINESS.md) defines G-RC1..8/G5 exact accepted RC and G6 target-specific authorization. Phase3 feature-complete and release-ready; Phase4 deploy-only. Preserve 30 FR/37 NFR, 24 system acceptance groups/30 specialist groups, 86 logical task IDs/300 task-to-group links, 30 packages, 225-edge/17-layer DAG, 12 interfaces and 18 architecture decisions. AC-ADD-01 policy accepted; 80-PR scenario selected for planning only, no concrete group authorized. All new tests NOT_RUN. PUB/G3/G4/G5/G6, registry publication, deployment and MERGE HOLD.
TV1 A07A/B/C/D: existing DEVOPS-05 approved policy preserved, review 5 ->11/10 service delta, three same-tested images, six backend processes; no duplicate publisher/controller and no new primary workflow. Main-only exact verified archive/digest publishing, separate activation and automatic deployment only exact approved RC/target after G5/G6, durable approval/controller/lock and stale-release checks. Existing source currently no registry/deploy step. 8vCPU/16GiB ADR007, 8vCPU/32GiB pilot calibration, final measured host/limits/health/alerts. A05D scoped verification, domain E2E/A07C and A07D candidate before G5.
Prior review/next-file statements in historical ledgers describe their original revisions; latest ledger governs current gates. Specialist contracts, review/ACK and actual evidence pending.

## FPC-P1-08/09/11 — release engineering
A07B implements/tests reviewed DEVOPS-05 extension including promotion/retry/controller/migration/smoke/rollback mechanisms before A07C. A07C rehearses these exact artifacts within authorized scope and runs integrated acceptance including PERF-736-V1 and PERF-736-FUNDED-V1 (6+6 runs planned; no public-testnet load or HTTP202 success). A07D packages candidate/manifest/evidence for G5; never first introduces untested executable scripts. Changed executable/artifact requires affected rerun and renewed approval. If G5/G6 occur after originating workflow ends, separately authorized promotion/retry reuses exact verified manifest/digests without rebuild or new main source commit. Exact trigger/privileges/negative tests pending A07B review. A05D authorized G4 verification enables domain E2E; separate G4 activation after applicable safety evidence, then A07C/A07D/G5. No implicit activation/deployment.

## Current package review status
TV1 explicitly accepted Release Readiness v0.2 at PR #95 @ `90bfee86459ffe28bec76dad821c59800074e448` and selected FPC-D01..06 Option A on 2026-12-02 (Asia/Bangkok), without additional requirements. This authorizes proposal-only remediation and an 80-delivery-PR planning reference, not acceptance of the resulting exact diff, stakeholder acceptance, independent review, actual source/consumer ACK, code, runtime, registry/deployment activation or merge. All 15 original pinned document reviews are recorded; subsequent alignment diff remains subject to TV1 re-review. Current package: DESIGN_REVIEW_ONLY / CODE_HOLD / DO_NOT_MERGE.
Canonical current ledger: [File15](PHASE3_RELEASE_READINESS.md).
