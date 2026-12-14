# Compose CD Operations and Activation Runbook

**Status:** Implementation documentation for `feat/devops-compose-cd`. Exact-head CI, infrastructure provisioning, registry publication, deployment, and backup restore remain pending. Do not use this document as evidence that any live operation occurred.

## 1. Pipeline behavior

The repository keeps exactly two workflows:

- `.github/workflows/ci-cd.yml` — required CI, exact-image archive/round-trip, main archive retention, and the two separately gated CD jobs.
- `.github/workflows/test-concurrency.yml` — specialized concurrency regression.

`publish-verified-images` consumes the image tar, checksum, provenance and artifact ID from the same successful workflow run and attempt. It tags and pushes those restored images; it does not rebuild them. It verifies all three package digests by pulling them back, compares image/config identity and source labels, and writes a release manifest only after every image passes.

`deploy-and-record` is a separate, disabled-by-default gate after complete publication. It can be scheduled only from a push to the trusted repository's `main`, and only when explicit deployment, runner-identity, isolation-policy and Docker-access decision references are present. These checks are configuration gates; they do not prove the host is isolated. One controller lock covers preflight, backup-evidence validation, migration, Compose update, service and public-ingress health checks, app-only recovery and durable result recording. The controller refuses unresolved `IN_PROGRESS` and `RECOVERY_REQUIRED` records.

## 2. Activation gates

Keep these repository variables absent or set to a value other than the exact lowercase string `true` until separately authorized:

- `GPM_REGISTRY_PUBLISH_ENABLED` — controls GHCR publication.
- `GPM_DEPLOY_ENABLED` — independently controls deployment.

Publisher also requires `GPM_REGISTRY_PUSH_ATTEMPTS` to be explicitly set from 1 through 99. It has no implicit retry count. Deployment requires `GPM_PHASE2_ENABLED=false`; any other value blocks the controller. A successful CI run or publication does not activate Phase 2.

Before enabling publication, an owner must configure the approved repository-linked GHCR packages and decide their visibility and writer policy. The workflow is the intended sole automated writer. Registry publication is not performed by this implementation branch.

Before enabling deployment, resolve every item in [Section 9](#9-activation-checklist). `GPM_DEPLOY_RUNNER_LABEL` is a scheduling selector only. GitHub's `self-hosted` classification, runner labels, and `runner.environment` metadata are not evidence of a dedicated identity or isolation. The job remains fail-closed unless the owner has independently approved and recorded all of the following repository variables: `GPM_DEPLOY_RUNNER_TRUST_APPROVED=true`, `GPM_DEPLOY_RUNNER_IDENTITY_REF`, `GPM_DEPLOY_RUNNER_ISOLATION_POLICY_REF`, and `GPM_DEPLOY_DOCKER_ACCESS_POLICY_REF`. Empty references, `PENDING`, or an absent approval flag leave the job skipped/blocked. No runner identity or isolation evidence has been obtained in this implementation, and DEVOPS-05 D4's provider/identity selection remains unresolved.

The security boundary depends on external host controls that this repository cannot attest: a dedicated OS/service identity; runner-group/repository access limited to this repository and the trusted main deployment workflow; no untrusted PR, fork, or general-purpose workloads on the host; a documented lifecycle/update/reimaging procedure; and host firewall and credential restrictions. The runner's Docker daemon access is effectively root-equivalent on that host. Restrict it to the deployment identity, protect the Docker socket, and keep the API/Manager/Database credentials in separate host-managed files with least privilege. The owner must verify these controls on the actual host before setting the approval variable. None of these infrastructure controls is currently claimed as provisioned or verified.

## 3. Release and provenance records

The image provenance manifest distinguishes source, base, tested merge commit, and Git tree SHAs, and includes workflow run/attempt, repository, archive artifact identity, archive checksum, image IDs/config digests, source revision labels, and platforms. The release manifest records the required quality-gate run, the expected Alembic head, package tags, registry manifest digests, pull-back verification, and all three service images.

The release JSON and SHA-256 checksum are integrity/provenance records, not a cryptographic signature or signed software attestation. Preserve the exact CI run and retained image archive alongside the manifest. Do not infer image identity from a mutable tag; deployment references full registry digests only.

If a push returns an unknown outcome, the publisher checks the registry tag before any retry. It stops on unreadable/ambiguous registry state or a conflicting image identity. It does not delete partial packages. A complete release manifest is absent unless all three images have been verified by digest.

## 4. Host configuration boundaries

The selected runner environment must provide the nonsecret control inputs required by `DeploymentInputs.from_environment`: repository identity, HTTPS public API origin, deployment enable/Phase 2 flags, paths for release/config/policy/evidence files, Compose root, state directory, lock path, stable Compose project and PostgreSQL volume names, and expected host identity. The workflow downloads the release manifest under the runner temp directory, outside the source checkout. Keep credentials out of runner-level variables and GitHub Actions logs. Host policy/evidence and service env files remain protected external inputs; they are not Git source and are never copied into the checkout or CI artifacts.

The protected deployment policy must set a nonsecret `deployment_config_revision` and explicit positive finite `operation_budgets_seconds` values for `source_verification`, `docker`, `compose_read`, `compose_mutation`, `migration`, and `recovery`. No production values are provided by this repository. Change the configuration revision whenever any protected host input or policy changes, including secret rotation; the controller does not hash secret environment values. The release record stores a SHA-256 deployment configuration identity built from this revision, tracked Compose/controller source, normalized effective Compose configuration with application image digests and expanded environment values removed, public origin, and nonsecret Compose interpolation inputs. The image digests remain separately recorded by release.

`GPM_DEPLOY_ENV_FILE` is a protected, nonsecret Compose interpolation file. It supplies the stable project and volume names, API/Frontend loopback ports, exact env-file paths, measured CPU/memory limits for all five services, and bounded logging values. Deployment runs only the standalone production `compose.deploy.yaml`; it never merges local-development `compose.yaml`, so local API, Manager, and PostgreSQL environment entries cannot enter the production model. Source validation rejects inline environment declarations for those services and checks that each receives only its own protected `env_file`. The Compose renderer output is captured for contract checks and never logged or uploaded because it may include service env-file values. Release image digests and the public API origin are injected from the release manifest and approved host configuration for each deployment; no per-release manual image-tag edit is required. The controller creates a short-lived mode-0600 interpolation file and removes it after each Compose command.

Store actual service configuration only in separate host-managed, mode-0600 env files:

- API: API runtime DB role `gpm_api_app`, API JWT and cursor secrets, exact CORS origin, and other API settings.
- Manager: Manager runtime DB role `gpm_manager_app` and only Manager settings; no API JWT/cursor keys.
- PostgreSQL: only its own bootstrap database/user/password variables.
- Migration: exactly `GPU_MARKETPLACE_DATABASE_URL` with a separate migration identity.

The controller rejects missing, symlinked, incorrectly permissioned or mis-scoped files, wrong DB role identities, API CORS drift, and a migration identity shared with API or Manager. Do not put these env files in Git, Actions artifacts, image layers, build arguments, or the Frontend runtime config. Docker administrators can inspect container environment; host access and rotation must be managed accordingly.

The protected deployment policy names the approved database identity and exact target host, port, database name, and migration role. Before mutation, the controller checks that API, Manager, and Migration DSNs use that same target; PostgreSQL's configured database matches it; and the `gpm_api_app`, `gpm_manager_app`, approved migration role, and PostgreSQL owner identities are distinct. Bounded probes use each protected env file and inspect the actual database name, port, role, and server address without logging connection strings. Once services are healthy, the API and Manager checks run inside their actual containers, and Migration is probed using the release image. All three must reach the approved server endpoint. This is runtime verification logic; CI fixtures do not prove that production roles or grants are provisioned.

The standalone production manifest keeps exactly five services. API and Manager use the same Backend digest. PostgreSQL has no published port and remains on the private database network. Simulator receives no database identity and remains outside that network. A host HTTPS ingress should route `/` to Frontend and `/api/` to API, preserving the entire request path; `GPU_MARKETPLACE_PUBLIC_API_URL` is the HTTPS origin only (for example `https://market.example`), with no `/api/v1` suffix. The existing Frontend clients append `/api/v1`.

## 5. Database and deployment order

The controller verifies the current stable PostgreSQL volume exists and refuses a changed volume name. It never runs `down --volumes`, deletes volumes, or automatically downgrades the database.

The migration runs once from the exact verified Backend image, on the Compose database network, using only the migration env file. It then confirms the database Alembic version equals the one-head revision recorded in the release manifest. Migration failure/partial outcome stops the release and requires operator reconciliation; it does not trigger an application-image rollback as if the database were unchanged.

After successful migration, Compose updates the five services by digest with `--pull always --no-build`. Readiness requires each of `frontend`, `api`, `manager`, `simulator`, and `postgres` to be running and report Docker health `healthy`; it then verifies each live container's exact Docker image ID, the actual Alembic revision, effective Compose/configuration identity, database connections, and HTTPS ingress before success can be recorded. `ALREADY_CURRENT` performs the same live checks and is rejected on any drift. A readiness failure may restore only the prior successful application image digests. It never reverses a database migration. With no previous successful release, the controller records operator action required.

The result record is written atomically and durably under the deployment state directory while the host lock is held. A timeout on a mutating command means its outcome is unknown; the controller waits for the local command process to terminate/reap, writes `RECOVERY_REQUIRED` while still holding the host lock, and does not claim rollback or completion. A timed-out Docker client does not prove what the Docker daemon or database finished. The next run refuses both `IN_PROGRESS` and `RECOVERY_REQUIRED`. An operator must inspect the database, running containers, and last stage and record a reconciliation decision before any further mutation. Do not remove the record or retry blindly.

## 6. Backup-evidence boundary

The host policy and backup-evidence JSON files must be protected regular files. Evidence binds `target_database` and its approved identity to the backup and carries a finite measured RPO, measurement time, approved verifier reference, measured backup ID, and database identity. The measurement must refer to the same backup and database, be no older than the approved backup cadence, and meet the policy RPO. The restore record binds the same backup ID and SHA-256, identifies a separate target explicitly marked disposable, uses the approved restore verifier, and carries timezone-aware start/completion times. Recorded measured RTO must equal the rounded-up observed duration, stay within the approved RTO, and be recent under the approved restore interval. Missing, stale, mismatched, or over-policy evidence blocks deployment. **The controller does not fetch the backup object, hash backup bytes itself, or execute a restore test.** Those records remain assertions supplied by the selected backup system. Before deployment activation, an independently operated backup verifier must produce trustworthy evidence tied to the actual encrypted off-host backup and a real tested restore. Do not treat a syntactically valid JSON record as proof of backup safety.

Retention, cadence, RPO/RTO, key custody, restore interval, host sizing, per-service limits, log rotation, readiness budget, migration compatibility approval, maintenance window and recovery authority must come from recorded owner decisions and measurements. The implementation invents no production values.

## 7. Deployment preflight and readiness checks

Before the controller is imported, the workflow verifies the downloaded manifest checksum, exact checkout commit and Git tree, and a clean checkout with no modified, ignored, or untracked files. The manifest is kept under the runner temporary directory outside the source checkout. The controller repeats the commit/tree/cleanliness checks and verifies that its Compose and controller source files are tracked and unchanged. Protected host policy, backup evidence, and service env files are supplied separately outside the source tree and are governed by the recorded deployment configuration revision. For an update, the tested commit must descend from the last successfully recorded release. The manifest and checksum are bound to the current repository, main commit, workflow run and attempt; a stale or mismatched manifest is rejected. All three digest-pinned images are pulled before mutation and their image/config IDs, revision labels and platform are compared with the CI manifest. The host must use Docker Compose 2.39.4 or newer for the validated deployment contract and JSON config behavior.

The controller reads the current Alembic revision from PostgreSQL using the exact Backend image, then requires an owner-recorded migration compatibility decision matching the observed current revision, target head and target commit. It checks the approved database endpoint using separate API, Manager, and Migration identities. When a prior release exists, a second decision must match both releases, schema heads, and each release's deployment configuration identity. Until the controller can retain and restore historical protected host configuration, application-only rollback is permitted only when the previous and target effective configuration identities are identical and the actual database head is covered by the approved compatibility record. Otherwise recovery is `RECOVERY_REQUIRED`; no further mutation is attempted. A database downgrade is never attempted.

The stable PostgreSQL volume must already exist under its approved name. If the Compose project already has a PostgreSQL container, the controller verifies that it mounts exactly that volume at `/var/lib/postgresql/data`. It does not create, replace or delete persistent database storage as part of preflight.

After all five Compose services report `running` and `healthy`, one external smoke check verifies HTTPS `GET /` on the configured origin and `OPTIONS /api/v1/auth/login`. The latter sends the required authorization, content-type, idempotency and request-ID headers and verifies that the response preserves the same HTTPS origin and API path. Both probes share the explicit `readiness_timeout_seconds` budget. The smoke is an acceptance check of the preconfigured ingress; this repository does not configure the host, DNS, TLS or reverse proxy.

### Runtime health and telemetry signals

API and Manager processes emit newline-delimited JSON to stdout through the allowlisted formatter. Use the approved host/container log access path; keep production log-size and retention inputs measured and explicitly configured through the protected deployment environment. The log driver does not create a central metrics store or alert policy.

| Event | Fields and source | Operational meaning and limits |
|---|---|---|
| `api_request_completed` | HTTP method, route template, response status, measured `duration_ms`; API middleware | Per-request latency observation grouped by route template/status. Route templates omit concrete path identifiers. This is not an SLO or percentile calculation. |
| `api_dependency_health` | Dependency label (`database`, `auth_schema`, or `callback_cleanup`) and observed status; `/health/ready` | A point-in-time readiness result for the named probe. A healthy database probe does not prove schema/grant compatibility beyond the checks performed by readiness. |
| `manager_group_running`, `manager_group_stopped`, `manager_group_progress`, `manager_group_degraded`, `manager_group_recovered`, `manager_group_fatal` | Bounded Manager group/lifecycle labels; progress count and measured interval where applicable; Supervisor | Lifecycle and loop-progress observations. `progress_interval_ms` is an observed interval, not a deadline, threshold, or SLO. Progress does not prove a business operation or database cleanup completed. |
| `admin_job_state_snapshot` | PostgreSQL-backed queued, running, completed, and failed counts; emitted during an authorized Admin Dashboard read | A real aggregate snapshot at request time, not a continuously sampled queue metric. It contains no Job or Worker identifiers. |

The formatter emits only explicitly allowlisted scalar fields and omits request bodies, concrete URLs, domain identifiers, credentials, and exception text. Do not infer an alert threshold, percentile, continuous scrape, or missing metric from absent events. The repository defines no metrics backend, retention duration, alert thresholds, or production SLO; these require separately measured and approved operational policy.

## 8. Recovery

Application rollback is issued as a single targeted Compose command for `frontend api manager simulator` with `--no-deps`; PostgreSQL is never a target of recovery. Immediately before and after that command, the controller compares PostgreSQL container ID and image ID plus the configured image reference and the approved named volume's name, creation time, driver, and scope. It also requires the PostgreSQL container to remain mounted on that exact volume. Any difference stops recovery and records `RECOVERY_REQUIRED`. Recovery is not reported complete until the four application services are healthy on the previous release's exact image IDs and the database revision, configuration identity, and ingress checks pass. No PostgreSQL container replacement, volume replacement, database restore, downgrade, or volume deletion is attempted.

| Situation | Safe response |
|---|---|
| CI/gate/archive verification fails | Do not publish or deploy. Use the exact workflow failure logs; fix the cause without suppressing checks. |
| Registry pull is unavailable or tag conflicts | Publisher stops without a complete manifest. Restore registry access or reconcile the conflicting package under owner policy; do not delete or overwrite blindly. |
| Partial image publication | No release manifest is created. Inspect the three package digests, then retry only after the expected identities are confirmed. |
| Preflight/backup evidence fails | No migration or service update occurs. Supply valid owner-approved inputs and independently verified evidence. |
| Migration command fails or times out | Controller records `RECOVERY_REQUIRED` because database completion may be unknown. Inspect PostgreSQL and migration logs through a protected channel; never run an automatic downgrade. |
| Compose service update returns a failure | The daemon may have applied only part of the requested update. Controller records `RECOVERY_REQUIRED` and blocks subsequent mutation until an operator reconciles running services and the database; it does not blindly retry or claim rollback. |
| Readiness fails after Compose update returned successfully | If the prior configuration identity and target schema are verified compatible, controller may restore only the previous image digests using the unchanged effective configuration. A failed or timed-out recovery becomes `RECOVERY_REQUIRED`. Database remains at its migrated version. |
| Host/runner terminates while record is `IN_PROGRESS` or `RECOVERY_REQUIRED` | Keep the host state and lock record intact. Inspect running services, PostgreSQL migration head and host logs; document a reconciliation decision before clearing/replacing state. |
| Deployment state write fails | Treat outcome as unknown. Inspect the host and database before any rerun; the controller cannot claim success without durable state. |

## 9. PR #98 final remediation evidence

PR #98 remains Draft; no publication or deployment was performed. The final remediation source commit 0412bf1e1676887661b0fbe943e6f6d6f2a81a83, based on 3c379f6fcb9b50276c0e9fd1026ad2f7b3ede80f, was tested as merge commit 4a5e3dee522ffbba8c397022675f60eeecc98ad9 with Git tree 14b41e51c20514a85f45fe793bebdabc5a58bb29.

- [Compose CI/CD run #130](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46858831788): 2,280 backend/PostgreSQL tests passed; source/action/Compose, Simulator, Frontend test/typecheck/build, PowerShell, five-service smoke/image build, archive restore verification, and the Required technical quality gate passed.
- [Concurrency run #57](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46858831723): three repetitions of seven suites passed (317 per round; 951 total; no skips, failures, or errors).
- Local Python test execution: **NOT_RUN** (uv unavailable; py -3.11 -m pytest returned Access Denied).
- Effective repository/organization activation flags: **NOT_VERIFIED**. Publication, main-only archive retention, and deployment jobs skipped because the tested event was a pull request. That event-level skip is not evidence that the flags are disabled; verify them before considering activation.

## 10. Activation checklist

- [ ] Independent L1 review and PR merge under existing repository policy.
- [ ] Exact-HEAD CI passes, including Compose contract render, Python tests, disposable local-registry round-trip, actionlint, Ruff, dependency audits, and all preserved mandatory jobs.
- [ ] Select and provision the Linux host, DNS/domain, TLS, firewall, ingress and loopback proxy route; test `/api/` path preservation.
- [ ] Resolve DEVOPS-05 D4 without assuming a runner label or `self-hosted` metadata proves isolation. Provision and independently verify the dedicated runner identity, repository/workflow access restrictions, isolation, Docker root-equivalent access controls, updates, and recovery procedure; then record the owner decision references.
- [ ] Create/configure the three approved repository-linked GHCR packages and define the authorized writer/conflict policy. No credentials in host config.
- [ ] Provision API, Manager, PostgreSQL and migration roles/grants through the accepted database process; verify each identity and least privilege.
- [ ] Measure host CPU/RAM/disk/network and five-service limits; record logging and readiness budgets. Do not use placeholder values.
- [ ] Approve a migration compatibility/maintenance procedure and explicit recovery authority.
- [ ] Operate encrypted off-host backups, verify real backup bytes, complete and record a real restore drill, and approve retention/cadence/RPO/RTO/key custody.
- [ ] Populate protected host config/evidence files and verify file ownership/mode, redaction, stable Compose project and existing PostgreSQL volume identity.
- [ ] Record a nonsecret deployment configuration revision and measured positive finite operation budgets in protected host policy; increment the revision whenever any protected input changes, including secrets.
- [ ] Run a controlled preflight on the intended host while both activation flags remain disabled; verify effective Compose output without logging it and verify expected runtime roles/networking.
- [ ] Separately authorize and enable registry publication. Confirm the first main release archive and GHCR digests match exactly.
- [ ] Separately authorize deployment only after publication verification; keep `GPM_PHASE2_ENABLED=false`.
- [ ] Review the durable release result, backup evidence, migration head, five healthy services and external HTTPS ingress before declaring the deployment successful.

Until all required items are completed and their approvals are recorded, leave `GPM_REGISTRY_PUBLISH_ENABLED` and `GPM_DEPLOY_ENABLED` disabled. Current implementation evidence is not live infrastructure evidence.
