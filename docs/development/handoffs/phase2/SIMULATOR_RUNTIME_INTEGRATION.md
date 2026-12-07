# Simulator Runtime Integration Handoff

**Scope:** PR #185 disposable runtime integration. This handoff does not enable production
runtime configuration or claim B9 until exact-head Linux Compose E2E evidence is available.

**Initial integrated candidate:** HEAD `27bf574afdf0caff1d3004e33851b50cbe895492`, tree
`399d7190fd294fb6348806ff38bfc2ce197d922d`. The current candidate SHA/tree and final CI evidence
are maintained in the PR description. The initial candidate was stacked on Agent C #111 branch
`feat/p2a-12b-manager-composition-root` at `b74dfa2c03d11efd46d6b4907ead4b20e0c602ea`
(tree `2750ef442a79116991f42534dc8e5f6b0589dadd`), which contains latest fetched main
`988f9a887b24852c5da92b242dec56a6c3e7ec03`. PR #185 remains Draft/HOLD.

**Local evidence on Python 3.12.15 / repository locked environment:** 156 Backend callback and
ingress tests passed; 9 new Simulator runtime-profile tests passed. The broader existing runtime
composition group had 94 passed and one pre-existing loopback callback timing failure: its
`wait_for_attempt` barrier can return before the asynchronous HTTP handler receives the callback.
That individual test passed when rerun alone. The accepted checkpoint's 588-test Linux evidence
was not rerun. This Windows-only race remains visible for the fresh Linux CI result to resolve.
Local Docker Compose is unavailable, so the real PostgreSQL business E2E remains NOT_RUN locally.

The first Compose attempt at `27bf574` failed before business requests. Root cause was the harness
parsing `docker compose ps --format json` as one JSON document, although Compose emits JSON Lines
(one service object per line). The harness now parses the documented JSON Lines format, with four
focused regression cases. A fresh exact-head Linux Compose run is required; the failed run is not
acceptance evidence.

## Current checkpoint and ownership

- The previously accepted Simulator checkpoint is `6486d4072e0a74534047f46b35c6427b05fef674`;
  TV1 recorded its Linux Simulator suite as 588 PASS. This work does not rerun or replace that
  evidence.
- Manager composition remains owned by Agent C. This integration consumes its Manager dispatch
  endpoint, one canonical resource-admission owner, Manager TEST_PROFILE and `compose.manager-test.yaml`.
- Callback persistence remains provided by the existing `PostgresResultIngress` and shared UoW.
  The new API owner only supervises the existing report-aware provider; it does not own SQL,
  settlement, or signature verification.
- All new runtime composition is opt-in and disposable. Production parameters, production key
  sources and runtime activation are outside this change.

## Backend callback contract

Normal API startup leaves `/internal/v1/results/callback` unmounted. The disposable entrypoint
requires both `GPU_MARKETPLACE_API_CALLBACK_PROFILE` and the exact authorization flag
`GPU_MARKETPLACE_API_DISPOSABLE_TEST_PROFILE=1`; a partial or other profile refuses startup.
The explicit JSON profile is `manifests/api-callback.test-profile.json` and is validated for an
exact `TEST_PROFILE` shape, unique known fields, integer/range constraints and finite positive
shutdown timeout. No values are inferred when a field is missing.

The composition passes the API's actual session factory to `PostgresResultIngress`, wrapped by
`CallbackCleanupOwner`, and mounts the existing authenticated, bounded callback router with the
configured Simulator callback token. The router retains its existing contract: authenticate,
bound and parse the original signed envelope, then call the ingress port; it does not verify
signatures or mutate business state. The provider writes the durable Inbox receipt and performs
read-only COMMIT reconciliation. The owner binds the write and any reconciliation cleanup reports
to one operation, returns success only after required reports are delivered and safe, and stops
admission/readiness when ownership is unresolved. Shutdown closes callback admission and drains
the owner before API engine cleanup; an unresolved drain raises during shutdown.

## Simulator signer and entrypoint

The normal Simulator entrypoint keeps its existing development behavior. Runtime assembly is
enabled only when both `SIMULATOR_RUNTIME_PROFILE` and
`SIMULATOR_DISPOSABLE_TEST_PROFILE=1` are present. The explicit profile is
`manifests/simulator-runtime.test-profile.json`. It names the exact callback route and requires
bounded execution/callback settings. The dispatch token and callback token are distinct.

The E2E harness creates a temporary Worker and a random Ed25519 key, then invokes the real
`gpu_marketplace.key_provisioning register` CLI through the least-privilege disposable
`gpm_provision_app` login. It publishes a read-only signer bundle to the Simulator mount only
after the CLI confirms `REGISTERED` or `ALREADY_REGISTERED`. The Simulator loader verifies the
registered identity and that the private seed derives the registered public key before it builds
the existing runtime composition with `CommittedKeyBundleProvider`. No test or fake signer is
used as the E2E runtime provider; generated key material and credentials stay in the isolated
temporary project.

## Exact-tree E2E and evidence

`.github/workflows/ci-cd.yml` runs `tools/simulator_runtime_smoke.py` after the ordinary Compose
smoke on the tested Linux PR merge tree. The new harness uses a unique Compose project and fresh
PostgreSQL volume, runs role bootstrap and Alembic migrations, registers a real key, then drives
public Worker Listing and Client Job APIs. It waits for Manager dispatch, Simulator execution and
signed callback ingestion, then requires durable Finalization evidence: Job `COMPLETED`, settlement
`CLOSED/COMMITTED`, Outbox `ACKED`, Inbox `ACCEPTED`, a persisted Signed Result, and Allocation
`RELEASED`. It also requires safe operation-bound cleanup logs and probes that Simulator cannot
reach PostgreSQL. A nonzero result fails Compose CI. The artifact is
`simulator-runtime-e2e.log` under the Compose diagnostics artifact.

The native owner connection in this smoke is read-only with respect to the flow's business
progress: it seeds isolated identity fixtures, runs approved test database setup and observes
final rows. The application flow still uses the real API, Manager, Simulator, shared PostgreSQL
providers, and production-route behavior under disposable configuration. No callback HTTP is
issued by discovery or by a test harness shortcut.

**B9 status:** `NOT_YET_VERIFIED` until the new Compose job passes on the final PR head and its
tested merge/tree are recorded. The accepted 588 Simulator tests remain separate from business
E2E evidence. Even a passing E2E does not authorize production activation or close Gate A/B.
