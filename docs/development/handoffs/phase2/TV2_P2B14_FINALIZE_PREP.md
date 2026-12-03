# TV2-P2B-14 (`TX-FINALIZE`) handoff

**Owner:** TV2 · **Status:** verified path and post-terminal housekeeping implemented, isolated and unwired; rejection (GA-6), landing and runtime on hold · **Change class:** L2 proposed
**Authority:** `DEC-PHASE2-BATCH-CODE-01 / TV2` (#66 comment 7341337690), `DEC-P2B-PARALLEL-DELIVERY-01` (#113 comment 7354827429), `DEC-P2B-GATE-A-SCOPED-01` (#128 comment 7356684808), `DEC-P2B-BATCH-CLOSEOUT-02` A1/A2, C1, C2 (#113 comment 7367742382) and `DEC-P2B-GA6-GA7-02` (#128 comment 7367753724).

No migration, grant, schema, runtime wiring or numeric default is added. No runtime module imports the new port.

## 1. Pins

| Item | Commit | Tree |
|---|---|---|
| Foundation, branch base (#113) | `88bb7f51f5902a31f28de9cac7661d4e5c6e75a9` | `0e5b5455576f643f59acdefa681a0ae1a513d364` |
| `main` dependency | `7abbfe37e8a02f1971c562a60b6260667ad7a1ac` | `aca77ba54677de8b026dccecab049ccc5c8a9e68` |
| R2 grants and guards (#112) | `63738c4cf7532ec209084106ad2cb8ac2b4303f7` | `d6e4360b31cbdef9f4603bcd989d6692ad79fd57` |
| Merge of the three | `5be18ed` | `158f69011aa6445d1d6970bbf1db03cf6d939258` |
| Later #113 head, merged (docstring and docs only since `88bb7f5`, plus `main`) | `1dff8e1843f78a85449a12f2ed4d1be0226d6ecf` | `1db45bde47df6328ea3736af235846ffabb954af` |
| Later #112 head, merged (`main` merge only since `63738c4`) | `da30aeaa7f5f4698fc200dcb5b7d7c9a1f025b2a` | `fb32fe8faaa91f941090612245d0e3f6a8243782` |
| Tree before the files of this task | `467ac47` | `ec39d8412e1737ec384cf30049e9fb7ee7bba2d4` |
| `main` with #112, #113 and #121 landed, merged for the implementation | `c6191147602eeb6dbfb1a6b5f32499f7196c0fc7` | |

Alembic head of the merged tree: `0007_phase2b_r2_grants`. #112, #113 and #121 are on `main` at `c619114`; #123 is not.

## 2. Gate A: decision and how it is applied

| Item | Applied as |
|---|---|
| GA-1/2 | The locked original bytes are re-parsed with `parse_signed_envelope_v1` / `extract_signed_parts_v1` under the injected limits. All identities, the envelope hash, the six signed fields and both signed parts must equal the carrier; persisted and scored values come from the bytes and the locked rows |
| GA-3 | `key_id` from the bytes; the `(worker_id, key_id)` row must exist, retired or not. A signed key with no such row answers `BINDING_MISMATCH` (`B-IF-07` "any mismatch") |
| GA-4 | A difference: `RejectedCandidate(BINDING_MISMATCH)`, no change. Hash, parse or extractor failure and a contradictory graph: `SettlementInvariantBroken` with a fixed category, row left as it was |
| GA-5 | V-OUT kept. Residual: equality does not attest the signature, so a carrier forged inside the Manager process for a row with an invalid signature cannot be told apart. Only the verifier's output may reach the port; the exact-type check is tested and is not a security boundary. No network I/O in the unit of work |
| GA-6 | **Open.** `reject_candidate` raises `RejectionProvenanceBlocked` and touches no database. The acceptance cases run as strict expected failures (`BLOCKED`). `DEC-P2B-GA6-GA7-02` sets the direction (V-OUT, a fresh trusted rejection assessment, locked revalidation, a serialization protocol for key absence) and authorizes TV2 / TV3 to design the seam and its RED tests; durable rejection waits for that seam to be reviewed. Not started in this change |
| GA-7 | `FinalizationRepository` requires an injected `policy`. No classifier in production code; the tests use `fixture_policy`. TV5's classifier is #134; the shared value-based mapping and its neutral type are still to be reconciled, and the fixture stays until that exact revision is reviewed and landed |
| GA-8/9 | `finished_at_wire` and `result_digest` verbatim; one `clock_timestamp()` after the locks for every written timestamp; deadline tested on the stored `received_at` only |
| GA-10 | `max_bytes` / `max_depth` required; runtime values unapproved |
| IF-1/2 | `repositories/finalization.py` and the neutral `repositories/finalization_contract.py` |
| IF-3..6 | `AlreadyDecidedNoop` for a definitively rejected row on a `RUNNING` Job; `BINDING_MISMATCH` for a late row; invariant fault for a `PENDING` row with NULL `result_id`, a settled row that cannot be right, and a contradictory `RUNNING` or terminal graph |
| IF-7 | `settle_terminal_pending(job_id, *, limit)` per `DEC-P2B-BATCH-CLOSEOUT-02` A2: Listing, Job, allocation, Inbox lock order; one instant after the locks; consistent terminal graphs only; `NOT_SELECTED` for the rows of a Job with a verified result, otherwise `ALREADY_TERMINAL`; settled rows untouched; no other write |

## 3. Contract mapping

Tests are in `backend/tests/test_finalization_repository_contract_postgres.py` unless another module is named: `…_terminal_postgres.py` (terminal graphs) and `…_housekeeping_postgres.py`.

| Contract rule | Source | Test |
|---|---|---|
| One commit: signed result, Job terminal, release, counter, Inbox `ACCEPTED`, contribution, aggregate | `B-IF-07` | `test_one_commit_writes_the_whole_finalization` |
| Aggregate only for `SUCCESS` / `WORKER_FAULT` | D-11, D-12, DB-R02, `P2B-DRT-19` | `test_an_existing_aggregate_moves_only_for_a_scored_category`, `test_two_jobs_of_one_worker_both_reach_the_aggregate` |
| One instant; deadline on stored `received_at` only | GA-8/9, `B-IF-07` | `test_every_timestamp…`, `test_only_the_stored_received_at…`, `test_a_row_stored_at_or_after_the_deadline…` |
| Replay, consistent terminal graph, settled row | `B-IF-07`, IF-3 | `test_a_replay_is_a_noop`, `test_a_job_already_failed_by_fallback…`, `test_a_rejected_row_on_a_running_job…` |
| Contradictory graphs fail closed | IF-5, IF-6, `P2B-DRT-55` | `…still_holds_its_allocation…`, `…with_a_contribution…`, `…without_an_active_allocation…`, `…housekeeping_row…`, `…without_result_id…` |
| Concurrent finalizers, earliest eligible wins | `B-IF-05`, `P2B-DRT-07`, `-20` | `test_two_concurrent_finalizers…`, `test_an_earlier_pending_row_must_be_settled_first` |
| Carrier differs from locked rows or signed values: zero change, policy not asked | GA-1/2, `P2B-DRT-21`, `-23`, `-57` | `test_a_carrier_that_differs…`, `test_gate_a_…` |
| Unparseable stored bytes | GA-4 | `test_stored_bytes_that_no_longer_parse…` |
| Receipt type, required limits and policy | GA-5, GA-7, GA-10 | `test_only_the_verifier_receipt_type_is_accepted`, `test_limits_and_policy_have_no_default` |
| All or nothing; refused and unknown `COMMIT` | `P2B-DRT-10`, `B-IF-07A` section 4 | `test_a_failure_at_any_write…`, `test_a_commit_postgresql_refuses…`, `test_a_lost_commit_acknowledgement…` |
| No rejection while GA-6 is open | GA-6 | `test_while_ga6_is_open_no_rejection_is_written`; five `BLOCKED_GA6` expected failures |
| Whole terminal graph: identities, winner, verdict, category; contradictions fail closed | `DEC-P2B-BATCH-CLOSEOUT-02` C2 | `…_terminal_postgres.py` |
| Bounded housekeeping, codes, no business effect, no work, not terminal, faults, refused and unknown `COMMIT` | `DEC-P2B-BATCH-CLOSEOUT-02` A2 | `…_housekeeping_postgres.py` |

## 4. Seam

`FinalizationRepository(uow, max_bytes=, max_depth=, policy=)`.

- `finalize_one(job_id, verified)` returns `Finalized`, `AlreadyTerminalNoop`, `AlreadyDecidedNoop`, `PrecedingPending`, `RejectedCandidate` or `FinalizeRolledBack`.
- `settle_terminal_pending(job_id, *, limit)` returns `HousekeepingSettled(count, rejection_code, has_more)`, `HousekeepingNoWork`, `HousekeepingNotTerminal` or `HousekeepingRolledBack`. An unknown Job is a `SettlementInvariantBroken("JOB_NOT_FOUND")`.
- Both raise `CommitOutcomeUnknown(expected, sqlstate)`, `SettlementInvariantBroken` or `DependencyUnavailable`.

`finalization_contract.py` also holds `PendingCursor`, the expectation types (now including `HousekeepingExpectation(job_id, inbox_ids, rejection_code)` in `SettlementExpectation`), `DEFINITIVE_REJECTION_CODES` and `HOUSEKEEPING_CODES`.

## 5. Actual results

Local, Windows host, disposable PostgreSQL 16.15 (`gpm-pg-test-p2b14`, loopback 55443), native `gpm_manager_app` login. Alembic head `0007_phase2b_r2_grants`, base `main@c619114`.

| Check | Tree | Result |
|---|---|---|
| Verified path: behaviour RED against an incomplete port (always `BINDING_MISMATCH`) | `34af4ee` work | `RED`: 40 failed, 31 passed, 7 expected failures |
| Terminal graph: new cases against the existence-only check | before `14de04d` | `RED`: 11 failed (nothing raised), 4 passed |
| Housekeeping: new cases against a method that always answers no work | before `cf73f9d` | `RED`: 17 failed, 1 passed |
| All finalization test files | `cf73f9d` | `PASS` 103, 8 expected failures (`BLOCKED`, GA-6) |
| `pytest backend/tests tests` | `cf73f9d` | `FAIL`: 3690 passed, 18 failed, 13 expected failures |

The 18 failures are in the same four files as before this task: 16 CD tests that need POSIX behaviour absent on this Windows host and two browser end-to-end tests run without `frontend/node_modules`. In the first RED run one fixture was wrong (it updated retained evidence, which the database forbids); it was corrected before the passing run, so that case was not seen failing for the right reason. `NOT_RUN`: ruff (not installed), crash and restart, saturation. CI results are on the pull request, not here.

## 6. For the lead's review

1. `FinalizeRolledBack` is accepted (`DEC-P2B-BATCH-CLOSEOUT-02` C1).
2. Terminal graph (C2) as implemented: `CANCELLED` has no attempt (so no Outbox or bound Inbox row), no allocation and no result effect, because the guard only allows `QUEUED` to `CANCELLED`. Every other terminal Job has its attempt and a `RELEASED` allocation of the requested size. `SYSTEM_FAULT` has no result effect. The rest have one accepted row that matches the one signed result (identities and original bytes), a contribution of the same Worker, and Job status, failure reason and original category equal to what the injected policy answers for the signed claim. The effective category is not compared, so a later correction does not read as damage.
3. The terminal check therefore calls the policy with the stored signed claim, in addition to the values re-derived from locked bytes when scoring.
4. `P2B_UOW_INTERFACES.md` is not edited here; its `B-IF-07` signatures lack `AlreadyDecidedNoop`, the fault type and the housekeeping call.

## 7. Landing and runtime blockers

| Blocker | Effect |
|---|---|
| GA-6 provenance and key-absence serialization seam (TV2 / TV3 design, review) | no `reject_candidate`; expected failures must run and pass before landing |
| TV5 value-based mapping (#134) not reconciled and landed | no production composition; the fixture policy remains |
| #123 cleanup seam, ingress (P2B-12) and discovery (P2B-13, #136) not landed | no integration; #128 lands after #134 and before #136 |
| Gate B; `max_bytes`, `max_depth`, batch bound, timeouts `PENDING_PARAMS` | no recovery, activation or runtime values |

## 8. Shared types follow-up

P2B-15 replaces its own `CommitOutcomeUnknown`, expectations, `PendingCursor`, `AlreadyTerminalNoop` and `SettlementInvariantBroken` with imports from `finalization_contract.py`; its reconciliation must handle or refuse `HousekeepingExpectation`. P2B-13 (#136) accepts the canonical `PendingCursor`.

## 9. Draft PR body

Title: `feat(db): finalize a verified result and settle terminal rows, rejection and runtime on hold (TV2-P2B-14)`

> ## Task
> TV2-P2B-14 under `DEC-P2B-GATE-A-SCOPED-01` (#128 comment 7356684808), `DEC-P2B-BATCH-CLOSEOUT-02` A1/A2, C1, C2 (#113 comment 7367742382) and `DEC-P2B-GA6-GA7-02` (#128 comment 7367753724). Change class L2 proposed. Draft / hold.
>
> ## Changes
> - `repositories/finalization_contract.py`: neutral shared types, including the housekeeping outcomes and expectation.
> - `repositories/finalization.py`: `finalize_one` for a verified receipt; `settle_terminal_pending` in bounded batches; the whole terminal graph is checked and contradictions fail closed. Isolated and unwired. `reject_candidate` writes nothing (GA-6 open).
> - No migration, grant, schema, runtime wiring or numeric default. Scoring policy and limits are test fixtures.
>
> ## Verification (local, Windows, disposable PostgreSQL 16.15, `cf73f9d`)
> | Check | Result |
> |---|---|
> | Behaviour RED | verified path 40 failed; terminal graph 11 failed; housekeeping 17 failed |
> | Finalization test files | PASS 103, 8 expected failures (BLOCKED, GA-6) |
> | `pytest backend/tests tests` | FAIL: 3690 passed, 18 failed (16 CD tests on this host, 2 browser e2e without `frontend/node_modules`), 13 expected failures |
> | ruff, crash / restart, saturation | NOT_RUN |
>
> ## Held
> GA-6 rejection provenance and its seam design, TV5 mapping (#134) reconciliation, #123 / ingress / discovery, Gate B, runtime parameters. See the handoff note, sections 6 to 8.
>
> No self-approval, no merge.
