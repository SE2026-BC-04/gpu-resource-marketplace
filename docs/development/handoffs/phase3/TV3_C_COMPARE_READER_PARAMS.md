Agent-assisted TV3 note, not a human review.

# Protected Evidence Reader: numeric parameters (PENDING_PARAMS, proposed, not production)

Delivery C-COMPARE (legacy C04A). Answers DEC-P3-CCOMPARE-READER-01 (#189 comment 7866577102): "TV3 to propose explicit bounded values based on measured latency, DB budget and existing contracts; TV5 coordinate composition."

**Revision W23 (2026-12-19).** TV1 DEC-P3-CCOMPARE-READER-G3-02 (#189 comment 7868290745, section 3) found that the total-deadline formula of the earlier draft (P5 = P4 + P1 + 2 x P2) does not bound a verdict, because one verdict acquires **two** database connections. This revision replaces it (section 1.1), withdraws the old P5 value and range, adds the cleanup and IPC terms, states the relation to the ADR-005 timers (section 5), and records the TV1 measurement requirements (section 6). No number is added: every value stays PENDING_PARAMS.

**Status: PROPOSED, NOT PRODUCTION.** Every value below is a proposal for TV1 to set. No value is measured yet: **no latency number has been measured for the real schema, real roles or a production-like database, so none is claimed** (AGENTS.md: no invented performance numbers). Today's evidence is a disposable cluster with a test-only schema; its timings are not production evidence and are not reported here. Values stay PENDING_PARAMS until TV1 approves them with the measurement in column "How to measure" attached.

Rules that hold for every parameter:
- **Required, no hardcoded production default.** The reader refuses to start (stays not ready) when any value is absent, not an integer, zero, negative, above its cap, or breaks an ordering rule below. A request to a not-ready reader is `CAPABILITY_UNAVAILABLE`; the resolver defers with its existing 15-minute retry and nothing is corrected.
- **Nothing is unbounded.** No infinite wait, no infinite retry, no "0 = no limit" (PostgreSQL's `0` for a timeout means disabled, so the reader treats `0` as invalid). The reader itself performs **zero retries**; the only retry in the system is the resolver's 15-minute grid (ADR-006; `policy.next_retry_due`).
- Values are enforced twice where possible: in the reader's own settings and, for database-side ones, as role settings on the operator-created login (so a bypassed client still cannot hold a session).

## 1. Parameters

| # | Parameter | Proposed value (bounded range) | Where enforced | How to measure / basis | Relation to other timers |
| --- | --- | --- | --- | --- | --- |
| P1 | Connection timeout (TCP + SCRAM + startup) | **2 s** (valid 1 to 5 s) | driver `connect_timeout` | Latency of opening a new reader-login connection on the target topology, p99 over a fixed sample, on the real network path; include SCRAM. Proposed = max(1 s, 4 x measured p99), rounded up, capped at 5 s | A database-driver connect, not an ADR-005 HTTP timer: the earlier draft's statement that it equals the ADR-005 2 s connect timeout is withdrawn (the 2 s figure here is only a PENDING_PARAMS proposal, no equality is claimed). Term C of the deadline formula (section 1.1), spent once per acquisition, i.e. twice per verdict |
| P2 | Statement timeout | **3 s** (valid 1 to 5 s) | role setting `statement_timeout` on the login (the provider adds no `SET`); mirrored in reader config | Native test on the real migrated schema: latency of the single snapshot statement (two PK lookups + one join, each by id), p50/p95/p99/max over N verdict calls, with and without the exclusive fence held by a writer (the reader takes no lock, so it must not change). Proposed = max(1 s, 10 x measured p99), capped at 5 s | Term S of the deadline formula (section 1.1), spent once per acquisition, i.e. twice per verdict; it must satisfy `2 x (P4 + P1 + P2) <= P5`. The resolver's own lock and statement timeouts (injected into `PostgresDisputeResolution`; `api/app.py` sets 5 s lock / 10 s statement for other paths) apply to the locked recheck, not to the verdict call; they are larger than P2 so the reader refuses first |
| P3 | Lock timeout | **1 s** (valid 0.5 to 2 s) | role setting `lock_timeout` | The reader takes no row, advisory or table lock; the only lock it can wait on is a table-level `ACCESS EXCLUSIVE` held by DDL (0031 upgrade/downgrade lock the three tables for up to their own 10 s `lock_timeout`). Measure: native test with a concurrent `LOCK TABLE ... ACCESS EXCLUSIVE`; the read must be refused within P3 and surface as `CAPABILITY_UNAVAILABLE` | `P3 < P2`. Smaller than the resolver's lock timeout and than the 10 s migration lock, so a DDL window is shed quickly and never queues readers |
| P4 | Pool acquisition timeout | **2 s** (valid 0.5 to 3 s) | reader pool setting | Pool saturation test: with P7 requests in flight, an extra request must fail within P4 (and with the in-flight cap of P8, it is refused immediately, never queued, so P4 is the safety bound only) | Term A of the deadline formula (section 1.1), spent once per acquisition, i.e. twice per verdict. The hard deadline cannot interrupt a pool wait or a connect (section 1.1); A is enforced only by the pool setting of the injected connection factory |
| P5 | End-to-end verdict deadline (`deadline_ms`) | **PENDING_PARAMS, no value.** The earlier proposal (10 s, valid range 5 to 15 s, Manager client timeout 11 s) is **withdrawn**: it assumed one acquisition per statement pair and is not a bound | Reader hard deadline per request (the verdict runs in a worker thread; at the deadline the caller gets `CAPABILITY_UNAVAILABLE`, the ledger refuses any further acquisition and every open connection is cancelled). Rule: `P5 >= 2 x (P4 + P1 + P2)` (section 1.1), else the configuration is invalid | Not a latency proposal. Measure A, C, S under section 6, then set P5 from the formula plus a stated margin; the multiple and N go with the number. The old 15 s ceiling and 5 s floor of the valid range are withdrawn with it | The reader answers within `P5 + P12`; a client must wait at least `P5 + P12 + P13` (section 1.1). Both must stay far below the 900 s retry grid. Called **outside every resolver lock** (DEC-P3-BDIS-COMPARE-CALL-05), so it never extends a row-lock or fence hold. Resolver polling is per Dispute; the throughput bound is in P8 |
| P6 | Idle-in-transaction timeout (extra) | **5 s** (valid 2 to 10 s) | role setting `idle_in_transaction_session_timeout` | The provider calls `rollback()` after every read, so a session should never idle in a transaction; this is a backstop against a stuck client | `>= P2` is not required; must be `< P5` |
| P7 | Pool size / overflow | **size 2, overflow 0** (valid size 1 to 4, overflow 0 only) | reader pool | Equal to the in-flight cap P8; overflow is forbidden so the DB connection count is exactly bounded | Bounds database connections held by the reader (P9) |
| P8 | In-flight request cap | **2**, no queue (valid 1 to 4) | reader listener | Throughput: verdict rate needed is bounded by the number of OPEN Disputes due per 15-minute pass. Measure: native test with P8+1 concurrent requests; the extra one must be refused at once and not wait. Capacity = P8 / (measured mean verdict latency); check it exceeds the MVP Dispute volume per 15 minutes (benchmark population is 736 VUs; the Dispute rate is a TV1/TV5 figure, not assumed here) | Excess is shed to `CAPABILITY_UNAVAILABLE`, not waited on; the resolver retries in 15 minutes |
| P9 | Login connection limit | **`CONNECTION LIMIT 4`** (valid 2 to 6) | role `CONNECTION LIMIT` on the login | = pool size P7 (2) + 1 for the readiness self-check + 1 headroom for a restart/rotation overlap. Budget: must fit the cluster's `max_connections` together with the API, Manager and operator pools; the total is a TV5/TV2 composition figure to be filled from the measured connection budget (PENDING) | Hard database-side cap if the reader's own pool config is bypassed |
| P10 | Idle connection recycle (extra) | **300 s** (valid 60 to 900 s) | reader pool | Not latency-critical; prevents holding a credential-bearing connection indefinitely and picks up a rotated password at the next connect | `< 900 s` so every connection is recycled within one 15-minute pass |
| P11 | Request body cap (extra) | **512 bytes** (fixed bound) | reader listener | Three UUIDs and framing are well under this | n/a |
| P12 | Cleanup bound (`cleanup_ms`) | **PENDING_PARAMS, no value** | reader deadline wrapper | Time from the deadline until every open connection has been cancelled (`cancel_safe`) and the slot freed. Measure: native test with a statement blocked by `ACCESS EXCLUSIVE` DDL, deadline reached, time until the backend is gone (N, p50/p95/p99/max) | Term K of section 1.1: the reader always answers within `P5 + P12` |
| P13 | IPC overhead allowance (`ipc_overhead_ms`) | **PENDING_PARAMS, no value** | Manager client total timeout, with P5 + P12 | Measure over the real private network path between the Manager client and the reader service (request, auth check, parse, response; TLS handshake if used): N, p50/p95/p99/max | Term I of section 1.1: a client total timeout below `P5 + P12 + P13` can cut off a good answer |

### 1.1 Total verdict deadline (replaces the earlier P5)

**Why the earlier formula is wrong.** One verdict calls the connection factory **twice**, one call after the other: the first connection takes the read, and the second is the in-provider **confirmation snapshot**. Connection reuse was not adopted, because the confirmation has to be an independent snapshot taken after the comparison (`ACQUISITIONS_PER_VERDICT = 2` in `repositories/protected_reader.py`; per-verdict ledger and counters in `repositories/protected_reader_deadline.py`; arithmetic in `disputes/reader_config.py`). Each acquisition can spend the pool wait (A = P4), the connect (C = P1) and the statement (S = P2). The earlier P5 counted A and C once and only S twice, so with a slow pool or connect it under-counted the worst case by `P4 + P1`.

**Terms.**

| Term | Parameter | Meaning |
| --- | --- | --- |
| A | P4 pool acquisition timeout | Wait for a pooled connection, per acquisition |
| C | P1 connect timeout | TCP + SCRAM + startup, per acquisition |
| S | P2 statement timeout | The one snapshot statement, per acquisition |
| K | P12 cleanup bound | Cancel every open connection and free the slot after the deadline |
| I | P13 IPC overhead allowance | Request, authentication, parsing and response over the private HTTP path, outside the verdict itself |
| D | P5 verdict deadline | Hard deadline of one verdict inside the reader |

**Relations (all inputs PENDING_PARAMS).**

```
required deadline   D  >= 2 x (A + C + S)         # 2 = ACQUISITIONS_PER_VERDICT
reader response     R   = D + K                    # the reader always answers within R
client timeout floor F  = R + I = D + K + I        # a Manager client total timeout below F can cut off a good answer
```

`D < 2 x (A + C + S)` is a refused configuration (`DEADLINE_TOO_SHORT`); a client timeout is configured at or above F, never below it. The deadline always wins: a verdict that ends after D is discarded and the caller gets `CAPABILITY_UNAVAILABLE`.

**What D cannot do.** The deadline interrupts the statement (by cancellation) and the cleanup, but it **cannot interrupt the pool wait or the TCP/SCRAM connect** of the injected connection factory. A and C are bounded only by the pool and driver settings that the caller declares in the budget; if those settings are looser than the declared A and C, the formula is not a bound. A connection that returns after D is closed at once, because the ledger refuses it. The in-flight slot is freed only when the worker has really ended, so the number of in-flight verdicts, and with it the reader's connection use, stays bounded by P8 even if a database call hangs. The connection count itself is bounded by the pool (P7) and the role limit (P9), and is measured, not derived from the acquisition count (section 6).

**Arithmetic check without new numbers.** With the earlier PENDING_PARAMS proposals for P4, P1 and P2 (2 s, 2 s, 3 s) the rule gives `D >= 2 x (2 + 2 + 3) = 14 s` before K and I, which does not fit the withdrawn 10 s deadline, the withdrawn 5 to 15 s range or the 11 s client timeout. This only shows the old P5 was wrong. It is **not** a new proposal: P1, P2 and P4 are themselves unmeasured and P5, P12 and P13 are left empty until section 6 produces evidence.

**Relation to the 15-minute retry.** A deferred verdict still costs one attempt on the resolver's 900 s grid (ADR-006, `disputes/policy.py`); F must stay far below 900 s so that one attempt never overlaps the next. The reader itself performs zero retries.

**Relation to the resolver lock timeout.** The verdict is called with no transaction and no lock held. The resolver's lock timeout and statement timeout apply to the later locked recheck of the version pair, not to D, F or any term above. D, K and I therefore add wall-clock time to one attempt and never lock time, so no change to a resolver timeout is proposed.

## 2. Validation rules (fail closed at start-up)

1. All thirteen values present, integers (milliseconds or counts), inside their valid ranges (P5, P12 and P13 have no proposed range yet: they are required inputs supplied by the operator, with the structural ceiling of the code only).
2. `P3 < P2`, `P6 < P5`, `P5 >= 2 x (P4 + P1 + P2)` (replaces `P5 >= P4 + P1 + 2 x P2`; `P2 <= P5 / 2` and the `P5 + 1 s <= 15 s` ceiling are withdrawn with the old P5), `P7 = P8`, `P9 >= P7 + 1`, `P5 + P12 + P13 < 900 s`, and a Manager client total timeout `>= P5 + P12 + P13`.
3. Role-side settings (`P2, P3, P6, P9`) are read back at readiness (`SHOW` / `pg_roles` role settings of the reader login) and must equal the configured values; drift = not ready.
4. A configuration that fails any rule leaves the reader not ready; there is no fallback value and no "use defaults" path.

## 3. How the numbers are to be measured (all NOT_RUN today)

- **Where:** a native test on a disposable cluster that carries the **real migrated schema and real roles** once TV2's 0031 is approved and run there (the current test-only schema is not evidence). Same host class as the intended deployment; report host class, PostgreSQL 16 patch, row counts.
- **What:** (a) connection establishment latency with SCRAM (P1); (b) per-statement latency of the single snapshot statement, p50/p95/p99/max over a stated N, cold and warm pool (P2); (c) behaviour under a concurrent exclusive fence holder (the read must not slow), under `ACCESS EXCLUSIVE` DDL (refused within P3), and under pool saturation (refused at once, P4/P8); (d) end-to-end verdict latency through the real IPC, with the observed number of connection acquisitions per verdict (it must equal 2: `stats.acquisitions`), the cleanup time after a deadline (P12) and the IPC overhead (P13); (e) connection count at idle, at P8 load and during restart (P9).
- **Rule to turn a measurement into a value:** proposed value = the formula in the table (a multiple of the measured p99, rounded up, never above the cap). The measurement report must give raw N, p50/p95/p99/max and the multiple used; the value is not accepted without it.
- **DB budget:** the reader adds at most P9 connections. TV5 and TV2 sum the budgets of API, Manager, reader and operator against `max_connections` and the headroom policy; this draft does not know that total and does not assume it. TV1 requires that this budget and the expected Dispute load are coordinated with TV2 and TV5 **before** any numeric value is proposed for approval (section 6).
- **Existing contracts used as anchors (not invented):** the ADR-005 timers, which are not changed (section 5); the 15-minute adjudication retry grid (ADR-006, `disputes/policy.py`); the resolver's per-path `lock_timeout_ms` / `statement_timeout_ms` (injected, `PostgresDisputeResolution`); the 0031 packet's 10 s `lock_timeout` for migration locks.

## 4. Relation to the resolver

The resolver reads the subject unlocked, calls the verdict port with **no transaction and no lock held**, then takes its canonical locks and the shared evidence fence and re-reads the version pair under them. The reader's bounds therefore cost only wall-clock time of one attempt (at most the client floor F = P5 + P12 + P13, section 1.1), never lock time. Because the resolver's own lock and statement timeouts are larger than P2/P3, a slow reader is refused by the reader first. A refused, timed-out or unavailable reader yields `CAPABILITY_UNAVAILABLE`, the Dispute stays OPEN, `attempts` increases and the next attempt is on the 900 s grid; no correction is applied, none is `RESOLVED`. Dispute SLAs (warning within 1 h of detection, CRITICAL at 24 h, OPEN evidence held past 23 days) are untouched: one deferred attempt costs about 15 minutes against a 24 h CRITICAL threshold, i.e. roughly 96 attempts before CRITICAL.

## 5. Relation to the ADR-005 timers (no existing transport timer is changed)

Read from `docs/architecture/decisions/ADR-005-retry-timeout-internal-auth.md` (ACCEPTED, Option B). Its timers are: `DISPATCH_POLL_INTERVAL` 2 s, `CLAIM_LEASE` 30 s (fenced), `HTTP_CONNECT_TIMEOUT` 2 s, `HTTP_TOTAL_TIMEOUT` 5 s, persisted backoff `min(2^n, 30)` = 2, 4, 8, 16, 30 s, the lost-result probe at `finish_due_at + 10 s`, and the Job hard deadline at `finish_due_at + 120 s`.

- **Nothing in this document changes, replaces or borrows any of those values.** They govern Job dispatch (Manager to Simulator) and result callback (Simulator to API) and stay exactly as accepted. No ADR-005 timer is edited, and no reader value is derived from one (the earlier "equals the 2 s connect timeout" remark is withdrawn, see P1).
- The reader IPC is a **different call on a different path**: Manager client to the isolated Protected Evidence Reader, made by the Dispute resolver, not by the Job dispatcher. It uses its own client total timeout F (section 1.1) and its own direction-specific secret. It is not one of the ADR-005 HTTP calls and does not run under their 2 s / 5 s.
- Consequence to be decided, not assumed: F is expected to exceed 5 s once measured values are known, because it contains two full acquisitions plus cleanup and IPC. If TV1 prefers that the reader IPC fits the ADR-005 5 s total, the constraint becomes `2 x (A + C + S) + K + I <= 5 s`, which bounds P1, P2 and P4 instead of F; that is a TV1 decision recorded in section 7. Until then neither reading is applied.
- The reader IPC does not enter the Job lifecycle: no poll tick, lease, backoff, probe or Job hard deadline waits on a verdict, and no Job or Listing lock is held across it.
- The resolver's 900 s grid (ADR-006) and the Dispute SLAs (warning within 1 h of detection, CRITICAL at 24 h, OPEN evidence held past 23 days) are untouched.

## 6. TV1 requirements for the measurement and the numbers (DEC-P3-CCOMPARE-READER-G3-02, section 3)

Source: #189 comment 7868290745, section 3. Recorded here so that no number is proposed without them.

1. **All numeric operating parameters stay PENDING_PARAMS.** Test-only values may be injected on disposable environments; there are no production defaults.
2. **The total deadline accounts for every step** (every acquisition, connect, read, cleanup and IPC overhead) and is enforced by a real hard deadline with cancellation and bounded resource cleanup. This is section 1.1; the implementation is in `protected_reader_deadline.py` and `reader_config.py`.
3. **The concurrency cap is not a request-rate limit.** P8 bounds requests in flight; it does not bound requests per second or per 15-minute pass. A request over the cap is refused at once (`CAPABILITY_UNAVAILABLE`), and no rate limit is claimed or proposed here. If an arrival-rate bound is needed, it is a separate decision for TV1 (and TV5 for the caller).
4. **Reconcile with ADR-005 explicitly; no silent change to an existing transport timer.** Section 5.
5. **Measure** against the **real 0031 schema and roles** (not the test-only schema), over the **private IPC** and under **representative contention**, and report: N, latency distributions (p50/p95/p99/max), saturation behaviour, DDL timeout behaviour (P3) and recovery, and connection counts (idle, at P8 load, during restart).
6. **Coordinate the DB connection budget and the expected Dispute load with TV2 and TV5 before proposing numeric values for approval.** P7, P8 and P9 depend on it; because each verdict acquires twice, the budget is set from the measured connection counts and churn (item 5), not from P7 alone.
7. The author's tests on the test-only schema are not real ACL evidence, not R291-03 and not integrated acceptance. Until authorized integrated activation, the fail-closed `NoTrustedEvidence` / `UnavailableSource` defaults stay.

## 7. Open items and who decides

1. TV1 sets or amends each value; none is final. The corrected deadline rule (section 1.1) and the ADR-005 reading (section 5: separate path with its own F, or bounded to the 5 s total) need a TV1 decision.
2. Measured evidence on the real schema is blocked until 0031 G3 is disposed and run natively (TV2 + TV3 together); until then every number stays PENDING_PARAMS.
3. DB connection budget (sum of API/Manager/reader/operator against `max_connections`): TV5 with TV2.
4. Expected Dispute rate per 15-minute pass (to check P8 capacity): TV1/TV5 figure; this draft does not assume one.
5. Whether the Manager client total timeout (at or above F) and the IPC overhead allowance P13 live in the Manager adapter configuration (TV5 composition) or in a shared setting. The earlier fixed 1 s client margin is withdrawn with the old P5.
