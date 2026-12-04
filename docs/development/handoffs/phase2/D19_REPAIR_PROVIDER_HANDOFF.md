# D-19 Repair Provider handoff

**Scope:** isolated PostgreSQL provider for the TV1 accepted `DEC-P2-D19-PORT-01` in PR #143 comment 7372707971. This is provider verification only; it does not activate the Manager runtime, resolve Gate A/B, or choose production values.

## Provider API

Source: `backend/src/gpu_marketplace/repositories/outbox_repair.py`.

```python
PostgresOutboxRepair(
    unit_of_work: PostgresUnitOfWork,
    *,
    owner: str,
    lease: timedelta,
    repair_budget: int,
    test_clock: FixedTestClock | None = None,
)

claim_repair_resend(job_id, *, report: UowCleanupReportSink)
    -> RepairClaimed | RepairNoop | RepairClaimCommitUnknown

reconcile_repair_claim(uncertain: RepairClaimCommitUnknown, *, report)
    -> RepairReconciled

finish_repair_resend(event_id, observed_repair_version, owner, next_repair_at, *, report)
    -> RepairFinished | StaleRepairNoop | RepairFinishCommitUnknown
```

`owner`, `lease` and `repair_budget` are required. No production parameter defaults are selected. `report` is the one-shot operation capability issued by the Manager admission owner and must be passed to every UoW, including reconciliation. The provider performs no HTTP.

`finish_repair_resend` propagates `DependencyUnavailable`; in particular, a finish lock timeout (`55P03`) is an unavailable dependency, not a `StaleRepairNoop`. `StaleRepairNoop` is reserved for a completed CAS that matched zero rows. A failed cleanup-report handoff raises `RepairCleanupReportDeliveryError` with the operation identity and SQLSTATE when available. This is fail-closed: a report failure never returns a dispatch-authorizing claim or grants permission to send HTTP. No repair result other than a known committed `RepairClaimed` can authorize the consumer's dispatch step; unknown COMMIT, report failure, dependency failure and no-op outcomes cannot.

`RepairClaimed` contains the committed existing `event_id`, `attempt_id`, owner/version/count/lease, persisted hard deadline, and detached payload read from `execution_outbox`. It contains no new Job/Attempt/Event identity. `RepairClaimCommitUnknown` is identity-only and has no payload. `reconcile_repair_claim` is a fresh read-only query returning only durable identity/lease state; `durable=True` is not send authorization. No resend may follow an unknown claim COMMIT.

## Invariants

- Every claim/finish takes locks in `Listing → Job → Outbox` order after an unlocked locator read. It never takes a Worker advisory lock and does no network work under locks.
- The row must remain `ACKED`; Job must be `RUNNING`. It refuses an accepted receipt or an on-time pending receipt, requires `now >= finish_due_at + 10 s`, and requires `now < hard_deadline_at` from the persisted Attempt. A PAUSED Listing does not cancel repair of a RUNNING attempt.
- Claim increments repair version and count by one and stores owner/lease; finish uses the exact event/state/owner/version/lease/count/next-at CAS and does not reset either counter. Normal state, lease, delivery attempt, ACK timestamp, payload, identities, Attempt deadlines, Allocations, results and aggregate fields are not written.
- Unknown claim COMMIT returns no payload and only supports read-only reconciliation. A claim `55P03` lock timeout is `RepairNoop(LOCK_BUSY)`; a finish `55P03` propagates as `DependencyUnavailable`, distinct from stale CAS. Cleanup-report failure is fail-closed for claim, finish and reconciliation; it preserves available operation identity/SQLSTATE and cannot authorize HTTP. No blind retry is implemented.
- Alembic revision `0009_outbox_repair_fence` descends from `0008_manager_revision_read`. It adds five repair columns, named checks, a constrained `BEFORE UPDATE` guard, and Manager group UPDATE grants on those five columns only; API receives none. Downgrade refuses while durable repair state exists.

## Tests and consumer seam

Native Manager-role tests are in `backend/tests/test_outbox_repair_postgres.py`; they use deterministic `FixedTestClock`, PostgreSQL transactions and explicit barriers. Each test anchors its fixed timeline to the disposable database clock and retimes the seeded Attempt deadlines plus its immutable dispatch-payload deadline fields together. Job and Allocation rows stay untouched so existing lifecycle guards remain exercised. This keeps the repair trigger's `clock_timestamp()` lease check and the injected test clock in one timeline, including on hosts whose date is later than the shared historical fixture. The provider expects the caller to submit the whole synchronous operation through `ManagerResourceAdmission.submit_db` with the matching cleanup report sink.

Agent C may wire the provider only after its isolated landing and the existing gates permit composition. TV4 may call the typed claim/finish API through the D-IF-05 adapter while preserving TV5's same-attempt callback replay behavior from #153/#154. This PR does not wire either runtime.
