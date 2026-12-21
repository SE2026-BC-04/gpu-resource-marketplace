# PERF-736-V1 verification tools

This directory contains a deterministic k6 workload, fixture-plan and authenticated-account manifest generators, telemetry collector/validator, a native PostgreSQL read-only correctness oracle, and a runner for the repository's existing Phase 2 acceptance tests. It does not alter services, database migrations, runtime composition, or acceptance thresholds.

## Approved campaign

### Funded campaign preparation (incomplete)

`funded-journey.mjs` provides synchronous, injectable multi-step action mechanics,
unique child request IDs and a single post-action think interval.
`funded-analysis.mjs` provides a preliminary correlation and admission-sample
check. These modules are not wired to the k6 runner, the real funded API,
chain finality, or an independent committed readback. The boolean fields in
the preliminary analysis are inputs, not proof that a real SUT satisfies them.
Its verdict remains BLOCKED. Do not use these helpers as campaign evidence.
The exact request binding, trusted outcome/readback evidence and funded matrix
must be agreed with TV2/TV3/TV5 and approved by TV1 before normative runs.

`profile.mjs` fixes the accepted ADR-007 profile: 736 VUs (552 Client, 147 Worker, 37 Admin), a 120-second ramp, 600-second plateau, 5-second post-action think time, seed `20261017`, three repetitions for each of SCA-1X and SCA-5X. The campaign planner emits six runs and pins k6 2.4.0 by image digest. Read/submit p95 and unexpected 5xx thresholds are copied from the approved design. A local tool check is not performance acceptance.

## Deterministic fixture and account files

Generate a source-pinned logical fixture plan with:

```powershell
node benchmarks/perf736/generate-fixture.mjs `
  --dataset=SCA-1X `
  --source-revision=<full-40-character-SHA> `
  --fixture-epoch-utc=<fixed-UTC-ISO-timestamp> `
  --output=<new-fixture-plan.json>
```

The plan has deterministic test identities and IDs, role-correct job/listing references, fixed counts, supported submit dimensions, and an SCA-1X prefix preserved in SCA-5X. It is a seed input artifact, not a database mutator. Load it only through the integrated candidate's approved disposable-database fixture provisioning path. Native account provisioning/login is an external prerequisite; then bind only test actor tokens:

The disposable native provisioner implements that path for a fresh TEST_PROFILE database. It refuses any deterministic identity/Job collision and does not delete retained terminal history; restore each repetition into a new disposable database. Run `provision_fixture.py --help` for the explicit inputs. The identities phase requires a disposable owner URL, exact DB/role confirmation, Alembic revision, bounded lock/statement timeouts, an explicit shared test-password environment variable, and an external active-Worker manifest path. After the real key-provisioning CLI registers the active Worker keys, the jobs phase materializes committed terminal graphs and queued Jobs using the owner-bound test signer source and an approved callback verification profile. It writes the normalized snapshot to a new external file. The fixture path was exercised on native PostgreSQL for SCA-1X; SCA-5X has not yet been materialized or measured.

```powershell
node benchmarks/perf736/bind-accounts.mjs `
  --plan=<fixture-plan.json> `
  --actors=<private-native-actor-token-inventory.json> `
  --fixture-sha256=<normalized-database-snapshot-SHA256> `
  --attestation=<private-clean-api-launch-attestation.json> `
  --output=<new-private-accounts.json>
```

Acquire that native token inventory through the actual API, not by creating tokens in the fixture seeder:

```powershell
uv run --project backend --locked python -m benchmarks.perf736.disposable_api_replicas `
  --profile=TEST_PROFILE `
  --host=127.0.0.1 `
  --first-port=<explicit-loopback-port> `
  --replica-count=<explicit-bounded-test-only-count> `
  --startup-timeout-seconds=<explicit-bounded-timeout> `
  --plan=<fixture-plan.json> `
  --snapshot=<native-fixture-snapshot.json> `
  --fixture-database-url-env=<disposable-owner-url-env-name> `
  --expected-database=<exact-disposable-database-name> `
  --expected-role=<fixture-owner-role> `
  --confirm-database=<same-exact-database-name> `
  --expected-alembic-revision=<exact-applied-revision> `
  --attestation-output=<new-private-api-launch-attestation.json>
```

The owner-side preflight compares the live native snapshot with the approved plan and snapshot. Each API child checks its effective `Settings.database_url`, `gpm_api_app` login, local database name, PostgreSQL instance identity and Alembic revision before binding its loopback port. The resulting private receipt names every verified process and the exact DB instance; no production endpoint or extra grant is involved. The helper requires each `/auth/me` route to challenge an unauthenticated request and terminates all child processes on shutdown. It exists only to provision authenticated tokens before the 900-second token lifetime; it is not the measured five-service runtime and must not be used to claim application scaling. Start it only after configuring the disposable API database/JWT/cursor secrets, then pass the emitted receipt and every loopback URL to inventory below. The login concurrency is a separate explicit bounded input shared across those real instances.

```powershell
uv run --project backend --locked python -m benchmarks.perf736.actor_token_inventory `
  --profile=TEST_PROFILE `
  --plan=<fixture-plan.json> `
  --snapshot=<native-fixture-snapshot.json> `
  --attestation=<private-clean-api-launch-attestation.json> `
  --api-base-url=http://127.0.0.1:<first-disposable-api-port> `
  --api-base-url=http://127.0.0.1:<additional-real-api-replica-port> `
  --password-env=<shared-test-password-env-name> `
  --timeout-seconds=<explicit-request-timeout> `
  --login-concurrency=<explicit-value-from-1-through-32> `
  --minimum-token-runway-seconds=720 `
  --output=<new-private-actor-token-inventory.json>
```

The password is not written to the token inventory. Every planned Client, active Worker and Admin must pass real Login and `/auth/me`; the tool also probes the same read operations used by the k6 workload with one representative identity per role:

| Action / role | Real API smoke operation | Fixture binding |
|---|---|---|
| Client browse | `GET /api/v1/gpu-listings?scope=marketplace&limit=20` | seeded ACTIVE listings |
| Client Job | `GET /api/v1/jobs/{job_id}` | first owned terminal Job |
| Client Signed Result | `GET /api/v1/jobs/{job_id}/signed-result` | first owned retained terminal Job with a Signed Result |
| Worker owned Listings | `GET /api/v1/gpu-listings?scope=mine&limit=20` | active test Worker's seeded Listings |
| Worker assigned Jobs | `GET /api/v1/jobs?scope=assigned&limit=20` | active test Worker identity |
| Worker reputation | `GET /api/v1/workers/{worker_id}/reputation` | first active test Worker |
| Admin dashboard | `GET /api/v1/dashboard/admin` | first Admin test identity |
| Admin all Jobs | `GET /api/v1/jobs?scope=all&limit=20` | first Admin test identity |
| Admin reputation review | `GET /api/v1/workers/{worker_id}/reputation` | seeded active Worker target |

These reads run against the explicitly configured local disposable API, never a production URL. The preflight checks one identity per role for route/fixture alignment; the separate native authorization tests verify row isolation. It verifies that every JWT retains the explicit requested runway; `720` seconds is the existing 120-second ramp plus 600-second measurement window. Generate a fresh inventory immediately before each measurement. The Admin action remains `review_dispute_or_reputation`; the current fixture binds it to a seeded reputation target, while the k6 workload also supports the documented per-Job Dispute route when a target is supplied. The approved SCA fixture does not seed Disputes or define a split, so no Dispute-path coverage is claimed and no fixture or route choice is added.

For a preflight on a **separate disposable database copy**, explicitly add `--smoke-workload-mutations`. It submits one 1-GPU/2-second Job with a fixture-bound idempotency key and edits one reserved Worker Listing's mock price from its seeded value to the approved fixture edit value. Before the first POST it creates an owner-only dirty marker in a persistent per-user state directory, keyed by database name and database OID. The key remains stable across PostgreSQL restarts and container IP changes, so changing snapshot or API receipt paths or restarting PostgreSQL cannot clear an unknown mutation outcome. Recreating a database on the same PostgreSQL cluster changes its OID; a new cluster that reuses the same database OID may conservatively encounter an existing marker and be refused. Writes are never retried; a timeout, malformed response, partial mutation or rejected write leaves the marker and stops the sequence. The returned inventory is always ineligible for account binding. The binder and campaign runner reject a dirty marker, changed plan/snapshot/receipt, stale inventory, or an old inventory schema. Fixture verification also rejects unplanned database rows and Listing state that differs from the approved plan, including when someone proposes a newly captured snapshot. Discard that database and perform a new verified fixture restore on a new disposable database before any normative campaign. The flag is off by default.

The token inventory schema is `perf736.actor-tokens.v1`, binds the fixture-plan digest, normalized snapshot digest, exact API-launch receipt and replica URLs, and contains `accounts.CLIENT|WORKER|ADMIN` entries with `profile_id` and `access_token`; each Admin supplies fixture-backed `review_targets` containing a `{kind: "reputation", worker_id}` read. The inventory must come from a clean disposable snapshot and all verified API replicas. Files are created exclusively with owner-only permissions. Never use production credentials or commit generated manifests.

## Disposable 147-Worker signer source

After the disposable Worker identities exist, `provision_signer_source.py` uses the existing `gpu_marketplace.key_provisioning register` CLI once per Worker. It receives only public key material; private seeds remain in process memory until all 147 registrations return the accepted `REGISTERED` or `ALREADY_REGISTERED` result. It validates the completed artifact with the merged Simulator parser and creates a new file with owner-only permissions. The output path must be absolute and outside this repository; Windows output is created with an owner-only ACL and POSIX output with mode `0600`. The existing PERF-736 Compose overlay mounts that file read-only; never commit or log it.

Run it only from a disposable provisioning environment, with the dedicated `gpm_provision_app` credentials supplied through `GPU_MARKETPLACE_PROVISIONING_DATABASE_URL` and `GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE`. The lock and statement timeouts are required command inputs; use explicit disposable-test values from the environment owner and do not infer production settings:

```text
uv run --project backend python benchmarks/perf736/provision_signer_source.py \
  --profile=TEST_PROFILE \
  --worker-manifest=<perf736-active-test-workers.json> \
  --output=<new-absolute-path-outside-repository/perf736-signer-source.json> \
  --lock-timeout-ms=<explicit-disposable-test-value> \
  --statement-timeout-ms=<explicit-disposable-test-value>
```

No source is emitted on refusal, invalid outcome or unknown COMMIT. The existing writer performs its exact-key read-back reconciliation and the emitter does not retry. Since each Worker registration is an independent committed operation, a failed run may leave some disposable registry rows without a published bundle; restore the disposable database fixture before retrying. Do not delete registry rows or reuse a key with different public facts. This tool does not establish G1 readiness or PERF-736 acceptance.

## Campaign and one run

Create a six-run plan from the exact source and Agent A's matching `BENCHMARK_CANDIDATE` manifest:

```powershell
node benchmarks/perf736/plan-campaign.mjs `
  --candidate=<runtime-candidate.json> `
  --fixture-epoch-utc=<same-fixed-UTC-ISO-timestamp> `
  --output=<new-campaign-plan.json>
```

For each planned run, provide an exact source-matched account file, candidate manifest, telemetry contract, host/config manifest, and disposable SUT URL. The required host-manifest fields are checked before k6 starts: distinct host and machine identities, OS/kernel/CPU model, load host 4 vCPU/8 GiB, SUT 8 vCPU/16 GiB + SSD/no competing workload, isolated-LAN identity/NTP/RTT evidence, API 2 units, Manager 1 process with 2-second poll, Simulator 1 process with cap 128, one PostgreSQL instance/version/settings digest, explicit API/Manager DB pools, per-service container limits, and digest-pinned API/Manager/Simulator/PostgreSQL images plus the exact k6 image. This structural check binds supplied measurements; it does not independently attest the remote hosts or prove benchmark acceptance. Run one repetition at a time:

```powershell
$env:PERF736_BASE_URL = "<disposable-SUT-base-url>"
$env:PERF736_FIXTURE_EPOCH_UTC = "<same-fixed-UTC-ISO-timestamp>"
$env:PERF736_HOST_MANIFEST = "<host-manifest.json>"
node benchmarks/perf736/run-k6.mjs `
  --dataset=SCA-1X --repetition=1 `
  --accounts=<private-accounts.json> `
  --fixture-attestation=<private-clean-api-launch-attestation.json> `
  --candidate=<runtime-candidate.json> `
  --telemetry-contract=<telemetry-contract.json> `
  --evidence-dir=<new-evidence-directory>
```

Use a new absolute evidence directory outside the source worktree. The runner refuses missing/mismatched revisions, fixture epoch/hash, plan/launch receipt, dirty mutation marker, candidate profile, host separation, or image pinning. It writes raw k6 JSON, per-run summary, and a secret-free `run-provenance.json` with source commit/tree, manifest digests, fixture plan/snapshot/launch receipt, pinned image, execution state, and runner exit code. k6 exit `99` records a completed measurement with a threshold failure; the campaign analyzer classifies that run and campaign as `FAIL`. Other nonzero exits and interrupted runs remain failed executions and cannot be counted as completed. Repeat exactly for the three repetitions at both dataset sizes; no smoke profile substitutes for ADR-007 acceptance.

## Telemetry and correctness evidence

The telemetry contract (`perf736.telemetry-contract.v1`) pins the source revision and supplies the exact Prometheus range query for load-host and SUT CPU/RSS, PostgreSQL pool wait/checked-out connections, Manager queue depth/oldest due age, and deadline progress. Query strings and credentials are supplied by the disposable integrated environment, not guessed by this tool. Collection requires one-second samples covering the requested plateau window and writes JSONL evidence. `PERF736_PROMETHEUS_BEARER` is read from the protected environment and never printed.

### Exploratory RESOURCE_CONSTRAINED_BENCHMARK observations

The separately labeled `RESOURCE_CONSTRAINED_BENCHMARK` collector is for the explicitly authorized shared-host experiment only. It does not feed `analyze-run.mjs` and always emits `normative_acceptance: NOT_EVALUATED`. It leaves the ADR-007 host-separation checks and normative runner unchanged. Run one explicit stage at a time, with telemetry saved outside the repository:

Create the separately versioned stage manifest from an exact source/tree, fixture snapshot and measured host observation; every duration and path is explicit:

```powershell
node benchmarks/perf736/build-resource-constrained-profile.mjs `
  --source-revision=<exact-source-SHA> `
  --source-tree=<exact-source-tree-SHA> `
  --dataset=SCA-1X `
  --fixture-sha256=<native-fixture-snapshot-SHA256> `
  --fixture-epoch-utc=<fixed-UTC-ISO-timestamp> `
  --ramp-seconds=<explicit-stage-ramp> `
  --hold-seconds=<explicit-stage-hold> `
  --host-observation=<measured-host-observation.json> `
  --output=<new-profile-outside-repository.json>
```

```powershell
uv run --project backend --locked python -m benchmarks.perf736.collect_resource_constrained_telemetry `
  --source-revision=<exact-source-SHA> `
  --source-tree=<exact-source-tree-SHA> `
  --fixture-sha256=<normalized-fixture-snapshot-SHA256> `
  --stage-label=<unique-safe-stage-label> `
  --stage-target-vus=50 `
  --database-url-env=PERF736_ORACLE_DATABASE_URL `
  --expected-database=<disposable-database-name> `
  --expected-role=<read-only-observer-role> `
  --docker-container=<explicit-api-container> `
  --docker-container=<explicit-manager-container> `
  --docker-container=<explicit-postgres-container> `
  --interval-seconds=<explicit-sample-interval> `
  --duration-seconds=<explicit-bounded-window> `
  --postgres-statement-timeout-ms=<explicit-value-from-1-through-10000> `
  --output=<new-private-file-outside-repository.json>
```

On Windows the collector reads physical RAM through `GlobalMemoryStatusEx`, CPU identity from the local processor registry entry, and CPU/pagefile utilization through Performance Counters. It reads Docker daemon CPU/memory limit and Docker container CPU/RSS/restart/OOM/cgroup-v2 counters, plus read-only PostgreSQL connection, transaction, Job/Outbox state and overdue-deadline observations. PostgreSQL sampling requires an explicit statement timeout bounded to 1–10,000 ms. Connection observations distinguish active lock waits, other active waits, and idle backends waiting on their client; the total wait count is retained as a separate aggregate. Four persistent bounded observer threads sample host, Docker, containers, and PostgreSQL concurrently. Per-observer and full collection wall durations are recorded; missed intervals are skipped instead of immediately retried, and a missed sampling grid marks evidence `PARTIAL`. The observer connection is included in visible DB connection counts. If cgroup swap or OOM counters are not exposed, they are marked unavailable rather than recorded as zero. Absolute Windows pagefile bytes are not inferred from commit limits; only the actual pagefile percentage counter is recorded. SQLAlchemy pool wait/checked-out counts, Manager admission queue/oldest-age, request-correlated server latency and per-role active VUs are unavailable without the integrated runtime exporter; the collector marks the evidence `PARTIAL` and does not synthesize those signals. A missing DB observer or Docker observation is an error, not a zero-valued sample. Use the exact source/fixture/candidate stage profile alongside this output; this local telemetry is not normative PERF-736 acceptance.

The real-auth token inventory tool logs into the existing API for every disposable fixture Client, active Worker and Admin. It issues bounded concurrent logins and checks `/auth/me` for each account, then probes the exact Listing/Job/Signed Result, Worker reputation, and Admin Dashboard read operations listed above with one token per role. Its current generated Admin target is the approved reputation branch; it does not claim a Dispute target. Supply the shared test password through a private environment variable, use an explicit bounded `--login-concurrency`, and write the generated private token file outside the repository. Tokens expire under the approved 900-second user-token contract, so generate a fresh inventory immediately before each controlled stage or measurement run.

Score one completed run with `node benchmarks/perf736/analyze-run.mjs --k6-raw=<k6-raw.json> --telemetry=<telemetry.jsonl> --plateau-start-ms=<epoch-ms> --plateau-end-ms=<epoch-ms> --output=<new-report.json>`. Client response timings are diagnostic only. PERF-736 acceptance is `BLOCKED` unless the window is exactly 600 seconds and request-linked SUT server timing plus all 600 per-second role-cohort records are supplied and match the k6 response IDs. The k6 workload emits a deterministic non-secret request ID in both the HTTP header and raw response metric. Server-side timing and per-second role-cohort records still require a verified collector; a client-only report cannot claim PASS. Out-of-window samples and inconsistent request counts are rejected. A valid, fully evidenced run that misses the accepted read/submit p95 or 5xx target is `FAIL`; invalid profile evidence (including missing samples, unexpected 4xx, transport failures, dropped actions or generator headroom failure) remains `BLOCKED`. B9 integration is still an independent blocker to campaign acceptance. Preserve each run separately; campaign comparisons do not average runs into a pass.

Write each run report beside its raw evidence as `run-analysis.json`. After the plateau, capture the native read-only PostgreSQL correctness report for that exact run and save it as `oracle-report.json` in the same directory. The campaign analyzer requires a passing oracle whose source revision and fixture hash match the run provenance; a synthetic oracle is rejected. After all six restored runs, compare them without averaging:

```powershell
node benchmarks/perf736/analyze-campaign.mjs `
  --plan=<campaign-plan.json> `
  --run-dir=<evidence-root>/SCA-1X-run-1 `
  --run-dir=<evidence-root>/SCA-1X-run-2 `
  --run-dir=<evidence-root>/SCA-1X-run-3 `
  --run-dir=<evidence-root>/SCA-5X-run-1 `
  --run-dir=<evidence-root>/SCA-5X-run-2 `
  --run-dir=<evidence-root>/SCA-5X-run-3 `
  --output=<new-campaign-report.json>
```

The campaign analyzer requires exactly those six completed run identities, passing native oracle evidence, common source/tree/candidate/host/config/image/telemetry provenance, and one identical restored snapshot per dataset. It emits all six run decisions plus the three repetition-paired SCA ratios. It applies only ADR-007's accepted `<=1.50` read/submit ratios and `>=0.85` throughput ratio. Missing or blocked run evidence stays `UNMEASURED`/`BLOCKED`; a failing run cannot be hidden by another run. The analyzer does not create fixture data, attest host identity, or override any blocker in `run-analysis.json`.

Run the existing native PostgreSQL snapshot helper as a read-only observer, with a disposable read-only observer URL supplied out-of-band:

```powershell
$env:PERF736_ORACLE_DATABASE_URL = "<disposable-read-only-postgres-url>"
uv run --project backend --locked --group dev python tests/perf736_oracle.py `
  --source-revision=<exact-SUT-source-SHA> `
  --expected-alembic-revision=<explicit-approved-revision> `
  --fixture-sha256=<normalized-fixture-SHA256> `
  --output=<new-oracle-report.json>
```

It uses `phase2a_acceptance_support.capture_committed_snapshot` (a fresh repeatable-read, read-only transaction), requires exactly one matching Alembic revision, and counts capacity/accounting mismatch, duplicate allocations, release/status mismatch, reputation settlement/aggregate mismatch, and inconsistent terminal graphs. Any nonzero counter is a correctness failure. It does not repair state or infer a successful outcome.

## Existing acceptance suites

Print a plan for the existing component suites, TV1-T01..T16, Gate A/B, D-19, retention purge, native PostgreSQL and fault/shutdown/recovery groups:

```powershell
node benchmarks/perf736/acceptance-runner.mjs
node benchmarks/perf736/acceptance-runner.mjs TV1-T04,TV1-T09,TV1-T10,TV1-T14
node benchmarks/perf736/acceptance-runner.mjs RETENTION-PURGE
```

Run selected existing tests only when their dependencies are ready:

```powershell
node benchmarks/perf736/acceptance-runner.mjs TV1-T04,TV1-T09 --run
```

Missing suite files, unapproved Gate A/B selection, or absent exact integrated candidate fail closed. `READY_COMPONENT` describes existing tests that can be invoked; each report also says `phase2_acceptance: BLOCKED` until integrated scenarios and owner evidence exist. `--run` emits JUnit counts and exits nonzero on failures, errors, skipped/xfail tests, or an empty report; a zero exit means only that the selected component tests completed cleanly. TV1-T16 maps to a Phase 1 E2E test, D-19 to an Outbox report suite, `RETENTION-PURGE` to the native purge migration/provider/hold-order suites, and Gate B to role/revision checks; none establishes integrated Phase 2 acceptance. Full runtime execution remains B9 and is deferred until TV1 declares the exact integrated candidate ready.

## Local verification boundary

The tooling tests use Node's built-in test runner:

```powershell
node --test benchmarks/perf736/tests/tooling.test.mjs
```

The backend bridge `backend/tests/test_perf736_tooling.py` includes those checks in normal pytest/CI. Native PostgreSQL oracle execution, actual fixture materialization/authentication, runtime telemetry, smoke load, full E2E, and all six 736-VU runs require an integrated disposable environment and are not implied by local tooling tests.

For disposable runs only, `collect-cohort.mjs` accepts `--contract=<json> --output=<new.json> --plateau-start-ms=<epoch ms> --plateau-end-ms=<epoch ms>` and `PERF736_PROMETHEUS_URL`. The window must have a whole-second duration; collectors record the one-second UTC-grid samples that fall within its exact bounds, so the plateau need not begin on a whole UTC second. The `perf736.cohort-contract.v1` JSON must pin `source_revision` and supply explicit `queries` for `CLIENT`, `WORKER`, and `ADMIN`. Each query must observe actual active VUs for its role; the collector does not establish that query semantics are correct and does not synthesize target counts. It refuses missing, duplicate, non-integer or out-of-window observations and will not overwrite output. Supply the resulting file as `--cohort-evidence` to `analyze-run.mjs`, along with `--source-revision=<full-candidate-SHA>` and `--server-evidence` when a verified server collector is available. Local collector tests use a simulated Prometheus endpoint and are not campaign evidence.

The k6 workload uses one ramping scenario and a deterministic weighted-round-robin mapping from global VU IDs to role/account slots. Every ID from 1 through 736 maps to one unique test account; each prefix follows the approved 552/147/37 split within integer rounding, and the 736-VU plateau has the exact approved counts. Requests keep their role tags and correlation IDs. This fixes the account collisions found in a multi-scenario k6 identity probe without replacing independent per-second cohort telemetry.

The optional disposable timing runner is `python benchmarks/perf736/capture_server.py --host=<explicit-host> --port=<explicit-port> --capacity=<bounded-record-count> --start-ms=<epoch-ms> --end-ms=<epoch-ms> --output=<new-file> --source-revision=<full-SHA> --api-unit=<unique-unit-id>`. It wraps the real API application and writes evidence only after a clean server exit; overflow makes export fail. It is not the production entrypoint. Run each of the two API execution units separately with the same explicit window and different output files, then use `node benchmarks/perf736/merge-server.mjs --input=<api-1.json> --input=<api-2.json> --output=<new-merged.json>`; duplicate identities and inconsistent windows are rejected. Bind and protect evidence storage appropriate to the disposable environment. Actual multi-process collection, capture provisioning, and campaign acceptance remain unverified until tested on the integrated candidate; these commands do not establish source/image provenance or provision the approved hardware and fixtures.

Source revision and API unit fields are declared by the operator; an actual acceptance campaign must independently verify them against the deployed image, process identities and candidate manifest. Matching labels alone are not runtime provenance.
