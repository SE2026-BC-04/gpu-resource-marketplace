# Phase 3 — Functional-complete MVP (Foxism)
Version: v0.1 / 2026-12-03
Status: DESIGN_PROPOSAL / CODE_HOLD / DO_NOT_MERGE / NO_RUNTIME_AUTHORIZATION
Owner: TV1. Separate proposal; extended reference PR #95 remains unchanged at 752aa307357312ae92324584cfef30d7e3f7c9e0. Reference is not a merged or normative implementation baseline.
Base of this branch: 57429ac006a1221157791fdca5408677dde9d357. Reconcile actual accepted Phase 2 and main before publication.

## 1. Product and scope
Deliver a stable, deployable, functional-complete simulated GPU marketplace, not a commercial GPU cloud. Phase 4 deploys an exact accepted RC only. Keep FastAPI/Pydantic2/SQLAlchemy2/PostgreSQL16, React/TypeScript/Vite, EVM/Solidity/OpenZeppelin/Foundry, Anvil and Sepolia, private SeaweedFS S3, existing Manager/Simulator and Phase 1/2 modules. No real GPUs, real-value payment, mainnet, arbitrary user workload, public signup expansion, new generic frameworks or service proliferation. Reuse accepted implementations before writing replacements. Do not expand existing schema or process topology without a requirement and reviewed justification.

Full product: JWT/RBAC, EOA wallet link/rebind, FXTC faucet, Provider Registry, catalog/listing/price/version/readiness, quote/fund/bind/admit, FIFO scheduler, deterministic Simulator, signed V1 receipt, independent ResultAnchor, cancellation/refund, dispute/correction/settlement, private temporary and durable storage, Client/Provider/Admin UI, public network/explorer and history, deployment/rollback. Four core contracts: ComputeToken, GPURegistry, JobEscrow, ResultAnchor. All financial and proof operations are real on Anvil and rehearsed on approved Sepolia; mocks only for isolated tests, never acceptance or UI claims.

## 2. Architecture and non-negotiable behavior
- Hybrid: PostgreSQL is authority for execution/capacity/reputation and effective dispute outcome; chain is authority for finalized escrow/registry/transfers/anchor; private storage for artifacts. Manager centralized. Reuse existing processes, with approved isolated Gateway, Admission, Adjudicator, Maintenance boundaries and bounded budgets; no RPC or object I/O under DB locks.
- JWT HS256 (existing approved 900s policy), role and object ownership; Admin read-only. EOA challenge one use, correct domain/chain/account/expiry, atomic consume/version. Distinct wallet, Ed25519, relayer, faucet and adjudicator capabilities. No secrets/PII/raw receipts/internal IDs on chain; D15 minimal durable obligation/retention decision still required.
- FXTC ERC20, 18 decimals, cap 1,000,000; faucet 100 FXTC/claim, 24h cooldown, bounded claim and replay protection; confirm exact release parameters against approved design; separate test gas. Four non-upgradeable contracts, versioned redeploy/drain, no arbitrary withdrawal. Role guards, safe pause/exits and conservation.
- Server integer price (GPU count x duration x base-unit price), versioned immutable EIP712 quote with payer/payee snapshot, expiry and opaque intent ID. Quote/fund is not queue admission or capacity reservation. Canonical finalized BOUND and locked recheck of listing/version/wallet/provider/attachment/deadline before exactly one QUEUED Job/reference. Distinguish chain expiry and DB admission deadline; late deposit/abort durable refund; legacy Jobs preserved, no retrocharge/new unfunded bypass.
- PostgreSQL lock order and real-role constraints from reference, one migration lane; unknown COMMIT/retry fail closed; no double admission, allocation, release, terminal or transfer. Strict per-listing FIFO; PAUSED blocks new submit/allocation, running completes; QUEUED-only cancel, repeat 409, race one winner.
- Preserve exact Signed Result V1 RFC8785/Ed25519 wire/context, V-OUT and locked recheck; verifier infrastructure/stale/ambiguous evidence is not durable rejection. Deterministic Simulator and bounded SYSTEM_FAULT fallback without incorrect worker penalty. Terminal and obligations atomic; independent anchor and settlement retry, no coupling to GPU release.
- Dispute unique/owner/eligible accepted receipt, trusted DB time half-open 7d; at cutoff reject; narrow protected-reference compare; original receipt immutable, correction exactly once; OPEN blocks settlement and retention. Effective SUCCESS full payout, otherwise eligible full refund (including durable no-Job abort/cancel rules); no early/double transfer. No forced dispute. Retain details 23d, OPEN hold, warning <=1h, critical detected+24h, healthy retry 15min, expired cleanup <=1h after resolution, lifetime reputation never decremented by purge.
- Durable relayer: stable action ID, nonce lane, signed bytes persisted before send, unknown outcome reconciliation, lease fencing and safe replacement. Indexer: pending/finalized separated, contiguous atomic events/projection/checkpoint, generation fence, shallow/deep reorg quarantine; no unsafe automatic recovery or rollback of terminal execution. Real recovery/restore proof remains mandatory.
- Private TEMP_JOB and DURABLE_USER on one approved SeaweedFS backend; pinned compatibility gate, owner ACL, quotas, immutable copy/pin and digest, orphan/delete/hold/restart/restore. Optional opaque input only; preserve demo-v1 wire. Simple synthetic report with distinct digest; no claim of evidence authenticity beyond actual binding.
- Foxism dark-first English responsive SPA: wallet/faucet, marketplace, client jobs/storage/dispute/history, provider listings/dashboard, read-only Admin, public landing/network/explorer. Reuse components/CSS tokens; basic tables and status cards; external explorer links allowed with canonical DB projection. No fake metrics/progress; pending/stale/reorg/offline/error visible. Approved reference/asset license/accessibility gates remain.

## 3. Scope discipline and explicit deltas
KEEP: all original 30 FR, 37 NFR, 12 IF, 24 system and 30 specialist acceptance groups, 18 architecture decisions by reference unless explicit reviewed scope change. Historical 86 IDs/300 task-acceptance links remain traceability, not PR count. No requirement removal approved here.
SIMPLIFY: recovery uses bounded retry, quarantine, documented operator reconciliation instead of generic autonomous repair; replacement only as required by nonce contract; governance minimal approved roles/pause/version/drain; shared CSS primitives, basic dashboards/network aggregates and external explorer links; synthetic report simple JSON; essential structured logs/health/metrics; scripts for encrypted backup/restore and deployment; reuse DEVOPS-05/GitHub Actions, no custom orchestration framework; consolidate evidence. These are implementation constraints, not permission to remove approved behavior. If reference mandates a stronger behavior, retain it or obtain explicit scope change before coding.
DEFER/REMOVE only optional embellishments not tied to a requirement: elaborate animation, extra chart styles, standalone explorer crawler, general-purpose report engine, generalized migration/recovery framework, extra monitoring UI, redundant evidence PR. These examples may already be excluded by reference; do not count them as removed tasks or savings. No mandatory FR/NFR/acceptance deferred. Benchmark repetitions or rollback/reorg/recovery obligations cannot be reduced without separate decision and proof. Phase 4 never receives unfinished mandatory functionality.

## 4. Lean ownership and delivery plan
15 work packages (three per owner). Each row is a candidate cohesive delivery; old IDs abbreviated P3A-01A = A01A. V = independent verification/evidence/design gate, not automatically a code PR. I = implementation delivery candidate. Keep each historical acceptance mapping and highest review class. If a grouped delivery delays an early handoff, split only at real independent boundary. No stacked branches or unsafe partial writers. Migration lane TV2. Exact G3 authorization per delivery required.

| WP | Delivery | Owner | Type | Legacy IDs | Output |
|---|---|---|---|---|---|
| A1 Foundation | A-BASE | TV1 | V | A01A | shared Phase2 ledger |
| A1 Foundation | A-RPC | TV1 | I | A02A A02B A02C | config/RPC/local profile |
| A1 Foundation | A-SUP | TV1 | I | A05A | isolated supervisor |
| A2 Gateway | A-RELAY | TV1 | I | A03A A03B | durable relayer/reconcile |
| A2 Gateway | A-IDX | TV1 | I | A04A A04B | finalized indexer/reorg |
| A2 Gateway | A-RUN | TV1 | I | A05B A05C | admission/maintenance loops |
| A2 Gateway | A-COMP | TV1 | I | A05D | composition, separate G4 |
| A3 UI/Release | A-UI | TV1 | I | A06A A06B A06C | shared shell/admin/explorer (early shell handoff) |
| A3 UI/Release | A-OPS | TV1 | I | A07A A07B | logs/health/CI |
| A3 UI/Release | A-ACC | TV1 | V | A07C A07D | full acceptance and RC (separate sign-off) |
| B1 Persistence | B-BASE | TV2 | V | B01A | domain evidence |
| B1 Persistence | B-DIS-SCHEMA | TV2 | I | B01B B01C | dispute schema/grants |
| B1 Persistence | B-FIN-SCHEMA | TV2 | I | B04A B04B B04D | financial schema/nonce/projection |
| B2 Transactions | B-DIS | TV2 | I | B02A B02B B03A | filing/resolution/reputation |
| B2 Transactions | B-ADMIT | TV2 | I | B04C | admission transaction |
| B2 Transactions | B-SETTLE | TV2 | I | B04E | settlement/anchor obligations |
| B3 Storage/Retention | B-S3 | TV2 | V | B05A | real pinned compatibility |
| B3 Storage/Retention | B-STORE | TV2 | I | B05B B05C | quota/manifests/lifecycle |
| B3 Storage/Retention | B-CLEAN | TV2 | I | B03B B06A | retention/restore |
| B3 Storage/Retention | B-ACC | TV2 | V | B06B | real-role/race proof |
| C1 Chain Foundation | C-ABI | TV3 | V | C01A | ABI/threat/roles freeze |
| C1 Chain Foundation | C-TOKEN | TV3 | I | C01B C02A C03B | Foundry/token/registry |
| C1 Chain Foundation | C-WALLET | TV3 | I | C03A C02B | wallet/faucet (early wallet handoff) |
| C2 Escrow/Evidence | C-ESCROW | TV3 | I | C02C C02D C04B C04C | complete escrow and safe exits |
| C2 Escrow/Evidence | C-ANCHOR | TV3 | I | C03C C03D | commitment/anchor |
| C2 Escrow/Evidence | C-COMPARE | TV3 | I | C04A | scoped oracle comparison |
| C3 Security | C-PREFLIGHT | TV3 | V | C05A C05B | golden vectors/invariants pre-composition |
| C3 Security | C-ACC | TV3 | V | C05C | integrated security |
| D1 Scheduler/Pricing | D-BASE | TV4 | V | D01A D01B | P2 closure/regression |
| D1 Scheduler/Pricing | D-PRICE | TV4 | I | D03A | exact price policy early handoff |
| D2 Marketplace | D-LIST | TV4 | I | D02A D02B D05A | catalog/listing/reputation |
| D2 Marketplace | D-QUOTE | TV4 | I | D04A D03B D03C | readiness/quote (coordinate versioned listing) |
| D3 Provider/UI | D-UI | TV4 | I | D02C D04B D04C D05B | marketplace/provider/network routes |
| D3 Provider/UI | D-ACC | TV4 | V | D06A D06B D06C | browser/race/perf handoff |
| E1 Execution | E-BASE | TV5 | V | E01A E01B | P2 closure/regression |
| E1 Execution | E-ATTACH | TV5 | I | E04A E04B | storage port/attachment |
| E2 Jobs | E-INTENT | TV5 | I | E02A E02B E02C | funded intent/admission |
| E2 Jobs | E-JOB | TV5 | I | E03A E03B E04C | cancel/evidence/report |
| E2 Jobs | E-DIS | TV5 | I | E05A E05B | dispute API/projection |
| E3 Client | E-UI | TV5 | I | E02D E03C E04D E05C E06A | client routes/history |
| E3 Client | E-ACC | TV5 | V | E06B | integrated client acceptance |

Important: grouping is a planning portfolio, not a contracted landing DAG. D-LIST contains D02A which depends on D04A in D-QUOTE, while D-QUOTE contains D03C which depends on D02B in D-LIST. This is a known grouping cycle if treated as one PR each. Resolve by landing D02B separately or grouping D-LIST/D-QUOTE; prefer early D02B, then D-QUOTE, then catalog/reputation. A-UI early shell may need separate landing from Admin; C-WALLET may need wallet before faucet; A-RUN admission/maintenance may need separate landings. Do not claim 20–25 PR or 7–10 layers verified. Recompute actual landing DAG after these splits and typed edge review. All 86 checklist items remain mandatory until explicit change decision. Target 20–30 code PRs is aspirational; verification changes needing code use appropriate PR.

## 5. Parallel delivery and three milestones
M0 (before code): publish selected proposal through policy, relevant Phase2 closure, stakeholder/normative sync, G1/G2, exact contracts/ACK and G3. Freeze ABI/role/manifest, DDL/locks/grants, pricing/version/quote, projection/action/nonce, receipt/anchor/dispute, storage, UI routes. No blanket authorization.
M1 foundations: TV1 RPC/supervisor/UI shell; TV2 migration and actual S3 compatibility; TV3 ABI/token/registry/wallet; TV4 price/listing; TV5 accepted execution regression/attachment/intent preparation. Work on accepted contracts in isolation; one primary implementation PR per owner. Prioritize source handoffs.
M2 core: TV1 relay/indexer/runtime; TV2 funded admission/settlement; TV3 escrow/anchor/compare; TV4 readiness/quote/catalog; TV5 intent/jobs/evidence/dispute. Integration target wallet -> price/quote -> fund/bind -> canonical admission -> FIFO Job -> V1 result -> independent anchor and eligible settlement/refund -> dashboard. Only authorized isolated verification until full safe exits, P2 closure, security preflight, storage and G4; no shortcuts to seven-day dispute or actual finality.
M3 complete: all role routes, retention/recovery, dispute, restore, security and domain E2E, integrated acceptance/benchmark and exact RC. Phase4 deploy only under G6.
Dependency types HARD_IMPL, CONTRACT, MERGE, INTEGRATION, ACCEPTANCE, ADMIN. Starting code against frozen contract is a proposed governance change requiring G3 and approved dependency classification; all old external edges remain landing/integration obligations until reviewed. No mock as acceptance. Each edge must have named source/consumer and proof. Preserve exact old graph in reference; no claim of validated new DAG.

## 6. Review and CI
One cohesive functional delivery per PR, tests and remediation included. Separate evidence/checkpoint not automatically a PR. Agent-assisted review advisory; independent human requirements and active branch protection unchanged. Highest class across actual diff, L0/L1 >=1 and L2/L3 >=2 independent humans under reference policy; actual active ruleset must be confirmed. ACK affected source/consumer only on boundary impact, distinct from human approval. No self-approve/merge. TV1 approves scope/gates, owners decide internal implementation. Focused tests during coding; exact-head and compatible current-main CI before landing, integrated batch evidence optional only if required checks preserved; post-merge exact SHA/tree. Reuse existing CI, avoid dedicated CI-only branches unless genuinely needed. No automatic approval or merge.

## 7. Acceptance and release
Reference Acceptance Criteria (24 system groups R01–R14, B01–B07, S01–S02, U01; 30 specialist groups; 300 task-to-group links) is the acceptance floor. Reference Requirements Matrix preserves original 21 FR/33 NFR and P3-F01..09/P3-N01..04. IF01..12 retain exact normative behavior; no change to oracle. All tests NOT_RUN in this design.
- Actual PostgreSQL16 roles/locks/races and recovery; no broad oracle access, no duplicate effects.
- Foundry unit/fuzz/invariant/static/golden vectors, real Anvil flows and approved Sepolia rehearsal; no mainnet.
- Actual pinned S3 compatibility, tenant ACL, quota, immutable attachment and restore.
- Role E2E, UI responsive 1440/768/390, 320 reflow, accessibility and honest states per reference.
- Original ADR007 and separate funded 736-VU campaigns, read p95 <=2s, successful admission p95 <=3s, unexpected 5xx <1%, zero invariant violations, no 202 counted; retain approved run counts and separate chain latency. Recovery <=120s target where applicable.
- G4 verification vs activation separate; G5 G-RC1..8 all mandatory: scope, P2 closure, feature completeness, correctness, security, performance, operations, exact RC. Encrypted coordinated restore, migration/cutover/rollback rehearsal, exact image digests/ABI/schema/config, SBOM and runbook; independent owner sign-off. Phase4 G6 exact RC/target authorization only.

## 8. Decisions and outstanding review
MVP-D01: select separate lean design as candidate, retain #95 extended reference. MVP-D02: no mandatory blockchain or functional cuts; simplify only implementation/tooling. MVP-D03: 15 WP and candidate delivery portfolio, split cycles/checkpoints before authorization. MVP-D04: typed dependencies and delegated scope, subject to policy synchronization. MVP-D05: preserve acceptance and Phase4 deploy-only. All pending exact-revision TV1 review; user direction to draft does not grant code/merge. Need task mapping validation, actual graph and edge-by-edge review, workload estimates, exact DDL/ABI/ports, Phase2 baseline, actual active policy and source/consumer ACK. No code, PR merge, deployment or registry activation.

## 9. Extended reference
Pinned reference files: https://github.com/SE2026-BC-04/gpu-resource-marketplace/tree/752aa307357312ae92324584cfef30d7e3f7c9e0/docs/architecture/phases/phase3
Reference CR: https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/752aa307357312ae92324584cfef30d7e3f7c9e0/docs/development/change-requests/CR-P3-BLOCKCHAIN-01.md
Use Master Architecture, Decision Register, Requirements Matrix, Interface Contracts, A–E specialist docs, UI Design, Task Assignment, Acceptance Criteria, Release Readiness and README for exact conditions not repeated here. This concise proposal is not standalone normative replacement until specialist review and synchronization. PR #95 must not be merged merely to obtain its reference.
