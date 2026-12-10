# Docker Compose CI/CD Design

**Status:** Compose CI/CD implementation merged by PR #94; this branch retires the superseded foundation workflow.
**Baseline:** PR #94 base `6a6ef03b843c1937bdc5dacd6cbc35636994fb88`; current main `ebf5b472e08d8c03705083f97d6c8254d813d95c`
**Scope:** Local, disposable CI, and future deployment orchestration for the existing five-service MVP.
**Change class:** L1 infrastructure implementation within the accepted Docker Compose stack. No API, database schema, business rule, or Phase 2 runtime contract changes.

## 1. Repository audit

The pre-PR #94 baseline had one GitHub Actions workflow, `.github/workflows/foundation.yml`, with four independent jobs: Python/PostgreSQL and browser tests, Frontend tests/build, Compose smoke, and PowerShell local-setup regression. This paragraph records that historical baseline. PR #94 replaced it with the Compose CI/CD pipeline while preserving its required coverage.

The current `main` includes the Simulator dispatch endpoint from PR #58, alongside the five-service `compose.yaml`. Compose pins the PostgreSQL, Python, and Node base images by digest; uses a persistent named PostgreSQL volume for local/deployment use; binds host ports to loopback; and keeps Simulator off the database networks. The Frontend builds Vite assets and serves the production build. Manager remains in Foundation mode; this design does not wire Phase 2 groups or provision/activate Simulator dispatch credentials.

`tools/compose_smoke.py` already creates an isolated Compose project with generated credentials and dynamic loopback ports. It verifies health of all five services, built Frontend assets and SPA fallback, API HTTP access, host PostgreSQL access, API/Manager native roles, Simulator database isolation, data persistence through a test restart, and cleanup isolation. It removes only its own Compose project and checks that the conventional local project is unchanged. Local smoke image tags are project-scoped and removed with that project; CI retains the exact tested tags only long enough to produce the main artifact.

PostgreSQL integration tests have destructive safety guards in `backend/tests/db_safety.py`: the URL must target loopback, the database name must match `gpu_marketplace_test`, the port cannot be 5432 or a configured application port, the cluster and database require explicit markers, and the destructive opt-in must be set. CI keeps those checks intact by publishing a Compose test database on a random loopback port and running pytest on the host. It does not connect tests to the internal Compose service DNS name.

The main opportunities were to replace the GitHub service-container database with a Compose-owned test database, prevent fixed test ports/project names, record the exact tested PR merge commit and tree, make all required jobs visible to one aggregate gate, reuse the existing five-service smoke, avoid rebuilding the shared Backend image for Manager, and pin GitHub Actions to immutable commits. Follow-up hardening also exercises image archive transfer/restore, clean-namespace standalone Manager startup, runtime Frontend API configuration, and workflow/dependency analysis. Docker build contexts exclude local secrets and caches.

No configured application linter/static-analysis toolchain was found. The workflow uses locked dependency checks, `actionlint` for GitHub Actions syntax/context checks, Python compilation, TypeScript type checking, advisory audits of locked Python/Node dependencies, Alembic graph and database revision checks, existing test suites, Compose validation, and existing role/network tests. It does not add arbitrary lint or coverage thresholds.

No performance harness or accepted performance thresholds were found. No registry package, deployment host, deployment credentials, or deployment authorization exists in the repository. These are explicit prerequisites, not values to invent.

## 2. Pipeline

```mermaid
flowchart TD
    A[PR merge tree or push to main] --> B[Validate source/base/merge/tree, locks, audits, actionlint, compile, Alembic, Compose]
    B --> C[Backend + Compose disposable PostgreSQL]
    B --> D[Simulator tests]
    B --> E[Frontend tests, typecheck, build]
    B --> F[Five-service Compose smoke + image build]
    B --> G[Windows PowerShell setup regression]
    C --> H[Required technical quality gate]
    D --> H
    E --> H
    F --> I[Download/restore exact image archive]
    I --> H
    G --> H
    H -->|main push only| J[Retain verified image archive as Actions artifact]
    H --> K[PR checks complete]
    L[Manual exact-SHA concurrency workflow] --> M[Compose PostgreSQL + repeated DB/Manager race suites]
    N[External registry and deployment] -. blocked prerequisites .-> O[Future authorized stage]
```

`ci-cd.yml` is the sole primary CI/CD workflow. It runs for all pull requests, including stacked PRs whose base is another branch, and pushes to `main`. `test-concurrency.yml` is a separate manually dispatched race-verification workflow, not another primary pipeline. Pull requests run against GitHub's proposed merge tree (`github.sha`); the workflow separately records PR head/base SHAs and asserts that the checked out tree equals the event SHA. Main builds use the exact main commit. `pull_request_target` is never used.

Required jobs run in parallel where their environments are independent. Backend/PostgreSQL and Compose integration use separate uniquely named projects and separate disposable databases. They do not start or stop a developer's local project. One `quality-gate` checks every required job result and fails on failure, cancellation, missing result, or skip. No human review or manual approval job is part of CI.

### Draft Fast feedback and Full verification

PR synchronization can use Fast CI only when the event provides valid `before` and `after` commit SHAs, `after` equals the checked-out PR head, and the complete pushed range is an ancestor path. The router diffs the entire range with `git diff before after`; a missing boundary, force-push/non-ancestor, empty range, unknown/shared/lock/workflow path, or multiple subsystem lanes routes to Full CI. Fast CI is feedback for that push checkpoint. It does not certify the accumulated PR diff and it never satisfies the required `Required technical quality gate`.

Fast Manager CI installs the locked backend development environment and runs only the explicit Manager unit-test allowlist that exists in the tested checkout. It does not start PostgreSQL, browser tests, or the Full-CI shard matrix. The allowlist includes the unit-only Outbox claim runtime/executor and DB-ownership composition tests from #111 when those files are present; CI routing does not change or copy #111 source.

Full CI runs for PR open/reopen, Ready for review, main pushes, manual verification, and any uncertain or broad Draft checkpoint. Ready for review starts Full CI and the three-round concurrency acceptance workflow without requiring a new commit. Full CI checks out the exact event merge commit for PRs and exact requested commit for manual dispatch. Manual dispatch records `requested_commit_sha` and verifies the exact commit/tree through the archive round-trip and loopback-only registry exercise. It does not enable GHCR publication or deployment; those jobs still require their existing protected-main and activation conditions.

The Full backend/PostgreSQL suite uses four non-cancelling matrix shards. Each shard runs on a separate GitHub runner, starts its own Compose PostgreSQL cluster, and uses a shard-specific Compose project and JUnit artifact. Pytest keeps whole files together and derives a deterministic assignment from the same full collection in each shard; collection summaries record total, selected, and deselected item counts. The aggregate `backend-postgres` job succeeds only when all four shards succeed, and the existing `Required technical quality gate` continues to require that aggregate job. Existing loopback/database/cluster safety checks, report redaction, and main-only release provenance remain in force. The required check name and branch protection are unchanged.

`test-concurrency.yml` remains distinct evidence: Draft PRs run one risk-feedback round, while Ready-for-review runs three required acceptance rounds against the same proposed merge SHA. Neither a Draft Fast result nor a Draft one-round concurrency result replaces Full CI or three-round acceptance.

The foundation workflow stayed enabled during the transition. The post-merge Compose CI/CD run #46619762031 passed all 9 jobs, the post-merge foundation run #46619762060 passed all 4 jobs, the image archive round-trip and main-only retention passed, and the exact-SHA concurrency runs passed. `main` now requires `Required technical quality gate` with `enforcement_level=everyone`; this cutover retires the duplicate foundation workflow without changing the accepted coverage.

### Historical foundation workflow coverage mapping

| Prior `foundation.yml` requirement | Current `ci-cd.yml` coverage | Status |
|---|---|---|
| Backend/root pytest, disposable PostgreSQL, browser E2E, DB safety markers | `backend-postgres` runs the same suites against a uniquely named Compose cluster, random loopback port, safety markers, and Chromium | Preserved; split into a separately visible job |
| Runtime DB roles, Alembic upgrade/current, single-head verification | `backend-postgres` provisions API/Manager roles and verifies the live Alembic head; `validate` checks the graph | Preserved and expanded |
| Simulator tests | `simulator` runs the locked Simulator suite | Preserved as an independent job |
| Frontend Vitest, typecheck, production build | `frontend` runs all three with JUnit evidence | Preserved |
| Docker Compose validation and five-service smoke | `validate` checks both Compose configurations; `compose-integration` runs the five-service smoke and health/HTTP/role/isolation/persistence checks | Preserved and expanded |
| Smoke cleanup leaves an already-running local project untouched | `compose-integration` starts the conventional project on isolated ports before smoke and stops it afterward without deleting its volume | Preserved; directly exercised in CI |
| Windows local-setup PowerShell regression | `local-setup-powershell` runs on `windows-2022` | Preserved |
| SeaweedFS S3 compatibility (B-S3) | `storage-s3-compat` runs the real pinned SeaweedFS gate from `storage/s3-compat` in Full CI only | Added; required by `quality-gate` |
| Independent mandatory jobs fail the workflow on any failure | `quality-gate` requires every job in `FULL_GATE_JOBS` (`tools/ci/route_checks.py`) to report exactly `success` in Full CI, including no skips/cancellations | Preserved and made explicit |
| — | Source/base/tested-merge/tested-commit/tree identity, lock checks, action SHA pin scan, actionlint, dependency audits, compile and source-context artifact | Added |
| — | Save, transfer, checksum, restore and inspect exactly the Compose-tested image set; main retention only after the quality gate | Added |
| — | Manual repeated DB/Manager/Simulator race suite in `test-concurrency.yml` | Added; opt-in and outside PR required gate |

Both workflows stay active during transition, so PRs temporarily run overlapping coverage. This is intentional until reviewers compare exact-HEAD results and separately authorize any required-check migration.

## 3. Compose environments

| Environment | Configuration | Storage and credentials | Lifecycle |
|---|---|---|---|
| Local development | `compose.yaml` defaults; `.env` remains local | Named `postgres-data`; local-only credentials; loopback ports 5173/8000/5432 | Developer controlled; no CI cleanup targets it |
| Disposable CI database tests | `compose.yaml` + `compose.test.yaml`; unique `-p` value per run | Generated per-run password and markers; random loopback-only PostgreSQL host port; project-scoped PostgreSQL volume | Job always runs `down --volumes --remove-orphans` for its unique project only |
| Compose integration smoke | Existing smoke tool with its own UUID project and dynamic loopback ports | Temporary `.env` with synthetic credentials; production-like five-service network | Tool checks resource identity before/after; local runs remove only their own containers, networks, volumes, and image tags; CI preserves built tags for the tested-image artifact |
| Deployment | `compose.yaml` and externally supplied deployment environment, once authorized | Persistent deployment database volume and separately provisioned service credentials | Not enabled; no target or credentials have been provided |

`compose.test.yaml` changes only PostgreSQL test port publication to an OS-assigned loopback port. The test database and its volume belong to the unique Compose project. `POSTGRES_HOST_PORT` remains at the development port for the existing test safety guard, which rejects 5432 while the actual published test port is random. The normal topology remains five long-running services; the test override does not add a service.

The API and Manager use one Backend image because both run the same Dockerfile and locked backend package; their Compose commands, database identities, and networks remain distinct. Frontend and Simulator remain separate images. Compose defaults to `pull_policy: build` for services with build contexts, so local/CI smoke builds current source rather than reusing a remote image with the same tag. Manager uses `pull_policy: never` and the shared API-built image. Full-stack startup builds the Backend once through API. Standalone Manager startup runs `docker compose build api`, then starts only Manager and its PostgreSQL dependency with `--no-build`; CI verifies this in a unique empty image namespace and removes only that test Backend tag. A future deployment must explicitly pull all commit-pinned images before startup and select `GPM_PULL_POLICY=always` for services with build contexts. CI labels images with the tested commit and tags them with that exact commit.

The Frontend keeps local build-time `VITE_API_BASE_URL` behavior, including mapping `API_HOST_PORT` into the production bundle. The production server also exposes a no-store `/runtime-config.js` and accepts `GPU_MARKETPLACE_PUBLIC_API_URL` at container runtime, which takes precedence over the build value. The Compose smoke sets a distinct runtime URL and checks both the served value and no-store header. A deployment can provide its externally reachable API URL without rebuilding the Frontend; deployment itself remains gated. No reverse proxy or same-origin routing is introduced, and a same-origin URL is usable only if the deployment already routes that path to the API.

## 4. Required CI jobs and evidence

1. **Validate:** checkout and assert event tree; separately record source commit, base commit, tested merge commit (PR only), tested commit, and Git tree; check immutable action pins and PR trust boundaries; verify both `uv.lock` files; run `uv audit` for backend and simulator and `npm audit --package-lock-only` for the locked Frontend graph; lint all workflow YAML with a checksum-pinned `actionlint`; compile Python; require exactly one repository Alembic head; validate both Compose configurations. Backend and Frontend jobs enforce `package-lock.json` with `npm ci`.
2. **Backend/PostgreSQL:** Full CI runs four independent matrix shards. Each starts only the PostgreSQL service through the test overlay in a shard-specific Compose project; generates temporary credentials and cluster/database markers; installs locked backend and Playwright dependencies; collects `backend/tests` plus root `tests`; and runs only its deterministic whole-file assignment. It then bootstraps runtime DB roles, applies Alembic to `head`, and verifies the live database revision equals the single repository head. The aggregate job and quality gate require all four shard results. Tests keep the existing disposable DB guards.
3. **Simulator:** run the existing locked Simulator suite in its own job, without adding database settings.
4. **Frontend:** run `npm ci`, Vitest, TypeScript typecheck, and production build.
5. **Compose integration:** reuse `tools/compose_smoke.py` to build and start the integrated five-service application, check health and HTTP boundaries, confirm PostgreSQL role/network isolation and restart persistence, and verify cleanup. It checks build-time and runtime Frontend API URLs, preserves pre-existing local image references, and exercises standalone Manager startup. Full-stack smoke builds the shared Backend once and reuses it for API and Manager.
6. **Windows setup:** run the existing `tools/test_local_setup.ps1` on Windows.
7. **Archive round-trip:** download the short-lived transport artifact, verify its SHA-256 and provenance, require exactly the Frontend/Backend/Simulator tags, compare archived config digests with recorded image IDs, load the archive, and verify restored image IDs and revision labels.
8. **Quality gate:** fail unless every required validation, test, Compose, archive round-trip and platform job reports `success`. Optional future release/deployment stages do not participate in this required-check list.

On failure, the disposable database job records Compose service state and bounded PostgreSQL logs with generated password and marker redaction. Backend, Simulator, Frontend, and concurrency runs retain JUnit reports as short-lived Actions artifacts; backend/concurrency XML is scrubbed of environment values named as credentials or database URLs before upload. Compose smoke captures at most 200 log lines per service, redacts generated secrets/DSNs before display or upload, and cleans its project in `finally`. Test counts and skip reasons remain visible in the native GitHub Actions logs and reports. `NOT_RUN` remains distinct from `PASS`.

## 5. Artifacts, provenance, and release gate

Compose integration saves the already-built Frontend, Backend, and Simulator images and uploads a one-day transport artifact for CI-only round-trip verification. Its manifest distinguishes `source_commit_sha`, `base_commit_sha`, `tested_merge_commit_sha`, `tested_commit_sha`, and `tested_tree_sha`; each image entry records service, exact tag, image ID, and tested-revision label. A separate runner verifies archive SHA-256, manifest contents, each Docker archive config digest, then loads the archive and checks restored image IDs and source labels. PR transport artifacts are temporary verification evidence, not release archives.

Only a successful push to accepted `main`, after the aggregate quality gate including archive round-trip succeeds, can retain `verified-compose-images-<main-sha>-...` for 30 days. That job downloads the same tested archive, verifies main-only provenance and the actual Git tree, loads it, and inspects each image again before retention. It does not rebuild or publish externally. No registry credentials are provided to test jobs.

External GHCR publication is not active. A future release change must define registry ownership, permissions, package naming, retention, and immutable-tag policy. It must publish only after the required gate and use the tested image archive without rebuilding. Enabling package-write permissions requires a trusted event boundary so untrusted PR code cannot obtain publication credentials; that boundary has not been configured here. No repository setting or secret was changed.

## 6. Deployment and recovery plan

The intended deployment sequence is to set `GPM_PULL_POLICY=always`, pull commit/digest-pinned images, validate environment configuration, verify backward-compatible migration requirements, apply only authorized migrations, start/update Compose services, wait for health, and run deployment smoke checks. A deployment lock must serialize releases; an active deployment must not be canceled by a newer CI run.

On failure, preserve the failed release identity and sanitized diagnostics, halt promotion, and restore only the previous known-good application image set when the current database schema remains compatible. Never downgrade a populated database or remove persistent volumes automatically. If rollback is not schema-safe, stop and require an operator recovery plan.

No deploy job is created yet. The real host/SSH or equivalent access mechanism, registry, credentials, network boundary, database ownership, migration authorization, and recovery target are all unknown. Once those are supplied and explicitly authorized, add a deployment stage in this primary workflow with no human-review stage, serialized deployment concurrency, and the recovery rules above. Do not add an approval environment as a substitute for the project's external PR review process.

## 7. Specialized test workflows

`test-concurrency.yml` is supported by PostgreSQL tests for Listing Submit/Pause and Job Cancel, Manager Bounded Executor, Supervisor, and Outbox concurrency/lifecycle suites, plus Simulator Attempt Cache and authenticated dispatch tests. A path-filtered PR trigger runs three repetitions against the proposed merge commit; manual dispatch with a required full commit SHA and repeat count bounded to 1–20 becomes available after the workflow exists on the default branch. It fetches/checks out the exact SHA, provisions a marked Compose PostgreSQL cluster, and cleans only its unique project. Before each round it asserts every required test file exists. Each file runs separately to create JUnit evidence; the verifier rejects missing/empty reports, skips, failures, or errors and records per-file per-round counts. The test job token is contents-read and is used only for fetching the requested commit. GitHub does not expose `workflow_dispatch` for a workflow absent from the default branch; the PR trigger supplies pre-landing evidence without changing that behavior.

`test-performance.yml` is intentionally absent. Existing benchmark-like identity/cost checks are not a repeatable API/scheduler/pool/throughput harness and no approved latency or resource thresholds exist. Before adding it, specify a workload generator, representative data/profile, resource measurement, repeatability rules, environment sizing, and owner-approved pass/fail criteria.

## 8. Security and operating boundaries

- Workflow permissions default to `contents: read`; action references use full commit SHAs. `actionlint` is downloaded from a pinned release and SHA-256 checked before workflow linting. No PR-triggered job receives package-write or deployment permissions.
- `uv audit` (currently an opt-in preview command) and `npm audit` report advisories known to their package vulnerability databases for locked Python/Node dependency graphs. They do not scan source code, Docker base layers, running images, or deployment hosts.
- The action-pin scanner remains a regex check: it enforces full 40-character SHA syntax, rejects `pull_request_target`, and rejects package/deployment write scopes. It does not resolve a SHA to prove its upstream action/version, inspect action metadata inputs, parse GitHub expressions, evaluate job conditions, or validate shell semantics. `actionlint` adds workflow YAML/schema/context and action-input diagnostics, but neither tool establishes that a remote action's supply chain is benign.
- Secret-pattern checks are pattern-based regressions and are not comprehensive secret detection. They do not replace credential scanning, code analysis, dependency review, container scanning, or runtime security testing.
- Compose and base images remain pinned; application dependencies use `uv.lock` and `package-lock.json`.
- CI credentials are generated at run time, masked, scoped to isolated projects, and never written into the repository.
- Test PostgreSQL is reachable from the host only through a dynamically assigned loopback port because current DB safety fixtures intentionally reject non-loopback Compose DNS access.
- API and Manager may use PostgreSQL; Simulator remains on the application network only and receives no database URL or credentials.
- CI cleanup uses unique Compose project names and `down --volumes` only for disposable CI projects. There is no `docker system prune`, no global deletion, and no cleanup of `postgres-data` for local/deployment projects.
- The Compose smoke may start the current Foundation-mode Manager. It does not mount Phase 2 group runners, activate Phase 2 scheduling/outbox execution, or change production runtime entrypoints.

## 9. Acceptance and known limitations

The existing Python topology tests parse the primary Compose YAML and exercise smoke helper behavior, including the JUnit evidence guard. Compose config validation, image builds, healthchecks, PostgreSQL integration, browser E2E, the five-service and standalone Manager smoke, archive transfer/restore, and exact-HEAD CI require Docker and GitHub Actions. `actionlint` validates workflow syntax and common GitHub contexts/action inputs; the regex pin scanner and secret-pattern scan remain narrow checks, not comprehensive security scans. If unavailable locally, mark those checks `NOT_RUN`; only exact-HEAD workflow runs establish runtime evidence.

The foundation workflow is removed on branch `chore/devops-retire-foundation-ci` after the documented transition evidence and required-check enforcement were verified. External GHCR publication and deployment remain disabled pending registry and target details; CI artifact retention is not a deployment or public registry publication.

## 10. Consolidated CD implementation status

The accepted DEVOPS-05 design is being implemented as one PR on `feat/devops-compose-cd`. This extends `.github/workflows/ci-cd.yml` with `publish-verified-images` and `deploy-and-record`; it does not add workflows. Existing mandatory CI jobs, the technical quality gate, and the independent `test-concurrency.yml` workflow remain in place.

Publication and deployment have separate activation gates and remain disabled by default. The publisher consumes only the same run/attempt's verified archive and does not build images. Deployment is restricted to trusted main pushes and requires separately recorded runner identity, isolation and Docker-access decisions in addition to complete publication. A runner label or GitHub self-hosted/environment metadata is not proof of host isolation. No runner identity, isolation evidence, registry push, host deployment, production database mutation, or Phase 2 runtime activation has been verified or performed; DEVOPS-05 D4 remains unresolved.

The current worktree does not have Python 3.12/uv, Docker, actionlint, or Ruff available on PATH, so local Python tests, Compose rendering, local-registry round-trip, static workflow lint, and CI are `NOT_RUN` pending exact-HEAD Actions. The previous CI baseline remains historical evidence and must not be represented as verification of this implementation commit.

The regex action-pin scanner, actionlint, dependency audit, and secret-pattern scan each cover different limited areas. None is a comprehensive supply-chain, secret, source-code, container, or deployed-host security assessment. The controller's backup gate validates a protected evidence record; it does not independently retrieve backup bytes or execute a restore.
