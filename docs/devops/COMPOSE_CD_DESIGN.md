# DEVOPS-05 — Docker Compose Continuous Delivery and Deployment Design

**Status:** Proposed design package; owner decisions and deployment prerequisites remain open. This document does not authorize implementation, registry publication, deployment, or Phase 2 activation.

**Baseline:** `main@9461696aac110b567604345cdc657b44a4490ebe`
**Git tree:** `c4c40b8dd7dca0dcfa4c8db57311f34b7f51d1a6`
**Verified main CI:** [Compose CI/CD run #46629346775](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46629346775), 9/9 jobs passed.
**Scope:** Design extension to the accepted Docker Compose CI/CD pipeline. No workflow, Compose, Dockerfile, application, schema, credential, repository setting, or deployment change is included.

## 1. Executive design

Keep `.github/workflows/ci-cd.yml` as the only primary pipeline and `.github/workflows/test-concurrency.yml` as the specialized concurrency workflow. On an accepted `main` push, the existing workflow should test and archive the exact three application images, pass `Required technical quality gate`, then publish those archived images to GHCR by retagging and pushing them. It must not rebuild images during publication. The registry digests and their provenance form one release manifest. A deployment job may use that manifest only after a separate application-deployment authorization and the configured production environment gate.

The target is a single Linux host running the existing five Compose services. It uses a stable Compose project name and persistent PostgreSQL volume. An HTTPS ingress routes browser traffic to the Frontend and API; PostgreSQL, Manager, and Simulator remain private. No new long-lived Compose service is proposed. Database backups, host sizing, secret-file support, package visibility, deployment authentication, and release/rollback policy need owner decisions before deployment implementation.

Registry publication and deployment are disabled by this design. A successful CI run does not authorize deployment or activate Phase 2 Manager/Simulator behavior.

## 2. Current repository assessment

### 2.1 Verified CI/CD and image archive

The accepted baseline has one primary workflow, `ci-cd.yml`; the retired `foundation.yml` is absent. The nine jobs in the verified main run cover source/lock/Compose validation, backend and PostgreSQL tests, Simulator tests, Frontend tests/typecheck/build, PowerShell setup regression, five-service Compose smoke, image archive round-trip, the required technical gate, and main-only archive retention.

The current pipeline:

- Tests the exact PR merge tree or exact main commit and records source, base, tested commit, and Git tree separately.
- Builds and exercises `frontend`, `backend`, and `simulator` images in the Compose integration job. API and Manager share the same Backend image.
- Labels those images with the source repository and tested revision; records image IDs in `image-provenance.json`.
- Saves the three tested images to a tar archive, computes a SHA-256 checksum, downloads/restores the archive in another job, and verifies provenance and image identity.
- Retains the verified main archive as a GitHub Actions artifact for 30 days. The transport artifact is shorter-lived and is intended for same-run transfer.
- Uses a disposable, unique Compose PostgreSQL project in CI, per-run credentials and marker, a dynamic loopback port, and project-scoped cleanup.
- Has no GHCR push or deployment step. Workflow permissions are currently read-only; the validation job rejects publication/deployment write permissions.

The post-merge run above is the final baseline evidence for this design. Its successful archive-retention job checks that the retained artifact belongs to the exact `main` commit/tree and that it contains exactly the three tested application images. Existing runtime and DB smoke evidence is not proof of a production deployment.

### 2.2 Compose topology and runtime boundaries

`compose.yaml` defines exactly five services:

| Compose service | Current role and boundary |
|---|---|
| `postgres` | PostgreSQL 16.15 pinned by digest; persistent named volume `postgres-data`; `pg_isready` healthcheck. Current host binding is loopback for local development. |
| `api` | FastAPI process using the shared Backend image; waits for PostgreSQL health; currently published only on a loopback host port. |
| `manager` | Separate process using the same Backend image as API; currently has no configured Phase 2 group-runner composition in `manager/__main__.py`; no public port. |
| `simulator` | Separate Python service; attached to the application network but not the PostgreSQL network and has no DB credentials. Its dispatch route fails closed without the purpose-scoped token. |
| `frontend` | Production Vite assets served by Node; currently published only on a loopback host port. |

Compose networks already separate browser ingress, application traffic, database traffic, and host-published API/PostgreSQL ports. The Simulator is not attached to the database network. Keep this separation. A deployment override must not expose PostgreSQL, Manager, or Simulator to the public network.

`compose.yaml` currently builds images for local/CI use and uses tag-based image interpolation. Manager uses `pull_policy: never` so it consumes the Backend image built/pulled for API. A production configuration needs a reviewed override that uses full GHCR digest references, disables `build`, and gives API and Manager the identical Backend digest. It must preserve the five-service topology and stable database volume.

### 2.3 Frontend API URL, configuration, and secrets

The local development configuration passes `VITE_API_BASE_URL` as a build argument. The Frontend runtime server also reads `GPU_MARKETPLACE_PUBLIC_API_URL` and serves `/runtime-config.js` with `Cache-Control: no-store`; the browser runtime setting takes precedence over the Vite build fallback. The runtime URL must be an absolute HTTP(S) URL without credentials. This allows a verified Frontend image to be promoted without embedding environment credentials or rebuilding it for a different host.

Preferred deployment routing is one public HTTPS origin:

- `/` routes to Frontend.
- `/api/` routes to API.
- `GPU_MARKETPLACE_PUBLIC_API_URL` is set to the public same-origin API base, for example `https://market.example/api/v1`.
- API CORS is restricted to the exact public Frontend origin; it is not used as an authorization boundary.

TLS termination may be provided by an existing external ingress or a host-managed reverse proxy. No reverse-proxy container is added to Compose. The actual domain, ingress owner, certificate renewal and firewall are not yet known. If an external ingress cannot reach loopback-bound host ports, its secured host-to-proxy route must be designed before changing the bindings; never expose PostgreSQL to solve ingress connectivity.

`.env.example` is explicitly local-development configuration. Its API and Manager DSNs use the development bootstrap/owner login and are not a production role configuration. Production API and Manager connections must use separate `gpm_api_app` and `gpm_manager_app` identities and grants as specified by the database design; the migration/owner identity must not be used by either runtime process.

Current application settings read secrets from environment variables; they do not generally implement Compose `*_FILE` loading. Compose file secrets cannot be treated as wired merely by declaring them. A future implementation must either add and test narrowly scoped file-secret support or select a host-managed protected environment file and document its exposure limits. Do not commit secrets, put them in image layers/build args, send them to PR jobs, place credentials in Frontend runtime configuration, or print them in deployment logs.

### 2.4 Database, migrations, health, and activation

- PostgreSQL data lives in the named `postgres-data` volume. Use the same Compose project name across releases so the volume identity does not change. Deployment/rollback commands must never use `down --volumes`, remove a named volume, or treat the database as an image artifact.
- CI validates one Alembic head and exercises migrations against disposable PostgreSQL. Production migrations must run once, as a separately controlled operation using an owner/migration DSN. API startup must not run migrations. Runtime API/Manager identities remain separate and least-privileged.
- Current healthchecks are useful but limited: Postgres `pg_isready` indicates server readiness; API `/health/ready` and Manager healthcheck test DB connectivity; Frontend checks its HTTP listener; Simulator exposes health endpoints. These checks do not prove schema compatibility, runtime grants, all Manager loops, backup validity, or user journey correctness.
- NFR states that backups are not an MVP feature and any future backup containing historical data needs an expiry policy. Therefore backup policy is a deployment-readiness decision, not an existing project guarantee. The product's 23-day Job/audit retention rule does not set backup retention.
- The TV1 Phase 2A handoff marks `G5 DEPLOY` as `NOT_READY` pending load/recovery/security/observability evidence, the production ingress assumption and a separate release decision. Preserve that gate.
- No Phase 2 group runner is wired by the current Manager entrypoint, and current Compose does not provision the Manager dispatch token or Simulator signing keys. Do not add these secrets or enable scheduling, dispatch, callbacks, finalization, or Simulator execution as part of CD design implementation.

### 2.5 Known deployment gaps

| Area | Current evidence | Gap before deployment |
|---|---|---|
| Registry | Exact tested image archive and main retention exist; GHCR publishing does not. | Choose package ownership/visibility, implement publish/digest verification, agree retention and rollback references. |
| Host / ingress | Compose local ports bind loopback; there is no deployment host or public TLS route in the repo. | Select host/provider, domain, firewall, HTTPS ingress and deployment identity. |
| Image promotion | Build/test/archive/round-trip exists in CI. | Add main-only publish that consumes that run's archive without rebuilding. |
| Deployment Compose | Base Compose supports local builds and mutable tags. | Add an override/config strategy that pins each application image by registry digest and cannot build. |
| Runtime configuration | Frontend runtime public API URL exists; backend/Manager settings are environment-based. | Provision environment-specific nonsecret URL and secrets without placing them in image or Git. |
| Database backup | Persistent volume exists, backup job/service does not. | Approve backup, off-host copy, encryption, retention, restore drill, RPO/RTO and restore authority. |
| Migrations | Migration graph and disposable-DB checks run in CI; no production migration host/runbook exists. | Define compatibility gate, migration owner credential, serialization, pre-change backup, and stop/restore procedure. |
| Observability | Health endpoints and redacted application logs exist. Compose has no explicit bounded logging policy or central metrics/alert configuration. | Set host log rotation/storage limits and alerts after resource/retention budgets are approved. |
| Phase 2 | Manager/Simulator components exist, but production runtime composition/credentials are not configured. | Separate owner authorization, integration acceptance and activation gate. |

## 3. Target architecture and release flow

The architecture extends, rather than replaces, the accepted CI workflow:

```mermaid
flowchart TD
    PR[Pull request] --> CI[Read-only CI jobs]
    MAIN[Push to protected main] --> CI
    CI --> COMPOSE[Compose smoke builds and exercises three app images]
    COMPOSE --> ARCHIVE[Save checksum and image provenance]
    ARCHIVE --> ROUNDTRIP[Restore and verify exact image IDs]
    CI --> GATE[Required technical quality gate]
    ROUNDTRIP --> GATE
    GATE --> PUB{Main push and publication explicitly enabled?}
    PUB -->|No| RETAIN[Retain verified main archive]
    PUB -->|Yes| GHCR[Publish the archived images to GHCR]
    GHCR --> DIGEST[Resolve registry digests and compare image identities]
    DIGEST --> MANIFEST[Create release manifest and provenance]
    MANIFEST --> PREFLIGHT[Validate authorized deployment target]
    PREFLIGHT --> ENV{Production environment authorization}
    ENV --> BACKUP[Verify approved backup/restore preconditions]
    BACKUP --> MIGRATE[Run compatible Alembic migration once]
    MIGRATE --> UPDATE[Update five services by digest with Compose]
    UPDATE --> READY[Readiness and deployment smoke]
    READY --> RECORD[Record deployment and rollback references]
    READY -->|Failure| RECOVERY[Stop, use compatible prior image or operator-led restore]
```

For PRs, only the read-only verification path runs. For a trusted push to `main`, all current CI jobs, the tested-image archive, round-trip and required quality gate remain mandatory. The publish job must depend on the successful gate and verified archive. The deployment job is a later job in the same `ci-cd.yml`, not a new workflow and not a Human Review job; it remains disabled until the owner authorizes it and a production environment is configured.

Current workflow order places archive round-trip before `Required technical quality gate`, because the gate requires its result. Publication follows the gate and consumes the same-run archive. No CI job or main push deploys by implication.

## 4. GHCR publication and release provenance

### 4.1 Package layout, access, and visibility

Proposed organization/repository-linked packages:

```text
ghcr.io/se2026-bc-04/gpu-resource-marketplace-frontend
ghcr.io/se2026-bc-04/gpu-resource-marketplace-backend
ghcr.io/se2026-bc-04/gpu-resource-marketplace-simulator
```

The proposed names follow GHCR's `ghcr.io/NAMESPACE/IMAGE_NAME` form; their ownership and final names remain subject to TV1 approval. The Backend package is shared by API and Manager. The publication job should use the repository-scoped `GITHUB_TOKEN`, with `contents: read` and `packages: write` only in that job. Do not create a personal access token for CI publication. Link each package to this repository so package access can be managed with the repository relationship. Package visibility still needs TV1 approval: public visibility avoids a registry credential on a public-repo host but makes images anonymously pullable; private visibility reduces access but requires a carefully scoped registry-read path for deployment. No visibility or package setting is changed by this design task.

The current workflow's validation step rejects all `packages: write` and `deployments: write` declarations. The implementation task must revise this guard narrowly: allow the exact publisher job's `packages: write` only when its trusted-main condition and quality-gate dependency are present; reject such permissions in every other job, especially PR jobs. Preserve `contents: read`, immutable action SHA pins, no `pull_request_target`, and no write permission for general CI. Add negative workflow tests for PR events, non-main refs, missing gate dependency, unexpected jobs, and deployment permissions.

### 4.2 Build once, publish the verified archive

The publisher consumes `compose-image-transport-<run_id>-<attempt>` from the same accepted main run. It must:

1. Assert event is `push`, ref is `refs/heads/main`, source SHA equals the tested commit SHA, and the required quality-gate result is success.
2. Download the exact artifact for that run/attempt; verify the tar checksum and the source/tree/run provenance record.
3. Require exactly `frontend`, `backend`, and `simulator`; verify their image IDs and `org.opencontainers.image.revision` labels match the tested commit. Do not run `docker build`, Compose `build`, or buildx during publication.
4. Retag the loaded tested images to their GHCR package names and a traceability tag based on the source commit SHA; push those same local image configurations.
5. Resolve and record each registry manifest digest. Pull each image back by digest and compare its image/config ID and revision label with the tested archive before marking publication complete.
6. If a source-SHA tag already exists, accept it only if its verified digest and image identity match the expected release. A conflicting existing tag fails closed; do not overwrite it, delete versions, or publish a mutable `latest` tag for deployment.

The registry digest, not a tag, is the deployment identifier. The commit tag is for traceability; a tag is not assumed immutable. Deploy configuration and recovery records use `repository@sha256:...` for all three images. Until a multi-platform build is tested, record and deploy only the platform actually built/tested by CI; do not imply cross-architecture equivalence.

### 4.3 Release manifest and provenance

Create one manifest only after all three pushes and digest round-trip checks succeed. Include at least:

- Repository, source commit SHA, source Git tree SHA, tested commit/tree, event, base SHA when applicable, workflow run ID/attempt, and successful quality-gate check/run URL.
- Archive artifact name, artifact digest, internal tar SHA-256, and verified per-image local image/config ID.
- For each service: service role, GHCR package, traceability tag, immutable registry digest, platform/architecture, image ID, source/revision label.
- Creation time, Alembic head expected for this image set, and deployment configuration version/hash when one exists.

Do not label an unverified build as a release. If publication is partial, leave already-pushed commit-tagged images quarantined/unreferenced: do not create the release manifest, do not deploy, and retry idempotently only after checking each existing digest. The release manifest is the completeness marker for the three-image set.

The current custom JSON provenance plus checksums are verified but are not a signed attestation. Recommended follow-up: attach a GitHub artifact attestation for the release manifest/images when publisher permissions and plan support are confirmed. That adds `id-token: write` and `attestations: write` only to the publisher job and requires verification in the deployment preflight. Do not broaden those permissions to CI or PR jobs.

### 4.4 Retention

Keep the existing verified main archive behavior during the transition. Its current retention is 30 days; it is a CI artifact, not durable release storage. GHCR retention must preserve every deployed digest and at least the previous known-good release for the owner-approved rollback window. A cleanup job must consult deployment records and never delete a currently deployed or rollback-referenced digest. The exact release count/age, storage budget, GHCR cleanup mechanism, and historical-data expiry policy require TV1 approval. The 23-day Job/audit retention rule does not automatically apply to image or backup retention.

## 5. Single-host Compose deployment

### 5.1 Host and process requirements

Target one operator-controlled Linux host/VM with Docker Engine and Docker Compose v2 capable of parsing and running the reviewed deployment Compose files. The current CI validates Compose v2.39.4 and builds Linux images; the first deployment must verify the chosen host architecture against the recorded image platform. Do not convert ADR-007's 8-vCPU/16-GiB load-test SUT into a production minimum or SLA: production CPU, memory, storage and network budgets remain unmeasured.

Before deployment, provision a stable hostname, restricted firewall, HTTPS ingress/certificate renewal, time synchronization, persistent encrypted storage, host disk alerts, off-host backup destination, and an operator recovery path. No host/provider/domain is currently selected. Docker daemon access is highly privileged; a deployment account that can control the Docker socket must be treated as root-equivalent and must not use a personal interactive account.

### 5.2 Deployment Compose override

Create and validate a production override (proposed name `compose.deploy.yaml`) alongside the existing `compose.yaml`; do not edit the current local-development defaults in this design task. The override should:

- Replace local tag/build references with required full GHCR digest references for Frontend, Backend, and Simulator; give API and Manager the identical Backend digest.
- Disable all `build` definitions so production `up` cannot rebuild. Require all three image references explicitly; missing digests fail before touching containers.
- Preserve the stable Compose project name and `postgres-data` volume. Do not rename the project per release.
- Remove PostgreSQL's published host port for production; database access is only through the Compose database network and controlled operator/migration procedure.
- Keep API and Frontend reachable only through the selected HTTPS ingress path. Manager and Simulator have no public host ports. Preserve Simulator's no-PostgreSQL network boundary.
- Keep PostgreSQL image upgrades separate from application releases. Do not change the pinned Postgres version or volume format as an incidental image update.
- Make restart policy, resource limits, shutdown grace periods, and log rotation explicit only after their lifecycle and measured host budgets are approved. Current Compose has no general restart/log-rotation policy; do not invent limits here.

Use `docker compose -f compose.yaml -f compose.deploy.yaml config --quiet` before migration or container update. Use `up`/targeted service recreation with `--no-build`; never run `down --volumes`. The operator-approved deployment command must use the exact release manifest and digest references, not a floating tag.

### 5.3 Network, HTTPS, and browser routing

Terminate public TLS at the selected existing external ingress or a host-managed proxy. Route the same public origin's `/` to Frontend and `/api/` to API. Do not add a sixth Compose service solely for reverse proxying. If the host proxy runs outside Compose, it should connect only to loopback-bound Frontend/API ports; database, Manager and Simulator remain unexposed. Set the exact public Frontend origin in API CORS.

Set `GPU_MARKETPLACE_PUBLIC_API_URL` at Frontend runtime to the absolute same-origin API URL. It is public configuration, never a credential. The immutable image's `VITE_API_BASE_URL` remains a build-time fallback for local development; the runtime config is what allows image promotion across hostnames without rebuild. Deployment checks must reject embedded username/password, token-like query parameters, or a non-HTTPS public URL.

### 5.4 Secret and deployment-credential boundaries

The current API, Manager and Simulator configuration consumes environment variables; secret-file support is not a verified capability. Before production, select and test one delivery model:

1. Preferred long-term: implement narrowly scoped secret-file loading and mount each secret only into the service that needs it; make the Postgres bootstrap password file-backed where supported; verify file ownership/mode and redacted errors. This is an application/config implementation task and is outside DEVOPS-05 docs-only scope.
2. Transitional alternative: a host-managed root-readable environment file outside the repository, with a documented threat model for Docker daemon/container inspection, permissions, rotation and backup. It is not equivalent to an isolated secret manager.

The deployment workflow must hold no credential in a PR job. The publishing job uses only its per-job `GITHUB_TOKEN`. The deploy job alone may access a protected GitHub `production` environment and a deployment credential. Prefer short-lived provider-issued authentication if the selected host supports it; otherwise use a dedicated deploy identity, restricted key/command, rotation and host-side audit. Never use a personal SSH key, broad PAT, or the database owner credential as the deploy identity.

With private GHCR packages, the deploy path needs `packages: read` somewhere. Prefer keeping registry access in the protected workflow job or use a dedicated read-only host credential only if direct host pulls are chosen. Do not store `packages: write` on the host. With public packages, anonymous pulls avoid that credential but expose all image versions; owner approval is required either way.

The application deployment authorization should be a protected GitHub Environment gate (branch restricted to `main`, required reviewers and prevent self-review where supported), not a custom Human Review job. Its settings and secrets are deployment prerequisites and are not changed here. `GPM_DEPLOY_ENABLED`/equivalent remains false until a separate owner decision. Registry publication also remains disabled until its own explicit authorization.

## 6. Migration, backup, and recovery strategy

### 6.1 Deployment serialization and migration

Serialize all production deployments with a non-canceling GitHub Actions concurrency group and a host-side lock around migration plus Compose update. Do not let a newer run cancel a migration/deployment already holding database or service ownership. The exact queueing policy and maintenance-window needs are pending.

For each release:

1. Validate the release manifest/digests and deployment config; confirm current deployment record and target DB identity.
2. Verify a recent, readable, encrypted, off-host backup and that restore prerequisites are available. If backup evidence is missing or stale by the approved policy, stop before mutation.
3. Check the new Alembic revision graph has one head; run migration compatibility tests against a restored copy and verify the current database revision/roles.
4. Apply an expand/contract migration compatible with the currently running application first. Run Alembic once using the separate migration/owner identity, never as API/Manager and never automatically at API startup.
5. Verify the migrated revision and runtime role access before changing application containers. Then update services with the manifest's digests and wait for the declared health/readiness checks.
6. Record before/after revision, release manifest, image digests, workflow/deployment run, health outcomes, operator/authorization, and any rollback action without recording secrets or customer data.

Do not deploy a migration whose compatibility with the old or new application is unknown. Do not auto-run Alembic downgrade. Do not drop or recreate the persistent volume.

### 6.2 Backup and restore

The database design's 23-day business-history retention and the NFR's backup note are distinct. NFR says backups are not an MVP feature; adding a production backup obligation needs explicit owner approval and a corresponding expiry policy for historical data inside backups.

Proposed minimum before enabling deployment: encrypted backups stored off-host, a documented retention/expiry schedule, integrity checks, a restore runbook, and a successful restore drill to an isolated target. `pg_dump`/`pg_restore` can provide logical archive/restore, but they do not by themselves establish point-in-time recovery. Decide whether the required recovery objective needs WAL archiving/base backups or an approved managed PostgreSQL service. Set RPO, RTO, cadence, encryption-key custody, access, retention, and restore-test frequency from owner requirements; this document assigns no numeric values.

Never treat a named Docker volume snapshot as a tested backup without PostgreSQL-consistent capture and a restore test. Never let CI/cleanup remove production volumes or backups.

### 6.3 Failure and rollback

- Before migration: on failed preflight/backup verification, stop with the old release untouched.
- During a compatible additive migration: stop rollout, preserve logs/DB state, and deploy the previous digest only if the schema is explicitly compatible with it.
- After app update but before readiness: restore previous verified image digests only after confirming schema compatibility; do not rebuild or use a tag that can move.
- If schema compatibility is uncertain or data integrity is at risk: stop traffic/mutations as the approved runbook requires, preserve the volume and evidence, and require operator-led recovery. Do not automatically downgrade or restore over the live database.
- Restore a backup only into an explicitly selected target after confirming the target identity and obtaining the approved incident authorization. Recovery may lose post-backup writes; that risk must be accepted against the approved RPO before restore.
- Keep the current and previous known-good manifests/digests until the approved rollback window closes. Do not prune them while any environment points to them.

## 7. Workflow job graph and permissions

| Future job | Trigger / dependency | Purpose and permission boundary |
|---|---|---|
| Existing CI jobs | PR and `main` push | Preserve current read-only jobs and tests exactly; no registry or deployment credentials. |
| `image-archive-roundtrip` | After Compose image build | Keep current checksum/provenance/image-ID verification; required by the quality gate. |
| `quality-gate` | After all existing required jobs | Keep current failure/cancel/missing/skip behavior. It remains required by main branch protection. |
| `retain-verified-main-archive` | Main push after gate and archive verification | Keep existing retention; this is evidence/rollback support, not permanent registry storage. |
| `publish-verified-images` | Main push only; after quality gate and archive validation; disabled until authorized | Download the exact same-run archive; `contents: read`, `packages: write`, and attestation permissions only if approved. No rebuild. No `deployments: write`. |
| `resolve-image-digests` | After complete publish | Pull/inspect each digest and compare config ID/revision against the tested archive. Partial publish cannot create a manifest. |
| `release-manifest` | After all digest checks | Generate manifest and provenance/attestation; upload as a run artifact and/or store as a package/release asset only after retention is agreed. |
| `deployment-preflight` | After manifest, only when deployment is authorized | Check host/Compose version, exact target, network, secrets presence without printing them, release manifest, DB identity/head, backup evidence, and maintenance lock. No database writes yet. |
| `migration` | After preflight and protected environment approval | One migration action under owner identity; stop on unknown compatibility or DB state. |
| `deploy-compose` | After migration verification | Transfer/pull only the digest-pinned images, then update the existing five services without build or volume removal. |
| `readiness-and-smoke` | After service update | Verify health/readiness, public HTTPS route, API route, DB/runtime role checks and Simulator isolation; use only approved non-destructive probes. |
| `record-deployment` | After smoke or failure | Record release/host/database/recovery evidence and previous known-good image references. |

The exact job IDs and matrix will be finalized during an authorized implementation task. The primary workflow stays `.github/workflows/ci-cd.yml`; no new primary workflow or Human Review job is proposed. Any new workflow permission is job-scoped and validated against the event/branch boundary. The publisher must never run on `pull_request`, a non-main ref, failed/skipped quality gate, missing archive, or unverified merge tree.

## 8. Implementation task breakdown

These are future tasks, not code authorization:

| Order | Task | Acceptance focus | Gate / owner |
|---|---|---|---|
| 0 | Resolve package, host, deployment auth, secrets, backup, logging and resource decisions below. | Written owner decision record; exact boundary and rollback. | TV1; cross-owner security/database ACK where affected. |
| 1 | Add main-only publisher job to existing `ci-cd.yml`. | No rebuild; archive checksum/source/tree/image IDs validated; publisher only after the required quality gate; PR/non-main jobs have no write permissions. | TV1 + independent DevOps/security review. |
| 2 | Verify GHCR images and create release manifest/attestation. | Exactly three image digests; pulled config IDs/revision match tested archive; retry/partial push tests; no mutable deploy references. | TV1; owner approves package access/retention. |
| 3 | Add digest-only `compose.deploy.yaml` and production runtime config. | Five services only; build disabled; API/Manager share digest; DB unexposed; stable volume; same-origin HTTPS API URL; secrets never appear in image or logs. | TV1, TV2 (DB), TV3 (Auth/secrets), TV5 (Simulator if activated). |
| 4 | Implement deployment identity and production environment gate. | No PR credentials; least-privilege authentication; locked main deployment; replay/retry safely bound to manifest. | TV1/security; host owner. |
| 5 | Establish backup and migration runbooks. | Verified restore drill, approved expiry/retention and RPO/RTO, one migration owner, compatibility and no-downgrade failure behavior. | TV2 + TV1; NFR/change-control update if policy becomes normative. |
| 6 | Deploy to an isolated staging host and exercise readiness/failure recovery. | Host/network, Compose health, DB role boundaries, exact digests, rollback decision matrix, log rotation and alarms. | TV1 + independent reviewers; no Phase 2 activation. |
| 7 | Separate application deployment authorization from Phase 2 activation. | Explicit release decision and separate Phase 2 G2/runtime acceptance; deployment cannot turn on Manager groups or Simulator credentials implicitly. | TV1 and affected module owners. |

## 9. Acceptance criteria for future CD implementation

1. All existing nine main CI/CD jobs and the required `Required technical quality gate` still pass; all existing foundation coverage/safety tests remain represented.
2. The publisher is skipped for PR, fork, non-main, failed/cancelled/skipped/missing required CI, and any main run lacking the exact verified archive. The publisher job has only the minimum job-scoped token permissions.
3. Publisher downloads the same workflow run/attempt's `compose-image-transport` artifact and verifies checksum, source commit, tested tree, provenance, three service names, image IDs and revision labels before any push. No build command runs in publication/promotion.
4. The three GHCR digests are pulled back and their image/config IDs match the tested archive; mismatch, conflicting SHA tag, missing image, partial push, or attestation failure prevents manifest/deployment.
5. A release manifest lists all three exact digests plus source/tree/run/quality-gate and platform evidence. Deploy consumes digest references only.
6. Production Compose config retains the existing five services, uses the same Backend digest for API and Manager, disables build, keeps PostgreSQL non-public, keeps Simulator off DB networks, preserves the stable named volume and contains no secret literal.
7. Frontend runtime config selects the deployed same-origin HTTPS API without rebuilding the image or exposing credentials; CORS is exact-origin.
8. PostgreSQL migration runs once with the migration identity, after backup and compatibility preflight; runtime roles are separately verified; no app startup migrations, automatic downgrade or volume deletion occur.
9. Deploy concurrency is serialized; health/smoke failures stop rollout and select only an explicitly compatible previous release or operator-led recovery.
10. Recovery and restore are tested in a nonproduction copy before production activation; artifact/package/backup/log expiry are explicit and do not exceed the approved retention/expiry rules.
11. Publication and deployment authorization are explicit; Phase 2 Manager/Simulator activation remains separately gated and off unless separately authorized.
12. Record exact source SHA, base SHA, tested commit/tree, registry digest set, migration head, deployment host/runtime, artifact/attestation IDs, commands, test outcomes, and failure/rollback evidence. `NOT_RUN` is never `PASS`.

## 10. Decisions requiring TV1 approval

| ID | Decision | Proposal / consequence |
|---|---|---|
| DEVOPS-05-D1 | GHCR package owner and visibility | Link packages to `SE2026-BC-04/gpu-resource-marketplace`. Choose public visibility (anonymous pulls, no host registry secret) or private (read path required). No package is created/published in this design task. |
| DEVOPS-05-D2 | Publication policy | Publish each successful protected-main commit automatically after the quality gate, or only on a separately approved release marker. SHA tags remain traceability only; manifests pin digests. |
| DEVOPS-05-D3 | Host/provider/domain/ingress | Select Linux host, DNS/TLS owner, firewall and host-level vs external ingress. Same-origin `/api/` routing is preferred; no proxy service is added to Compose. |
| DEVOPS-05-D4 | Deployment authentication | Select protected GitHub Environment plus a short-lived provider identity where available, or a dedicated constrained SSH deploy identity. Do not create credentials until approved. |
| DEVOPS-05-D5 | Secret delivery | Approve secret-file support implementation or a documented protected host env-file interim model, including rotation and Docker-inspection exposure. |
| DEVOPS-05-D6 | Database backup/recovery | Approve backup scope, off-host target, encryption, expiry/retention, RPO/RTO, restore-test cadence and restore authority. Backups are not currently an MVP feature under NFR. |
| DEVOPS-05-D7 | Host sizing and operational limits | Approve CPU/RAM/disk/network budget, Compose resource limits, log rotation and alert thresholds after relevant measurement. ADR-007 load-test hardware is not a production SLA. |
| DEVOPS-05-D8 | Migration and rollback policy | Approve compatibility window, maintenance/locking policy, backup gate and operator authority for restore. Automatic downgrade remains prohibited. |
| DEVOPS-05-D9 | Release retention | Approve GHCR release/rollback retention and artifact expiry. Preserve deployed and previous known-good digests; current main archive is a 30-day CI artifact. |
| DEVOPS-05-D10 | Deployment and Phase 2 gates | Authorize application deployment separately from registry publication and separately from Phase 2 runtime activation. No CI success may imply either authorization. |

Until these decisions and deployment prerequisites are closed, disposition remains `CD_DESIGN_READY / CI_BASELINE_PRESERVED / OWNER_DECISIONS_PENDING`; registry publication and deployment stay disabled.

## 11. Sources and project references

### Repository sources

- [Compose CI/CD design and accepted baseline](COMPOSE_CI_CD_DESIGN.md)
- [Current Compose topology](../../compose.yaml) and [disposable CI Compose override](../../compose.test.yaml)
- [System architecture](../architecture/system-architecture.md), [quality attributes](../architecture/quality-attributes.md), and [ADR-008 technology stack](../architecture/decisions/ADR-008-technology-stack.md)
- [Database design and role/transaction boundaries](../design/database-design.md)
- [Non-functional requirements, including the current backup scope](../non-functional-requirements.md)
- [TV1 Phase 2A handoff and G5 deployment gate](../development/handoffs/phase2/HANDOFF_TV1_Phase2A_v1.2.md)

### External technical references

- [GitHub Container registry](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry) — package ownership, authentication, digest pulls and container labels.
- [GitHub Actions workflow permissions](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#permissions) and [publishing packages with Actions](https://docs.github.com/en/packages/managing-github-packages-using-github-actions-workflows/publishing-and-installing-a-package-with-github-actions) — job-scoped `GITHUB_TOKEN` permissions.
- [GitHub artifact attestations](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations) — build provenance and attestation permissions.
- [GitHub deployment environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments) — environment secrets and deployment protection rules.
- [Docker Compose in production](https://docs.docker.com/compose/how-tos/production/), [Compose secrets](https://docs.docker.com/compose/how-tos/use-secrets/), and [Compose startup order](https://docs.docker.com/compose/how-tos/startup-order).
- [Docker image pulls by digest](https://docs.docker.com/reference/cli/docker/image/pull/) — immutable digest references.
- [PostgreSQL `pg_dump`](https://www.postgresql.org/docs/current/app-pgdump.html) and [`pg_restore`](https://www.postgresql.org/docs/current/app-pgrestore.html) — logical archive/restore characteristics.
