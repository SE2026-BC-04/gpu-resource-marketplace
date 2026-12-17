# TV2 G3 candidate: B-SETTLE schema and ACL (PROPOSED, not executed)

**Delivery ID:** B-SETTLE (legacy `B04E`). **Change class:** L3. **Companion of:** [`TV2_B_SETTLE_PREPARATION.md`](TV2_B_SETTLE_PREPARATION.md).

**Status: PROPOSED. Revision 3: implemented as revision `0027_settlement_obligation` (parent `0026_b_admit_admission`) under `DEC-P3-BSETTLE-G3-02` and `DEC-P3-BSETTLE-HANDOFF-03`.** The exact, current SQL is `backend/migrations/versions/0027_settlement_obligation.py` (the new single head; the predecessors only list it in `APPROVED_HEADS`) and it is what native tests BSET-N-21 to 33 apply; where this file's older SQL differs, the code governs. Differences: the guard also takes the canonical Worker fence and the stream fence, refuses a `PAY` for a held Worker (hold read after the fence), requires a non-quarantined checkpoint, a `BOUND` escrow with binding provenance and terms equal to the stored quote, and the grants are `escrow_intents` (13 columns incl. `quote_committed_at`), `disputes` (`id job_id status decision`) and `chain_blocks` (6 columns incl. `block_timestamp`). `indexer_checkpoints` and `chain_escrows` are already granted to the Manager by `0020` and the Manager already has table-level `SELECT` on `job_reputation_contributions`, `jobs` and `workers (id, security_hold, ...)`, so nothing is added there. The checkpoint freshness bound is the store's `max_checkpoint_age` (a required parameter, `PENDING_PARAMS`); PostgreSQL does not hold it, so freshness is application-only. **Overlap list for the final reconcile with #291:** the `disputes (id job_id status decision)` Manager `SELECT` grant. Downgrade revokes only the three grants this delta adds.

**Original status text.** No revision file, grant or role exists, none is applied and none is authorized by this file. The SQL below has been written for review and has **not been run** against any database; every test in section 8 is `NOT_RUN`. It answers DEC-P3-BSETTLE-PREPARATION-01 (TV1) Q5 and Q9 and the "exact design in G3" clause of R290-04, so that TV1 can review the settlement DDL and ACL together with the other candidates of the same lane.

## 0. Identity and order in the migration lane

| Item | Value |
|---|---|
| Provisional revision id | `PROV-B-SETTLE-01` (placeholder; the file name, the number and `revision` are assigned at G3 and are not chosen here) |
| Lane order | D-LIST `0024` -> B04B-P -> B-ADMIT -> **B-SETTLE** |
| Parent | the revision of B-ADMIT, whatever number it receives. This candidate must not be rebased onto `0023` and must not allocate a number of its own |
| Heads | exactly one at every step. This candidate adds no second head |
| New role or login | none. Only `gpm_manager_rw` receives anything |
| New table | none (Q4: one canonical obligation, the intent; no separate settlement table) |

**What it needs from earlier revisions (and states as pins, not as assumptions):**

| Needs | From |
|---|---|
| `escrow_intents.state`, `decided_at`, `job_id` and their frozen-row guard | `0023` (columns) and B-ADMIT (the writer and its grant) |
| `chain_actions` with unique `(kind, obligation_id)` for `SETTLE`, `decision` exactly for `SETTLE`, the insert guard that sets `call_fingerprint` | `0022` |
| `chain_escrows.state` (2 = `BOUND`), `indexer_checkpoints.quarantine_reason` | `0020` |
| `disputes`, the final correction constraints on `job_reputation_contributions` | `0016` |
| `gpm_manager_rw` already holds `UPDATE` on at least one column of `jobs` (needed for `FOR SHARE`) | Phase 2; pinned by the readiness check below |

## 1. Objects this candidate would create

| # | Object | Kind |
|---|---|---|
| 1 | `pl_chain_actions_manager_settle_insert` | additional permissive RLS policy: `INSERT` of `SETTLE` rows for `gpm_manager_rw` only |
| 2 | `fn_chain_actions_settle_backstop()` and `trg_chain_actions_settle_backstop` | `BEFORE INSERT` guard, `SECURITY INVOKER`, for `kind = 'SETTLE'` only |
| 3 | `ix_escrow_intents_settle_discovery` | partial index for discovery |
| 4 | column `SELECT` grants to `gpm_manager_rw` on six tables | section 3 |

Nothing else. Specifically no `SECURITY DEFINER`, no `DELETE`, no `UPDATE` on `chain_actions` for the Manager, no grant on `simulation_references`, `anchor_*`, key tables or signed bytes, and no change to the Relayer, API, Indexer or Anchor groups.

## 2. DDL (exact SQL, unexecuted)

### 2.1 Policy

An additional permissive policy ORs with whatever B-ADMIT does to the existing policy, so this candidate does not depend on its text and cannot conflict with it.

```sql
CREATE POLICY pl_chain_actions_manager_settle_insert ON public.chain_actions
    AS PERMISSIVE FOR INSERT TO gpm_manager_rw
    WITH CHECK (kind = 'SETTLE');
```

The existing read policy `pl_chain_actions_manager_read` already includes `SETTLE`. Column `INSERT` on `chain_actions` is already granted to the Manager (`id` ... `obligation_id`, which includes `decision`). The Manager's `SELECT` set stays as it is: it does not include `decision`, `calldata` or `business_id`, and the readback needs none of them (section 5).

### 2.2 The backstop guard

The guard re-derives the lawful verdict from the committed domain rows and refuses an insert that does not equal it. It is the database copy of `settlement/policy.py`; the policy is implemented once in pure code and this text is written from it (parity test BSET-G-05). `'168 hours'` is an elapsed interval. Calendar arithmetic (`'7 days'`) is never used, so the session `TimeZone` and daylight-saving offsets cannot change the cutoff (R290-01).

```sql
CREATE FUNCTION public.fn_chain_actions_settle_backstop() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $settle$
DECLARE
    v_state text; v_job uuid; v_chain bigint; v_contract bytea; v_deployment bytea; v_escrow bytea;
    v_status text; v_reason text; v_terminal timestamptz;
    v_initial text; v_effective text; v_by uuid; v_version smallint;
    v_dispute uuid; v_dstatus text; v_ddecision text;
    v_expected smallint;
    v_found boolean;
BEGIN
    -- 1. the obligation is a committed intent whose escrow and deployment equal the action's
    SELECT state, job_id, chain_id, contract, deployment_id, escrow_id
      INTO v_state, v_job, v_chain, v_contract, v_deployment, v_escrow
      FROM public.escrow_intents WHERE intent_id = NEW.obligation_id;
    IF NOT FOUND OR v_escrow IS NULL
       OR (NEW.chain_id, NEW.target_contract, NEW.deployment_id, NEW.business_id)
          IS DISTINCT FROM (v_chain, v_contract, v_deployment, v_escrow) THEN
        RAISE EXCEPTION 'settle_backstop_refused' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = TG_NAME;
    END IF;

    -- 2. the escrow is finalized BOUND on that stream and the stream is not quarantined
    IF NOT EXISTS (SELECT 1 FROM public.chain_escrows
                    WHERE chain_id = v_chain AND contract = v_contract AND deployment_id = v_deployment
                      AND escrow_id = v_escrow AND state = 2)
       OR EXISTS (SELECT 1 FROM public.indexer_checkpoints
                   WHERE chain_id = v_chain AND contract = v_contract AND deployment_id = v_deployment
                     AND quarantine_reason IS NOT NULL) THEN
        RAISE EXCEPTION 'settle_backstop_refused' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = TG_NAME;
    END IF;

    -- 3. the lawful decision
    IF v_state = 'ABORTED_NO_JOB' THEN
        -- the committed, immutable intent decision is the proof; the absence of a Job row is never used as proof
        v_expected := 2;
    ELSIF v_state = 'ADMITTED' THEN
        PERFORM 1 FROM public.jobs WHERE id = v_job FOR SHARE;  -- serializes with TX-OPEN-DISPUTE (Job FOR UPDATE)
        SELECT true, status, failure_reason, terminal_at
          INTO v_found, v_status, v_reason, v_terminal
          FROM public.jobs WHERE id = v_job;
        IF v_found IS NOT TRUE OR v_terminal IS NULL THEN
            RAISE EXCEPTION 'settle_backstop_refused' USING ERRCODE = 'integrity_constraint_violation',
                CONSTRAINT = TG_NAME;
        END IF;
        IF v_status = 'CANCELLED' OR v_reason = 'SYSTEM_FAULT' THEN
            v_expected := 2;  -- no signed receipt, no contribution, not disputable
        ELSE
            SELECT true, initial_category, effective_category, corrected_by_dispute_id, correction_version
              INTO v_found, v_initial, v_effective, v_by, v_version
              FROM public.job_reputation_contributions WHERE job_id = v_job;
            IF v_found IS NOT TRUE
               OR v_initial IS DISTINCT FROM CASE
                    WHEN v_status = 'COMPLETED' THEN 'SUCCESS'
                    WHEN v_reason = 'WORKER_FAULT' THEN 'WORKER_FAULT'
                    WHEN v_reason = 'JOB_FAULT' THEN 'NONE' END THEN
                RAISE EXCEPTION 'settle_backstop_refused' USING ERRCODE = 'integrity_constraint_violation',
                    CONSTRAINT = TG_NAME;
            END IF;
            SELECT id, status, decision INTO v_dispute, v_dstatus, v_ddecision
              FROM public.disputes WHERE job_id = v_job;
            IF v_dispute IS NULL THEN
                -- no Dispute: the exact cutoff, sampled after the Job lock; a correction cannot exist
                IF clock_timestamp() < v_terminal + interval '168 hours'
                   OR v_version <> 0 OR v_by IS NOT NULL OR v_effective <> v_initial THEN
                    RAISE EXCEPTION 'settle_backstop_refused' USING ERRCODE = 'integrity_constraint_violation',
                        CONSTRAINT = TG_NAME;
                END IF;
            ELSIF v_dstatus <> 'RESOLVED' THEN
                RAISE EXCEPTION 'settle_backstop_refused' USING ERRCODE = 'integrity_constraint_violation',
                    CONSTRAINT = TG_NAME;
            ELSIF v_ddecision = 'UPHELD' THEN
                IF v_version <> 1 OR v_by IS DISTINCT FROM v_dispute THEN
                    RAISE EXCEPTION 'settle_backstop_refused' USING ERRCODE = 'integrity_constraint_violation',
                        CONSTRAINT = TG_NAME;
                END IF;
            ELSIF v_version <> 0 OR v_by IS NOT NULL OR v_effective <> v_initial THEN  -- REJECTED
                RAISE EXCEPTION 'settle_backstop_refused' USING ERRCODE = 'integrity_constraint_violation',
                    CONSTRAINT = TG_NAME;
            END IF;
            v_expected := CASE WHEN v_effective = 'SUCCESS' THEN 1 ELSE 2 END;
        END IF;
    ELSE
        RAISE EXCEPTION 'settle_backstop_refused' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = TG_NAME;
    END IF;

    IF NEW.decision IS DISTINCT FROM v_expected THEN
        RAISE EXCEPTION 'settle_backstop_refused' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$settle$;

REVOKE ALL ON FUNCTION public.fn_chain_actions_settle_backstop() FROM PUBLIC;

CREATE TRIGGER trg_chain_actions_settle_backstop
    BEFORE INSERT ON public.chain_actions
    FOR EACH ROW WHEN (NEW.kind = 'SETTLE')
    EXECUTE FUNCTION public.fn_chain_actions_settle_backstop();
```

The error carries a constant message and the trigger name only: no value, key or row content.

**What it deliberately does not check.** (a) The Q3 PAY deferral for a Worker `security_hold`: TV3 has not yet confirmed the refinement, so it stays an application rule and a disabled clause here; adding it later is one more `AND` and its own review. (b) That `calldata` and the digest are the frozen ABI encoding: PostgreSQL cannot compute them and that check stays in the A-RELAY adapter (TV1) with TV3's builder. (c) Whether the stored evidence is nonquarantined and verified: the existing `signed_results` verification and the Job's terminal path own that, and a contribution row exists only for an accepted result. If TV1 wants an explicit clause, it needs a named column and is a separate decision.

### 2.3 Discovery index

```sql
CREATE INDEX ix_escrow_intents_settle_discovery ON public.escrow_intents (decided_at, intent_id)
    WHERE state IN ('ADMITTED', 'ABORTED_NO_JOB');
```

The adapter's `find_undecided` scans this index and anti-joins `chain_actions` on its unique `(kind, obligation_id)`; the result is a hint and `decide` re-reads everything. The index never shrinks for the life of the intent row (MVP scale; revisited with B-CLEAN retention).

## 3. Grant matrix

All grants are column `SELECT` to `gpm_manager_rw`. `NEW` means this candidate adds it; `PIN` means it must already exist and the readiness check refuses a deployment where it does not.

| Table | Columns | Why | State |
|---|---|---|---|
| `jobs` | `id`, `status`, `failure_reason`, `terminal_at` | terminal facts; `UPDATE` on any column is needed for `FOR SHARE` | PIN (Phase 2) |
| `disputes` | `id`, `job_id`, `status`, `decision` | open or resolved, and which | NEW |
| `job_reputation_contributions` | `corrected_by_dispute_id`, `correction_version` (plus the already granted `job_id`, `initial_category`, `effective_category`) | correction provenance | NEW (the first two) |
| `escrow_intents` | `intent_id`, `state`, `job_id`, `chain_id`, `contract`, `deployment_id`, `escrow_id` | the obligation, its escrow and deployment | NEW |
| `chain_escrows` | `chain_id`, `contract`, `deployment_id`, `escrow_id`, `state` | finalized `BOUND` | NEW |
| `indexer_checkpoints` | `chain_id`, `contract`, `deployment_id`, `quarantine_reason` | stream quarantine | NEW |
| `chain_actions` | `INSERT` `SETTLE` rows (policy 2.1); `SELECT` unchanged | the decision | policy NEW, columns PIN |

**Denied by design (negative tests):** the Manager still cannot read `disputes.reason`, `disputes.decision_reason`, `signed_results` bytes or signatures, `simulation_references`, any key or provisioning column, `escrow_intents.signature`, `payer`/`payee`/`amount` terms or request columns beyond the list, `chain_actions.decision`, `calldata` or `business_id`, nor any `chain_tx_attempts` data. The API, Relayer, Indexer and Anchor groups gain nothing and still cannot insert `SETTLE`.

## 4. Readiness pins

The revision would extend its own `RUNTIME_GRANTS` tuple with the `NEW` rows and call the shared verifier exactly as `0023` does (`admin.verify(bind, script, predecessors + RUNTIME_GRANTS)`), so a drifted privilege blocks the rollout:

- the exact column sets of section 3 on each table, for `gpm_manager_rw` and no other group;
- `chain_actions` has RLS enabled and exactly the policies of `0022`, B-ADMIT's, and `pl_chain_actions_manager_settle_insert` (permissive, `INSERT`, `TO gpm_manager_rw`, check exactly `kind = 'SETTLE'`);
- the trigger exists, is enabled (`tgenabled = 'O'`), is `BEFORE INSERT` `FOR EACH ROW` with the `WHEN` clause; the function is `SECURITY INVOKER`, has `search_path = pg_catalog`, and no `PUBLIC` or other `EXECUTE`;
- the index exists with that predicate;
- `gpm_manager_rw` has `UPDATE` on at least one `jobs` column;
- one approved head (`APPROVED_HEADS` lists exactly the new revision); preflight and `lock_timeout` follow `0022` and `0023` (`SET LOCAL lock_timeout`, refused offline).

## 5. Why the Manager needs nothing more: readback and identity

`ChainActionStore.read_action` returns the stored identity and `call_fingerprint`, and the fingerprint commits to `decision` (R215-07). The settlement store therefore recovers the stored decision by comparing that fingerprint with the action rebuilt for `PAY` and for `REFUND` from the same stored `action_id`, with no `SELECT` on `decision`, `calldata` or `business_id`. Test BSET-N-19 (already in the PR, native, no G3 needed) pins this.

Two deciders racing with different proposed ids are serialized on the canonical obligation (section 5.1 of the preparation document) and the loser reads the winner's identity. If a direct insert races anyway, `uq_chain_actions_obligation` refuses the second with SQLSTATE `23505` whatever its `action_id` (BSET-N-15, no G3 needed).

## 6. Downgrade rule

The downgrade refuses while any `chain_actions` row of `kind = 'SETTLE'` exists (they are evidence, as in `0022` and `0023`: no override). With none, in reverse order and under `SET LOCAL lock_timeout`:

```sql
DROP INDEX public.ix_escrow_intents_settle_discovery;
DROP TRIGGER trg_chain_actions_settle_backstop ON public.chain_actions;
DROP FUNCTION public.fn_chain_actions_settle_backstop();
DROP POLICY pl_chain_actions_manager_settle_insert ON public.chain_actions;
-- REVOKE SELECT (<NEW columns of section 3>) ON <table> FROM gpm_manager_rw;  (exactly the NEW rows)
```

Then the shared verifier confirms the parent's grant set exactly. It never revokes a `PIN` row.

## 7. Lock order of the guard (must match the transaction contract)

The guard takes one lock: `jobs` row `FOR SHARE`, after the Listing and Job locks that `TX-SETTLE-DECIDE` already holds, and the same Job lock that `TX-OPEN-DISPUTE` and `TX-RESOLVE-DISPUTE` take `FOR UPDATE`. It reads the intent, escrow, checkpoint, contribution and Dispute rows without a lock: the intent decision and the escrow facts it uses are immutable once committed, and Dispute and contribution changes need the Job lock it already holds. A direct insert that holds nothing still takes the Job share lock, so a filing and a decision cannot both succeed at the cutoff (BSET-G-04). It takes no Worker, Listing, intent, wallet or `escrow_id` lock, so it cannot close a cycle with `TV2_D_LIST_PERSISTENCE.md` §5.

## 8. Tests this candidate needs (all `NOT_RUN`)

PostgreSQL 16, real logins (`gpm_manager_app`, `gpm_api_app`, `gpm_relay_app`, owner only to seed), barriers, no sleeps.

| ID | Oracle |
|---|---|
| BSET-G-01 | grant matrix: exactly the section 3 columns for the Manager; negative tests for each denied column; the other groups unchanged and unable to insert `SETTLE` |
| BSET-G-02 | direct `INSERT` as the Manager is refused with `settle_backstop_refused` for each of: unknown intent; escrow, chain, contract or deployment mismatch; escrow not `BOUND`; stream quarantined; intent `PENDING`; Job not terminal; Job row missing (purged); signed end without a contribution; wrong initial category |
| BSET-G-03 | decision rules: `PAY` for a non-`SUCCESS` effective category and `REFUND` for `SUCCESS` refused; `SYSTEM_FAULT`, `CANCELLED` and `ABORTED_NO_JOB` accept only `REFUND`; `OPEN` Dispute refused; window open refused; `UPHELD` with a wrong `correction_version`, a wrong `corrected_by_dispute_id` or another Job's Dispute refused; `REJECTED` with a correction refused |
| BSET-G-04 | filing against `SETTLE` insert at `terminal_at + 168 elapsed hours`: both commit orders, barrier-joined; never both a committed filing and a lawful `PAY`; the guard's Job share lock blocks and is released |
| BSET-G-05 | parity: the same fact matrix as `BSET-P-*` and `BSET-C-*` runs through `decide_settlement` and through the guard; identical accept/refuse and identical decision for every row |
| BSET-G-06 | elapsed cutoff: with the session `TimeZone` set to a zone with a spring and a fall transition (`America/New_York`), the boundary equals `terminal_at + 168 elapsed hours` exactly, one microsecond either side |
| BSET-G-07 | real-role bypass: a manager session that skips the application inserts a lawful row (accepted) and an unlawful one (refused); a row inserted by the owner without the guard is a test of the guard's `WHEN` clause only, not of production |
| BSET-G-08 | `ABORTED_NO_JOB` decision cannot race admission: the intent decision is immutable once committed, so exactly one of admission and abort wins and the guard follows whichever committed |
| BSET-G-09 | catalog pins: function security, `search_path`, no `PUBLIC` `EXECUTE`, trigger enabled with its `WHEN`, policy text, index predicate; privilege drift blocks the rollout |
| BSET-G-10 | upgrade, downgrade refuses with a `SETTLE` row, downgrade with none restores the parent exactly, upgrade again; one head throughout |

## 9. Open points for TV1 before this can be a revision

1. Confirm the two-policy shape (an added permissive policy) over editing the existing one.
2. Confirm `SECURITY INVOKER` plus the narrow grants of section 3 (the form TV1 asked for), accepting that the Manager gains read of `disputes.status/decision` and the contribution correction columns.
3. Confirm the explicit omission of the Q3 PAY clause until TV3 confirms, and whether an evidence-quarantine clause is wanted (section 2.2 (c)).
4. Confirm the discovery index is acceptable at MVP scale or ask for a different shape.
5. Assign the revision number and parent at G3, after D-LIST `0024`, B04B-P and B-ADMIT are ordered. This candidate must be re-read against B-ADMIT's final `escrow_intents` writer and its decision columns before any file is created.
