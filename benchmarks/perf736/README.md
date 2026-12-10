# PERF-736-V1 verification tools

This directory contains a deterministic k6 workload, fixture-plan and authenticated-account manifest generators, telemetry collector/validator, a native PostgreSQL read-only correctness oracle, and a runner for the repository's existing Phase 2 acceptance tests. It does not alter services, database migrations, runtime composition, or acceptance thresholds.

## Approved campaign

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

```powershell
node benchmarks/perf736/bind-accounts.mjs `
  --plan=<fixture-plan.json> `
  --actors=<private-native-actor-token-inventory.json> `
  --fixture-sha256=<normalized-database-snapshot-SHA256> `
  --output=<new-private-accounts.json>
```

The token inventory schema is `perf736.actor-tokens.v1`, contains `source_revision` and `accounts.CLIENT|WORKER|ADMIN` entries with `profile_id` and `access_token`; each Admin also supplies `review_targets` for existing seeded `{kind: "dispute", job_id}` and/or `{kind: "reputation", worker_id}` reads. The inventory must come from disposable test identities and existing fixture graph. Files are created exclusively with owner-only permissions. Never use production credentials or commit generated manifests.

## Campaign and one run

Create a six-run plan from the exact source and Agent A's matching `BENCHMARK_CANDIDATE` manifest:

```powershell
node benchmarks/perf736/plan-campaign.mjs `
  --candidate=<runtime-candidate.json> `
  --fixture-epoch-utc=<same-fixed-UTC-ISO-timestamp> `
  --output=<new-campaign-plan.json>
```

For each planned run, provide an exact source-matched account file, candidate manifest, telemetry contract, host/config manifest, and disposable SUT URL. The host manifest must record separate ADR-007 load/SUT hosts, actual machine/process/resource configuration and images, and the pinned k6 image. Run one repetition at a time:

```powershell
$env:PERF736_BASE_URL = "<disposable-SUT-base-url>"
$env:PERF736_FIXTURE_EPOCH_UTC = "<same-fixed-UTC-ISO-timestamp>"
$env:PERF736_HOST_MANIFEST = "<host-manifest.json>"
node benchmarks/perf736/run-k6.mjs `
  --dataset=SCA-1X --repetition=1 `
  --accounts=<private-accounts.json> `
  --candidate=<runtime-candidate.json> `
  --telemetry-contract=<telemetry-contract.json> `
  --evidence-dir=<new-evidence-directory>
```

Use a new absolute evidence directory outside the source worktree. The runner refuses missing/mismatched revisions, fixture epoch/hash, candidate profile, host separation, or image pinning. It writes raw k6 JSON, per-run summary, and a secret-free `run-provenance.json` with source commit/tree, manifest digests, fixture snapshot, pinned image, execution state, and runner exit code. k6 exit `99` records a completed measurement with a threshold failure; the campaign analyzer classifies that run and campaign as `FAIL`. Other nonzero exits and interrupted runs remain failed executions and cannot be counted as completed. Repeat exactly for the three repetitions at both dataset sizes; no smoke profile substitutes for ADR-007 acceptance.

## Telemetry and correctness evidence

The telemetry contract (`perf736.telemetry-contract.v1`) pins the source revision and supplies the exact Prometheus range query for load-host and SUT CPU/RSS, PostgreSQL pool wait/checked-out connections, Manager queue depth/oldest due age, and deadline progress. Query strings and credentials are supplied by the disposable integrated environment, not guessed by this tool. Collection requires one-second samples covering the requested plateau window and writes JSONL evidence. `PERF736_PROMETHEUS_BEARER` is read from the protected environment and never printed.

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
