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
A held Worker leaves the Dispute `OPEN` and writes nothing. A refused verdict rolls back and a new short transaction
records `resolution_attempts + 1` and `next_retry_at = now + 15 minutes`. A replay is a committed no-op.

Native tests (real `gpm_api_app` and `gpm_manager_app` logins, lock-state waits and thread barriers, no sleeps):
`test_dispute_open_postgres.py` (owner, stranger, ineligible Jobs, window inside and outside, duplicate, simultaneous
filings, clock sampled after the Job lock, missing grant fails closed, wrong login) and
`test_dispute_resolution_postgres.py` (REJECTED, five UPHELD category pairs including zero delta, replay, unknown id,
refused verdict, held Worker, simultaneous resolutions, hold writer waiting on the resolver's shared lock, missing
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
2. **Q2, adjudication retry clock.** Design 9.5 C inserts `next_retry_at = t`. The API holds no `INSERT` on that column
   (`0016`). Part B of section 5 gives it a database default. Without it the filing leaves `NULL`, and the resolver loop
   must treat `NULL` as due (TV1).
3. **Q3, port shape.** `DisputeComparisonPort` returns `MATCH` or `MISMATCH` only. A correction needs the category of the
   protected reference, which the net delta uses. `ProtectedVerdictPort` adds exactly that category on `MISMATCH` and
   nothing else. Accept it, or extend `Compared` (TV3).
4. **Q4, `filed_at`.** The window is decided at the sampled instant `t`; the insert stamps `filed_at` by its column
   default a few microseconds later, because the API holds no privilege on that column. Accept, or grant `INSERT
   (filed_at)` and pass `t` (TV1).
5. **Q5, route and audit.** The cancel transaction appends an audit event; filing here appends none. Whether filing and
   resolution need audit events, and the mapping of the four refusals to `404 JOB_NOT_FOUND` and `409
   DISPUTE_NOT_ELIGIBLE`, `DISPUTE_ALREADY_EXISTS`, `DISPUTE_WINDOW_CLOSED` (TV1, TV5).
6. **Q6, marker closing.** Design 9.5 C closes an existing retention exception inside the resolution transaction, and this
   change does that. B-CLEAN's post-resolution bound would then read `disputes.resolved_at`, not the marker (TV1, B-CLEAN).
7. **Q7, verdict in the transaction.** The verdict port is called while the Listing, Job and Dispute locks are held. That
   is safe only while it is a database read with no network call. Confirm the C-COMPARE adapter stays that way (TV3).

## 4. Migration lane

The order of the grants revision is D-LIST `0024`, then B04B-P, B-ADMIT, B-SETTLE, then B-DIS. **No number is chosen here.**
The provisional id is `PROVISIONAL_b_dis_open_resolve_grants`; the number and the `down_revision` are assigned at G3.

## 5. G3 candidate: grants and one default (complete, self-contained)

Grants only, in the shape of `0018_signed_result_read_grants`. No new role, no new login, no new table, no `DELETE`, nothing
on `simulation_references`, nothing for `gpm_purge_rw`.

### 5.1 Exact SQL (upgrade)

```sql
-- Part A: grants
GRANT SELECT (result_id) ON public.signed_results TO gpm_api_rw;
GRANT SELECT (id, job_id, signed_result_id, client_id, status, decision, next_retry_at, resolution_attempts)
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
REVOKE SELECT (id, job_id, signed_result_id, client_id, status, decision, next_retry_at, resolution_attempts)
    ON public.disputes FROM gpm_manager_rw;
REVOKE SELECT (result_id) ON public.signed_results FROM gpm_api_rw;
```

### 5.2 Grant matrix (what the revision adds)

| Group | Privilege | Table | Columns | Used by |
|---|---|---|---|---|
| `gpm_api_rw` | SELECT | `signed_results` | `result_id` (`job_id` is already granted by `0017`) | filing: the receipt id |
| `gpm_manager_rw` | SELECT | `disputes` | `id, job_id, signed_result_id, client_id, status, decision, next_retry_at, resolution_attempts` | locator, row lock, replay |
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
