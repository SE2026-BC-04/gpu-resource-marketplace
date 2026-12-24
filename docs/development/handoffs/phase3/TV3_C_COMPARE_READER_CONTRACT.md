Agent-assisted TV3 note, not a human review.

# Protected Evidence Reader: isolation and redaction contract (PROPOSED, not an authorization)

Delivery C-COMPARE (legacy C04A). Answers DEC-P3-CCOMPARE-READER-01 (#189 comment 7866577102, Q7) and DEC-P3-BDIS-0031-DESIGN-01 item "TV3" (#189 comment 7867026526). Companion drafts: `pr_reader_params_DRAFT.md` (numbers, PENDING_PARAMS) and `reply_tv2_0031_DRAFT.md`.

Update (W22, DEC-P3-CCOMPARE-READER-G3-02, #189 comment 7868290745): TV1 selected **option B** (authenticated internal HTTP, dedicated private network, no published port) and approved the pair `EvidenceVersion` and the limited ACL. The code of section 12 implements the service, the Manager client, the hard deadline and the SQL qualification. Parameters below stay **PROPOSED / PENDING_PARAMS**; no activation, deployment, secret, Compose file, migration, grant or login was created.

Status: **PROPOSED.** Nothing here is a migration, role, login, grant, secret, deployment file or endpoint, and nothing was applied anywhere. `NoTrustedEvidence` / `UnavailableSource` stay the fail-closed defaults until an integrated acceptance. No production choice is made below: where two options are listed, the choice belongs to TV1 (with TV5 for composition).

Base: provider code `backend/src/gpu_marketplace/repositories/protected_reader.py` (injected connection factory, one statement per read, every database error becomes `CAPABILITY_UNAVAILABLE`), plus the C-COMPARE commit that adds the `receipt_version` seam (pair form of D2 option (b)).

## 0. Crosswalk with packet 0031 revision 2, section 3.4 (reader columns)

`receipt_version` is a required keyword with no default on `PostgresEvidenceSource`, `ProtectedReferenceProvider` and `BoundedReferenceProvider` (TV1 7956196344, 7960238150). `True` is the pair form and the only production form. `False` is test-only and also needs `allow_single_version_for_tests=True`. File and line numbers below are from the original revision.

| Table | Packet 3.4 column | Provider SELECT (single-version form, test-only, file:line) | Pair form (`receipt_version=True`) | Verdict |
| --- | --- | --- | --- | --- |
| `simulation_references` | `job_id` | `r.job_id` (`protected_reader.py:47`) | same (`:63`) | matches |
| | `algorithm_version` | `r.algorithm_version` (`:47`) | same (`:63`) | matches |
| | `expected_outcome` | `r.expected_outcome` (`:47`) | same | matches |
| | `expected_failure_reason` | `r.expected_failure_reason` (`:47`) | same | matches |
| | `expected_digest` | `r.expected_digest` (`:47`) | same | matches |
| | `evidence_version` | `r.evidence_version` (`:48`) | `:64` | matches |
| `signed_results` | `result_id` | `s.result_id` (`:46`) | `:62` | matches |
| | `job_id` | `s.job_id` (`:46`) | same | matches |
| | `outcome` | `s.outcome` (`:46`) | same | matches |
| | `failure_reason` | `s.failure_reason` (`:46`) | same | matches |
| | `result_digest` | `s.result_digest` (`:46`) | same | matches |
| | `evidence_version` (D2 b) | not selected in the test-only form | `s.evidence_version` (`:64`) | matches in the pair form, the only production form |
| `disputes` | `id`, `job_id`, `signed_result_id`, `status` | `d.id, d.job_id, d.signed_result_id, d.status` (`:45`) | `:61` | matches |

- **Extra columns: none.** The provider selects nothing outside the packet list. `seed_value`, `created_at`, `payload_jcs_raw`, `original_envelope_raw`, `signature_raw` and any `disputes` reason/client column are never named; there is no `*` (asserted by `test_the_statement_names_exactly_the_proposed_columns_and_never_the_seed` and `test_the_pair_statement_adds_exactly_the_receipt_version_and_never_the_seed`). No raw receipt bytes are read.
- **Missing:** only `signed_results.evidence_version`, deliberately, until the real column exists (seam, default off).
- **Join shape differs from packet section 5** (not a column mismatch): packet 5 joins the two tables on `job_id` and checks `result_id`; the provider reads the Dispute first and LEFT JOINs the receipt by `disputes.signed_result_id` and the reference by `disputes.job_id`. This keeps the refusals precise (no receipt -> `EVIDENCE_UNAVAILABLE`, no reference -> `REFERENCE_UNAVAILABLE`, a receipt of another Job -> `IDENTITY_MISMATCH`). Both read the same pair in one statement, so TV2's Manager re-read (section 5 of the packet) is comparable with the pair the provider returns.
- **Gap found in the packet (section 3.4 / section 4), please fix:** the reader group is granted column `SELECT` only. Existing grants in this repo give each group `CONNECT` on the database and `USAGE` on schema `public` explicitly (migrations 0002 line 333, 0012 line 372). With no `USAGE` on `public` nothing resolves for the reader (our native test needed it). Packet 3.4 and the ACL table list neither; add both to the group and to readiness, and keep `CREATE` on `public` and `TEMPORARY` on the database refused (as 0007/0012 verify).

## 1. Process identity

- A **dedicated Protected Evidence Reader process**: its own OS process, own container/unit, own PostgreSQL login, own IPC secret. It is not the API, not the Manager, not the Worker Simulator, and not a thread or library inside any of them. The Manager receives no database credential and no connection factory for it (Q7).
- It is a **fourth process of the same modular-monolith backend**, not a new business service: no new domain, no public route, no own database, no new table. It imports only the provider (`repositories.protected_reader`), the comparison module and a minimal listener; it must not import the repositories or the domain package of the API/Manager (same boundary rule as the Simulator).
- **Open for TV1/TV5:** AGENTS.md says "no new service without explicit permission". Q7 selects a dedicated process, but a separate Compose service / unit is a deployment decision. This draft assumes a separate process on a private network or socket and asks for that to be confirmed explicitly (question 1 in the list at the end).
- Runs with a read-only filesystem and no write path except a pid/socket location; no shell, no debugger port.

## 2. Transport and authentication of the verdict-only IPC (option B selected by TV1; option A kept for the record)

Common to both: one request type, one response type, strict body (section 3), no streaming, no batch, no admin or health route that returns data (health is a bare readiness code, section 7). Never reachable from a browser, the API or the Simulator. No public endpoint.

**Option A: Unix domain socket in a private directory.**
- Pros: no network surface at all; access is the filesystem permission of one directory shared only between the Manager and the reader; the peer credentials (`SO_PEERCRED`) can be checked on Linux in addition to a secret; no port to firewall.
- Cons: Linux/container only (our Windows development machine cannot run it natively, so tests need a stand-in transport); the shared volume couples two deployments; peer-credential check is not portable; harder to run in a plain CI job.
- Authentication: directory/socket mode 0600 for the Manager's user, peer-uid check, plus an application-level request MAC with a dedicated secret (so a compromised process of the same user without the secret still fails).

**Option B (SELECTED by TV1): HTTP on a private (non-published) container network, one dedicated Bearer secret.**
- Pros: same shape as the existing authenticated internal HTTP of ADR-005 (direction-specific >= 256-bit service secret, strict timeouts); portable to Windows development and CI; trivial to test with the same stack.
- Cons: a network listener exists; network reachability must be restricted to the Manager (private network, no published port) and the secret travels in a header (TLS or a mutually trusted private network is then needed; mTLS adds certificate lifecycle); more surface for a misconfiguration (published port, shared network with the API).
- TLS: required where the network crosses a trust boundary; isolation and confidentiality of the private network are to be verified and documented by the composition (TV5). Not proved by this code (NOT_RUN).
- Authentication: `Authorization: Bearer` with a **new, direction-specific secret (Manager -> Reader)**, >= 256 bits, **distinct** from the JWT secret, the two ADR-005 internal service tokens and any Worker key; constant-time comparison; no token in a URL, query string, log or error.

Either option: Manager is the only client; the secret is checked before the body is parsed; a failed check returns a uniform answer with no detail (status only, no JSON explaining why); repeated failures are rate-limited by the concurrency cap (section 8), not by a retry loop.

## 3. Subject authorization and the response (what crosses the boundary)

Request: exactly three UUIDs in canonical lowercase form, `dispute_id`, `job_id`, `signed_result_id` (the landed `DisputeSubject`), and nothing else. Strict parsing: reject any extra key, duplicate key, wrong type, non-canonical UUID, trailing data or a body over a small fixed size (proposed 512 bytes). Not accepted: SQL, column names, table names, filters, paging, free text.

Authorization is by **binding, not by role**: the reader reads the Dispute by id from the database and compares the stored `job_id` and `signed_result_id` with the request; a mismatch is `IDENTITY_MISMATCH`, an unknown or not OPEN Dispute is `SUBJECT_NOT_ELIGIBLE`. A caller therefore cannot ask about an arbitrary Job/receipt pair, cannot probe a Job that has no OPEN Dispute, and cannot enumerate (every refusal is one of the closed codes below and carries no row value).

Response (success): `{ verdict: MATCH | MISMATCH, expected_category (present exactly for MISMATCH), evidence_version (reference UUID, and receipt UUID when the pair form is on), rule_revision }`. This is the landed `ProtectedVerdict`. Nothing else: **no raw field** (no digest, outcome, failure reason, algorithm version or seed), **no credential**, **no row**, **no SQL, error text, hostname, role name or version string**.
- `expected_category` is the coarse category of the reference (it is what the net delta needs). It is part of the landed verdict contract; TV1 please confirm it counts as "verdict" for this boundary (question 3).
- The two version UUIDs are random opaque identities the Manager can already read under its own narrow `SELECT` (option A of Q2); returning them adds no new knowledge and lets the Manager compare with its locked re-read.

Response (refusal): a closed typed code only: `SUBJECT_NOT_ELIGIBLE`, `IDENTITY_MISMATCH`, `EVIDENCE_UNAVAILABLE`, `REFERENCE_UNAVAILABLE`, `REFERENCE_UNSUPPORTED`, `CAPABILITY_UNAVAILABLE` (the landed `Refusal`). Every other condition, including authentication failure, malformed request, timeout, overload, pool exhaustion, database error, drifted readiness, missing or invalid configuration and shutdown, reaches the Manager's adapter as `CAPABILITY_UNAVAILABLE` and the resolver defers with its existing 15-minute retry. The client adapter also maps any transport failure, unparsable or unexpected response (wrong shape, unknown code, extra field) to `CAPABILITY_UNAVAILABLE` and never raises the underlying error.

## 4. Secret provisioning

- The **operator** creates the PostgreSQL login (for example a `gpm_evidence_app` member of the NOLOGIN group `gpm_evidence_reader` and of no other role) under a separate deployment authorization. **Never** by a migration, bootstrap, seed, fixture, test, image build or Compose default. 0031 creates the inert NOLOGIN group only.
- The database password and the IPC secret are created by the operator (>= 256-bit random for the IPC secret), stored in the deployment secret store, and mounted **only into the reader's container**. The Manager holds only the IPC secret (client side), never the database password; the API holds neither. No secret is in an environment dump that other processes can read, in a repository file, in a Compose file default, in an image layer, in a log or in a test.
- Role settings set by the operator on the login (values PENDING_PARAMS in the companion draft): `default_transaction_read_only = on`, `statement_timeout`, `lock_timeout`, `idle_in_transaction_session_timeout`, `CONNECTION LIMIT`, and `search_path` pinned (section 9).
- Rotation: operator sets the new password with `ALTER ROLE`, updates the secret, restarts the reader (stateless); IPC secret rotation uses a new secret on both sides with a short, bounded overlap window decided by the operator, never an unbounded accept-both mode.
- Readiness of the inert role and future membership are separate (D2 note in DEC-P3-BDIS-0031-DESIGN-01): the group exists with no member after 0031; the member login appears only after the operator step above.

## 5. Lifecycle

- **Start:** validate every numeric and path/secret setting (all required, all inside the bounds of the companion draft); any missing or invalid value means the process does not become ready and answers every request with the uniform failure (Manager side: `CAPABILITY_UNAVAILABLE`). No hardcoded production default. Then open the pool lazily; then a readiness self-check (section 7).
- **Run:** stateless; each request is one verdict; no cache of evidence; no state shared between requests; no background writes.
- **Stop:** stop accepting, finish in-flight requests until the end-to-end deadline, dispose the pool, exit. A crash loses nothing (a verdict is recomputed on the next resolver attempt).
- **Dependency loss:** database down, role dropped/`NOLOGIN`, permission revoked, readiness drift: every request fails closed as `CAPABILITY_UNAVAILABLE`; no reconnect storm (bounded pool, no unbounded retry).
- **Isolation of failure:** a reader outage can only defer Dispute resolution; it cannot touch Job lifecycle, settlement or the API.

## 6. Errors become typed refusals, and nothing of the error leaves

- Catch at the outermost boundary of each request; keep **no** exception object, message, cause, traceback or database diagnostic (these can carry a column, a value or a role name). Use a constant closed code. (The provider already does this: `read` and `current_version` return `CAPABILITY_UNAVAILABLE` or `None` and chain nothing; tested by `test_a_denied_reader_is_capability_unavailable_and_nothing_of_the_error_leaves`.)
- Fixed-time uniform responses are not claimed; the contract only requires that the response body never differs by protected content.

## 7. Log and trace redaction

- Allowed fields only: request id (random, created by the reader), coarse event name, closed refusal code, duration bucket, pool state counters. **Never** logged: request body, the three UUIDs together with a verdict, any version, any row value, SQL text or parameters, database error text, host/role/database names, Bearer or password, query string.
- Access logging of the listener is off or path-and-status only. No `repr` of a row, snapshot, verdict or version (the landed types already render empty `repr` and refuse pickling: `EvidenceVersion()`, `EvidenceSnapshot` raises on pickle, the provider raises on pickle; tests `test_nothing_protected_is_in_a_verdict_its_repr_the_provider_or_the_log`).
- No error reporter that captures locals or request bodies. Metrics carry counts and bucketed latency only, never ids.
- Health/readiness: a bare ready / not ready status, no detail. Readiness checks catalog facts only (`current_user`, `pg_has_role`, read-only setting, `has_column_privilege` false for `seed_value`, drift of the pinned grants), never a protected read.

## 8. Bounded concurrency

- A small fixed in-flight cap (companion draft), **no queue**: a request over the cap is refused immediately as the uniform failure, never waited on; no unbounded wait or retry anywhere (connect, acquire, statement, lock and end-to-end deadlines are all finite and validated at start-up).
- One database session per request, read-only, no explicit lock, no advisory lock; `rollback()` at the end of each read so the snapshot never outlives it.

## 9. Database-side facts to verify before any activation (for TV2/TV1 G3, not asserted here)

- **Schema qualification / `search_path`: DONE in code (W22).** Both statements now name `public.disputes`, `public.signed_results`, `public.simulation_references`; native tests run them with a test-only login whose `search_path` is `pg_catalog` only and with a planted same-name object in another schema (it cannot shadow a table). The future login still pins `search_path = pg_catalog` (operator step, not done here). Original proposal text: the provider statement named `disputes`, `signed_results`, `simulation_references` unqualified and relies on the login's `search_path`. Proposal: qualify with `public.` (the schema the packet uses) and pin the login's `search_path` to `pg_catalog, public` (or `pg_catalog` once every name is qualified), so a hostile object in another schema cannot shadow a table. This needs a small follow-up change to the provider SQL and one existing assertion (the statement-shape test); it is **not** done in this commit because the real schema name must first be confirmed (question 4). Packet 0031 already qualifies its own SQL.
- **PUBLIC / inherited privileges:** readiness must prove the group has no privilege through `PUBLIC` (database `CONNECT`/`TEMP`, schema `CREATE`/`USAGE` beyond the explicit grants, any function `EXECUTE`), no grant option, and no inherited path from another role; the group is `NOINHERIT` and a member of nothing; read `pg_auth_members` recursively. On PostgreSQL 16 membership also has `INHERIT`/`SET` options: the login must be granted the group with `INHERIT TRUE, SET FALSE` (so it cannot `SET ROLE` out), and the check must read those options, not only existence (our native test `SET ROLE` of another role is refused, but only against a test-only role).
- **Login membership semantics:** exactly one member (the operator-created login) of exactly one group; no member of the Manager or API groups; the Manager login is not a member of the reader group (its own narrow `SELECT (job_id, evidence_version)` and `SELECT (evidence_version)` is separate).
- **Triggers/functions:** the reader has no `EXECUTE` on the fence functions and no `TRIGGER`; the reference and receipt guards run `SECURITY INVOKER` as the writer, never as the reader.

## 10. Native tests of the boundary (see section 12 for what now exists)

The provider part is covered on a disposable cluster with a test-only schema (59 tests in `test_protected_reader_postgres.py`, all PASS on this commit; not evidence about the real schema). Proposed for the process boundary, once approved and built: strict request parsing (extra/duplicate key, oversize, non-UUID), auth failure uniformity and no timing-visible body difference, subject binding (`IDENTITY_MISMATCH`, not OPEN), closed response shape, over-cap rejection without queue, missing/invalid config refuses to start, every failure class maps to `CAPABILITY_UNAVAILABLE` with an empty log, redaction scan of the log for every protected value and token, and role/membership/privilege matrix on the **real** migrated schema after G3.

## 11. Open questions and who decides (answered by TV1 in DEC-P3-CCOMPARE-READER-G3-02: 1 yes, separate private unit with TV5 composition; 2 option B; 3 yes, `expected_category` only for MISMATCH; 4 schema `public`, qualified, `pg_catalog` pin; 5 TV2 adds CONNECT and USAGE `public`; 6 `INHERIT TRUE, SET FALSE, ADMIN FALSE` at the future membership step; 7 values stay PENDING_PARAMS)

1. Separate process = separate Compose service/unit (AGENTS.md "no new service"): explicit confirmation. **TV1**, composition by **TV5**.
2. IPC transport: option A (Unix socket) or B (private HTTP + dedicated Bearer). **TV1** with TV5; TV3 can build either behind one interface.
3. Does `expected_category` count as verdict for the "no raw field" rule. **TV1**.
4. Schema name and the `search_path` pin (`public`?): **TV2**; provider SQL qualification follows.
5. Add `CONNECT` on the database and `USAGE` on schema `public` for `gpm_evidence_reader` to packet 3.4, the ACL table and readiness. **TV2**.
6. PG16 membership options (`INHERIT TRUE, SET FALSE`) for the future login grant. **TV1/operator** at the membership step.
7. Numbers: see `pr_reader_params_DRAFT.md`; **TV1** sets, TV5 composes.

## 12. Implemented in W22 (what exists, what is NOT_RUN)

Modules (all under `backend/src/gpu_marketplace/`, no new dependency, no listening socket, no environment read):
- `disputes/reader_config.py`: typed, default-free configuration. A missing, mistyped, unknown or inconsistent value is a closed `ConfigRefusal` (never a default). Secret: at least 256 bits, kept only as a SHA-256 digest, must differ from every other token the caller names.
- `disputes/reader_wire.py`: the closed request (exactly `dispute_id`, `job_id`, `signed_result_id`, canonical lowercase UUIDs) and response (verdict with `expected_category` exactly for MISMATCH, the opaque version pair and the rule revision; or a closed refusal code). Strict: duplicate, extra and missing keys, wrong types, NaN, BOM and trailing data are rejected. The single version is encoded and accepted only with an explicit test flag.
- `disputes/reader_service.py`: `create_reader_app(verdicts, config)` returns an ASGI app (one POST route, `/internal/evidence-reader/v1/verdict`). Credential checked before the body is read (digest compare in constant time); body bound; concurrency cap without a queue; every failure (not ready, auth, method, path, content type, oversize, malformed, over cap, failing or wrong verdict port, shutdown) is the same `503` with the same fixed body. Lifespan shutdown closes the verdict port. Nothing is logged.
- `repositories/protected_reader_deadline.py`: `BoundedReferenceProvider`, a `ProtectedVerdictPort` with a hard deadline, `cancel_safe` of every open connection at the deadline or at shutdown (bounded by `cleanup_ms`), a slot that is freed only when the worker really ended, and exact counters (`stats.acquisitions`).
- `disputes/reader_client.py`: `HttpProtectedVerdictClient` (Manager side, `ProtectedVerdictPort`), injectable transport, injected timeouts and secret, any transport/parse/auth failure is `CAPABILITY_UNAVAILABLE`; `httpx_transport` is the production transport (no redirect, no environment proxy).

Connection budget (replaces the sum in the PARAMS draft, which assumed one read): one verdict acquires the connection factory exactly `ACQUISITIONS_PER_VERDICT = 2` times (read, then confirmation), one after the other. Connection reuse was NOT adopted: the confirmation must be an independent snapshot taken after the comparison. The deadline therefore satisfies `deadline >= 2 x (pool_acquire + connect + statement)`; the reader answers within `deadline + cleanup`; a client timeout below `deadline + cleanup + ipc_overhead` can cut off a good answer. The deadline cannot interrupt the pool wait or the connect itself: those are bounded only by the driver and pool settings of the injected factory, which the caller declares in the budget. P5 of the PARAMS draft (`P4 + P1 + 2 x P2`) was superseded by this arithmetic and has already been corrected in `TV3_C_COMPARE_READER_PARAMS.md` (revision W23): the old formula and its 10 s value are withdrawn, P5 has no value (PENDING_PARAMS) and the rule there is `P5 >= 2 x (P4 + P1 + P2)`, with the cleanup and IPC terms P12 and P13 added.

Tests (disposable PostgreSQL, test-only schema and roles; not the real 0031 schema or ACL): `tests/disputes/test_reader_service.py` (config, wire, service, client; no database), `tests/disputes/test_protected_reader_deadline.py` (deadline, cancel, cap, exact count with fake connections), `tests/disputes/test_protected_reader_service_postgres.py` (client -> service -> provider -> PostgreSQL: pair verdict, typed refusals, unauthorized caller leaves no statement, hostile request and response, drift between read and confirmation, a statement blocked by `ACCESS EXCLUSIVE` cancelled at the deadline and the backend released, shutdown cancellation, overload, redaction, `search_path = pg_catalog`), and the extended `test_protected_reader_postgres.py` (qualification, shadowing).

NOT_RUN / not proved here: TLS and the real private network (the app is called in process; no socket exists), the published-port and unauthorized-peer checks at network level, the real 0031 schema, roles, grants and readiness fingerprints (TV2), R291-03 and the lock-time pair recheck (TV2), measured latency, N, saturation and connection counts on the real schema (all numbers stay PENDING_PARAMS), Compose composition and secret provisioning (TV5), activation. `NoTrustedEvidence` / `UnavailableSource` remain the fail-closed defaults.

Not requested, not done: no migration, role, login, grant, secret, endpoint, Compose service, activation or G4.
