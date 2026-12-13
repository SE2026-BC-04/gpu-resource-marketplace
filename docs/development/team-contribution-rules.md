# GPU Resource Marketplace — Team Contribution & Git Workflow Rules

**Version:** 1.1 — proposed 2026-10-24; effective if merged<br>
**Owner:** Team leader, SE2026-T23<br>
**Applies to:** all team members and AI coding/review agents; Markdown, app code, database, tests, configuration and workflow changes.<br>
**Status:** Proposed amendment to approved v1.0. Version 1.0 remains effective on `main` until this PR is approved and merged. This document sets the human team process; GitHub enforcement requires separate repository settings.

## 1. Goal and precedence

**Goal:** every modification must be traceable, reviewable, reversible and compatible with the accepted GPU Marketplace design. The repository is the shared truth, not an individual developer's local copy.

Read the relevant source documents before editing:

| Concern | Source of truth |
|---|---|
| Approved MVP scope and business behavior | [SRS](../requirements.md), [FR](../functional-requirements.md), [NFR](../non-functional-requirements.md) |
| Architecture, trust boundaries, technology | [System Architecture](../architecture/system-architecture.md), [ADR-001..008](../architecture/decisions/ADR-001-modular-monolith.md) |
| PostgreSQL 18 tables / locking / transactions | [Database Design](../design/database-design.md) |
| HTTP contracts, JWT, internal dispatch, DTOs | [API Contract](../design/api-contract.md) |
| Modules / ownership | [Module Design](../design/module-design.md) |
| Test obligations / IDs | [Test Design](../design/test-design.md) |
| Team process and changes | This file and [Change Control](change-control.md) |

**Precedence:** approved requirements and accepted ADRs > approved detailed designs > contribution/coding rules > task-specific instructions. If documents conflict, **stop and request a recorded decision**; never adjust an accepted requirement just to make code pass.

**Scope freeze:** real MVP is deterministic GPU simulation, 736 benchmark VUs (552 Client, 147 Worker, 37 Admin), 23-day normal retention, half-open 168-hour dispute filing, and 18-hour initial change-request response target. AD-090's assignment-only variant is not this product. Approved API user token: HS256 JWT, 900s, in-memory browser storage; login is trimmed but case-sensitive; dispatch `simulation_input` only admits `{ "workload_profile": "demo-v1" }`. Confirm the corresponding API design has been synchronized to `main` before coding.

## 2. Roles and authority

| Actor | Allowed responsibility | Must not do |
|---|---|---|
| Task author | Implement assigned scope on a topic branch; commit, test, document, respond to review | Review or merge own PR, self-approve, silently change requirements or other modules |
| Independent reviewer | Inspect full changed diff, design compatibility, tests, security and failures; record acceptance with a submitted GitHub review or explicit PR comment | Review own PR, rubber-stamp without reading, overlook blocking FAIL |
| Domain reviewer (as assigned) | Review relevant DB/API/Manager/Simulator/security boundaries | Change another domain's accepted contract without cross-owner review |
| Team leader / delegated maintainer | Coordinate work, record decisions; may merge only when the account has GitHub merge permission and all required gates pass | Bypass review/CI gates, self-approve or self-merge |
| Codex / automation | Propose changes and review against `AGENTS.md` and approved docs | Push/merge/change settings autonomously; count as required independent human review |

**Baseline review evidence:** Until [§11](#11-phase-3-review-policy) is effective and applies to a Phase 3 MVP PR, L0/L1 changes require one independent human reviewer and L2/L3 changes require two. A reviewer may record approval with GitHub `Approve` or an explicit approval comment after reviewing the current diff; authors never review, approve or merge their own PR. A new commit renews confirmation under this baseline. Agent-assisted or automated evidence is not a human review or approval. If GitHub branch protection requires submitted approvals, that gate remains separate and must not be bypassed. Review confirmation does not replace a prior L2/L3 team-lead or stakeholder decision. For Phase 3 MVP PRs covered by effective §11, that section replaces only the reviewer-count and review-renewal rules; all other gates remain.

## 3. Before a change: task assignment and scope

- Every task must have a unique issue/task reference **or** a traceable team-lead assignment recorded in the PR; clarify acceptance criteria and owning module/process before beginning.
- State **Mục tiêu**, **Quy trình thực hiện**, changed paths, dependencies, affected requirement/ADR/design IDs, and tests necessary to accept the slice.
- Declare whether work is **docs-only**, **implementation**, **test-only**, **bug fix**, or **design change**. A docs-only task cannot quietly introduce code/config or change product behavior.
- Avoid overlapping edits to one interface/schema across branches; the team leader coordinates ownership. Coordinate risky schema/contract modifications before coding them.
- Coding begins only after **explicit sprint authorization**; approved docs and rules do not grant blanket authorization to implement the entire MVP.

## 4. Branch policy

| Branch | Purpose | Rule |
|---|---|---|
| `main` | Stable integrated baseline | **PR-only**; no normal direct push, no force push, no deletion |
| `feat/<task>-<slug>` | Approved new behavior | Must be within an assigned MVP slice |
| `fix/<task>-<slug>` | Correct a defect | Include regression test unless reason recorded |
| `docs/<task>-<slug>` | Markdown changes | Must disclose if behavior/ADR contract is changed |
| `test/<task>-<slug>` | Test-only work | Do not silently weaken accepted assertions |
| `refactor/<task>-<slug>` | Non-behavioral restructuring | Behavior/API/data must remain unchanged; show regression evidence |
| `chore/<task>-<slug>` | Build, tooling or maintenance | No unapproved infrastructure/dependency additions |
| `hotfix/<task>-<slug>` | Urgent correction | Still requires PR, focused test, independent approval and rollback plan |

Use lowercase ASCII letters/digits/hyphens in branch suffixes; `<task>` may be a short issue number or descriptive key if no tracker ID exists (e.g. `docs/api-contract-sync`). Branch from the latest `main`; do not share a personal feature branch among unrelated tasks. Delete integrated topic branches when no longer needed. Never amend or force-push someone else's published branch without the author's consent.

**Phase 3 MVP branch rule:** after this policy takes effect, delivery branches follow the single format in [§11.5](#11.5-phase-3-mvp-branch-naming). Put the Delivery ID and any legacy task IDs in the PR description. Existing branches need not be renamed; governance and cross-cutting work without a delivery ID may use a descriptive task key.

**Safe start (examples, not commands to run before authorization):**

```bash
git switch main
git pull --ff-only origin main
git switch -c docs/api-contract-sync
```

## 5. Commit policy (mandatory)

1. One commit should represent **one coherent intent**, be buildable/testable when the relevant code exists, and exclude temporary debug code or unrelated refactoring. A series of small commits inside one PR is fine.
2. Use **Conventional Commits**: `type(scope): summary` (lowercase type; imperative, concise message). Allowed types: `feat`, `fix`, `docs`, `test`, `refactor`, `perf`, `chore`, `build`, `ci`, `revert`. Scopes such as `api`, `auth`, `listings`, `jobs`, `scheduler`, `manager`, `simulator`, `db`, `disputes`, `reputation`, `frontend`, `adr` are guidance, not new modules.
3. Examples: `docs(api): accept jwt profile`; `feat(auth): validate current user role`; `fix(scheduler): stop at blocked fifo head`; `test(db): cover concurrent allocation`; `refactor(api): extract validation adapter`. **Never use misleading messages** such as `feat: complete system` for a documentation draft.
4. Before each commit inspect **what will actually be committed**:

```bash
git status
git diff --check
git diff
git add <intended-paths>
git diff --cached
git commit -m "docs(api): record approved login rules"
```

5. No passwords, `.env` secrets, access tokens, private Ed25519 keys, database dumps with user records, hidden simulation oracle, unrelated binaries/build outputs, caches or temporary files. Never bypass `.gitignore` to add sensitive data. If a secret is committed, stop and report it immediately for rotation/containment; simply deleting a later commit is not enough.
6. Do not manufacture `PASS` results in commit messages, logs or PRs. `NOT_RUN` and `BLOCKED` are explicit statuses. Keep exact reproducible commands/evidence when tests exist.
7. Do not rewrite public history, force-push to `main`, or squash away another contributor's authorship outside the approved merge workflow.

## 6. Pull Request (PR) is the unit of review

- **One PR = one task/feature or closely related fix.** Keep it reviewable; if too large, split by approved module or transaction boundary. Do not split a necessary atomic migration/contract update into incompatible main commits.
- PR title follows the same Conventional Commit format as commits, e.g. `docs(api): synchronize accepted v0.5`. Target `main`; link assigned task/issue, owning module, changed paths, FR/NFR/ADR/test IDs, scope exclusions and any design approvals.
- Complete [.github PR template](../../.github/pull_request_template.md), including the *actual* observed tests and `NOT_RUN` cases. If the PR changes an approved design, link its **prior** team-lead change decision.
- Include screenshots only when a visible UI change merits them; sensitive data must be removed. Reproduce bug fixes through a regression scenario (manual only if automated test is not yet possible and the reason is recorded).
- Agent-assisted review may be used as supporting technical evidence under [§11](#11-phase-3-review-policy), when effective and applicable. Label it agent-assisted; it is not independent human review or human approval. A reviewer may request Codex review where enabled, but it is advisory and does not replace the human decision-maker, enforced branch-protection approvals or required CI.
- A reviewer must assess the actual diff and business boundaries, not only green CI. Findings should identify the file/line, expected contract and practical fix. The author fixes findings in the **same PR**; re-review the changed and affected content. For PRs governed by the baseline policy, acceptance uses the required independent human confirmations. For Phase 3 MVP, record the substantive risk-based technical review at the exact HEAD as described in [§11](#11-phase-3-review-policy); agent-assisted evidence is labeled and never represented as human approval.
- **Default merge approach:** `Squash and merge` is recommended with a clear Conventional Commit PR title; preserve appropriate co-authorship credit. A maintainer with merge permission may land a PR only after its applicable review evidence, CI and all other gates pass. Authors must never review or merge their own PR. For a TV1-authored PR, an eligible independent maintainer other than TV1 must review, make the landing decision and merge; if none is available, keep the PR on HOLD.

### Do not merge if any applies

- The applicable review evidence is missing, a blocking finding remains unresolved, or accepted evidence no longer covers the changed or affected content. For Phase 3 MVP, requirements are as defined in [§11](#11-phase-3-review-policy).
- The change contradicts an accepted FR/NFR/ADR/Database/API design, or a required L2/L3 design decision has not been approved.
- A relevant P0 integrity/security/regression test is **FAIL** or **NOT_RUN without an expressly accepted blocker**. Do not weaken assertions or bypass checks to force green CI.
- New secrets are exposed, authorization allows cross-account reads, Simulator receives DB/oracle access, signed bytes are silently changed, FIFO/capacity/retention invariants are weakened, or the PR introduces unauthorized scope.
- Migration, dependency/config or breaking wire/schema change has no documented compatibility, safe rollout/recovery path and relevant verification plan.

**Design-stage exception:** docs-only PRs have no application tests to execute. Mark functional tests `NOT_RUN` and perform document consistency/link reviews; do **not** claim application PASS. An early authorized foundation PR may have partial test infrastructure, but any unavailable required safety test must be disclosed and its acceptance must be explicitly decided before merge.

## 7. Mandatory project-specific change checks

| Changed area | Minimum design/test questions |
|---|---|
| DB schema, Jobs, scheduling | Still exactly 18 approved tables? Listing-before-Job locks? True per-Listing `enqueue_seq` FIFO and zero over-allocation? `DBP`, `DBTX` test cases? |
| API & JWT | Exact `/api/v1` DTO/status/role/ownership? HS256 900s, memory-only browser? No session/refresh? `API-AUTH`, `API-JOB`, `API-COM` cases? |
| Internal HTTP & Simulator | Only Outbox/Inbox + scoped service Bearers? Simulator no DB/oracle? `202` is not signature verification? `COM`, `RT`, `API-INT` cases? |
| Signed Result V1 | Exact 11-field schema/JCS/Ed25519 and immutable original evidence? `WIRE`, `SIG`, `ENUM` vectors? |
| Dispute & Reputation | Strict half-open 7-day filing, one dispute/job, deterministic resolution and exactly-once net correction? |
| Retention & audit | 23-day per-job terminal/audit-event TTL; OPEN hold and warning/CRITICAL/retry/cleanup rules unchanged? |
| Frontend, reports | Role-scoped data projection, no secret/oracle/JWT storage leaks; no direct Browser -> DB/Manager/Simulator? |
| Configuration/build | ADR-008 versions and pinned lockfiles, no unapproved broker/service, secrets excluded; only accepted Compose topology? |

A changed API/DB/ADR contract requires synchronized documentation **in the same approved design-change PR or an explicitly linked prerequisite PR**. Test IDs are defined by approved [Test Design](../design/test-design.md); do not invent claimed coverage metrics or performance success for 736 VUs.

## 8. Review, conflict, rollback and incident procedure

- When reviews disagree, record disputed requirement/section and invite the owning domain reviewer and team leader to resolve it. **Do not merge while normative policy is disputed.**
- When `main` moves, use `git fetch` then a normal merge/rebase strategy agreed with teammates; do not overwrite teammates' committed changes or resolve merge conflicts by discarding behavior blindly. Re-run affected tests after resolution.
- For a failed merged change, stop downstream dependent merges, open an incident/bug task, notify team leader, and propose a **revert PR** or reviewed correction. Do not rewrite `main` history. Document affected data/migration and whether recovery is safe.
- For a discovered credential leak: immediately alert team leader, revoke/rotate exposed credentials and investigate artifact/history exposure; do not merely redact the latest version and declare the leak fixed.
- If a task needs an unapproved change, follow [Change Control](change-control.md) *before* modifying implementation or accepted normative docs.

## 9. Making rules actually enforceable in GitHub

Markdown is **team policy, not an automatic permission barrier**. The reviewer counts recommended below do not apply to Phase 3 MVP pull requests ([§11](#11-phase-3-review-policy)); this changes no existing GitHub setting. A repository admin/owner should separately enable a GitHub **branch ruleset** for `main` (Settings → Rules → Rulesets, if accessible):

1. Require a Pull Request before merging. The review evidence required by team policy depends on the work's phase and whether the Phase 3 policy is effective; this Markdown does not change rulesets or satisfy any GitHub-required submitted approval. Dismiss/refresh stale reviews as configured.
2. Block force pushes and deletions of `main`; prevent normal direct-push bypass and limit who may bypass, if allowed by the organization's plan/permissions.
3. Require conversation resolution and, **when CI workflows actually exist**, require the agreed status checks to pass. Do not configure imaginary check names before workflows exist.
4. Enforce the review requirements configured by an authorized repository admin. The Phase 3 MVP policy changes only the team's review-evidence rule after it becomes effective; it does not disable, satisfy or authorize bypass of any branch rule requiring submitted approvals. Only an authorized repository admin may change rulesets.
5. Verify the ruleset with a harmless docs-only PR. The rules are not considered technically enforced until GitHub Settings confirms they are active.

**No GitHub settings are changed by the presence of this Markdown file.** A protected `main` rule and authorized merge permissions must be configured separately by an authorized repository admin.

## 10. Approval and versioning of this policy

**Approval record:** The project owner approved v1.0 on 2026-10-20. The v1.1 amendment proposed on 2026-10-24 changes the accepted form of human review evidence and takes effect only when its PR is approved and merged. The separate Phase 3 MVP Review Policy v1.0 is recorded in §11 and takes effect only under §11.1. Communicate effective rules to all team members and designate reviewers/delegates without hard-coding personal identities. Future modifications go through a `docs/` PR and the change-control level corresponding to the affected rule; no member can silently relax their own review requirement.

## 11. Phase 3 review policy

This section is the single source for how Phase 3 MVP pull requests are reviewed and acknowledged. It is **Phase 3 MVP Review Policy v1.0**. TV1's direction is recorded in [DEC-P3-REVIEW-POLICY-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/220#issuecomment-7625569821), under the authority recorded in [DEC-P3-GOVERNANCE-AUTHORITY-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7624933167). The direction accepts the policy model but is not itself final approval of this text or an immediate effective date. This policy builds on [DEC-PHASE2-REVIEW-POLICY-02](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/60#issuecomment-7353883035) (recorded in [Phase 2 Final Acceptance](handoffs/phase2/PHASE2_FINAL_ACCEPTANCE.md)), which covers Phase 2 only.

### 11.1 Scope and effect

- Applies to Phase 3 MVP pull requests. Phase 1/2 work and legacy Jobs keep their approved baseline.
- This v1.0 takes effect only after #220 satisfies the review, approval and CI requirements in force at that time and is merged. It does not approve or satisfy its own review gate retroactively.
- For a Phase 3 MVP PR already open when this policy takes effect, the previous rules continue unless one centralized TV1 transition decision on [Issue #189](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189) lists that exact PR as covered. The transition decision should name the pre-existing PRs; no duplicate administrative comment is required on each one. #220 itself is excluded.
- The transition decision and this policy preserve each PR's technical findings, security/owner confirmations, HOLDs and dependencies, required L2/L3 decisions, exact-head CI, branch-protection and external/course requirements. Listing a PR does not approve it, clear a finding, grant an ACK, or satisfy any gate.
- For covered PRs, this section replaces only the per-level human reviewer count and blanket renewal of all earlier acceptance after every new commit (§§2, 6 and 9 and matching statements elsewhere). Review changed and affected content as §11.2 requires; all other rules stay.

### 11.2 Technical review

For Phase 3 MVP PRs covered by §11.1, fixed one/two independent human-review rounds are not required. Every such PR still needs a substantive technical review before merge, with depth proportionate to its change class and actual risk.

- The reviewer is TV1 or an owner designated by TV1, never the author. TV1 may designate more than one when the risk spans several owners' domains.
- The reviewer checks the actual diff at an exact HEAD, the CI results for that HEAD, and the affected contracts and security invariants. For L2/L3 this includes compatibility, failure and negative cases, and the linked prior change decision.
- The result is recorded in a PR comment or a GitHub review that states the reviewed HEAD SHA, scope, findings and verdict. Blocking P0/P1/P2 findings are resolved and P3 notes classified before merge.
- Agent-assisted review is allowed as technical evidence when TV1 or the designated owner records it as above and labels it agent-assisted. Never call it a human review or human approval if no person read the code. An automated comment on its own does not count.
- After a new commit, the reviewer checks the changes since the reviewed HEAD and records the new HEAD. Content that did not change and is not affected by those changes is not reviewed again.

### 11.3 Affected-owner confirmation (ACK)

- An ACK is required only when a change alters a contract or dependency that another owner owns or relies on (for example schema, API/ABI, port, signed wire, permissions, configuration, test oracle or relied-upon behavior). No ACK is requested from unaffected owners, and no ceremonial or repeated ACK is requested.
- An ACK already given stays valid while the content it covers is unchanged. Do not ask for it again.
- A new commit invalidates an ACK only for the covered content it actually changes. Compare the acknowledged HEAD with the new HEAD (`git diff <acked-head> <new-head>`, which includes changes brought in from `main`): if the diff touches an acknowledged file or changes an acknowledged contract, including indirectly through another file, ask the affected owner to confirm that part. Otherwise the ACK carries forward; record both SHAs in the PR. If it is unclear, treat the contract as changed.
- Silence is not consent, and nobody confirms on another owner's behalf.
- [Inter-phase change control](interphase-change-control.md) still applies: `CONFIRMED_IMPACT` still needs its `XPH-…` impact record and confirmation from the source owner and each affected consumer owner before merge. Only the re-confirmation rule above changes.

### 11.4 What does not change

- Authors never review, approve or merge their own pull request. For a TV1-authored PR, an eligible independent maintainer other than TV1 must review the exact candidate, make the landing decision and perform the merge after all gates pass. If no maintainer meets both reviewer eligibility and merge authorization, the PR remains on HOLD.
- CI evidence must be for the exact HEAD and compatible with the base being merged into. All enforced branch protection, including the required status check `Required technical quality gate`, stays and is never bypassed. External or course requirements stay binding.
- Security invariants ([Change Control §4](change-control.md#4-protected-invariants-changes-always-require-escalation)) and the checks in §7 are unchanged.
- Change-control authority and the L0–L3 definitions are unchanged: L2 still needs team-lead approval before implementation, and L3 still needs an explicit decision from the authorized stakeholder/owner. A technical review or an ACK never replaces that decision.
- `NOT_RUN` is never `PASS`, and every HOLD or activation gate currently in force remains.

### 11.5 Phase 3 MVP branch naming

After this policy takes effect, use one branch format: `<type>/p3-<delivery-id>[-<slice>]`, with a lower-case delivery ID and an optional short slice. Examples: `feat/p3-b-store-foundation`, `feat/p3-c-token`, `feat/p3-d-quote`, and `feat/p3-e-attach`. The PR description records its Delivery ID and any applicable legacy task IDs. Existing branches do not need renaming. Governance and cross-cutting work without a delivery ID may use a descriptive task key.
