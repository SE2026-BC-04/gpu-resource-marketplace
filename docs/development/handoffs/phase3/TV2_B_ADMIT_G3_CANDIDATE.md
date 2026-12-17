# TV2 G3 candidate: B-ADMIT DDL and ACL (PROPOSED, not applied, not a migration)

**Revision 4, implemented as migration `0026_b_admit_admission`** after `DEC-P3-BADMIT-G3-02` (scoped G3 implementation granted; the exact SQL is `common/admission_capability.py`, the owner, privileges, policy and fingerprints are in the migration and `rollout_readiness.admission_problems`; the final revision id and parent are re-assigned against the accepted single-head predecessor if B04B-P #295 lands first). (implements the capability direction TV1 approved on `77b3b6d2`; revision 3 answered `PARTIAL_REMEDIATION_ACCEPTED` at `c1832aff`; the review of `5ca1c2c8` (`CAPABILITY_IMPLEMENTATION_ACCEPTED_IN_PART`) is answered in the same revision: inert C-3 pair and marker written, caller-supplied deployment removed, event kind proven, abort deadline-only). Based on `main` at `5bf8fb0e` (0024 landed). **The exact SQL is `backend/tests/b_admit_candidate_sql.py` in this PR** (one source, applied to the disposable database by the native tests); this document states the capability, ACL, readiness, downgrade and test contract around it. No competing direct-grant path remains: the earlier C-2 and C-4 table grants are **withdrawn**. **Delivery ID:** B-ADMIT. **Change class:** L3. **Status: PROPOSED G3 candidate.** This file is review material. It is **not** a migration, it creates no revision file, it grants nothing, and it authorizes nothing: no DDL, ACL, cutover, funded activation or runtime change follows from it (`DEC-P3-BADMIT-PREPARATION-01`: exact B-ADMIT DDL, ACL, cutover mechanism and authority changes need a scoped G3 on a candidate based on the accepted predecessor; runtime activation stays HOLD).

Companion documents: `TV2_B_ADMIT_PREPARATION.md` (the design, on the #286 branch), the inert adapter `backend/src/gpu_marketplace/repositories/escrow_admission.py` and its tests `backend/tests/test_escrow_admission_postgres.py` (this PR).

## 0. Migration lane and chain order

- **Provisional revision id: `PROVISIONAL_b_admit_funded_admission`.** No final number is chosen. The number and the parent are assigned at G3 by TV2 and TV1 against the single accepted head.
- **Chain order (one head, one lane):** `0023_escrow_intent_schema` -> D-LIST `0024_listing_versions` (**landed**, #289) -> B04B-P (#295, not landed) -> **B-ADMIT (this)** -> B-SETTLE (#290).
- The candidate is written against `0023` and `0024` objects as they are on `main` at `5bf8fb0e` and against nothing from the unlanded revisions. D-LIST's `listing_version`, `price_version` and unit price are therefore **in scope now** (the adapter compares them, test BA-05b); the provider and payee projection still waits for B04B-P. Where a statement would touch an object that D-LIST or B04B-P adds, it says so and is left out (section 8).
- If B-ADMIT is reviewed before an earlier revision lands, the file is rebased onto the then-accepted head; the SQL below does not depend on the number.

## 1. Candidate summary

| ID | What | Closes | Status |
|---|---|---|---|
| C-A | `fn_admit_intent`, `SECURITY DEFINER`, `EXECUTE` for `gpm_api_rw` only | R292-01, E1 (admit), exact one-Job/reference/audit/decision write | **written** (everything except the B04B-P provider fence) |
| C-B | `fn_abort_intent`, `SECURITY DEFINER`, `EXECUTE` for `gpm_manager_rw` only | R292-03 | **written**; the eligibility predicate is the minimum derivable from approved facts, Q20 may add to it |
| C-1 | decision guard trigger: a decision write is legal only when `current_user` is the owner of the matching function | defence in depth against a stray grant | **written** |
| C-3 | deferred consistency: intent to Job and Job to intent, inert cutover marker `fn_funded_cutover_seq()` (`NULL`) | E2, CUT-1, CUT-2 | **written inert** (`ADMITTED_CONSISTENCY`, `FUNDED_JOB_CONSISTENCY`, `CUTOVER_MARKER`); the activated value and live activation proof are G4 |
| C-P | `fn_job_escrow_pin()`: the manifest-pinned JobEscrow deployment and `EscrowBound` topic, inert (no row, fail closed), no runtime `EXECUTE` | R292-01 trusted inputs | **written inert**; the installed body is the deployment's validated manifest |
| C-5 | Manager `BIND` insert policy and reads | G-3 | needs TV3 and Agent B (Q18) |

**Withdrawn:** C-2 (`UPDATE (state, decided_at, job_id)` for `gpm_api_rw`) and C-4 (the Manager `UPDATE` grant). No runtime role holds a direct decision-column `UPDATE`; the Manager needs no `SELECT` on `escrow_intents` at all, so the raw `signature` read of the earlier draft is gone too. The finalized-BIND verification (old C-6) is **inside** `fn_admit_intent`: no `chain_events` grant and no extra callable.

Out of this candidate: the admitted pin lifecycle and purge marker (needs B-CLEAN, section 8), the provider and payee fence and the registry stream fence (B04B-P #295), the settlement obligation (B-SETTLE), the funded cutover **value** (C-3c, G4), and any new role, login or table. **No new role, login or table is used anywhere below.**

## 2. The capability boundary (C-A, C-B, C-1)

**Who may write what.** `jobs` for a funded Job, `simulation_references`, the `JOB_SUBMIT` audit event and the decision columns of `escrow_intents` are written by `fn_admit_intent` in one transaction; the decision columns for an abort by `fn_abort_intent`. `gpm_api_rw` and `gpm_manager_rw` receive `EXECUTE` on their own function only; `PUBLIC` has none. Direct `UPDATE (state, decided_at, job_id)` is granted to nobody.

**The definer reconciliation.** Under `SECURITY DEFINER`, `current_user` is the function **owner**, not the calling login. The guard therefore does not test the caller's role. It allows `ADMITTED` only when `current_user` is the owner of `fn_admit_intent`, and `ABORTED_NO_JOB` only when it is the owner of `fn_abort_intent`; a login, or any role it can `SET`, is never the owner. Statement shape is also enforced: the decision columns move only with `state`, `ADMITTED` needs a committed and signed quote, a `job_id` and a time, an abort carries no `job_id`, and a return to `PENDING` is refused.

**Trusted inputs.** The caller passes no chain, contract, deployment or event kind. The pinned deployment and the `EscrowBound` topic come from `fn_job_escrow_pin()`, readable only by the definer owner; the shipped body returns no row and the admission then returns `TRUSTED_STATE_FAILURE` (inert, unwired). The simulation reference fields (`seed`, `algorithm`, `outcome`, `reason`, digest) are confined to the approved Phase 2 `POST /jobs` reference-generation contract: the same trusted API process computes them with `create_simulation_reference`, the table CHECKs fix their shape, and no oracle material is read or exposed here; the Worker, count and duration passed are compared with the locked rows and the Job id is checked by the primary key. A direct call with other values either fails closed or is refused by the CHECKs and rolls back whole.

**Actual owner, from the repository (not assumed).** `common/db_roles.py` defines `gpm_recovery_owner` (`NOLOGIN`, no members) as the owner of the Gate B recovery functions only; no role exists for admission and none is created here. So the functions are owned by the migration role that runs the revision (the database owner in the disposable cluster; `0014` shows the pattern: a superuser migration role assigns owners). The native test pins this exactly (`prosecdef`, `proconfig`, owner equals the database owner, `proacl` exactly one runtime group). Reusing `gpm_recovery_owner` is **not** proposed (it would widen that role). Whether to add a dedicated `NOLOGIN` admission owner is a TV1 decision and an unapproved new role until then.

**Safe owner, caller, `EXECUTE` and `search_path` boundary (pinned by readiness):**
* owner: the migration role (see above); not a member of either runtime group. No new role. *Residual risk, stated:* a definer function runs with the owner's privileges, so a dedicated `NOLOGIN` owner would be the safer choice but needs an owner decision.
* `prosecdef = true`, `proconfig = {search_path=pg_catalog, pg_temp}`, every object is schema-qualified, no dynamic SQL (`EXECUTE format` appears nowhere), no `RAISE` of caller data;
* `proacl`: owner plus exactly one runtime group; `PUBLIC` revoked;
* fixed argument list; identity comes from validated inputs: the client id is the authenticated principal passed by the adapter and is matched against the intent row (`INTENT_NOT_FOUND` otherwise); the Job id is caller-generated because the oracle reference is derived from it, and a duplicate id fails on the primary key.

**What `fn_admit_intent` does.** (the caller-supplied chain, contract and deployment arguments of the earlier draft are gone) Canonical order, `READ COMMITTED`: Worker fence (shared) from an unlocked locator, intent row, Listing row, the JobEscrow stream fence (shared) then the payer wallet lock then the escrow lock, then every currentness fact in later statements: deadline (database clock), payer binding, Worker hold, Listing status, GPU count, `listing_version`, `price_version` and unit price, the finalized stream (checkpoint present and not quarantined), the escrow (`BOUND`, equal to the committed terms), the exact BIND (below) and the attachment from the object rows. Only then the one write set. A refusal returns a typed result and has written nothing; a contradiction returns `TRUSTED_STATE_FAILURE`, which the adapter raises as `TrustedStateFailure`.

**Finalized BIND identity (R292-02).** The function requires a `chain_actions` row of kind `BIND` with `obligation_id` = the intent, `business_id` = the escrow, the pinned deployment and `state = SUCCEEDED`, closed by the exact event the `BOUND` row names; and a `chain_events` row at that key whose `action_id` and `action_digest` equal the action's, on the canonical block of the stream and not beyond the checkpoint. The event itself is also proven by kind: its `topics` must be exactly three, the first the pinned `EscrowBound` topic, then this escrow and this action id, and its data the action digest. A matching key, action and digest of the **wrong kind** (for example the funding event) is `TRUSTED_STATE_FAILURE` (test `bind-wrong-kind`). A valid BIND of another escrow or obligation fails; an in-flight (`PENDING`) BIND is the retryable `ESCROW_NOT_FINALIZED`; a missing or mismatching one is `TRUSTED_STATE_FAILURE`. **Not provable here:** approved trusted freshness evidence. The checkpoint has no verification timestamp, so no freshness rule is invented; the case is the placeholder `BA-23b`. The checkpoint generation is held steady by the shared fence for the whole transaction.

**Eligibility of an abort (R292-03), evaluated by `fn_abort_intent` under the intent row lock:** **every** intent (quoted or not) is eligible only after `admit_by` (necessary, never sufficient; there is no early abort, matching the approved deadline-based Maintenance discovery), and never while a `BIND` attempt of that obligation is `PENDING` (an in-flight attempt must be reconciled first, because it may still become a finalized `BOUND`). Both race orders and unknown-`COMMIT` readback are native tests. Anything beyond that (Q18 first-attempt reconciliation, Q20 owner) adds a condition to this one function; it never widens a grant. The late-`BOUND` refund after an abort stays the B-SETTLE obligation (`BA-25`, `NOT_RUN`).

**What stays in the adapter.** Computing the simulation reference (the oracle algorithm is Python), choosing the Job id, the typed result mapping, the readback and `CommitOutcomeUnknown` / proven-rollback handling. The adapter passes the Listing's Worker, count and duration it read unlocked; the function compares them with the locked rows and refuses on any difference.

**Readiness pin:** for the two decision functions, `fn_job_escrow_pin`, `fn_funded_cutover_seq`, the three trigger functions and the guard function: `pg_get_functiondef` fingerprint, `prosecdef`, `proconfig`, `proowner`, `proacl`; for the guard trigger: `pg_get_triggerdef` exact, `tgenabled = 'O'`; and the effective column grants of `gpm_api_rw` and `gpm_manager_rw` on `escrow_intents` containing **no** `UPDATE` of the three decision columns. A same-name substitute fails the pin (R289-01).

**Downgrade rule:** drop the guard trigger, then the three functions; refuse while any `escrow_intents` row has `state <> 'PENDING'`.

**Native tests of this PR (real logins, disposable database):** both identities through their adapters and both race orders (abort wins after expiry, admission that commits first blocks the abort); the API login refused on direct abort and on the abort function; the Manager login refused on direct admit and on the admit function; the guard refuses a decision even with a stray grant, including linking a **pre-existing matching Job**; the decision columns never move alone; both eligibility refusals; unknown `COMMIT` and a proven rollback for both calls; the BIND negatives (no action, other escrow, wrong digest, in-flight); the quote for an unpinned stream. All `NOT_RUN` here; CI is the run.

## 4. C-3: deferred consistency (E2, CUT-1, CUT-2, R292-01)

### 4.0 The invariant

> **A funded Job exists if and only if the one authorized admission boundary created it and decided its intent `ADMITTED` in the same transaction, and the escrow of the intent is a matching finalized `BOUND` row at commit.**

Revision 2 tried to prove "same transaction" with `xmin`. That is **withdrawn**: `xmin` is the writer of the *current row version*, so a pre-existing Job that is merely `UPDATE`d in the transaction also carries the current transaction id. A trigger cannot tell a created row from an updated one. The proof is by **capability**, not by row metadata: only one object may write the decision columns, and that object inserts the Job itself and links the id it just returned (`INSERT ... RETURNING id`). With no other role holding `UPDATE (state, decided_at, job_id)`, a pre-existing Job can never be linked (section 2). The two triggers below are the commit-time consistency backstop around the boundary of section 2, not the boundary.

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

**Reads the Manager would need for the BIND fence** (all `SELECT`, the exact columns to be named at G3 against the then-accepted head): `escrow_intents` (the committed terms and the decision columns, never `signature`), `wallet_bindings` (`id user_id chain_id address version state`), `gpu_listings` and `workers` (the columns the Manager already holds for allocation, and `security_hold`, to be confirmed against its present effective grants rather than re-granted), `chain_escrows` and `indexer_checkpoints` (the Manager already has these, `0020` `RUNTIME_GRANTS`), `storage_attachment_pins`. B04B-P and D-LIST will add the provider and Listing-version reads; they are not named here.

**What this does not do.** It does not design the first-attempt authorization seam of the relay (R286-02). The seam, its read and its lock order are Agent B and TV3's, with TV2's fence read; the relay lane and action locks come after the domain fence and no domain lock follows them. It writes no `BIND` row by itself; it only makes the existing row legal for the Manager. `NEEDS` TV3 and Agent B before it can be exact.

**Readiness pin:** `pg_policies` text of `pl_chain_actions_manager_insert` (exact `with_check`), the effective column grants of `gpm_manager_rw`. **Downgrade rule:** restore the `0022` policy text; refuse while any `BIND` action exists. **Tests:** BA-17 (a second enqueue of one obligation is `AlreadyRecorded`; an intent held, expired or aborted refuses a new attempt; the Manager can insert a `BIND` and no other new kind; the API still cannot insert one).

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
| C-A, C-B, C-1 | both functions and the guard function: fingerprint, `prosecdef`, `proconfig`, `proowner`, `proacl`; the guard trigger definition and `tgenabled`; no runtime `UPDATE` of the decision columns | any decided intent exists |
| C-3 | two functions, `fn_funded_cutover_seq` and its `EXECUTE` ACL, two trigger definitions with `WHEN`, deferrable flags, enabled flag; cutover state reported; `last_value >= marker` | an `ADMITTED` intent exists, the cutover is active, or a `BIND` exists |
| C-5 | exact policy `with_check`, `gpm_manager_rw` grants | a `BIND` action exists |

Every pin uses the repository's catalog and deparse approach (`common/rollout_readiness.py`), not names alone. Every downgrade runs under the existing `ACCESS EXCLUSIVE` guard style of `0010_settlement_fence.py` and `0015_job_purge.py`.

## 10. Test list by candidate (all `NOT_RUN` in this document; a CI result is reported separately, on an exact head)

| Candidate | Native tests (IDs of `TV2_B_ADMIT_PREPARATION.md` section 13) |
|---|---|
| C-A, C-B, C-1 | BA-02, BA-03, BA-04, BA-05, BA-05b, BA-06, BA-09, BA-10 (including the BIND negatives), BA-11 (both orders), BA-13, BA-14, BA-15 (real-role denials), BA-16, BA-24, BA-26 (lineage negatives, pin/delete race), BA-28 and the R292 regressions: in `backend/tests/test_escrow_admission_postgres.py` |
| C-3 | inert marker leaves a Phase 2 API Job insert unchanged; active marker refuses a bare Job insert at commit and leaves no Job/reference; the function still admits when active; a legacy Job below the marker is untouched; the admitted pair refuses a decision without a Job or a BOUND escrow; `EXECUTE` of the marker per role: written. Activation serialization and restore (BA-01, BA-18): G4 placeholders |
| C-5 | BA-17, BA-25 |
| trusted inputs | direct call with another Worker, count, duration, client; table-CHECK refusals roll back whole; reused Job id rolls back whole; quote for an unpinned stream and an uninstalled pin fail closed; catalog pin of owner, `prosecdef`, `proconfig`, `proacl` and no direct decision `UPDATE` |
| blocked placeholders (skipped, named) | BA-01 and BA-18 (G4 activation), BA-08, BA-17, BA-22 and BA-23b (production observation and bound; section 10b), BA-25 (relay and B-SETTLE), BA-27 (B-CLEAN), BA-29 (discovery) |

## 10a. Owner decision implemented (`DEC-P3-BADMIT-G3-02`)

Dedicated `NOLOGIN` role `gpm_admission_owner`, created by the role bootstrap (no member, no membership, no `SUPERUSER`, `BYPASSRLS`, `CREATEROLE`). It owns exactly `fn_admit_intent` and `fn_abort_intent`. Its privileges are column-level, derived from the function bodies and the triggers firing in their transaction (`OWNER_GRANTS`; `UPDATE (updated_at)` on two tables only because PostgreSQL needs an `UPDATE` column for a row lock), plus `EXECUTE` on the three inert markers and one `chain_actions` read policy for `BIND` rows (`pl_chain_actions_admission_read`). No `DELETE`, no sequence, no table-wide grant. `gpm_recovery_owner` is untouched. The deferred trigger functions stay `SECURITY INVOKER` and run at `COMMIT` as the login that commits (the API for an admission); the API already holds the reads they need. The abort capability fails closed behind `fn_intent_abort_authorized()` (shipped `false`); the admission pin is empty and the cutover marker `NULL`. The migration refuses unless the migration role is a superuser or a member of the owner role. Downgrade refuses once any intent is decided.

## 10b. Provider and payee fence, registry evidence and freshness (`DEC-P3-BADMIT-CLOSEOUT-05`)

For a NEW admission only (a decided replay returns before any of this; abort reads none of it). Two further inert trusted inputs, owner-callable only, shipped inert like the JobEscrow pin: `fn_registry_pin()` (no row: the manifest's GPURegistry stream, which must differ from the JobEscrow stream) and `fn_registry_freshness_bound()` (`NULL`: no approved bound, and the table's `PENDING_PARAMS` stays open). No session setting, argument or test value is read as authority.

Lock order is unchanged: Worker fence, intent, Listing, then the JobEscrow stream fence and the registry stream fence (both shared; no writer takes both), the payer wallet lock, the escrow lock. Every fact below is read after the last wait.

Refusal `PROVIDER_STALE` (no Job, no decision) when any of these fails: one finalized registration of the intent's Worker on the registry stream, active, `chain_version` above zero, no pending action, `provider_ref` and `chain_version` equal to the quote's `provider_ref` and `provider_version`, `wallet` equal to the quote's payee; the registration's binding is the Worker account's ACTIVE binding of that version, on the registry chain, with the same address; the registration event exists on the canonical block at or below the registry checkpoint; the registry checkpoint exists, is unquarantined and is at or above the registration block; a bound exists and is positive; the verified observation equals the checkpoint's head number, hash and generation, is not in the future and is no older than the bound. A missing or equal registry pin refuses as `TRUSTED_STATE_FAILURE`, like the JobEscrow pin.

Owner grants added, all column level `SELECT`, no write, no runtime grant, no membership: `provider_registrations (worker_id, chain_id, contract, deployment_id, provider_ref, chain_version, chain_active, wallet, wallet_binding_id, wallet_binding_version, block_number, tx_hash, log_index, pending_action_id)` (identity to find the row, the projection compared with the quote and the binding, the event key, and the pending marker only); `indexer_stream_verifications (chain_id, contract, deployment_id, verified_block_number, verified_block_hash, verified_generation, verified_at)` (the observation, its head and its database-clock time); `indexer_checkpoints (block_hash)` (the checkpoint's head hash, compared with the observation). No pending-action detail, no `id` or `version`. Downgrade revokes them with the rest of the owner's matrix and drops the two inputs.

**Split out (TV1, #292):** `SELECT (user_id)` on `workers` is not in this revision. The admission needs the Worker's account to prove that the payee binding belongs to the Worker; as `gpm_admission_owner` the read is refused, the account stays unknown and a NEW admission refuses (`PROVIDER_STALE`), so the revision fails closed without it. The two callers differ: the API login already holds `SELECT` on every `workers` column (revision 0007, `PHASE1_API_GRANTS`) and reads the account through its own privilege, but a `SECURITY DEFINER` body runs as the owner, so that privilege is not available inside the function. Native tests show both effective privileges and the actual read results; the success-path tests add the grant as a test device only. If TV1 confirms the need, the minimum request is `gpm_admission_owner`, `workers`, column `user_id`, `SELECT`, with its downgrade revoke in the existing owner matrix.

Not claimed: BA-22 and BA-23b production integration. The production bound is `PENDING_PARAMS` and no authenticated Indexer observation proof exists; the mechanism is tested with a test bound installed by the disposable owner. BA-01, BA-18, BA-25, BA-27 and BA-29 stay NOT_RUN.

## 11. Open items for TV1 before final G3

| # | Item |
|---|---|
| owner | decided: dedicated `gpm_admission_owner` (section 10a) |
| Q15, Q16 | the inert-marker function (C-3, now written) and `SECURITY INVOKER` for its two trigger functions (the Job trigger's `WHEN` calls the marker, so `gpm_api_rw` holds `EXECUTE` on it only) |
| Q18 | first-attempt reconciliation: whether the abort eligibility needs more than "deadline passed and no in-flight BIND" |
| Q20 | the owner of the maintenance job that calls `fn_abort_intent` |
| freshness | the observation exists (`indexer_stream_verifications`); the production bound is `PENDING_PARAMS` (`BA-23b`) |
| #295 | entered `fn_admit_intent` in section 10b |

Nothing here has been run. CI is the test run; until CI is green on the exact head every statement above is written, not verified.
