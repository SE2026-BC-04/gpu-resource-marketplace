# Docker Compose CI/CD Design

**Status:** Implementation proposal on `codex/devops-compose-ci-cd`
**Baseline:** `origin/main` at `6a6ef03b843c1937bdc5dacd6cbc35636994fb88`
**Scope:** Local, disposable CI, and future deployment orchestration for the existing five-service MVP.
**Change class:** L1 infrastructure implementation within the accepted Docker Compose stack. No API, database schema, business rule, or Phase 2 runtime contract changes.

## 1. Repository audit

The baseline had one GitHub Actions workflow, `.github/workflows/foundation.yml`, with four independent jobs: Python/PostgreSQL and browser tests, Frontend tests/build, Compose smoke, and PowerShell local-setup regression. The workflow already locked Python and npm dependencies, installed Chromium, applied Alembic, provisioned API/Manager roles, and tested the Simulator separately.

The current `main` includes the Simulator dispatch endpoint from PR #58, alongside the five-service `compose.yaml`. Compose pins the PostgreSQL, Python, and Node base images by digest; uses a persistent named PostgreSQL volume for local/deployment use; binds host ports to loopback; and keeps Simulator off the database networks. The Frontend builds Vite assets and serves the production build. Manager remains in Foundation mode; this design does not wire Phase 2 groups or provision/activate Simulator dispatch credentials.

`tools/compose_smoke.py` already creates an isolated Compose project with generated credentials and dynamic loopback ports. It verifies health of all five services, built Frontend assets and SPA fallback, API HTTP access, host PostgreSQL access, API/Manager native roles, Simulator database isolation, data persistence through a test restart, and cleanup isolation. It removes only its own Compose project and checks that the conventional local project is unchanged. Local smoke image tags are project-scoped and removed with that project; CI retains the exact tested tags only long enough to produce the main artifact.

PostgreSQL integration tests have destructive safety guards in `backend/tests/db_safety.py`: the URL must target loopback, the database name must match `gpu_marketplace_test`, the port cannot be 5432 or a configured application port, the cluster and database require explicit markers, and the destructive opt-in must be set. CI keeps those checks intact by publishing a Compose test database on a random loopback port and running pytest on the host. It does not connect tests to the internal Compose service DNS name.

The main opportunities were to replace the GitHub service-container database with a Compose-owned test database, prevent fixed test ports/project names, record the exact tested PR merge tree, make all required jobs visible to one aggregate gate, reuse the existing five-service smoke, avoid rebuilding the shared Backend image for Manager, and pin GitHub Actions to immutable commits. Docker build contexts now exclude local secrets and caches.

No configured linter/static-analysis toolchain was found. The workflow uses locked dependency checks, Python compilation, TypeScript type checking, Alembic graph and database revision checks, existing test suites, Compose validation, and existing role/network tests. It does not add arbitrary lint or coverage thresholds.

No performance harness or accepted performance thresholds were found. No registry package, deployment host, deployment credentials, or deployment authorization exists in the repository. These are explicit prerequisites, not values to invent.

## 2. Pipeline

```mermaid
flowchart TD
    A[PR merge tree or push to main] --> B[Validate exact SHA, locks, compile, Alembic graph, Compose config]
    B --> C[Backend + Compose disposable PostgreSQL]
    B --> D[Simulator tests]
    B --> E[Frontend tests, typecheck, build]
    B --> F[Five-service Compose smoke + image build]
    B --> G[Windows PowerShell setup regression]
    C --> H[Required technical quality gate]
    D --> H
    E --> H
    F --> H
    G --> H
    H -->|main push only| I[Retain verified image archive as Actions artifact]
    H --> J[PR checks complete]
    K[Manual exact-SHA concurrency workflow] --> L[Compose PostgreSQL + repeated DB/Manager race suites]
    M[External registry and deployment] -. blocked prerequisites .-> N[Future authorized stage]
```

`ci-cd.yml` is the primary workflow. It runs for all pull requests, including stacked PRs whose base is another branch, and pushes to `main`. Pull requests run against GitHub's proposed merge tree (`github.sha`); the workflow separately records PR head/base SHAs and asserts that the checked out tree equals the event SHA. Main builds use the exact main commit. `pull_request_target` is never used.

Required jobs run in parallel where their environments are independent. Backend/PostgreSQL and Compose integration use separate uniquely named projects and separate disposable databases. They do not start or stop a developer's local project. One `quality-gate` checks every required job result and fails on failure, cancellation, missing result, or skip. No human review or manual approval job is part of CI.

The existing `foundation.yml` remains enabled during transition. Its action references were upgraded to immutable Node 24-compatible pins while retaining its current checks. It can be removed only after the new workflow has passed exact-HEAD GitHub Actions and a reviewer confirms equivalent coverage. Until then, duplicated checks are intentional and temporary.

### Foundation workflow coverage mapping

| Existing `foundation.yml` requirement | Replacement `ci-cd.yml` coverage | Status |
|---|---|---|
| Backend/root pytest, disposable PostgreSQL, browser E2E, DB safety markers | `backend-postgres` runs the same suites against a uniquely named Compose cluster, random loopback port, safety markers, and Chromium | Preserved; split into a separately visible job |
| Runtime DB roles, Alembic upgrade/current, single-head verification | `backend-postgres` provisions API/Manager roles and verifies the live Alembic head; `validate` checks the graph | Preserved and expanded |
| Simulator tests | `simulator` runs the locked Simulator suite | Preserved as an independent job |
| Frontend Vitest, typecheck, production build | `frontend` runs all three with JUnit evidence | Preserved |
| Docker Compose validation and five-service smoke | `validate` checks both Compose configurations; `compose-integration` runs the five-service smoke and health/HTTP/role/isolation/persistence checks | Preserved and expanded |
| Smoke cleanup leaves an already-running local project untouched | `compose-integration` starts the conventional project on isolated ports before smoke and stops it afterward without deleting its volume | Preserved; directly exercised in CI |
| Windows local-setup PowerShell regression | `local-setup-powershell` runs on `windows-2022` | Preserved |
| Independent mandatory jobs fail the workflow on any failure | `quality-gate` requires all six jobs to report exactly `success`, including no skips/cancellations | Preserved and made explicit |
| — | Exact PR merge-tree identity, lock checks, action SHA pin scan, compile and source-context artifact | Added |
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

The API and Manager use one Backend image because both run the same Dockerfile and locked backend package; their Compose commands, database identities, and networks remain distinct. Frontend and Simulator remain separate images. Compose defaults to `pull_policy: build` for services with build contexts, so local/CI smoke builds current source rather than reusing a remote image with the same tag. Manager uses `pull_policy: never` and the shared API-built image. A future deployment must explicitly pull all commit-pinned images before startup and select `GPM_PULL_POLICY=always` for services with build contexts. CI labels images with the tested revision and tags them with that exact commit.

## 4. Required CI jobs and evidence

1. **Validate:** checkout and assert event tree; record event, source SHA, base SHA, and tested tree SHA; check immutable action pins and PR trust boundaries; verify both `uv.lock` files; compile Python; require exactly one repository Alembic head; validate both Compose configurations. Backend and Frontend jobs enforce `package-lock.json` with `npm ci`.
2. **Backend/PostgreSQL:** start only the PostgreSQL service through the test overlay; generate temporary credentials and cluster/database markers; install locked backend and Playwright dependencies; run `backend/tests` plus root `tests`; then bootstrap runtime DB roles, apply Alembic to `head`, and verify the live database revision equals the single repository head. Tests keep the existing disposable DB guards.
3. **Simulator:** run the existing locked Simulator suite in its own job, without adding database settings.
4. **Frontend:** run `npm ci`, Vitest, TypeScript typecheck, and production build.
5. **Compose integration:** reuse `tools/compose_smoke.py` to build and start the integrated five-service application, check health and HTTP boundaries, confirm PostgreSQL role/network isolation and restart persistence, and verify cleanup. The smoke builds the shared Backend once and reuses its image for API and Manager.
6. **Windows setup:** run the existing `tools/test_local_setup.ps1` on Windows.
7. **Quality gate:** fail unless all six required jobs report `success`. Optional future release/deployment stages do not participate in this required-check list.

On failure, the disposable database job records Compose service state and bounded PostgreSQL logs with generated password and marker redaction. Backend, Simulator, Frontend, and concurrency runs retain JUnit reports as short-lived Actions artifacts; backend/concurrency XML is scrubbed of environment values named as credentials or database URLs before upload. Compose smoke captures at most 200 log lines per service, redacts generated secrets/DSNs before display or upload, and cleans its project in `finally`. Test counts and skip reasons remain visible in the native GitHub Actions logs and reports. `NOT_RUN` remains distinct from `PASS`.

## 5. Artifacts, provenance, and release gate

On a successful `main` push, Compose integration saves the already-built Frontend, Backend, and Simulator images. It records each image's commit label and local config digest, and hashes the Docker image archive. After the aggregate technical gate succeeds, a read-only job verifies that archive checksum and source/tested SHA before retaining it as an immutable Actions artifact tied to the main commit. PR workflows never upload a release candidate and no registry credentials are provided to test jobs.

External GHCR publication is not active. A future release change must define registry ownership, permissions, package naming, retention, and immutable-tag policy. It must publish only after the required gate and use the tested image archive without rebuilding. Enabling package-write permissions requires a trusted event boundary so untrusted PR code cannot obtain publication credentials; that boundary has not been configured here. No repository setting or secret was changed.

## 6. Deployment and recovery plan

The intended deployment sequence is to set `GPM_PULL_POLICY=always`, pull commit/digest-pinned images, validate environment configuration, verify backward-compatible migration requirements, apply only authorized migrations, start/update Compose services, wait for health, and run deployment smoke checks. A deployment lock must serialize releases; an active deployment must not be canceled by a newer CI run.

On failure, preserve the failed release identity and sanitized diagnostics, halt promotion, and restore only the previous known-good application image set when the current database schema remains compatible. Never downgrade a populated database or remove persistent volumes automatically. If rollback is not schema-safe, stop and require an operator recovery plan.

No deploy job is created yet. The real host/SSH or equivalent access mechanism, registry, credentials, network boundary, database ownership, migration authorization, and recovery target are all unknown. Once those are supplied and explicitly authorized, add a deployment stage in this primary workflow with no human-review stage, serialized deployment concurrency, and the recovery rules above. Do not add an approval environment as a substitute for the project's external PR review process.

## 7. Specialized test workflows

`test-concurrency.yml` is supported by existing deterministic PostgreSQL race tests for Listing Submit/Pause and Job Cancel, Manager Bounded Executor, Supervisor, and Outbox concurrency/lifecycle tests, plus Simulator Attempt Cache and authenticated dispatch concurrency tests. It is manually dispatched with a required full commit SHA and repeat count bounded to 1–20. It fetches and checks out that SHA, provisions a new marked Compose PostgreSQL cluster, repeats the selected suites, and cleans only its unique project. The test job token is contents-read and is used only for fetching the requested commit.

`test-performance.yml` is intentionally absent. Existing benchmark-like identity/cost checks are not a repeatable API/scheduler/pool/throughput harness and no approved latency or resource thresholds exist. Before adding it, specify a workload generator, representative data/profile, resource measurement, repeatability rules, environment sizing, and owner-approved pass/fail criteria.

## 8. Security and operating boundaries

- Workflow permissions default to `contents: read`; action references use full commit SHAs. No PR-triggered job receives package-write or deployment permissions.
- Compose and base images remain pinned; application dependencies use `uv.lock` and `package-lock.json`.
- CI credentials are generated at run time, masked, scoped to isolated projects, and never written into the repository.
- Test PostgreSQL is reachable from the host only through a dynamically assigned loopback port because current DB safety fixtures intentionally reject non-loopback Compose DNS access.
- API and Manager may use PostgreSQL; Simulator remains on the application network only and receives no database URL or credentials.
- CI cleanup uses unique Compose project names and `down --volumes` only for disposable CI projects. There is no `docker system prune`, no global deletion, and no cleanup of `postgres-data` for local/deployment projects.
- The Compose smoke may start the current Foundation-mode Manager. It does not mount Phase 2 group runners, activate Phase 2 scheduling/outbox execution, or change production runtime entrypoints.

## 9. Acceptance and known limitations

The existing Python topology tests parse the primary Compose YAML and exercise smoke helper behavior. Compose config validation, image builds, healthchecks, PostgreSQL integration, browser E2E, the five-service smoke, and exact-HEAD CI require a working Docker daemon and GitHub Actions. Workflow YAML is ultimately validated by GitHub Actions before acceptance. If unavailable locally, mark those checks `NOT_RUN`; only exact-HEAD workflow runs establish CI evidence.

The implementation is reviewable on `codex/devops-compose-ci-cd`. `foundation.yml` remains in place until the replacement has passed exact-HEAD GitHub Actions. External GHCR publication and deployment remain disabled pending registry and target details; CI artifact retention is not a deployment or public registry publication.
