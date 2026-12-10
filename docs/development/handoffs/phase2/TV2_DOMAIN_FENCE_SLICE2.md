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

### A lost COMMIT of the held closure (R191-01)

`reconcile_settlement` refuses a `ClosureExpectation`; the closure is confirmed against the slot, and `T2` is not sent again. `read_fence` shows which case it is, and `acknowledge` rechecks identity, version, state, `closed_as`, owner and the effect predicates under the locks.

| What is durable | Slot read | `acknowledge` |
|---|---|---|
| the closure | `CLOSED` `NO_EFFECT` with this operation, closure version and owner | `FenceAcknowledged` for the owner; `FenceHeld(CLOSED)` and no write for another instance |
| nothing | `OPEN` at the intent version | `FenceHeld(OPEN)`, no write. `OPEN` is not proof of a rollback: tighten with `mark_unresolved(COMMIT_UNKNOWN)`, after which `FenceHeld(UNRESOLVED)` |

This is the existing Gate B behaviour (v0.3 sections 3.1 and 3.3); the slice changes no ownership rule.

## Ingress around the hold (FEN-DB-11, R191-02)

Ingress is unchanged by this slice: not fenced, no Worker lock. The evidence is in `backend/tests/test_domain_fence_ingress_postgres.py`, native API login for ingress and native Manager login for settlement and discovery:

- an on-time receipt is stored `PENDING` with the set committed first, with the setter still open (ingress does not wait for it) and with ingress first;
- after the hold, `open_intent` answers `SecurityHeld` for `FINALIZE` and `FALLBACK`, discovery does not offer the row, and the row, the slot and the Job graph stay;
- past the deadline a new receipt is `LATE` and stored nowhere, a replay of the retained one is `ExactDuplicate`, and `hard_deadline_at` is unchanged.

A `T2` whose intent was opened before the hold is covered by `test_a_held_worker_gets_no_settlement_effect[finalize_one]`, which keeps the `PENDING` row untouched. The HTTP callback route is not exercised here.

`acknowledge`, `close_rolled_back` and `mark_unresolved` move only the slot. They take no Worker lock, so a setter does not make them wait. `reconcile_settlement`, `fallback_hint`, `read_fence`, `fence_report` and `iter_eligible_inbox` are reads and are unchanged.

## Precedence

TV3 accepted it with notes (PR #191, comment 7521542695, on head `6fa9c8f`). The hold is the answer where the call would otherwise go on. These come first and keep their codes:

- a consistent terminal Job: `AlreadyTerminalNoop` (`T1` and both `T2`);
- slot answers: `FenceLost`, `FenceHeld`, `IntentAlreadyOpen`, `IntentAlreadyClosed`, `OperationIdReused`, `HousekeepingDeferred`;
- `RejectionProvenanceBlocked`, `HousekeepingNotTerminal`, `HousekeepingNoWork`;
- the graph invariant faults checked before the fence, and the binding check of `finalize_one` on `verified.job_id`.

These are not reached for a held Worker: the candidate answers of `T1` and `finalize_one` (`RejectedCandidate`, `AlreadyDecidedNoop`, `PrecedingPending`) and, in the fallback, `NotYetDue` and `ContinueCandidateScan`. The candidate-level invariant faults of `T1` and `finalize_one` (such as `PENDING_ROW_WITHOUT_RESULT_ID`, `SETTLED_ROW_INVALID` and the signed-evidence faults) are not reached either. Terminal housekeeping checks its pending rows before the fence.

The deadline fallback differs from `T1` and `finalize_one` in one place: it reads the fence before its full `RUNNING` graph check, after only requiring an attempt and a deadline. A held Worker with an incoherent `RUNNING` graph therefore gets `SecurityHeld` with a `NO_EFFECT` closure instead of `GRAPH_INVALID`. The acknowledgement rechecks the graph and tightens the slot to `UNRESOLVED` when it is incoherent; no business row is written. This follows from the code and TV3's local probe; no committed test pins it.

The GA-6 `reject_candidate` row of delta section 3.2 is not part of this slice: `reject_candidate` and a `REJECT` intent still raise `RejectionProvenanceBlocked`, held or not.

## For the consumer (Agent C)

`SecurityHeld` is new in `IntentOutcome` and `HousekeepingOutcome`, and appears as `NoEffectClosed.outcome` after a `T2`. Treat it like the other hold: stop work for that Job, no busy retry, raise an alert. After a `T2`, still acknowledge the closure. No Manager code on this branch calls these ports.

## Discovery

A hint only. Held Workers are filtered in the query, so they cannot fill a page. An uncommitted hold is not seen and nothing waits for it. As in slice 1, rows and statements are bounded, while the scan cost grows with the number of held rows and only `statement_timeout` caps it.

## Evidence

`backend/tests/test_domain_fence_settlement_postgres.py`, native Manager login and the reserved provisioning login for the setter: held and unrelated Workers on all four calls, closure and acknowledgement, another owner instance, precedence, slot housekeeping under an exclusive Worker lock, lost COMMIT answer, statement order, changed locator, unreadable fence, both commit orders, a new engine, and discovery. Before the change 39 failed and 8 passed; the 8 pin behaviour that already held. One precedence test was added afterwards. With the change: 48 passed.

Added after the TV1 review (R191-01, R191-02), tests and this note only: the lost-closure test became two, for a durable and a never-committed closure, and the ingress file has 4 tests. They pin behaviour that already held, so they passed at once. To show they can fail, each of these was broken in turn and restored: the owner check of `acknowledge`, its refusal of a mismatched slot, ingress taking the Worker lock, the `T1` fence, and the late check. The matching tests failed every time. Afterwards, on Windows, the two fence files together with the settlement fence repository, deadline fallback fence and ingress provider files: 134 passed, none skipped.

Regression on Windows over the 26 test files that exercise the changed modules: 1159 passed, 5 skipped, 58 xfailed. The xfails are the strict GA-6 markers (`RejectionProvenanceBlocked`). Of the skips, 3 are `NOT_RUN` because this cluster has `max_prepared_transactions = 0`, and 2 are covered by the matrix test. The full suite on the exact head belongs to the Linux run in the PR.

Not run, not claimed: the Manager's handling of the new answer, cross-path stress (slice 4), a deployed smoke.

## Open

1. **TV3:** `FEN-SEC` for settlement is partial and nothing is accepted; ingress through the Manager and cross-path stress are `NOT_RUN`.
2. **Agent C:** map `SecurityHeld`. A nested `NoEffectClosed(SecurityHeld)` still needs its acknowledgement. The alert must not depend on `SecurityHeld` alone: an unknown `COMMIT` raises with a `ClosureExpectation` that does not say the Worker is held, and after a tightening later `T1` calls answer `FenceHeld`.
3. Slice 3: Outbox claims, repair and suppression.
