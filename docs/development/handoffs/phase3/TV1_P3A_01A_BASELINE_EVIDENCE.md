# P3A-01A — TV1 Phase 2 Baseline Evidence Ledger

**Snapshot date:** 2026-12-03 (Asia/Saigon)
**Task:** A-BASE / P3A-01A — Phase 2 baseline evidence ledger
**Owner:** TV1
**Status:** PARTIAL — baseline revision and current-main CI are recorded; Phase 2 closure and the complete P3A-ACC-01 evidence set are not established here.

## Scope and authority

This document records the available accepted-main baseline for Phase 3 preparation. It does not declare Phase 2 complete, pass Phase 3 acceptance, approve the MVP package globally, or authorize runtime activation.

This narrow A-BASE preparation is authorized by TV1's implementation instruction. The selected MVP source still labels the broader package CODE_HOLD / DO_NOT_MERGE / NO_RUNTIME_AUTHORIZATION; this ledger does not change those package statuses. No Solidity, backend, database, ABI, service topology, CI workflow, or other owner's files are changed by this task.

## Exact source revisions

| Source | Revision | Tree | Evidence |
|---|---|---|---|
| main baseline at snapshot | 787401cd25efcdcee6e00f95502282cf920b4899 | 99c4bdce1a1232f781b734d330a20cd8d9f5c8f6 | Latest observed main; merge of #138 |
| Selected Phase 3 MVP package | docs/phase3-mvp at 3fb6bcbde5f499303be0c9bdb7eec1cef23242c8 | 4e733f70044ba27046dbf3a5472f89fbe130c01e | MVP v0.2 README and TV1–TV5 handoffs; six documentation files ahead of its merge-base |
| Extended reference | PR #95 at 752aa307357312ae92324584cfef30d7e3f7c9e0 | Reference only | Not modified or merged for this task |

The implementation branch was created from the exact main revision above. The selected MVP package assigns A-BASE to TV1 as a no-code evidence ledger with no hard predecessor. TV1's user instruction authorizes only the presently independent preparation slice.

## Available Phase 2 evidence

| Evidence | Result | Boundary |
|---|---|---|
| Compose CI/CD for exact main revision | [Run #47061303637](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/47061303637) — 9 applicable jobs succeeded; 2 publication/deployment jobs were skipped | General current-main CI evidence only; not Phase 3 acceptance and not proof that all Phase 2 tasks are closed |
| PR branch CI for exact A-BASE commit | [Run #47065783859](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/47065783859) on commit b111f6f72dea2d05688b2134aea95b76e2d9bc64 / tree a4c9a7a3c9dc73277079bb5c5125fd50d1870cbd | PASS — 8/8 applicable jobs; 3 publish/deploy/archive jobs skipped; backend/PostgreSQL: 4,011 passed, 5 xfailed, 753 warnings | Existing repository regression CI only; not P3A acceptance |
| Included job groups | Backend/PostgreSQL; Simulator; frontend test/typecheck/build; source/lock/Compose validation; PowerShell setup regression; five-service Compose smoke/image build; image restore/provenance; required technical quality gate | Job records report success. No Phase 3-specific test was added or executed by this documentation-only slice. |
| Phase 2 completion | IN_PROGRESS / not established by this ledger | For example, #111 remains Draft on this baseline; this is a dependency/status signal, not a review or change to that PR. |

The Phase 3A baseline acceptance floor includes accepted Phase 2 evidence for execution, cancellation, deadlines, duplicate handling, restart, schema/grants, and operational readiness (P3A-ACC-01; requirements R02/R04/R05/R11 and A01A's R11/R13/R14 traceability). The main CI run above does not independently prove that full set. No new Phase 3-specific test was added or executed by this docs-only slice; those cases remain NOT_RUN until their exact accepted Phase 2 implementation and evidence are assembled.

## TV1 ownership and dependency ledger

| MVP delivery | Owner | Snapshot status | Boundary / blocker |
|---|---|---|---|
| A-BASE / P3A-01A | TV1 | PARTIAL | This ledger records the current main SHA/tree and available CI; full Phase 2 closure evidence remains outstanding. |
| A-RPC / A02A–A02C | TV1 | BLOCKED_CONTRACT | A02A requires TV3's accepted ABI/config freeze (C01A); A02B follows A02A; A02C additionally requires the TV3 deployment contract (C01B). No ABI or deployment manifest is fabricated here. |
| A-SUP / P3A-05A | TV1 | BLOCKED_IMPLEMENTATION | Depends on the Phase 2 baseline and accepted IF12 lifecycle/capability details. Manager composition work such as #111 remains Draft. No new process or shared runtime wiring is introduced. |
| A-RELAY / A-IDX | TV1 | BLOCKED_IMPLEMENTATION | Depend on A-RPC and TV2 financial schema/action/projection persistence plus TV3 ABI/signing or event contracts. |
| A-RUN / A-COMP | TV1 | BLOCKED_IMPLEMENTATION | Depend on accepted A-RPC, supervisor, TV2–TV5 contracts and implementation, plus separate verification/activation gates. Production wiring remains out of scope. |
| A-UI / A-ADMIN / A-OPS / A-ACC / A-RC | TV1 | BLOCKED_IMPLEMENTATION | Require A-RPC and/or the respective accepted projections, APIs, runtime and end-to-end components. |
| C-ABI, C-TOKEN, C-FAUCET, C-ESCROW | TV3 | NOT_TV1_SCOPE | The MVP assigns ABI/security freeze, Foundry/token/registry, faucet, and escrow/safe exits to TV3. TV1 does not implement those contracts or set tokenomics/settlement policy. |

## Local tool availability and verification

| Check | Result |
|---|---|
| Foundry forge --version | ERROR — forge is not installed/available on this host |
| Anvil anvil --version | ERROR — anvil is not installed/available on this host |
| Foundry cast --version | ERROR — cast is not installed/available on this host |
| Solidity/Foundry contract tests | NOT_RUN — no TV1-owned contract implementation or frozen TV3 ABI/toolchain is available |
| Phase 3 local Anvil smoke / Sepolia | NOT_RUN — A02C deployment contract is a TV3 dependency; no network deployment was attempted |
| P3A-ACC-01 / integrated Phase 3 acceptance | NOT_RUN |
| PERF-736-V1 / funded workload acceptance | NOT_RUN |

Foundry/OpenZeppelin/compiler version pinning and FXTC/faucet/escrow implementation remain with TV3's C-TOKEN/C-FAUCET/C-ESCROW scope. No dependency was installed or selected on TV3's behalf. Public-network deployment and production runtime activation were not attempted.

## Next unblocking inputs

1. TV3 publishes the accepted ABI/security manifest (C01A), followed by the deployment contract/manifest needed for A02C (C01B), including compatible pinned compiler, Foundry and OpenZeppelin versions.
2. TV2/TV3 publish the accepted persistence, action, signer and event boundaries needed for A-RELAY/A-IDX; TV2–TV5 deliver the contracts required for later runtime/composition work.
3. Phase 2 owners finish and record the relevant accepted implementation and evidence before the A-BASE ledger is treated as a complete baseline or the downstream integration gates are evaluated.

**Decisions required from TV1 for this ledger:** NONE. Missing ABI, deployment, persistence and runtime definitions are owner dependencies to deliver, not values to infer.
