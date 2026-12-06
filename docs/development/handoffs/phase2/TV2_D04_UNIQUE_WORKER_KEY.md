# TV2 unique Worker public key: handoff

**Owner:** TV2 · **Writer error mapping:** TV3 · **Date:** 2026-12-05
**Authorization:** `KL-D04-UNIQUE-01` of `DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-02` (PR #167 comment 7429321476).
**Status:** implemented and tested on a disposable database. It sits on top of PR #168 (`0010_settlement_fence`) and cannot land before it. Merging does not authorize applying the revision to a deployment.

## 1. What changes

- `0011_worker_key_raw_unique` adds the immediate constraint `uq_worker_public_keys_raw` on `worker_public_keys.public_key_raw`, across all Workers and retired rows. No table, role or grant changes. `0008`, `0009` and `0010` name the new head in `APPROVED_HEADS`.
- Preflight and downgrade rules are in `backend/migrations/README.md`. Since the review `DEC-P2B-UOW-UNIQUE-LANDING-11` (R169-02, R169-03) both directions bound every lock wait (session `lock_timeout`, else `10s`) and refuse a `search_path` that does not resolve `alembic_version` and `worker_public_keys` to schema `public`, before any lock is taken. The refusal of reused keys counts every affected row but fetches and names at most twenty `key_id` values.
- The rollout readiness probe expects `0011` and reads the runtime grant delta from the new pin `GRANT_DELTA_REVISION` (`0010_settlement_fence`), the last revision that changes runtime privileges. A test fails if a later revision declares `METADATA_GRANTS` without moving the pin. The probe also checks this constraint by name (section 5), so a database whose revision record says `0011` but whose constraint is gone or changed is not ready.

## 2. For the writer (TV3)

| Native refusal | Meaning |
|---|---|
| `uq_worker_public_keys_raw` | the public key is already registered under another `key_id`, whichever Worker, retired rows included |
| `pk_worker_public_keys` | the same `key_id` is inserted again, also with identical facts |

A driver error detail of the first one can contain the key bytes, so the writer maps by constraint name and does not echo the detail.

## 3. Test fixtures

Several fixtures registered one constant public key for every Worker. Each seeded `key_id` now has its own opaque bytes (`phase2_pg_support.key_raw`) or its own test-only key pair derived in memory (`signer_for` in `test_finalization_repository_support.py`). Other branches that seed keys with a constant value need the same change.

## 4. Evidence

### 4.1 Review revisions (`DEC-P2B-UOW-UNIQUE-LANDING-11`, #159 comment 7441745131)

| Item | State |
|---|---|
| R169-01 synchronize `main` | done in `247690d` (merge of `main` `4baf065`) |
| R169-02 bounded lock waits | done: native timeout cases for upgrade and downgrade, with a session `lock_timeout` and with the default `10s`; rows, constraint and revision unchanged |
| R169-03 `public` / `search_path` preflight | done: a shadowing schema, and a temporary `worker_public_keys` or `alembic_version`, are refused before any lock, for both directions |
| R169-04 readiness checks the constraint | done, section 5 |
| Diagnostic | done: `count(*)` for the exact total, a `LIMIT 20` read for the names; a test counts 50 rows and 25 reused keys and checks the statement carries the limit |
| R169-05 refreshed tests and CI at the final head | see the run table below |

Run on Windows 11 with a disposable PostgreSQL `16.15` (`127.0.0.1:55432`, timezone `Asia/Bangkok`), on the tree of `247690d` plus these changes:

| Run | Result |
|---|---|
| New migration tests (timeout, `search_path`, shadow tables, bounded diagnostic) before the change: RED | 9 failed (the two lock-timeout cases with the session's own `lock_timeout` already passed) |
| New readiness tests (missing constraint, other shapes, look-alike index and schema) before the change: RED | 10 failed (the new problem codes did not exist) |
| `test_worker_key_unique_postgres.py` after the change | 31 passed |
| `test_rollout_readiness_postgres.py` and `test_rollout_readiness.py` after the change | 165 passed |
| Full `backend/tests tests` | 5575 passed, 14 xfailed, 18 failed: the known Windows-host and browser failures (below), nothing else |

### 4.2 First implementation

Windows 11, disposable PostgreSQL `16.15` (`postgres:16.15-bookworm`, `127.0.0.1:55432`, timezone `Asia/Bangkok`).

| Run | Result |
|---|---|
| `test_worker_key_unique_postgres.py` before the revision: RED | 18 failed, 2 passed |
| The same file with the revision | 20 passed |
| First full `backend/tests tests`, fixtures unchanged | 75 failed and 35 errors, 18 of the failures known (below) |
| Full `backend/tests tests` with the fixture changes and the test-reset fix of PR #168 applied | 5135 passed, 13 xfailed, 18 failed (exit code 1) |

The 18 failures are 13 tests of `test_cd_delivery.py` and 3 of `test_cd_final_remediation.py` (deployment controller on Windows, not confirmed on Linux) and 2 browser end-to-end tests (frontend dependencies not installed). They are not reported as passed.

**NOT_RUN:** a Linux run; simulator and frontend suites; browser end-to-end tests; any deployed Compose stack; an upgrade of a deployment; a concurrent insert under a provisioning login, which does not exist yet (the native races use the database owner).

## 5. Readiness check of the constraint

`probe_phase2_rollout` reads `pg_constraint` and `pg_index` (catalog only, no table privilege) for a constraint named `uq_worker_public_keys_raw` of type `UNIQUE` on `public.worker_public_keys`. `UNIQUE_KEY_MISSING` means no such constraint exists on that table (a unique index of the same name, or the constraint of a look-alike table in another schema, does not count). `UNIQUE_KEY_SHAPE` means it exists but is deferrable, deferred, not validated, not exactly the single column `public_key_raw`, or its index is not a plain valid unique index (partial, expression, `INCLUDE`). It judges this constraint only; it is not a general constraint or index audit.
