# TV2-P2B-14 (`TX-FINALIZE`) preparation

**Owner:** TV2 · **Status:** `BLOCKED` on Gate A for `finalize_one`; preparation only · **Change class:** L2 proposed
**Authority:** `DEC-PHASE2-BATCH-CODE-01 / TV2` (#66 comment 7341337690) and `DEC-P2B-PARALLEL-DELIVERY-01` (#113 comment 7354827429): contract mapping, fixtures, RED tests and approved isolated implementation now; `finalize_one` coding only after the lead records Gate A.

No production code, migration, grant, schema, runtime wiring or numeric default is added. No isolated helper was written: neither decision names one that is independent of Gate A, and `DEC-P2C-TRUSTED-READ-01` (#104 comment 7347005821) keeps the "Gate A locked recheck" on hold.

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

Alembic head of the merged tree: `0007_phase2b_r2_grants`. None of #112 or #113 is landed; their presence here proves no prerequisite.

## 2. Gate A as recorded

- #66 comment 7316172475: before `finalize_one` coding, TV3 + TV5 freeze and test validation or re-derivation **from the locked original Inbox bytes** of `outcome`, `failure_reason` and `result_digest`; never persist or score from a modified typed carrier; keep modified-carrier negative tests with zero business effect.
- #66 comment 7341337690: Gate A covers **every persisted or scored carrier field and `finished_at_wire`**.
- `OPEN_DECISION_REGISTER.md` §1.10 (G-A) and `P2E-VERDICT-CONTRACT-01` *Provenance*: choose (i) signed-content equality or (ii) re-derivation.
- No closure is recorded on #66 or #113 up to comment 7354827429.

## 3. Contract mapping

### 3.1 `signed_results` and the other written values

| Written value | Available source under the locks | State |
|---|---|---|
| `result_id`, `job_id`, `attempt_id` | locked Inbox row (`INSERT … SELECT`) | fixed by `B-IF-07` |
| `worker_id`, `listing_id` | locked Job | fixed |
| `original_envelope_raw` | locked Inbox row | fixed (D-10) |
| `payload_jcs_raw`, `signature_raw` | carrier, equal to `extract_signed_parts_v1(locked bytes)` | fixed (V-OUT, E-C4) |
| `key_id` | **no Inbox column**; only the signed bytes | Gate A |
| `schema_version`, `outcome`, `failure_reason`, `result_digest`, `finished_at_wire` | carrier or the signed bytes | **Gate A** |
| `jobs.status`, `jobs.failure_reason`, contribution category, aggregate delta | derived from `outcome` and `failure_reason` | **Gate A** and TV5 policy |
| `result_inbox.rejection_code` (`reject_candidate`) | carrier only; reproducing it needs a verification | question GA-6 |
| `verified_at`, `accepted_at` | one `clock_timestamp()` after the locks | TV3 note N2, `PROPOSED_FOR_ACK` |
| `terminal_at`, `released_at`, `processed_at`, `applied_at`, `updated_at` | database clock after the locks | question GA-9 |

### 3.2 Port steps and tests

Tests are in `backend/tests/test_finalization_repository_contract_postgres.py`.

| Contract rule | Source | Test |
|---|---|---|
| One commit: signed result, Job terminal, release, counter, Inbox `ACCEPTED`, contribution, aggregate | `B-IF-07` | `test_one_commit_writes_the_whole_finalization` |
| Aggregate only for `SUCCESS` / `WORKER_FAULT`; `JOB_FAULT` leaves `updated_at` | D-11, D-12, DB-R02, `P2B-DRT-19` | `test_an_existing_aggregate_moves_only_for_a_scored_category`, `test_two_jobs_of_one_worker_both_reach_the_aggregate` |
| Deadline applies to the stored `received_at` only; equality is late | `B-IF-07` (P1-02) | `test_only_the_stored_received_at…`, `test_a_row_stored_at_or_after_the_deadline…` |
| Replay, terminal Job, existing contribution, settled row: no second effect | `B-IF-07`, stale verdict | four tests under "exactly once" |
| Concurrent finalizers, earliest eligible wins | `B-IF-05`, `P2B-DRT-07` | `test_two_concurrent_finalizers_commit_one_effect` |
| `PrecedingPending`, invalid first and valid second | `B-IF-05`, `P2B-DRT-20` | `test_an_earlier_pending_row_must_be_settled_first` |
| `reject_candidate`: settles one row, replay, terminal Job, binding mismatch | `B-IF-05` | three rejection tests |
| Identity, hash and signed-part recheck, `BINDING_MISMATCH` | `B-IF-07`, `P2B-DRT-21`, `-23` | `test_a_carrier_that_differs_from_the_locked_rows…` |
| Modified signed values and swapped code: zero effect | Gate A, `P2B-DRT-57` (5) | `test_gate_a_…`, `test_a_swapped_definitive_code_is_not_written` |
| Bound `PENDING` row with NULL `result_id` | `B-IF-07` item 9, `P2B-DRT-55` | `test_a_pending_row_without_result_id_is_never_settled` |
| All or nothing at each write | `P2B-DRT-10` | `test_a_failure_at_any_write_leaves_nothing_behind` |
| Lost `COMMIT` acknowledgement raises, no resend | `B-IF-07A` §4 | `test_a_lost_commit_acknowledgement…` |
| `PAUSED` Listing; retired key | `B-IF-07`, `P2B-DRT-12` | two tests |

The native-role privilege proof of the finalize write set already exists in #112 (`test_phase2_role_grants_postgres.py`) and is not repeated.

Not covered here: `deadline_fallback` and `reconcile_settlement` (P2B-15), discovery and trusted reads (P2B-13), ingress (P2B-12), post-terminal housekeeping (owner to confirm, IF-7), crash and restart (Gate B).

## 4. Proposed seam (not frozen)

`gpu_marketplace.repositories.finalization.FinalizationRepository(uow, max_bytes=, max_depth=)` with `finalize_one(job_id, verified)` and `reject_candidate(job_id, rejected)`. Outcomes are matched by the `B-IF-07` / `B-IF-05` names: `Finalized(job_id)`, `AlreadyTerminalNoop`, `AlreadyDecidedNoop`, `PrecedingPending(first_pending_cursor)`, `RejectedCandidate(reason)`, `Rejected`, `BindingMismatchNoop`, raised `CommitOutcomeUnknown(expected)`. Only `build_port` in `test_finalization_repository_support.py` names the module and constructor. The limits used in tests are the `PROPOSED_*` values and stay `PENDING_PARAMS`.

## 5. Actual results

Local, Windows host, disposable PostgreSQL 16.15 (`gpm-pg-test-p2b14`, loopback 55443, `db_safety.py` guards), native `gpm_manager_app` login for the port-side statements.

| Check | Result |
|---|---|
| Dependency pins and fixture tests (`test_finalization_repository.py`) | `PASS` 14. They prove nothing about `finalize_one` |
| Contract module, default run | `BLOCKED` 49 skipped |
| Contract module with `GPU_MARKETPLACE_P2B14_RED=1` | `RED`: 49 failed, all `ModuleNotFoundError` for the port module |
| New files with #112 grants, unit-of-work, verifier, receipt, trusted-snapshot and `test_manager_finalization.py` | `PASS` 626, 49 skipped (`BLOCKED`) |
| `pytest backend/tests tests` on the merged tree | `FAIL`: 3338 passed, 18 failed, 49 skipped (`BLOCKED`) |
| `git diff --check` | `PASS` |

The 18 failures are outside this task: 16 in `test_cd_delivery.py` (13) and `test_cd_final_remediation.py` (3), which need POSIX behaviour not available on this Windows host (for example `os.fchmod`), and the two browser end-to-end tests, run without `frontend/node_modules`. None was rerun elsewhere. All rows except `git diff --check` were rerun on tree `ec39d84` plus the files of this task, with the same counts.

The contract module is skipped while the port module is absent. **A skip there means `BLOCKED`, not `PASS`.** `GPU_MARKETPLACE_P2B14_RED=1` runs it and it fails.

Limits of the RED evidence: every case currently fails at the same place, the missing module. To check the fixtures and oracles, the module was replaced once, outside the repository, by a stub that writes nothing: 46 cases then failed on their assertions and 3 passed (the two late-row cases and the NULL `result_id` case assert only zero effect, so a no-op satisfies them). That run is a test-of-the-tests, not acceptance evidence.

`NOT_RUN`: every `P2B-DRT` acceptance for `finalize_one` and `reject_candidate`, crash and restart cases, saturation, CI, ruff (not installed in the locked environment).

## 6. Gate A questions for the lead (TV3 and TV5 input)

1. **GA-1 Mechanism.** (i) compare the carrier with the signed payload re-parsed from the locked bytes, or (ii) ignore the carrier values and persist the re-derived ones? TV2 proposal: both together: re-parse with the verifier's limits, require equality, persist the re-parsed values, write nothing on any difference. If only (ii) is chosen, is a modified carrier still required to have zero effect (the current tests say yes)?
2. **GA-2 Closed field list.** Is it exactly `schema_version`, `key_id`, `outcome`, `failure_reason`, `result_digest`, `finished_at_wire`, in addition to the identities and signed parts already fixed?
3. **GA-3 `key_id`.** `result_inbox` stores no `key_id`, so `B-IF-07`'s "equal to the persisted Inbox row" cannot be met literally. Confirm: derive it from the locked bytes and require the `(worker_id, key_id)` row, retired or not.
4. **GA-4 Mismatch answer.** Is a differing signed value `RejectedCandidate(BINDING_MISMATCH)`? What does the port return or raise when the locked bytes no longer parse or the extractor fails (an invariant break, never a verdict)?
5. **GA-5 Signature attestation residual.** Under V-OUT the recheck cannot tell an honest carrier from one forged in process for a row whose signature is invalid. Confirm this is an accepted trusted-code residual, or say that the signature must be checked again inside the UoW (V-IN, an L2 change).
6. **GA-6 `reject_candidate`.** Is it inside Gate A, and may it be coded before `finalize_one`? `P2E-VERDICT-CONTRACT-01` expects no write for a code "the locked recheck does not reproduce", but `B-IF-05` rechecks only identities, hash and state. Which is binding, and if the code must be reproduced, may the pure verifier run inside that UoW with a key read?
7. **GA-7 Scoring policy.** Who supplies the mapping of `(outcome, failure_reason)` to Job status, category and counter delta: a TV5 pure typed function, or the `Phase_2E_v1.8.md` table implemented by TV2? Where is the TV5 policy and typed-port ACK that #66 comment 7341337690 lists as a prerequisite, or does the lead record a delegated decision?
8. **GA-8 Signed claims.** Confirm `finished_at_wire` and `result_digest` are persisted verbatim, never compared with a deadline or a clock, and never with `simulation_references` (D-14).
9. **GA-9 Timestamps.** Confirm N2 (`verified_at = accepted_at`, one read after the locks). Do `terminal_at`, `released_at`, `processed_at`, `applied_at` and both `updated_at` use that same instant? TV2 proposes one instant.
10. **GA-10 Limits.** `max_bytes` / `max_depth` are `PENDING_PARAMS`. Confirm the port takes them as required arguments with the values ingress uses, and who approves them before runtime.

## 7. Interface questions (not Gate A)

1. **IF-1** Module, class and method names of §4.
2. **IF-2 Shared types with P2B-15 and P2B-13.** The uncommitted P2B-15 draft defines `CommitOutcomeUnknown(expected, sqlstate)`, `FinalizeExpectation`, `RejectExpectation`, `AlreadyTerminalNoop` and a `PendingCursor` named tuple `(received_at, inbox_id)` in `repositories/deadline_fallback.py`; the P2B-13 draft uses a `(received_at, id)` tuple as cursor. P2B-14 should not define a second copy; its proposal is to import the P2B-15 types. Confirm the owning module. The test unpacks a tuple, which both drafts satisfy.
3. **IF-3** `finalize_one` on a `REJECTED` row while the Job is `RUNNING`: `AlreadyTerminalNoop` or `AlreadyDecidedNoop` (the signature lists only the former)?
4. **IF-4** Answer for a stored row with `received_at >= hard_deadline_at`: `BINDING_MISMATCH`, another typed outcome, or a fault?
5. **IF-5** A bound `PENDING` row with NULL `result_id`: returned outcome or raised fault, and which type?
6. **IF-6** `B-IF-07` says an existing contribution gives `AlreadyTerminalNoop`; on a `RUNNING` Job `B-IF-07A` §4 classes the same graph `G-INVALID`. Should the port escalate there instead of a silent no-op? The same question applies to a `RUNNING` Job without an `ACTIVE` allocation.
7. **IF-7** Which slice writes the `NOT_SELECTED` / `ALREADY_TERMINAL` housekeeping, P2B-13 or P2B-14? Neither draft seen on this date contains it; P2B-15 states it is not in that slice.

## 8. Remaining blockers

| Blocker | Effect |
|---|---|
| Gate A open | no `finalize_one` code |
| TV5 policy and typed-port ACK not recorded | no scoring code |
| #112 and #113 not landed; P2B-12 / P2B-13 ports not landed | no landing of an adapter |
| Gate B open | no recovery, re-drive or runtime code |
| `max_bytes`, `max_depth`, timeouts `PENDING_PARAMS` | no runtime values |

## 9. Draft PR body

Title: `test(db): prepare TX-FINALIZE contract tests, blocked on Gate A (TV2-P2B-14)`
State: Draft / hold. Base: the #113 branch. Depends on #113 `1dff8e1`, #112 `da30aea`, `main` `7abbfe3`. The diff against the base also shows #112.

> ## Task
> TV2-P2B-14 preparation under `DEC-PHASE2-BATCH-CODE-01 / TV2` and `DEC-P2B-PARALLEL-DELIVERY-01`. Change class L2 proposed. `finalize_one` is **not** implemented: Gate A is open.
>
> ## Changes
> Tests and one handoff note only. No production code, migration, grant, schema, runtime wiring or numeric default.
> - Dependency pins: a modified verified receipt still satisfies every identity, hash and signed-part check; `result_inbox` stores none of the carried verdict values or `key_id`.
> - 49 contract cases for `finalize_one` and `reject_candidate` on real PostgreSQL under the native Manager login. They are skipped as `BLOCKED` while the port module is absent; the skip is not a pass. The module, class and method names are proposals.
>
> ## Verification
> See `docs/development/handoffs/phase2/TV2_P2B14_FINALIZE_PREP.md` §5. Every `finalize_one` acceptance is `NOT_RUN`.
>
> ## Needed from the lead
> Gate A questions GA-1..GA-10 and interface questions IF-1..IF-7 in that note.
>
> No self-approval, no merge. Two independent human L2 reviews are required.
