# A05A Manager supervision handoff

Status: isolated preparation only. A-BASE remains PARTIAL; this handoff does
not authorize production composition, funded work, runtime activation, or G4.

## Reused owners

A-SUP extends the Phase 2 `ManagerSupervisor`, `AdmissionManagerComposition`,
`ManagerResourceAdmission`, `BoundedExecutor`, and
`SupervisorExecutorLifecycle`. The Phase 2 required groups and four Phase 2
resource lanes remain the default. The Phase 2 `TEST_PROFILE` does not enable
Phase 3 groups or lanes, and this change selects no production resource values.

The typed optional groups are `Phase3ManagerGroup.RELAYER`, `.INDEXER`, and
`.STORAGE_MAINTENANCE`. A Phase 3 composition must supply all three runner
factories, all three explicitly budgeted `Phase3ResourceLane` values, and an
explicit drain observation budget. Each Phase 3 lane owns a distinct bounded
executor; reservations are validated against actual worker capacity. Omitted
groups are reported as `NOT_CONFIGURED`; incomplete Phase 3 configuration is
refused before runner factories execute. Direct `ManagerSupervisor` callers
must explicitly require the complete Phase 3 group set when supplying any
Phase 3 runner; partial required-group or runner sets are rejected. A Phase
2-only composition accepts exactly the Phase 2 resource lanes, while an
enabled Phase 3 composition requires all three Phase 3 lanes as well.

## Runner and operation contract

Factories have the shape
`Callable[[ManagerOwnedResources], GroupRunner]`; runners receive the existing
`ManagerGroupContext`. They must stop accepting claims when
`context.claims_allowed` is false, heartbeat only on useful progress, report
caught transient dependency faults, and let fatal configuration or ownership
faults escape. Fatal failure stops and drains peer runners. A transient
dependency fault marks that group `DEGRADED` while independent groups keep
running. Snapshots expose group lifecycle, dependency status, redacted fault
type, and progress without secrets.

Synchronous DB-free work uses `submit_phase3_non_db`; it reserves one executor
slot and one outstanding-operation entry and accepts no DB access. One complete
Manager UoW uses `submit_phase3_db`; it must publish the operation-scoped
cleanup report. Both require an exact `owner_identity`, submit through the
composition's one canonical admission owner, and deliver the typed completion
through its canonical outcome callback. A canceled waiter does not cancel the
worker or release capacity. Callers that also await the handle must deduplicate
by `operation_id`.

Outcome owners must reconcile unknown durable outcomes before reporting a
successful drain. Their drain runs while admission is open so reconciliation
can submit required work. Missing outcome resolution or DB cleanup prevents
safe disposal and is surfaced after accepted workers and executor pools are
drained. Worker completion alone is not DB cleanup evidence. No RPC, HTTP, or
storage adapter is introduced here; their timeouts and transport budgets stay
with the authorized provider owner, and network work must not run under a DB
lock.

## Shutdown meaning and evidence boundary

The injected drain budget bounds the Supervisor's shutdown observation. If it
expires, status is `INCOMPLETE`; runner and worker ownership remains retained
until actual cleanup completes. The supervisor does not detach tasks or claim
`CLEAN` while a runner is outstanding. A hard process kill is outside this
contract because it cannot establish durable outcome or cleanup.

The A-SUP tests exercise missing-composition refusal, partial setup cleanup,
bounded lane saturation and bypass rejection, canceled waiter ownership, late
typed outcome delivery, transient runner isolation, unresolved outcome and
cleanup failure, lifecycle ordering, and incomplete drain. These are isolated
composition tests; they do not satisfy native R11/S02 domain acceptance. R11
restart/recovery/fault scenarios and S02 real storage, ACL, quota, orphan,
restore, and outage scenarios remain owned by their domain integrations and
the A-BASE landing prerequisite.
