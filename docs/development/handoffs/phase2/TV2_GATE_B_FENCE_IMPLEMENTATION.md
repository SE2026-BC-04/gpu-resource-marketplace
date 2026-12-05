# TV2 Gate B settlement fence: implementation handoff (steps 1 to 3)

**Owner:** TV2 · **Coordination:** TV1 · **Date:** 2026-12-04, crash and liveness tests 2026-12-05
**Authorization:** `DEC-P2B-GATE-B-MVP-CODE-AUTH-05` (PR #139 comment 7371536282) for steps 1 to 3 of `TV2_GATE_B_FENCE_LEDGER_V03_DELTA.md` section 11, test-first on native development and test databases; revision order and readiness handoff: TV1 comments 7401510741 and 7404074917 on issue #159.
**Status:** implemented and tested on a disposable database; not wired. Gate B is **not** accepted. Recovery, lift, `GA-6` durable rejection, runtime composition and activation stay **HOLD**. Merging this does not authorize applying the revision to a deployment.

## 1. Revision order

```text
0007_phase2b_r2_grants -> 0008_manager_revision_read -> 0009_outbox_repair_fence -> 0010_settlement_fence
```

- One head, `0010_settlement_fence`.
- TV1 option A: `APPROVED_HEADS` of `0008` and of `0009` name the exact id `0010_settlement_fence`. Their SQL, grants and guards are unchanged. A descendant that is not named, or a second head, is refused; nothing is accepted for being a descendant.
- `0010` approves only itself and needs exactly `0009_outbox_repair_fence` before it applies. Preconditions and downgrade rules are in `backend/migrations/README.md`.
- `0010` downgrade refuses a session that is not `READ COMMITTED` before it locks, as `0006` does. The merged `0009_outbox_repair_fence` downgrade has no such check; it is unchanged here. TV1 chose to add it in a separate small change that touches only that downgrade (issue #159 comment 7408672715).

Native `upgrade head` is proven from an empty database and from `0007`, `0008` and `0009`.

## 2. What the slice replaces

The fenced contract of `P2B-14` and `P2B-15` is summarized in section 0 of `TV2_P2B15_DEADLINE_FALLBACK.md`. Both adapters need an `owner_instance`; a settlement effect needs an open intent and commits its closure in the same transaction; the owner acknowledges a closed slot. The delivery-repair paths of `#158` that race the deadline fallback now go through the fenced fallback in their tests.

## 3. Readiness unit of work for #111

```python
engine = create_probe_engine(manager_database_url, budgets)        # gpm_manager_app, no default budgets
operation = PostgresPhase2ReadinessOperation(engine, script, budgets)
ManagerReadinessResourceAdapter(admission, operation)              # ManagerPhase2ReadinessOperation
```

`operation(report_sink)` returns `None` only for a ready rollout whose checkout was released without a fault. Everything else raises `RolloutNotReady`, whose `readiness` is the closed problem report of the probe; its text carries codes and reviewed object names only. A process-control exception propagates after release and report.

The inspection is the probe of `TV2_P2B_MIG05_READINESS.md`: one `REPEATABLE READ`, `READ ONLY` transaction, rolled back, no retry. Checkout ownership is attested by the same code as `PostgresUnitOfWork` (`attested_connection`); `PostgresUnitOfWork` itself stays `READ COMMITTED` only. The sink is called exactly once per operation:

| Case | Raises | Report | Effect on `ManagerResourceAdmission` |
|---|---|---|---|
| ready | no | `CLEAN` | reservation released |
| not ready, or a statement or lock timeout | `RolloutNotReady` | `CLEAN` | released |
| migration graph is not exactly the expected head | `RolloutNotReady(MIGRATION_GRAPH)` | `NO_OWNERSHIP_ACQUIRED` | released |
| connect or checkout failed | `RolloutNotReady(CONNECT_FAILED / CHECKOUT_TIMEOUT)` | `UNRESOLVED` | retained; database admissions close |
| release step failed | `RolloutNotReady(CLEANUP_FAILED)` | `INVALIDATED` when the connection is observed discarded, else `UNRESOLVED` | released / retained |

For TV1:

- A failed connect is `UNRESOLVED`, the same rule the shared unit of work applies to a failed checkout. It closes database admissions on that owner, so a retry of readiness needs a new owner or process.
- A report sink that raises an ordinary exception is logged and does not change the outcome, as for the shared unit of work; the admission owner then sees no report and fails closed.
- The operation uses its own probe engine with a pool of one connection, separate from the business engine. Count that connection in the process budget and dispose of the engine with the composition.
- Production time limits are not decided (`PENDING_PARAMS`); no setting or default was added, and nothing calls the operation.

## 4. Acceptance coverage

`GBA` groups of the delta, section 7. This is a map of what the new test files name, not an acceptance claim.

| Group | State |
|---|---|
| `GBA-1`, `-8`, `-9`, `-10` | partly covered by the fence migration, fence repository, fallback fence and finalization tests |
| `GBA-2`, `-3`, `-4`, `-5` | partly covered by the same tests and by `test_settlement_fence_crash_postgres.py` (below) |
| `GBA-6` liveness | covered for both discovery scans (`GBL-16`): with a page bound of one, `OPEN`, `UNRESOLVED` and foreign `CLOSED` Jobs sorted ahead do not stop the free Jobs behind them, including one on the Listing of a held Job; no Manager loop is involved |
| `GBA-7` recovery authorization | `NOT_RUN`: step 4 is not authorized |

`test_settlement_fence_crash_postgres.py` runs the ports as `gpm_manager_app` and ends an owner by terminating its PostgreSQL backend at `COMMIT`:

| Case | Result |
|---|---|
| owner dies at the `T1` `COMMIT`, each kind (`W0`, `W1`) | slot stays `IDLE`, no effect; a new process opens normally |
| owner dies at the `T2` `COMMIT`, each kind (`W3`, `GBL-03`) | neither effects nor closure; slot `OPEN`, held across restarts, also under a far-future clock (`GBL-11`) |
| owner dies after a closure that leaves the Job `RUNNING` (`W13`) | foreign `CLOSED`, held; another process cannot acknowledge |
| a tightening meets an uncommitted `T2`; a reconciliation reads during one (`GBL-09`, `GBL-18`) | the writer waits and gets `FenceLost`; the reader sees only the open intent; one effect |
| an old intent arrives after a newer one (`W11` without a lift) | all three writes answer `FenceLost` and change nothing |

An unknown `T2` `COMMIT` that is durable or not (`W4`, `W5`, `W9`) stays covered by the fence repository and fallback fence tests. `W6` to `W8` have no fault injection of their own; they leave the same durable `OPEN` or `UNRESOLVED` slot that is shown held. `W10` and the lift side of `W11` belong to step 4.

## 5. Blockers

- The `0009_outbox_repair_fence` downgrade fix (TV1 option A, comment 7408672715) is separate work and not part of this slice. Both changes touch that file, in different places.
- TV3: provisioning and key lifecycle contract; `GA-6` durable rejection stays HOLD.
- Step 4 (recovery roles, grants, named actors, audit bounds, lift) needs its own authorization. Until then a held fence stays held.
- Step 5 (wiring, parameters, restore rule, activation) belongs to TV1.

## 6. Evidence

Local, Windows 11, disposable PostgreSQL `16.15` (`postgres:16.15-bookworm`, `127.0.0.1:55432`, timezone `Asia/Bangkok`). Time limits used by the tests are explicit test values.

| Run | Result |
|---|---|
| Renumber to `0010`: RED (two heads, no `0010`) | failed as expected |
| Fence migration and readiness unit tests after renumbering | 89 passed |
| Migration-related native set after merging `main` `3705c44` | 424 passed, 1 failed (repair race test still on the pre-fence fallback); repair file 47 passed after the fix |
| Readiness operation: RED, module absent | collection error |
| Readiness and unit-of-work files | 414 passed |
| Full `backend/tests tests` | 5114 passed, 13 xfailed, 18 failed (exit code 1) |
| Crash and liveness tests, 2026-12-05 | 11 passed; they exercise existing behaviour, no production code changed |
| Fence migration, fence repository, fallback fence and the crash file together (before the last crash case was added) | 99 passed |
| Test reset ends leaked runtime-login sessions (`test_database_reset_postgres.py`): RED, 2 sessions left | failed as expected |
| After the fix, with the unit-of-work report files that had flaked on the `0010` no-connected-Manager precondition, the fence migration and the crash file | 117 passed |

The 18 failures are Windows-host or missing-setup failures also seen without this change: 13 tests of `test_cd_delivery.py` and 3 of `test_cd_final_remediation.py` (deployment controller on Windows, not confirmed on Linux) and 2 browser end-to-end tests (frontend dependencies not installed). They are not reported as passed.

**NOT_RUN:** a Linux run; simulator and frontend suites; browser end-to-end tests; any deployed Compose stack; the Manager runtime with Phase 2 loops; composition wiring; an upgrade of a deployment.
