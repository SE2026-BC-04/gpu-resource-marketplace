# TV2 Worker incident fence, slice 1: helper, allocation and Listing discovery

**Owner:** TV2 · **Coordination:** TV3 (semantics, `FEN-SEC`), TV4 (Scheduler outcome mapping), Agent C (Manager consumer) · **Date:** 2026-12-08
**Authorization:** `DEC-P2B-DOMAIN-FENCE-17` (PR #184 comment 7482079985).
**Contract:** `TV3_INCIDENT_FENCE_DELTA.md` sections 3.1 and 3.2; plan `TV2_DOMAIN_FENCE_PREP.md` (PR #184).
**Status:** persistence code and native tests on a disposable PostgreSQL. **A hold is not an incident hold yet:** settlement, fallback, terminal housekeeping and the Outbox claims are not fenced (slices 2 and 3). No migration, grant, runtime wiring or activation.

## What changed

| Item | Where |
|---|---|
| Shared helper: Worker lock key and the later fence read | `repositories/worker_fence.py` |
| Allocation reads the fence; new `Blocked("WORKER_SECURITY_HOLD")` | `repositories/allocation.py`, `manager/allocation_ports.py` |
| Listing discovery leaves out held Workers | `repositories/allocation_discovery.py` |

The helper needs no new grant: `gpm_manager_rw` already reads `workers (id, security_hold, security_hold_version)` since `0013`. The allocation path now requires `0013` or later; the older allocation tests upgrade to head (`tests/fence_pg_support.py`).

## Allocation

Order: unlocked locator, Worker lock shared, Listing lock and locator recheck, FIFO head lock, then the fence in its own statement, before the signer checks and before any write. `READ COMMITTED` is verified by the unit of work. A missing row, a missing privilege or any other unreadable fence raises `DependencyUnavailable` and writes nothing.

**Precedence, for TV4 to confirm:** outcomes that write nothing anyway keep their codes (`LISTING_NOT_ACTIVE`, `HEAD_DOES_NOT_FIT`, `NO_QUEUED_HEAD`). `WORKER_SECURITY_HOLD` is returned where the allocation would otherwise go on, ahead of `SIGNER_NOT_READY`.

## Discovery

A hint only (TV1 R184-05). Held Workers' Listings are filtered in the query, so they cannot fill a page. The keyset order, the wrap and the cursor are those of the remaining Listings. An uncommitted hold is not seen and nothing waits for it; the allocation transaction decides.

What is bounded: a call returns at most `bound` rows and runs at most two keyset statements, also behind many held Listings (tested with 300). What is not: the database still reads past the held Listings to find the free ones, so the scan cost grows with their number. Only the unit of work's `statement_timeout` caps it. This slice adds no index and no scheduler design.

## Evidence

`backend/tests/test_domain_fence_allocation_postgres.py`, native Manager login and the reserved provisioning login for the setter: held and unrelated Workers, a valid signer that does not override, precedence, statement order, unreadable fence, **FEN-DB-06** in both commit orders with the actual set-hold writer in the allocation-first order, **FEN-DB-13** for allocation and discovery, discovery paging past held Workers and an open setter. Eleven of these failed before the change.

Local full suite on Windows with a disposable PostgreSQL 16: 6292 passed, 20 failed, 5 skipped, 63 xfailed. Of the 20, 2 were `test_scheduler_key_rotation_postgres.py`, which also needed the head upgrade and then passed (2 passed, rerun alone); 16 are the known Windows-only `test_cd_*`; 2 are browser E2E tests that could not run without `frontend/node_modules` (`NOT_RUN`). The Linux run on the exact head belongs in the PR.

Follow-up on the same branch: the race tests wait for the exact backend PID, Worker lock identity and blocker (as #183) with the assertions kept, and discovery is checked behind 300 held Listings with the cursor at the start, in between and past the last one. After merging `main` with #182, the fence, allocation, scheduler and purge test files passed on Windows: 152 passed.

Not run, not claimed: the Manager's handling of the new code, FEN-DB-14 stress, every other path of the matrix, a deployed smoke.

## Open

1. **Agent C / TV4:** map `WORKER_SECURITY_HOLD`: no busy retry and an alert.
2. **TV3:** `FEN-SEC-01` to `-04` for allocation.
3. Slices 2 and 3 reuse `worker_fence.py`.
