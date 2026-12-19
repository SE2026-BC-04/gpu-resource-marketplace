# B-DIS 0031 evidence version: scoped G3 packet (PROPOSED, inert)

Delivery ID: B-DIS (B02A/B02B/B03A). Owner: TV2. Reader process and provider: TV3 (DEC-P3-CCOMPARE-READER-01).
Decisions this packet implements: DEC-P3-FINAL-DEPENDENCIES-01 section 1 (Q1 to Q4), issue #189 comments 7864150831, 7866247415, 7866577102.

Status: **a proposal for independent G3 review.** No migration file, no role, no grant and no login is created or applied by
this document. Nothing here was run: the SQL below is not executed against any database and every test named in section 9 is
NOT_RUN until it is written and CI has run it. Parent revision: `0030_c_faucet_store` (the single head on main `6f16290d`).
Proposed revision id: `0031_dispute_evidence_version`.

## 1. What the packet adds, and what it does not

Adds: one identity column, five trigger functions with their triggers, one NOLOGIN group, column grants, readiness pins.
Does not add: any login, any membership, any grant to a runtime login other than the two column grants in section 4, any
table privilege, any `SECURITY DEFINER` function, any change to an existing guard body, any data backfill beyond the new
column's default.

## 2. Design in one paragraph

`simulation_references` gets `evidence_version uuid NOT NULL DEFAULT gen_random_uuid()`. The version is the identity of the
protected evidence of one Job. It changes whenever the reference row is inserted again or the receipt row of the Job
(`signed_results`) is inserted, deleted or replaced, and it is never changed by a runtime login. `signed_results` becomes
immutable against `UPDATE`. A per-Job advisory fence orders every writer of this evidence against the resolver's locked
recheck. The resolver compares the version it read before calling the provider with the version it reads again under its
locks. A different version, a missing row or a different rule revision defers with the existing 15-minute retry.

## 3. SQL (exact text proposed)

All functions: `LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog`, owned by the table owner, `REVOKE ALL ON
FUNCTION ... FROM PUBLIC`, bodies pinned by SHA-256 in `rollout_readiness` as the 0028 guards are. The fence key is
`pg_catalog.hashtextextended('gpm:dispute-evidence:' || <job id>::text, 0)`.

### 3.1 Column

```sql
ALTER TABLE public.simulation_references
    ADD COLUMN evidence_version uuid NOT NULL DEFAULT gen_random_uuid();
```

On PostgreSQL 16 a volatile default rewrites the table, so each existing row receives its own value. The revision takes
`ACCESS EXCLUSIVE` on the table first (as 0028 does) with `lock_timeout = 10s`.

### 3.2 Writer fence and rotation (reference table)

```sql
CREATE FUNCTION public.fn_simulation_references_evidence_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $evref$
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('gpm:dispute-evidence:' || NEW.job_id::text, 0));
        RETURN NEW;
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('gpm:dispute-evidence:' || OLD.job_id::text, 0));
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    -- UPDATE: only the owner can reach it (no runtime login holds UPDATE). Only a rotation is allowed: every other column
    -- must be unchanged, and the new version is generated here, never supplied.
    IF (NEW.job_id, NEW.seed_value, NEW.algorithm_version, NEW.expected_outcome, NEW.expected_failure_reason,
        NEW.expected_digest) IS DISTINCT FROM
       (OLD.job_id, OLD.seed_value, OLD.algorithm_version, OLD.expected_outcome, OLD.expected_failure_reason,
        OLD.expected_digest) THEN
        RAISE EXCEPTION 'simulation_reference_immutable'
            USING ERRCODE = 'integrity_constraint_violation',
                  CONSTRAINT = 'trg_simulation_references_evidence_guard';
    END IF;
    NEW.evidence_version := gen_random_uuid();
    RETURN NEW;
END;
$evref$;

CREATE TRIGGER trg_simulation_references_evidence_guard
    BEFORE INSERT OR UPDATE OR DELETE ON public.simulation_references
    FOR EACH ROW EXECUTE FUNCTION public.fn_simulation_references_evidence_guard();
```

An `INSERT` that supplies its own `evidence_version` is not trusted: the insert branch is extended in the final text to
overwrite `NEW.evidence_version := gen_random_uuid()` as well (the API login holds no `INSERT` on this column today, but the
guard does not rely on that). This line is part of the proposal; it is omitted above only to keep the first branch readable.

### 3.3 Receipt immutability and replacement (receipt table)

```sql
CREATE FUNCTION public.fn_signed_results_evidence_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $evres$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'signed_result_immutable'
            USING ERRCODE = 'integrity_constraint_violation',
                  CONSTRAINT = 'trg_signed_results_evidence_update_guard';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('gpm:dispute-evidence:' || COALESCE(NEW.job_id, OLD.job_id)::text, 0));
    -- A receipt inserted or removed after a reference exists changes the evidence of the Job: rotate its version.
    UPDATE public.simulation_references SET evidence_version = evidence_version
     WHERE job_id = COALESCE(NEW.job_id, OLD.job_id);
    RETURN COALESCE(NEW, OLD);
END;
$evres$;

CREATE TRIGGER trg_signed_results_evidence_update_guard
    BEFORE UPDATE ON public.signed_results FOR EACH ROW EXECUTE FUNCTION public.fn_signed_results_evidence_guard();
CREATE TRIGGER trg_signed_results_evidence_change
    BEFORE INSERT OR DELETE ON public.signed_results FOR EACH ROW EXECUTE FUNCTION public.fn_signed_results_evidence_guard();
```

The rotation runs the reference trigger of 3.2 (its `UPDATE` branch writes a fresh version). It needs `UPDATE` on
`simulation_references`, which no runtime login holds, so under a runtime login this statement would fail. Open point D2
below states the consequence and the proposed way to avoid giving a runtime login that privilege.

### 3.4 Reader group (NOLOGIN, column SELECT only)

```sql
CREATE ROLE gpm_evidence_reader NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT SELECT (job_id, algorithm_version, expected_outcome, expected_failure_reason, expected_digest, evidence_version)
    ON public.simulation_references TO gpm_evidence_reader;
GRANT SELECT (result_id, job_id, outcome, failure_reason, result_digest) ON public.signed_results TO gpm_evidence_reader;
GRANT SELECT (id, job_id, signed_result_id, status) ON public.disputes TO gpm_evidence_reader;
```

Never `seed_value`, never `payload_jcs_raw`, `original_envelope_raw` or `signature_raw`, no write privilege, no sequence, no
function. The role has no member after the revision; provisioning a login for TV3's isolated reader process and granting it
membership is a deployment step that needs its own approval (DEC-P3-CCOMPARE-READER-01), and **the revision itself creates
no login**.

### 3.5 Manager read (option A)

```sql
GRANT SELECT (job_id, evidence_version) ON public.simulation_references TO gpm_manager_rw;
```

### 3.6 Downgrade

Refuses with `RuntimeError` while any row of `disputes` has `status = 'OPEN'`. Otherwise, under `ACCESS EXCLUSIVE` on the two
tables: drop the three triggers and two functions, revoke the grant of 3.5, revoke every grant of 3.4, drop the group
(refusing if it has members), then drop `evidence_version`. Inherited grants of 0028 and every stored Dispute, correction,
aggregate, marker, reference and receipt row stay. Open point D1: dropping the column discards the identity; the alternative
is to keep it inert, which makes a later re-upgrade handle an existing column.

## 4. Effective ACL, before and after

| Role | `simulation_references` | `signed_results` | `disputes` |
| --- | --- | --- | --- |
| `gpm_api_rw` | before and after: `INSERT` of 6 columns (not `evidence_version`); no `SELECT`, `UPDATE`, `DELETE` | unchanged (`SELECT` of 5 columns incl. `result_id`) | unchanged |
| `gpm_manager_rw` | before: none. after: `SELECT (job_id, evidence_version)` | unchanged (`SELECT` all, `INSERT`; no `UPDATE`, `DELETE`) | unchanged |
| `gpm_evidence_reader` | after only: column `SELECT` as in 3.4 | after only: column `SELECT` as in 3.4 | after only: `SELECT (id, job_id, signed_result_id, status)` |
| owner | unchanged; its `UPDATE` is now limited by the trigger to rotation | unchanged; `UPDATE` refused by the trigger | unchanged |

Membership before and after: no runtime login is a member of `gpm_evidence_reader`; `gpm_manager_rw` and `gpm_api_rw` are not
members of it and it is not a member of anything. The preflight and postflight read `pg_auth_members` recursively and refuse
any drift, `PUBLIC` privilege, grant option or inherited path.

## 5. Lock order, fence and trigger timing

Canonical order for the resolver (already in `dispute_resolution.py`): Worker shared, Listing, Job, Dispute. This packet adds
**one lock after them: the per-Job evidence fence, shared for the resolver, exclusive for every writer.**

Writers and where they take the fence (all in a BEFORE ROW trigger, so after the statement's own row locks of the parent
path and before the row becomes visible):

| Writer | Locks it holds before the fence | Fence |
| --- | --- | --- |
| Admission (`fn_admit_intent`) and `job_submit`: INSERT reference | intent or none, Listing, the new Job row | exclusive; no Dispute can exist for a Job being created, so no resolver can hold the fence |
| Manager finalization: INSERT receipt | Worker, Listing, Job | exclusive, then rotates the reference version |
| Guarded Job purge: cascading DELETE of reference and receipt | Listing, Job | exclusive; purge is refused while the Dispute is `OPEN` (existing guard, to be confirmed by test) |
| Owner repair or restore: UPDATE or DELETE | none by itself | exclusive; **the runbook must lock the Job row first** |

Why no inversion: every runtime party takes the Job row lock before the fence, and the resolver holds the Job lock before it
asks for the shared fence, so two parties on one Job are already serialized by the Job lock before the fence is contended. The
fence is the last lock in every chain, and no code path takes a Job or Listing lock while holding it. A fence on one Job is
independent of the fence of another Job. The one path that can invert is a direct owner statement on a reference or receipt row
that holds the child row lock and then waits for a Job lock held by a purge that cascades into that same row: PostgreSQL
detects it as a deadlock and aborts one side; the runbook (lock the Job first) prevents it, and the lock timeout bounds it.

Trigger timing: `BEFORE ROW` acquires the fence before the row change is applied, so a resolver that waits on the fence reads
committed state with its next statement (READ COMMITTED takes a new snapshot per statement) and sees the writer's result.
`AFTER` or deferred triggers are not used for the fence, because they would let the row change become visible to a lock-free
reader before the fence is held. The resolver releases nothing early: the fence is transactional and ends with the Job lock.

Resolver recheck (not a migration, a repository change after approval): under the Dispute lock it takes the shared fence, reads
`evidence_version` of the Job through its option A grant, builds `EvidenceVersion` and compares it with the verdict's. A
different value, no row, or `rule_revision != COMPARISON_RULE_REVISION` (already in `bb249b59`) defers with
`_SCHEDULE_RETRY`. No provider call happens under any resolver lock.

## 6. Receipt immutability and the lawful lifecycle (Q3 conflict check)

Search of `backend/src` for `UPDATE signed_results` and `DELETE FROM signed_results` finds none; the only writer is
`repositories/finalization.py` (`INSERT INTO signed_results`). No runtime login holds `UPDATE` or `DELETE` on it (0007, 0017,
0018, 0028 grant `SELECT` and the Manager `INSERT` only). The refusal therefore conflicts with no lawful lifecycle I found.
Replacement is `DELETE` plus `INSERT`; both fire the fence and rotate the version, so a stale verdict cannot survive them.
Not proved yet: the cascade from a Job purge, and a restore that replays old rows with their old versions (see D3).

## 7. Readiness, fingerprints and drift

`rollout_readiness` gains a pinned list `EVIDENCE_GUARDS` (two functions, three triggers, their SHA-256 bodies), a group
check (exact name, NOLOGIN, no member, exact column grants), the Manager grant and the absence of any other privilege on the
three tables. 0031 `verify()` runs the 0030 state check, then the 0031 state check, then reads both back before commit, like
0028. `APPROVED_HEADS` in 0028 already lists later ids by exact name; the new id is added by the same rule. A drifted trigger,
body hash, grant or membership makes readiness fail closed and the resolver defers.

## 8. Owner repair and restore fencing (Q1)

Accepted by TV1 as ordinary owner repair under enforced triggers plus an operational restore procedure. Proposed procedure
(runbook text, not code): lock the Job row, then `UPDATE simulation_references SET evidence_version = evidence_version` for
every Job touched by a restore (the trigger rotates it), and keep resolution deferred until readiness passes again. A
malicious superuser or a privileged trigger bypass is outside the claim, as TV1 stated.

## 9. Native tests mapped to invariants (all NOT_RUN until written and run by CI)

1. Version rotates on reference insert, receipt insert, receipt delete and replacement; unchanged by a plain read.
2. `UPDATE signed_results` refused for the owner and for every runtime login; `UPDATE` of any reference column other than a
   rotation refused.
3. Two sessions: resolver holds the shared fence, a receipt writer waits; writer commits, resolver recheck sees a different
   version and defers; no correction, no `RESOLVED` (R291-03, with the real column, not a fake source).
4. Both start orders of the four writers against the resolver by barrier, never sleeps; no deadlock; every outcome is a
   defer or a committed correction, never a stale verdict.
5. Effective-privilege matrix of section 4 for the real logins (`gpm_api_app`, `gpm_manager_app`), including that the Manager
   cannot read `seed_value` and neither runtime login can read through the reader group.
6. The reader group has no member, no `LOGIN`, no `PUBLIC` path; no migration creates a login.
7. Downgrade refuses with an `OPEN` Dispute; with none it removes exactly what the upgrade added and keeps inherited grants
   and data; upgrade again from the downgraded state succeeds.
8. Readiness fails closed on a changed body, a missing trigger, an extra grant and a drifted membership.
9. Job purge cascade with the fence, and the purge refusal while a Dispute is `OPEN`.
10. `search_path` and schema qualification: every function pins `pg_catalog`; a hostile object in `public` or the session
    path changes nothing.

## 10. Open points for TV1

- **D1** Downgrade: drop `evidence_version` (proposed) or keep it inert.
- **D2** The receipt trigger of 3.3 rotates the reference version with an `UPDATE`, which no runtime login may do. Options:
  (a) the rotation lives in a `SECURITY DEFINER` function owned by a dedicated NOLOGIN owner with `UPDATE (evidence_version)`
  only, which is a new capability and needs its own G3; (b) the version is derived from the receipt instead (a second column
  `signed_results.evidence_version` set at `INSERT`, and the Manager reads the pair), which needs `SELECT` of that column too
  and no privileged function. I recommend (b); the packet text above shows (a) only to expose the problem, and I will not
  implement either before you choose.
- **D3** Restore: confirm the runbook of section 8 is enough, or require a version-epoch column rotated by a restore marker.

## 11. Rollback and landing

Rollback before apply: delete this document. After apply: the downgrade of section 3.6. Landing order: after 0030, before any
resolver change that reads the version; the resolver recheck, TV3's reader and the native R291-03 tests land after this
revision is approved and applied to a disposable database. Not approved: any grant, login, production activation, adjudication
activation or G4.
