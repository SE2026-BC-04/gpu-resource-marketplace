# TV2 Worker incident fence, slice 2: settlement paths and their discovery

**Owner:** TV2 · **Coordination:** TV3 (semantics, `FEN-SEC`), Agent C (Manager consumer) · **Date:** 2026-12-08
**Authorization:** `DEC-P2B-DOMAIN-FENCE-CLOSEOUT-18` (Issue #159 comment 7504173416).
**Contract:** `TV3_INCIDENT_FENCE_DELTA.md` section 3.2; plan `TV2_DOMAIN_FENCE_PREP.md` (PR #184).
**Base:** stacked on slice 1 (#187).
**Status:** persistence code and native tests on a disposable PostgreSQL. **A hold is not an incident hold yet:** the Outbox claims are not fenced (slice 3). No migration, grant, runtime wiring or activation.

## What changed

| Item | Where |
|---|---|
| New typed answer `SecurityHeld(job_id)` | `repositories/finalization_contract.py` |
| `T1` (`open_intent`) | `repositories/finalization_fence.py` |
| `T2` of a verified receipt and terminal housekeeping | `repositories/finalization.py` |
| `T2` of the deadline fallback | `repositories/deadline_fallback.py` |
| The three scans across Jobs leave out held Workers | `repositories/candidate_discovery.py` |

Lock order in all four calls: unlocked locator, Worker lock shared, Listing, Job and locator recheck, attempt slot, allocation, then the fence in its own statement before any write. A changed locator raises `SettlementInvariantBroken("WORKER_LOCATOR_CHANGED")`. An unreadable fence raises `DependencyUnavailable` and writes nothing.

## What a held Worker gets

| Call | Answer | Written |
|---|---|---|
| `open_intent` | `SecurityHeld` | nothing |
| `finalize_one` | `NoEffectClosed(outcome=SecurityHeld)` | only this intent's `NO_EFFECT` closure |
| `deadline_fallback` | `NoEffectClosed(outcome=SecurityHeld)`, also before the deadline | only this intent's `NO_EFFECT` closure |
| `settle_terminal_pending` | `SecurityHeld` | nothing |

Pending evidence, the allocation and the counters stay. The closure is acknowledged as any other, after its COMMIT is known; a lost COMMIT answer carries `ClosureExpectation`.

`acknowledge`, `close_rolled_back` and `mark_unresolved` move only the slot. They take no Worker lock, so a setter does not make them wait. `reconcile_settlement`, `fallback_hint`, `read_fence`, `fence_report` and `iter_eligible_inbox` are reads and are unchanged.

## Precedence, for TV3 to confirm

The hold is the answer where the call would otherwise go on. These come first and keep their codes:

- a consistent terminal Job: `AlreadyTerminalNoop` (`T1` and both `T2`);
- slot answers: `FenceLost`, `FenceHeld`, `IntentAlreadyOpen`, `IntentAlreadyClosed`, `OperationIdReused`, `HousekeepingDeferred`;
- `RejectionProvenanceBlocked`, `HousekeepingNotTerminal`, `HousekeepingNoWork`;
- the graph invariant faults checked before the fence, and the binding check of `finalize_one` on `verified.job_id`.

These are not reached for a held Worker: the candidate answers of `T1` and `finalize_one` (`RejectedCandidate`, `AlreadyDecidedNoop`, `PrecedingPending`) and, in the fallback, `NotYetDue` and `ContinueCandidateScan`.

## For the consumer (Agent C)

`SecurityHeld` is new in `IntentOutcome` and `HousekeepingOutcome`, and appears as `NoEffectClosed.outcome` after a `T2`. Treat it like the other hold: stop work for that Job, no busy retry, raise an alert. After a `T2`, still acknowledge the closure. No Manager code on this branch calls these ports.

## Discovery

A hint only. Held Workers are filtered in the query, so they cannot fill a page. An uncommitted hold is not seen and nothing waits for it. As in slice 1, rows and statements are bounded, while the scan cost grows with the number of held rows and only `statement_timeout` caps it.

## Evidence

`backend/tests/test_domain_fence_settlement_postgres.py`, native Manager login and the reserved provisioning login for the setter: held and unrelated Workers on all four calls, closure and acknowledgement, another owner instance, precedence, slot housekeeping under an exclusive Worker lock, lost COMMIT answer, statement order, changed locator, unreadable fence, both commit orders, a new engine, and discovery. Before the change 39 failed and 8 passed; the 8 pin behaviour that already held. One precedence test was added afterwards. With the change: 48 passed.

Regression on Windows over the 26 test files that exercise the changed modules: 1159 passed, 5 skipped, 58 xfailed. The xfails are the strict GA-6 markers (`RejectionProvenanceBlocked`). Of the skips, 3 are `NOT_RUN` because this cluster has `max_prepared_transactions = 0`, and 2 are covered by the matrix test. The full suite on the exact head belongs to the Linux run in the PR.

Not run, not claimed: the Manager's handling of the new answer, cross-path stress (slice 4), a deployed smoke.

## Open

1. **TV3:** confirm the precedence above; `FEN-SEC` for settlement.
2. **Agent C:** map `SecurityHeld`.
3. Slice 3: Outbox claims, repair and suppression.
