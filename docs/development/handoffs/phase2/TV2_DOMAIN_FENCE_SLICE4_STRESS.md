# TV2 Worker incident fence, slice 4: cross-path stress and killed holders

**Owner:** TV2 · **Coordination:** TV3 (semantics), TV4, Agent C (Manager consumer, PR #111) · **Date:** 2026-12-09
**Authorization:** `DEC-P2B-DOMAIN-FENCE-CLOSEOUT-18` (Issue #159 comment 7504173416).
**Contract:** `TV3_INCIDENT_FENCE_DELTA.md` section 3.1 (lock order), FEN-DB-14 and the rest of FEN-DB-12.
**Base:** PR #201 head `822f234` (slice 3b). Slices 1, 2 and 3a are on `main`.
**Status:** tests only. No production code, migration, grant or activation changes.

## What changed

One new file, `backend/tests/test_domain_fence_stress_postgres.py` (13 tests). Real services, native logins, a disposable PostgreSQL.

- **Stress (FEN-DB-14).** For each of the seven fenced paths (allocation, `open_intent`, `finalize_one`, `deadline_fallback`, `settle_terminal_pending`, first Outbox claim via `claim_candidate`, repair claim) the path runs under `gpm_manager_app` while, against the same Worker and released together behind a barrier with a small random stagger, the real hold setter and a real key writer (`rotate`) run under the reserved provisioning login. Six rounds per path, then one test with all seven paths and their setters and key writers at once (21 threads, three rounds).
- **Killed holders (FEN-DB-12).**
  - A setter killed (`pg_terminate_backend`) at its `COMMIT` leaves no hold and frees the Worker lock. A queued domain call then goes through, the setter reports `HOLD_NOT_COMMITTED` after a read-back, and a new set succeeds. This is the unknown `COMMIT` whose result is "not durable".
  - A path killed while it holds the shared Worker lock (allocation, `open_intent`, Outbox claim, repair claim) lets a queued setter through and writes nothing; the path raises `DependencyUnavailable`.
  - The unknown `COMMIT` whose result is "durable" was already covered by `test_a_lost_commit_answer_is_exit_3_unless_the_read_back_proves_the_hold`.

## What a round asserts

No call raises (so no `40P01`, no lock timeout, no privilege error); the setter answers `HELD` and the key writer `REGISTERED`; the hold is durable with version 1; the path call ends in exactly one of two shapes: held with nothing written (a held `T2` closes only its own slot `NO_EFFECT`), or the effect with no held answer. Allocation may also answer `Blocked(SIGNER_NOT_READY)` with nothing written when the concurrent key rotation moved the proof's key; that is not the fence.

## What this does not show

- **Which commit order happened.** Interleavings are left to the scheduler. Each order is proven by the deterministic both-orders tests of slices 1, 2, 3a and 3b. A fence that read nothing would still pass the stress shape check; only a deadlock or another error fails it.
- **A proven absence of deadlock.** It is a bounded search (7 paths x 6 rounds, plus 3 rounds of all paths at once). The lock-order argument is in section 3.1; the premise test `test_premise_taking_the_worker_lock_after_the_key_lock_deadlocks` shows that a wrong order does deadlock.
- Purge (FEN-DB-17), key register/rotate/retire against GA-6 rejection (FEN-DB-19), readiness (FEN-DB-16) and production parameters (PENDING_PARAMS).

## Evidence

- New file: 13 passed in each of seven consecutive runs on the disposable cluster after the fixes. Early failures were test bugs, fixed: a held `T2` closes its own slot (`('CLOSED', 2, 'NO_EFFECT')`), and the repair claim needs the database-aligned test clock fixture.
- Mutation: a `FOR KEY SHARE` on the `workers` row before the shared lock in `lock_worker_shared` made all 13 tests fail loudly (`42501`, the Manager has no such privilege). It did not produce a true deadlock, so this shows the tests fail on an unexpected error, not that a particular lock cycle would be detected. The source was restored (`git diff` empty).
- Fence regression suite (20 files, serial): 839 passed, 1 failed. The one failure was the new file catching that `SIGNER_NOT_READY` case, a test bug fixed afterwards; the new file then passed in four consecutive runs. The 19 other files passed in full; the complete 20-file suite was not rerun after the fix.

## Open items

- TV3 to confirm the shape check and the reading above.
- Landing waits for #201.
- Not run: production-sized or time-based load; a true deadlock mutation.
