# TV2 unique Worker public key: handoff

**Owner:** TV2 · **Writer error mapping:** TV3 · **Date:** 2026-12-05
**Authorization:** `KL-D04-UNIQUE-01` of `DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-02` (PR #167 comment 7429321476).
**Status:** implemented and tested on a disposable database. It sits on top of PR #168 (`0010_settlement_fence`) and cannot land before it. Merging does not authorize applying the revision to a deployment.

## 1. What changes

- `0011_worker_key_raw_unique` adds the immediate constraint `uq_worker_public_keys_raw` on `worker_public_keys.public_key_raw`, across all Workers and retired rows. No table, role or grant changes. `0008`, `0009` and `0010` name the new head in `APPROVED_HEADS`.
- Preflight and downgrade rules are in `backend/migrations/README.md`.
- The rollout readiness probe expects `0011` and reads the runtime grant delta from the new pin `GRANT_DELTA_REVISION` (`0010_settlement_fence`), the last revision that changes runtime privileges. A test fails if a later revision declares `METADATA_GRANTS` without moving the pin. The probe still does not audit constraints; the exact head is what attests this one.

## 2. For the writer (TV3)

| Native refusal | Meaning |
|---|---|
| `uq_worker_public_keys_raw` | the public key is already registered under another `key_id`, whichever Worker, retired rows included |
| `pk_worker_public_keys` | the same `key_id` is inserted again, also with identical facts |

A driver error detail of the first one can contain the key bytes, so the writer maps by constraint name and does not echo the detail.

## 3. Test fixtures

Several fixtures registered one constant public key for every Worker. Each seeded `key_id` now has its own opaque bytes (`phase2_pg_support.key_raw`) or its own test-only key pair derived in memory (`signer_for` in `test_finalization_repository_support.py`). Other branches that seed keys with a constant value need the same change.

## 4. Evidence

Windows 11, disposable PostgreSQL `16.15` (`postgres:16.15-bookworm`, `127.0.0.1:55432`, timezone `Asia/Bangkok`).

| Run | Result |
|---|---|
| `test_worker_key_unique_postgres.py` before the revision: RED | 18 failed, 2 passed |
| The same file with the revision | 20 passed |
| First full `backend/tests tests`, fixtures unchanged | 75 failed and 35 errors, 18 of the failures known (below) |
| Full `backend/tests tests` with the fixture changes and the test-reset fix of PR #168 applied | 5135 passed, 13 xfailed, 18 failed (exit code 1) |

The 18 failures are 13 tests of `test_cd_delivery.py` and 3 of `test_cd_final_remediation.py` (deployment controller on Windows, not confirmed on Linux) and 2 browser end-to-end tests (frontend dependencies not installed). They are not reported as passed.

**NOT_RUN:** a Linux run; simulator and frontend suites; browser end-to-end tests; any deployed Compose stack; an upgrade of a deployment; a concurrent insert under a provisioning login, which does not exist yet (the native races use the database owner).
