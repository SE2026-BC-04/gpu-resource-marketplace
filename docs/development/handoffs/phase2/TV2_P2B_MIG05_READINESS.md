# TV2 P2B-MIG-05 — rollout readiness probe (preparation)

**Owner:** TV2 · **Coordination:** TV1 · **Date:** 2026-12-03
**Authorization:** `AUTHORIZE_TV2_PARALLEL_CODE`, P2B-MIG-05 row (TV1, PR #113 comment 7354827429): prepare the read-only readiness probe and tests against pinned R2; activate no loop, invent no new readiness contract.
**Status:** detection implemented and tested locally. `P2B-MIG-05` as a whole is **BLOCKED**: nothing gates application activation yet (see Q1 and Q2).

## 1. Source pins

| Item | Revision |
|---|---|
| Branch base (#113) | `88bb7f51f5902a31f28de9cac7661d4e5c6e75a9` |
| `main` | `7abbfe37e8a02f1971c562a60b6260667ad7a1ac` |
| #112 R2 | `63738c4cf7532ec209084106ad2cb8ac2b4303f7` |
| Composed dependency tree (merge of the three, before the files of this slice) | `158f69011aa6445d1d6970bbf1db03cf6d939258` |

Later heads seen on 2026-12-03 and **not** tested here: #112 `da30aea` (merges `main` `7abbfe3`; no change under `backend/migrations` relative to `63738c4`) and #113 `1dff8e1` (merges `main` and adds a documentation commit). Neither #112 nor #113 had landed.

## 2. Files

| File | Content |
|---|---|
| `backend/src/gpu_marketplace/common/rollout_readiness.py` | `probe_phase2_rollout(engine, script) -> RolloutReadiness` |
| `backend/tests/test_rollout_readiness.py` | no-database fail-closed behaviour |
| `backend/tests/test_rollout_readiness_postgres.py` | rollout states, drift cases, read-only evidence, runtime logins |
| this note | decisions needed, evidence |

No migration, grant, role, trigger, `unit_of_work.py` or Manager file is changed. Nothing calls the probe.

## 3. What the probe checks

It reports a list of problems; `ready` means the list is empty.

| Check | Source of the rule |
|---|---|
| `public.alembic_version` holds exactly `0007_phase2b_r2_grants`, and is readable | R2 pin; `MIGRATION_DEPENDENCIES.md` section 4 |
| every table named by the approved matrix exists | `PHASE1_API_GRANTS` and `R2_GRANTS` of revision `0007` |
| the four runtime roles exist and match their approved definition | `role_definition_problems` |
| effective privileges equal the matrix, plus the database and schema baseline | `run_privilege_check` of revision `0007` (includes `database_and_schema_problems`) |
| guards of `0003`, `0004`, `0005`, `0007`: present, enabled (`O`/`A`), expected timing, event and function, no `WHEN`, no column list, `SECURITY INVOKER`, pinned `search_path`, not executable by `PUBLIC`; session `session_replication_role` is `origin` | existing `D7_READY` gate; schema matrix 6.2; `GUARDS_TRIGGER_PLAN.md` |

The privilege matrix is not copied: the probe loads revision `0007` from the migration directory the caller passes in, so the runtime image needs `migrations/` and `alembic.ini` (the backend `Dockerfile` already copies both).

Read-only: one transaction, `SET TRANSACTION READ ONLY` as its first statement (also on an `AUTOCOMMIT` engine), always rolled back. Anything that cannot be verified is a problem. Database errors are reported by exception class only, without the driver message.

**Not checked** (a `ready` report says nothing about these): trigger function bodies, constraints, indexes, column types, per-role or per-database settings of other identities, and whether the repository migration graph has one head (`tools/verify_alembic_head.py`).

## 4. Decisions needed from TV1 (kept BLOCKED)

**Q1 — Which database identity runs the probe?** No runtime group or login has `SELECT` on `public.alembic_version`. Under `gpm_manager_app` (and `gpm_api_app`) every catalog check passes on a complete rollout and the only problem is `revision: public.alembic_version is not readable by <login>; the applied revision is unverified`. So a Manager using its own credentials can never get `ready`, and it must not use owner credentials. Options:
- A. Run the probe only as a deployment step with the migration identity; the Manager does not re-check. Gap: later drift is not seen at startup.
- B. A reviewed new revision grants `SELECT` on `alembic_version` to `gpm_manager_rw`; the expected matrix of the self-check changes with it. The Manager then verifies itself.
- C. Under a runtime identity, accept the catalog checks without the revision. This weakens the pin.

TV2 recommendation: B. It needs an approved grant change, which this slice does not make.

**Q2 — Where does the result gate activation?** `MIGRATION_DEPENDENCIES.md` section 4 and `Phase_2B_v1.3.md` call for a Phase 2 Manager preflight that leaves Phase 1 `/health/ready` unchanged. Open: the call site, whether it runs once at startup or repeatedly, whether a not-ready Manager exits or stays up with its Phase 2 groups blocked, and what it logs. One test only shows that the existing `run_manager(database_probe=...)` seam refuses to start on a not-ready report; that is not a proposed wiring.

**Q3 — Later revisions.** The probe requires exactly `0007`. Any later revision, including a Phase 3 one, blocks it until the pin and matrix are updated on purpose. Confirm.

**Q4 — Guard scope.** Confirm that the Phase 1 guards (`0003`–`0005`) belong to the mandatory set. Decide whether function bodies must be fingerprinted: a guard replaced with `CREATE OR REPLACE FUNCTION` that keeps the same attributes is currently reported ready.

**Q5 — Session settings.** `session_replication_role` is read for the probe's own session only. If the probe runs under another identity than the Manager (Q1 option A), a role-level override on a runtime login is not seen.

**Q6 — Budgets.** The probe sets no statement or lock timeout (`PENDING_PARAMS`); a concurrent migration holding `alembic_version` would make it wait. The caller's engine settings apply.

## 5. Possible shared change (not made)

`run_privilege_check` raises a `RuntimeError` worded for a migration run ("Phase 2B R2 refused ... nothing was changed") and truncates after 20 findings. The probe passes that text through. A list-returning function in the #112 revision, or a shared module, would give cleaner findings. This edits another change's file, so it is for TV1 to schedule.

## 6. Evidence

Local, Windows 11, disposable PostgreSQL `16.15` (`postgres:16.15-bookworm`, `127.0.0.1:55445`, timezone `Asia/Bangkok`) prepared as `backend/tests/db_safety.py` requires, `uv 0.11.28` (CI pins `0.13.4`), `uv sync --locked`.

| Run | Result |
|---|---|
| Baseline, composed dependency tree without this slice, full backend suite | 3304 passed, 20 failed |
| RED, probe module absent | collection `ModuleNotFoundError` |
| RED, stub that always reports ready: no-database tests | 3 failed, 2 passed |
| RED, same stub: PostgreSQL tests | 52 failed, 2 passed (the two cases that expect `ready`) |
| GREEN, both new files | 59 passed |
| Full backend suite with this slice | 3363 passed, 20 failed (+59 passed against the baseline; identical set of 20 failures) |

The 20 failures are the same with and without this slice:

- 2: `test_auth_session_browser_e2e.py::test_auth_session_in_a_real_browser_against_postgres_and_native_runtime_role` and `test_phase1_runtime_http_postgres_e2e.py::test_worker_client_job_lifecycle_over_http_browser_and_native_runtime_role`: frontend dependencies are not installed (`npm ci` not run).
- 2: `test_cd_delivery.py::test_workflow_policy_rejects_a_third_permanent_workflow` and `::test_workflow_policy_rejects_write_permission_outside_publisher`: relative path `.github/workflows/ci-cd.yml`, because pytest ran from `backend/`. Both pass when run from the repository root.
- 13 other tests in `test_cd_delivery.py` and 3 in `test_cd_final_remediation.py` (`test_compose_host_command_has_an_explicit_timeout`, `test_compose_process_environment_cannot_override_release_or_approved_interpolation`, `test_compose_operation_budget_is_selected_by_operation_kind`): deployment-controller tests on a Windows host (`os.fchmod` missing, `WinError 32`, "deployment state directory must be a protected host directory" and assertions that follow from it). Read as a host limitation; not confirmed on Linux here.

**NOT_RUN:** GitHub CI; a Linux run; the later #112/#113 heads; simulator and frontend suites; browser end-to-end tests (frontend dependencies not installed); any run against a deployed Compose stack; the Manager runtime with Phase 2 loops.

## 7. Landing order

#112 first (the probe loads revision `0007`), then this slice rebased on the landed result with fresh CI. It does not depend on the unit of work of #113 at runtime. L2 review rules apply; no self-merge.
