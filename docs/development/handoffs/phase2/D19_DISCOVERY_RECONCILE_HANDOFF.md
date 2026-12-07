# D-19 repair discovery and finish reconciliation handoff

**Scope:** TV2's two database pieces of `DEC-P2-D19-CLOSEOUT-01` (TV1, PR #111 comment 7408659144): D02 discovery and D03 read-only reconciliation of an unknown finish COMMIT. Both extend the provider merged in #158 ([D19_REPAIR_PROVIDER_HANDOFF.md](D19_REPAIR_PROVIDER_HANDOFF.md)). No migration, grant, table, service or queue is added. Nothing mounts or polls this; D-19 runtime activation and production budgets stay held.

**Dependency:** the discovery batch and cursor contract is TV4's `backend/src/gpu_marketplace/manager/repair_discovery_ports.py` from Draft PR #164 (HEAD `53c91584b4cbfaba3e21670231be249584ca9abe`). This change uses that file unchanged and cannot land before it.

## Provider API

Source: `backend/src/gpu_marketplace/repositories/outbox_repair.py`, on the existing `PostgresOutboxRepair`, so discovery and claim share one `repair_budget` and one clock.

```python
discover_due_repairs(*, cursor: UUID | None, max_jobs: int, report: UowCleanupReportSink)
    -> RepairDiscoveryBatch

reconcile_repair_finish(expected: RepairFinishExpectation, *, report)
    -> RepairFinishReconciled

RepairFinishExpectation(event_id, attempt_id, owner, repair_version, repair_count, next_repair_at)
RepairFinishExpectation.from_claim(claim: RepairClaimed, next_repair_at)
```

## Discovery (D02)

- One read-only `READ COMMITTED` unit of work as the native Manager login. One database instant serves both keyset segments: `job_id > cursor` ascending, then `job_id <= cursor` for the remaining capacity. At most `max_jobs` hints, no `OFFSET`, no row lock, no `SKIP LOCKED`.
- Eligibility equals the claim's: `RUNNING` Job, `ACKED` Outbox, `finish_due_at + 10 s <= now < hard_deadline_at`, `repair_count < repair_budget`, no unexpired repair lease, `repair_next_at` null or due, no `ACCEPTED` receipt, no `PENDING` receipt received before the hard deadline, and no retained `signed_results` row. A `PAUSED` Listing does not exclude. The receipt predicate is now one SQL fragment used by both the claim and discovery.
- Bad `cursor` or `max_jobs` raises `ValueError`, and a missing sink raises `TypeError`, before a Session is opened; such a call publishes no report.
- A failed read raises `DependencyUnavailable`; a failed cleanup-report handoff raises `RepairCleanupReportDeliveryError` (identity fields are `None`, SQLSTATE kept when known). Neither returns a partial batch, and the consumer keeps its cursor.
- A hint grants nothing. It may be stale by the time of the claim; the claim decides again under `Listing → Job → Outbox` locks. A hint whose claim is still uncommitted stays visible, and the second claimer gets `LOCK_BUSY`.
- No index was added. The query walks `RUNNING` Jobs in `job_id` order; its cost on a large data set is not measured.

## Finish reconciliation (D03)

The caller builds the expectation from the committed claim and the instant it passes to `finish_repair_resend`, and keeps it. `RepairFinishCommitUnknown` still carries only event, version and SQLSTATE.

| `observation` | Stored state | Meaning |
|---|---|---|
| `OBSERVED_FINISHED` | same attempt, version and count; owner and lease cleared; `repair_next_at` equals the intended value | the finished state is visible; not proof of which COMMIT wrote it |
| `NOT_CONFIRMED` | same attempt, version and count; the expected owner still holds the fence | not shown as finished; a COMMIT still in flight looks the same |
| `SUPERSEDED` | same attempt, newer `repair_version` | a later claim owns the fence; do not overwrite |
| `UNRESOLVED` | row missing, other attempt, anything else that does not match, or the read was unavailable (`sqlstate` set when known) | nothing is established |

No observation retries a finish, permits a resend or writes anything. A failed cleanup-report handoff raises `RepairCleanupReportDeliveryError` with event, attempt, version and SQLSTATE instead of returning an observation. TV1 owns the outcome handling.

## Open items for consumers and owners

- TV4: native consumer acceptance of discovery with this provider; both exception types above belong to "return no partial batch".
- TV1: 2-second polling, `max_jobs`, budget and lease values, outcome ownership, and the D04 mapping to `next_repair_at`. `finish_repair_resend` does not itself check that `next_repair_at` stays within the hard deadline; that bound is the caller's.
- D-19 numeric budgets stay `PENDING_PARAMS`; only explicit test values appear here.

## Tests

- `backend/tests/test_outbox_repair_discovery_postgres.py`: cursor and wrap, empty and bound, inspected-prefix fairness, eligibility compared with the claim, one read-only transaction without row locks, stale hints against receipt, claim and finalization, native Manager identity, read and cleanup-report failures.
- `backend/tests/test_outbox_repair_finish_reconcile_postgres.py`: committed, lost response, lost COMMIT, rolled back, uncommitted, superseded, unresolved variants, unavailable, wrong identity, report failure.
