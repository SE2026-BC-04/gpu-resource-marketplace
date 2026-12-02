# Compose CD Operations and Activation Runbook

**Status:** Implementation documentation for `feat/devops-compose-cd`. Exact-head CI, infrastructure provisioning, registry publication, deployment, and backup restore remain pending. Do not use this document as evidence that any live operation occurred.

## 1. Pipeline behavior

The repository keeps exactly two workflows:

- `.github/workflows/ci-cd.yml` — required CI, exact-image archive/round-trip, main archive retention, and the two separately gated CD jobs.
- `.github/workflows/test-concurrency.yml` — specialized concurrency regression.

`publish-verified-images` consumes the image tar, checksum, provenance and artifact ID from the same successful workflow run and attempt. It tags and pushes those restored images; it does not rebuild them. It verifies all three package digests by pulling them back, compares image/config identity and source labels, and writes a release manifest only after every image passes.

`deploy-and-record` runs only after complete publication when its independent flag is enabled. It must run on the configured self-hosted Linux host. One controller lock covers preflight, backup-evidence validation, migration, Compose update, service and public-ingress health checks, app-only recovery and durable result recording. The controller refuses an unresolved prior `IN_PROGRESS` deployment record.

## 2. Activation gates

Keep these repository variables absent or set to a value other than the exact lowercase string `true` until separately authorized:

- `GPM_REGISTRY_PUBLISH_ENABLED` — controls GHCR publication.
- `GPM_DEPLOY_ENABLED` — independently controls deployment.

Publisher also requires `GPM_REGISTRY_PUSH_ATTEMPTS` to be explicitly set from 1 through 99. It has no implicit retry count. Deployment requires `GPM_PHASE2_ENABLED=false`; any other value blocks the controller. A successful CI run or publication does not activate Phase 2.

Before enabling publication, an owner must configure the approved repository-linked GHCR packages and decide their visibility and writer policy. The workflow is the intended sole automated writer. Registry publication is not performed by this implementation branch.

Before enabling deployment, resolve every item in [Section 9](#9-activation-checklist). The deployment job must use a dedicated self-hosted Linux runner label (`GPM_DEPLOY_RUNNER_LABEL`) attached to the selected host. The runner must have Docker Engine/Compose, Python 3, `sha256sum`, host configuration files and the exact required host environment variables. It must not be a general-purpose runner shared with untrusted workloads.

## 3. Release and provenance records

The image provenance manifest distinguishes source, base, tested merge commit, and Git tree SHAs, and includes workflow run/attempt, repository, archive artifact identity, archive checksum, image IDs/config digests, source revision labels, and platforms. The release manifest records the required quality-gate run, the expected Alembic head, package tags, registry manifest digests, pull-back verification, and all three service images.

The release JSON and SHA-256 checksum are integrity/provenance records, not a cryptographic signature or signed software attestation. Preserve the exact CI run and retained image archive alongside the manifest. Do not infer image identity from a mutable tag; deployment references full registry digests only.

If a push returns an unknown outcome, the publisher checks the registry tag before any retry. It stops on unreadable/ambiguous registry state or a conflicting image identity. It does not delete partial packages. A complete release manifest is absent unless all three images have been verified by digest.

## 4. Host configuration boundaries

The self-hosted runner environment must provide the nonsecret control inputs required by `DeploymentInputs.from_environment`: repository identity, HTTPS public API origin, deployment enable/Phase 2 flags, paths for release/config/policy/evidence files, Compose root, state directory, lock path, stable Compose project and PostgreSQL volume names, and expected host identity. The workflow supplies the downloaded release-manifest path and deployment flag. Keep credentials out of runner-level variables and GitHub Actions logs.

`GPM_DEPLOY_ENV_FILE` is a protected, nonsecret Compose interpolation file. It supplies the stable project and volume names, API/Frontend loopback ports, exact env-file paths, measured CPU/memory limits for all five services, and bounded logging values. Deployment runs only the standalone production `compose.deploy.yaml`; it never merges local-development `compose.yaml`, so local API, Manager, and PostgreSQL environment entries cannot enter the production model. Source validation rejects inline environment declarations for those services and checks that each receives only its own protected `env_file`. The Compose renderer output is captured for contract checks and never logged or uploaded because it may include service env-file values. Release image digests and the public API origin are injected from the release manifest and approved host configuration for each deployment; no per-release manual image-tag edit is required. The controller creates a short-lived mode-0600 interpolation file and removes it after each Compose command.

Store actual service configuration only in separate host-managed, mode-0600 env files:

- API: API runtime DB role `gpm_api_app`, API JWT and cursor secrets, exact CORS origin, and other API settings.
- Manager: Manager runtime DB role `gpm_manager_app` and only Manager settings; no API JWT/cursor keys.
- PostgreSQL: only its own bootstrap database/user/password variables.
- Migration: exactly `GPU_MARKETPLACE_DATABASE_URL` with a separate migration identity.

The controller rejects missing, symlinked, incorrectly permissioned or mis-scoped files, wrong DB role identities, API CORS drift, and a migration identity shared with API or Manager. Do not put these env files in Git, Actions artifacts, image layers, build arguments, or the Frontend runtime config. Docker administrators can inspect container environment; host access and rotation must be managed accordingly.

The standalone production manifest keeps exactly five services. API and Manager use the same Backend digest. PostgreSQL has no published port and remains on the private database network. Simulator receives no database identity and remains outside that network. A host HTTPS ingress should route `/` to Frontend and `/api/` to API, preserving the entire request path; `GPU_MARKETPLACE_PUBLIC_API_URL` is the HTTPS origin only (for example `https://market.example`), with no `/api/v1` suffix. The existing Frontend clients append `/api/v1`.

## 5. Database and deployment order

The controller verifies the current stable PostgreSQL volume exists and refuses a changed volume name. It never runs `down --volumes`, deletes volumes, or automatically downgrades the database.

The migration runs once from the exact verified Backend image, on the Compose database network, using only the migration env file. It then confirms the database Alembic version equals the one-head revision recorded in the release manifest. Migration failure/partial outcome stops the release and requires operator reconciliation; it does not trigger an application-image rollback as if the database were unchanged.

After successful migration, Compose updates the five services by digest with `--pull always --no-build`. Readiness requires each of `frontend`, `api`, `manager`, `simulator`, and `postgres` to be running and report Docker health `healthy`. A readiness failure may restore only the prior successful application image digests. It never reverses a database migration. With no previous successful release, the controller records operator action required.

The result record is written atomically and durably under the deployment state directory while the host lock is held. A process termination can leave `IN_PROGRESS`; the next run fails closed. An operator must inspect the database, running containers, and last stage before resolving that state. Do not remove the record or retry blindly.

## 6. Backup-evidence boundary

The host policy and backup-evidence JSON files must be protected regular files. The controller checks explicit policy fields and matching backup identity, recorded checksum syntax, encrypted/off-host and integrity flags, timestamps, and restore-test status/age. The restore record must identify the same backup and a separate disposable restore target. **The controller does not fetch the backup object, hash backup bytes itself, or execute a restore test.** Those records are assertions supplied by the selected backup system. Before deployment activation, an independently operated backup verifier must produce trustworthy evidence tied to the actual encrypted off-host backup and a real tested restore. Do not treat a syntactically valid JSON record as proof of backup safety.

Retention, cadence, RPO/RTO, key custody, restore interval, host sizing, per-service limits, log rotation, readiness budget, migration compatibility approval, maintenance window and recovery authority must come from recorded owner decisions and measurements. The implementation invents no production values.

## 7. Deployment preflight and readiness checks

Before any migration, the controller requires the checked-out Git `HEAD` to equal the manifest's exact tested main commit. For an update, that commit must descend from the last successfully recorded release. The release manifest and its checksum are bound to the current repository, main commit, workflow run and attempt; a stale or mismatched manifest is rejected. All three digest-pinned images are pulled before mutation and their image/config IDs, revision labels and platform are compared with the CI manifest. The host must use Docker Compose 2.39.4 or newer for the validated deployment contract and JSON config behavior.

The controller reads the current Alembic revision from PostgreSQL using the exact Backend image, then requires an owner-recorded migration compatibility decision matching the observed current revision, target head and target commit. When a prior release exists, a second decision must match both releases and schema heads before migration. This is also required before application-only recovery; a database downgrade is never attempted.

The stable PostgreSQL volume must already exist under its approved name. If the Compose project already has a PostgreSQL container, the controller verifies that it mounts exactly that volume at `/var/lib/postgresql/data`. It does not create, replace or delete persistent database storage as part of preflight.

After all five Compose services report `running` and `healthy`, one external smoke check verifies HTTPS `GET /` on the configured origin and `OPTIONS /api/v1/auth/login`. The latter sends the required authorization, content-type, idempotency and request-ID headers and verifies that the response preserves the same HTTPS origin and API path. Both probes share the explicit `readiness_timeout_seconds` budget. The smoke is an acceptance check of the preconfigured ingress; this repository does not configure the host, DNS, TLS or reverse proxy.

## 8. Recovery

| Situation | Safe response |
|---|---|
| CI/gate/archive verification fails | Do not publish or deploy. Use the exact workflow failure logs; fix the cause without suppressing checks. |
| Registry pull is unavailable or tag conflicts | Publisher stops without a complete manifest. Restore registry access or reconcile the conflicting package under owner policy; do not delete or overwrite blindly. |
| Partial image publication | No release manifest is created. Inspect the three package digests, then retry only after the expected identities are confirmed. |
| Preflight/backup evidence fails | No migration or service update occurs. Supply valid owner-approved inputs and independently verified evidence. |
| Migration command fails or head differs | Controller records database state requiring operator reconciliation. Inspect PostgreSQL and migration logs through a protected channel; never run an automatic downgrade. |
| Service update/readiness fails after migration | If a prior successful release exists, controller attempts a digest-only application rollback. Database remains at the migrated version. Check compatibility before any manual action. |
| Host/runner terminates while record is `IN_PROGRESS` | Keep the host lock/state intact. Inspect running services, PostgreSQL migration head and host logs; document a reconciliation decision before clearing/replacing state. |
| Deployment state write fails | Treat outcome as unknown. Inspect the host and database before any rerun; the controller cannot claim success without durable state. |

## 9. Activation checklist

- [ ] Independent L1 review and PR merge under existing repository policy.
- [ ] Exact-HEAD CI passes, including Compose contract render, Python tests, disposable local-registry round-trip, actionlint, Ruff, dependency audits, and all preserved mandatory jobs.
- [ ] Select and provision the Linux host, DNS/domain, TLS, firewall, ingress and loopback proxy route; test `/api/` path preservation.
- [ ] Provision a dedicated self-hosted runner identity and validate its isolation, Docker access, updates, and recovery procedure.
- [ ] Create/configure the three approved repository-linked GHCR packages and define the authorized writer/conflict policy. No credentials in host config.
- [ ] Provision API, Manager, PostgreSQL and migration roles/grants through the accepted database process; verify each identity and least privilege.
- [ ] Measure host CPU/RAM/disk/network and five-service limits; record logging and readiness budgets. Do not use placeholder values.
- [ ] Approve a migration compatibility/maintenance procedure and explicit recovery authority.
- [ ] Operate encrypted off-host backups, verify real backup bytes, complete and record a real restore drill, and approve retention/cadence/RPO/RTO/key custody.
- [ ] Populate protected host config/evidence files and verify file ownership/mode, redaction, stable Compose project and existing PostgreSQL volume identity.
- [ ] Run a controlled preflight on the intended host while both activation flags remain disabled; verify effective Compose output without logging it and verify expected runtime roles/networking.
- [ ] Separately authorize and enable registry publication. Confirm the first main release archive and GHCR digests match exactly.
- [ ] Separately authorize deployment only after publication verification; keep `GPM_PHASE2_ENABLED=false`.
- [ ] Review the durable release result, backup evidence, migration head, five healthy services and external HTTPS ingress before declaring the deployment successful.

Until all required items are completed and their approvals are recorded, leave `GPM_REGISTRY_PUBLISH_ENABLED` and `GPM_DEPLOY_ENABLED` disabled. Current implementation evidence is not live infrastructure evidence.
