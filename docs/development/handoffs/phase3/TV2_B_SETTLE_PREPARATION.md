# TV2 proposal: B-SETTLE preparation (settlement and anchor obligations)

**Delivery ID:** B-SETTLE (legacy ID `B04E`). **Change class:** L3 (money, transaction order).

**Status: PROPOSED. Preparation only.** No migration, grant, role, login, DDL, adapter or runtime exists for this delivery, and this file authorizes none. It is not acceptance of B-SETTLE, B-ADMIT or B-DIS, and every native oracle in section 11 is `NOT_RUN`. Anything that is not fixed by an accepted decision is an open question in section 12, addressed to its owner; nothing here fills a gap with new policy.

**Landing predecessors** (Phase 3 README, dependency table): `B-ADMIT`, `B-DIS`, `B-FIN-SCHEMA`, `C-ANCHOR`. Legacy `B04E` also lists `B02B`, `B03A`, `B04C`, `B04D`, `C03C`. Conditional preparation does not remove any of them from landing.

## 0. What this change contains

| Part | Content | Depends on |
|---|---|---|
| **1. Independent** (this PR, runnable now) | this document; `settlement/policy.py` (pure policy: decision, 168 hour window, anchor eligibility); `settlement/ports.py` (typed values and the proposed store port, no adapter); unit tests that need no database (`BSET-P-*`, `BSET-T-*`) | nothing unfinished |
| **2. Blocked** (listed, not built) | the native transaction, SETTLE enqueue, terminal-transaction obligations, anchor obligation tables, grants, purge guard, settle calldata/digest builder | `B-ADMIT`, `B-DIS`, `C-ANCHOR`, C-ABI freeze, scoped G3; section 9. Each has a skipped placeholder test in `backend/tests/settlement/test_settlement_dependencies.py` that names its missing dependency. A skipped test is not a pass |

## 1. Sources read

| Source | What it fixes |
|---|---|
| [Phase 3 README](../../../architecture/phases/phase3-mvp/README.md) §2, §4 (`B-SETTLE`, `B04E`, L3), §5.1 | settlement behaviour, ownership (TV2), dependencies |
| [Phase 3 DoD](../../../architecture/phases/phase3-mvp/DEFINITION_OF_DONE.md) §4 | B-DIS/B-ADMIT/B-SETTLE: native lock order, exactly-once obligation, unknown COMMIT, no double transfer or release |
| [TV2 handoff](../../../architecture/phases/phase3-mvp/handoff/TV2.md) | B-ADMIT is not merged with B-SETTLE; one migration lane; no ACK flood |
| [`TV2_B_FIN_SCHEMA_INTERFACE.md`](TV2_B_FIN_SCHEMA_INTERFACE.md) §2.2.1, §2.3, §2.4, §3, §4, §6, §7, §8 | `escrow_intents`, `chain_actions` (`SETTLE`), anchor obligation and salt, grants, unknown-COMMIT rules |
| C-ABI [`CONTRACTS.md`](../../../architecture/phases/phase3-mvp/c-abi/CONTRACTS.md) §5.2, §5.4, §10, §11 and [`SIGNING.md`](../../../architecture/phases/phase3-mvp/c-abi/SIGNING.md) §3, §7, §8 | `settle(escrowId, decision, actionId)`, codes 1/2, action digest, exits, trust limit, commitment |
| [`database-design.md`](../../../design/database-design.md) §11.2 and the `TX-OPEN-DISPUTE` / `TX-RESOLVE-DISPUTE` pseudo-code | dispute filing window, resolution, effective category |
| [`ADR-006`](../../../architecture/decisions/ADR-006-dispute-retention.md) addendum | held Worker defers resolution; retention holds |
| [`TV2_B_DIS_SCHEMA.md`](TV2_B_DIS_SCHEMA.md) | what `0016` enforces and does not |
| `TV2_D_LIST_PERSISTENCE.md` §5 (branch `docs/p3-d-list-persistence`, not yet on `main`; decisions in #277) | Phase 3 lock order that this document stays consistent with |
| Code at `112a42ab`: `chain_relay/ports.py`, `anchoring/commitment_v1.py`, `jobs/reputation_policy.py`, `domain/disputes.py`, `domain/evidence.py`, `escrow_intents/ports.py` | existing seams that must not be duplicated |

C-ABI is `PROPOSED, NOT FROZEN` (`FREEZE_RECORD.md`), and the action-domain string is marked "not frozen" in `SIGNING.md` §8. This document therefore treats everything that depends on calldata or digest bytes as blocked.

Name clash to avoid: Phase 2 code uses "settlement" for the Gate B finalization **fence** (`execution_attempts.settlement_*`, `fn_settlement_effect_guard`, `0009`, `0014` recovery). That is unrelated to this delivery. This document means the payout or refund of a `BOUND` escrow.

## 2. Obligations

| ID | Obligation | Source |
|---|---|---|
| S-01 | Effective `SUCCESS` pays in full (`settle(..., 1, ...)`); every other eligible outcome refunds in full (`settle(..., 2, ...)`) | README §2; CONTRACTS §5.2, §11.2 |
| S-02 | An `OPEN` Dispute blocks settlement | README §2 |
| S-03 | No early transfer and no double transfer. One escrow, one decision, one effective transfer | README §2; DoD §4 |
| S-04 | The decision is persisted atomically with its `SETTLE` action, with a stable `action_id` drawn once | interface §2.3, §4 "Atomic enqueue" |
| S-05 | An unknown COMMIT is read back by key under the lock the in-doubt transaction holds, before anything is repeated; never resent, never a new ID | interface §4; DoD §4 |
| S-06 | No RPC, signing or send inside a database transaction | interface §4; README §2 |
| S-07 | A `BOUND` escrow has no timeout and no sweep, so a refund path must exist for every `BOUND` escrow, including abort with a finalized proof that no Job exists (`settle(..., 2, ...)`, "the only way") | CONTRACTS §11.2 |
| S-08 | Terminal state and obligations are atomic. Settlement and anchor retry independently of each other and of GPU release | README §2 |
| S-09 | `SYSTEM_FAULT` has no signed receipt, no contribution, no Worker penalty and cannot be disputed | database design `TX-RESOLVE-DISPUTE`; README §2 |
| S-10 | A closed or `NOT_APPLICABLE` action removes no other obligation and marks nothing paid or refunded | CONTRACTS §10.3 |
| S-11 | `CONFLICT` is a quarantine, never a settlement | interface §2.3 |
| S-12 | A legacy or unfunded Job has no settlement and no anchor obligation; no retrocharge | README §2; interface §2.4 |
| S-13 | The anchor obligation, with its salt, is written by the terminal-result writer in the transaction that accepts the result; no chain call there; the anchoring path enqueues `PUBLISH` later from that row | interface §2.4, §4; SIGNING §3 |
| S-14 | Settlement does not depend on anchoring, and anchoring does not depend on settlement | SIGNING §3 (anchor is not a verification); README §2 |
| S-15 | The settlement authority is trusted and the contract cannot check a decision. A wrong decision is final once finalized, so the database path is the only check | CONTRACTS §5.4 |
| S-16 | `SETTLE` inserts only with B-SETTLE; the inserting role is the Manager | interface §3 matrix and last bullet |

## 3. Obligation identity and state (proposal; Q4)

**No new table is proposed.** The `chain_actions` row of `kind = 'SETTLE'` is the persisted decision. Two existing constraints already give exactly-once and an immutable decision (`0022`): unique `(kind, obligation_id)` for `SETTLE`, and `decision` set exactly for `SETTLE` (1 or 2), with everything the call is made of immutable.

- `obligation_id` of a `SETTLE` action = the `intent_id` of the funded `escrow_intents` row. Every funded escrow has exactly one intent, a Job exists only after admission, and a no-Job abort has an intent but no Job, so the intent is the one identity that covers every path. (The same UUID may identify the `BIND` action of that intent, since the unique key includes `kind`. Q4 asks B-ADMIT to confirm.)
- The target deployment is the one **stored on the intent** (the escrow's own deployment key), not the currently pinned one: an escrow admitted on a retired deployment still settles there (CONTRACTS §11.3 keeps the settlement lane until everything is reconciled). Q6 asks TV3 to confirm.
- `business_id` of the action = the `escrow_id`.

Derived state of one obligation. It is read from existing rows; no status column is added.

| State | Evidence |
|---|---|
| `NOT_FUNDED` | no funded intent for the Job: nothing exists |
| `UNDECIDED` | funded intent, Job not terminal or policy returns `Hold`; no `SETTLE` row |
| `DECIDED` | a `SETTLE` row exists; its `decision` never changes |
| `SENT` / in flight | the relay owns it (lanes, attempts); not B-SETTLE's |
| `DONE` | the action is `SUCCEEDED` **and** the projected escrow state matches the decision (`PAID` for 1, `REFUNDED` for 2) |
| `NOT_APPLICABLE` | the action closed with `ESCROW_STATE_PASSED`: the escrow left `BOUND` some other way. Needs an operator look; nothing is marked paid or refunded (S-10) |
| `CONFLICT` | quarantined by the relay (S-11). Needs an operator |

Transitions only move forward. A `DONE` whose escrow state disagrees with the decision (`PAID` for 2, `REFUNDED` for 1) is an incident, not a state: it raises an operator alert and writes nothing.

## 4. Decision policy (pure, in this PR)

`settlement/policy.py: decide_settlement(SettlementFacts) -> Decided(PAY|REFUND) | Hold(reason)`. Deterministic, no I/O, no clock read; the caller passes the database time it sampled after its last lock wait.

| End of the funded escrow | Dispute | Verdict |
|---|---|---|
| `COMPLETED` (signed `SUCCESS`) | none, window closed | `PAY` |
| `FAILED` signed `WORKER_FAULT` or `JOB_FAULT` | none, window closed | `REFUND` |
| any signed end | `OPEN` | `Hold(DISPUTE_OPEN)` (S-02) |
| any signed end | none, window still open | `Hold(DISPUTE_WINDOW_OPEN)` **(proposed, Q1)** |
| any signed end | `REJECTED` | the signed outcome: `PAY` if effective `SUCCESS`, else `REFUND` |
| any signed end | `UPHELD` | by the corrected **effective** category: `SUCCESS` pays, `WORKER_FAULT` and `NONE` refund (so a signed `FAILED` can become `PAY`, a signed `SUCCESS` can become `REFUND`) |
| `FAILED` / `SYSTEM_FAULT` | not disputable | `REFUND` at once (S-09) |
| `CANCELLED` (QUEUED cancel by the Client) | not disputable | `REFUND` at once |
| no-Job abort of a `BOUND` escrow | not disputable | `REFUND` at once (S-07) |

- The filing window is `[terminal_at, terminal_at + 168 hours)` by the trusted database clock; at the cutoff it is closed. This is the same interval `TX-OPEN-DISPUTE` uses.
- Input facts are validated, not trusted: only an `UPHELD` Dispute may carry an effective category different from the one the signed outcome implies (`correction_version = 0` means `effective = initial` in `0016`), an unsigned end has no category and no Dispute, and a decision time before `terminal_at` is refused.
- The decision codes are the contract's: 1 pay, 2 refund (DEC-P3-CABI-01).
- `UPHELD` means a proven discrepancy, which can leave the category unchanged (`database-design.md` `TX-RESOLVE-DISPUTE`); `PAY` then stays `PAY`.

**What is decided and what is only proposed.** Every row follows accepted text except the row "signed end, no Dispute, window still open". Holding there is the conservative reading of "no early transfer" together with "OPEN blocks settlement"; the README does not say whether `PAY` or `REFUND` waits for the 7-day window to close. That is Q1, and the tests that encode it carry its name.

## 5. Transaction contract (proposal; the native part is blocked)

### 5.1 `TX-SETTLE-DECIDE` (Manager, one transaction, `READ COMMITTED`)

| Order | Lock or read | Why |
|---|---|---|
| 0 | read `jobs.listing_id` and the Listing's `worker_id` locator, no lock | locators are immutable |
| 1 | Worker fence, shared advisory (`worker_fence.lock_worker_shared`) | uniform with `TX-RESOLVE-DISPUTE` and D-LIST position 1; lets the hold be read later in a separate statement. Whether a hold blocks settlement is Q3 |
| 2 | no intent lock | D-LIST binding rule: no transaction that holds a Worker, Listing or Job lock takes an intent lock |
| 3 | `gpu_listings` row `FOR UPDATE`; compare the Worker locator again | every Job writer takes Listing before Job |
| 4 | `jobs` row `FOR UPDATE` | serializes with `TX-OPEN-DISPUTE`, `TX-RESOLVE-DISPUTE`, finalization and cancel |
| 5 | `disputes` row `FOR UPDATE` if one exists | same order as `TX-RESOLVE-DISPUTE`: Listing, Job, Dispute |
| 6 | contribution row: plain read | resolution holds the Job lock for its whole transaction, so ours excludes it |
| 7 | funded intent by `job_id`: plain read, no lock | immutable once `ADMITTED` ("a decided row never changes") |
| 8 | database clock, read after the last lock wait | the filing window and the cutoff race are decided by this one instant |
| 9 | action advisory lock, then `chain_actions` insert | the relay tier comes after the domain tiers (interface §4 lock order) |

**Consistency with `TV2_D_LIST_PERSISTENCE.md` §5.** The D-LIST table orders Worker (1), intent (2), Listing (3), provider row (4), wallet locks (5), `escrow_id` (6), Job and later (7). This transaction uses 1, 3 and 7 in that relative order, never position 2, 4, 5 or 6, and adds only Dispute and the action lock after the Job. D-LIST's own sentence "Listing writers, TX-SUBMIT, allocation and settlement take the Listing lock and never an intent lock" holds. Settlement never takes a wallet lock: it signs and sends nothing for a payer. No new edge can close a cycle, because everything it adds is taken after the Job lock and nothing takes a Job-or-later lock before a Listing, Worker or intent lock.

**Window race.** `TX-OPEN-DISPUTE` samples its decision instant after the Job lock, and so does this transaction. Both hold the Job lock while they sample. A filing at `terminal_at + 168h - 1 us` that commits first is visible to the decision (Hold or Decided from the dispute); a decision that commits first at or after the cutoff has no filing to race, because a filing at or after the cutoff is rejected. There is no interleaving in which a `PAY` is enqueued and a Dispute is then accepted.

### 5.2 Enqueue and exactly-once

- The decision and the `SETTLE` action commit in one transaction (S-04). The caller draws `action_id` once, passes it to every retry, and the action factory (Q6) builds `calldata`, selector, `expected_digest` and `business_id`. The writer compares `call_fingerprint` as interface §4 describes.
- The relay's unique `(kind, obligation_id)` is the arbiter. Same identity and same decision: `ALREADY_RECORDED`. A different decision or identity: `CONFLICT`, nothing is overwritten, an operator is alerted (the port returns it; it must not happen).
- `Hold` writes nothing.
- A `SETTLE` row is never updated by this delivery. Only the relay changes `state`, quarantine and close columns.

### 5.3 Unknown COMMIT

`CommitOutcomeUnknown` is raised when a commit cannot be confirmed. Recovery is `read_settlement(job_id)`: it takes steps 1 to 4 above (the in-doubt transaction still holds the Job lock until its outcome is known), then reads `chain_actions` for `(SETTLE, intent_id)`. `None` means rolled back, because "absent" is only read after the lock. The caller then retries with the **same** `action_id`. A different stored `action_id` means another actor enqueued first and is `ALREADY_RECORDED` if the decision is the same. Nothing is sent, and no new ID is drawn, before the readback. `40001` and `40P01` retry the whole transaction with the same IDs, bounded.

### 5.4 Discovery

`find_undecided(limit)` is a read-only hint (terminal funded Jobs with no `SETTLE` row), run without a lock, ordered by `terminal_at`. Each hit is decided through 5.1, which re-reads everything. A stale hit is harmless: the transaction returns `ALREADY_RECORDED` or `HELD`. Where the loop runs is A-RUN's (TV1) and Q2/Q10. A partial index on funded Jobs by `terminal_at` with no action would be DDL and needs G3.

### 5.5 Refund paths

| Path | Who decides | Notes |
|---|---|---|
| Signed `FAILED` or `SUCCESS`, no Dispute | `TX-SETTLE-DECIDE` after the window closes (Q1) | |
| Dispute resolved | `TX-SETTLE-DECIDE`, or the resolver in its own transaction (Q10) | one decision either way, by the unique key |
| `SYSTEM_FAULT` fallback | terminal transaction (Q2 option A) or the decider (option B) | no contribution, no Worker penalty |
| QUEUED cancel | terminal transaction (A) or decider (B) | |
| No-Job abort of a `BOUND` escrow | B-ADMIT's abort path, or this delivery (Q7) | `settle(2)` is "the only way" |
| `FUNDED` and expired | **not B-SETTLE.** The payer calls `reclaimExpired`; no `SETTLE` exists | CONTRACTS §11.2 |
| Admission refused after funding (no Job) | B-ADMIT (`ABORTED_NO_JOB`); funds follow the no-Job rows above | D-LIST §8 T7 |

## 6. Anchor obligation (blocked on DDL)

Fixed by interface §2.4 and `SIGNING.md` §3, restated so the dependency is visible:

- Eligibility: a funded Job with an accepted, verified V1 receipt. `policy.anchor_obligation_required(funded, accepted_signed_result)` is the pure rule (S-12).
- `anchor_obligations` and `anchor_salts` rows are inserted by the terminal-result writer in the transaction that accepts the result, with deferred foreign keys in both directions (FIN-26). The writer has no `SELECT` on `anchor_salts` (FIN-16).
- The commitment function exists: `anchoring/commitment_v1.py`. Nothing in this PR duplicates it.
- The `PUBLISH` action is enqueued later by the anchoring path, with a role named `gpm_anchor_rw` that **does not exist yet** (`0022` excludes it and the anchor tables).
- The funded marker that the insert guard requires arrives with B-ADMIT, so until then the guard would refuse every insert (interface §2.4).
- Publication retries independently; nothing waits for settlement (S-14).

None of this is buildable before B-ADMIT's funded marker, C-ANCHOR's commit and a scoped G3 for the anchor DDL and role.

## 7. DB-side versus application enforcement

| Rule | Where it holds now | Where it would hold under this proposal | Needs |
|---|---|---|---|
| One decision per obligation | database: unique `(kind, obligation_id)` | same | nothing new |
| `decision` is 1 or 2, set exactly for `SETTLE` | database: `ck_chain_actions_kind` | same | nothing new |
| Action identity and decision immutable | database: guard + column grants | same | nothing new |
| Insert only as `PENDING`, call fingerprint set by the guard | database | same | nothing new |
| Role may insert only `SETTLE` rows | database: RLS + grants | Manager only | G3: `SETTLE` insert grant is final "only with B-SETTLE" (interface §3) |
| Verdict is right (PAY or REFUND, not held) | nowhere | **application**: `policy.decide_settlement`, inside the locked transaction | pure code (this PR) |
| No `PAY` while a Dispute is `OPEN` or the window is open | nowhere | application, **or** an optional insert guard on `chain_actions` for `kind = 'SETTLE'` | Q5, G3 |
| Settlement only for a funded, terminal Job | nowhere | application, **or** the same optional guard | Q5, G3 |
| Escrow terms (payer, payee, amount) come from the stored intent | adapter | adapter | nothing new |
| Calldata and digest match the escrow, decision and deployment | A-RELAY adapter recomputes the digest from calldata | factory computes, adapter re-checks | Q6 |

**Q5 in one paragraph.** CONTRACTS §5.4 says the contract cannot judge a decision and a wrong one is final. A database backstop would be a `BEFORE INSERT` guard on `chain_actions` for `kind = 'SETTLE'` that re-derives the verdict from `jobs`, `disputes` and the contribution, in the style of D-LIST's commit-time guard on `escrow_intents`. As `SECURITY INVOKER` the guard needs `SELECT` on `disputes` and the contribution columns for the inserting role, which `0016` deliberately does not grant. As `SECURITY DEFINER` it widens the privilege boundary. Both are L3 DDL and ACL that need TV1's decision and a scoped G3. This proposal does not choose; the policy is implemented once, in pure code, and a guard would have to be written from it, not beside it.

## 8. Grants and rows this delivery would need (all need a scoped G3; none is granted)

| Item | Why | Current state |
|---|---|---|
| `gpm_manager_rw`: `INSERT` of `SETTLE` rows (RLS policy) | enqueue | interface §3: "only with B-ADMIT and B-SETTLE" |
| `gpm_manager_rw`: `SELECT` on `disputes` (status, decision, filed_at) and the contribution `effective_category` | the policy facts | `0016` states the Manager cannot read `disputes` |
| `gpm_manager_rw`: `SELECT` on funded `escrow_intents` columns (escrow, deployment, `job_id`, state) | the escrow reference | interface §3 gives the Manager `SELECT` on `escrow_intents`; D-LIST §2.4 and `0023` grant only `gpm_api_rw`. The decision columns come with B-ADMIT |
| `gpm_manager_rw`: `SELECT` on `chain_escrows` | the projected state for `DONE` and the incident alert | interface §3 |
| anchor tables and `gpm_anchor_rw` | section 6 | do not exist |
| a funded-marker column or link on `jobs` | policy and anchor eligibility | arrives with B-ADMIT |
| a partial index to find terminal funded Jobs with no `SETTLE` row | 5.4 | does not exist |

No `DELETE`, no new login, no change to the oracle isolation (`simulation_references` stays unreadable by every runtime role).

## 9. Dependencies

| Dependency | Needed for | State at `112a42ab` |
|---|---|---|
| `B-ADMIT` (TV2, proposal in progress on `docs/p3-b-admit-preparation`) | funded Job link and marker, `ADMITTED` decision columns and their grants, the abort path, `BIND` obligation | not merged; this document does not read an unwritten file and states each need as a question |
| `B-DIS` (TV2; `B-DIS-SCHEMA` `0016` is landed schema only) | `TX-OPEN-DISPUTE` and `TX-RESOLVE-DISPUTE`, corrections, the Manager's read of `disputes` | no adapter on `main` |
| `B-FIN-SCHEMA` | `chain_actions`, `escrow_intents`, `chain_escrows` | landed: `0020`, `0022`, `0023`. Anchor tables and `gpm_anchor_rw` are not |
| `C-ANCHOR` (TV3) | anchor contract and commitment vectors | `commitment_v1.py` exists; contract and ABI not frozen |
| `C-ABI` freeze (TV3, TV1) | `settle` calldata, selector, `SETTLE` digest, domain string | `PROPOSED, NOT FROZEN` |
| `A-RELAY` (TV1) | sends and closes the `SETTLE` action; `FinalizedProof` | port and `0022` adapter landed; no `SETTLE` inserting role is exercised |
| `A-RUN` (TV1) | the maintenance loop that calls the decider | not in this delivery |
| `B-CLEAN` (TV2) | purge must not delete the facts of a funded Job with no `SETTLE` row yet; retention of the action tombstone | blocked; a placeholder test exists |
| `E-JOB`, `E-DIS` (TV5) | the terminal writers that call the obligation writers; the filing route | consumers |

## 10. Needs scoped G3

Every item of section 8, the optional guard of Q5, the index of 5.4 and the anchor DDL and role of section 6. Each is DDL or ACL, so each needs TV1's scoped G3 on exact SQL, and the migration lane is TV2's single serial lane, with a parent chosen when the revision is implemented.

## 11. Test plan

All native oracles are `NOT_RUN`: PostgreSQL 16, real logins, barriers rather than sleeps, with the dependency each waits for. The pure ones run in CI without a database.

| ID | Type | Oracle | State |
|---|---|---|---|
| BSET-P-01 | pure | window `[terminal_at, terminal_at + 168h)`: first instant open, one microsecond before the cutoff open, cutoff closed; naive time and a clock before `terminal_at` refused; zone independent | in this PR |
| BSET-P-02 | pure | signed `COMPLETED` pays; signed `FAILED` refunds, after a closed window | in this PR |
| BSET-P-03 | pure | `SYSTEM_FAULT`, `CANCELLED`, no-Job abort refund at once | in this PR |
| BSET-P-04 | pure | `OPEN` Dispute holds at any time | in this PR |
| BSET-P-05 | pure | open window holds a signed outcome without a Dispute (Q1) | in this PR |
| BSET-P-06 | pure | `REJECTED` keeps the signed outcome | in this PR |
| BSET-P-07 | pure | `UPHELD` follows the effective category, including `FAILED` to `PAY` and an unchanged category | in this PR |
| BSET-P-08 | pure | deterministic | in this PR |
| BSET-P-09 | pure | inconsistent facts fail closed, without a value in the error | in this PR |
| BSET-P-10 | pure | decision codes are 1 and 2 | in this PR |
| BSET-P-11 | pure | anchor obligation only for funded and accepted signed result; flags must be `bool` | in this PR |
| BSET-P-12 | pure | the policy module imports only the standard library and reads no clock or environment | in this PR |
| BSET-T-01..04 | pure | port values validate; `SettleResult` shapes per outcome; the port imports no persistence, network or `domain` | in this PR |
| BSET-A-01 | pure | settle action equals the action-digest vectors | skipped: C-ABI freeze, Q6 |
| BSET-N-01 | native | lock order of 5.1 against `TX-RESOLVE-DISPUTE`, both commit orders | skipped: B-ADMIT, B-DIS, G3 |
| BSET-N-02 | native | two deciders: one `ENQUEUED`, one `ALREADY_RECORDED`; unique key holds | skipped: same |
| BSET-N-03 | native | filing against decision at the cutoff: never both | skipped: same |
| BSET-N-04 | native | lost COMMIT, both outcomes: readback is conclusive, no second ID | skipped: same |
| BSET-N-05 | native | unfunded legacy Job: no action, no anchor obligation, Phase 2 behaviour unchanged | skipped: B-ADMIT, G3 |
| BSET-N-06 | native | `OPEN` blocks; resolution releases; effective category used once | skipped: B-DIS, G3 |
| BSET-N-07 | native | held Worker against the decision, both orders, per Q3 | skipped: Q3 |
| BSET-N-08 | native | no-Job abort refund enqueued once, per Q7 | skipped: B-ADMIT, Q7 |
| BSET-N-09 | native | terminal writer: anchor obligation and salt atomic (FIN-22, FIN-26) | skipped: B-ADMIT, C-ANCHOR |
| BSET-N-10 | native | terminal and unsigned refund atomic, if Q2 chooses A | skipped: Q2 |
| BSET-N-11 | native | purge refuses a funded Job with no `SETTLE` row | skipped: B-CLEAN |
| BSET-N-12 | native | real-login matrix for `SETTLE` rows (FIN-15 extended) | skipped: G3 |

Existing oracles this delivery inherits and must keep green: FIN-11 (duplicate action identity), FIN-14 and FIN-20 (`CONFLICT` releases nothing), FIN-29 (identity and fingerprint). No performance number is claimed.

## 12. Open questions

| ID | To | Question | Why it blocks |
|---|---|---|---|
| Q1 | TV1 | Does a decision for a Job that can still be disputed (signed `SUCCESS`, signed `FAILED`) wait until its 168 hour window has closed, for `PAY` and for `REFUND` alike? This document assumes yes. | the central timing rule; changes `BSET-P-05` and the discovery query |
| Q2 | TV1, TV5 | Are the unsigned refunds (QUEUED cancel, `SYSTEM_FAULT`) enqueued by the terminal transaction itself (A, atomic with the terminal state, README "terminal and obligations atomic") or by the decider loop (B)? | A changes Phase 2 terminal writers owned elsewhere; B adds a delay but no cross-owner change |
| Q3 | TV1, TV3 | Does a Worker security hold defer settlement? D-LIST §5 says a hold never blocks "a safe exit of an escrow admitted earlier", while ADR-006 defers dispute resolution. Does that include a `PAY` to a held Worker's provider? | policy input and step 1 of 5.1 |
| Q4 | TV1, B-ADMIT | Confirm: `obligation_id` of `SETTLE` = `intent_id`, and no `settlement_obligations` table. | alternative is a new table, which is DDL, a G3 and a 19th-table-style decision |
| Q5 | TV1 | Application-only verdict, or also a DB insert guard on `SETTLE` rows (section 7)? | grants and the definer question |
| Q6 | TV3, TV1 (A-RELAY) | Who owns the pure builder of `settle` calldata, selector and `expected_digest`, and does it use the escrow's stored deployment key rather than the pinned one? When does C-ABI freeze? | the factory is a Protocol only until then |
| Q7 | TV2 (B-ADMIT), TV5 | Who enqueues the refund of a `BOUND` escrow that has no Job (abort after funding)? | otherwise it is nobody's, and `settle(2)` is the only exit |
| Q8 | TV1 (A-RELAY, A-IDX) | A `DONE` whose projected escrow state contradicts the decision, or a `NOT_APPLICABLE` close: which component alerts, and where is it recorded? | no table is proposed for it |
| Q9 | TV1 | Scoped G3 for the grants and index of section 8, and whether they ride with B-ADMIT's migration or a later one | single lane, serial parents |
| Q10 | TV1 | Does the dispute resolver enqueue the `SETTLE` in its own transaction (one more atomic path), or only the decider? Both are safe by the unique key | owner of `TX-RESOLVE-DISPUTE` is B-DIS, also TV2 |
| Q11 | TV3, TV1 | Anchor: confirm the `gpm_anchor_rw` role name, the grants of §3 and that `anchor_obligations` is inserted by the terminal writer, not by this delivery | section 6 |
| Q12 | TV1 | Retention of a `SETTLE` action detail and its tombstone is `PENDING_PARAMS`; confirm `B-CLEAN` owns the purge guard of `BSET-N-11` | cleanup |

## 13. What this change does not do

- No migration, role, grant, login, DDL, workflow, Docker or Compose file.
- No change to `escrow_intents.py`, `0023`, D-LIST, B04B-P, B-ADMIT, the Phase 2 terminal writers, or any adapter.
- No settle calldata, digest or ABI helper, and no copy of the C-ABI vectors.
- No claim that a test passed: nothing was run locally. CI on the exact head is the only run, and the skipped tests in section 11 are skipped.
