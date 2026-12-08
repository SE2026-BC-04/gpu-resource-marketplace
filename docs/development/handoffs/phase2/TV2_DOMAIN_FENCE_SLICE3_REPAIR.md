# TV2 Worker incident fence, slice 3a: D-19 repair claim and repair discovery

**Owner:** TV2 · **Coordination:** TV3 (semantics, `FEN-SEC`), Agent C (Manager consumer) · **Date:** 2026-12-08
**Authorization:** `DEC-P2B-DOMAIN-FENCE-CLOSEOUT-18` (Issue #159 comment 7504173416).
**Contract:** `TV3_INCIDENT_FENCE_DELTA.md` section 3.2; plan `TV2_DOMAIN_FENCE_PREP.md` (PR #184).
**Base:** stacked on slice 1 (#187). Independent of slice 2.
**Status:** persistence code and native tests on a disposable PostgreSQL. **A hold is not an incident hold yet:** the Outbox dispatch claim (`claim_one`: first send, retry, suppression) is not fenced. No migration, grant, runtime wiring or activation.

## Why this slice is split

`claim_repair_resend` is already one unit of work per candidate, so it is fenced without changing who owns the connection. `OutboxDelivery.claim_one` scans several candidates in one unit of work; taking the Worker lock first needs one checkout per candidate, which TV1 wants agreed with Agent C before the restructure. That part follows separately.

## What changed

All in `repositories/outbox_repair.py`.

- Claim order: unlocked locator, Worker lock shared, Listing, Job and locator recheck, Outbox row, the existing eligibility checks, then the fence in its own statement before the claim write.
- New `RepairNoopReason.SECURITY_HOLD`. Nothing is written, and no payload is returned, so nothing can be sent.
- A changed locator is `STALE`. A Worker lock not obtained in time is `LOCK_BUSY`, as for the row locks. An unreadable fence raises `DependencyUnavailable`.
- `discover_due_repairs` leaves out held Workers in the query. Order, cursor and wrap are those of the remaining Jobs.

## Precedence, for TV3 to confirm

The existing reasons that write nothing come first (not found, not acknowledged, not running, receipt present, not due, past deadline, live lease, backoff, budget). The hold is the answer where the claim would otherwise be taken.

## Not fenced

`finish_repair_resend` only releases a claim and records the next time; it sends nothing and takes no Worker lock. A claim committed before the hold was set is not recalled: the hold orders after it. The two reconciliations are reads.

## For the consumer (Agent C)

Map `SECURITY_HOLD`: no busy retry and an alert. No Manager code on this branch handles `RepairNoopReason`.

## Evidence

`backend/tests/test_domain_fence_repair_postgres.py`, native Manager login and the reserved provisioning login for the setter: held and unrelated Workers, kept reasons, finish under an exclusive Worker lock, statement order, changed locator, unreadable fence, both commit orders, lock timeout, a new engine, and discovery with every cursor position and an uncommitted hold. Before the change 10 failed and 6 passed; the 6 pin behaviour that already held.

With the change, on Windows: this file together with the existing repair claim, discovery, finish reconciliation, downgrade and Manager repair port tests, 178 passed, none skipped. The full suite on the exact head belongs to the Linux run in the PR.

Not run, not claimed: the Manager's handling of the new reason, the Outbox dispatch claim, cross-path stress (slice 4), a deployed smoke.
