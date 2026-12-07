# Simulator Runtime Integration Handoff

**Scope:** PR #185 disposable runtime integration. This handoff does not enable production
runtime configuration, authorize recovery/lift, or authorize durable GA-6 rejection.

## Accepted B9 checkpoint

TV1 accepted B9 on Simulator PR source HEAD
`19dd4aefe95ce54b4972a94eaceba9b646c52116`, tree
`c9bba3fdc0dfb04c7f6045dd30b2401e4d8b7be5`, stacked on Agent C #111 HEAD
`b74dfa2c03d11efd46d6b4907ead4b20e0c602ea` (tree
`2750ef442a79116991f42534dc8e5f6b0589dadd`). Linux Compose run
[47865772231](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/47865772231)
passed all 8 applicable jobs; Backend/PostgreSQL reported 6486 passed, 2 skipped, and 63
xfail. The disposable Manager → Simulator → callback → Finalization flow reached the required
durable business state. Three-round concurrency run
[47865771756](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/47865771756)
also passed. This checkpoint remains accepted for that exact revision.

The R185-01..06 remediation changes callback cleanup ownership and runtime shutdown. The accepted
checkpoint is preserved as prior evidence. The exact #185 source `38281a4184fa48ee974c3c76fbccb3c3ed17020d`
was freshly verified against #111 `00a7ded125b182fde7c4ad065f54ab66e90f0e46`: Compose run
[47887275307](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/47887275307)
passed all 8 applicable technical jobs, including the disposable business E2E; concurrency run
[47887275289](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/47887275289)
passed 1,110 tests across three rounds with zero skips, failures, or errors. Those runs tested merge
`fa2b10bbf5d5b9aa315817eeb470dfcf4650f6e3`, tree
`9dfce7156f1cc92bf32f2dd6ecb13b3715de13d7`.

After those runs, Agent C synchronized #111 with the latest main using an ordinary merge. The
current #111 base is `0f181f45fec6a6f15a9fa9cc0a191a0bb45f3957`, tree
`dcaece8306fd0597714bb941016c629123346d2c`; latest main is
`b7a6fe4abe4f97271a2f36fb0dcfff182d1d0556`. PR #185 has now ordinary-merged that exact #111 head.
Fresh exact-head Compose/business E2E and concurrency verification are required for this refreshed
stack. PR #185 remains Draft/HOLD. The final source SHA/tree, tested merge/tree, and fresh CI run
links are maintained in the PR description.

## Current integration candidate

Latest main is `b7a6fe4abe4f97271a2f36fb0dcfff182d1d0556`. Agent C's refreshed #111 base is
`0f181f45fec6a6f15a9fa9cc0a191a0bb45f3957`, tree
`dcaece8306fd0597714bb941016c629123346d2c`; this base contains latest main as an ancestor. PR #185
has ordinary-merged that exact base. The exact final PR source HEAD/tree and tested merge/tree are
recorded in the PR description after fresh verification. The target landing branch is #111, not
main. Manager composition and benchmark tooling remain Agent C-owned.

Local targeted evidence on Python 3.12.15 with the repository's locked environment:

- Backend callback cleanup owner, disposable profile/mount, and callback route: **125 passed**.
- Complete Simulator test suite: **600 passed** after the final shutdown-contract test correction.
- Local Docker Compose is unavailable; refreshed native PostgreSQL business E2E is **NOT_RUN**
  locally and must be covered by fresh Linux CI.
- The accepted 588-test Linux Simulator checkpoint was not rerun.

The first Compose attempt at `27bf574` failed before business requests because the harness parsed
`docker compose ps --format json` as one JSON document although Compose emits JSON Lines. The
harness was corrected to parse one service object per line and has four focused regressions. A
separate historical `RuntimeError` failure remains **ROOT_CAUSE_UNCONFIRMED**; no fix is claimed
without reproduction and a proven cause. One initial broad local run also observed the existing
`test_d19_replay_capacity_fails_closed_without_new_producer` return 503 on its first dispatch.
That same test passed on isolated rerun and in 10 consecutive isolated repetitions; the one-off
failure's root cause is **UNCONFIRMED** and is not claimed fixed or waived.

The first refreshed PR CI run, `47885855850`, exposed one outdated shutdown assertion:
`test_fastapi_lifespan_closes_injected_cache_on_shutdown` expected normal shutdown while its fake
producer still held an unresolved registration. The fail-closed runtime correctly raised
`RuntimeError: producer executor did not drain`. The regression now requires that error and checks
that subsequent admission returns 503. RED was the exact-head CI failure (599 passed, 1 failed);
GREEN is the corrected test plus the full local Simulator suite (600 passed). Run
`47885855850` is retained as failed evidence and is not an acceptance run; fresh exact-head CI is
required.

## Ownership and profile boundaries

- Manager composition and integrated resource-budget acceptance remain owned by Agent C. This
  integration consumes Manager's dispatch endpoint, canonical resource-admission owner, Manager
  TEST_PROFILE and `compose.manager-test.yaml`.
- Callback persistence remains the existing `PostgresResultIngress` and shared UoW. The API owner
  supervises operation-bound cleanup reports; it does not own SQL, settlement, or signature
  verification.
- The normal API startup leaves `/internal/v1/results/callback` unmounted. Disposable mounting
  requires both `GPU_MARKETPLACE_API_CALLBACK_PROFILE` and
  `GPU_MARKETPLACE_API_DISPOSABLE_TEST_PROFILE=1`; partial or unknown configuration refuses
  startup. `manifests/api-callback.test-profile.json` is an explicit bounded `TEST_PROFILE`.
- The normal Simulator entrypoint retains its development behavior. Runtime assembly requires both
  `SIMULATOR_RUNTIME_PROFILE` and `SIMULATOR_DISPOSABLE_TEST_PROFILE=1`;
  `manifests/simulator-runtime.test-profile.json` names the callback route and explicit execution
  and callback bounds. Manager dispatch and callback tokens are distinct.
- Test-profile flags do not authorize production use. Profile validation does not prove physical
  pool/object isolation; those are composition invariants. Production parameters remain
  **PENDING_PARAMS**.

## Callback ownership and shutdown contract

The mounted callback router authenticates, bounds and parses the original signed envelope, then
calls the ingress port. It does not verify signatures or mutate business state. The provider writes
the durable Inbox receipt and performs read-only COMMIT reconciliation. `CallbackCleanupOwner`
binds the write and any reconciliation cleanup reports to one operation, returns success only when
required reports are delivered and safe, and closes admission/readiness when ownership is
unresolved.

R185-01..03 require report delivery to be synchronous on the operation's owner thread. Reports
arriving after terminal delivery are retained against the original operation and outcome, mark the
owner unavailable, and do not authorize retry. Retained late evidence is bounded to one report per
write/reconciliation phase per operation. API shutdown closes callback admission and drains the
owner before engine cleanup; an unresolved or timed-out drain raises and remains fail-closed.

The Simulator runtime lifecycle reports whether shutdown drained. Producer, signer-proof, and
callback owners retain their real capacity until underlying work and terminal cleanup have ended.
A signer-proof drain timeout leaves the runtime lifecycle and signer provider open; unresolved
producer/lifecycle drain does not log a successful stop. R185 regression tests cover cancellation,
capacity retention, late cleanup evidence, duplicate/missing reports, lifecycle timeout, and
fail-closed shutdown.

## R185 targeted review status

- **R185-01:** Deterministic capacity/cancellation tests retain the actual worker owner until the
  work finishes. Callback cleanup remains bound to operation identity. Focused local regressions
  pass; fresh exact-head concurrency acceptance is still required.
- **R185-02:** Synchronous owner-thread delivery is enforced. Missing, foreign-thread, late, and
  duplicate cleanup reports retain the exact typed reports/outcome under the original operation;
  the owner closes and does not authorize blind resubmission. Focused callback-owner tests pass.
- **R185-03:** Producer, signer-proof, callback, and lifecycle shutdown tests require resolved
  drains. Signer-proof timeout leaves its runtime lifecycle open; unresolved lifecycle shutdown
  raises instead of logging a successful stop. Focused Simulator tests pass.
- **R185-04:** Explicit TEST_PROFILE manifests and negative startup/profile tests pass. The profile
  authorization flag cannot select production mode.
- **R185-05:** Resource limits are explicit and bounded in TEST_PROFILE; production parameters stay
  PENDING_PARAMS. Runtime object/pool isolation and integrated budget acceptance remain Agent C's
  composition responsibility.
- **R185-06:** This handoff preserves the exact accepted B9 evidence above and the unconfirmed
  historical failure status. The older generic `RuntimeError` remains
  **ROOT_CAUSE_UNCONFIRMED**; no fix is claimed. Final refreshed-stack evidence is recorded in the
  PR description and below.

## E2E path and final acceptance

`.github/workflows/ci-cd.yml` runs `tools/simulator_runtime_smoke.py` after the ordinary Compose
smoke on the tested Linux PR merge tree. The harness creates a unique Compose project and fresh
PostgreSQL volume, runs role bootstrap and Alembic migrations, registers a real disposable Ed25519
key through the least-privilege `gpm_provision_app` login, and drives public Worker Listing and
Client Job APIs. It then requires Job `COMPLETED`, settlement `CLOSED/COMMITTED`, Outbox `ACKED`,
Inbox `ACCEPTED`, a persisted Signed Result, and Allocation `RELEASED`. It also checks safe
operation-bound cleanup evidence and that Simulator cannot reach PostgreSQL. It uses the real API,
Manager, Simulator, shared PostgreSQL providers, and production-route behavior under disposable
configuration; no fake production signer or callback shortcut is used.

The native owner connection is read-only with respect to business progress: it seeds isolated
identity fixtures, performs approved test database setup, and observes final rows. Discovery and
reconciliation do not issue callback HTTP.

**R185 final status for source `bdee42f9f794f6ca9c9ab26e0eb76b33640134d8`** (tree
`027118d53e2f8649a82dee7ab7ce8d8b855ec84b`), stacked on #111
`0f181f45fec6a6f15a9fa9cc0a191a0bb45f3957` (tree
`dcaece8306fd0597714bb941016c629123346d2c`) and latest main
`b7a6fe4abe4f97271a2f36fb0dcfff182d1d0556`: **READY_FOR_TV1_STACKED_LANDING** for the
disposable technical scope, pending TV1's landing sequence and authorization. Exact tested merge:
`238f735010479e23e69c3871a357b3e95e2511d3`, tree
`027118d53e2f8649a82dee7ab7ce8d8b855ec84b`.

- Compose/Linux run [47896665807](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/47896665807): all 8 applicable technical jobs succeeded. Backend/PostgreSQL collected 6,654 tests: 6,589 passed, 2 skipped, 63 xfailed; the existing skips and expected xfails are not counted as passes. Three publish/deploy jobs were skipped by PR-event conditions. The provisioned-signer Manager → Simulator → callback → Finalization E2E reached COMPLETED/CLOSED/COMMITTED, Outbox ACKED, Inbox ACCEPTED, Allocation RELEASED, and operation-bound cleanup evidence.
- Three-round concurrency run [47896665858](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/47896665858): 370 passed in each round, 1,110 total, zero skipped/failures/errors.
- Local locked Python 3.12.15 focused suites: callback cleanup-owner/profile/mount/route **125 passed**; targeted Simulator composition/profile/signer/cache tests **149 passed**. Earlier full Simulator suite: **600 passed** on `38281a4184fa48ee974c3c76fbccb3c3ed17020d`; runtime code was unchanged in the refreshed stack. `git diff --check` passed.
- The accepted B9 checkpoint above remains preserved for its exact source and tree. The older generic RuntimeError remains **ROOT_CAUSE_UNCONFIRMED** and is not represented as fixed.

This is disposable technical readiness only. It does not authorize production activation, signer
deployment, recovery/lift, durable GA-6 rejection, production parameter selection, or Gate A/B
closure. PR #185 remains Draft/HOLD and lands into #111, not main.
