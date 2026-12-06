# TV2 P2B-MIG-05 — rollout readiness probe

**Owner:** TV2 · **Coordination:** TV1 · **Date:** 2026-12-03
**Authorization:** `AUTHORIZE_TV2_PARALLEL_CODE`, P2B-MIG-05 row (TV1, PR #113 comment 7354827429); design and scoped remediation: TV1 `DEC-P2B-MIG05-01` (PR #127 comment 7356637252); follow-up: TV1 `DEC-P2B-READINESS-CLOSEOUT-03` (PR #127) and `DEC-P2B-MIG05-CLOSEOUT-03` (PR #135).
**Status:** probe and metadata grant implemented and tested locally. `P2B-MIG-05` as a whole stays **HOLD** until native evidence on the landed revisions and the TV1 composition verification. Nothing calls the probe and no production activation is authorized.

## 1. Slices

| Change | Content |
|---|---|
| PR #135, landed as `3235775`: revision `0008_manager_revision_read` | `SELECT (version_num)` on `public.alembic_version` to `gpm_manager_rw`; whole-table and approved-head checks around that grant |
| PR #127, this slice | `backend/src/gpu_marketplace/common/rollout_readiness.py`, `backend/tests/test_rollout_readiness.py`, `backend/tests/test_rollout_readiness_postgres.py`, this note |

`main` `3235775` is merged into this branch, so #127 holds only its own four files and uses the landed check of `0008`.

## 2. Interface for the Manager preflight (composition is TV1's)

```python
budgets = ProbeBudgets(connect_timeout_seconds=..., pool_timeout_seconds=...,
                       statement_timeout_ms=..., lock_timeout_ms=...)   # no defaults
engine = create_probe_engine(manager_database_url, budgets)             # gpm_manager_app
report = probe_phase2_rollout(engine, script, budgets)                  # script: repository migrations
report.ready, report.describe()                                         # codes and object names only
```

Decided by `DEC-P2B-MIG05-01` Q2 and left to TV1: run it once before any Phase 2 task or production database admission at the `run_manager(database_probe=...)` seam; refuse startup when not ready, log the bounded reasons, exit without success, no partial groups and no retry; `/health/ready` unchanged. One test only shows that the seam refuses to start on a not-ready report.

### The same inspection as a Manager unit of work

`repositories/phase2_readiness.py` `PostgresPhase2ReadinessOperation(engine, script, budgets)` has the shape of the `ManagerPhase2ReadinessOperation` of #111: `(report_sink) -> None`, one operation-bound cleanup report, `RolloutNotReady` for anything but a ready and cleanly released inspection. Isolation stays `REPEATABLE READ`. Report dispositions and the notes for TV1 are in `TV2_GATE_B_FENCE_IMPLEMENTATION.md` section 3.

## 3. What the probe checks

| Area | Rule | Codes |
|---|---|---|
| Repository graph | exactly one head, `0013_worker_security_hold` | `MIGRATION_GRAPH` |
| Server | PostgreSQL major 16 | `UNSUPPORTED_SERVER` |
| Identity | `session_user` and `current_user` are `gpm_manager_app` | `IDENTITY` |
| Applied revision | readable through the column privilege and exactly `['0013_worker_security_hold']`; missing, extra, earlier or later rows fail | `REVISION_*` |
| Tables, roles | every table of the matrix; four runtime roles as approved | `TABLE_MISSING`, `ROLE_MISSING`, `ROLE_DEFINITION` |
| Privileges | `run_privilege_check` of `0007` and `table_level_problems` of `0008`, both over the `0007` matrix plus the `METADATA_GRANTS` of `GRANT_DELTA_REVISION`: no entry that names columns may be held on the whole table | `PRIVILEGE_MATRIX`, `PRIVILEGES_NOT_EVALUATED` |
| Trigger bypass | session `session_replication_role` is `origin`; no stored role or database setting for the runtime roles sets another value; no runtime role may `SET` it | `SESSION_REPLICATION_ROLE`, `REPLICATION_OVERRIDE` |
| Fifteen guards (`0003`, `0004`, `0005`, `0007`, `0009`, `0010`, `0012`, `0013`) | present; enabled (`O`/`A`); expected timing, event and level; no `WHEN`, column list, argument, transition table or parent; the settlement effect and closure guards of `0010` are constraint triggers `DEFERRABLE INITIALLY DEFERRED`, the others neither; expected function | `GUARD_MISSING`, `GUARD_DISABLED`, `GUARD_SHAPE`, `GUARD_FUNCTION` |
| Worker security hold (`0013`) | `workers.security_hold boolean NOT NULL DEFAULT false`, `security_hold_at timestamp(6) with time zone` nullable without default, `security_hold_version bigint NOT NULL DEFAULT 0`, none generated or identity; the three CHECKs `ck_workers_security_hold_version`, `_at` and `_state` with the reviewed definitions, validated. The provisioning ACL check runs over the grants of `0012` plus the fence grants of `0013`. Targeted security invariants, not a schema audit | `HOLD_COLUMN_MISSING`, `HOLD_COLUMN_SHAPE`, `HOLD_CHECK_MISSING`, `HOLD_CHECK_SHAPE`, `PROVISIONING_PRIVILEGES` |
| Guard functions | `plpgsql`, volatile, parallel unsafe, not strict, not leakproof, `SECURITY INVOKER`, configuration exactly `search_path=pg_catalog`, not executable by `PUBLIC`, body fingerprint | `GUARD_FUNCTION_ATTRIBUTES`, `GUARD_FUNCTION_CONFIG`, `GUARD_FUNCTION_PUBLIC`, `GUARD_FUNCTION_BODY` |
| Other triggers | no other user trigger on a guarded table | `UNEXPECTED_TRIGGER` |
| Provisioning identity (`0012`) | group `gpm_provision_rw` exists and both it and the reserved login (when that exists) match the approved definition; `provisioning_problems` of revision `0012` finds no drift: exact column grants as explicit entries, no table-wide or grantable entry, no ownership, no callable function outside the system schemas, no tablespace or parameter grant, login with no direct entry. An absent login is accepted (provisioning disabled) | `ROLE_MISSING`, `ROLE_DEFINITION`, `PROVISIONING_PRIVILEGES` |
| Key uniqueness (`0011`) | constraint `uq_worker_public_keys_raw` of type `UNIQUE` on `public.worker_public_keys`: single column `public_key_raw`, immediate, validated, plain unique index | `UNIQUE_KEY_MISSING`, `UNIQUE_KEY_SHAPE` |

**Fingerprint:** SHA-256 of `pg_proc.prosrc` as UTF-8, with no normalization on either side. The pins are constants; a test derives them from the migration source files (text between the dollar quotes, read with universal newlines, which is also how Python passes the literal to the server), so they never come from an installed database. A later reviewed change of a guard body must move the pin in the same change. Only PostgreSQL 16 is accepted.

**Read-only and bounds:** one `REPEATABLE READ` transaction whose first statement is `SET TRANSACTION READ ONLY`, then transaction-local `statement_timeout` and `lock_timeout`; always rolled back and closed; no repair and no retry. `create_probe_engine` bounds connect, pool checkout and, through startup options, statements before the transaction. Failures are `CONNECT_FAILED`, `CHECKOUT_TIMEOUT`, `DATABASE_TIMEOUT`, `DATABASE_ERROR` and `CLEANUP_FAILED`.

**Output:** closed codes; a subject is only a table, role or trigger name taken from reviewed constants. No exception, SQL or driver text, and no name found only in the database. At most 20 problems are listed and the rest are counted in `omitted`.

## 4. Not covered (a ready report is not a schema certification)

- Constraints and indexes other than the named key uniqueness constraint, column types, rewrite rules, event triggers, object ownership outside the provisioning roles. The provisioning check lists the findings only to the owner, who runs `provisioning_problems`; the probe reports its closed code.
- A server that stops answering after the connection is open: the time limits are enforced by the server, there is no client-side read timeout.
- Settings that the production Engine adds on its own sessions (connect options, session events). The probe observes its own session and the stored role and database settings.
- Anything that changes after the probe: it is a startup observation, not a periodic check.
- `tools/verify_alembic_head.py` is not replaced.

## 5. For TV1

- Production time limits are not decided (`PENDING_PARAMS`). No `Settings` field was added; `config.py` and the Manager composition are TV1's files.
- `run_privilege_check` of `0007` alone still cannot see a table-level grant where the matrix names every column of a table. `0007` is unchanged; revision `0008` and the probe add the check for every column-only entry.
- `run_privilege_check` reports free text worded for a migration run; the probe reduces it to `PRIVILEGE_MATRIX`. A structured result would need a change in a shared module.

## 6. Evidence

Local, Windows 11, disposable PostgreSQL `16.15` (`postgres:16.15-bookworm`, `127.0.0.1:55445`, timezone `Asia/Bangkok`) prepared as `backend/tests/db_safety.py` requires, `uv 0.11.28` (CI pins `0.13.4`). Time limits used by the tests are explicit test values.

| Run | Result |
|---|---|
| Revision `0008`: RED, revision absent | 15 failed, 3 errors |
| Revision `0008`: GREEN | 18 passed |
| Revision `0008` branch, full backend suite | 3585 passed, 20 failed, 5 xfailed |
| Probe: RED, stub that always reports ready | 115 failed, 4 passed |
| Probe: first GREEN run of the PostgreSQL file | 85 passed, 1 failed (table-level metadata grant reported ready; fixed) |
| Stacked probe branch, full backend suite | 3704 passed, 20 failed, 5 xfailed; the same 20 test names as on the `0008` branch |

Follow-up for the closeout decisions:

| Run | Result |
|---|---|
| `0008` follow-up: RED / GREEN | 6 failed, 22 passed / 28 passed |
| `0008` branch with `main` `787401c`, full backend suite | 4001 passed, 20 failed, 5 xfailed; the same 20 test names |
| Probe follow-up: RED (whole-table `INSERT` on `signed_results` reported ready) | 1 failed |
| Stacked probe branch, full backend suite | 4121 passed, 20 failed, 5 xfailed; the same 20 test names |

The 20 failures also occur without either change: 1 auth browser end-to-end test and 1 runtime HTTP browser end-to-end test (frontend dependencies not installed); 2 workflow-policy tests that fail only because pytest ran from `backend/`; 16 deployment-controller tests in `test_cd_delivery.py` and `test_cd_final_remediation.py` on a Windows host (not confirmed on Linux).

The head `0010_settlement_fence` and the unit-of-work form are covered by the evidence table of `TV2_GATE_B_FENCE_IMPLEMENTATION.md`.

Later heads and guards are covered by the handoffs of their revisions (`TV2_D04_UNIQUE_WORKER_KEY.md`, `TV2_KEY_PROVISIONING_ROLE.md`, `TV2_WORKER_SECURITY_HOLD.md`).

**NOT_RUN:** a Linux run; simulator and frontend suites; browser end-to-end tests; any deployed Compose stack; the Manager runtime with Phase 2 loops; composition wiring; a native upgrade and probe run against a deployment.
