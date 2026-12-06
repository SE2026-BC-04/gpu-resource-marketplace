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
| main baseline at snapshot | 3235775ffd314bac066f9f484d2e90b3fd0396b3 | 9fa306c3fba618010a1178bde42325ee8fb383cf | Latest observed main; merge of #135 |
| Selected Phase 3 MVP package | docs/phase3-mvp at 3fb6bcbde5f499303be0c9bdb7eec1cef23242c8 | 4e733f70044ba27046dbf3a5472f89fbe130c01e | MVP v0.2 README and TV1–TV5 handoffs; six documentation files ahead of its merge-base |
| Extended reference | PR #95 at 752aa307357312ae92324584cfef30d7e3f7c9e0 | Reference only | Not modified or merged for this task |

Branch provenance: the implementation branch was created from main 787401cd25efcdcee6e00f95502282cf920b4899 (tree 99c4bdce1a1232f781b734d330a20cd8d9f5c8f6), incorporated #139 main ac52a359af6f83b9e8b7a3c143a19a67144d88ca via ordinary merge f92b5ae9cc13cc286522604e212adf4b5dede7c5 (parents 180f8336170fd120c5c11fadb3685127351ca9b9 and ac52a359af6f83b9e8b7a3c143a19a67144d88ca), then incorporated current main 3235775ffd314bac066f9f484d2e90b3fd0396b3 via ordinary merge 1178cd3000298acc03a2246d1f536b483c71365f (parents 8e7d4fde6da52f7a65f1ddf489555d0695705914 and 3235775ffd314bac066f9f484d2e90b3fd0396b3). The selected MVP package assigns A-BASE to TV1 as a no-code evidence ledger with no hard predecessor. TV1's user instruction authorizes only the presently independent preparation slice.

## Available Phase 2 evidence

| Evidence | Result | Boundary |
|---|---|---|
| Compose CI/CD for exact latest-main revision | [Run #47069430426](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/47069430426) — 9 applicable jobs succeeded; 2 publish/deploy jobs skipped; backend/PostgreSQL: 4,039 passed, 5 xfailed, 812 warnings | General current-main CI evidence only; not Phase 3 acceptance and not proof that all Phase 2 tasks are closed |
| Included job groups | Backend/PostgreSQL; Simulator; frontend test/typecheck/build; source/lock/Compose validation; PowerShell setup regression; five-service Compose smoke/image build; image restore/provenance; required technical quality gate | Main workflow job records report success. No Phase 3-specific test was added or executed by this documentation-only slice. |
| Phase 2 completion | IN_PROGRESS / not established by this ledger | #111 remains Draft. PR #135 added P2B-MIG-05 Manager revision-read migration and PostgreSQL tests. PR #139 adds the TV2 Gate B fence design to main, but the design itself states Gate B is PROPOSED, code/activation HOLD, and focused TV1 acceptance pending. |

PR #139 also adds an ADR-006 settlement-fence addendum marked design direction, not implemented. Its Gate B proposal authorizes no code, migration, grants, roles or trigger changes and reports all Gate B tests NOT_RUN. This ledger records that status only; it does not accept the proposal or change another owner's design. PR #135's P2B-MIG-05 migration and PostgreSQL test are part of latest main; CI #47069430426 passed the Backend/PostgreSQL suite (4,039 passed, 5 xfailed). This does not establish full Phase 2 closure or Phase 3 acceptance.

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
