# P3A-01A — TV1 Phase 2 Baseline Evidence Ledger

- **Snapshot date:** 2026-12-10 (Asia/Saigon)
- **Task:** A-BASE / P3A-01A — Phase 2 baseline evidence ledger
- **Owner:** TV1
- **Status:** PARTIAL — #111 is merged and its exact-main CI is green; Phase 2 acceptance, recovery/FEN closure, and the owner baseline dispositions needed for G-RC2 remain incomplete.

## Scope and authority

This L0 ledger records source, CI, and owner-reported evidence. It does not accept Phase 2, declare P3A-ACC-01 or PERF-736-V1 passed, change an accepted contract, authorize production parameters/runtime activation, or make a landing decision. The selected Phase 3 MVP remains the lean package in the main README; PR #95 is an extended reference only.

This PR changes only this Markdown file. No application, backend, migration, grants, workflow, production configuration, runtime, or acceptance-matrix files are changed. No persistent or production database was queried or modified.

## Exact source revisions and evidence

| Item | Exact revision / status | Evidence and boundary |
|---|---|---|
| Latest main | `3ea983c73acbda77371393ab725a88c34c206d8c`; tree `88d9d7b1cb4f169e3b8af21fdb78156ada78add7` | Fetched from origin. This is the ordinary merge commit for #111; parents are pre-merge main `f25315373a7589388264d4ff6415b66c40d01912` and #111 head `a57645089c2f5ba01ae4018d0ad951f6198386b5`. The merge tree equals the #111 source tree. |
| PR #111 | **MERGED** | Source head `a57645089c2f5ba01ae4018d0ad951f6198386b5`, tree `88d9d7b1cb4f169e3b8af21fdb78156ada78add7`; merge commit is latest main above. Current GitHub PR state supersedes its older pre-merge OPEN/Draft/HOLD description. |
| Lean MVP baseline | #188 merge `f780c28675357fdc6fbe059232fc697a5971f6c4` | `docs/architecture/phases/phase3-mvp/README.md`; selected package, PR #95 remains reference only. |
| Shared Definition of Done | #190 merge 2933f9ac19be473eaab2a6ae12828f367cea762b | docs/architecture/phases/phase3-mvp/DEFINITION_OF_DONE.md; evidence discipline only, merge does not accept deliveries. |
| Post-merge full CI | [Run #48447721068](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/48447721068) — **SUCCESS** | Push workflow tested source and tested commit `3ea983c73acbda77371393ab725a88c34c206d8c`, tree `88d9d7b1cb4f169e3b8af21fdb78156ada78add7`. Backend/PostgreSQL shards, Simulator, frontend, five-service Compose smoke/image build, image restore, and required technical quality gate succeeded. TV5 reports the provisioned-signer Manager→Backend finalization E2E in this run. Policy-inapplicable Fast/release/publish/deploy jobs were skipped. This is main evidence, not a new post-documentation-commit #142 CI result. |
| PR #142 branch sync | Merge `c75c75c467b996a6ee5b4ad77f34a23738b80625`; tree `e5a512f7a6b2d1672a6bf171f8a19730690da902` | Ordinary `ort` merge of prior #142 head `3cc1586bb7413353ba30a0cb5d6937550ab5fac3` and latest main `3ea983c73acbda77371393ab725a88c34c206d8c`. Latest main is an ancestor; no rebase, reset, or force-push. At this sync point the only branch-specific path is this ledger. |
| PR #142 fresh full CI | [Run #48506105232](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/48506105232) — **SUCCESS**, 8m57s | Triggered on source commit `1601dacb5de8ea6dcf48c77ee4afff2b9d60b837`, tree `95507f360f573c50d34c27bbb8143c4f1eaad042`, with base `3ea983c73acbda77371393ab725a88c34c206d8c` / tree `88d9d7b1cb4f169e3b8af21fdb78156ada78add7`. CI reports tested merge commit `7fe5cce8859731e60c2501e85603082029fb3bf0` and tested tree `95507f360f573c50d34c27bbb8143c4f1eaad042`; 12 checks succeeded, including four backend/PostgreSQL shards, Compose smoke/image build, frontend, Simulator, PowerShell, image restore, and required technical quality gate; five policy/draft jobs were skipped. This run predates the follow-up ledger-only commit below and does not claim to test that later commit. |
| Phase 3 tracker | [Issue #189](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189) — OPEN | The TV1 2026-12-10 direction keeps the 46 delivery units and gates unchanged and says #111 merge does not itself close G-RC2/A-BASE. TV5's latest E-BASE report is recorded below. |
| Phase 2 closeout tracker | [Issue #159](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/159) — OPEN | Contains owner handoffs and unresolved runtime, recovery, Gate B, GA-6, and FEN evidence. It is not closed. |
| Lean MVP baseline | Main Phase 3 MVP README / shared DoD | #188 and #190 are merged. PR #95 remains reference only; no contract or business acceptance was changed here. |

## R142-01..06 — reconciliation disposition

| Finding | Reconciled evidence | Disposition |
|---|---|---|
| R142-01 — latest main and branch sync | main is `3ea983c` / tree `88d9d7b`; #142 contains it through ordinary merge `c75c75c` / tree `e5a512f`. | PASS — ancestry preserved; no force-push. |
| R142-02 — selected Phase 3 plan | Lean MVP README and shared DoD are merged; #189 is the single 46-unit tracker; #95 remains reference only. | PASS — no scope or contract change. |
| R142-03 — current main and PR CI | Exact-main run #48447721068 succeeded on `3ea983c` / `88d9d7b`; fresh PR run #48506105232 succeeded on tested merge `7fe5cce` / tree `95507f3`, including the required quality gate. | PASS for the recorded source trees and regression checks; not integrated Phase 2 acceptance. |
| R142-04 — Phase 2 source and Manager composition | Source on current main includes the merged DB/UoW, Outbox/Inbox, allocation, trusted-read/deadline, readiness/finalization, signer, repair, purge, and worker-fence work. The current Manager composition and its boundaries are summarized below. | LANDED source; component/source landing does not establish all runtime paths or acceptance. |
| R142-05 — #111 status and CI | #111 is MERGED at source head `a576450`, by main merge `3ea983c`; post-merge full CI #48447721068 is SUCCESS on the exact main merge tree. | RESOLVED stale status: #111 is not OPEN/Draft. Its merge and green CI still do not close Phase 2. |
| R142-06 — remaining acceptance | #159 remains open. TV1-T01..T02 are NOT_RUN; TV1-T03..T16 are BLOCKED in the existing acceptance matrix. Gate A/B, full runtime/recovery/FEN evidence, and PERF-736-V1 remain outstanding. | BLOCKED for closure; A-BASE remains PARTIAL. |

## Merged Phase 2 source, migration head, grants, and Manager composition

### Database source and grant boundary

The source migration chain is linear from `0001_phase1b_baseline` through `0015_job_purge`; the current Alembic source head is `0015_job_purge`, whose parent is `0014_gate_b_recovery`. This identifies the repository migration head, not a claim that any persistent deployment is at that revision.

Relevant source-defined role/grant deltas include:

- `0002_phase1b_grants` and `0007_phase2b_r2_grants`: separate API and Manager group/login privileges and the R2 grant matrix.
- `0012_key_provisioning_grants` and `0013_worker_security_hold`: a dedicated provisioning group, plus scoped Manager read and provisioning write columns for the Worker hold fence.
- `0014_gate_b_recovery`: separate recovery owner/approver/executor roles and recovery functions. Bounds default disabled; source does not grant personal recovery memberships or authorize a recovery/lift.
- `0015_job_purge`: a dedicated NOLOGIN purge group with scoped reads, row-lock-only column updates, and DELETE on Jobs; it does not create the purge login or grant privileges to PUBLIC. The migration's own authorization notes require explicit review before applying it to a deployment.

The successful main CI includes disposable PostgreSQL shards and migration/role tests. That is ephemeral test evidence; no production grant application, production role membership, or live database revision is claimed.

### Provider contracts and Manager wiring

The merged source contains the Phase 2 providers and narrow contracts for database admission/UoW cleanup ownership, Scheduler/allocation, fenced Outbox claim/dispatch/settlement and D-19 repair, Inbox ingress and trusted verification reads, Finalization/deadline fallback, signer readiness, and retention purge. Main also includes Worker security-hold/fence and Gate B source. These pieces are present on the exact #111 merge tree; isolated provider tests or a merge alone are not end-to-end acceptance.

In `backend/src/gpu_marketplace/manager/composition.py`, `AdmissionManagerComposition` requires factories for the complete Manager group set and builds the Scheduler, Outbox, and Inbox/Finalization/deadline runners against shared `ManagerOwnedResources`. The resource owner exposes the real signer-readiness and purge factories, Outbox repair owner, operation-bound cleanup reporting, and ordered outcome-owner drain. The Simulator Outbox factory uses the fenced locate/claim contract and explicit byte/scan/time limits; there is no managed fallback to the legacy one-transaction claim. The Manager service remains fail-closed when required composition is absent.

This is source-level composition evidence. Runtime budgets, service tokens, signer provisioning, deployment role membership, startup against a prepared environment, recovery authorization, and activation are not inferred from it.

## Owner baseline reports — source landing vs scoped verification vs acceptance

| Baseline | Published owner evidence | Current disposition |
|---|---|---|
| B-BASE / TV2 | Current source migration head and grants are recorded above. Main CI #48447721068 passed its disposable PostgreSQL shards and required quality gate. The current #189 TV1 direction asks TV2 to close B-BASE against the actual baseline; no newer explicit B-BASE owner acceptance/closure report was found in #189/#159. | Source and CI evidence recorded; B-BASE remains unaccepted/pending TV1 verification. The CI does not replace the owner role-matrix and exact-baseline disposition. |
| D-BASE / TV4 | TV4's #189 report (2026-12-08) says the Phase 2 Scheduler/Listings regression still awaited acceptance on the integrated baseline and that native PostgreSQL evidence was NOT_RUN in that report. Its isolated Listings/UI tests and PR #181 are Phase 3 UI evidence, not D-BASE acceptance. | No newer D-BASE acceptance report found. Keep D-BASE pending; generic main CI and isolated UI tests do not substitute for the required FIFO/capacity/PAUSED/hold and native integrated evidence. |
| E-BASE / TV5 | TV5's latest #189 report (2026-12-10) verified main `3ea983c` / tree `88d9d7b`; locked local Simulator suite 665 passed, Manager composition/finalization/UoW regressions 63 passed, and Attempt Cache + Signed Result V1 focused regressions 105 passed. An initial async/thread stall did not reproduce: the exact composition test passed on rerun and the full Simulator suite passed. Exact-main CI #48447721068 succeeded and included the provisioned-signer Manager→Backend Finalization E2E. | Strong source/regression and scoped integration evidence; TV5 explicitly leaves E-BASE pending TV1 verification. It is not full T16 or Phase 2 acceptance. PERF-736 was not rerun. |

## Remaining Phase 2 / A-BASE acceptance obligations

- **TV1-T01..T16:** preserve the existing matrix exactly: T01 and T02 are NOT_RUN; T03 through T16 are BLOCKED. #111/main CI provides useful component and scoped composed-run evidence, but no row is promoted to PASS here. In particular, T16 still requires the mandated disposable PostgreSQL + five-service HTTP/browser flow through Listing, Submit, Allocation, signed receipt, Finalization, and Job read on a compatible exact head.
- **T10 cold restart:** accepted D-16 Option B is a design decision only. A retained same-attempt cache may detect payload changes and return `409 EXECUTION_CONFLICT`; after cold restart/cache eviction the volatile DB-less Simulator does not promise that historical mismatch detection. Runtime behavior and T10 acceptance remain BLOCKED.
- **Runtime execution and recovery:** #111 supplies a merged Manager composition root and the #48447721068 scoped provisioned-signer finalization E2E. Full Scheduler→Simulator→signed callback→verification→Finalization acceptance, crash/restart and unknown-COMMIT recovery, and required process/HTTP/DB failure paths remain outstanding. Do not treat a provisioned-signer subflow or green CI as full T16.
- **Gate A / Gate B:** acceptance remains incomplete. Gate B migration source exists, but recovery bounds are disabled by default; no actual recovery/lift is authorized or evidenced. Durable GA-6 rejection remains HOLD.
- **FEN:** worker-fence source is present, but full fenced-domain/runtime acceptance is not established. N-13 rejection evidence remains blocked on the actual GA-6 reject path/provisioning writer; N-14 T1/T2 and full runtime FEN acceptance remain NOT_RUN until the actual paths and evidence exist. D05 evidence access and affected FINALIZE/REJECT recovery remain HOLD/KEEP-only.
- **PERF-736-V1:** Agent C's published benchmark-tooling checkpoint (reported at #159 as `2b7fa3c6`) is tooling evidence only. The six-run ADR-007 baseline campaign is NOT_RUN; no performance result is inferred and this task does not rerun it.
- **Tracker and release:** all 46 delivery-unit statuses and existing gates remain unchanged. P3A-ACC-01 and integrated Phase 3 acceptance remain NOT_RUN. No runtime activation, production parameter approval, recovery/lift, or deployment is authorized.

## Next evidence and TV1 action

1. TV1 records explicit B-BASE, D-BASE, and E-BASE dispositions only after reviewing their exact source/evidence; the current E-BASE report is ready for that review, while a B-BASE closure report and D-BASE integrated/native evidence are still missing.
2. Agent C's already-published runtime/performance work is reused. The remaining full exact-head execution, failure/restart/recovery, FEN, and PERF-736 obligations must be reported at their owning boundary; do not duplicate the benchmark run or runtime implementation.
3. TV1 closes #159 and accepts G-RC2/A-BASE only after the mandatory exact-baseline, integrated execution, recovery/FEN, and owner acceptance evidence is available. No new design decision is required for this ledger update.

**TV1 decision:** none required for this evidence-only update. A-BASE stays PARTIAL pending the evidence and acceptance above.
