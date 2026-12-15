# TV2 G3 candidate: B-ADMIT DDL and ACL (PROPOSED, not applied, not a migration)

**Revision 3** (response to `PARTIAL_REMEDIATION_ACCEPTED / HOLD_G3` at head `c1832aff`; revision 2 answered `HOLD_P2` at `51ba384c`). Based on `main` at `5bf8fb0e` (0024 landed). **Delivery ID:** B-ADMIT. **Change class:** L3. **Status: PROPOSED G3 candidate.** This file is review material. It is **not** a migration, it creates no revision file, it grants nothing, and it authorizes nothing: no DDL, ACL, cutover, funded activation or runtime change follows from it (`DEC-P3-BADMIT-PREPARATION-01`: exact B-ADMIT DDL, ACL, cutover mechanism and authority changes need a scoped G3 on a candidate based on the accepted predecessor; runtime activation stays HOLD).

Companion documents: `TV2_B_ADMIT_PREPARATION.md` (the design, on the #286 branch), the inert adapter `backend/src/gpu_marketplace/repositories/escrow_admission.py` and its tests `backend/tests/test_escrow_admission_postgres.py` (this PR).

## 0. Migration lane and chain order

- **Provisional revision id: `PROVISIONAL_b_admit_funded_admission`.** No final number is chosen. The number and the parent are assigned at G3 by TV2 and TV1 against the single accepted head.
- **Chain order (one head, one lane):** `0023_escrow_intent_schema` -> D-LIST `0024_listing_versions` (**landed**, #289) -> B04B-P (#295, not landed) -> **B-ADMIT (this)** -> B-SETTLE (#290).
- The candidate is written against `0023` and `0024` objects as they are on `main` at `5bf8fb0e` and against nothing from the unlanded revisions. D-LIST's `listing_version`, `price_version` and unit price are therefore **in scope now** (the adapter compares them, test BA-05b); the provider and payee projection still waits for B04B-P. Where a statement would touch an object that D-LIST or B04B-P adds, it says so and is left out (section 8).
- If B-ADMIT is reviewed before an earlier revision lands, the file is rebased onto the then-accepted head; the SQL below does not depend on the number.

## 1. Candidate summary

| ID | What | Closes | Needs before it can be exact |
|---|---|---|---|
| C-1 | decision guard: a second `BEFORE UPDATE` trigger on `escrow_intents`, role-aware and shape-aware | E1, R292-01 (shape), R292-03 (authority) | nothing: complete |
| C-2 | API `ADMIT` grant on the decision columns | G-1 | nothing: complete |
| C-3 | deferred consistency: intent to Job and Job to intent, same transaction, inert marker | E2, CUT-1, CUT-2, R292-01 | TV1 decision on section 4.4 (the direct-SQL limit); cutover value is a later revision (C-3c) |
| C-4 | Manager `ABORT` grant, no signature read | G-4, R292-03 | TV1 decision Q20 (the owner of the eligibility predicate) |
| C-5 | Manager `BIND` insert policy and reads | G-3 | TV3 and Agent B review of the first-attempt seam (Q18) |
| C-6 | narrow BIND-event verification for the admission read | R292-02 | TV1 choice between a minimal function and a minimal view (section 7) |

Out of this candidate: the admitted pin lifecycle and purge marker (needs B-CLEAN, section 8), any D-LIST column check, the provider fence (B04B-P), the settlement obligation (B-SETTLE), the funded cutover **value** (C-3c, a separate revision at G4), and any new role, login or table. **No new role, login or table is used anywhere below.**

## 2. C-1: decision guard (E1, R292-01, R292-03)

**Purpose.** `fn_escrow_intents_guard_update` (`0023`, unchanged by this candidate) freezes decided rows, the request columns, committed terms and the signature, but does not say what a `PENDING` row may become or who may decide it. C-1 adds a **second, independent** `BEFORE UPDATE` trigger, so the `0023` function, its fingerprint and its downgrade stay as they are. The guard enforces, in the database:

1. the decision columns move only together with `state` (no `job_id` alone, no `decided_at` alone);
2. `ADMITTED` only from `PENDING`, only with a committed and signed quote, a `job_id` and a decision time, and **only from a member of `gpm_api_rw`**;
3. `ABORTED_NO_JOB` only from `PENDING`, with no `job_id` and a decision time, and **only from a member of `gpm_manager_rw`**;
4. a return to `PENDING` is refused.

So the API login cannot write an abort by direct SQL and the Manager login cannot write `ADMITTED` (it also holds no `UPDATE` on `job_id`, C-4). This closes Q21: it is **not** accepted as residual risk.

**Exact SQL** (the same text the native tests apply to the disposable database):

```sql
CREATE FUNCTION public.fn_escrow_intents_guard_decision() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $decision$
BEGIN
    IF NEW.state = OLD.state AND (NEW.decided_at, NEW.job_id) IS DISTINCT FROM (OLD.decided_at, OLD.job_id)
        OR NEW.state = 'PENDING'
        OR NEW.state = 'ADMITTED' AND (OLD.state <> 'PENDING' OR OLD.quote_committed_at IS NULL
            OR OLD.signature IS NULL OR NEW.job_id IS NULL OR NEW.decided_at IS NULL
            OR NOT pg_has_role(current_user, 'gpm_api_rw', 'MEMBER'))
        OR NEW.state = 'ABORTED_NO_JOB' AND (OLD.state <> 'PENDING' OR NEW.job_id IS NOT NULL
            OR NEW.decided_at IS NULL OR NOT pg_has_role(current_user, 'gpm_manager_rw', 'MEMBER')) THEN
        RAISE EXCEPTION 'escrow_intent_decision_refused' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = 'trg_escrow_intents_guard_decision';
    END IF;
    RETURN NEW;
END;
$decision$;

REVOKE ALL ON FUNCTION public.fn_escrow_intents_guard_decision() FROM PUBLIC;

CREATE TRIGGER trg_escrow_intents_guard_decision BEFORE UPDATE ON public.escrow_intents
    FOR EACH ROW WHEN (NEW.state IS DISTINCT FROM OLD.state OR (NEW.decided_at, NEW.job_id) IS DISTINCT FROM
                       (OLD.decided_at, OLD.job_id))
    EXECUTE FUNCTION public.fn_escrow_intents_guard_decision();
```

`current_user` is the invoking role because the function is `SECURITY INVOKER`. The trigger function needs no `EXECUTE` for a caller (the privilege is checked when the trigger is created). A superuser or the migration owner is a member of every role for `pg_has_role`; the guard is a control against the runtime logins, not against the owner.

**What the guard cannot do.** A trigger cannot take the stream fences, read the clock under them, or re-read provider and Listing currency. So a login that holds `ADMITTED` authority could still, by direct SQL, write a matching decision for a Job it inserted itself. Section 4.4 states exactly what the database does and does not prove for that case.

**Grant matrix:** none. **Readiness pin:** `pg_get_functiondef` fingerprint of the new function, `pg_get_triggerdef` of the new trigger (exact, including `WHEN`), `tgenabled = 'O'`, `prosecdef = false`, `proconfig` = `search_path=pg_catalog`, no `PUBLIC` execute; and the `0023` function and trigger unchanged. A same-name substitute must fail the pin (the R289-01 lesson).

**Downgrade rule:** drop the trigger, then the function. Refuse while any `escrow_intents` row has `state <> 'PENDING'` (data would survive but the older guard cannot reason about decided rows written under C-1).

**Tests (native, real logins):** the API login: direct abort refused, direct decision with wrong shape refused (job alone, time alone, abort with a job, admit without job, admit for an unquoted or unsigned intent); the Manager login: direct admit refused, no `job_id` column; both capabilities through their adapters; both race orders; the stale and late `BIND` safe exit stays B-SETTLE and Agent B (BA-25, `NOT_RUN`).

## 3. C-2: API admission grant (G-1) (superseded by the function of section 4.4 if TV1 accepts it)

```sql
GRANT UPDATE (state, decided_at, job_id) ON public.escrow_intents TO gpm_api_rw;
```

**Grant matrix after the change** (columns of `public.escrow_intents` for `gpm_api_rw`):

| Privilege | Columns |
|---|---|
| `SELECT` | every column (unchanged) |
| `INSERT` | request columns (unchanged) |
| `UPDATE` | quote columns, `signature`, `quote_published_at` (unchanged) **plus `state`, `decided_at`, `job_id`** |

A column grant is not statement-shape authority: the API login can issue any `UPDATE` it holds columns for. C-1 and C-3 make a wrong statement fail; the grant alone does not.

**Readiness pin:** the exact `UPDATE` column list for `gpm_api_rw` on `escrow_intents` (the effective-privilege matrix of `0017_admin_aggregate_grants`, as `0023` already uses), no table-wide privilege, no `DELETE`, no `TRUNCATE`. **Downgrade rule:** revoke after C-3 and C-1 are removed, and only after the refusal of section 2. **Tests:** the real API login writes the decision columns only inside the guarded shape; every other login and every other column is refused; grant matrix equality.

## 4. C-3: deferred consistency (E2, CUT-1, CUT-2, R292-01)

### 4.0 The invariant

> **A funded Job exists if and only if the one authorized admission boundary created it and decided its intent `ADMITTED` in the same transaction, and the escrow of the intent is a matching finalized `BOUND` row at commit.**

Revision 2 tried to prove "same transaction" with `xmin`. That is **withdrawn**: `xmin` is the writer of the *current row version*, so a pre-existing Job that is merely `UPDATE`d in the transaction also carries the current transaction id. A trigger cannot tell a created row from an updated one. The proof is by **capability**, not by row metadata: only one object may write the decision columns, and that object inserts the Job itself and links the id it just returned (`INSERT ... RETURNING id`). With no other role holding `UPDATE (state, decided_at, job_id)`, a pre-existing Job can never be linked (section 4.4). The two triggers below are the commit-time consistency backstop around that boundary, not the boundary.

### 4.1 C-3a. An `ADMITTED` intent has a matching QUEUED Job and a matching finalized `BOUND` escrow (CUT-2)

```sql
CREATE FUNCTION public.fn_escrow_intents_admitted_consistency() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $consistency$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.jobs j
         WHERE j.id = NEW.job_id AND j.client_id = NEW.client_id AND j.listing_id = NEW.listing_id
           AND j.requested_gpu_count = NEW.requested_gpu_count AND j.duration_seconds = NEW.duration_seconds
           AND j.idempotency_key IS NULL AND j.request_sha256 IS NULL AND j.status = 'QUEUED') THEN
        RAISE EXCEPTION 'escrow_intent_admitted_without_job' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = 'trg_escrow_intents_admitted_consistency';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.chain_escrows e
         WHERE e.chain_id = NEW.chain_id AND e.contract = NEW.contract AND e.deployment_id = NEW.deployment_id
           AND e.escrow_id = NEW.escrow_id AND e.state = 2 AND e.payer = NEW.payer AND e.payee = NEW.payee
           AND e.amount = NEW.amount AND e.expires_at = NEW.expires_at) THEN
        RAISE EXCEPTION 'escrow_intent_admitted_without_bound_escrow'
            USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = 'trg_escrow_intents_admitted_consistency';
    END IF;
    RETURN NULL;
END;
$consistency$;

REVOKE ALL ON FUNCTION public.fn_escrow_intents_admitted_consistency() FROM PUBLIC;

CREATE CONSTRAINT TRIGGER trg_escrow_intents_admitted_consistency
    AFTER UPDATE OF state ON public.escrow_intents
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (NEW.state = 'ADMITTED' AND OLD.state = 'PENDING')
    EXECUTE FUNCTION public.fn_escrow_intents_admitted_consistency();
```

This fires at `COMMIT`, so the Job insert and the decision of one transaction satisfy it and a decision without a Job fails the commit. The Job's two idempotency columns must be `NULL` (Q5). It checks the finalized escrow row; stream health, quarantine and freshness are **not** a trigger matter and stay in the adapter under the stream fences (a trigger cannot take the shared fence in the required order).

### 4.2 C-3b. A new Job in funded mode has exactly one canonical admitted intent (CUT-1)

```sql
CREATE FUNCTION public.fn_funded_cutover_seq() RETURNS bigint
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog
AS $cutover$ SELECT NULL::bigint $cutover$;

REVOKE ALL ON FUNCTION public.fn_funded_cutover_seq() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.fn_funded_cutover_seq() TO gpm_api_rw;

CREATE FUNCTION public.fn_jobs_funded_consistency() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $funded$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.escrow_intents i
         WHERE i.job_id = NEW.id AND i.state = 'ADMITTED' AND i.client_id = NEW.client_id
           AND i.listing_id = NEW.listing_id AND i.requested_gpu_count = NEW.requested_gpu_count
           AND i.duration_seconds = NEW.duration_seconds) THEN
        RAISE EXCEPTION 'job_without_admitted_intent' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = 'trg_jobs_funded_consistency';
    END IF;
    RETURN NULL;
END;
$funded$;

REVOKE ALL ON FUNCTION public.fn_jobs_funded_consistency() FROM PUBLIC;

CREATE CONSTRAINT TRIGGER trg_jobs_funded_consistency
    AFTER INSERT ON public.jobs
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (public.fn_funded_cutover_seq() IS NOT NULL
                       AND NEW.enqueue_seq > public.fn_funded_cutover_seq())
    EXECUTE FUNCTION public.fn_jobs_funded_consistency();
```

**Effective invoker privileges, including the inert mode (R292-01).** A `WHEN` expression is evaluated with the privileges of the inserting role, and a function called there needs `EXECUTE` for that role. `REVOKE ALL ... FROM PUBLIC` alone would therefore make **every** `INSERT INTO jobs` fail with `permission denied for function`, in the inert mode too. The candidate grants `EXECUTE` on `fn_funded_cutover_seq()` to `gpm_api_rw` and nothing else, because the API is the only login that inserts `jobs` (the Manager inserts none; a later grant to another inserter is a new G3). The two trigger functions need no caller `EXECUTE` (checked at `CREATE TRIGGER`), and the consistency reads need only the `SELECT` columns the API already holds (F11). **Native proof required before this is exact:** with the inert body, a real API login can insert a Phase 2 Job; after activation it cannot insert one without an intent decided in the same transaction; a login without the `EXECUTE` is refused at insert (so a wrong grant fails visibly).

**How the cutover works without a table (Q15, Q16 proposal).** The mode is the body of `fn_funded_cutover_seq()`, owned by the migration owner and writable by no runtime role. This candidate ships it **inert** (`NULL`: the `WHEN` predicate is false and Phase 2 `POST /jobs` is unchanged). Activation is a separate later revision (C-3c). A Job with `enqueue_seq` above the activated value then needs an admitted intent at `COMMIT`; every Job at or below it (legacy) is untouched. `enqueue_seq` is database-owned and monotonic (`GENERATED ALWAYS AS IDENTITY`, F9), so no role can place a new Job below the boundary. `SECURITY INVOKER` is proposed (Q16); `DEFINER` is not needed for the reads and would widen the surface.

### 4.3 C-3c. Activation (not in this candidate; stays a separate later G4 gate)

An observed `max(enqueue_seq)` is **not** a safe cutover value: an in-flight insert may already hold an identity value above it and commit after the switch, and a rolled-back insert leaves a gap that proves nothing. The activation revision must therefore, in one transaction:

1. `LOCK TABLE public.jobs IN SHARE ROW EXCLUSIVE MODE` (waits for every in-flight insert and blocks new ones; reads continue);
2. read `pg_sequence_last_value()` of the `jobs.enqueue_seq` identity sequence under that lock (every value ever handed out is at or below it; none can be handed out in this transaction);
3. replace the body of `fn_funded_cutover_seq()` with that bigint;
4. commit. A later insert allocates above the stored value.

**Restore and downgrade.** The function body is the whole state. A restore that returns an older sequence position would let a new Job allocate at or below the marker and bypass the trigger, so readiness must report the marker and **require `pg_sequence_last_value() >= marker`**; a restore that violates it blocks the rollout. The downgrade refuses while the marker is not `NULL`, while an `ADMITTED` intent exists, or while a `BIND` action exists. Legacy preservation: nothing at or below the marker is read or changed. Tests for this paragraph need the activation revision and stay `NOT_RUN`; the serialization test (an in-flight insert holding an identity value while the activation waits) is the first one to write when it exists.

### 4.4 The capability boundary (TV1 rejected Option A; Option B is specified here)

The database now proves, at `COMMIT`, the consistency above; C-1 proves the decision's shape and role. What a trigger cannot prove is the commercial boundary (deadline, Worker hold, Listing and version and price, provider, wallet, stream fences). If the API login could `UPDATE` the decision columns and `INSERT` a Job directly, it could satisfy the triggers while skipping those checks. TV1 rejected trusting the adapter alone. **The smallest enforceable boundary is a narrow function, and the direct rights are removed:**

* `public.fn_admit_intent(p_intent uuid, p_client uuid, p_correlation uuid)` returns `(result text, job_id uuid)`; `SECURITY DEFINER`, `SET search_path = pg_catalog, public`, `EXECUTE` for `gpm_api_rw` only (revoked from `PUBLIC`). It takes the locks in the canonical order (Worker fence shared, intent row, Listing, both stream fences shared in ascending key order, sorted wallet locks, escrow lock), re-reads every fact after the waits, applies the refusal order of `TV2_B_ADMIT_PREPARATION.md` section 7.3, and on success performs the one write set: one `QUEUED` Job, one `simulation_references`, one `JOB_SUBMIT` audit event, one `ADMITTED` decision with the id it just inserted.
* `gpm_api_rw` **does not receive** `UPDATE (state, decided_at, job_id)`: **C-2 is replaced** by `EXECUTE` on this function. After activation `INSERT INTO jobs` by the API login is refused at commit by C-3b (the function is the only way to satisfy it).
* **Why this is narrow:** one function, no table-wide privilege, no new role, no dynamic SQL, no caller-controlled identifier other than the three ids it validates, an owner that already exists (the migration owner; `NOLOGIN` ownership is part of the readiness pin), and a body that is the adapter's SQL written down once. The adapter then becomes a thin call plus typed mapping and the readback; its existing tests become the semantics tests of the function.
* The abort gets the same form: `public.fn_abort_intent(p_intent uuid)`, `EXECUTE` for `gpm_manager_rw` only, and **C-4's `UPDATE` grant is replaced** by it (the Manager keeps column `SELECT` without `signature`). The function re-reads the eligibility predicate under the intent row lock, so an arbitrary direct Manager `UPDATE` cannot decide an ineligible `PENDING` intent and the API cannot abort.
* **What this revision does not write:** the function bodies. They depend on the provider fence of B04B-P (#295, not landed) and on the eligibility predicate (Q18, Q20), and TV1 forbade inventing them. They are the first deliverable of the G3 candidate once those land. Until then the adapter is the executable specification, run by the native tests.

What stays application-side even then: building the typed result, the readback and `CommitOutcomeUnknown` mapping.

## 5. C-4: Manager abort capability (G-4, Q11, Q20, R292-03) (the `UPDATE` grant is superseded by `fn_abort_intent` of section 4.4)

**Proposal, pending TV1 Q20 (the owner of the eligibility predicate).**

```sql
GRANT SELECT (intent_id, client_id, listing_id, state, decided_at, job_id, created_at, admit_by,
              quote_committed_at) ON public.escrow_intents TO gpm_manager_rw;
GRANT UPDATE (state, decided_at) ON public.escrow_intents TO gpm_manager_rw;
```

**No raw signature read** (R292-03): `signature` is not in the `SELECT` list, and the abort statement does not need it; the Manager sees only that a quote was committed. A later discovery job that proves a need for more reads names it in its own G3.

`job_id` is **not** granted for `UPDATE`, and C-1 refuses `ADMITTED` from any member of anything but `gpm_api_rw`, so the Manager cannot admit (it also never reprices: it holds no write on a quote column). The abort statement is `UPDATE ... SET state = 'ABORTED_NO_JOB', decided_at = clock_timestamp() WHERE state = 'PENDING'` under the intent row lock only, serialized against `admit` on that row, **after** the adapter re-reads the caller's eligibility predicate (`AbortEligibility`) inside the decision transaction. `admit_by` expiry is a candidate predicate, never a release.

The eligibility predicate itself is not defined here: it belongs to the Manager/Maintenance owner (Q20) and to the first-attempt reconciliation (Q18, an in-flight `BIND` attempt must be reconciled with its original action, nonce and bytes, never ignored). If TV1 chooses another existing capability, only the role name in these statements and in C-1 changes.

**Readiness pin:** the exact column sets for `gpm_manager_rw` on `escrow_intents`. **Downgrade rule:** revoke both grants; refuse while any `ABORTED_NO_JOB` row exists. **Tests:** both real identities and both race orders (BA-11); the stale and late `BIND` safe exit (BA-25, `NOT_RUN`, B-SETTLE and Agent B); unknown `COMMIT` of an abort (BA-24); an ineligible abort decides nothing; direct-role negatives (the Manager cannot admit, cannot write `job_id`, cannot touch a decided row, cannot reprice; the API cannot abort).

## 6. C-5: Manager `BIND` insert path (G-3, Q2, Q18)

The Manager group already holds `INSERT` and `SELECT` column grants on `public.chain_actions` (`0022_chain_relay_schema.py`, `RUNTIME_GRANTS`), a read policy that includes `BIND` and `SETTLE`, and an insert policy limited to the provider kinds:

```sql
-- as read at 0022:
-- pl_chain_actions_manager_read   SELECT  TO gpm_manager_rw USING (kind IN ('MINT_CLAIM', provider kinds, 'BIND', 'SETTLE'))
-- pl_chain_actions_manager_insert INSERT  TO gpm_manager_rw WITH CHECK (kind IN (provider kinds))
```

**Candidate statement** (the whole of the policy change; no grant change on `chain_actions`):

```sql
ALTER POLICY pl_chain_actions_manager_insert ON public.chain_actions
    WITH CHECK (kind IN ('REGISTER_PROVIDER', 'UPDATE_PROVIDER', 'DEACTIVATE_PROVIDER', 'REACTIVATE_PROVIDER', 'BIND'));
```

**Reads the Manager would need for the BIND fence** (all `SELECT`, the exact columns to be named at G3 against the then-accepted head): `escrow_intents` (the C-4 set plus the committed terms), `wallet_bindings` (`id user_id chain_id address version state`), `gpu_listings` and `workers` (the columns the Manager already holds for allocation, and `security_hold`, to be confirmed against its present effective grants rather than re-granted), `chain_escrows` and `indexer_checkpoints` (the Manager already has these, `0020` `RUNTIME_GRANTS`), `storage_attachment_pins`. B04B-P and D-LIST will add the provider and Listing-version reads; they are not named here.

**What this does not do.** It does not design the first-attempt authorization seam of the relay (R286-02). The seam, its read and its lock order are Agent B and TV3's, with TV2's fence read; the relay lane and action locks come after the domain fence and no domain lock follows them. It writes no `BIND` row by itself; it only makes the existing row legal for the Manager. `NEEDS` TV3 and Agent B before it can be exact.

**Readiness pin:** `pg_policies` text of `pl_chain_actions_manager_insert` (exact `with_check`), the effective column grants of `gpm_manager_rw`. **Downgrade rule:** restore the `0022` policy text; refuse while any `BIND` action exists. **Tests:** BA-17 (a second enqueue of one obligation is `AlreadyRecorded`; an intent held, expired or aborted refuses a new attempt; the Manager can insert a `BIND` and no other new kind; the API still cannot insert one).

## 7. C-6: narrow BIND-event verification (R292-02)

The admission must prove the `BOUND` row's event is **the** finalized `BIND` of this obligation, not only that two identifiers are non-null. The adapter takes a required `EscrowEventAuthority` and a manifest-pinned `escrow_stream`; it checks, under the shared stream fences, that the quote's deployment equals the pin, that the checkpoint exists, is not quarantined and was read in the same transaction, and then asks the authority to verify the one event **against the expected identities**: the intent (the obligation of the `BIND` action), the quote terms (deployment and escrow id), the event key the `BOUND` row names, and the checkpoint block and generation. A valid `BIND` of another escrow of the same stream must not satisfy it. The authority must confirm, for that exact `(chain, contract, deployment, tx_hash, log_index)`: the stream is the pinned one, the event kind is the `BIND`-to-`BOUND` kind, the relay provenance (`action_id`, `action_digest`) is the one the existing `chain_relay` read already trusts (`repositories/chain_relay.py` reads `chain_events` by those columns), the block is on the checkpoint's canonical chain (`chain_blocks` block hash equals the event's) and not beyond the checkpoint block.

No role of the admission path holds `SELECT` on `chain_events`, and this candidate does **not** grant it. Two narrow forms are possible, TV1 to choose:

* **a minimal `SECURITY DEFINER` function** `fn_escrow_bind_event_current(chain, contract, deployment, tx_hash, log_index, action_id, checkpoint_block) RETURNS boolean`, owned by the migration owner, `EXECUTE` for `gpm_api_rw` only, fixed `search_path`, reading exactly one row of `chain_events` joined to `chain_blocks`; or
* **a minimal view** over the same join exposing no `topics` or `data`, `SELECT` for `gpm_api_rw`.

Either is a new ACL and needs its own exact SQL once TV1 picks; neither is written here. **Distinguish failures:** an absent event is the retryable `ESCROW_NOT_FINALIZED`; a wrong kind, deployment, block or provenance, or a quarantined or missing checkpoint, is an integrity failure (`TrustedStateFailure`) and decides nothing. **Freshness:** the checkpoint table has no verification timestamp column, so "verified freshness" cannot be proved from the stored facts; it needs either such a column or an indexer heartbeat, an open question for the Indexer owner. The adapter reads `generation` with the checkpoint and holds the stream fence, so the generation cannot change inside the transaction; a `chain_escrows` row carries no generation of its own, so an event from before a re-initialization is caught only by the block-hash check above.

**Tests:** the native tests use a test-only authority that reads through the owner engine (so the **semantics** are exercised: wrong kind, wrong stream, absent event, checkpoint block passed); they do not prove the production seam. **Readiness pin / downgrade:** defined when the form is chosen.

## 8. Not in this candidate, and why

| Item | Reason |
|---|---|
| admitted pin lifecycle, purge marker, retained/purged readback (G-6) | needs B-CLEAN (#287) and the D15 retention bounds; the mechanism must change `ck_escrow_intents_decision` or add a marker and a purge-time step, which is not designable against #287 as it stands |
| funded price, Listing versions, provider and payee projection columns | D-LIST (#289, HOLD) and B04B-P (#285) own them; admission reads them through the `ProviderFence` seam (`repositories/escrow_admission.py`) |
| shared stream fence | **no DDL.** A reader takes `pg_advisory_xact_lock_shared` on the same hashed key the indexer takes exclusively; shared and exclusive on one key already conflict. The adapter does this today. This corrects the G-5 row of `TV2_B_ADMIT_PREPARATION.md` (corrected there in the same PR series) |
| `escrow_id` lock | already in `repositories/escrow_intents.py`; no change |
| settlement and refund obligation | B-SETTLE (#290) |
| funded cutover value (C-3c) | a later revision at G4 |

## 9. Readiness and downgrade summary

| Candidate | Pins | Downgrade refuses while |
|---|---|---|
| C-1 | decision function fingerprint, decision trigger definition, `prosecdef`, `proconfig`; the `0023` function and trigger unchanged | any decided intent exists |
| C-2 | `gpm_api_rw` effective column grants on `escrow_intents` | (follows C-1) |
| C-3 | two functions, `fn_funded_cutover_seq` and its `EXECUTE` ACL, two trigger definitions with `WHEN`, deferrable flags, enabled flag; cutover state reported; `last_value >= marker` | an `ADMITTED` intent exists, the cutover is active, or a `BIND` exists |
| C-4 | `gpm_manager_rw` effective column grants on `escrow_intents` (no `signature`) | an aborted intent exists |
| C-5 | exact policy `with_check`, `gpm_manager_rw` grants | a `BIND` action exists |
| C-6 | defined when the form is chosen | defined when the form is chosen |

Every pin uses the repository's catalog and deparse approach (`common/rollout_readiness.py`), not names alone. Every downgrade runs under the existing `ACCESS EXCLUSIVE` guard style of `0010_settlement_fence.py` and `0015_job_purge.py` so that a concurrent writer cannot add a row after the check.

## 10. Test list by candidate (all `NOT_RUN` in this document; a CI result is reported separately, on an exact head)

| Candidate | Native tests (IDs of `TV2_B_ADMIT_PREPARATION.md` section 13) |
|---|---|
| C-1 | BA-15 (the guard text is applied to the disposable database by the native tests of this PR), BA-01 (the deferred pair, with C-3) |
| D-LIST versions | BA-05b (price and listing version, now a real test) |
| C-2 | BA-15, BA-21, grant matrix |
| C-3 | BA-18, BA-19, BA-20, BA-21 and pin-substitution negatives |
| C-4 | BA-11, BA-24, BA-28, BA-29 and direct-role negatives |
| C-5 | BA-17, BA-25 |
| C-6 | BA-10, BA-22, BA-23 against the production seam |
| adapter (this PR, runs against C-1, C-2 and C-4 on the disposable database only) | BA-02, BA-03, BA-04, BA-05, BA-06, BA-09, BA-10 (semantics), BA-11, BA-13, BA-14, BA-15 (roles), BA-16, BA-24, BA-26, BA-28, and the R292 regressions |
| blocked placeholders (skipped, named) | BA-01, BA-05b, BA-07, BA-08, BA-17, BA-18, BA-22, BA-25, BA-27, BA-29 |

## 11. Open items for TV1 before final G3

| # | Item |
|---|---|
| Q15 | accept the inert-function marker (`fn_funded_cutover_seq`, activated by a later revision) or name another existing owned object |
| Q16 | accept `SECURITY INVOKER` for C-3 |
| Q20 | the capability for abort: `gpm_manager_rw` (C-4) or another existing one, and the owner of the eligibility predicate |
| Q21 | resolved by C-1 (role-aware guard): the API login cannot write `ABORTED_NO_JOB`; TV1 to confirm |
| 4.4 | Option A (adapter plus triggers) or Option B (`SECURITY DEFINER` admit function) for the direct-SQL limit of a compromised API login |
| C-6 | minimal function or minimal view for the BIND-event verification, and the freshness source |
| Q18 | the first-attempt seam (C-5 depends on it) |
| Q17 | what remains after the obligation closes (G-6, B-CLEAN) |

Nothing here has been run. CI is the test run; until CI is green on the exact head every statement above is written, not verified.
