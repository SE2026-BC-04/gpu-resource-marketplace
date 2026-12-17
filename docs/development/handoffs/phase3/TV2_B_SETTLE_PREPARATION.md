# TV2 proposal: B-SETTLE preparation (settlement and anchor obligations)

**Delivery ID:** B-SETTLE (legacy ID `B04E`). **Change class:** L3 (money, transaction order).

**Status: PROPOSED. Preparation and inert scaffolding only.** No migration, grant, role, login, DDL, adapter or runtime exists for this delivery, and this file authorizes none. It is not acceptance of B-SETTLE, B-ADMIT or B-DIS. Every native oracle that needs code or DDL that is not on `main` is `NOT_RUN` and is skipped by name in `backend/tests/settlement/test_settlement_dependencies.py`; a skipped test is not a pass.

**Revision 2 (this file).** TV1 answered Q1 to Q12 and required R290-01 to R290-04 in `DEC-P3-BSETTLE-PREPARATION-01` (comment on PR #290, 2026-12-15). This revision applies them and does not reopen any decided question. Where the decision leaves a point to an affected owner (Q3: TV3; Q2 and Q10: TV5 and TV2 seam; Q6: TV3), the point is stated as a coordination item in section 12, not as a policy.

**Landing predecessors** (Phase 3 README, dependency table): `B-ADMIT`, `B-DIS`, `B-FIN-SCHEMA`, `C-ANCHOR`. Legacy `B04E` also lists `B02B`, `B03A`, `B04C`, `B04D`, `C03C`. Conditional preparation does not remove any of them from landing. Only a separately reviewed, compatible, inert slice may land early.

## 0. What this change contains

| Part | Content | Depends on |
|---|---|---|
| **1. Independent** (runnable now) | this document; [`TV2_B_SETTLE_G3_CANDIDATE.md`](TV2_B_SETTLE_G3_CANDIDATE.md); `settlement/policy.py` (pure policy: UTC-normalized 168 elapsed hour window, correction provenance, anchor eligibility); `settlement/ports.py` (intent-keyed typed port and the pure replay rule, no adapter); DB-free tests `BSET-P-*`, `BSET-T-*` and the executable port contract `BSET-C-*` against an in-memory reference model; native tests `BSET-N-15..20` on real PostgreSQL that need nothing that is not on `main` | nothing unfinished |
| **2. Blocked** (listed, not built) | the PostgreSQL store adapter, the SETTLE decision transaction, the terminal-writer obligation facts, the anchor obligation tables, the guard and grants (G3 candidate), the purge guard, the settle calldata/digest builder | `B-ADMIT`, `B-DIS`, `C-ANCHOR`, TV3's builder, a scoped G3, `B-CLEAN`; section 9. Each has a skipped placeholder in `test_settlement_dependencies.py` that names its missing dependency |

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

Decision source for revision 2: TV1, `DEC-P3-BSETTLE-PREPARATION-01` on PR #290. It records that C-ABI is frozen by TV1's recorded decision and accepted evidence, despite the historical `PROPOSED` text in `FREEZE_RECORD.md`; this document does not wait for another freeze. The calldata, selector and digest builder is still not code on `main` and is TV3's (Q6), so everything that needs its bytes stays blocked on that code, not on a freeze.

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

## 3. Obligation identity and state (decided: Q4, Q7)

**No new table.** The `chain_actions` row of `kind = 'SETTLE'` is the persisted decision. Two existing constraints give exactly-once and an immutable decision (`0022`): unique `(kind, obligation_id)` for `SETTLE`, and `decision` set exactly for `SETTLE` (1 or 2), with every column of the call immutable.

- `obligation_id` of a `SETTLE` action = the `intent_id` of the funded `escrow_intents` row; `business_id` = the `escrow_id` (Q4). One canonical obligation covers an admitted Job **and** a no-Job abort (Q7, R290-03). The same UUID may identify the `BIND` action because the unique key includes `kind`; a native test pins it (BSET-N-16).
- The target deployment is the one **stored on the intent**, with the approved historical-drain configuration and authority, never a caller target and never a silent repin (Q6).
- The port is keyed by `intent_id` everywhere: `decide`, `read_settlement` and `find_undecided` (which returns the intent and whether it is an admitted Job or a no-Job abort).
- No `SETTLE` for a `FUNDED` but unbound escrow (the payer reclaims) and none for an unknown or late chain state: `NOT_FUNDED` until a verified finalized `BOUND` is read (Q7).

Derived state of one obligation, read from existing rows; no status column:

| State | Evidence |
|---|---|
| `NOT_FUNDED` | no finalized `BOUND` escrow for the intent (unbound, unknown, legacy) |
| `NOT_TERMINAL` | intent `PENDING`, or admitted Job not terminal |
| `UNDECIDED` | funded and terminal or aborted, policy returns `Hold`, or no `SETTLE` row yet |
| `DECIDED` | a `SETTLE` row exists; its `decision` never changes |
| `SENT` | the relay owns it (A-RELAY) |
| `DONE` | the action is `SUCCEEDED` **and** the projected escrow state matches (`PAID` for 1, `REFUNDED` for 2) |
| `NOT_APPLICABLE` | closed with `ESCROW_STATE_PASSED`; **not** payment completion (Q8); an operator looks; nothing is marked paid or refunded |
| `CONFLICT` | quarantined by A-IDX/A-RELAY (Q8) |

Contradictory finalized escrow or action facts are detected and quarantined by A-IDX and A-RELAY (TV1). This delivery provides typed durable evidence and readback and the existing operator-alert seam, never marks `DONE`, never releases evidence and never retries with a new action because state conflicts.

## 4. Decision policy (pure, in this PR)

`settlement/policy.py: decide_settlement(SettlementFacts) -> Decided(PAY|REFUND) | Hold(reason)`. Deterministic, no I/O, no clock read; the caller passes the database time it sampled after its last lock wait.

| End of the funded escrow | Dispute | Verdict |
|---|---|---|
| `COMPLETED` (signed `SUCCESS`) | none, window closed | `PAY` |
| `FAILED` signed `WORKER_FAULT` or `JOB_FAULT` | none, window closed | `REFUND` |
| any signed end | `OPEN` | `Hold(DISPUTE_OPEN)` (S-02) |
| any signed end | none, window still open | `Hold(DISPUTE_WINDOW_OPEN)` (Q1, decided: both `PAY` and `REFUND` wait) |
| any signed end | `REJECTED` (final, no correction) | the signed outcome: `PAY` if effective `SUCCESS`, else `REFUND`; may decide before the cutoff (Q1) |
| any signed end | `UPHELD` with `correction_version = 1` by this Job's own Dispute | by the corrected **effective** category; may decide before the cutoff (Q1) |
| `FAILED` / `SYSTEM_FAULT` | not disputable | `REFUND` at once (S-09) |
| `CANCELLED` (QUEUED cancel by the Client) | not disputable | `REFUND` at once |
| no-Job abort of a `BOUND` escrow | not disputable | `REFUND` at once (S-07) |

- **R290-01.** The filing window is `[terminal_at, terminal_at + 168 ELAPSED hours)` by the trusted database clock; at the cutoff it is closed. Every trusted timestamp is normalized to UTC before any addition or comparison, including `SettlementFacts` validation, so a daylight-saving offset change cannot make the window 167 or 169 hours and a repeated wall-clock hour cannot reorder two instants (Python compares two aware values of one `tzinfo` by wall time alone). In SQL the predicate is `terminal_at + interval '168 hours'`, never `'7 days'` or a calendar-day expression, so the session `TimeZone` cannot move the cutoff. Tests: `BSET-P-01` spring forward, fall back, exact cutoff, ambiguous repeated time, normalization; `BSET-G-06` in the database.
- **R290-04.** Facts are read, not supplied. `SettlementFacts` carries the contribution's `initial_category`, `effective_category`, `correction_version`, `corrected_by_dispute_id` and the Job's own `dispute_id`; a caller-supplied `effective_category` alone is refused. `UPHELD` requires `correction_version = 1` and `corrected_by_dispute_id` equal to this Job's Dispute; no Dispute, `OPEN` and `REJECTED` require version 0, no correction and `effective = initial`. An unsigned end has no category, no Dispute and no correction. A decision time before `terminal_at` is refused.
- The decision codes are the contract's: 1 pay, 2 refund (DEC-P3-CABI-01).
- `UPHELD` means a proven discrepancy that can leave the category unchanged; `PAY` then stays `PAY`.
- No early transfer and no accelerated production cutoff (Q1). The only pre-cutoff decision is after a lawfully final resolution.

## 5. Transaction contract (decided shape; the native adapter is blocked)

### 5.0 Durable obligation versus sendable decision (R290-04, Q2, Q10)

Two things are kept apart. The **durable obligation** is a set of immutable committed facts that exist whenever the Job reaches its terminal state, whether or not a chain read, the dispute window or anchoring allows a decision yet. The **sendable decision** is the single `SETTLE` action the Manager records later, only when the policy allows it. GPU release and the terminal commit never wait on RPC, anchoring or SETTLE eligibility.

No competing settlement table is added. The existing immutable rows are the obligation **if** the following hold, and the delivery is not complete until each is proven by a test that does not exist yet:

| Need | Existing row | Proof required |
|---|---|---|
| stable identity | `escrow_intents.intent_id` with the stored deployment key and `escrow_id` | immutable once decided: `0023` guard; B-ADMIT writes the decision atomically with the Job link |
| admitted Job terminal fact | `jobs.status`, `failure_reason`, `terminal_at`; contribution row for a signed end | written by the existing terminal transaction, atomically with GPU release (Phase 2); `BSET-N-09`, `BSET-N-10` assert it with the chain unavailable, and that a forced rollback loses none of it |
| no-Job abort fact | `escrow_intents.state = 'ABORTED_NO_JOB'` | B-ADMIT decides it atomically and preserves it (Q7); `BSET-N-08` |
| resolution fact | `disputes` row, the single correction on the contribution | B-DIS resolver commits resolution, one correction and readiness atomically (Q10); the resolver gets no settlement authority and there is no second enqueuer |
| discovery and non-loss | the discovery query of 5.4 | B-CLEAN purge guard keeps these rows until a `SETTLE` exists or reconciliation is recorded (Q12); `BSET-N-11` |

The unsigned ends (QUEUED cancel by the Client, `SYSTEM_FAULT`, no-Job abort) are durable obligations at their terminal transition; the Manager owns the later enqueue (Q2). The API cancel path gets no `chain_actions` `INSERT` (the Manager is the only `SETTLE` inserter). TV2 and TV5 align the terminal writers and the existing unit of work; TV1 owns the maintenance composition. A best-effort post-commit callback is not an obligation.

### 5.1 `TX-SETTLE-DECIDE` (Manager, one transaction, `READ COMMITTED`; implemented in `repositories/settlement.py`)

Order, `DEC-P3-BSETTLE-HANDOFF-03` (the earlier stream-first order is withdrawn): **Worker -> intent -> Listing -> stream -> Job**, where applicable.

Admitted Job path:

| Tier | Lock or read | Why |
|---|---|---|
| 0 | plain read of the committed intent and of the Job's `worker_id`/`listing_id` locators | immutable once decided; a missing Job row is `EVIDENCE_UNAVAILABLE`, never proof |
| 1 | Worker fence, shared (`lock_worker_shared`, namespace `gpm:worker-key:`, no second namespace) | first lock of a fenced transaction; the hold is read in a LATER statement (`worker_is_held`) |
| 2 | canonical intent obligation, advisory `settle:{intent_id}` | the Manager has no `UPDATE` on `escrow_intents`, so no row lock exists without a new decision-column grant, which TV1 forbade; this is the single serialization point of replay |
| 3 | `gpu_listings` row `FOR UPDATE`; worker locator compared again | Listing before Job, as every Job writer |
| 4 | stream, advisory shared on the Indexer's own key (`chain_index:...`) | waits for an Indexer write or a quarantine in progress, so the evidence read afterwards is consistent |
| 5 | `jobs` row `FOR UPDATE`; worker locator compared again | serializes with `TX-OPEN-DISPUTE`, `TX-RESOLVE-DISPUTE`, finalization, cancel, purge. Dispute and contribution rows need this lock to change, so they are plain reads |
| 6 | the Worker hold, the evidence, the facts, the database clock (sampled last) | every fact is read after the last lock wait |
| 7 | read any stored `SETTLE` (replay) before anything else is judged, then `enqueue_action` | replay is separate from current send eligibility |

No-Job abort path: tier 0 (plain read), tier 2 (obligation), tier 4 (stream). It never takes a Worker, Listing or Job lock afterwards.

No RPC, signing, send, nested unit of work or sleep runs under a lock. The direct-INSERT path (a Manager that skips the application) meets the same boundary in the database (DEC-P3-BSETTLE-CLOSEOUT-04): the backstop does not acquire a lock that the canonical order puts before one the caller may already hold. It checks, by `pg_locks`, that the caller already holds the Worker fence (shared), the intent obligation (exclusive) and the stream (shared), extends each to the transaction with the non-waiting `try` form (the pattern of 0015 and 0025), takes the Listing row `FOR UPDATE NOWAIT` (it never waits) and only then the Job `FOR SHARE`, the last tier. A caller that did not take the fences in the order Worker -> intent -> Listing -> stream -> Job is refused, not serialized, so no reverse edge exists. The no-Job path needs only the intent and the stream. The evidence is re-judged in the database with the same predicates as the adapter: a non-quarantined checkpoint whose block is no older than the declared bound, and a `BOUND` escrow with a binding event reference and terms equal to the stored quote. The approved freshness bound is `PENDING_PARAMS` (DEC-P3-BSETTLE-CLOSEOUT-05): a caller-set setting is not authority, because any authorized caller could inflate it. The bound is the body of the owner-owned function `fn_settle_checkpoint_max_age_seconds()`, which a runtime login cannot replace, and the shipped body returns `NULL`, so the guard refuses every caller (direct SQL and the adapter) until the owner approves a value in a later revision. A `NULL`, `NaN`, infinite, non-positive or oversized value is refused. Only the native tests replace the body, as the owner, as a controlled test input. **Finalized BIND (DEC-P3-BSETTLE-CLOSEOUT-06).** `0020` alone does not prove it: the binding reference only has to point at an event of the same stream (`0020:195-196`, `:110-114`; guard `:346-359`), characterized earlier. The evidence is therefore the canonical `BIND` action of the intent, whose relay guard (`0022:316-326`) lets it reach `SUCCEEDED` only with a same-stream event of its `action_id` and digest at or below the close block under a non-quarantined checkpoint. The adapter and the backstop require: a `BIND` row with `obligation_id = intent_id`, the intent's chain, contract and deployment, state `SUCCEEDED`, `expected_digest` equal to a digest the verifier derives itself from the stored deployment and escrow (never read from a caller or a row), and `(event_tx_hash, event_log_index)` equal to the escrow's binding reference. The only new privilege is `SELECT (event_tx_hash, event_log_index)` on `chain_actions` for the Manager; the existing read policy already covers `BIND`; no `chain_events` access, write, table or index. The adapter derives the digest with the injected frozen builder (TV3). Keccak is not available in the database, so the digest function `fn_settle_bind_digest(chain_id, contract, deployment_id, escrow_id)` is owner-owned and its shipped body returns `NULL`: the backstop fails closed for every caller until a trusted derivation is approved; native tests replace it as the owner with a labelled fixture derivation. A closed action's quarantine flag and close block are not Manager-readable; the relay guard enforced them at the transition and the checkpoint only moves forward, and the stream quarantine is re-read here. TV3 must confirm the frozen BIND digest vectors; #292 must confirm `obligation_id = intent_id` for `BIND`. Both commit orders against filing, against a stream write and against the hold setter are native tests (BSET-N-22 to 30; the filing race needs the B-DIS adapter and stays skipped).

**Consistency with `TV2_D_LIST_PERSISTENCE.md` §5 and the Worker-first rule of DEC-P3-DLIST-COMMERCIAL-FENCE-02 P7.** Worker is first and the intent obligation second, as in quote, BIND and admission; the stream follows the Listing and precedes the Job. Settlement takes no wallet or `escrow_id` lock and no row lock on the intent. Nothing it holds is ever requested by a path that already holds a later tier, so no new edge can close a cycle.

**Window race.** `TX-OPEN-DISPUTE` samples its decision instant after the Job lock and so does this transaction. A filing at `terminal_at + 168h - 1 us` that commits first is visible to the decision; a decision that commits first at or after the cutoff has no filing to race, because a filing at or after the cutoff is rejected. There is no interleaving in which a `PAY` is enqueued and a Dispute is then accepted. The database backstop (G3 candidate §2.2) repeats the rule with a `FOR SHARE` Job lock for any writer that skipped the application.

### 5.2 Idempotency (R290-02, replaces the earlier contradictory §5.2 and §5.3)

Two layers, not mixed:

1. **Domain-obligation replay (this port).** Serialize on the canonical obligation (`settle:{intent_id}`), then read a previously committed action. If it exists with the same decision, return `ALREADY_DECIDED` carrying the **canonical stored identity** (`StoredSettlement`), never the losing proposed `action_id`. If it exists with a different decision, or its identity does not match this obligation or the intent's stored deployment, return `CONFLICT`: an incident, never overwritten, never retried with a new id. The rule is the pure function `replay_outcome(stored, intent_id, verdict)`; it has no action-id parameter, so a proposed id cannot reach the answer. `Hold` writes nothing. A committed verdict is never reversed when facts later change; a hold or different verdict against a stored action is `CONFLICT`.
2. **Exact immutable action replay (A-RELAY, unchanged).** `enqueue_action` still returns `ALREADY_RECORDED` only when deployment, `action_id`, kind, digest, obligation and `call_fingerprint` are all equal. This delivery does not weaken it. The relay's `ON CONFLICT DO NOTHING` reports a different id on the same obligation as `ACTION_CONFLICT`, which is exactly why layer 1 must read the obligation first.

The stable action id is chosen once under the canonical obligation authority: the first committer's proposed id becomes the identity and every later decider adopts it. The stored decision is recovered without any new grant by comparing the stored `call_fingerprint` with the actions rebuilt for `PAY` and `REFUND` from the stored `action_id` (BSET-N-19).

### 5.3 Unknown COMMIT

`CommitOutcomeUnknown` is raised when a commit cannot be confirmed. Recovery is `read_settlement(intent_id)`: it takes the canonical obligation lock the in-doubt transaction still holds, then reads the action for `(SETTLE, intent_id)`. A found action is conclusive (adopt its identity); `None` is conclusive too (rolled back), and only then may the caller decide again, with the **same** proposed id. Nothing is sent and no new id is drawn before the readback. `40001` and `40P01` retry the whole transaction with the same ids, bounded. Tests: `BSET-C-03/04` (reference model), `BSET-N-04` (native, blocked).

### 5.4 Discovery

`find_undecided(limit)` is a read-only hint, no lock, ordered by `decided_at`: every funded intent that is `ADMITTED` with a terminal Job, or `ABORTED_NO_JOB` with a finalized `BOUND` escrow, and has no `SETTLE` row. It returns `(intent_id, kind)` for both. Each hit is decided through 5.1, which re-reads everything; a stale hit returns `ALREADY_DECIDED` or `HELD`. A held obligation stays discoverable. A discovery index is G3 candidate §2.3. The loop runs in A-RUN (TV1).

### 5.5 Paths

| Path | Who decides | Notes |
|---|---|---|
| Signed `FAILED` or `SUCCESS`, no Dispute | Manager decider after the exact cutoff (Q1) | both `PAY` and `REFUND` wait |
| Dispute resolved | the resolver commits resolution and correction; the Manager decider enqueues (Q10) | no second resolver or enqueuer |
| `SYSTEM_FAULT` fallback, QUEUED cancel | durable at the terminal transition, Manager enqueues (Q2) | no contribution, no Worker penalty |
| No-Job abort of a `BOUND` escrow | B-ADMIT decides `ABORTED_NO_JOB`; this delivery discovers and decides `REFUND` once verified finalized `BOUND` is available (Q7) | `settle(2)` is "the only way"; unknown or late `BIND` reconciles before any transfer |
| `FUNDED` and expired | **not B-SETTLE.** The payer calls `reclaimExpired` | CONTRACTS §11.2; no `SETTLE` for unbound `FUNDED` |

### 5.6 Held Worker (Q3; DEC-P3-BSETTLE-HANDOFF-03 closes the execution decision)

Preserve ADR-006 independent incident, dispute and retention holds and the safe exits for admitted escrow. The refinement TV1 proposes: defer a **new `PAY`** while the Worker `security_hold` is set or unverifiable; a valid `REFUND` is not blocked by that hold; an `OPEN` Dispute blocks both. Never recheck the current payer or provider wallet to strand a valid exit, never reverse a committed verdict, never invent a quarantine release rule, never blindly cancel an in-flight settlement. Implemented as a fail-closed fence: the pure policy takes `worker_held` and defers only a new `PAY` (`HoldReason.WORKER_SECURITY_HOLD`); the backstop refuses a `PAY` for a held Worker; the obligation stays durable and discoverable, is never converted to `REFUND` and gets no timeout or lift authority; a stored action is still replayed. **Open blocker for activation:** a hold has no lift path and a `BOUND` escrow has no timeout, so a held Worker's `PAY` can stay undecided indefinitely. That is an unresolved lifecycle and availability risk, not an accepted product behavior; the hold-resolution policy is TV1/TV3's and is recorded in the dependency matrix.

## 6. Anchor obligation (blocked on DDL)

Fixed by interface §2.4 and `SIGNING.md` §3, restated so the dependency is visible:

- Eligibility: a funded Job with an accepted, verified V1 receipt. `policy.anchor_obligation_required(funded, accepted_signed_result)` is the pure rule (S-12).
- `anchor_obligations` and `anchor_salts` rows are inserted by the terminal-result writer in the transaction that accepts the result, with deferred foreign keys in both directions (FIN-26). The writer has no `SELECT` on `anchor_salts` (FIN-16).
- The commitment function exists: `anchoring/commitment_v1.py`. Nothing in this PR duplicates it.
- The `PUBLISH` action is enqueued later by the anchoring path, with a role named `gpm_anchor_rw` that **does not exist yet** (`0022` excludes it and the anchor tables).
- The funded marker that the insert guard requires arrives with B-ADMIT, so until then the guard would refuse every insert (interface §2.4).
- Publication retries independently; nothing waits for settlement (S-14).
- Q11 (decided): a separate `gpm_anchor_rw` capability under D15-04. The terminal writer atomically inserts the anchor obligation and its salt for an accepted funded signed receipt, with no `SELECT` or `RETURNING` of the salt. Anchor enqueue and retry are independent of settlement retry. The exact role, bootstrap, grants and negative tests need their own G3 and TV3 compatibility; they are **not** in the settlement G3 candidate.

None of this is buildable before B-ADMIT's funded marker, C-ANCHOR's commit and a scoped G3 for the anchor DDL and role.

## 7. DB-side versus application enforcement (Q5, decided: both)

One pure policy and a database backstop. The policy is implemented once in `settlement/policy.py`; the guard text in the G3 candidate is written from it and a parity test runs both on the same fact matrix.

| Rule | Where it holds | Needs |
|---|---|---|
| One decision per obligation, whatever the action id | database: unique `(kind, obligation_id)` | on `main` (BSET-N-15) |
| `decision` is 1 or 2 and set exactly for `SETTLE` | database: `ck_chain_actions_kind` | on `main` (BSET-N-17) |
| Action identity and decision immutable once stored | database: guard and column grants | on `main` (BSET-N-18) |
| Only the Manager inserts `SETTLE`; the API and Anchor groups cannot | database: RLS policy and grants | G3 (the Manager is refused today: BSET-N-20) |
| Verdict is right; no `PAY` or `REFUND` before the exact cutoff or during an `OPEN` Dispute; no unfunded or nonterminal Job; consistent correction; wrong escrow, deployment or decision; unproven no-Job abort | application (`decide_settlement`) **and** database backstop (`fn_chain_actions_settle_backstop`) | G3 candidate §2.2 |
| Escrow terms (payer, payee, amount) and deployment come from the stored intent | adapter, and the guard's escrow and deployment equality | G3 candidate |
| Calldata and digest equal the frozen ABI encoding | A-RELAY adapter, with TV3's builder | Q6 |

The backstop is `SECURITY INVOKER` with narrow column reads only. No blanket read of oracle, dispute, receipt or key data, and no `SECURITY DEFINER` widening without an explicit scoped review.

## 8. Grants, rows and DDL this delivery needs

All of it is in [`TV2_B_SETTLE_G3_CANDIDATE.md`](TV2_B_SETTLE_G3_CANDIDATE.md): exact SQL, grant matrix, readiness pins, downgrade rule and tests, under a provisional revision id and the lane order D-LIST `0024` -> B04B-P -> B-ADMIT -> B-SETTLE. Nothing is granted or created by this PR.

## 9. Dependencies

| Dependency | Needed for | State at `112a42ab` |
|---|---|---|
| `B-ADMIT` (TV2, proposal PR #286 and its implementation branch) | funded Job link and marker, `ADMITTED` and `ABORTED_NO_JOB` decision writer and its grants, the atomic abort decision, `BIND` obligation | not merged; this delivery edits none of its files and states each need as a coordination item |
| `B-DIS` (TV2; `B-DIS-SCHEMA` `0016` is landed schema only) | `TX-OPEN-DISPUTE` and `TX-RESOLVE-DISPUTE`, corrections, the Manager's read of `disputes` | no adapter on `main` |
| `B-FIN-SCHEMA` | `chain_actions`, `escrow_intents`, `chain_escrows` | landed: `0020`, `0022`, `0023`. Anchor tables and `gpm_anchor_rw` are not |
| `C-ANCHOR` (TV3) | anchor contract and commitment vectors | `commitment_v1.py` exists; contract and ABI not frozen |
| TV3's settle builder (Q6) | `settle` calldata, selector, `SETTLE` digest, domain string, the stored-deployment target | C-ABI frozen by TV1's decision; the builder is not code on `main` |
| `A-RELAY` (TV1) | sends and closes the `SETTLE` action; `FinalizedProof` | port and `0022` adapter landed; no `SETTLE` inserting role is exercised |
| `A-RUN` (TV1) | the maintenance loop that calls the decider and owns maintenance composition (Q2) | not in this delivery |
| `A-IDX` / `A-RELAY` (TV1) | detection and quarantine of contradictory finalized escrow or action facts (Q8) | consumer of this delivery's typed evidence |
| `B-CLEAN` (TV2) | purge must not delete the facts of a funded Job with no `SETTLE` row yet; retention of the action tombstone | blocked; a placeholder test exists |
| `E-JOB`, `E-DIS` (TV5) | the terminal writers that call the obligation writers; the filing route | consumers |

## 10. Needs scoped G3

Everything in the G3 candidate (policy, guard, discovery index and six narrow `SELECT` grants to `gpm_manager_rw`), plus, separately, the anchor DDL and `gpm_anchor_rw` of section 6. Each is DDL or ACL and each needs TV1's scoped G3 on the exact SQL. The migration lane is TV2's single serial lane; the revision number and parent are assigned at G3, after D-LIST `0024`, B04B-P and B-ADMIT, and this PR chooses none. The candidate must be re-read against B-ADMIT's final writer before any file is created.

## 11. Test plan

PostgreSQL 16, real logins, barriers rather than sleeps. State is `CI` only after CI passes on the exact head; until then every row below is **written, not verified**.

| ID | Type | Oracle | State |
|---|---|---|---|
| BSET-P-01 | pure | window `[terminal_at, terminal_at + 168h)`; spring forward is 168 elapsed hours not 167, fall back not 169, exact cutoff closed, ambiguous repeated wall time resolved by `fold`, facts normalized to UTC; naive time and a clock before `terminal_at` refused (R290-01) | in this PR |
| BSET-P-02 to 08 | pure | signed outcomes after a closed window; unsigned ends refund at once; `OPEN` holds; open window holds (Q1); `REJECTED` keeps the outcome; `UPHELD` follows the effective category; deterministic | in this PR |
| BSET-P-09 | pure | inconsistent facts fail closed with no value in the error, including correction provenance (`correction_version`, `corrected_by_dispute_id`, Dispute id) (R290-04) | in this PR |
| BSET-P-10 to 12 | pure | codes 1 and 2; anchor eligibility with `bool` flags; the module imports only the standard library, reads no clock or environment | in this PR |
| BSET-T-01 to 06 | pure | port values; `SettleResult` shapes per outcome; `UndecidedObligation` covers both kinds; `replay_outcome` has no action-id input, returns the canonical identity, and a divergent decision or foreign obligation is `CONFLICT` (R290-02); the port imports no persistence | in this PR |
| BSET-C-01 to 08 | contract | against an in-memory reference model: two deciders with different proposed ids and eight barrier-joined threads end with one canonical action; lost ACK after commit and before commit settled by readback with the same id; no-Job abort refunds once under the same obligation; unbound, unknown and non-terminal get no action; holds write nothing and stay discoverable; a stored divergent decision is `CONFLICT` and unchanged; a resolved Dispute decides before the cutoff | in this PR; proves the contract, not an adapter |
| BSET-N-15 | native | unique `(kind, obligation_id)` refuses a second `SETTLE` whatever its action id and decision; two sessions racing with different ids commit exactly one | in this PR, needs only `main` |
| BSET-N-16 | native | `BIND` and `SETTLE` may share the intent id as obligation | in this PR |
| BSET-N-17 | native | `decision` is 1 or 2 and only for `SETTLE` | in this PR |
| BSET-N-18 | native | a stored `SETTLE` cannot be rewritten (decision, obligation, business id) | in this PR |
| BSET-N-19 | native | real Manager login reads the identity and recovers the stored decision from the fingerprint with no new grant; the API cannot see the row | in this PR |
| BSET-N-20 | native | G3 gap pinned fail-closed: the real Manager cannot insert `SETTLE` and cannot read `decision`, `calldata` or `business_id`; replaced by BSET-G at G3 | in this PR |
| BSET-A-01 | pure | settle action equals the frozen action-digest vectors | skipped: TV3 builder (Q6) |
| BSET-N-01 to 14 | native | lock order against filing and resolution in both commit orders; two deciders on the real adapter; cutoff race across a DST change; lost COMMIT readback; unfunded Job gets none; `OPEN` and resolution with validated provenance; Q3 hold; no-Job refund once and no race with admission; terminal obligation atomic with anchor and with a forced rollback; unsigned obligations recoverable with chain verification down; purge keeps an undecided obligation; real-login matrix; direct-SQL backstop; escrow mismatch and quarantine races | skipped, each naming B-ADMIT, B-DIS, G3, TV3, B-CLEAN, C-ANCHOR or the terminal-writer alignment |
| BSET-G-01 to 10 | native | the G3 candidate's own tests (section 8 of that file), including parity with the pure policy and the elapsed cutoff under a DST session `TimeZone` | `NOT_RUN`, written at G3 |

Inherited oracles that must stay green: FIN-11, FIN-14, FIN-20, FIN-29. No performance number is claimed.

## 12. Decisions and coordination

### 12.1 Decided by TV1 (`DEC-P3-BSETTLE-PREPARATION-01`); not reopened

| Q | Decision applied here |
|---|---|
| Q1 | 168-hour half-open window for both `PAY` and `REFUND` of signed disputable outcomes; no dispute waits until the exact cutoff; `OPEN` always blocks; a lawfully final resolution may decide earlier; no early transfer |
| Q2 | durable obligations at the terminal transition (unsigned ends too); the Manager owns the later enqueue; no unrestricted `chain_actions` insert for the API cancel path; TV2 and TV5 align the terminal writers; TV1 owns maintenance composition |
| Q3 | preserve ADR-006 holds and safe exits; defer a new `PAY` under a Worker `security_hold`, never block a valid `REFUND`; TV3 confirmation required before activation |
| Q4 | `obligation_id = intent_id`, `business_id = escrow_id`; one canonical obligation; no settlement table |
| Q5 | DB backstop required in addition to one pure policy; least privilege; real-login negative tests; parity |
| Q6 | TV3 owns the pure settle builder; TV2 consumes and verifies canonical identity; TV1 owns manifest-bound signed-transaction validation; stored deployment with approved historical-drain authority |
| Q7 | TV2/B-SETTLE owns the no-Job refund; B-ADMIT atomically decides `ABORTED_NO_JOB` and preserves its obligation and readback; unbound `FUNDED` is payer exit, no `SETTLE` |
| Q8 | A-IDX/A-RELAY own detection and quarantine of contradictions; TV2 provides typed evidence and the existing alert seam; `NOT_APPLICABLE` is not payment |
| Q9 | scoped G3 after the accepted predecessors, single TV2 lane, no competing revision |
| Q10 | B-DIS resolver atomically persists resolution, one correction and readiness; the Manager enqueues; no adjudicator authority, no second enqueuer |
| Q11 | separate `gpm_anchor_rw`; terminal writer inserts anchor obligation and salt atomically; independent retry |
| Q12 | B-CLEAN owns the retention and purge guard and the replay tombstone lifecycle; action, tombstone and backup horizons stay `PENDING_PARAMS`; no invented TTL |

### 12.2 Open coordination items (no policy is invented for them)

| Item | To | What is needed |
|---|---|---|
| C1 | TV3 | confirm the Q3 PAY-specific refinement is compatible with the prior safe-exit policy; until then no hold input exists in the policy or the guard |
| C2 | TV3 | the pure frozen-ABI settle builder (selector, calldata, `expected_digest`, `business_id`), its use of the stored deployment, and the vectors it reuses; its output feeds `SettleActionFactory` |
| C3 | TV5 | terminal writers (`E-JOB`) write no extra table today; confirm which existing rows serve as the durable obligation (5.0) and that no chain call joins the terminal transaction; cancel path gets no `chain_actions` insert |
| C4 | TV2 (B-ADMIT, #286 and its implementation branch) | `ABORTED_NO_JOB` decision, the `intent_id` shared with `BIND`, and the writer grant on `escrow_intents` decision columns; this delivery edits none of those files |
| C5 | TV2 (B-DIS) | the resolver commits resolution, the single correction and readiness atomically; its adapter and the Manager's read of `disputes` |
| C6 | TV2 (B-CLEAN) | the retention guard that keeps an undecided obligation's facts (BSET-N-11) |
| C7 | TV1 | G3 review of the candidate and the revision number and parent at G3 |

## 13. What this change does not do

- No migration, role, grant, login, DDL, workflow, Docker or Compose file. The SQL in the G3 candidate is text for review and has not been run.
- No change to `escrow_intents.py`, `0023`, D-LIST, B04B-P, B-ADMIT, B-DIS, B-CLEAN, the Phase 2 terminal writers, or any existing adapter, and no edit to the files of PRs #285, #286 or #289.
- No settle calldata, digest or ABI helper, and no copy of the C-ABI vectors.
- No PostgreSQL store adapter: it would need grants that do not exist, and the Manager is refused `SETTLE` today (BSET-N-20).
- No claim that a test passed. Nothing was run locally; CI on the exact head is the only run, and skipped tests stay skipped.
