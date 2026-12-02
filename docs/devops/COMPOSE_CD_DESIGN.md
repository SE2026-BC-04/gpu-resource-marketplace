# DEVOPS-05 — Docker Compose Continuous Delivery and Deployment Design

**Status:** Owner policies approved. Consolidated implementation is in progress on `feat/devops-compose-cd`; exact-HEAD CI evidence and independent review remain pending. Registry publication, deployment, and Phase 2 activation remain disabled.
**Decision source:** TV1 authorization `Finalize PR #97 and consolidate CD implementation`, 2026-12-01.

**Baseline:** `main@9461696aac110b567604345cdc657b44a4490ebe`

**Git tree:** `c4c40b8dd7dca0dcfa4c8db57311f34b7f51d1a6`

**Verified main CI:** [Compose CI/CD run #46629346775](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46629346775), 9/9 jobs passed.
**Scope:** Design extension to the accepted Docker Compose CI/CD pipeline. No workflow, Compose, Dockerfile, application, schema, credential, repository setting, or deployment change is included.

## 1. Executive design

Keep `.github/workflows/ci-cd.yml` as the only primary pipeline and `.github/workflows/test-concurrency.yml` as the specialized concurrency workflow. Once publication is explicitly activated, each successful protected-main push should publish its exact three tested images after `Required technical quality gate`, by retagging and pushing the verified archive without rebuilding. A repository-wide serialized publisher resolves registry digests and writes one complete release manifest only after all images pass pull-back verification. Deployment is a separate automatic path, enabled only after explicit deployment activation; a single host-side controller owns migration, service update, readiness checks, recovery, and the durable deployment record under one lock. No per-deployment human approval is required.

The approved target policy is one Linux host running the existing five Compose services, with HTTPS ingress, public repository-linked GHCR packages, host-managed protected environment files as the initial secret-delivery model, encrypted off-host backups with tested restoration, measured host sizing, compatible migrations, digest-based application rollback, and no automatic registry cleanup. The provider, host, domain, exact deployment authentication, numeric backup retention/RPO/RTO, maintenance policy, and resource budgets remain unresolved deployment inputs. The consolidated CD implementation must represent these inputs explicitly and fail closed when deployment prerequisites are missing.

Registry publication and deployment remain disabled until their separate explicit activation gates are set. Publication readiness is independent of deployment infrastructure readiness. A successful CI run or image publication does not authorize deployment or activate Phase 2 Manager/Simulator behavior.

## 2. Current repository assessment

The following assessment records the accepted CI/main baseline used to finalize PR #97. It predates the consolidated implementation on `feat/devops-compose-cd`; the implementation status and added jobs are recorded in Section 11 below.

### 2.1 Verified CI/CD and image archive

The accepted baseline has one primary workflow, `ci-cd.yml`; the retired `foundation.yml` is absent. The nine jobs in the verified main run cover source/lock/Compose validation, backend and PostgreSQL tests, Simulator tests, Frontend tests/typecheck/build, PowerShell setup regression, five-service Compose smoke, image archive round-trip, the required technical gate, and main-only archive retention.

The current pipeline:

- Tests the exact PR merge tree or exact main commit and records source, base, tested commit, and Git tree separately.
- Builds and exercises `frontend`, `backend`, and `simulator` images in the Compose integration job. API and Manager share the same Backend image.
- Labels those images with the source repository and tested revision; records image IDs in `image-provenance.json`.
- Saves the three tested images to a tar archive, computes a SHA-256 checksum, downloads/restores the archive in another job, and verifies provenance and image identity.
- Retains the verified main archive as a GitHub Actions artifact for 30 days. The transport artifact is shorter-lived and is intended for same-run transfer.
- Uses a disposable, unique Compose PostgreSQL project in CI, per-run credentials and marker, a dynamic loopback port, and project-scoped cleanup.
- Keeps `.github/workflows/test-concurrency.yml` as a separate specialized workflow with both a path-filtered `pull_request` trigger and `workflow_dispatch`; PR runs repeat three rounds, while manual dispatch accepts an exact commit and a bounded repeat count.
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

Compose networks already separate browser ingress, application traffic, database traffic, and host-published API/PostgreSQL ports. The Simulator is not attached to the database network. Keep this separation. The production Compose model must not expose PostgreSQL, Manager, or Simulator to the public network.

`compose.yaml` currently builds images for local/CI use and uses tag-based image interpolation. Manager uses `pull_policy: never` so it consumes the Backend image built/pulled for API. Production uses a separate standalone `compose.deploy.yaml` with full GHCR digest references, no `build`, and the identical Backend digest for API and Manager. It preserves the five-service topology and stable database volume while keeping local-development settings out of the production model.

### 2.3 Frontend API URL, configuration, and secrets

The local development configuration passes `VITE_API_BASE_URL` as a build argument. The Frontend runtime server also reads `GPU_MARKETPLACE_PUBLIC_API_URL` and serves `/runtime-config.js` with `Cache-Control: no-store`; the browser runtime setting takes precedence over the Vite build fallback. In deployment, `GPU_MARKETPLACE_PUBLIC_API_URL` must be the HTTPS origin only (for example, `https://market.example`), with no `/api/v1` path, credentials, query, or fragment. The existing Frontend clients append their `/api/v1` request paths. Local development may continue to use the existing HTTP Vite fallback. This lets a verified Frontend image be promoted without embedding environment credentials or rebuilding it for a different host.

Preferred deployment routing is one public HTTPS origin:

- `/` routes to Frontend.
- `/api/` routes to API and forwards the complete request path unchanged, including `/api/v1`; the ingress must not strip or add the API prefix.
- `GPU_MARKETPLACE_PUBLIC_API_URL` is set to the public HTTPS origin only, for example `https://market.example`.
- API CORS is restricted to the exact public Frontend origin; it is not used as an authorization boundary.

TLS termination may be provided by an existing external ingress or a host-managed reverse proxy. No reverse-proxy container is added to Compose. The actual domain, ingress owner, certificate renewal and firewall are not yet known. If an external ingress cannot reach loopback-bound host ports, its secured host-to-proxy route must be designed before changing the bindings; never expose PostgreSQL to solve ingress connectivity.

`.env.example` is explicitly local-development configuration. Its API and Manager DSNs use the development bootstrap/owner login and are not a production role configuration. Production API and Manager connections must use separate `gpm_api_app` and `gpm_manager_app` identities and grants as specified by the database design; the migration/owner identity must not be used by either runtime process.

Current application settings read secrets from environment variables; they do not generally implement Compose `*_FILE` loading. TV1 has approved a protected host-managed environment file as the initial delivery policy. A future deployment implementation must wire values only to services that need them and document file permissions, rotation, Docker daemon/container inspection exposure, and redaction; it must not claim that `*_FILE` support exists. Do not commit secrets, put them in image layers/build args, send them to PR jobs, place credentials in Frontend runtime configuration, or print expanded Compose configuration in deployment logs.

### 2.4 Database, migrations, health, and activation

- PostgreSQL data lives in the named `postgres-data` volume. Use the same Compose project name across releases so the volume identity does not change. Deployment/rollback commands must never use `down --volumes`, remove a named volume, or treat the database as an image artifact.
- CI validates one Alembic head and exercises migrations against disposable PostgreSQL. Production migrations must run once, as a separately controlled operation using an owner/migration DSN. API startup must not run migrations. Runtime API/Manager identities remain separate and least-privileged.
- Current healthchecks are useful but limited: Postgres `pg_isready` indicates server readiness; API `/health/ready` and Manager healthcheck test DB connectivity; Frontend checks its HTTP listener; Simulator exposes health endpoints. These checks do not prove schema compatibility, runtime grants, all Manager loops, backup validity, or user journey correctness.
- NFR records backups as outside the original MVP. TV1 has now approved encrypted off-host backups and tested restoration as a deployment prerequisite; this design records the policy without silently rewriting the normative NFR. Numeric backup retention/expiry, RPO, RTO, cadence, and restore-test interval remain unresolved and must be decided before deployment. The product's 23-day Job/audit retention rule does not set backup retention.
- The TV1 Phase 2A handoff marks `G5 DEPLOY` as `NOT_READY` pending load/recovery/security/observability evidence, the production ingress assumption and a separate release decision. Preserve that gate.
- No Phase 2 group runner is wired by the current Manager entrypoint, and current Compose does not provision the Manager dispatch token or Simulator signing keys. Do not add these secrets or enable scheduling, dispatch, callbacks, finalization, or Simulator execution as part of CD design implementation.

### 2.5 Known deployment gaps

| Area | Current evidence | Gap before deployment |
|---|---|---|
| Registry | Exact tested image archive and main retention exist; GHCR publishing does not. | Implement the approved public, repository-linked packages and digest verification; preserve deployed and previous known-good images and do not automate cleanup. |
| Host / ingress | One Linux host with HTTPS ingress is the approved target policy; no provider, host, domain, or public TLS route is configured. | Select provider/host/domain, firewall, ingress owner, and the dedicated deployment identity's concrete authentication mechanism. |
| Image promotion | Build/test/archive/round-trip exists in CI. | Add main-only publish that consumes that run's archive without rebuilding. |
| Deployment Compose | Base Compose supports local builds and mutable tags. | Add an override/config strategy that pins each application image by registry digest and cannot build. |
| Runtime configuration | Frontend runtime public API URL exists; backend/Manager settings are environment-based. | Provision environment-specific nonsecret URL and secrets without placing them in image or Git. |
| Database backup | Persistent volume exists, backup job/service does not. Encrypted off-host backups and tested restore are approved deployment policy. | Implement the backup/restore runbook after numeric retention/expiry, cadence, RPO/RTO, encryption-key custody, and restore authority are decided. |
| Migrations | Migration graph and disposable-DB checks run in CI; no production migration host/runbook exists. | Define compatibility gate, migration owner credential, serialization, pre-change backup, and stop/restore procedure. |
| Observability | Health endpoints and redacted application logs exist. Compose has no explicit bounded logging policy or central metrics/alert configuration. | Set host sizing, log rotation/storage limits, and alerts from measurements after host selection. |
| Phase 2 | Manager/Simulator components exist, but production runtime composition/credentials are not configured. | Separate owner authorization, integration acceptance and activation gate. |

## 3. Target architecture and release flow

The architecture extends, rather than replaces, the accepted CI workflow:

```mermaid
flowchart TD
    PR[Pull request] --> PRCI[PR path: read-only CI jobs]
    MAIN[Push to protected main] --> MAINC[Main path: CI jobs]
    PRCI --> COMPOSE[Compose smoke builds and exercises three app images]
    MAINC --> COMPOSE
    COMPOSE --> ARCHIVE[Save checksum and image provenance]
    ARCHIVE --> ROUNDTRIP[Restore and verify exact image IDs]
    ROUNDTRIP --> GATE
    GATE -->|PR complete| PRDONE[No credential-bearing job]
    GATE -->|Main push| RETAIN[Retain verified main archive regardless of publication flag]
    GATE -->|Main push| PUB{Publication explicitly enabled?}
    PUB -->|Disabled| NOPUB[No publication; archive retention continues]
    PUB -->|Enabled| GHCR[One serialized publisher: verify archive, publish, digest pull-back, manifest]
    MANIFEST[Complete release manifest]
    GHCR --> MANIFEST
    MANIFEST --> DEPLOY{GPM_DEPLOY_ENABLED == true?}
    DEPLOY -->|No| PUBLISHED[Published; deployment remains off]
    DEPLOY -->|Yes| CONTROLLER[One deploy-and-record job invokes host controller]
    CONTROLLER --> LOCK[Host lock acquired for entire mutation lifecycle]
    LOCK --> PREFLIGHT[Preflight and backup/compatibility checks]
    PREFLIGHT -->|Pass| MIGRATE[Run compatible Alembic migration once]
    PREFLIGHT -->|Fail| RECOVERY[Stop safely and inspect/restore as authorized]
    MIGRATE -->|Pass| UPDATE[Update five services by digest with Compose]
    MIGRATE -->|Fail| RECOVERY
    UPDATE --> READY[Readiness and deployment smoke]
    READY -->|Success| RECORD[Durable deployment outcome recorded]
    READY -->|Failure| RECOVERY
    RECOVERY --> RECORD
    RECORD --> UNLOCK[Release host lock only after durable record]
```

PR and main execution paths are distinct. PR runs receive only the current read-only verification; they must not enter main-only archive retention, registry publication, deployment, or any credential-bearing job. Main-only verified-archive retention continues after a passing gate regardless of the publication activation flag. Publication and deployment each have their own fail-closed explicit activation condition, independent of one another. No CI job or main push deploys by implication.

The primary workflow remains `ci-cd.yml`; do not add another primary workflow for either publisher or deployment. One publisher job owns the complete archive-to-manifest operation. One deployment job invokes one host-side controller and holds host ownership across preflight, migration, service update, readiness/smoke, recovery/rollback, and durable outcome recording. Split Actions jobs must not release and reacquire the host lock between those operations. Neither path introduces a per-run Human Review/approval job.

## 4. GHCR publication and release provenance

### 4.1 Package layout, access, and visibility

Approved public packages linked to this repository (public visibility is a policy decision; package creation/publication is still disabled until activation):

```text
ghcr.io/se2026-bc-04/gpu-resource-marketplace-frontend
ghcr.io/se2026-bc-04/gpu-resource-marketplace-backend
ghcr.io/se2026-bc-04/gpu-resource-marketplace-simulator
```

These names follow GHCR's `ghcr.io/NAMESPACE/IMAGE_NAME` form and are approved by TV1 for this repository. The Backend package is shared by API and Manager. The publisher uses repository-scoped `GITHUB_TOKEN` with `contents: read` and `packages: write` only in that job. Do not create a personal access token for CI publication. Link each package to this repository so package access is managed through the repository relationship. Public visibility permits anonymous image pulls; restrict writers to the authorized repository workflow and maintainers. No package is created and no image is published until activation.

The current workflow's validation step rejects all `packages: write` and `deployments: write` declarations. The consolidated CD implementation must revise this guard narrowly: allow `packages: write` only on the exact publisher job, with trusted-main/repository/event conditions, publication flag, successful required gate, successful archive round-trip dependency, and same-run archive validation; reject it in every other job, especially PR jobs. No `deployments: write`, SSH, production environment credential, OIDC, or attestation write permission is needed for registry publication. Preserve read-only permissions for all existing CI jobs, immutable action SHA pins, and no `pull_request_target`. Add negative tests for PR/fork/non-main events, missing or failed gate/archive dependencies, disabled activation, unexpected publisher jobs, and all unauthorized writes.

### 4.2 Build once, publish the verified archive

The publisher is one cohesive job that consumes `compose-image-transport-<run_id>-<attempt>` from the same successful main workflow run and attempt. Its activation condition is explicit and fail-closed, for example `vars.GPM_REGISTRY_PUBLISH_ENABLED == 'true'`. It must:

1. Assert event is `push`, ref is `refs/heads/main`, repository identity exactly equals `SE2026-BC-04/gpu-resource-marketplace`, publication is enabled, source SHA equals tested commit SHA, tested Git tree is consistent, and both the required quality gate and archive round-trip succeeded.
2. Download the exact transport artifact for that run/attempt; verify repository, run ID/attempt, archive checksum, provenance, source SHA, tested commit/tree, and tested platform.
3. Require exactly the three approved image names; verify local image/config IDs, source/revision labels, repository label, and platform. Do not run `docker build`, `docker compose build`, or `docker buildx build` in the publisher.
4. Retag only those loaded archive images with source-commit-SHA traceability tags and publish them to the approved packages. No `latest` tag is a deployment input.
5. Resolve each registry manifest digest, pull back by digest, and compare image/config ID, source/revision/repository labels, and platform with the verified archive. Record registry manifest digest separately from the Docker image/config ID.
6. If a SHA tag already exists, pull/inspect it and accept only an image identity matching the verified archive. If push times out or its outcome is unknown, reconcile the remote tag and digest against the local archive before retrying; never blindly resubmit or overwrite a conflicting identity. A partial success remains incomplete and cannot produce a release manifest.

Serialize every repository publisher with one repository-wide job concurrency group, `cancel-in-progress: false`, and a bounded pending queue (`queue: max`, up to GitHub's documented limit); do not split write operations across jobs. GitHub documents that queue order follows time waiting began and is not guaranteed to match dispatch order. Publication is safe out of order because each release is keyed by source SHA, has no `latest` deployment pointer, and is not a deployment. If queue capacity is exceeded or a publication run is cancelled/failed, show the run as unpublished and retry that exact successful main revision with a fresh successful verification attempt; do not silently mark it published. A rerun for an older main SHA is idempotent: matching existing tags are verified and reused, missing tags may be published from that rerun's verified archive, and conflicting tags fail closed.

Concurrency protects only the repository's publisher job. It cannot prevent a separate package writer from racing or overwriting a tag. Restrict package write access to the authorized workflow/repository maintainers, check remote identity both before and after push, and fail if the resolved digest does not pull back to the expected image/config identity. Do not assume tag immutability or registry compare-and-swap. The residual risk of a compromised/unauthorized package writer remains; deployment uses recorded `repository@sha256:...` digests, never tags, so later tag movement cannot change a recorded release.

The registry digest, not a tag or local image ID, is the deployment identifier. A registry manifest digest and Docker image/config ID are different values and must be recorded and verified independently. Until a multi-platform build is tested, record only the platform actually built/tested by CI; do not imply cross-architecture equivalence.

### 4.3 Release manifest and provenance

Create one machine-readable complete-release manifest only after all three pushes and digest round-trip checks succeed. Include at least:

- Repository, source commit SHA, source Git tree SHA, tested commit/tree, event, base SHA when applicable, workflow run ID/attempt, and successful quality-gate check/run URL.
- Archive artifact name, artifact digest, internal tar SHA-256, and verified per-image local image/config ID.
- For each service: service role, GHCR package, traceability tag, immutable registry digest, platform/architecture, image ID, source/revision label.
- Creation time, provenance schema version, expected Alembic head for this image set, and deployment configuration version/hash when one exists.

Upload the complete JSON manifest as a workflow artifact associated with the publishing run/attempt. Do not label an unverified build as a release. If publication is partial, leave already-pushed commit-tagged images quarantined/unreferenced: do not create or upload the release manifest, do not deploy, and retry idempotently only after checking each existing digest. The release manifest is the completeness marker for the three-image set.

The current custom JSON provenance plus checksums are unsigned evidence, not a cryptographically signed attestation. Signed attestations remain a separately evaluated enhancement and are outside this implementation authorization; they would require a separate approval for `id-token: write`/`attestations: write` and corresponding verification. Do not imply signature or broaden current CI permissions.

### 4.4 Retention

Keep the existing verified main archive behavior: 30 days as a CI artifact, not durable release storage. TV1 has approved preserving deployed and previous known-good GHCR images, with no automated package cleanup at this stage. A later cleanup policy must consult deployment records and never delete a deployed or rollback-referenced digest. Any retention duration/storage budget beyond that keep policy remains an operational detail; the 23-day Job/audit retention rule does not apply to image or backup retention.

## 5. Single-host Compose deployment

### 5.1 Host and process requirements

TV1 approved a single operator-controlled Linux host/VM with Docker Engine, Docker Compose v2, and HTTPS ingress. The provider, exact host/domain, and ingress owner are pending. The current CI validates Compose v2.39.4 and builds Linux images; the first deployment must verify the chosen host architecture against the recorded image platform. Do not convert ADR-007's 8-vCPU/16-GiB load-test SUT into a production minimum or SLA: production CPU, memory, storage and network budgets remain unmeasured and must be based on measurements.

Before deployment, provision a stable hostname, restricted firewall, HTTPS ingress/certificate renewal, time synchronization, persistent encrypted storage, host disk alerts, encrypted off-host backup/restore path, and an operator recovery path. Docker daemon access is highly privileged; a deployment account that can control the Docker socket must be treated as root-equivalent and must not use a personal interactive account.

### 5.2 Deployment Compose configuration

Create and validate a standalone production manifest `compose.deploy.yaml` alongside the existing `compose.yaml`; do not edit local-development defaults. The production manifest must not be merged with `compose.yaml`: the pinned Compose version retained inherited API, Manager, and PostgreSQL environment entries during override attempts, so a standalone model keeps production credentials out of local interpolation. It should:

- Replace local tag/build references with required full GHCR digest references for Frontend, Backend, and Simulator; give API and Manager the identical Backend digest.
- Disable all `build` definitions so production `up` cannot rebuild. Require all three image references explicitly; missing digests fail before touching containers.
- Preserve the stable Compose project name and `postgres-data` volume. Do not rename the project per release.
- Remove PostgreSQL's published host port for production; database access is only through the Compose database network and controlled operator/migration procedure.
- Keep API and Frontend reachable only through the selected HTTPS ingress path. Manager and Simulator have no public host ports. Preserve Simulator's no-PostgreSQL network boundary.
- Keep PostgreSQL image upgrades separate from application releases. Do not change the pinned Postgres version or volume format as an incidental image update.
- Validate the rendered effective configuration (the JSON output of `docker compose -f compose.deploy.yaml config`) rather than inspecting only the source text. An automated validator must prove exactly the existing five services are present; no application service has `build`; no PostgreSQL host-published port exists; Frontend/Backend/Simulator use full `repository@sha256:...` image references; API and Manager have the identical Backend digest; the existing `postgres-data` volume is preserved; Simulator is absent from every network attached to PostgreSQL; and API, Manager, and PostgreSQL receive configuration only from their separate protected host env files. Parse/inspect the effective configuration without printing or uploading secret values.
- Make restart policy, resource limits, shutdown grace periods, and log rotation explicit only after their lifecycle and measured host budgets are approved. Current Compose has no general restart/log-rotation policy; do not invent limits here.

Use the validator on the effective standalone production configuration before migration or container update. Use `up`/targeted service recreation with `--no-build`; never run `down --volumes`. The operator-approved deployment command must use the exact release manifest and digest references, not a floating tag.

### 5.3 Network, HTTPS, and browser routing

Terminate public TLS at the selected existing external ingress or a host-managed proxy. Route the same public origin's `/` to Frontend and `/api/` to API, preserving the original URI path unchanged so `/api/v1/...` reaches the API as `/api/v1/...`. Do not strip or duplicate `/api`. Do not add a sixth Compose service solely for reverse proxying. If the host proxy runs outside Compose, it should connect only to loopback-bound Frontend/API ports; database, Manager and Simulator remain unexposed. Set the exact public HTTPS origin in API CORS.

Set `GPU_MARKETPLACE_PUBLIC_API_URL` at Frontend runtime to the public HTTPS origin only, such as `https://market.example` (no `/api/v1`, other path, credentials, query, or fragment). The existing Auth and authorized request clients append `/api/v1` to their request paths. The proxy must forward `/api/` requests without stripping or rewriting that prefix. This is public configuration, never a credential. The immutable image's `VITE_API_BASE_URL` remains a build-time fallback for local development; the runtime config allows image promotion across hostnames without rebuild. Deployment validation must reject a non-HTTPS origin, a non-root URL path, embedded username/password, query, or fragment.

### 5.4 Secret and deployment-credential boundaries

The current API, Manager and Simulator configuration consumes environment variables; secret-file support is not a verified capability. TV1 approved a protected host-managed environment file as the initial deployment secret-delivery model. Keep it outside the repository; document and test restrictive file permissions, rotation, ownership, container/Docker-daemon inspection exposure, and redacted handling. Future Compose wiring must expose each value only to the service that needs it. Do not claim this model is implemented by the current Compose file.

Longer term, narrowly scoped secret-file loading may reduce environment-file exposure. It remains a separate application/config decision; it is not required to implement registry publication.

The deployment workflow must hold no credential in a PR job. The publishing job uses only its per-job `GITHUB_TOKEN`. The deployment job alone may access a protected GitHub `production` environment and the dedicated least-privilege deployment identity approved by TV1. The concrete authentication mechanism remains pending host selection. Prefer short-lived provider-issued authentication if supported; otherwise use a dedicated constrained identity with rotation and host-side audit. Never use a personal SSH key, broad PAT, or the database owner credential as the deploy identity.

The approved packages are public, so anonymous pulls avoid a host registry credential and expose all published image versions. The host must not receive `packages: write`. Registry publication remains disabled until its separate activation gate is enabled.

TV1 approved automatic deployment after explicit activation authorization, without a mandatory human approval for each deployment and without a Human Review job. A protected GitHub Environment may restrict branch access and expose deployment credentials, but it must not require per-run reviewers. A fail-closed activation flag such as `GPM_DEPLOY_ENABLED == 'true'` is separate from `GPM_REGISTRY_PUBLISH_ENABLED == 'true'`; both remain disabled until their respective activation authorizations. Phase 2 runtime activation remains an independent gate.

## 6. Migration, backup, and recovery strategy

### 6.1 Deployment serialization and migration

Use one `deploy-and-record` Actions job to invoke one host-side deployment controller; do not split migration, Compose update, readiness, recovery, and recording across separate jobs. The controller acquires an OS-level host lock before preflight and retains it continuously across migration, Compose service update, readiness/smoke verification, any required recovery or rollback, and durable success/failure recording. Release the host lock only after that durable outcome record is written. The lock, not Actions job concurrency, is authoritative for host mutation ownership.

Use a repository workflow/job concurrency group with `queue: max` and `cancel-in-progress: false` to reduce duplicate invocations, but do not treat it as the host lock or a strict dispatch-order FIFO. GitHub's queue is bounded and ordering follows when a run starts waiting, not necessarily dispatch order. The host controller must inspect the last durable deployment record while holding the lock and refuse to roll a newer active release back to an older SHA unless an explicit rollback operation is authorized. If the controller or runner terminates before recording, persist an `IN_PROGRESS/RECOVERY_REQUIRED` record before mutation; the next invocation must reconcile that state before any new mutation. No Actions job may release and reacquire host ownership between lifecycle stages.

For each release:

1. Validate the release manifest/digests and deployment config; confirm current deployment record and target DB identity.
2. Verify a recent, readable, encrypted, off-host backup and that restore prerequisites are available. If backup evidence is missing or stale by the eventual approved numeric policy, stop before mutation. Encrypted off-host backups and a tested restore are approved policy; the numeric values are still pending.
3. Check the new Alembic revision graph has one head; run migration compatibility tests against a restored copy and verify the current database revision/roles.
4. Apply an expand/contract migration compatible with the currently running application first. Run Alembic once using the separate migration/owner identity, never as API/Manager and never automatically at API startup.
5. Verify the migrated revision and the approved DB host/port/database identity using separate API, Manager, and Migration identities before changing application containers. Then update services with the manifest's digests and wait for the declared health/readiness checks.
6. While still holding the host lock, durably record before/after revision, release manifest, image digests, workflow/deployment run, health outcomes, activation state, and any recovery/rollback action without recording secrets or customer data. Release the lock only after this write is confirmed durable.

Do not deploy a migration whose compatibility with the old or new application is unknown. Do not auto-run Alembic downgrade. Do not drop or recreate the persistent volume.

### 6.2 Backup and restore

The database design's 23-day business-history retention and backup retention are distinct. Although the NFR records backups as outside the original MVP, TV1 has approved encrypted off-host backups and tested restoration as a deployment prerequisite. The decision does not set numeric backup retention/expiry, RPO/RTO, cadence, key custody, or restore-test interval; those remain deployment blockers until decided. Historical data in backups also needs an approved expiry policy.

Before enabling deployment, implement the approved encrypted off-host backup policy with integrity checks, a restore runbook, and a successful restore drill to an isolated target. `pg_dump`/`pg_restore` can provide logical archive/restore, but they do not by themselves establish point-in-time recovery. Decide whether the required recovery objective needs WAL archiving/base backups or an approved managed PostgreSQL service. Set numeric RPO, RTO, cadence, expiry/retention, encryption-key custody/access, and restore-test frequency before deployment; this document invents no values.

The deployment gate requires measured evidence tied to the approved database identity and exact backup: a finite RPO value, measurement timestamp and verifier, matching backup ID, and measurement freshness within the approved cadence. Restore evidence must bind that backup's SHA-256 and ID to an explicitly disposable target, use the approved restore verifier, include start/completion timestamps, report measured RTO equal to the rounded-up elapsed duration, and meet the approved RTO and restore-test age. The controller validates these assertions but does not fetch backup bytes or perform the restore itself.

Never treat a named Docker volume snapshot as a tested backup without PostgreSQL-consistent capture and a restore test. Never let CI/cleanup remove production volumes or backups.

### 6.3 Failure and rollback

- Before migration: on failed preflight/backup verification, stop with the old release untouched.
- During a compatible additive migration: stop rollout, preserve logs/DB state, and deploy the previous digest only if the schema is explicitly compatible with it.
- After app update but before readiness: restore previous verified image digests only after confirming schema compatibility; do not rebuild or use a tag that can move.
- If schema compatibility is uncertain or data integrity is at risk: stop traffic/mutations as the approved runbook requires, preserve the volume and evidence, and require operator-led recovery. Do not automatically downgrade or restore over the live database.
- Restore a backup only into an explicitly selected target after confirming the target identity and obtaining the approved incident authorization. Recovery may lose post-backup writes; that risk must be accepted against the approved RPO before restore.
- Keep the current and previous known-good manifests/digests until the approved rollback window closes. Do not prune them while any environment points to them.

The application rollback operation must target only `frontend`, `api`, `manager`, and `simulator` with Compose `--no-deps`; PostgreSQL is not a rollback target. Capture PostgreSQL container/image identity and stable volume identity immediately before and after the operation, and stop with `RECOVERY_REQUIRED` if any identity changes. Do not claim recovery until exact application image IDs, service health, current database revision, effective configuration identity, and applicable ingress checks pass. `ALREADY_CURRENT` must run the same live image, health, database-revision, and configuration checks; any drift blocks success.

## 7. Workflow job graph and permissions

| Future job | Trigger / dependency | Purpose and permission boundary |
|---|---|---|
| Existing PR CI path | `pull_request` | Read-only verification only. It cannot enter main-only archive retention, publication, deployment, or credential-bearing jobs. |
| Existing main CI path | Push to protected `main` | Run all current source, Backend/PostgreSQL, Simulator, Frontend, PowerShell, Compose, archive, and required-gate checks. Existing CI permissions remain read-only. |
| `image-archive-roundtrip` | After Compose image build | Keep current checksum/provenance/image-ID verification; required by the quality gate. |
| `quality-gate` | After all existing required jobs | Keep current failure/cancel/missing/skip behavior. It remains required by main branch protection. |
| `retain-verified-main-archive` | Main push after gate and archive verification | Always retain the verified main archive regardless of the publication activation flag. Keep the existing 30-day policy. PRs never run this job. |
| `publish-verified-images` | Main push only; after successful gate and archive round-trip; exact repository; publication flag true | One cohesive job retrieves the same-run/attempt archive, verifies it, authenticates, serially publishes, reconciles existing tags, resolves/pulls digests, verifies identities, and writes the complete manifest. Only this job gets `contents: read` and `packages: write`; no rebuild, OIDC, deployment, or attestation permission. |
| `deploy-and-record` | Main path after a complete manifest; only when separate deployment flag is true | One job invokes the host-side controller. Controller holds the host lock from preflight through migration, Compose update, readiness, recovery/rollback, and durable recording. Protected Environment may restrict main/credentials but has no required reviewers or per-run human approval. |

The current implementation uses these job IDs and conditions. The primary workflow remains `.github/workflows/ci-cd.yml`; no new primary workflow or Human Review job is proposed. PR and main paths remain separate. The publisher must never run on a PR/fork, non-main ref, wrong repository, disabled flag, failed/skipped/cancelled/missing quality gate, missing archive round-trip, wrong run/attempt, or unverified commit/tree. Main-only archive retention remains independent of publication being enabled. Deployment is a later automatic stage after explicit activation, with no per-deployment reviewer gate; Phase 2 runtime remains separately disabled.

## 8. Consolidated CD implementation — one branch and one PR

The registry and deployment mechanisms are one cohesive implementation, not separate DEVOPS-06 through DEVOPS-09 branches. PR #97's design is merged. TV1 authorized the implementation on `feat/devops-compose-cd` from latest `main`; this branch is the sole implementation PR and does not imply merge or activation authorization.

The single implementation PR on `feat/devops-compose-cd` includes:

1. Extend the existing `.github/workflows/ci-cd.yml` with only `publish-verified-images` and `deploy-and-record`. Keep exactly the two permanent workflows: `ci-cd.yml` and `test-concurrency.yml`. Preserve existing CI jobs and the required quality gate. Publication and deployment flags are independent, fail-closed, and default to disabled. No Human Review job is added.
2. Publish exactly the three Compose-tested images from the same successful CI run/attempt archive, without rebuilding. Verify archive checksum, provenance, source/tested SHA and tree, run/attempt, expected image identities, labels, and platform. Serialize publication; reconcile retries and unknown push outcomes; fail on conflicting tag identities; pull back by registry digest. Produce the complete release manifest only after all three images verify.
3. Add digest-only standalone `compose.deploy.yaml` and validate its effective configuration. It must preserve exactly the existing five services, the stable PostgreSQL volume, private database network boundaries, Simulator isolation, protected per-service env files, identical Backend digest for API and Manager, and no application builds or PostgreSQL host port.
4. Implement runtime Frontend URL validation and deployment configuration without changing Frontend application code. `GPU_MARKETPLACE_PUBLIC_API_URL` is the HTTPS origin only; the ingress forwards `/api/` paths unchanged, including `/api/v1`. Keep local development's current Vite fallback.
5. Implement least-privilege deployment configuration using protected host-managed environment files, redaction, and separate runtime, migration, and deploy identities. The workflow/controller must refuse to proceed when required infrastructure inputs or verified backup evidence are missing.
6. Implement one host-side controller that holds one continuous host lock across preflight, backup verification, compatible migration, digest-based service update, health checks, recovery/rollback, and durable deployment outcome recording. It must never downgrade the database, delete the persistent volume, or claim a deployment succeeded without a durable record.
7. Add operational runbooks, activation checks, and the relevant unit, integration, disposable local-registry, effective Compose, and failure/recovery tests. Infrastructure-independent behavior is implemented and tested in this PR; production values and live outcomes remain explicit unavailable inputs.

No publisher build step, live GHCR write, host deployment, production database mutation, or Phase 2 runtime activation is permitted during implementation verification. Keep main archive retention unchanged. Use existing CI jobs and the required gate; do not add another permanent workflow.

### 8.1 Test-first verification plan

Write deterministic tests before implementation. Demonstrate RED/GREEN for behavioral defects, not missing-module/import failures.

| Test area | Required evidence |
|---|---|
| Workflow and permission policy | Only the two existing workflow files remain; exactly the two authorized CD jobs are added; publisher permissions are narrowly scoped; default flags are off; PR/fork/non-main runs, missing/failed/skipped/cancelled gates, missing archive, wrong run/attempt, and unexpected write permissions fail closed. |
| Verified-image publisher | Fake-registry tests cover exact archive/provenance identity, three expected images, no rebuild, matching and conflicting SHA tags, partial and unknown push outcomes, retries, concurrency, digest pull-back, complete-manifest-only, and log/secret redaction. |
| Disposable registry | Push/pull/digest verification against an isolated loopback-only registry with project-scoped cleanup; never authenticate to or write GHCR. If Docker/local registry is unavailable, report `NOT_RUN`. |
| Effective deployment Compose | Parse the rendered merged configuration and test the five-service invariant, digest-only images, shared Backend digest, preserved named volume, PostgreSQL host-port prohibition, private DB network, Simulator isolation, and absence of builds. Missing or malformed infrastructure values fail closed without printing secrets. |
| Runtime URL and routing | Accept an HTTPS origin such as `https://market.example`; reject `/api/v1`, other non-root paths, credentials, query, fragment, and non-HTTPS deployment origins. Verify the documented proxy forwards `/api/v1/...` unchanged. Keep local Vite development behavior. |
| Deployment controller | Use fake host/command/backup/migration ports and deterministic barriers to cover the continuous lock, preflight refusal, missing/stale backup evidence, compatible migration, update/readiness, interrupted execution, recovery, idempotent reconciliation, durable outcome records, and redaction. No production host or database is used. |
| Full regression | Run existing backend, Simulator, frontend, Compose, archive, workflow safety and quality-gate checks. Preserve CI coverage; report actual counts and every skipped test as `NOT_RUN`. Verify exact source/head/tree and tested merge-tree evidence. |

### 8.2 External infrastructure inputs that remain pending

| Pending input | Implementation behavior until supplied |
|---|---|
| Host/provider/domain, DNS/TLS, firewall and ingress owner | Deployment preflight refuses activation; no host is contacted. |
| Concrete authentication for the dedicated deployment identity | Deployment credential wiring stays disabled; never invent SSH keys or provider credentials. |
| Numeric backup retention/expiry/cadence, RPO/RTO, key custody and tested restore evidence | Deployment preflight refuses migration or service mutation. |
| Migration maintenance policy, maintenance window and recovery authority | Deployment preflight refuses production database changes. |
| Measured host CPU/RAM/disk/network/log budgets | Do not invent resource limits or claim capacity validation. |

These gaps do not prevent implementation or disposable testing of the publisher, validators, controller state machine, or fail-closed behavior. They do prevent actual deployment and must remain visibly pending in the runbook and activation checklist.

## 11. Consolidated implementation status

The implementation branch contains the publisher, effective Compose validator, host deployment controller, disposable-registry harness, standalone production Compose manifest, and tests. It extends the existing primary workflow with only `publish-verified-images` and `deploy-and-record`; `.github/workflows/test-concurrency.yml` remains the only other workflow. The main-only archive retention and `Required technical quality gate` definitions are preserved.

Both activations remain off by default. `GPM_REGISTRY_PUBLISH_ENABLED` must equal the exact string `true` for the publisher job to run; `GPM_DEPLOY_ENABLED` is a separate gate and also requires a completed publication plus explicit owner references for runner identity, isolation policy, and Docker access. Runner labels and self-hosted metadata are scheduling context, not evidence of isolation. D4's identity/provider selection and actual host controls remain unverified. The deployment controller independently requires `GPM_PHASE2_ENABLED=false`. No live publication or deployment has been performed by this implementation.

The controller records a deployment configuration identity for each successful release. Rollback is accepted only when the previous and target identities are identical and the live database head is verified at the approved target schema; historical protected host configuration is not retained for replay. Timed-out mutations and failed Compose service updates produce durable `RECOVERY_REQUIRED` state under the continuous host lock because the daemon may have partially applied a change; the next run is blocked pending operator reconciliation. Only a completed Compose update followed by a readiness failure can attempt compatibility-checked application-image recovery. Explicit finite host-command budgets and a deployment configuration revision must come from protected owner policy; the repository supplies no production values.

The controller takes application digest references from the verified release manifest on each run and writes a short-lived protected Compose interpolation file. Operators do not update image references by hand. The persistent host configuration file supplies only nonsecret settings and inert sentinels for base-Compose interpolation; API, Manager, PostgreSQL, and migration credentials remain in separate host-managed files with restrictive permissions.

The backup gate validates a protected, policy-matched evidence record, its recorded SHA-256, encryption/off-host fields, timestamps, and restore-test status. The controller does not fetch the backup object or perform a restore itself. A separately operated backup verifier and real restore evidence are infrastructure prerequisites; a JSON record alone is not proof that backup bytes or restoration were independently verified.

Local Python, Docker Compose, actionlint, Ruff, and workflow execution were unavailable during this work session. Until exact-HEAD GitHub Actions and the disposable-registry job complete, all code, test, Compose, and CI results remain `NOT_RUN`. See [COMPOSE_CD_RUNBOOK.md](COMPOSE_CD_RUNBOOK.md) for host inputs and the activation checklist.

## 9. Acceptance criteria for future CD implementation

### 9.1 CD-F01–CD-F05 review disposition

| Finding | Design resolution |
|---|---|
| CD-F01 — Deployment ownership | One host controller and one Actions job own migration through readiness, recovery/rollback, and durable recording under a continuously held host lock; see §§3, 6.1, 7, and criterion 10. |
| CD-F02 — Concurrent publication | Repository-wide non-canceling publisher concurrency, bounded queue, retry reconciliation, SHA-tag identity conflict handling, restricted writers, and residual external-writer risk; see §§4.2–4.4, 7, and criterion 6. |
| CD-F03 — Deployment Compose validation | Validate the effective standalone production Compose configuration for five services, no app builds/Postgres host port, full image digests, shared Backend digest, scoped env files, persistent volume, and Simulator DB isolation; see §5.2 and criterion 9. |
| CD-F04 — Workflow paths | PR and main paths are separate; PRs cannot enter retention/publication/deployment; main archive retention remains independent of publication activation; see §§3, 7, and criteria 2–4. |
| CD-F05 — Automatic deployment | Explicit fail-closed deployment activation followed by automatic technical execution; no per-run approval or Human Review job; separate Phase 2 activation; see §§3, 5.4, 7, and criterion 11. |

The findings are resolved at the design level. Their implementation behaviors remain acceptance requirements and are not claimed as implemented by this documentation PR.

1. All existing main CI coverage and the required `Required technical quality gate` remain unchanged and pass. The specialized concurrency workflow keeps both its path-filtered `pull_request` and exact-SHA `workflow_dispatch` triggers.
2. PR and main paths are distinct. PR/fork jobs never enter main-only archive retention, publication, deployment, or credential-bearing jobs. Main-only archive retention remains active after gate success whether or not publication is activated.
3. Publication is disabled by default and runs only for `push` to `refs/heads/main`, exact repository identity, explicit `GPM_REGISTRY_PUBLISH_ENABLED == 'true'`, successful quality gate, successful archive round-trip, and a verified source/tested commit/tree.
4. Only the exact publisher job receives `contents: read` and `packages: write`; all other jobs remain read-only. The permission validator rejects unexpected write permissions/jobs and unsafe triggers/conditions. No PAT, deployment credential, `deployments: write`, or unapproved OIDC/attestation permission exists.
5. Publisher consumes the same successful workflow run and attempt's archive and verifies repository identity, source SHA, tested SHA/tree, run ID/attempt, archive checksum, provenance, exactly three expected images, local image/config IDs, source/revision labels, and platform before publishing. No build command runs in publication.
6. A repository-wide publisher concurrency group prevents concurrent authorized publisher jobs, does not cancel active work, and uses the supported bounded queue. Queue exhaustion/cancellation is visible and recoverable. Retries reconcile ambiguous push state; matching SHA tags are reused only after identity checks; conflicting identities fail closed; no automatic registry deletion occurs. External registry writers remain a documented residual risk.
7. Registry manifest digests, Docker image/config IDs, tags, and platforms are stored as distinct fields. Each image is pulled back by digest and verified. Deployment consumes digests only; a mismatch prevents release completion.
8. One machine-readable release manifest is created only after all three images verify. It records repository; source/tested SHA and Git trees; run ID/attempt; required gate evidence; archive artifact identity/checksum; expected Alembic head; three names, SHA tags, manifest digests, image/config IDs and platforms; timestamp; and provenance schema version. Unsigned JSON/checksum evidence is not called a signed attestation.
9. Effective standalone production Compose configuration, not merely the source text, is parsed and proven to contain exactly the existing five services; no application builds; no PostgreSQL host port; full digest references for Frontend/Backend/Simulator; identical Backend digest for API/Manager; scoped protected env files; the existing persistent volume; and Simulator off PostgreSQL networks. Expanded secret values are never printed or uploaded.
10. One host-side deployment controller owns the full lifecycle lock across preflight, backup check, migration, service update, readiness/smoke, recovery/rollback, and durable outcome recording. Lock ownership is not released between Actions jobs. GitHub concurrency is not treated as the host lock or strict FIFO; stale releases cannot roll back a newer deployment without explicit rollback authorization.
11. Deployment is disabled by default and follows only separate explicit activation. After activation it runs automatically without a per-deployment human approval or Human Review job. Any protected Environment restricts branch access and credentials but has no required reviewers. Phase 2 activation remains independently gated.
12. The initial secret-delivery model is an outside-repository protected host-managed env file, with permissions, rotation, service scoping, inspection exposure, and redaction documented/tested. This does not claim current Compose already wires that file.
13. Encrypted off-host backup and tested restore are prerequisites. Numeric backup retention/expiry, cadence, RPO/RTO, and resource budgets remain explicit owner inputs; deployment fails closed while required values or evidence are missing. No automatic database downgrade or persistent-volume deletion occurs.
14. Registry publication readiness is independent of host/deployment readiness. Pending provider/domain/authentication details, numeric backup objectives, maintenance policy, and measured host sizing do not block infrastructure-independent implementation and disposable tests, but do block live deployment.
15. Record source/base/tested commit and tree, archive provenance/checksum, registry digest set, expected migration head, exact CI evidence, and failure/recovery outcomes. `NOT_RUN` is never `PASS`.
16. Set `GPU_MARKETPLACE_PUBLIC_API_URL` to the HTTPS origin only (for example, `https://market.example`), with no `/api/v1` or other path. Existing Frontend clients append `/api/v1`; the HTTPS ingress routes `/api/` to API and forwards the complete path unchanged. Reject invalid deployment URL forms and preserve local Vite development configuration.
17. Compose operations use an explicit operation-kind budget (`compose_read`, `compose_mutation`, or `recovery`); the subprocess environment cannot override release image digests or approved Compose interpolation. After update, recovery, and duplicate-release checks, inspect exact running container image IDs, service health, actual Alembic revision, effective deployment configuration identity, and API/Manager/Migration database identity without exposing credentials. PostgreSQL's container and named volume remain untouched by application recovery.

## 10. TV1 decision register and unresolved deployment inputs

### 10.1 Approved TV1 policies

| ID | Status | Approved policy |
|---|---|---|
| DEVOPS-05-D1 | APPROVED | Public GHCR packages linked to `SE2026-BC-04/gpu-resource-marketplace`; package creation/publication remains behind activation. |
| DEVOPS-05-D2 | APPROVED | Automatically publish each successful protected-main push after the quality gate once publication is explicitly activated. No `latest` deployment reference. |
| DEVOPS-05-D3 | POLICY APPROVED; PARAMETERS PENDING | One Linux host with HTTPS ingress. Provider, host, domain, firewall, and ingress configuration remain to be selected. |
| DEVOPS-05-D4 | POLICY APPROVED; MECHANISM PENDING | Dedicated least-privilege deployment identity. Exact authentication mechanism depends on host/provider selection. |
| DEVOPS-05-D5 | APPROVED | Protected host-managed environment files are the initial secret-delivery model; document permissions, rotation, service scope, and Docker inspection exposure. |
| DEVOPS-05-D6 | POLICY APPROVED; NUMERIC PARAMETERS PENDING | Encrypted off-host backups and tested restoration. Retention/expiry, cadence, RPO, and RTO remain undecided. |
| DEVOPS-05-D7 | APPROVED | Host resource limits and sizing must be based on measurements, not inferred from the ADR-007 load-test SUT. |
| DEVOPS-05-D8 | APPROVED | Compatible migrations; digest-based application rollback; no automatic database downgrade and no persistent volume deletion. |
| DEVOPS-05-D9 | APPROVED | Preserve deployed and previous known-good images. No automated registry cleanup at this stage. |
| DEVOPS-05-D10 | APPROVED | After explicit activation authorization, deployments execute automatically; no per-deployment Human Review or mandatory human approval. Publication, deployment, and Phase 2 activation are separate gates. |

### 10.2 Unresolved deployment parameters

| Input | Owner / consequence |
|---|---|
| Host provider, Linux host, domain, DNS/TLS, firewall, ingress owner | TV1/host owner; blocks production deployment, not infrastructure-independent CD implementation or disposable tests. |
| Concrete authentication for the dedicated deploy identity | TV1/security/host owner; blocks live deployment credential wiring, not the publisher or fail-closed controller implementation. |
| Numeric backup expiry/retention, cadence, RPO/RTO, key custody, and restore cadence | TV1 + TV2; fail deployment preflight until approved and tested. |
| Measured host CPU/RAM/disk/network budgets, resource limits, and log retention/alerts | TV1/host owner; required before sizing or resource constraints are configured. |
| Migration maintenance window and recovery authority | TV1 + TV2; required before production migration/deployment. |

These pending infrastructure inputs do not block implementation and testing of infrastructure-independent components. The publisher consumes CI-verified images; deployment validation/controller code must refuse to contact or mutate a host until every required input and evidence item is supplied. Final disposition for this document is `CD_DESIGN_FINALIZED / OWNER_POLICIES_APPROVED / READY_FOR_LANDING`; production deployment and registry activation remain unauthorized.

## 11. PR #98 final remediation verification record

This record documents technical verification only. PR #98 remains Draft. No GHCR publication, deployment, production database mutation, repository setting change, or Phase 2 activation was performed.

| Identity | Verified value |
|---|---|
| Source commit | 0412bf1e1676887661b0fbe943e6f6d6f2a81a83 |
| Base commit | 3c379f6fcb9b50276c0e9fd1026ad2f7b3ede80f |
| Tested merge commit | 4a5e3dee522ffbba8c397022675f60eeecc98ad9 |
| Tested Git tree | 14b41e51c20514a85f45fe793bebdabc5a58bb29 |

- **RED evidence:** [pre-remediation CI run #120](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46830638245) ran the new behavioral regressions against the old controller and failed (17 failed, 2,253 passed). The failures exposed the requested unsafe/missing behavior; later test-only fixes corrected test setup/assertions to match the implemented contracts.
- **GREEN evidence:** [Compose CI/CD run #130](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46858831788) tested the source/base/merge/tree identities above. Backend and disposable PostgreSQL tests reported 2,280 passed, 330 warnings, and no failed or skipped tests. Source/action/Compose validation, Simulator, Frontend tests/typecheck/build, PowerShell regression, five-service Compose smoke/image build, image archive restore verification, and Required technical quality gate all passed.
- **Concurrency evidence:** [concurrency run #57](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46858831723) ran three repetitions against the same tested merge commit. Each repetition passed all seven required suites (317 test executions per repetition; 951 across three repetitions), with 0 skipped, failed, or errored tests.
- On the local Windows host, uv is unavailable and py -3.11 -m pytest returned Access Denied. Local Python test execution is **NOT_RUN**; the passing evidence above is from GitHub-hosted CI.
- Effective repository/organization values for GPM_REGISTRY_PUBLISH_ENABLED and GPM_DEPLOY_ENABLED could not be inspected with available permissions: **NOT_VERIFIED**. The publication, main-only archive-retention, and deployment jobs were skipped because this was a pull-request event; those skips do not prove the effective activation flags are disabled. Keep publication/deployment activation pending owner verification.

## 12. Sources and project references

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
- [GitHub Actions concurrency and queueing](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#concurrency) — one active publisher per shared group, bounded `queue: max`, non-canceling runs, and documented ordering/queue limits.
- [GitHub artifact attestations](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations) — build provenance and attestation permissions.
- [GitHub deployment environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments) — environment secrets and deployment protection rules.
- [Docker Compose in production](https://docs.docker.com/compose/how-tos/production/), [Compose secrets](https://docs.docker.com/compose/how-tos/use-secrets/), and [Compose startup order](https://docs.docker.com/compose/how-tos/startup-order).
- [Docker image pulls by digest](https://docs.docker.com/reference/cli/docker/image/pull/) — immutable digest references.
- [PostgreSQL `pg_dump`](https://www.postgresql.org/docs/current/app-pgdump.html) and [`pg_restore`](https://www.postgresql.org/docs/current/app-pgrestore.html) — logical archive/restore characteristics.
