# Pull Request — GPU Resource Marketplace

> Follow [Team Contribution Rules](../docs/development/team-contribution-rules.md) and [Change Control](../docs/development/change-control.md). Use the review policy currently effective for this PR; an applicable Phase 3 MVP PR follows [§11](../docs/development/team-contribution-rules.md#11-phase-3-review-policy). GitHub branch-protection and external requirements remain separate and must not be bypassed.

## 1. Task and purpose

- **Task / issue / assignment ID:**
- **Phase 3 Delivery ID (if applicable):**
- **Applicable legacy task IDs (if any):**
- **Author / owning module:**
- **Change class:** L0 / L1 / L2 / L3 (justify high-risk or design-changing classification)
- **Goal — Mục tiêu:**
- **Change summary — Sửa những gì:**
- **Explicitly out of scope:**

## 2. Traceability and approval

- **FR/NFR / use case IDs:**
- **ADR / Database / API / Module Design references:**
- **Test Design IDs:**
- **Prior approval / decision record (mandatory for L2/L3):** approver, date, CR / link
- **Any added table, service, role, dependency or contract?** No / Yes — approved link:

## 3. Changes and risks

- **Changed paths:**
- **Behavior change vs refactor/docs only:**
- **Authorization, data exposure, secrets, concurrency, signatures, retention impact:**
- **Database migration/config or compatibility impact:** N/A / Explain
- **Safe rollback / recovery approach:**

## 4. Actual verification (not anticipated)

| Test ID / check | Environment / exact command | Actual result (`PASS`, `FAIL`, `BLOCKED`, `ERROR`, `NOT_RUN`) | Evidence / log |
|---|---|---|---|
| | | | |

- **Tests intentionally NOT_RUN and why:**
- **Known failures and unresolved blockers:**
- **Docs updated / linked prerequisite design PR:**

## 5. Author checklist

- [ ] Branch created from current `main`; no direct changes pushed to `main`.
- [ ] PR changes only the assigned task; commit/PR title uses `type(scope): summary`.
- [ ] Staged diff reviewed, `git diff --check` reviewed, no unrelated files or real secrets.
- [ ] Approved FR/NFR/ADR and Database/API contracts are preserved; L2/L3 approval linked if needed.
- [ ] Relevant tests actually run, with exact results; no `NOT_RUN` test labelled `PASS`.
- [ ] Sensitive data/role checks, FIFO/locks, signed evidence, reputation and retention assessed or marked N/A with reason.
- [ ] Changed interfaces or behavior have synchronized approved Markdown documentation.
- [ ] Deployment/migration/rollback implications documented when applicable.

## 6. Reviewer and merge gate

> **Phase 3 MVP:** after the policy is effective and this PR is covered by any required transition decision, record the §11 technical review at the exact HEAD. It replaces only the routine reviewer-count and blanket renewal rules; all other gates remain.

- [ ] Review evidence meets the currently applicable policy: §11 exact-HEAD, risk-based technical review only if effective and this PR is covered; otherwise use the baseline independent human reviewer count.
- [ ] No PR author self-reviewed, self-approved or self-merged. Agent-assisted evidence is labelled and is never called independent human approval.
- [ ] Required discussions resolved; no unresolved blocking finding, secret leak or failing required test.
- [ ] CI status checks passed where configured, or absence/blocker is explicitly recorded.
- [ ] A maintainer with merge permission performs the final landing decision and merge after all gates pass. For a TV1-authored PR, this maintainer is eligible, independent and not TV1.
