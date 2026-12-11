# Foxism — Phase 3 design review package and governance

**Version:** v0.2 / 2026-12-01  
**Package revision:** FPC-D01..06 A remediation (2026-12-02); resulting exact revision pending TV1 re-review. Historical approval labels apply only to pinned texts.
**Owner:** TV1 — team lead  
**Status:** DRAFT / TV1_README_V0.2_APPROVED / CODE_HOLD / DO_NOT_MERGE  
**Evidence:** documentation review only; all new implementation/acceptance tests NOT_RUN.  
**Source baseline (unchanged):** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).  
**Reviewed proposal:** PR #95 @ `e1b7fa5a7f85af28206119c5a7f3e97be3fc9ac6`, 2026-12-01. The following records TV1's stated decisions in project review; not independent GitHub PR approval, stakeholder approval or authorization to merge/code.

## 1. Purpose and authority
Phase 3 is the final feature-complete, integrated and release-ready phase. Phase 4 is deployment only. Selected direction: simulated GPU and centralized Manager, real local/testnet blockchain with valueless test credits, mandatory funded new release-mode Jobs, separate temporary and durable Client storage, and complete Foxism-branded UI using Inferix only as design reference. Preserve accepted Phase 1/2 invariants and legacy Jobs. See [Master Architecture](PHASE3_MASTER_ARCHITECTURE.md) and [CR-P3-BLOCKCHAIN-01](../../../development/change-requests/CR-P3-BLOCKCHAIN-01.md). TV1 accepted Master v0.2 at 80020aa, CR v0.2 at `e1b7fa5a7f85af28206119c5a7f3e97be3fc9ac6`, and README v0.2 at `cf804c13277dc843ed6fa0ee5db67559c7e1e221`. Requirements Matrix v0.3 accepted at fa751de84a965b93e633969e0039fa174b854225; all 18 P3-D directions and Foxism display name selected at that HEAD. Decision Register v0.6 accepted at d53e058e33b1a29ad5793ddbab33bcb503fb31fe; IF-D01..09 selected at that HEAD. Interface Contracts v0.2 accepted at 319af509e091e655a1e1dcc4710d65fe5c22fe5d; P3A-D01..08 selected at that HEAD. Phase 3A v0.2 accepted at 5f4ac462ac81731bfa98a7b6eacedd3317b21a75; P3B-D01..10 selected at that HEAD. Phase 3B v0.2 accepted at 5661791f518fa48a6e3bd4db4e2aa17754418a1c; P3C-D01..12 selected at that HEAD. Phase 3C v0.2 accepted at 5f97586096e3089040d06d631ffd780ec918e28d; P3D-D01..10 selected at that HEAD. Phase 3D v0.2 accepted at 27d0d218ac30fc056efaa179cd087b2d7fb17c53; P3E-D01..12 selected at that HEAD. Phase 3E v0.2 accepted at a9bb4a47c968555219577268f131a7c465d8d79a; UI-D01..12 selected at that HEAD. UI Design v0.2 accepted at 4620145cf0df4a4be26e554071499d303f416a38; TA-D01..12 selected at that HEAD. Task Assignment v0.3 accepted at 37a3af5632bb6dd8f35d538e809d6c5c1a02c105; AC-D01..12 selected at that HEAD. Acceptance Criteria v0.2 and AC-ADD-01 accepted at d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d; RR-D01..12 selected at that HEAD. Revised Release Readiness v0.2, specialist details, stakeholder acceptance, normative sync, exact-HEAD ACKs, independent human reviews and implementation remain pending.

Authority precedence: accepted SRS/FR/NFR and ADRs > accepted detailed designs > [Team Contribution Rules](../../../development/team-contribution-rules.md), [Change Control](../../../development/change-control.md) and [Inter-Phase Change Control](../../../development/interphase-change-control.md) > task instruction. This README supplements existing rules; it does not replace them or grant an exception.

## 2. TV1 governance decisions (File 03)
| ID | Selected decision | Consequence |
|---|---|---|
| RD-D01 | TV1 reviews all 15 documents first; then members refine and cross-review their packages | Do not assign Phase 3 specialist implementation or independent member docs branches prematurely |
| RD-D02 | Explicit written clarification controls over the form's B selection: merge PR #95 first through normal gates, then branch from updated main | No stacked member docs PRs based on unmerged #95; publication is a proposal baseline, not normative activation |
| RD-D03 | After full design review, stakeholder acceptance and normative synchronization, authorize individual tasks when their dependencies are accepted | No blanket Phase 3 coding authorization; no requirement to wait for unrelated Phase 2 slices when a separately authorized task is genuinely independent |
| RD-D04 | Default one bounded task / branch / PR; explicitly reviewed coherent task grouping permitted under AC-ADD-01; merge in dependency order | Preserve each task ID, gates, external dependencies, tests and highest review; no personal mega-branch/stacked or incompatible partial contract/migration merges |

RD-D02 specifies desired future order only; no merge is authorized by this decision. Do not self-approve/self-merge. PR #95 author is TV1; another eligible account must merge after all applicable gates pass. If the proposal publication is classified L3 and requires stakeholder acceptance or additional ACKs before merge, obtain them first; no bypass by calling it docs-only. TV1 confirmed README v0.2 on 2026-12-01 @ cf804c13277dc843ed6fa0ee5db67559c7e1e221. RM-D01..07 selected at that HEAD; Matrix v0.3 accepted by TV1 at fa751de. P3-D01..18 and Foxism display name selected; Decision Register v0.6 accepted at d53e058. IF-D01..09 selected at d53e058; Interface Contracts v0.2 accepted at 319af509e. P3A-D01..08 selected at 319af509e; Phase 3A v0.2 accepted at 5f4ac462. P3B-D01..10 selected at 5f4ac462; Phase 3B v0.2 accepted at 5661791f. P3C-D01..12 selected at 5661791f; Phase 3C v0.2 accepted at 5f975860. P3D-D01..10 selected at 5f975860; Phase 3D v0.2 accepted at 27d0d218. P3E-D01..12 selected at 27d0d218; Phase 3E v0.2 accepted at a9bb4a47. UI-D01..12 selected at a9bb4a47; UI Design v0.2 accepted at 4620145c. TA-D01..12 selected at 4620145c; Task Assignment v0.3 accepted at 37a3af56; Acceptance Criteria v0.2 and AC-ADD-01 accepted at d55db49d; RR-D01..12 selected; revised Release Readiness v0.2 pending.

## 3. TV1 review inventory (15 files)
| No. | Document | Review state |
|---|---|---|
| 01 | [Master Architecture](PHASE3_MASTER_ARCHITECTURE.md) | TV1 accepted v0.2 @ 80020aa |
| 02 | [Scope CR](../../../development/change-requests/CR-P3-BLOCKCHAIN-01.md) | TV1 accepted v0.2 @ e1b7fa5 |
| 03 | [README](README.md) | TV1 accepted v0.2 @ cf804c1 |
| 04 | [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) | TV1 accepted v0.3 @ fa751de |
| 05 | [Decision Register](PHASE3_DECISION_REGISTER.md) | TV1 accepted v0.6 @ d53e058 |
| 06 | [Interface Contracts](PHASE3_INTERFACE_CONTRACTS.md) | TV1 accepted v0.2 @ 319af509e |
| 07 | [Phase 3A Runtime Integration](PHASE3A_SYSTEM_INTEGRATION.md) | TV1 accepted v0.2 @ 5f4ac462 |
| 08 | [Phase 3B Database & Storage](PHASE3B_DATABASE_STORAGE.md) | TV1 accepted v0.2 @ 5661791f |
| 09 | [Phase 3C Security & Blockchain](PHASE3C_SECURITY_BLOCKCHAIN.md) | TV1 accepted v0.2 @ 5f975860 |
| 10 | [Phase 3D Marketplace & Resource](PHASE3D_MARKETPLACE_RESOURCE.md) | TV1 accepted v0.2 @ 27d0d218 |
| 11 | [Phase 3E Jobs & Worker](PHASE3E_JOBS_WORKER.md) | TV1 accepted v0.2 @ a9bb4a47 |
| 12 | [UI Design](PHASE3_UI_DESIGN.md) | TV1 accepted v0.2 @ 4620145c |
| 13 | [Task Assignment](PHASE3_TASK_ASSIGNMENT.md) | TV1 accepted v0.3 @ 37a3af56; AC-ADD-01 grouping policy accepted @ d55db49d; later release alignment diff pending |
| 14 | [Acceptance Criteria](PHASE3_ACCEPTANCE_CRITERIA.md) | TV1 accepted v0.2 and AC-ADD-01 @ d55db49d |
| 15 | [Release Readiness](PHASE3_RELEASE_READINESS.md) | TV1 accepted v0.2 @ 90bfee86; RR-D01..12 A @ d55db49d |

Track owner decision, exact reviewed source SHA, document version, rationale and open actions. All 15 original texts accepted by TV1 at their pinned revisions, including File15 v0.2 at 90bfee86. Later alignment edits require current diff review; not independent publication approval. A status on one file does not approve the entire package or later diffs.

## 4. Development sequence and proposal publication
1. TV1 finishes all 15 initial document reviews on #95. Resolve cross-document inconsistencies and record decisions, explicit pending items, scope exclusions and review provenance.
2. Proposal-publication gate PUB: review the complete latest docs-only diff, satisfy applicable stakeholder/owner decisions, source and affected-consumer ACKs for publication scope, required independent human reviews (L3: two), applicable CI and repository protection. Keep pending specialist contracts visibly PROPOSED/CODE_HOLD. Record a separate explicit merge decision; TV1 as author cannot merge #95. If any required publication gate is not met, HOLD #95 and do not open member implementation or stacked docs branches. An initial publication on main is not a normative SRS/ADR replacement, code authorization or completed design sign-off.
3. After #95 is actually merged and verified, record merge commit, accepted proposal tree and latest main SHA. Each owner starts separate scoped docs PR(s) from updated main containing the merged proposal. Refresh base and check intervening changes; no unmerged #95 branch as base. TV1 coordinates overlapping shared-interface edits; independently review member proposals and re-review revised HEADs. These are design tasks, not implementation. Notify each affected source/consumer before adopting contract changes.
4. Finish specialist and cross-owner design review, resolve blockers, obtain/confirm independent stakeholder L3 acceptance. Only then synchronize normative SRS, FR, NFR, ADR, API, DB, module, test and affected phase documents per CR-D04; obtain approvals/ACKs and merge those normative changes through the applicable normal gates. Any earlier stakeholder decision for proposal publication does not replace this review of final scope and deltas. Never silently rewrite accepted Phase 2 behavior.
5. Pin accepted dependency evidence for each task; obtain explicit TV1 CODE_AUTHORIZED for that specific slice only after G1/G2. Independent isolated slices may proceed only if actually authorized with accepted dependencies; do not consume open PRs as accepted runtime contracts. Unrelated Phase 2 work continues.
6. Implement test-first in narrow task branches; review and merge by dependency; then separately authorize runtime composition, full integration, acceptance and RC. Phase 4 deploys the approved exact RC only.

```mermaid
flowchart TD
  A[TV1 review 15 initial docs] --> B[Proposal publication gates for PR 95]
  B --> C[Independent eligible maintainer merges docs proposal]
  C --> D[Verify merged proposal on main]
  D --> E[Owner docs branches from updated main]
  E --> F[Specialist design and cross-owner review]
  F --> G[Stakeholder acceptance and normative sync]
  G --> H[Approved contracts and task dependency evidence]
  H --> I[Explicit slice code gate]
  I --> J[Task PRs then runtime integration]
  J --> K[Acceptance and RC]
  K --> L[Phase 4 deployment]
```

## 5. Ownership and Git workflow
Proposed responsibility, not detailed task approval: TV1 integration/gateway/shell/admin/release; TV2 DB/storage/retention; TV3 verification/security/contracts/wallet; TV4 listings/scheduler/provider/market; TV5 Jobs/Simulator/client/dispute/artifacts. See [Task Assignment](PHASE3_TASK_ASSIGNMENT.md) and A–E documents for review.

After publication: docs/<task>-<slug> from current main; after coding gate: feat/<task>-<slug>, test/<task>-<slug>, fix/<task>-<slug> as appropriate. Default one task/branch/PR (or approved coherent group under AC-ADD-01), one coherent intent, target main, explicit dependency order, review current diff. Coordinate shared interfaces; keep atomic schema/contract changes together. Record task ID, Mục tiêu, Quy trình thực hiện, scope, affected paths, FR/NFR/ADR/test IDs, dependency SHA, acceptance and evidence. CI-only branches explicitly DO_NOT_MERGE. Never direct-push or force-push main, self-approve/self-merge, bypass branch protection or substitute Codex for human review.

| Class | Minimum independent human reviews | Prior authorization |
|---|---:|---|
| L0 | 1 | authorized non-normative docs task |
| L1 | 1 | accepted contract and assigned authorized slice |
| L2 | 2 | team-lead design/change approval |
| L3 | 2 | explicit stakeholder/owner decision and updated SRS/ADR/acceptance before implementation |

Human approval must cover current diff; new commit requires renewed confirmation under contribution rules. Owner decision, cross-owner ACK and independent PR approval are distinct; none substitutes for another. GitHub protection still applies. Merge action always separately authorized.

## 6. Gate ledger
| Gate | Required condition | Status |
|---|---|---|
| G0 DESIGN_AUTHORIZED | initial docs preparation | AUTHORIZED, design only |
| PUB proposal publication | 15-file initial TV1 review + applicable stakeholder/owner/ACK/reviews/CI + explicit separate merge decision for #95 | HOLD |
| G1 DESIGN_SCOPE | member design review complete, stakeholder acceptance, synchronized approved normative baseline | PENDING |
| G2 CROSS_OWNER | source + all actual affected consumers ACK; required independent human reviews and other normal gates | PENDING |
| G3 CODE_AUTHORIZED | G1/G2, approved task contracts and accepted dependencies, explicit task-specific TV1 decision | HOLD |
| G4 RUNTIME_INTEGRATION | separate verification and activation checkpoints; accepted prerequisites/migrations/grants, safe exits, environment-scoped test permission then explicit activation after applicable evidence | HOLD |
| G5 RELEASE_ACCEPTANCE | all [acceptance criteria](PHASE3_ACCEPTANCE_CRITERIA.md) and [release gates G-RC1..8](PHASE3_RELEASE_READINESS.md), exact RC and owner sign-off | HOLD |
| G6 DEPLOYMENT | approved exact RC, approved target/environment, deployment authorization | HOLD |

PUB is deliberately not G1 or G3: merging an explicitly labelled proposal is not acceptance of final design. All gates are cumulative as applicable; G1/G2 must both close before G3. All new runtime/tests NOT_RUN. Do not confuse planned, approved design, implemented, tested or released.

## 7. Inter-Phase Impact & Dual Acknowledgement
Before editing/merging a specialist design, record source and all actual affected consumers. Apply NO_IMPACT / POTENTIAL_IMPACT / CONFIRMED_IMPACT and corresponding warning/hold rules in the existing interphase policy. This package has confirmed proposed impacts on Phase 1 Job submission/auth/listings and Phase 2 DB/finalization/scheduler/Simulator/verification, plus new cross-owner interfaces. All concrete ACKs pending. TV1 cannot sign for other owners. Scope-publication ACK does not approve an unreviewed ABI/schema.

Each docs/handoff PR must include:
- Source owner, affected consumer owners and leader; task/PR and exact base -> reviewed SHA; changed assumptions/interfaces and impact classification.
- Relevant FR/NFR/ADR/API/DB/test IDs, migration or compatibility actions, owners and unresolved blockers; notify impacted owners and link evidence.
- Source confirmation and each consumer ACK_COMPATIBLE / ACK_WITH_ACTIONS / REJECTED or BLOCKED with person, date, reviewed SHA, scope and evidence link; mandatory actions closed or explicitly accepted verified transition before merge/consumption.
- Actual test evidence or NOT_RUN/BLOCKED, change-control decision and gate status AWAITING_CROSS_PHASE_ACK / BLOCKED_INTERPHASE / CLOSED.

Record exact-HEAD re-review after relevant changes. Use [Interface Contracts](PHASE3_INTERFACE_CONTRACTS.md) for P3-IF-01..12. Preserve old contracts until accepted normative updates; do not report all consumers ACK when any are pending.

## 8. Review finding ledger
| Finding | v0.2 treatment |
|---|---|
| RD-P1-01 | Master and CR TV1 approvals recorded with exact reviewed revisions |
| RD-P1-02 | #95 proposal publication first; owner docs from updated main only |
| RD-P1-03 | Distinct PUB, G1..G6, review/merge/code/runtime authority |
| RD-P1-04 | CR-D04 design-first normative sync, no coding before closure |
| RD-P2-01 | Inter-phase impact and dual ACK checklist |
| RD-P2-02 | Ordered 15-file review inventory |
| RD-P2-03 | Narrow task/branch/PR and dependency workflow |
| RD-P2-04 | Acceptance and release references, Phase 4 deploy only |

TV1 confirmed four governance directions on 2026-12-01 @ `e1b7fa5a7f85af28206119c5a7f3e97be3fc9ac6`, with RD-D02 written clarification controlling. README v0.2 accepted at cf804c1; Matrix v0.3 accepted at fa751de; Decision Register v0.6 accepted at d53e058; Interface Contracts v0.2 accepted at 319af509e; Phase 3A v0.2 accepted at 5f4ac462; Phase 3B v0.2 accepted at 5661791f; Phase 3C v0.2 accepted at 5f975860; Phase 3D v0.2 accepted at 27d0d218; Phase 3E v0.2 accepted at a9bb4a47; UI Design v0.2 accepted at 4620145c; Task Assignment v0.3 accepted at 37a3af56; Acceptance Criteria v0.2 and AC-ADD-01 accepted at d55db49d; RR-D01..12 selected; revised Release Readiness v0.2 pending. No independent stakeholder or human review fabricated. No merge, no code, no runtime activation. Next step: TV1 exact-revision re-review of this remediation, then separate publication checklist. No code or merge authorization.

## Technical alignment
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
No repository or package rename; Foxism branding details at UI review. All specialist compatibility and coding gates remain HOLD.

## Interface alignment
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
Keep all twelve IDs and expanded source/consumer review, no normative sync or change to PUB/CODE_HOLD.

## Phase 3A alignment
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
Four new shared-backend processes, separate canonical/pending observations, durable signer lane, calibration values and 19 candidate TV1 task PRs. Existing Phase2 and #97 CD accepted dependencies remain separate gates; no change to proposal-publication order.

## Phase 3B alignment
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
36 candidate business tables (18 original + 18 new); 6 packages/17 tasks; calibration quota/backup values only, complete real-role/lock/DDL and SeaweedFS gates. No normative or coding changes.

## Phase 3C alignment
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
Four contracts, FXTC and bounded faucet candidates, EIP712 deployment/registry terms, SIWE, independent opaque anchor, scoped settlement/governance, 5 packages/16 tasks and Foundry calibration. Exact ABI/roles/vectors/D15 and release proof pending.

## Phase 3D alignment
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
ACTIVE/PAUSED, exact FXTC pricing, commercial versions, admission-only financial readiness, strict FIFO and bounded rotating scan; shared versioned v2 API/UoW, sanitized aggregate and polling candidates, six packages/16 tasks. Final specialist/DDL/ABI/DTO/benchmark/ACK pending.

## Phase 3E alignment
TV1 accepted Phase 3D v0.2 and selected P3E-D01..12 option A on 2026-12-01 at PR #95 @ `27d0d218ac30fc056efaa179cd087b2d7fb17c53`. See [Phase 3E v0.2](PHASE3E_JOBS_WORKER.md). This approves Client workflow, execution reuse, durable decisions, storage/report/proof/dispute and API/task directions including calibration candidates, not final DTO/DDL/SQL/encoding/retention/access policy, implementation evidence, stakeholder or independent human approval, cross-owner ACK, code, runtime activation or merge.
Phase2 closure and reuse, three durable intent decisions and abandon, QUEUED-only cancel, one immutable optional attachment before usable quote, separate synthetic JSON report and permitted durable export, independent retained proof/anchor/settlement and scoped dispute, stage projections and 2s/5s polling calibration, shared v2 API and six packages/18 tasks. Five specialist directions now selected; totals 30 packages/86 candidate tasks, File13 review pending. No code authorization.

## UI Design alignment
TV1 accepted Phase 3E v0.2 and selected UI-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. See [UI Design v0.2](PHASE3_UI_DESIGN.md). This approves visual, UX, frontend architecture and ownership directions, not revised-text acceptance, actual asset/font/dependency licenses, visual reference capture, accessibility conformance, exact API/DTO, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
Foxism Obsidian Orange dark-first, Fox Core and English UI, original landing and permitted Inferix reference gate, role-based SPA/in-memory JWT, guarded wallet/funding, independent status/proof/storage/dispute, read-only Admin and sanitized Explorer, responsive/WCAG2.2 AA target, shared frontend foundation. 27 candidate routes and U01-A..J, map to existing 30 packages/86 tasks. Reference captures, actual assets/licenses, DTO/route/dependency freeze, browser/accessibility and stakeholder/ACK evidence pending.

## Task Assignment alignment
TV1 accepted UI Design v0.2 and selected TA-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`. See [Task Assignment v0.3](PHASE3_TASK_ASSIGNMENT.md). This approves task/dependency/reviewer-routing/governance directions only, not revised-text acceptance, final specialist contracts, actual stakeholder/human approval, ACK, evidence, merge or code/runtime permission.
Retain 30 packages/86 logical tasks (default 86 delivery PRs), selected canonical graph 225 edges/17 layers/five waves, task-level prerequisites plus separate contract/runtime gates. One active primary implementation PR/person and TV2 serialized migrations, formal GitHub Approve preferred, exact source/consumer ACK and independent review. G4 verification/activation checkpoints, no full E2E-before-composition cycle and no unsafe funded activation. File13 v0.3 is the proposed current task graph; specialist scope/gate conditions remain. Exact contract/effort/Phase2 closure/ACK and active policy verification pending; no code/merge permission.

## Acceptance Criteria and task grouping alignment
TV1 accepted Task Assignment v0.3 and selected AC-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`, with additional direction permitting task grouping to optimize time. See [Acceptance Criteria v0.2](PHASE3_ACCEPTANCE_CRITERIA.md). This records TV1 direction and exact previous-text acceptance, not acceptance of revised text, actual test results, specialist/independent/stakeholder approval, ACK, code, runtime, merge or deployment permission.
24 system acceptance groups/30 specialist groups, 67 requirement IDs, 86 logical task IDs/300 task-to-group links, original 225-edge/17-layer graph unchanged. Default one task/branch/PR or separately approved coherent grouping under AC-ADD-01; preserve all member IDs, external dependency order, highest risk/review, tests, owner/ACK, gate/rollback boundaries. 80 delivery PR is a selected planning reference only; no concrete group authorized and actual delivery count not frozen. Structural checks only; all new tests NOT_RUN.
AC-ADD-01 (TV1 additional direction; controlled task grouping): retain 86 logical task IDs, 30 packages, original 225-edge/17-layer DAG and 300 task-to-acceptance-group links as the traceability baseline. Default one bounded task / one branch / one PR; an explicitly reviewed and separately authorized coherent group of tasks may share one branch/PR from accepted main. This clarifies RD-D04 and TA-D01/D06 without removing task IDs, tests, ownership, or gates. Prefer same owner and closely related scopes; cross-owner grouping only with explicit owner agreement, lead and independent reviewers, and recorded handoffs. No automatic grouping or reduction of task count. Before grouping, document all member IDs, rationale/time saved vs delayed handoffs/review risk, exact external accepted dependencies, internal topological/test-first sequence, paths, requirement/test coverage, maximum review class (risk may raise it), all source/consumer ACKs, rollback/atomicity and per-task evidence. Contract and runtime prerequisites remain separate. Contract the selected group into a delivery node, preserve every external incoming/outgoing edge, reject cycles (including a path via an outside task back into the group), recompute delivery order and wave/effort plan; no implied approval from graph validity. Every external predecessor required for the group must be accepted before the branch; internal implementation order may be proved inside the same PR only if no independently accepted intermediate checkpoint is required. No grouping across a required compatibility, normative, migration acceptance, separately authorized composition/activation, domain E2E or release sign-off boundary merely to save time. Keep TV2 migration lane, WIP one primary implementation PR/person, no stacked/mega branch, no self-review/merge. Each task keeps its own test oracle/status and impact record; aggregate PR inherits the union of mandatory tests and highest applicable review/ACK/gate. If one task is blocked, whole group HOLD or separately replan; never mark all tasks PASS from one green CI. Separate task-group approval before branch/code, explicit merge decision after current exact-head/base reviews and CI. No group approved or created here; actual PR count may be less than 86 only after approved grouping register. Historical one-task rule is default, not a ban on this controlled exception; reconcile active governance/normative policy before implementation.
G4 verification/activation, G5 exact RC and Phase4 deploy-only unchanged. Preserve ADR007 baseline and separate canonical funded candidate, 12 planned runs total, actual profile/environment/evidence pending. Historical checkpoint: 14/15 at d55db49d; File15 v0.2 accepted later at 90bfee86.

## Release Readiness and publication alignment
TV1 explicitly accepted Acceptance Criteria v0.2 and AC-ADD-01 controlled task grouping and selected RR-D01..12 option A, with no additional requirements, on 2026-12-02 (Asia/Bangkok) at PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`. This records approval of the pinned File14 text and grouping policy, and release-design directions only. Historical record at d55db49d: the revised File15 text and final package had not yet been accepted; see the current FPC ledger in File15.
[Release Readiness v0.2](PHASE3_RELEASE_READINESS.md) defines G-RC1..8/G5 exact accepted RC and G6 target-specific authorization. Phase3 feature-complete and release-ready; Phase4 deploy-only. Preserve 30 FR/37 NFR, 24 system acceptance groups/30 specialist groups, 86 logical task IDs/300 task-to-group links, 30 packages, 225-edge/17-layer DAG, 12 interfaces and 18 architecture decisions. AC-ADD-01 policy accepted; 80-PR scenario selected for planning only, no concrete group authorized. All new tests NOT_RUN. PUB/G3/G4/G5/G6, registry publication, deployment and MERGE HOLD.
15/15 original pinned texts accepted, incl File15 v0.2 at 90bfee86; current FPC diff re-review pending. Use [File15 section15 PUB-01..09](PHASE3_RELEASE_READINESS.md) for final package/current main/active governance/L3 stakeholder and applicable ACK/two independent reviews/current CI/separate decision/non-author merge. Do not confuse proposal publication with registry or runtime activation. After publication verified, five specialist docs branches from updated main, final stakeholder/contract review and normative sync/G1/G2 before explicit task-specific G3. AC-ADD-01 accepted policy; FPC-D03 80-PR planning reference only. DEVOPS-05 CD delta and exact approved RC/target eligibility required; no host/provider or activation decision here. Next step: TV1 exact-revision re-review of this remediation, then separate publication checklist. No code or merge authorization.

## Current Final Package Consistency ledger
TV1 explicitly accepted Release Readiness v0.2 at PR #95 @ `90bfee86459ffe28bec76dad821c59800074e448` and selected FPC-D01..06 Option A on 2026-12-02 (Asia/Bangkok), without additional requirements. This authorizes proposal-only remediation and an 80-delivery-PR planning reference, not acceptance of the resulting exact diff, stakeholder acceptance, independent review, actual source/consumer ACK, code, runtime, registry/deployment activation or merge. All 15 original pinned document reviews are recorded; subsequent alignment diff remains subject to TV1 re-review. Current package: DESIGN_REVIEW_ONLY / CODE_HOLD / DO_NOT_MERGE.
[File15](PHASE3_RELEASE_READINESS.md) holds current 17 dispositions, source delta, open evidence and PUB-01..09. [File13](PHASE3_TASK_ASSIGNMENT.md) retains 86 tasks/225 edges/17 layers; 80 delivery nodes/216 edges/15 layers is planning only. Five specialist docs PRs from verified updated main after separate proposal publication; no implementation branch now. Conservative publication plan requires two eligible independent formal GitHub reviews, actual stakeholder and source/consumer ACKs, active policy/ruleset verification, current CI and separate TV1 merge decision. No self/coauthor approval.

## Current Final Package Re-review status (FPR)
TV1 explicitly selected FPR-D01..04 Option A at PR #95 @ `ce2d292ce2745e6ad4228d9cf95b060c68fda7ab` on 2026-12-02 (Asia/Bangkok), without additional requirements: preserve endpoint-specific existing contracts; record exact publication provenance and complete inter-phase ACK template/PR description; record the separate main dependency security blocker and proposed remediation scope only; preserve publication governance and the 86-task canonical DAG/80-PR planning reference. This authorizes this bounded docs-only revision and PR description update, not acceptance of the resulting exact diff, independent stakeholder/owner acceptance, human review, actual ACK, code, merge, runtime, registry or deployment activation.
[File15](PHASE3_RELEASE_READINESS.md) is the canonical current publication ledger. Historical review at ce2d292c: structural validation and trial-merge compatibility PASS for then-main 8bb64a23; 14/17 design findings PASS, two PARTIAL and one PENDING governance. FPR remediates endpoint-specific 422/413/400 preservation, exact evidence identities, dual ACK template, task terminology and PR description. Main moved to 1558f9f9 via #66 D-20/B-IF-07A; reconcile as Phase2 dependency, refresh actual trial tree/CI and owner ACKs. Both reviewed proposal CI 46792868066 and observed main CI 46793979740 failed required gate due to HIGH ws@8.22.0 dev dependency advisory; separate security maintenance PR scope proposed only, no branch/code authorization. Publication HOLD. Current exact FPR diff review, stakeholder L3, actual ACK, two independent formal human reviews, active governance/ruleset and passing current CI required before separate merge decision. 86 logical tasks / default 86 delivery PRs / 80-PR reference only; no grouping approved. No normative source, code, workflow, migration, runtime, registry or deployment changes.
