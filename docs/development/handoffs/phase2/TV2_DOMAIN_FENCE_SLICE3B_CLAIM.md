# TV2 Worker incident fence, slice 3b: first and retry Outbox claim

**Owner:** TV2 · **Coordination:** Agent C (Manager consumer, PR #111), TV3 (semantics, `FEN-SEC`) · **Date:** 2026-12-09
**Authorization:** `DEC-P2B-DOMAIN-FENCE-CLOSEOUT-18` (Issue #159 comment 7504173416) and `DEC-P2A-OUTBOX-FENCE-OWNERSHIP-01` (PR #111 comment 7519126168).
**Contract:** `TV3_INCIDENT_FENCE_DELTA.md` sections 3.2 and 3.3; shape stated in PR #111 comment 7527464311.
**Base:** `main` `55c1f0b`, after slices 1, 2 and 3a.
**Status:** persistence code and native tests on a disposable PostgreSQL. The unfenced `OutboxDelivery.claim_one` was removed in a follow-up PR, after the Manager switched (#111). No migration, grant, runtime wiring or activation.

## What changed

All in `repositories/outbox_delivery.py`:

- `locate_due(report, *, after, bound) -> DueEventBatch`: one read-only unit of work. Due rows (`PENDING` and due, or `CLAIMED` with an expired lease) of unheld Workers, keyset order `(next_retry_at, event_id)`, no wrap, nothing locked. Types `DueEvent`, `DueEventCursor`.
- `claim_candidate(candidate, report) -> FencedClaim | ClaimSkipped`: one write unit of work for exactly the hinted row.
- `OutboxDelivery.claim_one` kept its behaviour in this slice, sharing the due predicate and the lease write with the new call.

## `claim_candidate`

Order: Worker lock shared, that row `FOR UPDATE SKIP LOCKED` with the due predicate, binding recheck (attempt, Job, Worker), fence in a later statement, then suppress or claim.

| Case | Answer | Written |
|---|---|---|
| row locked, not due, settled, or binding differs | `ClaimSkipped(NOT_DUE_OR_TAKEN)`, also when held | nothing |
| Worker lock not had within `lock_timeout_ms` (`55P03`) | `ClaimSkipped(NOT_DUE_OR_TAKEN)` | nothing |
| Worker held | `ClaimSkipped(SECURITY_HOLD)` | nothing, also when a suppression would be due |
| Job not `RUNNING` or hard deadline reached | `ClaimSkipped(SUPPRESSED)` | the row `EXHAUSTED` |
| otherwise | `FencedClaim` | the lease |

`FencedClaim` is the only answer that allows a send, and only after a known `COMMIT`. `ClaimCommitUnknown`, `ClaimCleanupFault` and `DependencyUnavailable` allow none. An unreadable fence raises and writes nothing.

## For the consumer (Agent C)

- Each call takes its own one-shot sink.
- Unlike `claim_one`, both new calls raise `ClaimCleanupFault` when the sink raises, whatever was written. The shared unit of work only logs that, so the check is here, as in the repair claim.
- The `55P03` answer is a proposal awaiting your confirmation.
- Settlement (`settle`) is outside the fence: a claim committed before the hold is still recorded.
- Done: the Manager switched in #111 and `OutboxDelivery.claim_one` is removed. `ManagerOutboxClaimOwner.claim_one` is the Manager scanner and stays.

## Discovery

A hint only. Held Workers are filtered in the query, so they cannot fill a page, and an uncommitted hold is not seen. As in the other slices, rows are bounded while the scan cost grows with the number of held rows and only `statement_timeout` caps it. No new index: the existing partial index `ix_execution_outbox_due` has the two ordering columns; the query plan was not examined.

## Evidence

`backend/tests/test_domain_fence_outbox_claim_postgres.py`, native Manager login, reserved provisioning login for the setter: hint order, ties and paging, held filtering, claim and suppression on first, retry and lease takeover, held and unrelated Workers, precedence, stale bindings, statement order, unreadable fence, unknown `COMMIT` for claim and suppression, unclean and refused reports, both commit orders with the exact blocker, busy lock, settlement while held, a new engine, and both calls as `submit_db` operations. 54 passed.

The file was written first and failed at import. The refused-report cases were seen failing before their check existed. To show the others can fail, these were broken in turn and restored: the fence read, the Worker lock, the held filter, the binding recheck, the due recheck, `exhausted_prefix`, the cursor comparison, the report check and the `55P03` mapping. A matching test failed each time.

A temporary probe, not committed, ran `ManagerOutboxClaimOwner` from PR #111 at `4ae3260` against this provider with a page of 2: three claims in due order, one suppression, the held row untouched. It exercises neither HTTP nor the managed executor.

Regression on Windows: the 19 test files that touch the Outbox adapters, the Manager's Outbox tests and the fence files: 826 passed, none skipped. The full suite on the exact head belongs to the Linux run in the PR.

Not run, not claimed: the Manager's loop under load, `FEN-DB-10` as a whole, cross-path stress (slice 4), a deployed smoke.

## Open

1. **Agent C:** confirm the `55P03` answer; switch to the two calls; map `SECURITY_HOLD` (alert, no busy retry). The two consumer observations in PR #111 comment 7527464311 are open.
2. **TV3:** confirm the precedence above; `FEN-SEC` for the claim.
3. **TV2:** ~~remove `claim_one` after the switch; slice 4.~~ Slice 4 merged (#202). `claim_one` removed in a follow-up PR.
