Agent-assisted TV3 note, not a human review.

# Protected Evidence Reader: numeric parameters (PENDING_PARAMS, proposed, not production)

Delivery C-COMPARE (legacy C04A). Answers DEC-P3-CCOMPARE-READER-01 (#189 comment 7866577102): "TV3 to propose explicit bounded values based on measured latency, DB budget and existing contracts; TV5 coordinate composition."

**Status: PROPOSED, NOT PRODUCTION.** Every value below is a proposal for TV1 to set. No value is measured yet: **no latency number has been measured for the real schema, real roles or a production-like database, so none is claimed** (AGENTS.md: no invented performance numbers). Today's evidence is a disposable cluster with a test-only schema; its timings are not production evidence and are not reported here. Values stay PENDING_PARAMS until TV1 approves them with the measurement in column "How to measure" attached.

Rules that hold for every parameter:
- **Required, no hardcoded production default.** The reader refuses to start (stays not ready) when any value is absent, not an integer, zero, negative, above its cap, or breaks an ordering rule below. A request to a not-ready reader is `CAPABILITY_UNAVAILABLE`; the resolver defers with its existing 15-minute retry and nothing is corrected.
- **Nothing is unbounded.** No infinite wait, no infinite retry, no "0 = no limit" (PostgreSQL's `0` for a timeout means disabled, so the reader treats `0` as invalid). The reader itself performs **zero retries**; the only retry in the system is the resolver's 15-minute grid (ADR-006; `policy.next_retry_due`).
- Values are enforced twice where possible: in the reader's own settings and, for database-side ones, as role settings on the operator-created login (so a bypassed client still cannot hold a session).

## 1. Parameters

| # | Parameter | Proposed value (bounded range) | Where enforced | How to measure / basis | Relation to other timers |
| --- | --- | --- | --- | --- | --- |
| P1 | Connection timeout (TCP + SCRAM + startup) | **2 s** (valid 1 to 5 s) | driver `connect_timeout` | Latency of opening a new reader-login connection on the target topology, p99 over a fixed sample, on the real network path; include SCRAM. Proposed = max(1 s, 4 x measured p99), rounded up, capped at 5 s | Equals the 2 s connect timeout of ADR-005 internal HTTP; part of the end-to-end sum (P5) |
| P2 | Statement timeout | **3 s** (valid 1 to 5 s) | role setting `statement_timeout` on the login (the provider adds no `SET`); mirrored in reader config | Native test on the real migrated schema: latency of the single snapshot statement (two PK lookups + one join, each by id), p50/p95/p99/max over N verdict calls, with and without the exclusive fence held by a writer (the reader takes no lock, so it must not change). Proposed = max(1 s, 10 x measured p99), capped at 5 s | Must be `<=` P5 / 2; resolver statement timeout (5 s lock / 10 s statement in `app.py` for other paths) is larger, so the reader fails first |
| P3 | Lock timeout | **1 s** (valid 0.5 to 2 s) | role setting `lock_timeout` | The reader takes no row, advisory or table lock; the only lock it can wait on is a table-level `ACCESS EXCLUSIVE` held by DDL (0031 upgrade/downgrade lock the three tables for up to their own 10 s `lock_timeout`). Measure: native test with a concurrent `LOCK TABLE ... ACCESS EXCLUSIVE`; the read must be refused within P3 and surface as `CAPABILITY_UNAVAILABLE` | `P3 < P2`. Smaller than the resolver's lock timeout and than the 10 s migration lock, so a DDL window is shed quickly and never queues readers |
| P4 | Pool acquisition timeout | **2 s** (valid 0.5 to 3 s) | reader pool setting | Pool saturation test: with P7 requests in flight, an extra request must fail within P4 (and with the in-flight cap of P8, it is refused immediately, never queued, so P4 is the safety bound only) | Part of the end-to-end sum (P5) |
| P5 | End-to-end verdict deadline | **10 s** (valid 5 to 15 s) | reader hard deadline per request; Manager client total timeout = P5 + 1 s margin (**11 s**) | A verdict is two reads (read + in-provider confirmation, each one statement). Worst case = P4 + P1 + 2 x P2 = 2 + 2 + 6 = **10 s** with the proposed values. Rule: P5 `>=` P4 + P1 + 2 x P2, else the configuration is invalid; the deadline wins and the call is `CAPABILITY_UNAVAILABLE` | `P5 << 900 s` (the 15-minute retry): a deferred verdict loses at most ~11 s out of 900 s. Called **outside every resolver lock** (DEC-P3-BDIS-COMPARE-CALL-05), so P5 never extends a row-lock or fence hold. Resolver polling is per Dispute: with in-flight cap P8, the throughput bound is below |
| P6 | Idle-in-transaction timeout (extra) | **5 s** (valid 2 to 10 s) | role setting `idle_in_transaction_session_timeout` | The provider calls `rollback()` after every read, so a session should never idle in a transaction; this is a backstop against a stuck client | `>= P2` is not required; must be `< P5` |
| P7 | Pool size / overflow | **size 2, overflow 0** (valid size 1 to 4, overflow 0 only) | reader pool | Equal to the in-flight cap P8; overflow is forbidden so the DB connection count is exactly bounded | Bounds database connections held by the reader (P9) |
| P8 | In-flight request cap | **2**, no queue (valid 1 to 4) | reader listener | Throughput: verdict rate needed is bounded by the number of OPEN Disputes due per 15-minute pass. Measure: native test with P8+1 concurrent requests; the extra one must be refused at once and not wait. Capacity = P8 / (measured mean verdict latency); check it exceeds the MVP Dispute volume per 15 minutes (benchmark population is 736 VUs; the Dispute rate is a TV1/TV5 figure, not assumed here) | Excess is shed to `CAPABILITY_UNAVAILABLE`, not waited on; the resolver retries in 15 minutes |
| P9 | Login connection limit | **`CONNECTION LIMIT 4`** (valid 2 to 6) | role `CONNECTION LIMIT` on the login | = pool size P7 (2) + 1 for the readiness self-check + 1 headroom for a restart/rotation overlap. Budget: must fit the cluster's `max_connections` together with the API, Manager and operator pools; the total is a TV5/TV2 composition figure to be filled from the measured connection budget (PENDING) | Hard database-side cap if the reader's own pool config is bypassed |
| P10 | Idle connection recycle (extra) | **300 s** (valid 60 to 900 s) | reader pool | Not latency-critical; prevents holding a credential-bearing connection indefinitely and picks up a rotated password at the next connect | `< 900 s` so every connection is recycled within one 15-minute pass |
| P11 | Request body cap (extra) | **512 bytes** (fixed bound) | reader listener | Three UUIDs and framing are well under this | n/a |

## 2. Validation rules (fail closed at start-up)

1. All eleven values present, integers (milliseconds or counts), inside their valid ranges.
2. `P3 < P2`, `P2 <= P5 / 2`, `P6 < P5`, `P5 >= P4 + P1 + 2 x P2`, `P7 = P8`, `P9 >= P7 + 1`, `P5 + 1 s <= 15 s`, `P5 < 900 s`.
3. Role-side settings (`P2, P3, P6, P9`) are read back at readiness (`SHOW` / `pg_roles` role settings of the reader login) and must equal the configured values; drift = not ready.
4. A configuration that fails any rule leaves the reader not ready; there is no fallback value and no "use defaults" path.

## 3. How the numbers are to be measured (all NOT_RUN today)

- **Where:** a native test on a disposable cluster that carries the **real migrated schema and real roles** once TV2's 0031 is approved and run there (the current test-only schema is not evidence). Same host class as the intended deployment; report host class, PostgreSQL 16 patch, row counts.
- **What:** (a) connection establishment latency with SCRAM (P1); (b) per-statement latency of the single snapshot statement, p50/p95/p99/max over a stated N, cold and warm pool (P2); (c) behaviour under a concurrent exclusive fence holder (the read must not slow), under `ACCESS EXCLUSIVE` DDL (refused within P3), and under pool saturation (refused at once, P4/P8); (d) end-to-end verdict latency through the real IPC (P5); (e) connection count at idle, at P8 load and during restart (P9).
- **Rule to turn a measurement into a value:** proposed value = the formula in the table (a multiple of the measured p99, rounded up, never above the cap). The measurement report must give raw N, p50/p95/p99/max and the multiple used; the value is not accepted without it.
- **DB budget:** the reader adds at most P9 connections. TV5 and TV2 sum the budgets of API, Manager, reader and operator against `max_connections` and the headroom policy; this draft does not know that total and does not assume it.
- **Existing contracts used as anchors (not invented):** ADR-005 2 s connect / 5 s total for internal HTTP; the 15-minute adjudication retry grid (ADR-006, `disputes/policy.py`); the resolver's per-path `lock_timeout_ms` / `statement_timeout_ms` (injected, `PostgresDisputeResolution`); the 0031 packet's 10 s `lock_timeout` for migration locks.

## 4. Relation to the resolver

The resolver reads the subject unlocked, calls the verdict port with **no transaction and no lock held**, then takes its canonical locks and the shared evidence fence and re-reads the version pair under them. The reader's bounds therefore cost only wall-clock time of one attempt (at most P5, plus the 1 s client margin), never lock time. Because the resolver's own lock and statement timeouts are larger than P2/P3, a slow reader is refused by the reader first. A refused, timed-out or unavailable reader yields `CAPABILITY_UNAVAILABLE`, the Dispute stays OPEN, `attempts` increases and the next attempt is on the 900 s grid; no correction is applied, none is `RESOLVED`. Dispute SLAs (warning within 1 h of detection, CRITICAL at 24 h, OPEN evidence held past 23 days) are untouched: one deferred attempt costs about 15 minutes against a 24 h CRITICAL threshold, i.e. roughly 96 attempts before CRITICAL.

## 5. Open items and who decides

1. TV1 sets or amends each value; none is final.
2. Measured evidence on the real schema is blocked until 0031 G3 is disposed and run natively (TV2 + TV3 together); until then every number stays PENDING_PARAMS.
3. DB connection budget (sum of API/Manager/reader/operator against `max_connections`): TV5 with TV2.
4. Expected Dispute rate per 15-minute pass (to check P8 capacity): TV1/TV5 figure; this draft does not assume one.
5. Whether the Manager client margin (1 s) and timeout live in the Manager adapter configuration (TV5 composition) or in a shared setting.
