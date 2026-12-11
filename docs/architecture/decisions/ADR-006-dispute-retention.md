# ADR-006 — Evidence retention for unresolved disputes

**Status:** ACCEPTED  
**Decision date:** 2026-10-18  
**Scope:** Data lifecycle, Dispute Mock, Manager recovery, observability; no new user actor or GPU feature.  
**Sources:** `docs/requirements.md` v1.3; `docs/non-functional-requirements.md` v1.2 (NFR-D02/D06/D07/D08); `docs/architecture/quality-attributes.md` v0.12; FR-DP-01..03.

Phase 3 delta (TV1 authority-approved scope; overlay remains proposed until it lands on `main`): see [[NORMATIVE_DELTA_C_ABI.md](../phases/phase3-mvp/NORMATIVE_DELTA_C_ABI.md)]. Until landing, this document stays binding as written; after landing, the overlay prevails for Phase 3 only within its approved scope. Technical reviews, affected-owner confirmations and CI remain required.

## Context

A Client may submit at most one Dispute in `[terminal_at, terminal_at+7d)`. Normal detailed Job evidence becomes eligible for cleanup after `terminal_at+23d`. A valid, timely filed Dispute may remain OPEN at history expiry due to process crashes, database outages or adjudication bugs. Deleting required evidence would prevent correct oracle-based adjudication and potentially corrupt lifetime reputation.

## Decision (approved)

1. While such a Dispute is OPEN at the expiry boundary, atomically persist a durable retention-exception marker, detection time and reason; preserve the original signed receipt bytes, verifier public key/key ID, protected simulation reference, dispute and relevant Job/reputation attribution. **There is no fixed maximum hold**: required evidence stays until `RESOLVED`.
2. Admin-visible `WARNING` must be recorded no later than 3600 seconds after `detected_at`. When still OPEN at `detected_at+86400s`, severity becomes `CRITICAL` at its due evaluation. Escalation never implies automatic adjudication; Admin remains read-only for business actions.
3. Manager schedules deterministic adjudication retries on successive 900-second due instants while the Manager/DB are healthy; a restart must pick up overdue work using durable due timestamps. Retries are idempotent and never create a second Dispute decision or reputation effect. The policy does not assert that retries happened while the service was offline.
4. If a Dispute resolves after Job history expiry, finalize the decision and one effective reputation adjustment atomically; clean up now-expired linked evidence no later than 3600 seconds after `resolved_at` when services are healthy. If it resolves before expiry, preserve history until the normal expiry.
5. Do not extend unrelated operational audit-log TTLs; domain evidence retained under the exception must be independently sufficient for verification. Restrict sensitive oracle/key metadata access. No unconditional guarantee that every record is physically deleted at exactly 23 days is made.

## Rationale and consequences

- Preserves the ability to decide UPHELD/REJECTED from independently persisted ground truth and correct lifetime reputation.
- Trades a bounded retention duration for correctness and verifiability in exceptional failure cases. It can increase storage and privacy risk during a prolonged outage; expose an operational CRITICAL warning and investigate rather than silently purging or inventing a decision.
- The eventual physical design may use an exception row or equivalent durable metadata; the exact table/queue structure is deferred to Database Design.

## Deterministic verification

Existing approved `DAT-06`, `DAT-07` and `DAT-08` verify basic hold, release and crash handling. Proposed new checks `DAT-EX-01..06` in `quality-attributes.md` cover warning deadline, CRITICAL threshold, retries, restart recovery, post-resolution cleanup and lack of silent hard purge. **All tests are NOT_RUN** and the addendum cases still need test-design review. Record `detected_at`, due instants, Job/Dispute IDs and the resulting effective reputation counters in each test report.

## Non-goals

No automatic REJECTED/UPHELD fallback at a calendar deadline; no manual Admin arbitration in MVP; no retention extension for unrelated audit data; no claim of production-grade privacy/erasure compliance.

## Addendum — hold for an unfinished settlement fence (design direction, not implemented)

`DEC-P2B-GATE-B-MVP-ACCEPT-04` (PR #139 comment 7368885983). Besides the OPEN-Dispute hold, Job history is not purged while the Job's settlement fence is `OPEN`, `UNRESOLVED`, or `CLOSED` other than a finished terminal `COMMITTED` closure of `FINALIZE` or `FALLBACK` with a consistent graph. The whole evidence graph and the recovery records are kept and an alert is raised; only authorized recovery releases the hold. The 23-day rule, the OPEN-Dispute hold and audit-log TTLs are otherwise unchanged. All tests are `NOT_RUN`.

## Addendum — retention hold for a held Worker (accepted direction, not implemented)

`DEC-P2C-SECURITY-CLOSEOUT-03` Q2 (issue #159 comment 7430402200) and `DEC-P2C-FENCE-FINAL-04` (issue #159 comment 7432985035). While a Worker is under a security hold, no part of the evidence graph of any of its Jobs is purged, terminal Jobs included. This hold is independent of the OPEN-Dispute hold and of the settlement fence hold above; each is checked on its own. The cleanup transaction takes the Worker lock first and rechecks the hold in the same transaction that deletes; a read of the hold in the Job delete guard is added defense, not a replacement. It fails closed. A cleanup transaction that deletes a Job runs `READ COMMITTED` and refuses stronger isolation, to avoid a stale snapshot; it takes the Worker lock shared first and reads the hold in a later statement; the delete guard is defense in depth only; a hold that cannot be read fails closed (`DEC-P2B-GATEB-STEP4-10`, #176 R1, issue #159 comment 7441587406). Other Workers are still purged. It is not retroactive: evidence purged before the hold committed is not restored. Releasing the hold is not authorized. This addendum must be in place before any retention implementation lands. All tests are `NOT_RUN`.

`DEC-P2C-RETENTION-KEY-LIFECYCLE-09` (issue #159 comment 7439095721), D01 and D02:

- **Decision 4.** The security hold overrides its 3600-second post-resolution cleanup bound. While held, no part of any Job evidence graph is purged, terminal and resolved Jobs included. All retention holds are independent and are checked in the authoritative Worker-first transaction. For expired evidence the 3600-second obligation begins when the last applicable hold ceases and the evidence is otherwise eligible, while services are healthy. Ordinary unheld resolution keeps Decision 4. No retroactive restore, and no TTL extension for unrelated audit data or unbound Inbox rows.
- **`TX-RESOLVE-DISPUTE`.** Resolution is deferred for a held Worker: an `OPEN` Dispute stays `OPEN`, with no automatic `UPHELD` or `REJECTED`, no reputation adjustment and no purge; read-only monitoring and alerts continue. The Phase 3 resolution takes the Worker lock shared first, reads the hold in a later statement and rechecks the immutable locator under the domain locks; both commit orders must be tested. Earlier committed resolutions and effects remain evidence and are not reversed. This is design only and authorizes no Phase 3 implementation.

References only, no new decision. Migration `0013` (#176, landed on `main`) adds the three hold columns and extends `fn_jobs_guard_delete` to refuse any isolation other than `READ COMMITTED` and a Job of a held Worker, as defense in depth; it is schema only and no purge or cleanup path exists yet. `DEC-P2B-CLOSEOUT-15` (issue #159 comment 7461135961) chooses a dedicated least-privilege PostgreSQL purge identity for the Manager-coordinated cleanup, with no broad `DELETE` for `gpm_manager_rw`, no cluster owner as runtime login and no new service. It keeps `READ COMMITTED`, the Worker-first shared advisory lock, the authoritative fence read after the lock, the Listing, Job, attempt and domain lock order, the immutable locator, the 552-hour retention recheck, the retention exceptions and the settlement fence. An unknown `COMMIT` of a delete is settled by read-only reconciliation, never by a blind retry of the `DELETE`. The exact grant matrix of that identity needs TV1 acceptance before landing; nothing here grants or implements it. All tests remain `NOT_RUN`.
