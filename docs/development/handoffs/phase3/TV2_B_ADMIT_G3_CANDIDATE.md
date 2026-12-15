# TV2 G3 candidate: B-ADMIT DDL and ACL (PROPOSED, not applied, not a migration)

**Delivery ID:** B-ADMIT. **Change class:** L3. **Status: PROPOSED G3 candidate.** This file is review material. It is **not** a migration, it creates no revision file, it grants nothing, and it authorizes nothing: no DDL, ACL, cutover, funded activation or runtime change follows from it (`DEC-P3-BADMIT-PREPARATION-01`: exact B-ADMIT DDL, ACL, cutover mechanism and authority changes need a scoped G3 on a candidate based on the accepted predecessor; runtime activation stays HOLD).

Companion documents: `TV2_B_ADMIT_PREPARATION.md` (the design, on the #286 branch), the inert adapter `backend/src/gpu_marketplace/repositories/escrow_admission.py` and its tests `backend/tests/test_escrow_admission_postgres.py` (this PR).

## 0. Migration lane and chain order

- **Provisional revision id: `PROVISIONAL_b_admit_funded_admission`.** No final number is chosen. The number and the parent are assigned at G3 by TV2 and TV1 against the single accepted head.
- **Chain order (one head, one lane):** `0023_escrow_intent_schema` (landed) -> D-LIST `0024` (#289, on HOLD) -> B04B-P (#285, preparation) -> **B-ADMIT (this)** -> B-SETTLE (#290).
- The candidate is written against `0023` objects as they are on `main` at `112a42ab` and against nothing from the unlanded revisions. Where a statement would touch an object that D-LIST or B04B-P adds, it says so and is left out (section 7).
- If B-ADMIT is reviewed before an earlier revision lands, the file is rebased onto the then-accepted head; the SQL below does not depend on the number.

## 1. Candidate summary

| ID | What | Closes | Needs before it can be exact |
|---|---|---|---|
| C-1 | transition guard for `escrow_intents` | E1 (no `ADMITTED` for an unquoted or unsigned intent; decision columns move only with `state`) | nothing: complete |
| C-2 | API admission grant | G-1 | nothing: complete |
| C-3 | deferred consistency: intent to Job, Job to intent | E2, CUT-1, CUT-2 | cutover value is a later revision (C-3c) |
| C-4 | Manager abort capability | G-4 | TV1 decision Q20 |
| C-5 | Manager `BIND` insert policy and reads | G-3 | TV3 and Agent B review of the first-attempt seam (Q18) |

Out of this candidate: the admitted pin lifecycle and purge marker (needs B-CLEAN, section 7), any D-LIST column check, the provider fence (B04B-P), the settlement obligation (B-SETTLE), the funded cutover **value** (C-3c, a separate revision at G4), and any new role, login or table. **No new role, login or table is used anywhere below.**

## 2. C-1: transition guard (E1)

**Purpose.** `fn_escrow_intents_guard_update` freezes decided rows, the request columns, committed terms and the signature, but does not check what a `PENDING` row may become. Once any role holds `UPDATE` on the decision columns, an unquoted intent could be written `ADMITTED`. C-1 makes the transition itself legal or illegal in the database.

**Exact SQL** (replaces the function body in place; the trigger `trg_escrow_intents_guard_update` and its attachment are unchanged):

```sql
CREATE OR REPLACE FUNCTION public.fn_escrow_intents_guard_update() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $intent$
BEGIN
    IF OLD.state <> 'PENDING' AND NEW IS DISTINCT FROM OLD
        OR (NEW.intent_id, NEW.client_id, NEW.request_key, NEW.listing_id, NEW.requested_gpu_count,
            NEW.duration_seconds, NEW.attachment_object_id, NEW.created_at, NEW.admit_by)
           IS DISTINCT FROM
           (OLD.intent_id, OLD.client_id, OLD.request_key, OLD.listing_id, OLD.requested_gpu_count,
            OLD.duration_seconds, OLD.attachment_object_id, OLD.created_at, OLD.admit_by)
        OR OLD.quote_committed_at IS NOT NULL
        AND (NEW.quote_committed_at, NEW.request_sha256, NEW.price_per_gpu_second_base_units, NEW.price_version,
             NEW.listing_version, NEW.chain_id, NEW.contract, NEW.deployment_id, NEW.escrow_id, NEW.payer, NEW.payee,
             NEW.amount, NEW.expires_at, NEW.provider_ref, NEW.provider_version, NEW.payer_binding_id,
             NEW.payer_binding_version)
            IS DISTINCT FROM
            (OLD.quote_committed_at, OLD.request_sha256, OLD.price_per_gpu_second_base_units, OLD.price_version,
             OLD.listing_version, OLD.chain_id, OLD.contract, OLD.deployment_id, OLD.escrow_id, OLD.payer, OLD.payee,
             OLD.amount, OLD.expires_at, OLD.provider_ref, OLD.provider_version, OLD.payer_binding_id,
             OLD.payer_binding_version)
        OR OLD.signature IS NOT NULL
        AND (NEW.signature, NEW.quote_published_at) IS DISTINCT FROM (OLD.signature, OLD.quote_published_at)
        -- C-1 additions: the decision.
        OR OLD.state = 'PENDING' AND NEW.state = 'ADMITTED'
        AND (OLD.quote_committed_at IS NULL OR OLD.signature IS NULL OR NEW.job_id IS NULL OR NEW.decided_at IS NULL)
        OR NEW.state = OLD.state AND (NEW.decided_at, NEW.job_id) IS DISTINCT FROM (OLD.decided_at, OLD.job_id)
        OR NEW.state = 'ABORTED_NO_JOB' AND NEW.job_id IS NOT NULL THEN
        RAISE EXCEPTION 'escrow_intent_frozen' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = 'trg_escrow_intents_guard_update';
    END IF;
    RETURN NEW;
END;
$intent$;
```

The first four predicates are the `0023` body written out with its `_REQUEST`, `_QUOTE` and `_SIGNATURE` column lists. The three additions: `ADMITTED` needs a committed, signed quote and a job and a decision time; the decision columns change only when `state` changes; an abort carries no job. (`ck_escrow_intents_decision` already ties `decided_at` and `job_id` to the state; the guard adds the quote and signature conditions and the "only with `state`" rule that a check cannot express.)

**Grant matrix:** none. **Readiness pin:** the new `pg_get_functiondef` fingerprint of the function, the unchanged trigger definition (`pg_get_triggerdef` exact, `BEFORE UPDATE ... FOR EACH ROW`), `prosecdef = false`, `proconfig` = `search_path=pg_catalog`, no `PUBLIC` execute. Same-name substitution must fail the pin (the R289-01 lesson).

**Downgrade rule:** restore the `0023` function body verbatim. Refuse the downgrade while any `escrow_intents` row has `state <> 'PENDING'`, because the older guard cannot be reasoned about for decided rows written under C-1 (data would survive; the refusal keeps the contract simple).

**Tests:** BA-01 (guard rejects `PENDING -> ADMITTED` for an unquoted or unsigned intent, for a null job or time, a decided row moves, an abort with a job, the decision columns moving alone); BA-15; the existing `test_the_api_cannot_decide_or_rewrite_an_intent` replaced by the narrower statement of C-2.

## 3. C-2: API admission grant (G-1)

```sql
GRANT UPDATE (state, decided_at, job_id) ON public.escrow_intents TO gpm_api_rw;
```

**Grant matrix after the change** (columns of `public.escrow_intents` for `gpm_api_rw`):

| Privilege | Columns |
|---|---|
| `SELECT` | every column (unchanged) |
| `INSERT` | request columns (unchanged) |
| `UPDATE` | quote columns, `signature`, `quote_published_at` (unchanged) **plus `state`, `decided_at`, `job_id`** |

No other role changes. The column grant is **not** statement-shape authority: the API login can issue any `UPDATE` it holds columns for. C-1 and C-3 are what make a wrong statement fail; the grant alone does not (`DEC-P3-BADMIT-PREPARATION-01` Q4).

**Residual risk, listed for TV1 (Q21):** the same grant lets the API login write `ABORTED_NO_JOB` by direct SQL. A compromised API could abort a `PENDING` intent. This releases the pin and leads to the refund path; it cannot create a Job, move money or change a committed term. Narrowing the abort to the Manager would need a role-aware guard predicate (`current_user`) in C-1, which this candidate does not add.

**Readiness pin:** the exact `UPDATE` column list for `gpm_api_rw` on `escrow_intents` (the effective-privilege matrix of `0017_admin_aggregate_grants`, as `0023` already uses), no table-wide privilege, no `DELETE`, no `TRUNCATE`.

**Downgrade rule:** `REVOKE UPDATE (state, decided_at, job_id) ON public.escrow_intents FROM gpm_api_rw` after C-3 and C-1 are removed, and only after the refusal of section 2.

**Tests:** BA-15 (the real API login can write the decision columns only inside the guarded shape; every other login and every other column is refused); BA-21; grant matrix equality.

## 4. C-3: deferred consistency (E2, CUT-1, CUT-2)

### C-3a. An `ADMITTED` intent has a matching Job and a matching finalized `BOUND` escrow (CUT-2)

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
           AND j.idempotency_key IS NULL AND j.request_sha256 IS NULL) THEN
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

### C-3b. A new Job in funded mode has exactly one canonical admitted intent (CUT-1)

```sql
CREATE FUNCTION public.fn_funded_cutover_seq() RETURNS bigint
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog
AS $cutover$ SELECT NULL::bigint $cutover$;

REVOKE ALL ON FUNCTION public.fn_funded_cutover_seq() FROM PUBLIC;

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

**How the cutover works without a table (Q15, Q16 proposal).** The mode is the body of `fn_funded_cutover_seq()`, owned by the migration owner and writable by no runtime role. This candidate ships it **inert** (`NULL`: the `WHEN` predicate is false, Phase 2 `POST /jobs` is unchanged). Activation is a **separate later revision** (C-3c) that replaces the body with the highest `enqueue_seq` that existed at the cutover (`SELECT <that bigint>`), after safe exits, cutover verification and G4. A Job inserted with `enqueue_seq` above that value then needs an admitted intent at `COMMIT`; every Job at or below it (legacy) is untouched, which is what "no retrocharge" means. `enqueue_seq` is database-owned and monotonic (`GENERATED ALWAYS AS IDENTITY`, F9), so no role can place a new Job below the boundary. `SECURITY INVOKER` is proposed because the API holds `SELECT` on the columns read; `DEFINER` is not needed (Q16).

### C-3c. Activation (not in this candidate)

A later revision replaces `fn_funded_cutover_seq()`, with its own G3 and the G4 gate. Not requested here. Included so that the inert trigger above has a defined, reviewable way to become active, and so that its readiness pin covers the body (below).

**Grant matrix:** none new. The API already holds `SELECT` on `jobs` columns read by C-3a and on `escrow_intents` and `chain_escrows` (F11).

**Readiness pin:** for both trigger functions and `fn_funded_cutover_seq`: exact `pg_get_functiondef` fingerprint, `prosecdef = false`, `proconfig`, no `PUBLIC` execute; for both triggers: exact `pg_get_triggerdef` (including the `WHEN` predicate), `tgdeferrable`, `tginitdeferred`, `tgenabled = 'O'`, and the table. A same-name substitute (a `WHEN (false)`, an always-true check, `tgenabled` changed) fails readiness (the R289-01 lesson), and a pin test substitutes each and expects the failure. Readiness also reports whether `fn_funded_cutover_seq()` is `NULL` (inert) or a value (active).

**Downgrade rule:** drop the two triggers, then the three functions. Refuse while `fn_funded_cutover_seq()` is not `NULL`, while any `escrow_intents` row is `ADMITTED`, or while any `chain_actions` row of kind `BIND` exists. Restore from backup is checked by the same pin.

**Tests:** BA-18 to BA-21 (direct `INSERT INTO jobs` under the real API login after activation fails at `COMMIT`; before activation succeeds as in Phase 2; an intent of another client, Listing, count or duration; a Job named by two intents; a Job with a non-`BOUND` or unequal escrow; a legacy Job untouched; the column grant is not statement shape); pin-substitution negatives; downgrade refusals. Activation tests need the C-3c revision and are `NOT_RUN` until it exists.

## 5. C-4: Manager abort capability (G-4, Q11, Q20)

**Proposal, pending TV1 Q20.**

```sql
GRANT SELECT (intent_id, client_id, listing_id, state, decided_at, job_id, created_at, admit_by,
              quote_committed_at, signature)
    ON public.escrow_intents TO gpm_manager_rw;
GRANT UPDATE (state, decided_at) ON public.escrow_intents TO gpm_manager_rw;
```

`job_id` is **not** granted for `UPDATE`, so the Manager cannot write `ADMITTED` (the decision check requires a `job_id` and C-1 requires it): column choice, not a role-aware guard, is what limits the Manager to the abort. The Manager abort statement is `UPDATE ... SET state = 'ABORTED_NO_JOB', decided_at = clock_timestamp() WHERE state = 'PENDING'` under the intent row lock only, serialized against `admit` on that row.

**Why this may be the wrong place:** the existing Manager/Maintenance capability to use is TV1's call (Q20); `admit_by` expiry is a candidate predicate and never an automatic release. If TV1 chooses another existing capability, only the role name in these two statements changes; the guard, the pins and the tests do not. No new role or login is created in either case.

**Readiness pin:** the exact column set for `gpm_manager_rw` on `escrow_intents`. **Downgrade rule:** revoke both grants; refuse while any `ABORTED_NO_JOB` row exists that the older guard cannot reason about (same refusal as section 2). **Tests:** BA-28, BA-29 (needs the discovery job), BA-24 (unknown `COMMIT` of an abort), BA-11, direct-role negatives (the Manager cannot admit, cannot write `job_id`, cannot touch a decided row, cannot reprice).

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

## 7. Not in this candidate, and why

| Item | Reason |
|---|---|
| admitted pin lifecycle, purge marker, retained/purged readback (G-6) | needs B-CLEAN (#287) and the D15 retention bounds; the mechanism must change `ck_escrow_intents_decision` or add a marker and a purge-time step, which is not designable against #287 as it stands |
| funded price, Listing versions, provider and payee projection columns | D-LIST (#289, HOLD) and B04B-P (#285) own them; admission reads them through the `ProviderFence` seam (`repositories/escrow_admission.py`) |
| shared stream fence | **no DDL.** A reader takes `pg_advisory_xact_lock_shared` on the same hashed key the indexer takes exclusively; shared and exclusive on one key already conflict. The adapter does this today. This corrects the G-5 row of `TV2_B_ADMIT_PREPARATION.md` (corrected there in the same PR series) |
| `escrow_id` lock | already in `repositories/escrow_intents.py`; no change |
| settlement and refund obligation | B-SETTLE (#290) |
| funded cutover value (C-3c) | a later revision at G4 |

## 8. Readiness and downgrade summary

| Candidate | Pins | Downgrade refuses while |
|---|---|---|
| C-1 | function fingerprint, trigger definition, `prosecdef`, `proconfig` | any decided intent exists |
| C-2 | `gpm_api_rw` effective column grants on `escrow_intents` | (follows C-1) |
| C-3 | two functions, `fn_funded_cutover_seq`, two trigger definitions with `WHEN`, deferrable flags, enabled flag; cutover state reported | an `ADMITTED` intent exists, the cutover is active, or a `BIND` exists |
| C-4 | `gpm_manager_rw` effective column grants on `escrow_intents` | an aborted intent exists |
| C-5 | exact policy `with_check`, `gpm_manager_rw` grants | a `BIND` action exists |

Every pin uses the repository's catalog and deparse approach (`common/rollout_readiness.py`), not names alone. Every downgrade runs under the existing `ACCESS EXCLUSIVE` guard style of `0010_settlement_fence.py` and `0015_job_purge.py` so that a concurrent writer cannot add a row after the check.

## 9. Test list by candidate (all `NOT_RUN` in this document)

| Candidate | Native tests (IDs of `TV2_B_ADMIT_PREPARATION.md` section 13) |
|---|---|
| C-1 | BA-01, BA-15 |
| C-2 | BA-15, BA-21, grant matrix |
| C-3 | BA-18, BA-19, BA-20, BA-21 and pin-substitution negatives |
| C-4 | BA-11, BA-24, BA-28, BA-29 and direct-role negatives |
| C-5 | BA-17, BA-25 |
| adapter (this PR, runs against the grant of C-2 only on the disposable database) | BA-02, BA-03, BA-04, BA-05, BA-06, BA-09, BA-10, BA-11, BA-13, BA-14, BA-16, BA-24, BA-26, BA-28 |
| blocked placeholders (skipped, named) | BA-05b, BA-07, BA-08, BA-22, BA-25, BA-27 |

## 10. Open items for TV1 before final G3

| # | Item |
|---|---|
| Q15 | accept the inert-function marker (`fn_funded_cutover_seq`, activated by a later revision) or name another existing owned object |
| Q16 | accept `SECURITY INVOKER` for C-3 |
| Q20 | the capability for abort: `gpm_manager_rw` (C-4) or another existing one |
| Q21 | accept the residual risk that the API grant of C-2 lets the API login write `ABORTED_NO_JOB`, or require a role-aware guard |
| Q18 | the first-attempt seam (C-5 depends on it) |
| Q17 | what remains after the obligation closes (G-6, B-CLEAN) |

Nothing here has been run. CI is the test run; until CI is green on the exact head every statement above is written, not verified.
