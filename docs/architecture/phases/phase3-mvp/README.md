# Phase 3 — Functional-complete MVP (Foxism)
Version: v0.2 / planning publication update 2026-12-08
Status: TV1_SELECTED_MVP_PLAN / SCOPED_IMPLEMENTATION_ONLY / NO_RUNTIME_AUTHORIZATION
Owner: TV1. Separate proposal; extended reference PR #95 remains unchanged at 752aa307357312ae92324584cfef30d7e3f7c9e0. Reference is not a merged or normative implementation baseline.
Publication baseline: `main@3dfc02c18e14ebcc5b1a2327ca5bb2f6ee0458e2` (tree `ed52c88f4ba3b77d7e4940f97162ad39f86c61fb`); original MVP planning snapshot `3fb6bcbde5f499303be0c9bdb7eec1cef23242c8` retained in branch history. TV1 selected this lean plan on 2026-12-08 and requested a documentation-only publication PR. This is a planning baseline, not blanket code authorization, normative interface freeze, completed Phase 2 baseline, acceptance, or deployment approval.

Current checkpoint: #163 shared UI/Client foundation has landed; #181 Marketplace shell work is in progress. #182 purge and #186 identity/namespace hardening have landed; Phase 2 domain fence (#184/#187 and remaining slices), final integration #111 and required acceptance evidence remain open. #142 remains a partial historical baseline ledger. Existing separately assigned independent work may continue under its own scope; do not infer approval of an entire delivery from a UI foundation or a planning document. TV2 prioritizes Phase 2 closeout; TV3/TV4/TV5 may work on independently authorized Phase 3 slices while supporting required Phase 2 reviews. No production activation, actual recovery/lift, durable GA-6 rejection, parameter approval or public deployment.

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

## 4. Lean delivery register
15 WPs, three per owner; 46 units (33 implementation candidates, 13 verification/design/release units). V is a real gate, not a mandatory standalone PR. Test implementation belongs in the functional PR when possible; evidence-only records do not require a PR unless active policy requires one. Never skip independent checkpoint. The source 86 tasks retain their exact acceptance and internal order. This plan does not itself authorize implementation of any group; previously granted scope-specific authorizations remain valid.

| WP | Delivery | Owner | Type | Legacy IDs | Output | Minimum class |
|---|---|---|---|---|---|---|
| A1 | A-BASE | TV1 | V | A01A | Phase2 ledger | L0 |
| A1 | A-RPC | TV1 | I | A02A A02B A02C | config/RPC/Anvil | L2 |
| A1 | A-SUP | TV1 | I | A05A | supervision | L2 |
| A2 | A-RELAY | TV1 | I | A03A A03B | relayer/nonce | L2 |
| A2 | A-IDX | TV1 | I | A04A A04B | indexer/reorg | L2 |
| A2 | A-RUN | TV1 | I | A05B A05C | admission/maintenance loops | L3 |
| A2 | A-COMP | TV1 | I | A05D | composition G4 | L3 |
| A3 | A-UI | TV1 | I | A06A A06B | shared shell/explorer | L2 |
| A3 | A-ADMIN | TV1 | I | A06C | read-only Admin | L2 |
| A3 | A-OPS | TV1 | I | A07A A07B | logs/health/CI | L2 |
| A3 | A-ACC | TV1 | V | A07C | system acceptance | L1* |
| A3 | A-RC | TV1 | V | A07D | RC assembly; G5 separate | L2 |
| B1 | B-BASE | TV2 | V | B01A | DB evidence | L0 |
| B1 | B-DIS-SCHEMA | TV2 | I | B01B B01C | migration/grants | L2 |
| B1 | B-FIN-SCHEMA | TV2 | I | B04A B04B B04D | financial persistence | L3 |
| B2 | B-DIS | TV2 | I | B02A B02B B03A | dispute/reputation | L2 |
| B2 | B-ADMIT | TV2 | I | B04C | funded admission | L3 |
| B2 | B-SETTLE | TV2 | I | B04E | settlement/anchor obligations | L3 |
| B3 | B-S3 | TV2 | V | B05A | actual S3 compatibility | L1* |
| B3 | B-STORE | TV2 | I | B05B B05C | quota/manifest/lifecycle | L3 |
| B3 | B-CLEAN | TV2 | I | B03B B06A | retention/restore | L2 |
| B3 | B-ACC | TV2 | V | B06B | DB role/races | L1* |
| C1 | C-ABI | TV3 | V | C01A | ABI/security freeze | L3 |
| C1 | C-TOKEN | TV3 | I | C01B C02A C03B | Foundry/token/registry | L3 |
| C1 | C-WALLET | TV3 | I | C03A | wallet/shared adapter | L2 |
| C1 | C-FAUCET | TV3 | I | C02B | bounded faucet | L3 |
| C2 | C-ESCROW | TV3 | I | C02C C02D C04B C04C | escrow/safe exits/governance | L3 |
| C2 | C-ANCHOR | TV3 | I | C03C C03D | commitment/anchor | L3 |
| C2 | C-COMPARE | TV3 | I | C04A | scoped oracle | L2 |
| C3 | C-PREFLIGHT | TV3 | V | C05A C05B | vectors/invariants | L1* |
| C3 | C-ACC | TV3 | V | C05C | integrated security | L1* |
| D1 | D-BASE | TV4 | V | D01A D01B | baseline/regression | L1 |
| D1 | D-PRICE | TV4 | I | D03A | exact price | L1 |
| D2 | D-LIST | TV4 | I | D02B | versioned listing | L2 |
| D2 | D-QUOTE | TV4 | I | D04A D03B D03C | readiness/quote | L2 |
| D2 | D-CATALOG | TV4 | I | D02A D05A | catalog/reputation | L1 |
| D3 | D-UI | TV4 | I | D02C D04B D04C D05B | marketplace/provider/network | L2 |
| D3 | D-ACC | TV4 | V | D06A D06B D06C | browser/race/perf | L1 + applicable independent evidence |
| E1 | E-BASE | TV5 | V | E01A E01B | baseline/regression | L1* |
| E1 | E-ATTACH | TV5 | I | E04A E04B | storage/attachment | L2 |
| E2 | E-INTENT | TV5 | I | E02A E02B E02C | funding/admission | L2 |
| E2 | E-JOB | TV5 | I | E03A E03B E04C | job/evidence/report | L2 |
| E2 | E-DIS | TV5 | I | E05A E05B | dispute/projection | L2 |
| E3 | E-UI | TV5 | I | E02D E03C E04D | funding/job/storage UI | L2 |
| E3 | E-HISTORY | TV5 | I | E05C E06A | dispute/dashboard/history | L1 |
| E3 | E-ACC | TV5 | V | E06B | Client acceptance | L1* |

Splits chosen for real early handoffs: shared shell before Admin; wallet before faucet; versioned Listing before quote and catalog; core client UI before history; system acceptance before RC. Preserve TV2 single migration lane and intermediate required migration/grant checks. A-RUN may be split into admission and maintenance if one blocks the other; C-ESCROW may split only at separately reviewable safe boundary with no live partial escrow. No automatic extra PR. Scope decisions: KEEP all mandatory behavior; REUSE P2 regression and existing JWT/Manager/Simulator/FIFO/V1/persistence/workflows where exact accepted evidence permits; SIMPLIFY UI, recovery tooling, reports, operations per section 3; MERGE checklist members above; REMOVE redundant standalone evidence PR only where policy permits; DEFER optional embellishments only. No mandatory task deleted.

## 5. Dependency and parallel execution
### 5.1 Verified conservative landing graph
Computed from pinned #95 task table, with all external edges preserved, internal edges contracted, deduplicated. Original 86 nodes / 225 edges / 92 cross-owner / 17 layers. Candidate 46 nodes / 147 edges / 77 cross-owner / 12 layers / zero cycles; all 86 IDs mapped once. Longest node-count path: C-ABI -> C-TOKEN -> A-RPC -> A-IDX -> D-QUOTE -> E-INTENT -> E-JOB -> A-RUN -> A-COMP -> B-ACC -> A-ACC -> A-RC. Not duration-weighted; workload, gates and migration/WIP serialization are not modeled.
| Delivery | Conservative landing predecessors | Conditional preparation-only edges (source -> this delivery) |
|---|---|---|
| A-BASE | none | none |
| A-RPC | C-ABI, C-TOKEN | C-TOKEN |
| A-SUP | A-BASE | none |
| A-RELAY | A-RPC, B-FIN-SCHEMA | B-FIN-SCHEMA |
| A-IDX | A-RPC, B-FIN-SCHEMA | B-FIN-SCHEMA |
| A-RUN | A-IDX, A-RELAY, A-SUP, B-CLEAN, C-COMPARE, C-ESCROW, D-QUOTE, E-DIS, E-INTENT, E-JOB | none |
| A-COMP | A-BASE, A-OPS, A-RPC, A-RUN, C-ANCHOR, C-ESCROW, C-FAUCET, C-PREFLIGHT, C-WALLET, D-BASE, E-BASE, E-JOB | none |
| A-UI | A-RPC | none |
| A-ADMIN | A-IDX, A-OPS, A-UI, B-CLEAN | A-IDX, A-OPS, A-UI, B-CLEAN |
| A-OPS | A-IDX, A-RELAY, A-RPC, A-SUP, B-S3, C-TOKEN | none |
| A-ACC | A-ADMIN, A-COMP, A-OPS, B-ACC, C-ACC, D-ACC, E-ACC | none |
| A-RC | A-ACC | none |
| B-BASE | none | none |
| B-DIS-SCHEMA | B-BASE | none |
| B-FIN-SCHEMA | B-BASE, C-ABI | none |
| B-DIS | B-DIS-SCHEMA, C-COMPARE | none |
| B-ADMIT | B-FIN-SCHEMA, B-STORE, D-PRICE | none |
| B-SETTLE | B-ADMIT, B-DIS, B-FIN-SCHEMA, C-ANCHOR | none |
| B-S3 | none | none |
| B-STORE | B-S3 | none |
| B-CLEAN | B-DIS, B-SETTLE, B-STORE | none |
| B-ACC | A-COMP, B-CLEAN, C-ESCROW, D-QUOTE, E-INTENT, E-JOB | none |
| C-ABI | none | none |
| C-TOKEN | C-ABI | none |
| C-WALLET | B-FIN-SCHEMA, C-ABI | B-FIN-SCHEMA |
| C-FAUCET | B-FIN-SCHEMA, C-TOKEN | B-FIN-SCHEMA |
| C-ESCROW | C-ANCHOR, C-FAUCET, C-TOKEN, D-PRICE | none |
| C-ANCHOR | C-ABI, C-TOKEN | none |
| C-COMPARE | B-DIS-SCHEMA, C-ABI | B-DIS-SCHEMA |
| C-PREFLIGHT | B-ADMIT, C-ANCHOR, C-ESCROW, C-FAUCET, C-WALLET, D-PRICE | none |
| C-ACC | A-COMP, B-SETTLE, C-PREFLIGHT, E-INTENT, E-JOB | none |
| D-BASE | none | none |
| D-PRICE | C-ABI | none |
| D-LIST | B-ADMIT, D-PRICE | none |
| D-QUOTE | A-IDX, B-ADMIT, B-FIN-SCHEMA, C-ESCROW, C-TOKEN, C-WALLET, D-LIST, D-PRICE | A-IDX, B-FIN-SCHEMA, C-ESCROW, C-TOKEN, C-WALLET |
| D-CATALOG | B-ADMIT, B-DIS, D-PRICE, D-QUOTE | none |
| D-UI | A-IDX, A-UI, B-FIN-SCHEMA, D-CATALOG, D-LIST, D-QUOTE, E-JOB | A-IDX, A-UI, E-JOB |
| D-ACC | A-COMP, D-BASE, D-LIST, D-QUOTE, D-UI, E-INTENT, E-UI | none |
| E-BASE | none | none |
| E-ATTACH | B-STORE | B-STORE |
| E-INTENT | A-IDX, B-ADMIT, C-WALLET, D-QUOTE, E-ATTACH | A-IDX, B-ADMIT, C-WALLET, D-QUOTE |
| E-JOB | B-SETTLE, C-ANCHOR, E-ATTACH, E-BASE, E-INTENT | B-SETTLE, C-ANCHOR |
| E-DIS | A-IDX, B-DIS, B-SETTLE, C-ESCROW | A-IDX, B-DIS, B-SETTLE, C-ESCROW |
| E-UI | A-UI, C-WALLET, E-INTENT, E-JOB | A-UI, C-WALLET, E-INTENT, E-JOB |
| E-HISTORY | A-UI, E-DIS, E-UI | A-UI, E-DIS |
| E-ACC | A-COMP, E-HISTORY | none |

All listed predecessors remain landing/evidence conditions. Conditional preparation edges are proposed CONTRACT/MERGE or CONTRACT/INTEGRATION only; they are NOT removed from landing. Default unlisted edges are HARD_IMPL or required accepted checkpoint, conservatively block dependent code until TV1 records a narrower decision. For each conditional edge: source owner supplies exact accepted ABI/DTO/DDL/port/vector and fixture; consumer ACKs and implements against it using existing seam, no production mock or duplicate adapter; TV1 records G3 scope, owner, frozen revision, paths, actual integration test and landing predecessor. If any relevant contract, implementation import, migration, compatibility or security checkpoint is missing, HOLD affected code and switch to independent work. A mixed group may start only its unblocked subset; cannot land until all required dependencies pass. Conditional scenario (35 edges no longer block preparation) yields 112 edges / 10 layers / 48 cross-owner edges, zero cycles; this is a planning upper bound on permitted overlap, not authorization, not a landing graph. Acceptance test authors may prepare tests before integration; execution/evidence still waits for actual accepted implementation. ADMIN records do not block unrelated work; G1/G2/G3 and G4/G5/G6 remain mandatory. No stacked branches, no force push, no speculative new abstractions.

### 5.2 Three overlapping milestones
M0 (per-scope readiness): publish the selected MVP plan without declaring Phase 2 closed; before dependent implementation/landing, satisfy relevant accepted Phase2 evidence, stakeholder/normative synchronization, G1/G2, actual affected-interface ACK and scoped G3. Previously authorized isolated preparation and UI foundations are not blocked by unrelated outstanding Phase 2 PRs. Do not merge #95 to get its reference. TV1 freezes shared contract slices in one coordination ledger, not extra PR per DTO. No global wait for unrelated Phase2 PR if isolated scope explicitly permitted.
| Owner | M1 foundations / first independent work | M2 business slice | M3 complete/release |
|---|---|---|---|
| TV1 | A-BASE, A-SUP, A-RPC, A-UI | A-RELAY, A-IDX, A-RUN, A-OPS | A-COMP, A-ADMIN, A-ACC, A-RC |
| TV2 | B-BASE, B-S3, B-FIN-SCHEMA, B-DIS-SCHEMA, B-STORE | B-ADMIT, B-DIS, B-SETTLE | B-CLEAN, B-ACC |
| TV3 | C-ABI, C-TOKEN, C-WALLET, C-ANCHOR | C-FAUCET, C-COMPARE, C-ESCROW, C-PREFLIGHT | C-ACC |
| TV4 | D-BASE, D-PRICE, D-LIST preparation | D-QUOTE, D-CATALOG, D-UI preparation | D-UI, D-ACC |
| TV5 | E-BASE, E-ATTACH preparation, E-UI fixtures | E-INTENT, E-JOB, E-DIS | E-UI, E-HISTORY, E-ACC |

Milestones are priorities, not full-wave barriers. Ready work can start when its own gates close. Early handoff order favors C-ABI, D-PRICE, B-FIN-SCHEMA, B-S3/B-STORE, A-RPC/A-SUP/A-UI, C-WALLET, B-ADMIT and D-LIST; exact graph and authorization govern. M2 demonstrates authorized isolated/integration flows; no funded runtime activation until complete safe exits, Phase2 actual execution, preflight, storage, recovery and applicable G4 verification/activation gates. Preserve separate dispute/settlement and anchor timing; no accelerated production cutoff. M3 runs real domain evidence on compatible revision then full acceptance and RC. Phase4 exact RC deployment only.

## 6. TV1-centered operating rules (proposed governance)
1. TV1 is single coordination point for assignment, priority, dependency and scope decisions. One shared ledger in a designated PR/issue or project document (choose existing surface; no new tooling). Each owner reports to TV1, who routes only real boundary questions to affected owners. Direct technical discussion permitted; final cross-owner decision/evidence recorded in the ledger. No all-member meeting or ACK for an unaffected change.
2. TV1 authorizes a complete functional delivery once, with exact baseline, allowed paths, legacy checklist, frozen contracts, review class, required tests and explicit activation exclusions. Owner decides internal implementation, focused tests, remediation and commits within scope without repeated approval. No blanket authority; any normative/security/ownership change or new required dependency stops affected slice and escalates. TV1 cannot replace independent reviewer, source/consumer ACK or stakeholder approval.
3. One primary implementation PR per owner; parallel preparation/test/review of independent work permitted without opening speculative branches. If blocked, report immediately and TV1 assigns next READY scope; do not wait for full wave. TV2 alone writes migration files, serializes migration ancestry and verifies real upgrade/grants. Owners do not edit another owner's module without TV1-approved handoff. Avoid shared-file conflicts by allocating paths before start.
4. Status vocabulary: READY (authorized and prerequisites satisfied), IN_PROGRESS, BLOCKED_CONTRACT, BLOCKED_IMPLEMENTATION, READY_FOR_REVIEW, BLOCKED_LANDING, VERIFIED_ISOLATED, INTEGRATED, ACCEPTED. Report once daily or at meaningful transition: delivery, exact HEAD/base, completed checklist, next work, blocker/owner, requested TV1 decision, test status and link. No routine status PR. Escalate immediately for money/security/data loss/unknown outcomes; other blockers at next handoff, do not wait idle. TV1 prioritizes downstream unblockers first. No fabricated deadlines or PASS.
5. Boundary change: source proposes exact change and compatibility impact; TV1 routes to actual consumers, obtains named ACK and required independent review. Unchanged frozen contract needs no repeated administrative ACK, but actual impacted revisions/actions must be verified under active policy. If ambiguous, HOLD only affected slice. No duplicate receipt/signer/storage/settlement authority.
6. Review one cohesive delivery and its highest actual risk. The [Phase 3 review policy](../../../development/team-contribution-rules.md#11-phase-3-review-policy) governs only after it is effective and any required transition decision covers the PR; otherwise the previous review policy applies. Agent-assisted review is technical evidence only, not human approval. No self-review/approval/merge or bypass. For a TV1-authored PR, an eligible independent maintainer other than TV1 reviews, decides landing and merges; TV1 coordinates other PRs under the authorized landing decision. Actual contract/risk changes still require change control.
7. CI: test-first, focused suites during coding, review current diff, required exact HEAD/current compatible trial evidence before merge. Use existing workflow and ordered small integration batch where supported, no extra CI-only PR by default. Batch does not replace per-PR required checks. No stale evidence, no forced sync on unrelated commit absent compatibility need, no bypass. Post-merge exact SHA/tree and required CI; failures stop affected downstream. Verification gate can record exact commands/logs/artifacts without a separate PR if no source change and policy permits.
8. Definition of done: each old task mapped to test/oracle/evidence, required gates/ACK closed, no blocking findings, actual scope within authorization, rollback boundary documented, reviewed and accepted revision. No mock credited to real acceptance. Owner remains responsible for integration fixes in own scope; TV1 coordinates one decision for cross-owner remediation.
9. Strict scope: reuse first; new service/schema/abstraction/workflow requires specific requirement and reason existing implementation cannot satisfy it. UI basic but complete. No speculative hardening beyond approved requirements; mandatory safety and release evidence cannot be deferred. Explicit change decision required for any acceptance reduction. No task/PR merely for progress reporting.

## 7. Acceptance and release
Reference Acceptance Criteria (24 system groups R01–R14, B01–B07, S01–S02, U01; 30 specialist groups; 300 task-to-group links) is the acceptance floor. Reference Requirements Matrix preserves original 21 FR/33 NFR and P3-F01..09/P3-N01..04. IF01..12 retain exact normative behavior; no change to oracle. All tests NOT_RUN in this design.
- Actual PostgreSQL16 roles/locks/races and recovery; no broad oracle access, no duplicate effects.
- Foundry unit/fuzz/invariant/static/golden vectors, real Anvil flows and approved Sepolia rehearsal; no mainnet.
- Actual pinned S3 compatibility, tenant ACL, quota, immutable attachment and restore.
- Role E2E, UI responsive 1440/768/390, 320 reflow, accessibility and honest states per reference.
- Original ADR007 and separate funded 736-VU campaigns, read p95 <=2s, successful admission p95 <=3s, unexpected 5xx <1%, zero invariant violations, no 202 counted; retain approved run counts and separate chain latency. Recovery <=120s target where applicable.
- G4 verification vs activation separate; G5 G-RC1..8 all mandatory: scope, P2 closure, feature completeness, correctness, security, performance, operations, exact RC. Encrypted coordinated restore, migration/cutover/rollback rehearsal, exact image digests/ABI/schema/config, SBOM and runbook; independent owner sign-off. Phase4 G6 exact RC/target authorization only.

## 8. Decisions and outstanding review
MVP-D01: select separate lean design as candidate, retain #95 extended reference. MVP-D02: no mandatory blockchain or functional cuts; simplify only implementation/tooling. MVP-D03: 15 WP, structurally verified conservative delivery graph, preserve independent checkpoints. MVP-D04: typed dependencies and delegated scope, subject to policy synchronization. MVP-D05: preserve acceptance and Phase4 deploy-only. TV1 selects MVP-D01..05 as the planning direction for this publication on 2026-12-08. This decision does not revise mandatory requirements or approve every implementation, interface, or release gate. Mapping and conservative graph retain the prior structural review; conditional preparation edges still require actual boundary-specific ACK and approval. Workload estimates, exact DDL/ABI/ports, complete Phase2 baseline, applicable policy and outstanding source/consumer ACK remain open. This documentation-only PR requires applicable independent review and CI before merge; no code, runtime, registry or deployment activation.

## 9. Extended reference
Pinned reference files: https://github.com/SE2026-BC-04/gpu-resource-marketplace/tree/752aa307357312ae92324584cfef30d7e3f7c9e0/docs/architecture/phases/phase3
Reference CR: https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/752aa307357312ae92324584cfef30d7e3f7c9e0/docs/development/change-requests/CR-P3-BLOCKCHAIN-01.md
Use Master Architecture, Decision Register, Requirements Matrix, Interface Contracts, A–E specialist docs, UI Design, Task Assignment, Acceptance Criteria, Release Readiness and README for exact conditions not repeated here. This concise proposal is not standalone normative replacement until specialist review and synchronization. PR #95 must not be merged merely to obtain its reference.

## 10. Legacy traceability and structural review
Every legacy task retains exact system acceptance links from pinned Acceptance Criteria. All evidence NOT_RUN. Specialist acceptance and subcases remain by reference.

| Legacy ID | Delivery | Acceptance | Old predecessors |
|---|---|---|---|
| A01A | A-BASE | R11/R13/R14 | none |
| A02A | A-RPC | B07/R12/R13 | C01A |
| A02B | A-RPC | B05/R11 | A02A |
| A02C | A-RPC | B03/B07/R13/R14 | A02A, C01B |
| A03A | A-RELAY | B05/B03 | A02B, B04D |
| A03B | A-RELAY | B05 | A03A |
| A04A | A-IDX | B01/B02/B05 | A02B, B04B |
| A04B | A-IDX | B02/B05/B07 | A04A |
| A05A | A-SUP | R11/S02 | A01A |
| A05B | A-RUN | R03/B02/B05 | A03B, A04B, A05A, E02C, D03C |
| A05C | A-RUN | R06/R08/B04/B06/S02 | A05A, B06A, C04A, C04B, E03B, E04C, E05B |
| A05D | A-COMP | R02/R04/R11/B02/B04/B05/B06/S02/R14 | A01A, A02C, A05B, A05C, A07A, A07B, C05A, C05B, D01B, E01B, E03A, C03A, C02B, C03D, C04C |
| A06A | A-UI | U01 | none |
| A06B | A-UI | R09/B07/U01 | A06A, A02A |
| A06C | A-ADMIN | R09/R12/U01 | A06B, A07A, A04B, B06A |
| A07A | A-OPS | R11/R12/R13/B05/S02 | A05A, A04A |
| A07B | A-OPS | R13/R14 | A02C, A07A, B05A, C01B, A03B, A04B |
| A07C | A-ACC | R10/R11/R14 | A05D, A06C, A07B, B06B, C05C, D06C, E06B |
| A07D | A-RC | R14/R13 | A07C |
| B01A | B-BASE | R13/R14 | none |
| B01B | B-DIS-SCHEMA | R06/R07/R08 | B01A |
| B01C | B-DIS-SCHEMA | R06/R12 | B01B |
| B02A | B-DIS | R06/B06 | B01C |
| B03A | B-DIS | R07/B06 | B01C |
| B02B | B-DIS | R06/R07/R12/B06 | B02A, B03A, C04A |
| B03B | B-CLEAN | R08/R07 | B02B, B03A |
| B04A | B-FIN-SCHEMA | B01/B03/B07/R12 | B01A, C01A |
| B04B | B-FIN-SCHEMA | B01/B02/B05 | B04A, C01A |
| B04D | B-FIN-SCHEMA | B03/B05 | B04B |
| B05A | B-S3 | S01/S02 | none |
| B05B | B-STORE | S01/R12 | B05A |
| B05C | B-STORE | S01/S02/R08 | B05B |
| B04C | B-ADMIT | R01/R02/R03/B02/S01 | B04A, B04B, B04D, B05C, D03A |
| B04E | B-SETTLE | R04/R05/R06/R07/R08/B02/B04/B06 | B02B, B03A, B04C, B04D, C03C |
| B06A | B-CLEAN | R08/R11/R14/B05/S01/S02 | B03B, B04E, B05C |
| B06B | B-ACC | R02/R03/R05/R06/R07/R08/R12/B01/B02/B05/B06/S01 | A05D, B06A, C04C, D03C, E02C, E03A, E04C |
| C01A | C-ABI | B01/B02/B03/B04/B07/R12 | none |
| C01B | C-TOKEN | R13/B03 | C01A |
| C02A | C-TOKEN | B03/B07 | C01B |
| C02B | C-FAUCET | B01/B03/B05/B07 | C02A, B04A, B04D |
| C03A | C-WALLET | B01/R12/U01 | B04A, C01A |
| C03B | C-TOKEN | B01/B02/B07 | C01B |
| C02C | C-ESCROW | B02/B03/B07 | C02A, C03B, D03A |
| C02D | C-ESCROW | B02/B03 | C02C |
| C03C | C-ANCHOR | R05/B04 | C01A |
| C03D | C-ANCHOR | B04/B07 | C03C, C01B |
| C04A | C-COMPARE | R06/R12/B06 | B01C, C01A |
| C04B | C-ESCROW | B03/B06 | C02D |
| C04C | C-ESCROW | B03/B05/B07/R12/R14 | C02B, C03B, C03D, C04B |
| C05A | C-PREFLIGHT | B01/B02/B03/B04/R05 | C02D, C03D, C03A, C04B, C02B, B04C, D03A |
| C05B | C-PREFLIGHT | B03/B04/B07 | C04C |
| C05C | C-ACC | B01/B02/B03/B04/B05/B06/B07/R12/R14 | A05D, C05A, C05B, E02C, E03B, B04E |
| D01A | D-BASE | R02/R13 | none |
| D01B | D-BASE | R02/R04/R11 | D01A |
| D03A | D-PRICE | R01/B02/B03 | C01A |
| D04A | D-QUOTE | R01/B01/B02/B05 | A04A, C03A, B04A, C03B |
| D05A | D-CATALOG | R07/R09 | B03A |
| D02A | D-CATALOG | R01/R09/R12 | D03A, D04A, D05A, B04C |
| D02B | D-LIST | R01/R02/B02 | D03A, B04C |
| D03B | D-QUOTE | R01/R03/B02 | D03A, D04A, B04C |
| D03C | D-QUOTE | R03/B02/B03 | D03B, D02B, C02D, C03A |
| D02C | D-UI | R01/U01 | D02A, D02B, A06B, D03C |
| D04B | D-UI | R01/U01 | D02B, D04A, A06B |
| D04C | D-UI | R07/R09/U01 | D04B, D05A, E03A, A04B |
| D05B | D-UI | R09/B07/U01 | A06B, D04A, D05A, B04B |
| D06A | D-ACC | R01/R09/R12/U01 | D02C, D04C, D05B, A05D, E02D |
| D06B | D-ACC | R02/R03/B01/B02 | D01B, D02B, D03C, D04A, A05D, E02C |
| D06C | D-ACC | R10/R13 | D06A, D06B |
| E01A | E-BASE | R04/R05/R11/R13 | none |
| E01B | E-BASE | R02/R04/R05/R11/R12 | E01A |
| E04A | E-ATTACH | S01/R12 | B05B |
| E04B | E-ATTACH | S01/B02 | E04A, B05C |
| E02A | E-INTENT | R03/B01/B02/S01 | D03C, B04C, C03A, E04B |
| E02B | E-INTENT | B02/B05/R09 | E02A, A04B |
| E02C | E-INTENT | R03/B02/B05 | E02A, E02B, E04B, B04C |
| E02D | E-UI | B01/B02/B03/U01 | E02C, C03A, A06B |
| E03A | E-JOB | R02/R03/R09/B02/B06 | E02C, B04E |
| E03B | E-JOB | R04/R05/B04/R12 | E01B, B04E, C03C |
| E04C | E-JOB | S01/S02/R04/R08 | E03B, E04B |
| E03C | E-UI | R09/B04/B06/U01 | E03A, E03B, E04C, A06B |
| E04D | E-UI | S01/S02/U01 | E04C, A06B |
| E05A | E-DIS | R06/R12/B06 | B02A |
| E05B | E-DIS | R06/R07/B06/R09 | E05A, B02B, B04E, C04B, A04B |
| E05C | E-HISTORY | R06/B06/U01 | E05B, E03C |
| E06A | E-HISTORY | R09/B04/B07/U01 | E02D, E03C, E04D, E05C, A06B |
| E06B | E-ACC | R02/R03/R04/R05/R06/R08/R09/B01/B02/B04/B06/S01/S02/U01 | E06A, A05D |

Structural checks: 86 unique task IDs; 300 acceptance links; 46 delivery units; 147 edges; 12 layers; no cycles. No application, runtime, CI or acceptance test executed. Planning publication only; exact-revision implementation and acceptance decisions remain separate.
