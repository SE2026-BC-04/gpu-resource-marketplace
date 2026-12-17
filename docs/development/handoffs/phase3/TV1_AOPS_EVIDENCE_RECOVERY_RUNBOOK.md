# A-OPS CI Evidence, Recovery, and Artifact Restore Runbook

**Scope:** controlled CI evidence handling and non-production artifact verification for A-OPS (A07A/A07B). This runbook describes the existing GitHub Actions and repository tools only. It does not authorize publication, deployment, runtime activation, or an actual production rollback.

## 1. Before a run

1. Select an immutable 40-character commit SHA. For a pull request, record the tested merge SHA, its first-parent base SHA, second-parent source SHA, and tested tree from the `source-context` artifact. A branch name or PR head alone is not sufficient provenance.
2. For an exact-SHA manual Full CI run, use the enabled `Compose CI/CD` workflow's `workflow_dispatch` input `commit_sha`. The workflow checks out that SHA. Record the run URL and attempt number.
3. Treat the `Required technical quality gate` as a required result. Distinguish applicable technical jobs from fast-only and policy-gated release jobs; a skipped publish/deploy job is not a successful release.

The workflow writes source and tested-commit provenance to `source-context.json`. For pull requests it verifies that the tested merge commit has two parents and that its second parent equals the fetched PR head.

## 2. Handle a failed CI job

1. Record the exact run URL, attempt, tested SHA/tree, failed job and step, and any artifact IDs before retrying.
2. Inspect the failure's authoritative test or verification output. Keep passing jobs from the same tested tree. Retry a failed job only when the failure is isolated and the job can run independently of required downstream evidence. The image-archive-roundtrip job consumes compose-image-transport-<run_id>-<run_attempt>, produced by compose-integration. If compose-integration fails or is cancelled, image-archive-roundtrip is skipped; a failed-job-only retry does not establish the restore gate, so start a fresh Full CI run for the exact candidate. If image-archive-roundtrip fails after compose-integration succeeds, rerun the producer and dependent restore together so the matching attempt artifact is uploaded, or start a fresh Full CI run for the exact candidate; do not retry the restore job alone on the new attempt. If source changes, start a new run on the new exact SHA.
3. Do not suppress tests, widen timeouts, edit evidence, or reuse a failed/partial artifact as a release input.
4. For Manager recovery failures, retain the per-run R11 artifact named `r11-process-recovery-<run_id>-<attempt>` before any retry. It contains the manifest, per-case JSON, and JUnit report; the workflow retains it for 14 days.

The current workflow runs R11 with:

```sh
uv run --project backend --locked --group dev pytest tools/r11_process_recovery.py \
  -q --junitxml "$RUNNER_TEMP/r11-evidence/r11-results.junit.xml"
```

For an extracted complete R11 bundle, the offline checker can verify it against a local full Git checkout:

```sh
uv run --project backend --locked python tools/check_r11_bundle.py <evidence-directory> \
  --source <40-character-source-sha> --checkout <40-character-tested-checkout-sha>
```

For a pull-request trial merge, `--source` is the merge commit's second parent and `--checkout` is the tested merge commit. For a push or exact-SHA manual run, they are the same commit. The checker verifies the Git trees, manifest/case provenance, cleanup disposition, exact case inventory, and JUnit inventory. An expanded inventory only validates inventory/JUnit for F06/F07/F08/R04; the F07 budget remains pending. Checker success is not runtime acceptance or G-RC acceptance.

## 3. Verify a tested-image archive

The `Download, restore, and verify tested Compose images` job performs the round trip from the exact run's `compose-image-transport` artifact. It checks the archive checksum, event/source/base/tested SHA and tree, run ID/attempt, the exact three service references (Frontend, Backend, Simulator), image IDs, and source revision labels after `docker image load`.

- If the checksum, provenance, image set, image ID, or revision label mismatches, stop. Do not promote that archive or use it as evidence for another revision.
- Keep the run URL, attempt, artifact ID, archive checksum, source-context artifact, and restore-job result together.
- The separate `tools/rc_inventory.py` utility inventories a staged **nonsecret** A07D bundle and binds it to source/tree. Its disposition is `INVENTORY_ONLY`; integrity does not prove bundle completeness, G-RC1..8, or release approval. Store the inventory outside the staged bundle and retain its SHA-256 separately.

## 4. Publication and deployment stop conditions

The workflow only considers image publication for a push to `main`, the canonical repository, the explicit publish variable, and successful quality, Compose, and archive-roundtrip jobs. Deployment has additional explicit gates for deployment enablement and a trusted, isolated runner identity/policy. Pull-request and manual exact-SHA runs do not meet the publish/deploy event conditions.

Do not change repository variables, create release credentials, or dispatch a deployment as part of this runbook. A skipped publication/deployment job must remain recorded as skipped.

## 5. Recovery and rollback boundary

- **CI recovery:** fix the demonstrated cause, preserve assertions, and run CI again on the new exact revision. Keep evidence from each attempt separate.
- **Artifact restore:** use the workflow's same-run round-trip verifier. A restored local image is not a published or deployable release.
- **Production rollback:** **NOT_RUN / procedure not established by the current workflow evidence.** No approved production rollback target, operator command, or rollback rehearsal is evidenced here. Stop before activation and obtain the required owner-approved release/rollback procedure; do not infer a rollback from a CI image restore.

## 6. Evidence and acceptance boundary

The current pipeline provides source/tree provenance, exact image-archive verification, R11 process-recovery evidence, CI dependency/workflow checks, and an offline RC inventory utility. It does not provide integrated chain-relay/indexer/storage health telemetry, request-linked one-second observations, production rollback evidence, or normative PERF736 results. Keep A-OPS PARTIAL and A-RC NOT_RUN until those obligations and their dependencies have evidence. All normative PERF736 campaigns remain NOT_RUN until the approved ADR-007 host/SUT, restored fixtures, actual workload routes, and telemetry contract are available.

**References:** `.github/workflows/ci-cd.yml`, `tools/r11_process_recovery.py`, `tools/check_r11_bundle.py`, `tools/rc_inventory.py`, `tests/test_r11_bundle.py`, `tests/test_rc_inventory.py`; acceptance IDs A07A/A07B and groups R11, R12, R13, B05, S02, R14.
