# Phase 3 Release Readiness / Phase 4 deployment-only

**Version:** v0.2 / 2026-12-02
**Package revision:** FPC-D01..06 A remediation (2026-12-02); resulting exact revision pending TV1 re-review. Historical approval labels apply only to pinned texts.
**Owner:** TV1 — team lead
**Status:** DRAFT / TV1_RELEASE_V0.2_APPROVED_AT_90bfee86 / FPC_REMEDIATION_REVIEW_PENDING / CODE_HOLD / DO_NOT_MERGE
**Evidence:** design only; all new Phase3 implementation, release, runtime, security, performance, restore and deployment tests NOT_RUN.
**Accepted proposal baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659), unchanged.
**Reviewed proposal:** PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`.
TV1 explicitly accepted Acceptance Criteria v0.2 and AC-ADD-01 controlled task grouping and selected RR-D01..12 option A, with no additional requirements, on 2026-12-02 (Asia/Bangkok) at PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`. This records approval of the pinned File14 text and grouping policy, and release-design directions only. Historical record at d55db49d: the revised File15 text and final package had not yet been accepted; see the current FPC ledger in File15.

## 1. Purpose and authority

Phase3 completes Foxism's actual integrated simulation/test-credit application, including implementation, acceptance, CI/CD mechanisms, configuration schema, rehearsal and reproducible immutable release artifacts. Phase4 provisions the approved target and deploys the exact accepted RC, not a feature-development phase. No real GPU compute, real-value asset/payment, mainnet, own consensus, or unapproved external deployment. Preserve accepted Phase1/2 behavior and approved L3 change boundary. [CR-P3-BLOCKCHAIN-01](../../../development/change-requests/CR-P3-BLOCKCHAIN-01.md), [README](README.md), [Acceptance Criteria](PHASE3_ACCEPTANCE_CRITERIA.md), [Task Assignment](PHASE3_TASK_ASSIGNMENT.md), [Interfaces](PHASE3_INTERFACE_CONTRACTS.md), [DEVOPS-05](https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5/docs/devops/COMPOSE_CD_DESIGN.md) and current normative sources govern. No supersession of normative or DEVOPS-05 sources in this proposal; synchronize approved deltas separately before implementation.
Distinct artifacts and decisions: PR #95 proposal publication (PUB), registry publication, G4 environment-scoped verification/activation, G5 exact RC acceptance, G6 target-specific deployment authorization. One never implies another.

| ID | Selected A | Remaining proof/decision |
|---|---|---|
| RR-D01 | exact RC manifest/bundle, G-RC1..8/G5 sign-off, Phase3 complete/Phase4 deploy-only, new RC if source defect | exact tested artifacts, manifest schema and signatures/reviews |
| RR-D02 | one Linux host; 11 local/10 Sepolia long-running services, 3 app images; baseline8vCPU/16GiB, pilot8vCPU/32GiB calibration | measured CPU/RAM/disk/network/DB limits, target selection |
| RR-D03 | three public repository-linked GHCR packages, publish exact verified archive, pull-back digest, complete manifest, no latest/no auto cleanup, durable RC evidence | separately authorized publisher, retention/access and exact evidence |
| RR-D04 | keep ci-cd.yml/test-concurrency.yml, reconcile DEVOPS-05/A07B, separate flags, automatic deploy only approved RC/target after G5/G6, no per-run human approval job | approved CD delta, fail-closed manifest eligibility and controller tests |
| RR-D05 | one HTTPS origin, private DB/Manager/Simulator/S3, scoped network/credentials, protected host env files, reviewed browser storage path and dedicated deploy identity | host/domain/TLS/firewall/auth/storage ingress and rotation |
| RR-D06 | four non-upgradeable contracts, Anvil/approved Sepolia only, idempotent deploy/reconcile, exact ABI/address/code/roles, prefer reviewed 2-of-3, versioned drain/safe exits | toolchain/manifest/role graph/key custody/rehearsal |
| RR-D07 | one TV2 migration lane, expand/verify/cutover, one-shot owner, real grants, preflight/backup, atomic funded guard | accepted migration parent, compatibility, lock/maintenance policy and proof |
| RR-D08 | actual pinned SeaweedFS compatibility, private immutable/version/quota/global guard, persistent volume/coordinated restore, B05A gate preserved | storage layout/version/SDK/license/actual compatibility and capacity |
| RR-D09 | encrypted coordinated off-host backup, 24h cadence/7d retention/RPO24h/RTO4h calibration, restore drill each RC and relevant recovery change, D15 held-evidence/quarantine | approved retention/key policy/backup coordination and measured restore |
| RR-D10 | per-process truthful health/metrics, bounded logs, safety/finance/hold/storage/backup alerts, security/SBOM/license/disposition and hard stops | exact observability budgets/thresholds, security and actual tests |
| RR-D11 | host lock whole lifecycle, durable IN_PROGRESS/recovery, stale-release guard, compatible digest rollback/authorized restore/forward fix, no undo chain | host controller and fault/recovery tests |
| RR-D12 | full 15-file review, separate PUB L3 stakeholder/ACK/reviews/current CI/non-author merge, then five specialist docs, normative sync/G1/G2/task G3, AC-ADD-01 and86 IDs | current diff confirmation, active governance, reviews/ACK and separate decisions |

## 2. Release gates and accountable evidence

| Gate | Required evidence | Primary lead / handoff | State |
|---|---|---|---|
| G-RC1 Scope | accepted L3 scope, 30 FR/37 NFR, decisions, revised normative FR/NFR/ADR/API/DB/test and phase docs, actual ACK/reviews | TV1 + all specialist owners/stakeholder | HOLD |
| G-RC2 Phase2 | accepted exact dependencies/trees, migrations/grants, actual Backend/Manager/PostgreSQL/Simulator execution and recovery | TV1..5 / A01A and domain evidence | HOLD |
| G-RC3 Features | all 30 approved FR, complete funded flows and U01-A..J role E2E, no fake data | TV4/5/1 + TV2/3 / D06A, E06B, A06 | HOLD |
| G-RC4 Correctness | deterministic races, V1/anchor, effective correction/retention, financial conservation/nonce/finality | TV2/3/5/1 / B06B, C05C, D06B, E06B | HOLD |
| G-RC5 Security | real role/ACL/oracle, SIWE/contract tests, threat model, secrets/license/dependency scan and disposition, no mandatory safety failure | TV3/2 + TV1/4/5 | HOLD |
| G-RC6 Performance | exact ADR007 baseline and separate funded candidate 6+6 planned runs, recovery, chain/funding separately | TV1 A07C; TV4 D06C and all domain owners | HOLD |
| G-RC7 Operations | encrypted coordinated restore, held evidence, config/health/metrics/shutdown and compatible rollback rehearsal | TV1/2 + TV3/5 / B06A,A07A/C | HOLD |
| G-RC8 Release | exact RC manifest, tested image digests, SBOM, approved ABI/environment manifests, migration/Compose/scripts, CI/logs, runbooks and independent reviews/owner sign-off | TV1 A07D and independent reviewers | HOLD |

Mandatory applicable cases must PASS on exact relevant artifact/fixture/environment and remain valid for RC. No mandatory NOT_RUN/BLOCKED/ERROR/FAIL, unresolved flaky safety or false PASS. Approved nonapplicability only under current requirement scope, never waiver of mandatory safety. Evidence in File14; no test count or aggregate average masks individual failure. G5 follows actual acceptance and exact immutable RC manifest/sign-off. A07D produces candidate and evidence before its final approval; do not require candidate's own sign-off before preparing it. G4 verification separately authorizes A05D and scoped real integration/rehearsal before B06B/C05C/D06A/B/E06B, D06C and A07C; G4 activation separately authorized after applicable safety, safe exits and integration; no public/release activation implied. G6 only after G5 plus approved target and deployment permission. Separate registry activation may be needed to produce published candidate before G5; keep HOLD until authorized, no circular demand for G5 before producing its required artifact. Rehearsal is environment-scoped verification, not live target activation.

## 3. Immutable Release Candidate manifest and evidence

Distinguish VERIFIED_BUILD (technical checks only), PUBLISHED_CANDIDATE (complete digest pull-back verified) and ACCEPTED_RC (all G-RC1..8 and G5 decision on immutable exact artifact). A public package/tag, green main CI or proposal merge never means accepted RC. Candidate manifest schema/version and checksum canonicalization must be reviewed; approval binds exact checksum plus source/tree, evidence revisions and allowed deployment target/config constraints in a separate protected immutable approval record, not a self-asserted JSON field. No circular self-hash. Any changed binary, source, required config/schema/contract version or evidence affecting safety requires impact review and renewed acceptance as applicable. Reject incomplete/mismatched/stale approval, unsigned checksum not called signed attestation.

| Manifest component | Required contents |
|---|---|
| Identity/provenance | schema version, repo, RC ID/version, source/base/tested commit/tree (distinguish), tag as trace label, workflow/run/attempt, timestamps, required gate evidence |
| Application images | exact three names, SHA tags, OCI registry manifest digest, local image/config ID, actual tested platform, source/revision/repository labels, exact archive artifact/checksum, pull-back evidence |
| External images | exact Postgres16/SeaweedFS/Anvil local and approved dependent image/platform digests, licenses |
| Database | current accepted parent and target Alembic head, migration artifacts/checksums, role/grant/schema compatibility, no destructive downgrade, cutover plan |
| Chain artifacts | Solidity source/solc/OZ/Foundry/EVM target/optimizer locks, ABI/creation/runtime bytecode hashes, vector hashes and per-environment deployment manifest/role policy |
| Config | versioned nonsecret schema, accepted/calibrated release parameters and environment constraints, secret names/capability/rotation only, effective Compose and scripts checksums |
| Storage | actual pinned compatibility evidence, private endpoint/bucket policy, immutable version/hash and quota/global capacity, persistent volume layout/retention/D15 policy |
| Evidence | 67 requirement IDs, 24 groups, 86 task IDs/300 links, actual case/CI/log/benchmark/restore/security evidence and dispositions, approved nonapplicability, independent ACK/reviews |
| Supply chain | SBOM for all shipped images/artifacts, locks, pinned Actions and license/vulnerability findings/disposition |
| Operations | deployment, restore, rollback, incident response, target prerequisites, compatible previous manifests and safe exits, known limits |
| Approval | separate exact-manifest digest bound decision, approver/review refs, allowed environment and scope, revocation/supersession status |

Illustrative bundle layout, not created now:
```text
release/
  release-manifest.json
  image-provenance.json
  checksums.sha256
  contracts/abi-manifest.json
  contracts/bytecode-manifest.json
  contracts/deployments/anvil.json
  contracts/deployments/sepolia.json
  database/migration-manifest.json
  database/compatibility-report.md
  database/grants-verification.json
  config/config-schema.json
  config/deployment-config.example
  config/secret-inventory.md
  evidence/acceptance-matrix.json
  evidence/benchmark-summary.json
  evidence/security-report.md
  evidence/restore-report.md
  evidence/sbom/
  runbooks/deploy.md
  runbooks/rollback.md
  runbooks/backup-restore.md
  runbooks/incident-response.md
```
Include actual local and approved Sepolia rehearsal address/bytecode/roles evidence. If Phase4 target addresses are not yet provisioned, RC pins exact approved deploy artifact/script, expected invariants/immutable constructor parameters and environment manifest schema; do not invent target addresses or accept blank required target fields. At G6 verify actual target environment manifest and canonical addresses/code/role/chain before affected activation; any incompatible deviation requires renewed RC review. No placeholders accepted by live preflight. Durable release/evidence store beyond current 30-day CI archive, restricted protected evidence and redacted public records, checksum and retention/access policy reviewed; preserve current and previous known-good and referenced digests, no automatic registry cleanup. Do not include secret values, private keys, raw oracle/receipt or confidential signed tx bytes in public artifact; D15 approved private evidence policy remains.

## 4. Existing DEVOPS-05 baseline and required delta

Observed main@8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5 (tree 5b6b2da9e5eadff54c8402c43293abf5e970e00c), #97 merged DEVOPS-05 design only, #96 retired foundation.yml. Actual current compose.yaml five services (frontend/api/manager/simulator/postgres), three application images, existing CI build/test/archive/round-trip and main-only 30-day archive; no current GHCR publishing/deploy step. Existing health probes and smoke do not prove Phase2/3 execution or release. Preserve primary .github/workflows/ci-cd.yml and specialized .github/workflows/test-concurrency.yml (path-filtered PR plus exact-SHA manual verification); no duplicate foundation/primary workflow. Existing DEVOPS-05 16 future implementation acceptance criteria and CD-F01..05 retained; update five-service validation and exact accepted RC eligibility through separately approved design/normative delta, not an implicit supersession. Keep main-only retention independent of publication flag.
DEVOPS-05 consolidated implementation and A07B must not duplicate publisher/controller work. If accepted CD implementation exists at execution time, reuse it and extend; otherwise record scope ownership and proposed sequence/grouping under AC-ADD-01, separately review/authorize; no added task IDs or task grouping approved now. A07B owns integration/CD delta and tested deployment/rollback/promotion mechanisms; A07C rehearses those exact mechanisms and performs integrated acceptance; A07D assembles candidate/manifest/evidence, never first introduces executable changes. Changed executable/config/artifact requires affected acceptance rerun and renewed exact RC approval. Preserve per-slice test-first and contract gates.

## 5. Docker images, registry and promotion

| App image | Approved GHCR package | Consumers |
|---|---|---|
| Frontend | ghcr.io/se2026-bc-04/gpu-resource-marketplace-frontend | frontend |
| Backend | ghcr.io/se2026-bc-04/gpu-resource-marketplace-backend | API, Manager, Gateway, Admission, Adjudicator, Maintenance |
| Simulator | ghcr.io/se2026-bc-04/gpu-resource-marketplace-simulator | simulator |

Foxism is branding only, no repository/package rename. Public repository-linked packages as DEVOPS-05; no package creation/publication here. PR jobs read-only, no elevated credentials, no pull_request_target; exact repository/protected main push, same successful run/attempt and source=tested main SHA/tree, required technical quality gate and archive round-trip before main-only serialized publisher. Only publisher job contents:read/packages:write via repository-scoped GITHUB_TOKEN, narrow permission validator allowlist, no PAT, deployment credential or new unapproved write scopes. Pin actions; negative tests for forks/PR/non-main/wrong repo/disabled flags/failed or missing evidence. Preserve archive checksum/provenance/exact three local image IDs/labels/platform; load and retag verified archive only, no rebuild in publisher. Commit-SHA tags traceable, deploy full digest only, no latest. Single repository-wide bounded publisher queue, cancel-in-progress false, do not assume FIFO; explicit queue exhaustion/failure. Existing tag retry matching image identity only, conflicting identity HOLD, ambiguous push reconcile. Verify pull-back by manifest digest and exact tested platform/config ID/labels; manifest digest != image/config ID. No multiarch claim unless each platform tested. Complete release manifest only after all three verify; partial push quarantined/unreferenced and not deployable. External registry writer risk documented; no automatic delete/prune.
```mermaid
flowchart TD
 P[PR or protected main verification] --> B[Build and test three images]
 B --> A[Archive checksum and round trip]
 A --> T[Required technical quality gate]
 T --> PR[PR: read only, no publish]
 T --> M[Main: retain archive]
 M --> F{Registry activation enabled}
 F -->|No| H[HOLD]
 F -->|Yes| G[Serialized publisher without rebuild]
 G --> V[Pull back exact registry digests]
 V --> C[Complete published candidate]
 C --> S[Workflow completes - candidate retained]
 S --> D{Later G5 RC and G6 target approval plus activation}
 D -->|No| W[Published only - HOLD]
 D -->|Yes| P2[Authorized exact RC promotion or retry]
 P2 --> RE[Revalidate existing immutable manifest and digests]
 RE --> J[Host controller preflight and deploy]
```
This describes authorization/technical stages, not a requirement to wait for publication inside a PR. Candidate-only authorized integration uses exact verified images; registry publication/deployment remain off until separately authorized.

## 6. Deployment topology and measured sizing

| Service | Image | Runtime role |
|---|---|---|
| frontend | Frontend | public/role UI |
| api | Backend | HTTP, auth and role-scoped APIs |
| manager | Backend | execution/scheduler/outbox/finalization, independent of chain/storage availability |
| chain-gateway | Backend | bounded relayer/indexer/reconciliation, RPC/signing capabilities |
| admission-worker | Backend | durable funded intent decisions, no reused JWT |
| adjudicator | Backend | narrow protected oracle and dispute resolution |
| maintenance-worker | Backend | scoped settlement/anchor/report preparation/cleanup |
| simulator | Simulator | deterministic execution, no DB identity/network |
| postgres | pinned PostgreSQL | persistent DB |
| object-storage | pinned SeaweedFS | private S3, conditional B05A |
| anvil | pinned Anvil | local/CI only |
11 local and 10 Sepolia long-running application services; one shared exact Backend image across six backend processes. HTTPS ingress host-managed/external as reviewed, operator tools and controlled one-shot migrations/contract deployment excluded from count. No new microservice framework, broker, Kubernetes or public internal ports. Private DB network only authorized processes; Simulator off DB network and no credentials; storage scoped capabilities and private buckets/admin endpoint; Gateway allowed RPC egress only, browser wallet via approved network, no blanket shared capability. Effective merged deployment Compose (not just override) validate exact profile, all image digests/platforms, no builds, no public DB/Manager/Simulator/admin S3, stable Compose project/persistent volumes, separate scoped identities and correct health config. No startup migrations or implicit activation.
```mermaid
flowchart TD
 U[Browser] --> H[Single HTTPS ingress]
 H --> F[Frontend]
 H --> A[API]
 A --> P[(PostgreSQL)]
 M[Manager] --> P
 M <-->|purpose scoped HTTP| S[Simulator]
 W[Admission Worker] --> P
 G[Chain Gateway] --> P
 J[Adjudicator] --> P
 N[Maintenance Worker] --> P
 A --> O[(Private object storage)]
 N --> O
 G --> E[Anvil local OR approved Sepolia RPC]
```
Logical paths, not broad grant policy; exact capability-level ports/ACL reviewed by owners. No public DB or direct raw oracle. Single host is a single point of failure, not HA. Encrypted off-host backups and measured recovery mitigate, not eliminate downtime/data loss.

| Environment | Reference | Purpose |
|---|---|---|
| ADR007 baseline SUT | 8vCPU/16GiB SSD | unchanged PERF-736-V1 |
| Separate load generator | 4vCPU/8GiB stable LAN | unchanged validity conditions |
| Integrated pilot | 8vCPU/32GiB SSD/NVMe candidate | measure additional services, not proven capacity or mandatory deployment minimum |
| Actual deployment host | pending provider/OS/CPU/RAM/disk/network sizing | reviewed measurements and target preflight |
Funded profile separate exact configuration; do not silently change old SUT or claim equal performance. 12 planned runs total (6 baseline +6 funded) and separate actual funding latency, UI/storage capacity and authorized public testnet rehearsal. No Sepolia 736 VU load. Final sizing includes CPU/RSS/IO/DB locks/WAL/network, disk bytes and growth, request/transfer/queue/pool/connection reserves, logs/images, storage staging/copy/versions/held evidence/pending deletes/backup workspace. 552 Clients x1.5GiB logical quota =828GiB before overhead; global physical capacity guard independent of user quota. Do not promise simultaneous max quotas. Reserve approved free space and alert. No unmeasured host purchase or guaranteed performance. Pin final limits only after actual evidence/owner ACK.
New DB executor budgets (candidate one replica): Gateway4 active/8 pending/4 connections; Admission2/4/2; Adjudicator2/2/2; Maintenance2/4/2; total10/18/10 excluding API, Manager, migration/monitor/admin reserves. Include every process/replica, connection pool/overflow and operation-specific capability within approved Postgres max_connections minus reserves. No unbounded queue/pool or extra replica before re-sizing/fencing proof. RPC connect2s/total10s, concurrent8, local/Sepolia poll2s/6s, range128, lease60s/renew20s, one unresolved tx/lane, freshness30s, retry2/4/8/16/30s+jitter, chain/DB deadlines30/60min and drain30s/grace45s remain Phase3A calibration, not release defaults. Freeze SQL/health/resource budgets and actual values before release.

## 7. CI/CD, registry activation and exact RC eligibility

Primary CI retains existing validation/backend+Postgres/Simulator/Frontend/PowerShell/Compose/archive round-trip/required gate and main retention. Add accepted real-role/races, Foundry/static/golden vectors, actual storage, isolated Anvil integration, browser U01 and authorized integration tests in approved delta. Specialized concurrency workflow remains separate. Applicable exact test suites per slice, full G4 verification/domain E2E/A07C later; no mandatory actual evidence skipped to make gate green. PR/fork jobs never enter retention/publisher/deploy or credential-bearing stages. No broad new permissions. Verify exact source/base/tested tree; PR green is not main publication or runtime authorization.
Preserve separate fail-closed GPM_REGISTRY_PUBLISH_ENABLED and GPM_DEPLOY_ENABLED activation policy, both off by authorization; do not change settings/flags in design. Existing DEVOPS-05 automatic deployment after explicit activation (no Human Review job/per-run manual approval) is reconciled with G5/G6 via approved RC eligibility: trusted main workflow/repo, successful required verification, complete pull-back-verified manifest, exact manifest checksum in protected approved RC record with evidence/sign-off and matching target authorization, explicit deploy flag and compatible approved runtime state. All conditions required; unapproved/superseded/revoked/stale manifest or target mismatch stops before host mutation. Approval record maintained outside untrusted source/PR input and audited, no self-declared approval or implicit tag. G5 accepted artifact; G6 explicit approved environment/deploy policy, automation executes only within that prior authorization including safe authorized retries; a new RC needs new acceptance/target eligibility, not a per-run approval job. Production protected Environment may constrain branch/credentials, no required reviewer job under selected policy. Exact controller/approval schema and test matrix pending specialist/CD review. Publication readiness independent of host readiness. Do not enable Phase2/3 runtime via CI or registry flag.

## 8. Network, configuration and secrets

Single HTTPS origin, / to Frontend, /api/ to API with full original v1/v2 path intact; GPU_MARKETPLACE_PUBLIC_API_URL is origin only (example https://foxism.example, not selected domain), no path/userinfo/query/fragment; runtime-config public nonsecret no-store, typed clients append endpoints, CORS exact approved origin not RBAC. Preserve local dev fallback. Host-managed TLS ingress or approved external ingress, certificate renewal/firewall/route checks; no DB/Manager/Simulator/admin S3 exposure to fix ingress. Private object-store internal hostname not necessarily reachable by browser: TV2/5 prove real upload/download path and short-lived scoped presign (approved restricted endpoint) or bounded backend transfer/proxy when access-time recheck required, no public bucket/credential leak/instant URL revoke claim. Exact network and browser ACL/size/budget tests mandatory.
Protected host-managed env files outside repo (example /etc/foxism/secrets/{api,manager,simulator,chain-gateway,admission-worker,adjudicator,maintenance-worker,storage,migration}.env; illustrative path, not provisioned). Distinct least-privilege runtime login/capabilities and migration owner, separate dispatch/callback secrets, JWT HS256/900s unchanged, cursor secrets, Ed25519 worker signer, scoped chain signer/deployer and S3 credentials, backup encryption/offhost access, deploy identity. Inject only necessary values per process, review filesystem access/rotation/backup custody and Docker daemon/inspection privilege (env not secret from admin). No values in Git/images/build args/runtime-config/PR logs/expanded compose/evidence. Do not claim existing *_FILE support. Dedicated constrained audited deployment identity, prefer reviewed short-lived provider-issued credentials if available, exact mechanism/host/provider pending. No personal SSH key/broad PAT/DB owner deploy credential. Deploy job alone access protected target environment credentials under authorized conditions. Separate governance from hot signers, user/worker secrets never in frontend backend shared config. Redacted config validation and negative missing/invalid/unsafe config tests, fail closed before affected start.

## 9. Blockchain deployment and governance

Four non-upgradeable core contracts only: ComputeToken, GPURegistry, JobEscrow, ResultAnchor. Anvil local chain31337 and Sepolia11155111 candidates subject to exact manifest/availability/authorization, no mainnet/silent fallback or valuable tokens. Local fresh deployment identity even if same chain ID/address after reset. Sepolia approved primary+independent common finalized height/hash and relevant state/event verification, no safe/latest as canonical authority. Freeze exact compiler/OZ/Foundry/ABI/bytecode/constructor/deploymentId, EIP712/SIWE/V1/commitment vectors and role graph before release. Deployment script one-shot controlled, idempotent reconcile after interrupted/unknown outcome; verify actual canonical code, immutable config, tx/block/address, not blindly redeploy. Order: verify chain/authority/artifacts; deploy or verify explicitly compatible ComputeToken (do not reset cap/supply), GPURegistry, JobEscrow with fixed token/registry/deployment context, ResultAnchor; assign scoped roles, verify runtime code/config, transfer admin governance/revoke bootstrap excess, prove safe exits/funding state under authorized rehearsal; record finalized deployment manifest per environment. No automatic activation after deployment. Exact target actual addresses required before affected runtime; no fabricated testnet deployment.
Manifest fields: chain ID+instance/deploymentId, name/version/address, source SHA, compiler/toolchain/optimizer/EVM target, ABI and creation/runtime bytecode hashes, deployment tx/block identity, immutable link/token metadata/cap/registry, role holders/admin governance, funding/activation state and safe exits, verification/freshness. FXTC18/initial0/cap1,000,000/claim100/cooldown24h/global100,000 per UTC day/chain/expiry<=30min are accepted calibration candidates; exact final values and separate native gas policy pending measurement/ACK. 
| Capability | Scope |
|---|---|
| FAUCET_MINTER_ROLE | bounded mintClaim |
| REGISTRAR_ROLE | Provider registry/version updates |
| QUOTE_SIGNER_ROLE | EIP712 immutable terms, offchain signing |
| BINDER_ROLE | eligible FUNDED -> BOUND |
| SETTLEMENT_ROLE | scoped immutable decision, no arbitrary recipient/amount |
| ANCHOR_PUBLISHER_ROLE | immutable opaque commitment |
| PAUSER_ROLE | pause new fund/bind, authorized safe exits preserved |
| Governance | reviewed grant/revoke/admin controls, prefer 2-of-3 Sepolia using separately reviewed compatible dependency |
Separate signer accounts/nonce lanes one unresolved tx per signer, exact signed bytes/hash durable before broadcast, reconcile unknown/replacements, no unmanaged writers. Quote signer separate capability. Multiple keys in one compromised process are not strong isolation; review custody/trust and restricted signing surface. Governance not app ADMIN, no new fifth core contract/proxy, no unapproved governance deployment. Key loss/revoke/rotation/compromise/quarantine/recovery and safe exit evidence; non-upgradeable versioned redeploy/drain retains outstanding older obligations and anchors, compatible token reuse only after review, no reset or undo finalized transfers. C05A/B/C evidence incl non-vacuous Foundry CI1024/256x64 and RC10000/1000x128 calibration, actual Anvil and separately approved Sepolia rehearsal; no public load.

## 10. Database migration, cutover and storage

TV2 single Alembic migration lane even with grouped tasks; actual accepted Phase2 ancestry/head before next migration, 18 original +18 proposed =36 candidate business tables, not final physical schema. Expand additive -> Verify (actual migration and grants/role SQL/races/cross-version compatibility) -> Cutover (atomic funded-mode guard shared by all writers). One-shot controlled migration owner DSN, not API startup/runtime account. Check exact target DB identity/current volume and accepted ancestor/target checksum, backup consistency and restore evidence, compatibility and maintenance window/drain/fence, host lock and DB serialization guard, schema and real role checks before application update. Existing stable Compose project/postgres-data volume, no down --volumes, destructive downgrade or arbitrary mutation. Legacy Jobs retain semantics/replay, no retrocharge or fake escrow/anchor. Old incompatible v1/internal writer fenced after funded cutover; no reverting to unfunded create if chain outage. Preserve execution/release/refund/hold/safe exit during financial issues. Rollback compatible both schema and funded business mode; otherwise forward fix or authorized recovery; no assuming failed connection means rollback. Actual migration/grants/DDL and global lock/FK/unique/trigger proof pending. 
SeaweedFS B05A independent pinned version/image/SDK/license actual private S3 compatibility gate (auth, upload/download/range, multipart, presign, actual checksum not ETag, immutable finalize/version/delete/restart/restore and budgets); cannot bypass via task grouping. Failure HOLD return to architecture decision, no silent fallback. Private bucket/credential scope, persistent volumes/layout, quota and global capacity (staging/version/copy/held/pending delete), immutable exact key/version/digest, attach/pin/hold/delete race and physical delete accounting, actual restart/restore. Temp512MiB/durable1GiB/file50MiB/URL5min/reservation30min/unattached24h remain candidates. Explicit authorized export only, separate report digest, no storage or report outage blocking terminal/release, no raw oracle export. D15 field/ACL/expiry/backup exception and real capacity approval required.

## 11. Backup, restore and disaster recovery

Encrypted off-host coordinated DB plus exact object/version consistency manifest, not unrelated pg_dump and file snapshots assumed atomic. 24h cadence, rolling7d retention, RPO<=24h/RTO<=4h calibration, not guaranteed absence of data loss or financial safety; actual approved numeric policy and measured restore before release. Restore drill at every RC and after material schema/storage/recovery change, additional periodic frequency after deployment pending owner policy. Verify encryption/key custody/access rotation and checksum, backup generation/manifest/target identity, DB schema/grants and actual object bytes/version/pins/hold/quotas, restore isolated before resume. If required RPO/PITR needs WAL/base backups or other approach, separately review and prove; pg_dump alone no PITR claim. Seven-day backup retention distinct from 23d Job/audit expiry; does not prove all long OPEN evidence recoverable. D15 exact field/access/expiry/backup/held evidence exception and minimum pending obligation/tombstone policy approved with stakeholder, no blanket indefinite sensitive retention. Reapply lawful expiry on restore; retain required held evidence with reviewed backup coverage. Missing DB data or off-chain evidence is not proof of no prior admission/dispute/refund; chain cannot reconstruct all private off-chain truth.
```mermaid
flowchart TD
 D[PostgreSQL plus exact object versions] --> M[Coordinated consistency manifest]
 M --> B[Encrypt checksum off-host backup]
 B --> R[Isolated authorized restore]
 R --> Q[Quarantine affected writes and cleanup]
 Q --> C[Canonical consumption/actions/nonces reconciliation]
 Q --> S[Object bytes quota pins holds and D15 reconciliation]
 C --> V{All required checks and recovery proof}
 S --> V
 V -->|No| H[HOLD alert and incident review]
 V -->|Yes| A[Separate authorized resume]
```
Record actual recovery time/data loss, missing evidence, runbook/keys/roles and approved incident authority. No blind retry/replay, duplicate Job/transfer or cleanup on restored stale state. Preserve independent terminal/release where safe and DB available; DB-intact runnable recovery<=120s is not universal DB-loss/deep-reorg RTO. Restore target and financial/cleanup resume require explicit incident authority after reconciliation. No target backup/restore run here.

## 12. Observability, operational readiness and security sign-off

| Component | Required observations / safety signal |
|---|---|
| API | request rate/latency/5xx, request correlation, scoped readiness and pool saturation |
| Manager | per-loop scheduler/outbox/inbox heartbeat/progress, oldest queue, allocation/release invariants |
| Simulator | active permits/cache/conflict/retry/callback and process health |
| Gateway | RPC errors, last canonical verification/freshness vs finality lag, checkpoint/generation/reorg/nonce/action age |
| Admission | pending intent age, committed admit/abort, unknown outcome and backlog |
| Adjudicator | OPEN age/retry, hold integrity and WARNING/CRITICAL |
| Maintenance | pending anchor/settlement/report/delete, age/retry and storage cleanup |
| PostgreSQL | connections/lock waits/deadlocks/slow SQL/disk/WAL/grants |
| SeaweedFS | physical/used/reserved/global capacity/missing bytes/errors |
| Host/controller | CPU/RSS/disk/restarts/backup/restore status/deploy outcome |
Structured redacted logs, bounded log retention/rotation/cardinality, no raw private IDs/PII/keys/protected evidence in public logs/metrics. Actual process heartbeat/liveness/readiness distinguish idle/saturated/stale/failed/dependency degraded, DB SELECT1 alone not Manager readiness; no global availability lockout due to chain/storage outage. Canonical stale/disagreement/deep reorg fail closed affected admission/finance and alert; safety violation immediate incident/HOLD, OPEN warning<=1h from detection, critical at detected_at+24h unresolved, healthy retry15min, storage full rejects affected writes without holding GPU, backup policy failure blocks deploy, bounded drain/fault handling. Exact thresholds/resource/log TTL and monitoring backend/toolchain pending A07A sizing/ACK; do not add mandatory Prometheus/Grafana dependency without review. Admin read-only and truthful, no authority escalation via UI.
Security sign-off TV3 lead TV2/TV1 + affected owners: actual auth/RBAC/ownership/strict inputs/Unicode; real role/SECURITY DEFINER oracle and lock/replay tests; signed V1, SIWE, EIP712/commitment; four contracts conservation/role/reentrancy/non-vacuous invariants; canonical RPC/allowlist/nonce/quarantine; private immutable storage and D15; frontend volatile JWT/approved assets/WCAG/UI; pinned dependencies/images/Actions, SBOM/licenses/vulnerability and secret scanning incl CI artifacts; actual host TLS/firewall/identity/protected env/rotation; incident safe exits/restore. Review scanner findings severity, version, risk and disposition, no unresolved critical/high without explicit accepted disposition under active security policy; never waive mandatory invariant. Hard stop File14 unauthorized/duplicate transfer/mint/admit, unfunded writer, capacity/FIFO/double release, invalid receipt/correction, lost OPEN required evidence, oracle/key/foreign-data leak, mainnet/real value, fake canonical evidence/metrics or unprovable exact artifact. No claim absence of vulnerabilities. All new tests NOT_RUN.

## 13. Deployment controller and rollback

One dedicated deploy job calls one host-side controller; bounded workflow queue and non-canceling execution reduce collisions but not strict FIFO/host lock. Hold continuous host lock across preflight, backup, migration, service updates, readiness/smoke, recovery/rollback and durable outcome recording. Before mutation check accepted manifest checksum/G5/G6/target/flags and last deployment record; stale workflow may not downgrade newer release unless explicitly authorized rollback. Record IN_PROGRESS durably before mutation; interrupted controller leaves RECOVERY_REQUIRED/IN_PROGRESS, next invocation reconciles before new writes. Separate migration/chain deploy locks/identities as approved, not API startup. Stop if missing inputs/evidence, no live mutation from dry run. Compose effective config digest-only --no-build, preserve volumes. Check actual migrations/grants/contract code/roles/finality/required process readiness and smoke; not merely HTTP listener. Durable before/after manifest/digest/schema/chain/environment, run/attempt, status, activation, recovery/rollback decision and redacted evidence; release host lock only after outcome recorded (on process death lock may be lost; durable record gates next invocation). 
```mermaid
flowchart TD
 A[Approved RC and target] --> L[Acquire host lock]
 L --> R[Reconcile prior state and IN_PROGRESS]
 R --> P[Preflight backup compatibility]
 P --> M[Controlled migration and approved target contracts]
 M --> U[Deploy exact digests]
 U --> S{Readiness and smoke pass}
 S -->|Yes| D[Durable successful outcome]
 S -->|No| Q[Quarantine affected capabilities]
 Q --> C{Previous release compatible}
 C -->|Yes| B[Digest rollback and verify]
 C -->|No| F[Recovery required or forward fix]
 B --> O[Durable recovery outcome]
 F --> O
 D --> E[Release lock]
 O --> E
```
Any failed earlier stage routes to safe stop/reconcile and recorded outcome, not onward mutation. Rollback matrix:
| Fault | Action |
|---|---|
| wrong digest/platform/incomplete or unapproved manifest | stop preflight |
| backup/preflight missing | no mutation |
| migration failure/unknown commit | reconcile actual head/schema/grants and durable outcome, stop further change |
| app readiness/smoke failure | compatible previous image/config digest rollback only if schema/chain/funded cutover semantics and safe exits valid, verify actual recovery |
| incompatible previous release | no blind downgrade, forward fix and new RC or explicit incident recovery |
| inconsistent chain/key compromise | pause/revoke/quarantine affected finance, preserve safe exits and reconcile |
| storage failure/corruption | affected storage HOLD, independent execution/release preserved |
| DB restore required | explicit authorized target/incident risk, isolated restore and canonical/hold reconciliation |
| interrupted controller/stale workflow | reconcile durable state; reject stale or unauthorized rollback |
No automatic DB downgrade/volume deletion/restore, no rollback of finalized chain transfers. Preserve current/previous known-good and referenced digests/manifests, versioned non-upgradeable contract drain/reconcile, no token reset. Source defect returned to release engineering -> new exact RC and impacted tests/reapproval, never hot-edit production. Runbooks verified in scoped rehearsal; target concrete provider/domain/auth/firewall/maintenance/recovery authority still G6 input.

## 14. Phase3 exit versus Phase4 deployment-only

| Work | Phase3 | Phase4 |
|---|---|---|
| features/API/schema/contracts/UI/storage | implement and accept | no new feature or logic |
| CI/CD/controller/migration/deploy scripts | develop/review/test | execute approved scripts only |
| actual Anvil/approved Sepolia rehearsal and performance/security/restore | prove on accepted RC | target verification and smoke |
| release bundle | A07D exact candidate then G5 accepted | deploy exact approved artifact |
| provider/host/domain/TLS/network/volumes/credentials | reviewed requirements/schema/rehearsal, select when available | provision approved target and validate |
| environment contract addresses and roles | tested artifact/template and rehearsal manifests | verified approved target manifest or reviewed one-shot script |
| migration/update/rollback | rehearsal and compatibility | actual authorized target under controller |
| defect | fix/retest/reapprove RC | stop rollout, return to release engineering; no hot fix |
G6 target checks are not substitute for missing Phase3 functional/safety/acceptance evidence. Actual target inputs pending host selection do not authorize incomplete G5 release artifacts or untested code. Full features integrated and tested before Phase3 exit. "Production" denotes deployed simulation application using valueless approved test credits only. No verified physical GPU compute, no guaranteed financial/data recovery after DB loss or deep reorg, permanent linkable public chain metadata and explicit trusted operator/role assumptions.

## 15. PR #95 proposal publication checklist (PUB)

Read-only observation 2026-12-02: PR #95 author thangSy221105, branch docs/phase3-architecture-planning, Draft/Open, reviewed HEAD `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`, base reported ebf5b472e08d8c03705083f97d6c8254d813d95c; observed actual main 8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5; mergeable true / behind reported. 15 added Markdown paths only (14 phase3 plus CR); formal review list empty. At pre-update check old HEAD eight success including Required technical quality gate and image round-trip, one expected skipped main-only archive retention. Historical technical CI only; not proof new HEAD/current trial merge/main, specialist/Phase3 acceptance or merge permission. No rebase, ready-for-review change or settings mutation here.

| Check | Evidence/closure | State at preparation |
|---|---|---|
| PUB-01 | 15 original pinned accepted texts incl File15 v0.2 at 90bfee86; FPC-D01..06 and FPR-D01..04 A recorded; review resulting exact diff | 15/15 HISTORICAL; CURRENT FPR DIFF PENDING |
| PUB-02 | final consistency review all 15 paths, decisions/historical exact acceptance, 30/37/12/18/86/300 counts, grouping/gates, phase boundaries, links and contradictions | FPR remediation recorded; exact-revision verification/TV1 re-review PENDING |
| PUB-03 | verify actual main/head/event base/trial merge parents/tree, approved merge strategy, no unrelated code/normative diff | historical technical PASS at ce2d292c + 8bb64a23; main moved to 1558f9f9 (#66); new revision/trial and affected-owner compatibility evidence PENDING |
| PUB-04 | active contribution/change-control/ruleset and L3 classification, actual independent stakeholder/owner acceptance for publication scope | PENDING; branch-protection API inaccessible (403), policy header ambiguous |
| PUB-05 | applicable source/actual affected consumer ACKs for proposal publication with exact revision/actions; no invented final ABI/DDL/SQL ACK | PENDING |
| PUB-06 | two eligible independent L3 human reviews on current diff, findings resolved, no self/coauthor approval; prefer formal GitHub Approve | PENDING |
| PUB-07 | required technical CI on exact reviewed HEAD and compatible current-main trial merge tree; no stale or skipped mandatory proof | BLOCKED: ws advisory, ce2d292c CI and observed main CI failed; new revision evidence required |
| PUB-08 | only after review preparation separately authorized, readiness status/ruleset verified and explicit TV1 merge decision | HOLD |
| PUB-09 | eligible non-author maintainer executes permitted merge and verifies exact main merge SHA/tree + post-merge CI, not normative activation | HOLD |
Do not merge #95 merely because TV1 reviewed File15. Draft docs initial review is not L3 stakeholder acceptance or independent review. If active policy requires stakeholder/ACK for proposal publication, obtain them before merge; RR-D12 selects actual publication-scope L3 acceptance and applicable ACKs, not final specialist implementation contracts. Verify active rules (v1.1 headers proposed on inspected governance sources) and branch protection; no self-approve/self-merge. If policy requires final contract acceptance before publication, HOLD and resolve policy/ordering explicitly rather than bypass by labeling docs L0. No member stacked design branch before publication. After separately approved publication, merge commits only accepted proposal, not normative sync/code or registry/runtime permission. G1 final specialist/stakeholder contract and G2 actual final ACK/human review still required. Current PUB HOLD.

## 16. Specialist handoff, task grouping and subsequent gates

After publication by independent maintainer and verified new main, each owner branches specialist docs from accepted current main (no stacked branch). Read Master/CR/README/requirements/decisions/interfaces/all affected specialists/UI/task/acceptance/release. TV1 coordinates sequential/cross review, confirms dependencies, scope/effort/test-first and evidence. Candidate doc branch names are illustrative only:
| Owner | Primary design scope | Required deliverables and handoff |
|---|---|---|
| TV1 | 3A, shared UI, DevOps | exact runtime ports, config/health/CD delta, resource/manifest/CI/controller, graph/RC and all owner handoffs |
| TV2 | 3B | actual baseline/DDL/grants/migration graph, global lock/transaction/UoW, D15/private storage/restore, IF05/09 and consumers |
| TV3 | 3C | exact ABI/DTO/typed vectors, four contracts, wallet/signers/threat model/governance, chain deploy/recovery and IF01/03/11 |
| TV4 | 3D | pricing/versions/Listing/Registry/readiness/FIFO/quote ports, Marketplace/Provider/network and UI |
| TV5 | 3E | accepted P2 closure, funded Intent/Job/cancel/V1/evidence/attachment/dispute/report/Client UI |
Each specialist reviews actual upstream/downstream interfaces, lists CONFIRMED/POTENTIAL/NO_IMPACT, affected normative/test paths, exact contract versions, remaining decisions/risks, test plan, effort/scope grouping proposal and source/consumer ACK actions. Cross-review by actual owners and eligible independent reviewers; no permission to implement in a docs branch. Record exact SHA/version and disposition; merge only approved docs via governance. Then final stakeholder acceptance/approved normative sync through separate reviewed PRs per CR-D04, G1/G2 closure, explicit task/group-specific G3 after actual accepted relevant dependencies. Unrelated Phase2 work continues; no full funded runtime before accepted Phase2 closure. 
AC-ADD-01 accepted at d55db49d: 86 logical task IDs /30 packages and baseline225 edges/17 layers retained, default one task/branch/PR or explicitly reviewed coherent grouping. Five candidate groups selected as reference only; none authorized; actual delivery count may decrease only after separate group review/authorization, contracted DAG proof and preserved every external accepted dependency/internal test-first sequence/all IDs/300 links/maximum review class/ACK/gates/rollback. Cannot group away B05A compatibility, independent migrations/role/contract approvals, runtime activation or release sign-off. TV2 one migration lane; one primary implementation PR per member, no mega branch or stacking; reserve review/handoff capacity. No new task IDs for DEVOPS overlap; A07B reconcile and A07D manifest as above. All implementation and runtime gates remain HOLD.

```mermaid
flowchart TD
 T[TV1 File15 and final package review] --> P[Separate PUB checklist and decision]
 P --> M[Independent proposal merge and main verification]
 M --> D[Five specialist design branches from updated main]
 D --> X[Cross-owner review and stakeholder contract acceptance]
 X --> N[Reviewed normative synchronization]
 N --> A[G1 and G2 actual closure]
 A --> G[Task or group specific G3]
 G --> I[Authorized implementation and accepted dependencies]
 I --> V[Authorized G4 verification / A05D isolated composition]
 V --> E[Domain E2E and applicable safety evidence in authorized scope]
 E --> K{Applicable activation requirements satisfied?}
 K -->|No| HOLD[HOLD]
 K -->|Yes| ACT[Separate G4 activation decision]
 ACT --> L[A07C integrated acceptance]
 L --> R[A07D exact RC candidate]
 R --> S[G5 exact RC sign-off]
 S --> H[G6 approved deployment target]
```

## 17. Finding ledger (14)

| Finding | v0.2 design response | Pending closure |
|---|---|---|
| RR-P1-01 | exact canonical RC bundle, immutable provenance and separate bound approval | actual schema/artifacts/checksums and G5 |
| RR-P1-02 | DEVOPS-05 5 ->11/10 topology delta, shared 3 images | approved CD/Compose delta and actual integration |
| RR-P1-03 | verified build vs published candidate vs accepted RC, distinct PUB/registry/G4/G5/G6 | actual permissions/negative gate tests |
| RR-P1-04 | automatic deployment only exact accepted RC and approved target after G5/G6 | protected approval record and controller eligibility proof |
| RR-P1-05 | chain-specific exact deployment manifests, idempotent reconcile and target binding | actual ABI/address/role/canonical/rehearsal |
| RR-P1-06 | single HTTPS origin, private service/S3, scoped secrets and browser transfer | reviewed ingress/credential/actual path tests |
| RR-P1-07 | single migration lane, expand/verify/cutover, atomic funded fence and compatible rollback | actual DDL/roles/migration/races |
| RR-P1-08 | encrypted coordinated off-host backup/restore, D15 and canonical quarantine | measured RPO/RTO, held coverage/key policy and rehearsal |
| RR-P1-09 | host lifecycle lock and durable IN_PROGRESS/RECOVERY_REQUIRED, stale-release guard | controller fault/rollback/record tests |
| RR-P1-10 | explicit PUB checklist, current-main exact CI, L3 stakeholder/ACK/independent review | actual current package review and separate authorization |
| RR-P2-01 | baseline vs pilot measured sizing, storage/global capacity and bounded pools | actual host/config/budgets/evidence |
| RR-P2-02 | actual component heartbeat/metrics, bounded logs and alert policy | A07A sizing/toolchain and tests |
| RR-P2-03 | durable RC evidence retention, SBOM/license/security disposition/hard stops | reviewed retention and actual proof |
| RR-P2-04 | five specialist handoffs, A07B/DEVOPS-05 overlap and AC-ADD-01 preserved | owner scope/effort/group decisions and ACK |
All 14 findings addressed in design or assigned explicit open evidence/action; no implementation finding technically closed, no runtime or release evidence claimed. Historical RR review: 14/15 texts accepted; File15 v0.2 subsequently accepted at 90bfee86. No normative source, DEVOPS-05, CR, code, CI settings, registry/deployment or runtime change. PUB/G3/G4/G5/G6, registry publication and MERGE HOLD. Next step: TV1 exact-revision re-review of this remediation, then separate publication checklist. No code or merge authorization.

## 18. Historical alignment record

The sections retained below are historical decisions and alignment notes at their original revisions. Earlier pending/review wording describes those points in time; sections1–17 and latest ledger govern current design directions and gates. No historical approval is transferred to later diffs.

## Requirements alignment
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
G-RC3 includes all 30 candidate FR and G-RC6 all applicable 37 candidate NFR after normative approval; bounded eligible test-credit faucet/gas preparation, priced listings and confirmed Provider reference, dual storage with demo-v1 unchanged, and independent mandatory anchor and settlement are release capability requirements. Prove legacy cutover/no retrocharge, both anchor and settlement under failure/retry, funded benchmark alongside baseline regression, approved D15 retention, role-scoped history/explorer and actual testnet rehearsal. Exact threshold/profile, specialist contracts and evidence pending; all release gates HOLD.

## Technical alignment
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
Release manifest must pin four contract addresses/bytecodes/ABI per Anvil and Sepolia, role grants/keys (no values), finalized-chain configuration, reviewed old-version drain/rollback, SeaweedFS version/image/compatibility and restore results, EVM toolchain/dependency lock and Foxism UI artifacts. Local 736-VU funded/regression tests separate from public testnet rehearsal; fail closed if selected network/storage compatibility fails, return to decision review rather than silent fallback. No mainnet, real-value payment or new Phase4 features.

## Interface alignment
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
RC evidence includes exact versioned ABI/DTO/DB/role manifest, EIP-712 vectors, distinct deadline and legacy cutover tests, durable stable action and canonical projection fencing, independent anchor/settlement recovery, rebind/refund and immutable storage compatibility. Full global lock-order/race proof and every source/consumer ACK required; no normative change or runtime permission from this alignment. All gates HOLD.

## Phase 3A alignment and DEVOPS-05 dependency
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
Observed main@8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5 merged #97 (docs/devops/COMPOSE_CD_DESIGN.md); #96 retired foundation workflow. Preserve single primary ci-cd.yml and specialized concurrency workflow, exact tested archive/digest pull-back, main-only separately authorized publication, separate deployment activation, host lock through migration/update/smoke/rollback/outcome, protected secrets and encrypted off-host restore policy. Five-service/three-app-image CD design requires reviewed Phase3 topology/manifest delta: 11 local/10 Sepolia application services proposed, shared exact backend digest across six backend processes (API, Manager and four new), pinned Anvil/SeaweedFS/external images and four ABI manifests. No assumption CD has been implemented/activated. RC includes separate finalized/pending verification, independent RPC disagreement/freshness proof, durable signer/nonce/unknown recovery and offline admission, process health/drain/fault isolation, measured final budgets and funded profile. Candidate 30/60min expiry and 30/45s drain/grace are not deployment defaults; no rebase or normative/CD source edit. All gates HOLD.

## Phase 3B alignment
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
RC manifest includes reviewed 18+18 candidate physical schema/migration graph, real role grants and lock-race proof, approved D15 field/expiry/tombstone and atomic funded cutover; preserve no retrocharge and no destructive downgrade. Pinned SeaweedFS compatibility, global/owner quota sizing, immutable copy and guarded cleanup. Encrypted off-host coordinated PostgreSQL/object manifest backups, 24h cadence/7d retention and RPO24h/RTO4h rehearsal candidates (not safe loss guarantee). Restore keeps financial sending/admission and destructive cleanup HOLD until chain/nonce/consumption/hold/object reconciliation; missing off-chain records cannot prove no admission/dispute/refund, quarantine affected scope until proven safe. Align #97 CD backup policy and final measured release parameters. No deployment permission.

## Phase 3C alignment
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
RC pins compiler/OZ/Foundry/EVM target/ABI and bytecode, deploymentId, chain/contract versions, FXTC metadata/cap and final measured faucet policy, role ownership/governance and private key custody evidence, SIWE/EIP712/commitment vectors, Foundry fuzz/invariant/static and cross-system proof. Reviewed 2-of-3 governance dependency preference not deployment approval; old contract drain and compatible token reuse, no supply reset, emergency revoke/quarantine and safe exits proven. Separate approved Anvil E2E and Sepolia rehearsal, no mainnet, no public load proof. D15 field/retention and exact release constants pending; Phase4 only deploy exact approved RC.

## Phase 3D alignment
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
RC includes accepted P2 scheduler/DB/role dependencies, exact price/cap and commercial versions, canonical Provider readiness vs signer gate, strict FIFO at DB admission, bounded scan/pool proof, shared versioned Listing API/v1 read compatibility and fenced incompatible writers with legacy no retrocharge/no unfunded new Job. Role-correct Provider/Marketplace/Network and lifetime reputation, truthful stale/unknown/privacy, actual backend browser E2E. 5s/15s polling and scan sizing candidates measured; unchanged PERF-736-V1 and separately approved funded profile, actual chain confirmation separately. Independent anchor and settlement confirmations, no compulsory dispute. No release constants or deployment approval.

## Phase 3E alignment
TV1 accepted Phase 3D v0.2 and selected P3E-D01..12 option A on 2026-12-01 at PR #95 @ `27d0d218ac30fc056efaa179cd087b2d7fb17c53`. See [Phase 3E v0.2](PHASE3E_JOBS_WORKER.md). This approves Client workflow, execution reuse, durable decisions, storage/report/proof/dispute and API/task directions including calibration candidates, not final DTO/DDL/SQL/encoding/retention/access policy, implementation evidence, stakeholder or independent human approval, cross-owner ACK, code, runtime activation or merge.
RC requires accepted P2 exact execution dependencies/real integration, owner abandon and admission/refund recovery, fixed immutable deadlines and cutover/replay, five-state Job and QUEUED cancel, exact V1 and independent anchor/settlement/proof, scoped dispute and OPEN hold, actual SeaweedFS private one-attachment/pin/report/export/restore evidence. Synthetic report digest separate, no artifact/quota/chain availability gate on GPU release. D15 retained proof/report export field policy and stakeholder ACK before activation. Browser authoritative Client workflow incl offline/stale/wrong chain/expired, role privacy, 2s/5s calibration measured; actual 736 baseline and separately approved funded profile, 202 not admit. 30 packages/86 tasks candidate, all tests NOT_RUN; Phase4 only deploy exact accepted RC.

## UI Design alignment
TV1 accepted Phase 3E v0.2 and selected UI-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. See [UI Design v0.2](PHASE3_UI_DESIGN.md). This approves visual, UX, frontend architecture and ownership directions, not revised-text acceptance, actual asset/font/dependency licenses, visual reference capture, accessibility conformance, exact API/DTO, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
RC requires U01-A..J: original Foxism brand/asset provenance and permitted Inferix reference comparison or separately approved scoped exception, exact dependency/font/license records, all approved role routes with real backend, wallet/finance/privacy and in-memory session safety, authoritative independent lifecycle states, sanitized public network/Explorer and Admin read-only. Actual screenshots 1440/768/390 and 320 reflow, WCAG2.2 AA target/manual keyboard/assistive and contrast evidence, production typecheck/build/browser E2E/no broken links or unexplained console errors. Polling calibration incl Admin5s measured, no new 736 baseline workload or fake metrics. All NOT_RUN; reference/asset/dependency and exact test/ACK/stakeholder evidence pending; Phase4 deploy accepted RC only.

## Task Assignment alignment
TV1 accepted UI Design v0.2 and selected TA-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`. See [Task Assignment v0.3](PHASE3_TASK_ASSIGNMENT.md). This approves task/dependency/reviewer-routing/governance directions only, not revised-text acceptance, final specialist contracts, actual stakeholder/human approval, ACK, evidence, merge or code/runtime permission.
Canonical graph30 packages/86 tasks, 225 edges/17 layers, no cycles structurally. A05D isolated G4 verification separately authorized, domain acceptance and A07C actual integrated load/recovery before A07D exact RC candidate. Separate G4 activation decision after applicable safety proof, no release/public activation without G5/G6. A07D prepares candidate and evidence for final G5 sign-off, not requiring its own final sign-off to prepare. All G-RC1..8 remain HOLD, no deployment authorization. One primary task/owner WIP, current HEAD/base and accepted dependency evidence, independent reviewers, all source/consumer ACKs; actual Phase2 closure/contract/stakeholder/normative sync and tests pending.

## Acceptance Criteria alignment
TV1 accepted Task Assignment v0.3 and selected AC-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`, with additional direction permitting task grouping to optimize time. See [Acceptance Criteria v0.2](PHASE3_ACCEPTANCE_CRITERIA.md). This records TV1 direction and exact previous-text acceptance, not acceptance of revised text, actual test results, specialist/independent/stakeholder approval, ACK, code, runtime, merge or deployment permission.
24 system acceptance groups/30 specialist groups, 67 requirement IDs, 86 logical task IDs/300 task-to-group links, original 225-edge/17-layer graph unchanged. Default one task/branch/PR or separately approved coherent grouping under AC-ADD-01; preserve all member IDs, external dependency order, highest risk/review, tests, owner/ACK, gate/rollback boundaries. 80 delivery PR is a selected planning reference only; no concrete group authorized and actual delivery count not frozen. Structural checks only; all new tests NOT_RUN.
G-RC1..8 require complete mandatory exact-RC evidence, no mandatory FAIL/NOT_RUN/BLOCKED/ERROR, no unresolved flaky safety. A05D authorized verification -> domain E2E -> A07C -> A07D candidate -> G5 final sign-off. 6 baseline +6 canonical funded benchmark runs planned, separate full funding timings and public rehearsal, no mainnet/202 success. Encrypted coordinated DB+object backup 24h cadence/7d rolling/RPO24h/RTO4h candidates, restore quarantine/canonical/hold reconciliation and no destructive rollback. Actual environment, exact manifests, security/license/SBOM, profile/restore evidence pending File15.

## Latest release review ledger
TV1 explicitly accepted Acceptance Criteria v0.2 and AC-ADD-01 controlled task grouping and selected RR-D01..12 option A, with no additional requirements, on 2026-12-02 (Asia/Bangkok) at PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`. This records approval of the pinned File14 text and grouping policy, and release-design directions only. Historical record at d55db49d: the revised File15 text and final package had not yet been accepted; see the current FPC ledger in File15.
Next step: TV1 exact-revision re-review of this remediation, then separate publication checklist. No code or merge authorization.

## Current Final Package Consistency remediation and publication ledger
TV1 explicitly accepted Release Readiness v0.2 at PR #95 @ `90bfee86459ffe28bec76dad821c59800074e448` and selected FPC-D01..06 Option A on 2026-12-02 (Asia/Bangkok), without additional requirements. This authorizes proposal-only remediation and an 80-delivery-PR planning reference, not acceptance of the resulting exact diff, stakeholder acceptance, independent review, actual source/consumer ACK, code, runtime, registry/deployment activation or merge. All 15 original pinned document reviews are recorded; subsequent alignment diff remains subject to TV1 re-review. Current package: DESIGN_REVIEW_ONLY / CODE_HOLD / DO_NOT_MERGE.

### Finding dispositions (11 P1 + 6 P2)
DESIGN_RESPONSE records proposal remediation, not implementation closure or independent approval. Exact revision TV1 review and PUB-02 remain pending.

| Finding | Design response | Pending verification / owner |
|---|---|---|
| FPC-P1-01 | File01 canonical independent Gateway/Admission/Adjudicator/Maintenance; shared Backend image, separate identity/lifecycle | TV1/2 grants/process config G3/G4 |
| FPC-P1-02 | File06/08/11/14 restricted Phase 2 D-01 Option C SHA-256 + trusted binding; Simulator original bytes replay; no API raw evidence read | TV2/3/5 actual duplicate/race oracle |
| FPC-P1-03 | File05/09/11/14 distinguish Phase 2 D-16 B, PR #60 FAILED_NO_RECEIPT A, P3-D16 | TV1/3/5 Phase 2 closure |
| FPC-P1-04 | File10/13 D04A isolated only, A04B recovery/fence before actual readiness; DAG unchanged | TV1/4/2 contract G3/G4 |
| FPC-P1-05 | File08/10 scoped Listing SKIP LOCKED normative delta; strict FIFO/no bypass | TV2/4 exact SQL/global lock graph G3 |
| FPC-P1-06 | File04/08/14 detected_at +1h warning/+24h critical if unresolved | TV2/1 actual clock/oracle |
| FPC-P1-07 | File06/11/14 preserve endpoint-specific 413, internal dispatch oversized 422, Logout 400 and exact auth/body precedence (FPR-D01) | TV2/3/5 actual regression and v2 specialist mappings |
| FPC-P1-08 | File07/15 exact RC promotion/retry after originating workflow, no rebuild/new source commit | TV1 A07B mechanism/permissions/tests |
| FPC-P1-09 | File07/13/14/15 A07B tested mechanisms, A07C rehearsal, A07D assemble only | TV1 exact artifacts/reruns |
| FPC-P1-10 | File04/10/14 separate Listing creation/display, usable quote, BOUND admission, allocation | TV4/5/2 actual guards |
| FPC-P1-11 | File13/15 G4 verification/A05D, domain E2E, separate activation, A07C/A07D/G5 | TV1/all explicit scope/activation |
| FPC-P2-01 | File03/15 15/15 original pinned reviews, File15 at 90bfee86 | current FPC diff review |
| FPC-P2-02 | Remove duplicated default/grouping prose | current diff review |
| FPC-P2-03 | Historical/current ledger separation | no new approval inferred |
| FPC-P2-04 | PERF-736-FUNDED-V1 candidate name | TV1/all approved ADR amendment |
| FPC-P2-05 | Expanded exact-revision dual ACK template below (FPR-D02) | actual named and dated source/each consumer ACK with evidence |
| FPC-P2-06 | Protected main observed; header ambiguous; formal independent reviews pending policy/ruleset verification | eligible maintainer before PUB-04/08 |

### Current-main reconciliation (read-only)
Pinned proposal baseline remains ebf5b472e08d8c03705083f97d6c8254d813d95c / ef047766a4b103a51f8e2b21cebe7230a87a6659. Reviewed proposal 90bfee86459ffe28bec76dad821c59800074e448 / d0ef639ea55e5d21c1df2a3b63d702fcceaf241a; main 8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5 / 5b6b2da9e5eadff54c8402c43293abf5e970e00c. Six intervening commits, eight changed paths. Actual patches reviewed: retire foundation.yml; DEC-P2-L2-SOURCE-SYNC-01 replaces old foundation CI with exact required quality gate; Phase1 foundation and Phase2A handoff update workflow names; Phase1B schema matrix and Phase2B DB_TEST_ISOLATION use disposable compose.test.yaml per-run project/credentials/marker/dynamic loopback port, preserve destructive-test fences, never product DB. COMPOSE_CI_CD_DESIGN confirms sole primary ci-cd.yml, specialized test-concurrency.yml, PR proposed merge tree and exact PR head/base recording. #97 [DEVOPS-05](https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5/docs/devops/COMPOSE_CD_DESIGN.md) design only, not implementation/activation; absent on proposal ancestry, pinned source reference. Preserve separate main-only publisher and target deployment. No direct file overlap with 15 proposal paths, but actual current-main trial merge tree and new exact-revision CI still required. No rebase/merge/base update. Historical run 46706519285: 8 success jobs incl Required technical quality gate, main-only retention skipped; not evidence for new commit or Phase3 features. Branch protection API 403 and rules endpoint unavailable; do not infer active policy.

### Normative delta matrix (future approved PRs only)
| Source | Explicit delta before affected code | Owner |
|---|---|---|
| Project Vision & Scope / SRS | testnet hybrid, valueless credits, dual storage, Phase3 release-ready/Phase4 deploy-only | TV1 |
| Functional Requirements | wallet, quote/fund/bind/admit, evidence/settlement/UI; Listing creation independent of readiness; FR-DP-03 early resolution of unique timely dispute and eligibility after resolution | TV1–TV5 |
| Non-functional Requirements | separate funded workload, financial safety, privacy, detected_at alert clock | TV1–TV3 |
| System Architecture | 11 local/10 Sepolia services, four independent processes, trust boundaries | TV1 |
| ADR-008 | scoped blockchain exclusion supersession only after CR acceptance | TV1/3 |
| ADR-007 | PERF-736-V1 preserved; PERF-736-FUNDED-V1 versioned action mix/timing/fixtures; 6+6 runs planned | TV1/all |
| ADR-004/005 | preserve V1/transport/deadline/retry; extensions not raw callback privilege expansion | TV3/5/1 |
| Phase 2A P2A-DEC-04 | EVM integration timing Phase4 -> Phase3, preserve execution | TV1 |
| Database Design | scoped D-01 probe/oracle; schema/grants/locks; strict FIFO Listing/head SKIP LOCKED restriction, retain permitted Outbox; migration/retention | TV2/4 |
| API Contract | v2 Intent, wallet, storage/dispute/cutover; preserve accepted endpoint-specific body/auth/error order (Login/Listings 413, internal dispatch 422 VALIDATION_ERROR, Logout 400 before auth); existing exceptions are preservation, not a new normative delta | TV2–TV5 |
| Module Design | ports, ownership/capabilities and independent lifecycle | TV1/all |
| Test Design | 67 requirements, 86 task IDs, exact oracles and mandatory acceptance | TV1/all |
| DEVOPS-05 | 11/10 topology, three app images, exact RC promotion/retry after workflow; A07B mechanisms, A07C rehearsal, A07D assemble | TV1 |
| Affected Phase2 docs | actual contract deltas only; preserve accepted D-01/D-16/G1/V-OUT/D-18 and closure prerequisites | affected owners |
No normative source changed; CR is proposal not scope activation.

### Specialist obligations (not automatic publication blockers)
| Obligation | Owner | Due before |
|---|---|---|
| Exact ABI, Solidity roles, golden vectors | TV3 | affected G3 |
| SQL lock graph incl implicit locks, actual grants | TV2/4 | affected G3 |
| D15 field-level privacy/retention, durable prepared anchor material, backup/purge | TV2/3/1/5 | affected G3 |
| SeaweedFS pinned version/license/compatibility | TV2/5 | B05A then dependent integration |
| Funded fixture/timing, valid workload | TV1/all | A07C |
| Inferix reference capture/asset rights, exact route/DTO | TV1/4/5 | affected UI G3 |
| Host sizing/pool/storage limits | TV1/2 | RC acceptance |
| Actual Phase2 execution closure | TV1–TV5 | full funded runtime/G4 activation |
| Individual grouping authorization | affected owners + TV1 + independent review | group branch/code |
| Provider/domain/target secrets | TV1 | G6 |
Specialist docs after proposal publication under separate docs authorization, not blocked by their own G3. Code requires applicable accepted contracts/G1/G2/G3. D04A isolated only before A04B/recovery. A05D G4 verification permits authorized domain E2E proof; separate G4 activation after applicable evidence, then A07C/A07D/G5. Public deployment separately authorized G6.

### Exact RC promotion after originating main workflow
A07B defines and tests a separately authorized promotion/retry entrypoint binding exact existing source/tree, verified immutable manifest, digests, target and current approval/activation; revalidate eligibility and stale-release rules, call serialized host controller. No rebuild, new main commit solely to trigger deployment or PR privileged path. Unknown outcomes reconcile durable identity and controller lock before retry; reject changed/stale/partial manifest, disabled approval, wrong target and missing proof. Exact trigger and permissions require specialist review. A07C rehearses those exact controller/migration/smoke/rollback artifacts and integrated acceptance; A07D packages and prepares G5 sign-off only. Any executable/artifact change requires affected rerun and renewed exact RC approval.

### Publication ACK template (blank, not actual approval)
```text
ACK_TYPE: PROPOSAL_PUBLICATION
PR: #95
IMPACT_RECORD_ID: <XPH-task-sequence>
SOURCE_PHASE / SOURCE_OWNER: <phase, human login>
CONSUMER_PHASE / CONSUMER_OWNER: <one per actual affected consumer>
REVIEWED_HEAD: <full SHA>
REVIEWED_MAIN_SHA / TREE: <full SHA/tree>
REVIEWED_TRIAL_MERGE_SHA / TREE: <full SHA/tree if applicable>
CHANGED_PATHS / SOURCE_CONTRACT_VERSION: <old -> new; exact paths/revisions>
CHANGED_CONTRACT_OR_ASSUMPTION: <before -> after>
IMPACT_CLASS: NO_IMPACT | POTENTIAL_IMPACT | CONFIRMED_IMPACT
AFFECTED_PHASES / CONTRACTS / REQUIREMENTS / ADR / API / DB / TEST_IDS: <list>
IMPACT_RATIONALE: <compatibility, migration, schema/API/permissions/UI/test/CI/timeline>
VERIFICATION: <command, test IDs, PASS/FAIL/BLOCKED/NOT_RUN, evidence link>
SOURCE_ACKNOWLEDGEMENT: <human login, decision, date UTC, evidence link>
CONSUMER_ACKNOWLEDGEMENT: <human login, ACK_COMPATIBLE |
  ACK_WITH_ACTIONS | REJECTED/BLOCKED, date UTC, evidence link>
OPEN_ACTIONS: <action, responsible human, due date/checkpoint, closure evidence>
CLOSURE_GATE: <publication or later specialist gate; verified transition if accepted>
LEADER_COORDINATION: <human login, date, linked decision>
LINKED_CHANGE_CONTROL: <L3 CR, PR, decision>
GATE_STATUS: AWAITING_CROSS_PHASE_ACK | BLOCKED_INTERPHASE | CLOSED
REVIEWED_AT_UTC: <timestamp>
EVIDENCE_LINK: <actual PR comment/review/record>
SCOPE: proposal publication only; no code/runtime/normative activation/deployment
```
Actual source and every affected consumer owner must separately acknowledge the exact diff with named human, date and evidence link under [Inter-phase Change Control](../../../development/interphase-change-control.md) §3–4. ACK_WITH_ACTIONS does not clear a publication-blocking action unless closed or a verified transition is separately accepted; REJECTED/BLOCKED retains HOLD. Later specialist obligations must have owner and closure gate. Independent L3 stakeholder acceptance required; no fabricated ACK. Two eligible independent formal human L3 reviews of current exact diff under conservative publication plan until active policy confirmed; no self/coauthor approval. Protected main observed, exact enforcement and v1.1 policy header ambiguity require eligible maintainer verification. No governance source changes.

### Current gates
PUB-01: 15/15 original pinned texts accepted; TV1 FPR-D01..04 A at ce2d292c; resulting exact FPR diff acceptance pending.
PUB-02: 17 design responses re-reviewed (14 PASS, 2 PARTIAL, 1 PENDING governance at ce2d292c); bounded FPR remediation recorded; exact resulting revision review pending.
PUB-03: historical technical compatibility verified for ce2d292c + 8bb64a23. New main 1558f9f9 and resulting FPR HEAD require refreshed trial and source/consumer compatibility checks; active merge strategy pending.
PUB-04: active policy/ruleset and independent stakeholder L3 acceptance pending.
PUB-05: affected source/consumer publication ACKs pending.
PUB-06: two eligible independent human L3 reviews pending.
PUB-07: BLOCKED by observed ws vulnerability and failed required gate; new revision exact CI/trial evidence pending; no stale PASS or gate bypass.
PUB-08/09 HOLD: separate TV1 merge decision and eligible independent merge/main verification only after gates.
G1/G2/G3/G4/G5/G6 and registry/deployment activation remain HOLD as applicable. All new Phase3 application/acceptance tests NOT_RUN. No code, merge, runtime, registry or deployment permission.

## Final Package Re-review remediation and publication evidence (FPR)
TV1 explicitly selected FPR-D01..04 Option A at PR #95 @ `ce2d292ce2745e6ad4228d9cf95b060c68fda7ab` on 2026-12-02 (Asia/Bangkok), without additional requirements: preserve endpoint-specific existing contracts; record exact publication provenance and complete inter-phase ACK template/PR description; record the separate main dependency security blocker and proposed remediation scope only; preserve publication governance and the 86-task canonical DAG/80-PR planning reference. This authorizes this bounded docs-only revision and PR description update, not acceptance of the resulting exact diff, independent stakeholder/owner acceptance, human review, actual ACK, code, merge, runtime, registry or deployment activation.

At ce2d292c the independent automated structural re-check confirmed 15 proposal paths, 30 FR/37 NFR, 18 P3 decisions, 12 interfaces, 30 packages, 86 logical task rows, 225 canonical edges/17 layers, 300 acceptance links, 24 system and 30 specialist acceptance groups, no unknown/cyclic dependencies, and 288 relative link targets in the tested trial tree. The 80-PR reference contracted to 80 nodes/216 edges/15 layers, no cycles. These were design-structure checks, not application tests or independent human approvals.

| Re-review finding | Authorized FPR design response | Closure |
|---|---|---|
| FPR-P1-01 / FPC-P1-07 | File06/11/14 explicit endpoint precedence and preserved dispatch 422; normative delta notes existing contract | resulting diff review; actual tests NOT_RUN |
| FPR-P1-02 | Distinguish event-base metadata, baseline and actual trial parents/tree below | revalidate exact current revision and main; workflow changes require separate authorization |
| FPR-P2-01 / FPC-P2-05 | Complete blank dual ACK template, owner/date/evidence and actions | actual ACKs pending |
| FPR-P2-02 | Current PR description and task terminology, preserve historical decisions | metadata updated separately after commit; resulting exact diff pending |
| FPC-P2-06 | Active governance/ruleset still unverified; conservative independent formal review plan | eligible maintainer verification before PUB-04/08 |

### Pinned historical trial-merge provenance (not reusable current evidence)
| Identity | Verified value |
|---|---|
| Original design baseline / merge base | ebf5b472e08d8c03705083f97d6c8254d813d95c |
| PR event base metadata from historical CI | ebf5b472e08d8c03705083f97d6c8254d813d95c |
| Reviewed source HEAD / tree | ce2d292ce2745e6ad4228d9cf95b060c68fda7ab / a3bba63b8c9d61bda82c0f3a040c869dc9092de7 |
| Actual main / first parent | 8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5 |
| Actual main tree | 5b6b2da9e5eadff54c8402c43293abf5e970e00c |
| Trial merge second parent | ce2d292ce2745e6ad4228d9cf95b060c68fda7ab |
| Tested merge commit / tree | 4cb38ffec3ee5f837afa185ed557a6938066b5b2 / 6d2c77941e2fd532d548a721044cfb5bfc64ec91 |
| Exact CI source verification | [run 46792868066, validate job](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46792868066/job/143159459905) logs checkout/tested_commit/tree matched above |
| Blob comparison | 330 current-main file entries -> 345 trial entries; exact 15 proposal blobs; zero unrelated changes |

PR event metadata base differed from actual merge first parent. The actual tested tree was correct for that historical pair. Do not interpret the metadata field as proof of current main, nor claim current technical PASS from historical verification. Re-read actual merge parents/tree and exact CI provenance after every HEAD/base change. No workflow change, rebase or merge is authorized here.

### Main moved after re-review
Observed main `1558f9f968e54d39b43ef064dbece1f0bdc66466` / tree `336a3680fc3ae67e24b99231019c93727fe7dc04`. [PR #66](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/66) landed Phase2B D-20 / B-IF-07A design addendum after the previous snapshot, with six changed paths under tv2-p2b-precode (OPEN_DECISION_REGISTER, P2B_TEST_MATRIX, P2B_UOW_INTERFACES, PHASE2_ROLE_GRANTS, PHASE2_SCHEMA_MATRIX, RUNTIME_BUDGET). No application code/DDL/grant change in that delta. [Pinned interface source](https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/1558f9f968e54d39b43ef064dbece1f0bdc66466/docs/development/handoffs/phase2/tv2-p2b-precode/P2B_UOW_INTERFACES.md) includes bounded cross-Job discovery, independent deadline pass and supervised outstanding-operation ownership, typed CommitOutcomeUnknown for reject/finalize/fallback, kind-specific read-only coherent reconciliation and fresh-evidence re-drive, no ordinary re-drive of SettlementUnknown, process-local identity fence distinct from resource release, and signed-carrier/restart implementation gates. D-20 remains subject to scoped owner ACKs, actual implementation/parameter/test closure. TV1/TV2/TV3/TV4/TV5 to reconcile exact accepted Phase2 dependencies in applicable specialist design and before G3/G4; preserve no broad oracle access, independent finalization and locked durable guards; no new grants, schema, task edges or presumed implementation closure. Record this as source reconciliation, not a new Phase3 architecture decision. No proposal path overlap observed in main delta. New trial-tree proof pending after FPR commit.

### PUB-07 security blocker (separate main PR proposal only)
Observed failed runs [PR #95 at ce2d292c, 46792868066](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46792868066) and [main 1558f9f9, 46793979740](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46793979740), both completed FAILURE. Each had six success jobs, Frontend and Required technical quality gate FAILURE, main archive retention SKIPPED. Frontend npm audit --package-lock-only reports HIGH [GHSA-37g9-w4hg-h9qr](https://github.com/advisories/GHSA-37g9-w4hg-h9qr), affected ws 8.0.0–8.22.2 per actual audit log. [Pinned main lockfile](https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/1558f9f968e54d39b43ef064dbece1f0bdc66466/frontend/package-lock.json): node_modules/ws 8.22.0, dev:true, pulled by jsdom 27.4.0 (range ^8.18.3); unchanged by proposal. Frontend audit exits 1; tests/typecheck/build do not run, required frontend-vitest.xml absent, upload failure is downstream symptom. Do not mark test PASS or treat a rerun as a fix. No claim of production exploitability from dev dependency evidence.

Proposed separate bounded security maintenance PR from then-current main, coordinated by TV1 and affected Frontend owner(s); not created or authorized in FPR-D03. Scope: reproduce audit, confirm upstream advisory/fixed compatible version and dependency provenance, apply smallest reviewed lockfile update (package manifest only if demonstrably necessary and approved), review all transitive changes, preserve runtime/API behavior. No npm audit fix --force, unrelated upgrades, forced overrides without review, audit suppression, workflow bypass or relaxed artifact requirement. Use the actual frontend CI commands: npm ci; npm audit --package-lock-only; npm test -- --reporter=junit --outputFile=artifacts/frontend-vitest.xml (create artifacts directory); npm run typecheck; npm run build; verify real JUnit, full required technical quality gate and applicable regression tests on exact security PR/main tree. Classify actual diff under existing rules and independently review; separate TV1 authorization and non-author merge required. Then refresh PR #95 trial merge and exact current CI against fixed accepted main. No dependency or workflow changed here; no security PR opened, no code authorization. PUB-07 stays BLOCKED until verified evidence, not merely a dependency version proposal.

### Current authoritative FPR gate status
PUB-01: 15/15 pinned original approvals; FPR directions approved at ce2d292c, resulting exact revision acceptance pending.
PUB-02: FPR design responses recorded; current diff/structural review pending; no independent human acceptance implied.
PUB-03: historical technical PASS, refresh main/HEAD/trial parents/tree and exact source compatibility incl #66; active merge strategy still pending.
PUB-04: active policy/ruleset details previously inaccessible (403); independent L3 stakeholder acceptance pending.
PUB-05: actual dual source/consumer publication ACKs pending; blank template not approval.
PUB-06: two eligible independent formal human reviews of current diff pending; no self/coauthor review.
PUB-07: BLOCKED by ws advisory on both historical proposal and observed main; exact current revision CI required.
PUB-08/09: HOLD, explicit separate merge decision and eligible non-author merge only after all applicable gates.
G1/G2/G3/G4/G5/G6 and registry/deployment remain HOLD as applicable. All new Phase3 application tests NOT_RUN. No code, merge, registry, runtime or deployment activation.
