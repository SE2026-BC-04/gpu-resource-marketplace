# TV2 B-CLEAN: retention policy, Dispute hold and cleanup result (first slice)

**Delivery:** B-CLEAN (`B03B`, `B06A`), owner TV2, L2. **Status:** draft, written and not verified until CI passes on the exact head. No migration, no grant, no route, no activation.
**DDL/ACL:** PROPOSED only (section 5), needs a scoped G3 decision before any migration.

## 1. Sources read

| Topic | Source |
|---|---|
| Delivery definition, dependencies (`B-DIS`, `B-SETTLE`, `B-STORE`), legacy IDs | `docs/architecture/phases/phase3-mvp/README.md` (table row `B-CLEAN`, dependency table, `B03B`, `B06A`) |
| Acceptance wording | `docs/architecture/phases/phase3-mvp/DEFINITION_OF_DONE.md` (TV2 block: retention 23 days and OPEN hold, lifetime reputation unchanged by purge, coordinated DB and S3 restore) |
| TV2 working mode | `docs/architecture/phases/phase3-mvp/handoff/TV2.md` |
| Retention rules and holds | `docs/architecture/decisions/ADR-006-dispute-retention.md` and its two addenda; `docs/non-functional-requirements.md` NFR-D02 to D08 and the retention edge case |
| Purge provider, matrix, outcomes | `docs/development/handoffs/phase2/TV2_PURGE_PROVIDER.md`, `TV2_PURGE_HOLD_PLAN.md`; code in `backend/src/gpu_marketplace/jobs/purge_ports.py`, `repositories/job_purge.py`, `manager/job_purge_runtime.py`; `0004` (552 hour guard), `0013`, `0015` |
| Dispute schema and hold | `docs/development/handoffs/phase3/TV2_B_DIS_SCHEMA.md`, `backend/migrations/versions/0016_dispute_schema.py`, `backend/src/gpu_marketplace/domain/disputes.py`, `backend/tests/test_dispute_purge_postgres.py` |
| Storage lifecycle | `docs/development/handoffs/phase3/B-STORE_attachment_port_PROPOSED.md` (cleanup uses its own port and credential), `0019_storage_schema`, `repositories/storage.py` |
| Backup and restore | NFR section 5 (backups are not an MVP feature; any backup needs an expiry policy), `NORMATIVE_DELTA_C_ABI.md` (backup coverage and tombstone lifetime not decided), Phase 3 README (G5 encrypted coordinated restore), `quality-attributes.md` `DAT-02/03`, `DAT-EX-01..06` |

## 2. What already exists on `main`

The Job purge itself is not new: a least-privilege provider, its closed outcomes, the Manager scan and the OPEN Dispute hold by the database delete guard (`trg_disputes_guard_delete`, reported as `GUARD_REFUSED` at the first revision of this PR, as `DISPUTE_HELD` since revision 2, section 8) are all landed and tested.

## 3. What this slice adds

| Item | Where |
|---|---|
| One written, pure statement of the retention rules and figures: 552 hours half-open expiry, hold precedence (security hold, terminal, settlement, allocation, expiry, OPEN Dispute), cleanup deadline (`max(expiry, resolved_at, last hold ceased) + 3600s`), retention-exception marker deadlines (warning at +3600s, CRITICAL at +86400s, once each, close on resolution), adjudication retry schedule (+900s on the due instant, not on `now`) | `backend/src/gpu_marketplace/jobs/retention_policy.py` |
| Typed, sanitized cleanup result: every `PurgeOutcome` maps to a closed category plus an alert flag; an unknown outcome fails closed; the sweep summary holds fixed keys and integers only | same module (`classify`, `SweepSummary`) |
| Pure tests, including a check that the policy, the provider, the discovery query and `0004` state the same 552 hours | `backend/tests/test_retention_policy.py` |
| Native differential test: the policy and the real purge login agree on an OPEN and a RESOLVED Dispute; the marker row is judged through its real columns | `backend/tests/test_retention_policy_postgres.py` (disposable cluster only, otherwise NOT_RUN) |
| Skipped placeholders that name the missing dependency | `backend/tests/test_retention_pending_dependencies.py` |

The policy is not wired into the Manager and the provider is not changed; the provider keeps repeating every check under its locks. The policy decides nothing about adjudication and releases no hold.

## 4. Dependencies and what is not done

| Not done | Blocked by |
|---|---|
| Marker writer and CRITICAL/WARNING monitor, 15 minute retry driver | Manager has no read of `disputes` (section 5), and `TX-RESOLVE-DISPUTE` from B-DIS |
| Cleanup within 3600s after a late resolution | B-DIS resolution transaction (`resolved_at` writer) |
| Hold for unfinished settlement/anchor obligations | B-SETTLE; only the Phase 2 settlement fence is checked today |
| Storage object cleanup, TEMP_JOB lifetime, DB and S3 restore | B-STORE cleanup port and scoped credential, an accepted TEMP_JOB lifetime, an accepted backup/restore procedure |
| Retention for Listing and escrow intent records | B-ADMIT, D-LIST, B04B-P; no accepted rule |
| Operational audit-log and unbound Inbox cleanup (NFR-D04) | not part of the Job purge; no owner named for this delivery |
| Scheduling parameters, pool budget, activation | `PENDING_PARAMS`, TV1 |

## 5. PROPOSED, needs scoped G3 (no migration written)

No accepted decision fixes these shapes, so no revision is added. Each option is a proposal for TV1 and TV3.

1. **Marker detection read.** `gpm_manager_rw` already has `SELECT`, `INSERT` and progress `UPDATE` on `retention_exceptions`. To find OPEN Disputes of expired Jobs it also needs `SELECT (id, job_id, status, resolved_at, next_retry_at)` on `disputes`. A narrower alternative is a security-definer view or function owned by the migration owner that returns only those columns; this adds an object and needs its own review. Either way the readiness probe and the grant tests of `0016` must be extended in the same revision.
2. **Typed `DISPUTE_HELD` refusal.** Cheapest option: the provider already receives the constraint name `trg_disputes_guard_delete`; mapping it to a new `PurgeRefusal.DISPUTE_HELD` needs no schema and no grant, only a change of the closed outcome set (TV3 owns those outcomes) and of `test_dispute_purge_postgres.py`. Alternative: grant the purge login `SELECT (job_id, status)` on `disputes`, which changes the tested exact matrix of `0015`. Recommended: the first.
3. **Restore rule (documentation only).** Eligibility derives from `terminal_at` and the database clock, and holds live in rows that restore with the database. A restored snapshot is therefore re-swept by the same idempotent purge; no restore-specific state exists. This is a statement of the current design, not an accepted procedure.

## 6. Open questions

For TV1 and TV3 unless noted.

1. Accept a distinct `DISPUTE_HELD` outcome (section 5.2)? **Answered by TV1 (Q1): yes, mapped from the Dispute delete guard, no purge privilege added. Implemented in revision 2.**
2. Which read gives the Manager the OPEN Disputes of expired Jobs (section 5.1), and does TV3 accept it?
3. NFR-D02 proposes an hourly cleanup within one hour of expiry; the Phase 2 purge document leaves scheduling to TV1. Which cadence and which Job order?
4. Backups are not an MVP feature (NFR section 5) while G5 requires an encrypted coordinated restore. What is the restore scope, what expiry policy covers a backup, and does a restore of a snapshot older than a purge, which brings purged Jobs back, count as acceptable until the next sweep?
5. TEMP_JOB and DURABLE_USER object lifetime, and the owner of the storage cleanup role (TV3).
6. Who owns cleanup of operational audit events and unbound Inbox rows (NFR-D04), if not B-CLEAN?

## 7. Evidence

Written, not run. Verification is the exact-head CI run. Native tests run only on the disposable cluster that passes `backend/tests/db_safety.py`; otherwise they are NOT_RUN and are never reported as passes. The placeholders are skips, not passes.

## 8. Revision 2: response to the TV1 review (PR #287, `e1d51f01`)

Written, not verified until CI passes on the exact head. Still HOLD until re-review; nothing here activates funded cleanup.

| Finding | Resolution | Regression |
|---|---|---|
| R287-01 UTC | Every instant is normalized to UTC before arithmetic; a naive datetime raises `ValueError` (arithmetic functions) or gives `INVALID_FACTS` (`evaluate_job`). 552 hours is elapsed time. | `test_the_retention_is_elapsed_time_across_a_dst_change` (New York, 2026-03-08 shift: wall-clock arithmetic would expire an hour early), `test_a_naive_or_wrong_type_clock_is_refused` |
| R287-02 strict facts | `JobRetentionFacts` is plain data judged by `facts_problem`: strict `bool` (no strings, no `0/1`), known job status, aware `terminal_at` exactly for terminal Jobs, Dispute status `OPEN`/`RESOLVED`, no Dispute on a live Job. Bad facts give `INVALID_FACTS`, no hold list and no marker obligation, and the reason code never echoes a value. | `test_untrusted_facts_keep_the_evidence_and_are_a_typed_anomaly` (17 cases) |
| R287-03 monitoring apart from purge | `independent_holds` reports every hold on its own and `marker_required` depends only on terminal, expired and OPEN Dispute. `evaluate_job` still reports the first refusal for the purge. | `test_independent_holds_are_each_reported`, `test_the_open_dispute_marker_is_owed_whatever_other_hold_refuses_the_purge` (security, settlement, allocation, unreadable fence) |
| R287-04 funded cleanup | Documented dependency and activation fence, section 9. Nothing implemented. | placeholder `funded_cleanup_obligations` (skipped, NOT_RUN) |
| R287-05 enum and retry burst | `classify` accepts only a real `PurgeRefusal` and fails closed otherwise. `adjudication_retry_plan` runs at most `max_burst` (default 1) attempts after a restart and resumes on the original 900 second grid. | `test_a_refusal_that_is_not_a_port_enum_fails_closed`, `test_the_retry_catch_up_is_bounded_and_stays_on_the_grid` |

**Q1 implemented.** `PurgeRefusal.DISPUTE_HELD` is added to the closed outcomes (`purge_ports.py`) and the provider maps only `trg_disputes_guard_delete` to it; `trg_jobs_guard_delete` stays `GUARD_REFUSED`; any other constraint stays `UNAVAILABLE`. No grant, no schema. The policy classifies it as `HELD` without an alert. `TV2_PURGE_PROVIDER.md` section 4 is the Phase 2 text and lists the earlier set; this section extends it. TV3 owns the closed outcomes and should confirm. Tests: `test_each_delete_guard_has_its_own_refusal` (no database) and the native `test_dispute_purge_postgres.py` updated to `DISPUTE_HELD`.

## 9. TV1 decisions Q2 to Q6 and what stays HOLD

| Decision | Status here |
|---|---|
| Q2 narrow Manager read of Dispute lifecycle columns, never reason, receipt or oracle; exact ACL needs G3 | Section 5.1 stays the proposal. Candidate columns are `id, job_id, status, resolved_at, next_retry_at` and nothing else. No migration until G3. |
| Q3 bounded, fair cleanup using the existing cursor; cadence meets the one hour SLO; no production budget chosen here | Existing `ManagerJobPurgeOwner` cursor is unchanged. No cadence chosen (`PENDING_PARAMS`, TV1 wiring). |
| Q4 coordinated encrypted DB/S3 backup and restore is Phase 3; restore in isolation, reconcile before activation, purged data never restored into a serving system | Design rule recorded (section 5.3 and here). No procedure, tooling or test yet: needs the B-STORE cleanup port, the TEMP_JOB lifetime and the encryption-key decision. Placeholder `storage_cleanup_and_db_s3_restore`. |
| Q5 TV2 storage cleanup persistence; TV1 Maintenance wiring; TV3 credential/ACL; lifetimes `PENDING_PARAMS` | Not started: the storage cleanup port needs a scoped credential and ACL decision (TV3) first. |
| Q6 TV2 prepares audit cleanup and unbound Inbox cleanup; audit TTL 23 days | Not started: placeholder `audit_and_unbound_inbox_cleanup`. Needs its own table/grant proposal before code. |

Activation fences, all unchanged and all closed: no funded cleanup (R287-04 requires settlement/obligation preservation, no attachment pin release on expiry alone, no unbounded receipt hold for an unfinished anchor, minimal durable D15 obligation kept, lifetime reputation unchanged); no migration or grant; no Manager wiring; no restore into a serving system.
