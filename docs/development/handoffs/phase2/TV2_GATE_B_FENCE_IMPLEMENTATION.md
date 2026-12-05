# TV2 Gate B settlement fence: implementation handoff (steps 1 to 3)

**Owner:** TV2 · **Coordination:** TV1 · **Date:** 2026-12-04; crash and liveness tests and the review changes of `DEC-P2B-LANDING-QUEUE-05` (issue #159 comment 7433044079) 2026-12-05
**Authorization:** `DEC-P2B-GATE-B-MVP-CODE-AUTH-05` (PR #139 comment 7371536282) for steps 1 to 3 of `TV2_GATE_B_FENCE_LEDGER_V03_DELTA.md` section 11, test-first on native development and test databases; revision order and readiness handoff: TV1 comments 7401510741 and 7404074917 on issue #159.
**Status:** implemented and tested on a disposable database; not wired. Gate B is **not** accepted. Recovery, lift, `GA-6` durable rejection, runtime composition and activation stay **HOLD**. Merging this does not authorize applying the revision to a deployment.

## 1. Revision order

```text
0007_phase2b_r2_grants -> 0008_manager_revision_read -> 0009_outbox_repair_fence -> 0010_settlement_fence
```

- One head, `0010_settlement_fence`.
- TV1 option A: `APPROVED_HEADS` of `0008` and of `0009` name the exact id `0010_settlement_fence`. Their SQL, grants and guards are unchanged. A descendant that is not named, or a second head, is refused; nothing is accepted for being a descendant.
- `0010` approves only itself and needs exactly `0009_outbox_repair_fence` before it applies. Preconditions and downgrade rules are in `backend/migrations/README.md`.
- `0010` downgrade refuses a session that is not `READ COMMITTED` before it locks, as `0006` does. The guarded `0009_outbox_repair_fence` downgrade (#165) is on `main` and merged into this branch.
- `0010` upgrade and downgrade refuse a `search_path` that does not resolve to schema `public` (including a temporary table that shadows a fence table) and bound every lock wait: the session's `lock_timeout`, or `10s`, the value of `0006` and `0009`, when it has none. A timeout rolls the whole transaction back.
- **Mandatory operator precondition:** settlement writers, old binaries included, are stopped and cannot reconnect until the revision has committed. The `gpm_manager_app` connection check reads `pg_stat_activity` once; it catches a forgotten process and serializes no deployment.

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
- The operation uses its own probe engine with a pool of one connection, separate from the business engine. Count that connection in the resource budget of #111, run the operation through the admission owner and not around it, and dispose of the engine with the composition.
- Production time limits are not decided (`PENDING_PARAMS`); no setting or default was added, and nothing calls the operation.

## 3a. Acknowledgement evidence for #111

An acknowledgement that finds the slot already moved on is accepted only for one this process sent. That evidence is held in memory, bounded by `FinalizationRepository(..., acknowledgement_capacity=n)`: a required positive integer with no default (`PENDING_PARAMS`).

| Evidence of one sent acknowledgement | When |
|---|---|
| unanswered | from just before its `COMMIT` can be sent, and after `CommitOutcomeUnknown` |
| answered | `FenceAcknowledged`; kept for a repeat until room is needed, oldest dropped first |
| removed | proven rollback (`FenceWriteRolledBack`), or the slot is `UNRESOLVED` or under recovery |

- An unanswered one is never dropped. When the set holds `n` unanswered ones, a new acknowledgement returns `FenceAcknowledgementDeferred` and writes nothing; the slot stays `CLOSED`. Tightening a contradiction is not deferred.
- The caller must repeat an acknowledgement that raised `CommitOutcomeUnknown` until it is answered. A caller that abandons one keeps its room until restart.
- Size `n` for at least the number of acknowledgements that can be in flight at once.
- After a repeat of an answered one that was dropped for room, the answer is `FenceLost`; nothing is written.
- A restart has no evidence, even with the same `owner_instance`.
- No table or ledger was added.

## 4. Acceptance coverage

`GBA` groups of the delta, section 7, mapped to the tests of this branch. This is a map, not an acceptance claim; `GBA-7` and every recovery edge belong to step 4. Files: *migration* = `test_settlement_fence_migration_postgres.py`, *repository* = `test_settlement_fence_repository_postgres.py`, *crash* = `test_settlement_fence_crash_postgres.py`, *fallback* = `test_deadline_fallback_fence_postgres.py`, *ack* = `test_settlement_fence_acknowledgement_postgres.py`.

| Group | Shown by | Not shown here |
|---|---|---|
| `GBA-1` roles and guards | *migration*: unlisted edges (`open_cannot_return_to_idle`, `lift_is_not_an_edge`, `no_edge_out_of_unresolved`, `every_edge_advances_the_version`), `identity_is_immutable`, `cannot_write_protected_columns`, forged closures (`committed_closure_without_its_effects`, `rejection_must_match`, `fallback_effects_do_not_satisfy`), `effect_without_a_durable_intent` (the write an old binary makes) | a native hostile `search_path` against the runtime guards (their functions pin `search_path = pg_catalog`); recovery roles |
| `GBA-2` intent and atomic closure | *migration*: `intent_and_closure_in_one_transaction`, `effect_while_open_without_closure`, `closure_without_effect_cannot_carry_an_effect`; *repository*: `opening_makes_the_intent_durable`, `lost_answer_of_the_opening_is_read_back`; *fallback*: `answer_without_a_write_closes_no_effect` | that a Manager never sends `T2` after an unknown `T1` (caller obligation, step 5) |
| `GBA-3` identity and concurrency | *repository*: `two_openers_get_one_intent`, `a_stale_intent_writes_nothing`; *crash*: `tightening_that_meets_an_uncommitted_effect`, `intent_that_arrives_after_a_newer_one`; *migration*: `held_slot_is_never_reopened`, `previous_operation_id_cannot_be_reused`; *repository*: `closure_the_graph_contradicts_is_tightened`; *ack*: all | a systematic deadlock search over all conforming paths |
| `GBA-4` held stays held | *crash*: every held case runs three restarts under a far-future clock; *fallback*: `due_job_with_a_held_slot_gets_no_fallback`, `unresolved_slot_stays_held`; *repository*: `unresolved_slot_has_no_way_out` | there is no re-drive or budget to test |
| `GBA-5` crash and unknown `COMMIT` | `W0`..`W3`, `W13`: *crash*, *fallback*; `W4`, `W5`: *repository* `lost_commit_answer`, *fallback* `lost_fallback_answer`; `W6`, `W7`, `W8`: *crash* `test_w6_*`, `test_w7_*`, `test_w8_*`; `W9`: *fallback* `durable_closure_without_effect`, *crash* `test_w9_*`; `W11` without a lift: *crash* `intent_that_arrives_after_a_newer_one`; acknowledgement faults: *ack* | `W10` and the lift side of `W11` (step 4); `W12` was removed by v0.3 |
| `GBA-6` liveness | *crash*: `held_jobs_ahead_in_a_scan` (both discovery scans, page bound one, one held Job on the same Listing) | a running Manager loop |
| `GBA-8` retention and housekeeping | *migration*: `housekeeping_needs_an_idle_or_finished_slot`, `housekeeping_on_a_held_terminal_job`, `job_with_an_unfinished_fence_is_not_purged`; *repository*: `housekeeping_defers`, `housekeeping_runs_on_a_finished_terminal_closure` | a purge race: no guarded purge exists yet |
| `GBA-9` startup, readiness, migration | *migration*: upgrade and downgrade refusals, bounded lock timeout and shadowing in both directions; `test_rollout_readiness_postgres.py`; *fallback*: `startup_read_counts_held_slots` | restore and re-enablement; that the composition keeps settlement off on a failed check (TV1) |
| `GBA-10` ownership and leakage | *repository*: `every_call_publishes_its_own_cleanup_report`, `binding_mismatch_stays_held`; `test_finalization_repository_integration_postgres.py` report tests; *ack*: deferred calls report `CLEAN` | a dedicated check of fence outcomes for secrets or evidence bytes |

*crash* runs the ports as `gpm_manager_app` and ends an owner by terminating its PostgreSQL backend at `COMMIT`, or by dropping it between two calls:

| Case | Result |
|---|---|
| owner dies at the `T1` `COMMIT`, each kind (`W0`, `W1`) | slot stays `IDLE`, no effect; a new process opens normally |
| owner dies at the `T2` `COMMIT`, each kind (`W3`, `GBL-03`) | neither effects nor closure; slot `OPEN`, held across restarts, also under a far-future clock (`GBL-11`) |
| owner dies after learning it must tighten, before the mark (`W6`) | `OPEN`, held; a successor only reads, and a rejection cannot be opened |
| mark `COMMIT` lost, durable or not (`W7`) | `UNRESOLVED` or `OPEN`, held |
| owner dies after a proven rollback, before or at the `ROLLED_BACK` closure, each kind (`W8`) | `OPEN`, held; a successor cannot close it |
| owner dies at a closure-only `COMMIT` (`W9`) | `OPEN`, held |
| owner dies after a closure that leaves the Job `RUNNING` (`W13`) | foreign `CLOSED`, held; another process cannot acknowledge |
| a tightening meets an uncommitted `T2`; a reconciliation reads during one (`GBL-09`, `GBL-18`) | the writer waits and gets `FenceLost`; the reader sees only the open intent; one effect |
| an old intent arrives after a newer one (`W11` without a lift) | all three writes answer `FenceLost` and change nothing |

In `W6` the changed verdict exists only in the dying owner's memory, so the injected fault is the owner ending between the reconciliation and the mark; no verifier outcome is forced. `W6` to `W9` exercise existing behaviour. Their sensitivity was checked by temporarily removing the owner check (the four `W8` cases failed) and by treating every slot as free (the `W6` and `W7` cases failed).

## 5. Blockers

- `acknowledgement_capacity` and production time limits are not decided (`PENDING_PARAMS`).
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
| Full `backend/tests tests` with `main` `db733d6` merged (`cd6ac9b`), before the review changes | 5470 passed, 13 xfailed, 18 failed |
| Acknowledgement evidence: RED, outcome type absent | collection error |
| Acknowledgement, fence repository, crash, fallback fence and finalization contract files after the change | 120 passed, 8 xfailed |
| Migration guards: RED | 10 failed, 2 passed (a session `lock_timeout` was already honoured) |
| Fence migration file after the change | 68 passed |
| Crash file with `W6` to `W9` | 19 passed |
| Full `backend/tests tests` after the review changes, on `main` `db733d6` | 5505 passed, 13 xfailed, 18 failed |

The 18 failures are Windows-host or missing-setup failures also seen without this change: 13 tests of `test_cd_delivery.py` and 3 of `test_cd_final_remediation.py` (deployment controller on Windows, not confirmed on Linux) and 2 browser end-to-end tests (frontend dependencies not installed). They are not reported as passed.

**NOT_RUN:** a Linux run; simulator and frontend suites; browser end-to-end tests; any deployed Compose stack; the Manager runtime with Phase 2 loops; composition wiring; an upgrade of a deployment.
