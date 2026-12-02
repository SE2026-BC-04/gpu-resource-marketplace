# TV1-P2A-13 Integration and Acceptance Matrix

**Task:** TV1-P2A-13 · **Branch:** test/p2a-13-integration-harness
**Base:** main at c6ea4aead6116ed530f66b3193876734b3fc4a4b (2026-12-02)
**Scope:** test support and evidence only. No production business code, shared conftest.py, CI workflow, or PR #98 changes.

This matrix separates existing isolated checks from the integrated acceptance oracle. Existing unit, schema, or fake-service checks are supporting coverage; they are not a PASS for TV1-T01..T16.

## Acceptance coverage

| Acceptance ID | Existing test/support | Missing coverage | Dependency | Status |
|---|---|---|---|---|
| TV1-T01 | test_manager_config.py; phase2d_acceptance_support.py | One Manager preflight against the exact Alembic revision, missing tables/grants, and real native login; prove fail-closed behavior and secret-safe readiness | Manager startup/preflight and Phase 2 schema/grants | NOT_RUN — supporting tests are not the integrated check |
| TV1-T02 | test_manager_supervisor.py; test_manager_lifecycle.py | Process-level fatal, hung-task and empty-scan cases with observed exit/health behavior | Manager runtime wiring | NOT_RUN — supporting tests are not the integrated check |
| TV1-T03 | test_manager_bounded_executor.py; test_manager_executor_lifecycle.py; scheduler/outbox runtime tests | Delay the real DB scheduler and Simulator HTTP path together; assert dispatch/finalize forward progress and bounded queues | Integrated Scheduler, Dispatch and Finalize ports | BLOCKED |
| TV1-T04 | test_manager_fifo_policy.py; test_phase2d_fifo_properties.py; phase2d_job_race_support.py | Real PostgreSQL FIFO-head lock, capacity conservation and next-scan resume with head=3/free=2/tail=1 | TV4 Allocation Persistence delivery and reconciliation; TV2 R2, shared UoW, ACL and DB architecture; TV1 Scheduler runtime wiring | BLOCKED |
| TV1-T05 | test_listing_submit_concurrency_postgres.py; phase2d_job_race_support.py | Pause/Cancel/Resize versus allocation in both commit orders; persisted Job, Allocation and Listing invariants | TV4 Allocation Persistence delivery/reconciliation; TV2 R2, shared UoW, ACL and DB architecture; TV1 Scheduler runtime wiring; resize implementation | BLOCKED |
| TV1-T06 | test_jobs_cancel_adapter_postgres.py; jobs_cancel_pg_support.py (Phase 1 fault-injection precedent) | Kill before/after TX-ALLOCATE commit and reconcile an unknown COMMIT without duplicate reservation | TV4 allocation reconciliation; TV2 R2, shared UoW, ACL and DB architecture; TV1 Scheduler runtime wiring | BLOCKED |
| TV1-T07 | test_manager_outbox.py; test_manager_outbox_executor.py; phase2d_outbox_retry_support.py | Two real dispatchers, lease takeover/stale ACK, lost HTTP 202 and stable Event/Attempt across retry | TV2 Outbox ports + TV5 Simulator HTTP contract | BLOCKED |
| TV1-T08 | test_manager_outbox*.py; phase2d_outbox_retry_support.py | PAUSED Listing same-attempt redispatch after lost receipt, without a new allocation/Attempt | D-19 repair contract and TV2/TV5 repair ports | BLOCKED — D-19 remains unapproved; no repair policy implemented here |
| TV1-T09 | test_phase2_migration_postgres.py; phase2_pg_support.py; test_signed_v1_wire.py | Concurrent raw callback duplicate/collision, committed received_at preservation, HTTP 202/409 and one Inbox row | TV2 Inbox ingress + TV3 receipt contract | BLOCKED |
| TV1-T10 | test_signed_v1_wire.py; test_manager_finalization.py | Cold Simulator restart producing distinct result IDs and multiple candidates; one accepted result/release/contribution | Accepted D-16 Option B design (PR #53 / API-INT-04); TV5 cold-restart/cache runtime behavior + TV2/TV3 finalization ports and runtime tests | BLOCKED — design decision accepted; runtime behavior and acceptance tests remain incomplete |
| TV1-T11 | test_manager_finalization.py; phase2_pg_support.py | Invalid first candidate in batch one, valid second in batch two, Manager restart after deadline; no false SYSTEM_FAULT | TV2/TV3/TV5 candidate scan and finalization ports; Gate A/B | BLOCKED |
| TV1-T12 | test_manager_finalization.py; test_phase2_migration_postgres.py | Deadline−1µs and equality with both callback/fallback commit orders, trusted DB time and one terminal effect | TV2 Inbox/fallback UoWs + TV3 ingress + TV5 finalization; Gate A/B | BLOCKED |
| TV1-T13 | test_signed_v1_wire.py; schema tests | Real signed SUCCESS/WORKER_FAULT/JOB_FAULT through verifier and finalizer; invalid signature/missing key; SYSTEM_FAULT leaves worker reputation unchanged | TV3 verifier + TV2/TV5 finalization and native-role DB | BLOCKED — no fake verified receipt is accepted as crypto evidence |
| TV1-T14 | test_api_*_mount.py; test_grants.py; test_signed_v1_wire.py | Direction-specific service-token HTTP cases, Simulator isolation from DB/oracle, terminal replay and protected-field-safe DTO/log checks | API/Simulator runtime routes + TV2/TV3/TV5 interfaces | BLOCKED |
| TV1-T15 | test_manager_lifecycle.py; test_manager_executor_lifecycle.py; test_phase1_runtime_http_postgres_e2e.py | Real SIGTERM during a synchronous UoW, SIGKILL/restart durable recovery, pool exhaustion and stalled HTTP | Manager process runtime + TV2 UoW/recovery | BLOCKED |
| TV1-T16 | test_phase1_runtime_http_postgres_e2e.py; compose.yaml | Full disposable PostgreSQL + five-service HTTP/Chromium flow through Listing → Submit → Allocation → signed receipt → Finalization → Job read; PR39 regression on this exact HEAD | Phase 2 service ports, native roles, isolated Compose project and browser runner | BLOCKED — Docker is unavailable in this environment |

**Status meaning:** NOT_RUN means this acceptance case has not been executed; partial supporting coverage exists. BLOCKED records an unavailable service, port, approved contract or runtime dependency. No row is PASS or FAIL. A skipped PostgreSQL test remains NOT_RUN for acceptance, never PASS.

## Ownership traceability

The ownership split follows merged PR #101 and TV1's comment 7342852302 on that PR. TV4 owns Allocation Persistence delivery, including allocation persistence and allocation reconciliation. TV2 owns R2, the shared Unit of Work, ACL and DB architecture. TV1 owns Scheduler runtime wiring and orchestration. The TV2 interface ACK, R2 and shared-UoW delivery remain pending; this ownership clarification does not mark those dependencies complete or change an accepted business contract.

For TV1-T10, D-16 Option B is an accepted design decision: a retained same-attempt cache may detect a changed payload and return `409 EXECUTION_CONFLICT`; after a cold restart or cache eviction, the volatile DB-less Simulator cannot establish the historical mismatch and does not promise that 409. This decision does not mean the restart/cache behavior is implemented or tested. TV1-T10 remains BLOCKED pending the TV5 runtime behavior, TV2/TV3 finalization ports and acceptance evidence.

## Reused infrastructure and new support

| Need | Reused or added support | Boundary |
|---|---|---|
| Disposable PostgreSQL | backend/tests/db_safety.py, conftest.py, test_database/migrated_database fixtures | Destructive schema reset only after opt-in, loopback, non-development port/database and cluster/database marker checks. Do not add credentials to files or logs. |
| PostgreSQL 16, exact revision, native roles, independent sessions | phase2d_acceptance_support.require_phase2d_acceptance_sessions | Checks PG16, one exact Alembic revision, native API/Manager logins, privilege closure, same cluster and distinct backend PIDs. Use operator session only for observation. |
| Deterministic synchronization | New phase2a_acceptance_support.DeterministicEventBarrier | Named one-shot event gate; every wait requires a caller-supplied timeout and timeout raises a failure signal. |
| Lock observation | New observe_blocking_activity; existing jobs_cancel_pg_support.py lock-wait pattern | Reads wait_event and pg_blocking_pids; never selects SQL text. Use a separate observer connection. |
| Snapshot helper unit coverage | Direct tests in test_phase2a_acceptance_support.py | Reject non-PostgreSQL, empty mappings, invalid labels and non-SELECT/WITH categories; preserve bound parameters; protect the outer result mapping and repr; verify transaction/connection cleanup after query failure. |
| Committed state before/after a UoW | New capture_committed_snapshot; existing Phase 2D snapshot assertions | Fresh PostgreSQL read-only repeatable-read observer; query only allowlisted IDs/states/counters. Native disposable-PostgreSQL tests cover committed visibility, one repeatable snapshot, uncommitted-write isolation, read-only data-modifying CTE rejection and failure cleanup. Call on both sides of a finished UoW; it does not infer an unknown COMMIT outcome. |
| Unknown COMMIT and boundary faults | Reuse the real PostgreSQL fault-injection pattern in jobs_cancel_pg_support.py / test_jobs_cancel_adapter_postgres.py | It is Phase 1 precedent only. Phase 2 allocation/finalization fault injection stays blocked until their actual UoW ports land; no fake production hook is added. |
| SIGTERM and redacted process output | New request_sigterm_and_wait / redact_log_output; existing browser E2E redaction pattern | Timed-out processes remain owned by their fixture for explicit cleanup; exception text does not include the command or captured output. Redact known secrets before assertions/log artifacts. |
| Five-service Compose E2E | Reuse compose.yaml (frontend, api, manager, simulator, postgres) and test_phase1_runtime_http_postgres_e2e.py | Compose's PostgreSQL volume persists. Future runs must use a new, unique Compose -p project ID and per-run credentials, verify project labels, and tear down only that project with its volumes. No Compose service was started here. |

The PostgreSQL fixture and native-role preflight are reused; no shared fixture file is edited. All database cases remain gated by the existing disposable-cluster markers. No test runs against a persistent development database.

## Workload preparation

Use the already approved PERF-736-V1 from docs/architecture/decisions/ADR-007-load-test-configuration.md without changing its profile:

- 736 active VUs: 552 Client, 147 Worker, 37 Admin.
- 120-second ramp, 600-second plateau, one outstanding HTTP action per VU, and 5.0-second think time after each completed action.
- Fixed seed 20261017; three independent runs from restored fixtures.
- Use the approved per-role action mix and PERF-SEED-V1 / SCA-1X / SCA-5X dataset. The accepted runner is k6; pin its version and image digest when execution is prepared.

This is preparation only. No benchmark was run, no SUT/load-host image was pinned here, and no new SLA, throughput target, pool size, or acceptance threshold was selected. Performance status is NOT_RUN.

## Execution and evidence record

- Base: c6ea4aead6116ed530f66b3193876734b3fc4a4b (GitHub main, confirmed through connected GitHub API; local origin/main matched).
- New branch: test/p2a-13-integration-harness, created in an isolated managed worktree.
- Open PR inventory checked through GitHub API: #65, #72, and #102–105 were open Phase 2 work. PR #98 was left untouched.
- GitHub authentication: PASS for connected API reads; gh auth status: ERROR because the gh executable is not installed.
- Focused command py -3.12 -m pytest -q backend/tests/test_phase2a_acceptance_support.py: NOT_RUN because Python 3.12 is unavailable. Python 3.11 py_compile: ERROR (Windows returned Access is denied), so no syntax check completed; the backend requires Python >=3.12,<3.13.
- Disposable PostgreSQL, Compose/Chromium, Phase 2 runtime, and 736-VU execution: NOT_RUN / BLOCKED as listed above.
- Exact implementation SHA, tree SHA, focused test outcome, and exact-HEAD CI URL belong in the Draft PR description after the branch is committed and CI runs.

## Next review gate

TV1 test-infrastructure review on this branch; then independent review of the Draft PR. Phase 2 integration rows stay blocked until their listed owner ports/contracts and Gate A/B conditions are available. Do not merge or claim integrated acceptance from this matrix alone.
