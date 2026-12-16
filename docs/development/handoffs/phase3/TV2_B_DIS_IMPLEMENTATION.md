# TV2 B-DIS implementation (`TX-OPEN-DISPUTE`, `TX-RESOLVE-DISPUTE`)

Delivery ID `B-DIS` (tracker #189, B2, I, L2; legacy IDs `B02A`, `B02B`, `B03A`). Schema is `B-DIS-SCHEMA`
(`0016_dispute_schema`, accepted; see `TV2_B_DIS_SCHEMA.md`). **Status: written, not verified.** CI on the exact head is
the only test run; nothing was executed locally. No migration is part of this change.

## 1. What is implemented now

| Piece | Path | Notes |
|---|---|---|
| Pure policy | `backend/src/gpu_marketplace/disputes/policy.py` | filing decision, half-open window, single net reputation delta |
| Filing port types | `.../disputes/filing_ports.py` | request, `Filed`, `FilingRefused`, `DisputeFiling` |
| Resolution port types | `.../disputes/resolution_ports.py` | `ProtectedVerdict(Port)`, `Resolution`, `DisputeResolution` |
| Filing transaction | `.../repositories/dispute_filing.py` | API login, Listing, Job, trusted instant after the lock, one `INSERT` |
| Resolution transaction | `.../repositories/dispute_resolution.py` | Manager login, Worker lock shared, fence, locks, verdict, correction once |

Window: `terminal_at <= now < terminal_at + 168 hours`, closed at the cutoff. This is the same interval as
`DISPUTE_WINDOW` and `filing_window_open` in `settlement/policy.py` (PR #290, read only). One difference: that function
raises when `now < terminal_at`; `window_open` here returns `False`. Both give the same answer for every instant at or
after `terminal_at`. `jobs/retention_policy.py` (PR #287) has no filing window; it uses the 552 hour expiry and takes the
Dispute only as a hold. After #290 and #287 land, the settlement module could import `window_open` so the window exists
once; that is for their owner, not done here.

Filing order (database design 9.5 C): unlocked locator, Listing lock, Job lock, locator recheck, `clock_timestamp()` in a
later statement, facts, pure decision, one `INSERT`. A requester that does not own the Job ends at the locator without
taking a lock and gets the same `JOB_NOT_FOUND` as an unknown Job. Refusals are `JOB_NOT_FOUND`, `NOT_ELIGIBLE`
(not terminal, cancelled, no accepted receipt, which includes `SYSTEM_FAULT`), `ALREADY_FILED`, `WINDOW_CLOSED`; they map
to the contract's 404/409 codes in the later route (Q5). `UNIQUE (disputes.job_id)` stays the backstop.

Resolution order (9.5 C, fence delta 3.4.1): locator, Worker lock shared, fence in a later statement, Listing, Job,
Dispute locks with the locator rechecked, verdict, then for a mismatch the contribution row and the aggregate row, one
correction (`correction_version 0 -> 1`), the single net delta, `RESOLVED`, close an existing marker, one `COMMIT`.
A held Worker leaves the Dispute `OPEN` and writes nothing. A replay is a committed no-op.

Review round R291 (TV1, head `ad188496`) changed four things:

- **R291-01.** `window_open` normalizes both instants to UTC before it adds 168 hours, so a zone with daylight saving
  time cannot move the cutoff; naive values are still refused. The `INSERT` now returns the stored `filed_at` and the
  same window is checked on it; a stored instant outside `[terminal_at, terminal_at + 168h)` abandons (rolls back) the
  transaction with `WINDOW_CLOSED`. The API still holds no privilege on `filed_at` and none is added: no caller value, no
  new grant. The decision instant and the stored evidence can therefore no longer disagree about the cutoff.
- **R291-02.** The resolver checks that the Dispute is due after it holds the locks: `next_retry_at IS NULL` (first
  attempt, due immediately) or not after the database clock. A Dispute that is not due returns `NOT_DUE` and neither asks
  for a verdict nor writes. A refused verdict now records `resolution_attempts + 1` and the next instant of the 900 second grid (section 7) in
  the same transaction and commits it (no verdict-dependent write precedes it), and that update is itself guarded by
  the due condition. Concurrent callers serialize on the Dispute lock and the later ones see `NOT_DUE`; a replay after an
  unknown `COMMIT` is either the first scheduling or `NOT_DUE`. The due time can move at most once per 900 seconds, so there
  is no burst and no unbounded postponement.
- **R291-03.** The returned subject is compared with the asked subject for a `Refused` as well as for a verdict; any other
  subject raises `DependencyUnavailable` and schedules nothing.
- **R291-04.** See 5.6: executed direct-role negatives and a COMMIT-time two-way invariant.

Second round (TV1, head `d1beee5b`): the retry moves on the 900 second grid shared with #287 (section 7) and an
unknown-COMMIT regression pins no duplicate attempt and no postponement; the four expected failures are now executed
negatives against deferred constraint triggers (5.6); the Manager Dispute reads are consolidated with #287 and #290 (5.7);
the real provider stays an explicit dependency (section 6). Merged with `main` at `0025_provider_registrations` (B04B-P, #295).

Native tests (real `gpm_api_app` and `gpm_manager_app` logins, lock-state waits and thread barriers, no sleeps):
`test_dispute_open_postgres.py` (owner, stranger, ineligible Jobs, window inside and outside, duplicate, simultaneous
filings, clock sampled after the Job lock, missing grant fails closed, wrong login) and
`test_dispute_resolution_postgres.py` (REJECTED, five UPHELD category pairs including zero delta, replay, unknown id,
refused verdict, held Worker, simultaneous resolutions, verdict computed with no lock held, hold set while the verdict is computed, resolved-first, changed subject, unavailable provider, missing
grants fail closed). `test_dispute_policy.py` is the pure suite (`API-DSP-02` boundary, delta table).

The native tests apply the grants of section 5 inside the disposable database. A green run proves the transactions work
with exactly those grants. It does not prove the grants are accepted, installed or safe.

## 2. What waits

| Waits for | What is blocked | Where it is recorded |
|---|---|---|
| C-COMPARE (TV3) | the real verdict capability and its oracle isolation; tests use an in-process fake | `test_dispute_pending_dependencies.py::protected_verdict_adapter`, Q3 |
| G3 of section 5 | the grants; native upgrade, downgrade and negative-role tests of a real revision | `...::granted_schema_at_head` |
| Manager resolver loop | claiming OPEN Disputes by `next_retry_at`, 15 minute cadence, escalation | `...::adjudication_retry_driver`, Q2 |
| Public route | `POST /api/v1/jobs/{job_id}/dispute`, validation, error mapping | `...::public_filing_route`, Q5 |
| B-SETTLE | settlement reading the effective category and Dispute state; obligations after `UPHELD` | `...::settlement_obligation_after_upheld` |
| B-CLEAN | marker writer and monitor, post-resolution cleanup within 3600 seconds | `...::post_resolution_cleanup_within_3600s`, Q6 |
| B-ADMIT | nothing in code: no B-DIS statement reads an admission table. Only the migration order below | `...::funded_admission_ordering` |

Every placeholder is a skip (`NOT_RUN`), never a pass.

## 3. Open questions

1. **Q1, resolver identity.** The transaction runs as `gpm_manager_app` because no new role or login is allowed and
   `gpm_adjudicator_app` is unapproved. Confirm, or approve the adjudicator role (TV1, TV3).
2. **Q2, adjudication retry clock.** Direction from TV1: durable `next_retry_at`, first attempt due immediately, one due
   attempt per 900 seconds. The resolver treats `NULL` as due, so existing and new rows need no bulk mutation and Part B of
   section 5 stays optional. Remaining choice for TV1: set the default (Part B) or keep `NULL` meaning due.
3. **Q3, port shape.** `DisputeComparisonPort` returns `MATCH` or `MISMATCH` only. A correction needs the category of the
   protected reference, which the net delta uses. `ProtectedVerdictPort` adds exactly that category on `MISMATCH` and
   nothing else. Accept it, or extend `Compared` (TV3).
4. **Q4, `filed_at`.** The API holds no privilege on `filed_at`. The decision sample and the stored default differ by
   microseconds, so the stored value is now checked against the same window and a disagreement rolls back (R291-01). No
   grant is needed. A grant of `INSERT (filed_at)` with the sampled instant is the alternative; it widens the API and is not
   proposed.
5. **Q5, route and audit.** The cancel transaction appends an audit event; filing here appends none. Whether filing and
   resolution need audit events, and the mapping of the four refusals to `404 JOB_NOT_FOUND` and `409
   DISPUTE_NOT_ELIGIBLE`, `DISPUTE_ALREADY_EXISTS`, `DISPUTE_WINDOW_CLOSED` (TV1, TV5).
6. **Q6, marker closing.** Design 9.5 C closes an existing retention exception inside the resolution transaction, and this
   change does that. B-CLEAN's post-resolution bound would then read `disputes.resolved_at`, not the marker (TV1, B-CLEAN).
7. **Q7, verdict call placement (closed by DEC-P3-BDIS-COMPARE-CALL-05, option A).** The verdict port is called BEFORE
   the domain locks, outside every unit of work, with an identity-only `DisputeSubject(dispute_id, job_id, result_id)` read
   unlocked. The resolver then takes the canonical Worker, Listing, Job, Dispute locks and rechecks the locator, the signed
   result identity, OPEN status, due time and hold; a changed subject discards the verdict and fails closed, a `RESOLVED`
   Dispute stays an immutable no-op, and a refusal or provider failure writes no resolution or correction. Several callers
   can hold a verdict for one Dispute; the Dispute lock lets one decide.
   Open for TV3: `ProtectedVerdict` carries no evidence version, so the protected evidence identity/version and its
   freshness cannot be revalidated under the locks. That needs a typed TV3 seam; until then it is not claimed.
   The optional cleanup `report` now goes to both the read and the write unit of work, so a sink may see two reports per
   resolve call. The tests use an in-process fake; R291-03 (real provider, isolation, redaction) stays NOT_RUN.

## 4. Migration lane

## 4. Migration lane (G3 implemented, `DEC-P3-BDIS-G3-01`)

The order of the migration lane is D-LIST `0024`, then B04B-P, B-ADMIT, B-SETTLE, then B-DIS. The revision is
`backend/migrations/versions/0026_dispute_authority.py` with `down_revision = 0025_provider_registrations`, the accepted single head
today. **The id and the parent are provisional**: if another revision lands first, TV2 re-parents this one against the new single
head and keeps only the privileges still missing from it. Applying it to a deployed database is not authorized and this is not
G4 activation.

What the revision does (written, not verified until CI is green on the exact head):

* Preflight, exact parent, one approved head, predecessor verification (the `0024` guards on `gpu_listings` and `escrow_intents`
  are part of the expected state), `LOCK TABLE` with a 10 s `lock_timeout`, grants, readback, then the four functions and four
  triggers (`REVOKE ALL ... FROM PUBLIC`), and a second readback that judges the guards.
* The four guard bodies are byte for byte the reviewed candidate; `rollout_readiness.AUTHORITY_FINGERPRINTS` pins their SHA-256,
  the trigger types (BEFORE UPDATE row, deferred AFTER UPDATE row), the `WHEN` predicate of `trg_disputes_check_resolution`,
  `SECURITY INVOKER`, `search_path = pg_catalog`, no `PUBLIC EXECUTE`, owner equal to the table owner. A further trigger on a
  guarded table is `UNEXPECTED_TRIGGER`.
* No `next_retry_at` default and no backfill: `NULL` stays first due.
* Downgrade: preflight, then drop exactly the four triggers and four functions and revoke exactly the four grants. Inherited
  grants and every stored Dispute, correction, aggregate and marker row stay.
* The native tests of this branch run at head; nothing applies candidate grants or guards any more. Fail-closed tests revoke the
  grants as the owner. `test_dispute_authority_migration_postgres.py` covers upgrade, effective ACL delta, guard definitions,
  downgrade with data, readiness drift and the offline refusal.
* Still `NOT_RUN` / hold: the real C-COMPARE verdict (R291-03) and the placeholders of `test_dispute_pending_dependencies.py`.

Sections 5.1 to 5.7 below describe the candidate this revision implements; where they mention a `next_retry_at` default, that part
was dropped by the G3 decision.

## 5. G3 candidate: grants and one default (complete, self-contained)

Grants only, in the shape of `0018_signed_result_read_grants`. No new role, no new login, no new table, no `DELETE`, nothing
on `simulation_references`, nothing for `gpm_purge_rw`.

### 5.1 Exact SQL (upgrade)

```sql
-- Part A: grants
GRANT SELECT (result_id) ON public.signed_results TO gpm_api_rw;
GRANT SELECT (id, job_id, signed_result_id, status, decision, resolved_at, next_retry_at, resolution_attempts)
    ON public.disputes TO gpm_manager_rw;
GRANT UPDATE (status, decision, resolved_at, decision_reason, next_retry_at, resolution_attempts)
    ON public.disputes TO gpm_manager_rw;
GRANT UPDATE (effective_category, correction_version, corrected_by_dispute_id, updated_at)
    ON public.job_reputation_contributions TO gpm_manager_rw;

-- Part B: only if Q2 is answered with a default (optional)
ALTER TABLE public.disputes ALTER COLUMN next_retry_at SET DEFAULT clock_timestamp();
```

Downgrade, in reverse order:

```sql
ALTER TABLE public.disputes ALTER COLUMN next_retry_at DROP DEFAULT;   -- only if Part B was applied
REVOKE UPDATE (effective_category, correction_version, corrected_by_dispute_id, updated_at)
    ON public.job_reputation_contributions FROM gpm_manager_rw;
REVOKE UPDATE (status, decision, resolved_at, decision_reason, next_retry_at, resolution_attempts)
    ON public.disputes FROM gpm_manager_rw;
REVOKE SELECT (id, job_id, signed_result_id, status, decision, resolved_at, next_retry_at, resolution_attempts)
    ON public.disputes FROM gpm_manager_rw;
REVOKE SELECT (result_id) ON public.signed_results FROM gpm_api_rw;
```

### 5.2 Grant matrix (what the revision adds)

| Group | Privilege | Table | Columns | Used by |
|---|---|---|---|---|
| `gpm_api_rw` | SELECT | `signed_results` | `result_id` (`job_id` is already granted by `0017`) | filing: the receipt id |
| `gpm_manager_rw` | SELECT | `disputes` | `id, job_id, signed_result_id, status, decision, resolved_at, next_retry_at, resolution_attempts` | locator, row lock, replay, due check, retention monitor |
| `gpm_manager_rw` | UPDATE | `disputes` | `status, decision, resolved_at, decision_reason, next_retry_at, resolution_attempts` | resolution, retry, `FOR UPDATE` |
| `gpm_manager_rw` | UPDATE | `job_reputation_contributions` | `effective_category, correction_version, corrected_by_dispute_id, updated_at` | the correction, `FOR UPDATE` |

Already held and relied on (checked against `0007`, `0013`, `0016`): Manager `SELECT` on `jobs`, `gpu_listings`,
`workers (id, security_hold)`, `job_reputation_contributions`, `worker_reputation_aggregates`; `UPDATE` on
`gpu_listings (allocated_gpu_count)` and the aggregate counters (row locks); `UPDATE` on `retention_exceptions`
progress columns. API `INSERT` on four `disputes` columns, `SELECT` on `jobs` and `UPDATE` on `jobs (status, terminal_at)`
and `gpu_listings` (row locks). A column `UPDATE` grant also allows `FOR UPDATE`, which the locks need.

Not granted, on purpose: Manager `INSERT` or `DELETE` on `disputes`; `UPDATE` of `reason`, `filed_at`, identity columns
(the `0016` guard refuses them anyway); `UPDATE` of `initial_category`, `worker_id`, `applied_at`; anything on
`signed_results` beyond reads; anything on `simulation_references`.

### 5.3 Readiness pins

- Add the new id to `APPROVED_HEADS` of every ancestor revision file that lists approved heads (`0016` to the last one at
  G3), and to `APPROVED_DESCENDANT_REVISIONS` in `common/rollout_readiness.py`.
- The probe's expected matrix for the descendant gains the four grants above exactly (same shape as `0018`).
- The Phase 2 pin stays `0015_job_purge`. The `0016` guards, constraints and foreign keys stay judged as they are.
- Preconditions of the revision, all fail closed: exact parent revision, one approved head, the parent's grants exactly as
  the parent leaves them, the three guard functions and triggers of `0016` present, and Part B's column default absent
  before it is set. Read the grants and the default back before commit.

### 5.4 Downgrade rule

Refuse unless the parent's preflight passes. The revokes remove only what the upgrade added. `DROP DEFAULT` runs only when
the column default equals the pinned text. A deployment with a `RESOLVED` Dispute loses no data by the downgrade: the
rows, the correction and the aggregate stay; only the right to write them again goes.

### 5.5 Tests the G3 revision must carry

Native upgrade and downgrade with exact grant readback; the matrix above exactly; then negative-role tests:
API cannot `SELECT` `next_retry_at`, `resolution_attempts`, `signed_results` columns other than the four it holds, or
`UPDATE` any Dispute; Manager cannot `INSERT` or `DELETE` a Dispute, cannot read `reason`, `filed_at` or any column of
`simulation_references`, cannot `UPDATE` `initial_category`, `worker_id` or `applied_at`; the purge group is unchanged;
the `0016` guards still refuse identity changes and a second resolution; rollout readiness accepts the new head and
rejects a drifted grant; the tests of this change then run against the real revision instead of the in-test grants.

### 5.6 Authority proof for correction and resolution (R291-04)

What a direct writer holding the candidate Manager grants can and cannot do, proven by
`test_dispute_resolution_authority_postgres.py` (real `gpm_manager_app` login, owner-applied candidate grants AND guards).
Every case is an executed negative; there are no expected failures.

| Invariant | Enforced by | Test |
|---|---|---|
| Dispute identity, `reason`, `filed_at` unchanged by the Manager | no `UPDATE` grant (`42501`); `0016` guard as second line | `test_direct_manager_statement_is_refused` |
| No Dispute delete, no receipt write | no `DELETE` / `UPDATE` grant (`42501`) | same |
| `RESOLVED` has a decision and `resolved_at`; `OPEN` has neither | `ck_disputes_state` (`23514`) | same |
| A `RESOLVED` Dispute never changes again | `0016` guard `dispute_resolved_immutable` | `test_a_resolved_dispute_is_immutable_even_for_the_manager` |
| Correction version is 0 or 1; the naming Dispute exists, same Job | CHECKs and composite foreign key of `0016` (second line behind the row guard) | `test_a_correction_cannot_name_the_dispute_of_another_job` |
| A correction is written once, only while its Dispute is `OPEN`, never changed or undone; **its net lifetime delta is applied by the same statement** | NEW row guard (`BEFORE UPDATE`), which also updates the Worker aggregate and refuses a missing aggregate row | `test_a_corrected_contribution_cannot_change_again`, `test_a_correction_cannot_be_undone`, `test_a_correction_cannot_be_committed_after_the_dispute_is_rejected` |
| A correction commits only with the same Dispute `RESOLVED` as `UPHELD` | NEW deferred constraint trigger on `job_reputation_contributions` (checked at `COMMIT`) | `test_a_correction_that_is_never_resolved_is_refused_at_commit` |
| `UPHELD` commits only with exactly its correction; `REJECTED` commits with none | NEW deferred constraint trigger on `disputes` (checked at `COMMIT`) | `test_upheld_without_its_correction_is_refused_at_commit`, `test_rejected_with_a_correction_is_refused_at_commit` |
| The canonical transaction is not refused | n/a | `test_the_canonical_pair_in_one_transaction_commits` and every resolution test |
| No additional or wrong aggregate delta in a resolution transaction: the aggregate row is written once per transaction (by the correction, also for a zero delta); a second write before or after it is refused | NEW aggregate row guard `BEFORE UPDATE`: the old version was written by this transaction exactly when its writer (`OLD.xmin`, a subtransaction id inside a SAVEPOINT, completed to `xid8`) is `in progress` per `pg_xact_status`; an id comparison with `pg_current_xact_id()` would be bypassable by a SAVEPOINT. Finalization writes one aggregate row once per transaction and still commits: the real finalization tests re-run under the guards in `test_dispute_guards_finalization_postgres.py`, plus the synthetic `test_one_aggregate_write_per_transaction_leaves_finalization_alone`; no full-history recount is assumed | `test_an_additional_aggregate_write_in_the_resolution_transaction_is_refused` (extra non-negative delta after, before, and next to a zero-delta correction), `test_savepoint_scopes_do_not_hide_an_additional_aggregate_write` (released savepoints, both orders, one savepoint, mixed top-level), `test_a_rolled_back_write_does_not_count_and_the_canonical_pair_still_commits` (rollback and retry) |
| An existing retention marker is CLOSED in the same transaction as the resolution, for UPHELD and REJECTED; none is fabricated | NEW check in `fn_disputes_check_resolution` (`dispute_resolved_with_open_marker`, at COMMIT) | `test_resolution_with_an_open_marker_is_refused_at_commit`, `test_rejected_with_its_marker_closed_commits_and_touches_no_reputation`, `test_a_resolution_without_a_marker_needs_none`, `test_the_adapter_closes_the_marker_atomically_and_its_replay_is_a_noop`, canonical pair asserts CLOSED |
| The correction's net delta is applied exactly once, with no stale or double aggregate | the row guard applies it inside the correction statement; a correction exists once, so a second delta is impossible; the adapter re-reads the aggregate and fails closed unless it is exactly `before + delta` | `test_the_canonical_pair_commits_with_exactly_its_net_delta` (five category pairs incl. zero), `test_a_replayed_or_repeated_correction_cannot_apply_a_second_delta`, `test_a_correction_without_an_aggregate_row_is_refused_whole`, `test_aggregate_equals_the_recount_...`, replays in `test_replay_is_a_noop` |
| Full rollback of decision, correction, aggregate and marker | one transaction | `test_a_fault_after_the_correction_rolls_the_whole_resolution_back` |
| Manager reads no `reason`, `decision_reason`, `client_id`, `filed_at` of a Dispute | column-level `SELECT` | `test_the_manager_reads_only_the_lifecycle_columns_of_a_dispute` |

The aggregate has no new writer: the guard runs `SECURITY INVOKER` with the Manager's existing `UPDATE` grant of `0007` (counters and `updated_at`). The boundary is per correction, not a full-history recount, so retained or purged contributions are not assumed. A direct Manager `UPDATE` of the aggregate counters outside a correction is the existing finalization writer and is not changed or widened here. No oracle access is widened and no grant is
added by the guards (they run `SECURITY INVOKER` and read only columns the Manager already holds).

The guards (candidate, the same G3 revision; applied by the test fixture, installed nowhere). Exact SQL is
`CANDIDATE_G3_GUARDS` in `backend/tests/dispute_pg_support.py`: four functions and four triggers. The row guard also carries the net aggregate delta (R291-04, third round); the resolver no longer issues a delta statement of its own.

| Trigger | Table | Timing | Raises |
|---|---|---|---|
| `trg_job_reputation_contributions_guard_update` | `job_reputation_contributions` | `BEFORE UPDATE` row | `contribution_correction_immutable`, `contribution_correction_without_open_dispute`, `contribution_correction_without_aggregate` |
| `trg_job_reputation_contributions_check_correction` | `job_reputation_contributions` | `AFTER UPDATE`, `DEFERRABLE INITIALLY DEFERRED` | `contribution_correction_without_upheld_dispute` |
| `trg_worker_reputation_aggregates_guard_update` | `worker_reputation_aggregates` | `BEFORE UPDATE` row | `aggregate_second_write_in_transaction` |
| `trg_disputes_check_resolution` | `disputes` | `AFTER UPDATE`, `DEFERRABLE INITIALLY DEFERRED`, `WHEN (OLD.status = 'OPEN' AND NEW.status = 'RESOLVED')` | `dispute_upheld_without_correction`, `dispute_rejected_with_correction`, `dispute_resolved_with_open_marker` |

All raise `integrity_constraint_violation` (`23000`) with the trigger as `CONSTRAINT`. The canonical order (correct while
`OPEN`, then resolve) satisfies the row guard at statement time and both deferred checks at `COMMIT`. Downgrade drops the four
triggers then the four functions. The aggregate guard is the one place that reads a system column of a trigger row (`OLD.xmin`) and calls `pg_xact_status`; both need no privilege and no grant, and it is the part to challenge first at G3 review. A top-level-only comparison was replaced after TV1 pointed out the SAVEPOINT bypass. Remaining stated limit: two aggregate writes of the same row in ONE transaction are refused for every Manager writer, which matches finalization (one job, one write) and must be re-confirmed when B-SETTLE or a batch writer is added. The readiness probe and exact-grant readback gain the three function and trigger names
(`SECURITY INVOKER`, `search_path = pg_catalog`, no `PUBLIC` `EXECUTE`, `tgenabled = 'O'`, deferrable flags). TV1 decides
whether the guards are wanted; the grants of 5.1 are the same with or without them, but without them the invariant is
adapter discipline only, which R291-04 does not accept.

### 5.7 Cumulative Manager Dispute reads (consolidation with #287 and #290)

| Source | Manager read of `disputes` |
|---|---|
| #290 B-SETTLE (lands before B-DIS in the order) | `id, job_id, status, decision` |
| #287 B-CLEAN monitor | `id, job_id, status, resolved_at, next_retry_at` |
| #291 B-DIS resolver and guards | `id, job_id, signed_result_id, status, decision, resolved_at, next_retry_at, resolution_attempts` |

The union is exactly the B-DIS list; `client_id` was dropped because nothing reads it. B-DIS is the lifecycle owner, so it
carries `resolved_at`, and the separate `GRANT SELECT (resolved_at)` of #287 becomes redundant. If B-SETTLE lands first the
B-DIS statement is the delta `SELECT (signed_result_id, resolved_at, next_retry_at, resolution_attempts)`; its downgrade
revokes only that delta. I cannot edit #287 or #290: TV1 and the owners of those two candidates must drop the overlapping
grant and the overlapping revoke, or the revision order must make one the parent. The contribution correction columns #290
lists as NEW for `SELECT` are already readable by the Manager under the table-level read of `0007` (the native resolution tests
read `correction_version` as the Manager); this change asks for no further read of them.

## 6. Integration state of the protected verdict (R291-03)

Not proven here, by design: the real C-COMPARE provider. TV2-owned tests that exist are against an in-process fake, and they
are labelled as such. The contract the adapter must meet is: `ProtectedVerdictPort.verdict(subject)` returns a
`ProtectedVerdict` or `Refused` whose `subject` equals the one asked for (checked by the resolver for both); `MISMATCH`
carries only the category needed for the correction, never the reference, seed or digest; the call is a database read with no
network and no nested independent locking unit of work while the Listing, Job and Dispute locks are held; the adapter needs
no additional oracle grant for the Manager. Cases that need the real provider stay `NOT_RUN` in
`test_dispute_pending_dependencies.py::protected_verdict_adapter`.

## 7. Retry ownership (R291-02)

The due time is owned by `disputes.next_retry_at`. `TX-RESOLVE-DISPUTE` is the only writer after a refusal and moves it
along the 900 second grid of `policy.next_retry_due`, which is the grid `jobs.retention_policy.adjudication_retry_plan` of #287
uses (successive instants of the previous due time, a bounded catch-up, no `now + 900 s` slide). A driver that claims due
Disputes (not in this change, `adjudication_retry_driver` placeholder) calls the resolver; it must not write `next_retry_at`
itself, so there is one schedule and no competing one. The native tests pin SQL to the pure function.
