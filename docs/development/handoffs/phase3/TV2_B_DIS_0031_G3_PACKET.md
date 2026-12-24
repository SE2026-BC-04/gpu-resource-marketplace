# B-DIS 0031 evidence versions: scoped G3 packet, revision 3 (implemented on #337, not landed)

Delivery ID: B-DIS (B02A/B02B/B03A). Owner: TV2. Reader process and provider: TV3 (DEC-P3-CCOMPARE-READER-01).
Decisions implemented: DEC-P3-FINAL-DEPENDENCIES-01 section 1 (Q1 to Q4) and DEC-P3-BDIS-0031-DESIGN-01 (issue #189 comment
7867026526: D1 drop both columns on downgrade, D2 option (b), D3 controlled restore runbook, no epoch column).

Status: **implemented on #337, not landed, not activated.** The code is `backend/migrations/versions/0031_dispute_evidence_version.py`; where
this text and the revision differ, the revision is right. Revision 3 adds the reader login rule TV1 accepted on 2026-12-24 (#338 comment
8031686563, on the proposal 8030502745): the validation changed, the columns, functions, triggers and grants did not. Test results are those of the
CI run on the exact head, named in the landing packet, and are not stated here. Parent revision: `0030_c_faucet_store`.

## 1. Inventory (exact count, replacing the mismatch of revision 1)

| Kind | Objects added by 0031 |
| --- | --- |
| Columns | `simulation_references.evidence_version`, `signed_results.evidence_version` (2) |
| Functions | `fn_simulation_references_evidence_guard`, `fn_signed_results_evidence_guard` (2) |
| Triggers | `trg_simulation_references_evidence_guard`, `trg_signed_results_evidence_guard` (2), one per table, each `BEFORE INSERT OR UPDATE OR DELETE ... FOR EACH ROW` |
| Roles | `gpm_evidence_reader` NOLOGIN group (1), created by the role bootstrap, not by 0031; no login is created |
| New grants to `gpm_manager_rw` | `SELECT (job_id, evidence_version)` on `simulation_references` (1); its table-level `SELECT` on `signed_results` (0007) already covers the new column |
| New grants to `gpm_evidence_reader` | column `SELECT` on three tables, section 4 (3); `CONNECT` on the database and `USAGE` on schema `public` |

Not added: any login, membership, `SECURITY DEFINER` function, runtime `UPDATE` or `DELETE`, table-level privilege, privilege on
`seed_value` or on any receipt or envelope bytes, or any change to an existing guard.

## 2. Design

Each protected row carries its own opaque identity: `simulation_references.evidence_version` and
`signed_results.evidence_version`, both `uuid NOT NULL DEFAULT gen_random_uuid()`. Both are overwritten on every `INSERT`, never
taken from the caller. The pair (reference version, receipt version) is the evidence version of one subject. A receipt
`INSERT` or `DELETE` writes nothing to the reference table (D2). `UPDATE` of `signed_results` is refused for every login,
including the owner. `UPDATE` of `simulation_references` is possible only for the owner and only as a re-versioning (no other
column may change); no runtime login holds that privilege. A per-Job advisory fence orders every writer against the
resolver's locked recheck. The resolver reads the pair for the Dispute's subject once before the provider call, and reads it
again under its locks and the shared fence; any difference defers with the existing 15-minute retry.

## 3. SQL (exact text proposed)

Every object is schema-qualified. Functions: `LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog`, owned by the
table owner, `REVOKE ALL ON FUNCTION ... FROM PUBLIC`, body text pinned by SHA-256 in `rollout_readiness` like the 0028
guards. Fence key: `pg_catalog.hashtextextended('gpm:dispute-evidence:' || <job id>::text, 0)`.

### 3.1 Columns

```sql
ALTER TABLE public.simulation_references ADD COLUMN evidence_version uuid NOT NULL DEFAULT pg_catalog.gen_random_uuid();
ALTER TABLE public.signed_results        ADD COLUMN evidence_version uuid NOT NULL DEFAULT pg_catalog.gen_random_uuid();
```

A volatile default rewrites each table once, giving every existing row its own value. Both tables, `disputes` and
`job_reputation_contributions` are locked `ACCESS EXCLUSIVE` first with `lock_timeout = 10s`, as 0028 does.

### 3.2 Reference guard

```sql
CREATE FUNCTION public.fn_simulation_references_evidence_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $evref$
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('gpm:dispute-evidence:' || NEW.job_id::text, 0));
        NEW.evidence_version := pg_catalog.gen_random_uuid();
        RETURN NEW;
    END IF;
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('gpm:dispute-evidence:' || OLD.job_id::text, 0));
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    IF (NEW.job_id, NEW.seed_value, NEW.algorithm_version, NEW.expected_outcome, NEW.expected_failure_reason,
        NEW.expected_digest) IS DISTINCT FROM
       (OLD.job_id, OLD.seed_value, OLD.algorithm_version, OLD.expected_outcome, OLD.expected_failure_reason,
        OLD.expected_digest) THEN
        RAISE EXCEPTION 'simulation_reference_immutable'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_simulation_references_evidence_guard';
    END IF;
    NEW.evidence_version := pg_catalog.gen_random_uuid();  -- the only lawful UPDATE is a re-versioning; D3 restore uses it
    RETURN NEW;
END;
$evref$;

CREATE TRIGGER trg_simulation_references_evidence_guard
    BEFORE INSERT OR UPDATE OR DELETE ON public.simulation_references
    FOR EACH ROW EXECUTE FUNCTION public.fn_simulation_references_evidence_guard();
```

### 3.3 Receipt guard

```sql
CREATE FUNCTION public.fn_signed_results_evidence_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $evres$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'signed_result_immutable'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_signed_results_evidence_guard';
    END IF;
    IF TG_OP = 'DELETE' THEN
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('gpm:dispute-evidence:' || OLD.job_id::text, 0));
        RETURN OLD;
    END IF;
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('gpm:dispute-evidence:' || NEW.job_id::text, 0));
    NEW.evidence_version := pg_catalog.gen_random_uuid();
    RETURN NEW;
END;
$evres$;

CREATE TRIGGER trg_signed_results_evidence_guard
    BEFORE INSERT OR UPDATE OR DELETE ON public.signed_results
    FOR EACH ROW EXECUTE FUNCTION public.fn_signed_results_evidence_guard();
```

The receipt trigger writes no other table, so it needs no privilege beyond the caller's own `INSERT` or `DELETE`, which it already
holds or lacks. `TRUNCATE` is not covered by a row trigger; no runtime login holds it (existing matrix), and the readiness
probe keeps asserting that.

### 3.4 Reader group, Manager grants

```sql
-- the group itself is created by python -m gpu_marketplace.common.db_roles (NOLOGIN INHERIT, no other attribute)
GRANT CONNECT ON DATABASE <this database> TO gpm_evidence_reader;
GRANT USAGE ON SCHEMA public TO gpm_evidence_reader;
GRANT SELECT (job_id, algorithm_version, expected_outcome, expected_failure_reason, expected_digest, evidence_version)
    ON public.simulation_references TO gpm_evidence_reader;
GRANT SELECT (result_id, job_id, outcome, failure_reason, result_digest, evidence_version)
    ON public.signed_results TO gpm_evidence_reader;
GRANT SELECT (id, job_id, signed_result_id, status) ON public.disputes TO gpm_evidence_reader;

GRANT SELECT (job_id, evidence_version) ON public.simulation_references TO gpm_manager_rw;   -- new
```

Never `seed_value`, `payload_jcs_raw`, `original_envelope_raw` or `signature_raw` for the reader; the Manager's existing reads
of `signed_results` (0007, all columns of that date) are unchanged and are not widened. The group has no member when
the revision ends. **0031 creates no login**; section 3.6 is the rule for the one that may be provisioned later.

### 3.5 Downgrade (race-safe, D1)

Under `SET LOCAL lock_timeout = '10s'` and `LOCK TABLE public.disputes, public.simulation_references, public.signed_results
IN ACCESS EXCLUSIVE MODE` (this blocks concurrent `INSERT` or `UPDATE` of a Dispute, so a Dispute cannot be created or reopened
between the check and the commit):

1. Refuse with `RuntimeError` if any `disputes` row has `status = 'OPEN'`.
2. Refuse if `gpm_evidence_reader` has any member (the reserved login included), is a member of any role, or holds any privilege
   other than exactly the approved grants, or if any other object depends on either column.
3. Drop the two triggers, then the two functions; revoke the Manager grant and the reader grants; `ALTER TABLE ... DROP COLUMN
   evidence_version` on both tables. The group stays: the bootstrap owns it, not this revision.

Every business row, correction, receipt, reference, marker and every pre-existing grant stays. Upgrade, downgrade and re-upgrade
is a test (section 10). Dropping the columns discards the identities only; a later upgrade issues new ones.

### 3.6 The reader login (TV1, 8031686563)

The group is **empty, or has exactly one member, `gpm_evidence_app`**. Every other state is drift and makes the rollout inspection fail closed.

| Checked on `gpm_evidence_app` | Required |
| --- | --- |
| attributes | `LOGIN INHERIT`, and none of `SUPERUSER`, `CREATEDB`, `CREATEROLE`, `REPLICATION`, `BYPASSRLS` |
| memberships | only `gpm_evidence_reader`, `INHERIT TRUE`, `SET TRUE`, no `ADMIN`; it has no member itself |
| privileges | effectively exactly the grants of the group; no ACL entry of its own; owns nothing |

Not judged, because they add no privilege: the password, its expiry, the connection limit and role-level settings.

| When | Rule |
| --- | --- |
| upgrade to 0031 | any member refuses, the compliant login included |
| after 0031 | empty or the compliant login |
| downgrade | any member refuses: drop the login first |

Operator order: upgrade to 0031, then in **one** transaction `CREATE ROLE gpm_evidence_app LOGIN INHERIT ...` and `GRANT gpm_evidence_reader TO
gpm_evidence_app WITH INHERIT TRUE, SET TRUE` (two transactions show a short drift, during which the resolver defers), set the password out of band, then start the
reader. Removal is the reverse. Roles belong to the cluster: while the login exists, 0031 cannot be installed in or removed from any
other database of that cluster. No migration, bootstrap or application creates the login or its password.

## 4. Effective ACL, before and after (existing vs new)

| Role | `simulation_references` | `signed_results` | `disputes` |
| --- | --- | --- | --- |
| `gpm_api_rw` | existing: `INSERT` of 6 columns, never `evidence_version`. New: none | existing: `SELECT` of `job_id`, `result_id`, `payload_jcs_raw`, `signature_raw`, `accepted_at`. New: none | existing: unchanged. New: none |
| `gpm_manager_rw` | existing: none. **New: `SELECT (job_id, evidence_version)`** | existing: `SELECT` and `INSERT` (0007). The new column is covered; no new grant, no `UPDATE`, no `DELETE` | existing: `SELECT` and `UPDATE` of the lifecycle columns (0028). New: none |
| `gpm_evidence_reader` | **New: column `SELECT` as in 3.4** | **New: column `SELECT` as in 3.4** | **New: `SELECT (id, job_id, signed_result_id, status)`** |
| owner | unchanged; `UPDATE` limited by the trigger to re-versioning | unchanged; `UPDATE` refused by the trigger | unchanged |

Membership: only `gpm_evidence_app` may be a member of `gpm_evidence_reader` (section 3.6); `gpm_manager_rw` and `gpm_api_rw` are not
members of it and it is a member of nothing. The preflight and the postflight read `pg_auth_members` recursively and refuse any
drift, any `PUBLIC` privilege, any grant option and any inherited path.

## 5. Canonical version contract (to agree with TV3)

Proposal: `EvidenceVersion` carries the pair `(reference: UUID, receipt: UUID)`, with the properties of the landed type
(equality and hash only, no accessor, `repr` shows nothing, pickle through the constructor). TV3 owns the type and adapter
(#327), so this is a proposal, not a change I make. The reader obtains the subject (`job_id`, `signed_result_id`), the compared
fields and both versions in ONE statement joining the two tables on `job_id` (one snapshot). The Manager re-reads only the
matching pair in the resolution transaction:

```sql
SELECT r.evidence_version AS reference_version, s.evidence_version AS receipt_version
  FROM public.simulation_references r
  JOIN public.signed_results s ON s.job_id = r.job_id
 WHERE r.job_id = :job AND s.result_id = :signed_result_id;
```

No row, a different `result_id`, or a different version on either side defers (no correction, no `RESOLVED`).

## 6. Lock order, fence and trigger timing

Resolver order (already in `dispute_resolution.py`): Worker shared, Listing, Job, Dispute, then **the per-Job evidence fence,
shared**. Every writer takes the fence **exclusive** in a `BEFORE ROW` trigger, after the locks its own path already holds:

| Writer | Locks held before the fence | Where the fence is taken |
| --- | --- | --- |
| Admission (`fn_admit_intent`) and `job_submit`: reference `INSERT` | intent or none, Listing, the new Job row | reference trigger; a Job being created has no Dispute, so no resolver can hold its fence |
| Manager finalization: receipt `INSERT` | Worker, Listing, Job | receipt trigger |
| Guarded Job purge: cascading `DELETE` of both rows | Listing, Job | both triggers; purge refused while a Dispute is `OPEN` (to be proved, test 9) |
| Owner repair or restore: reference re-versioning or `DELETE` | none by itself | reference trigger; the runbook locks the Job row first |

No inversion: every runtime party takes the Job row lock before the fence, the resolver holds the Job lock before it asks for
the shared fence, and no path takes a Job or Listing lock while holding the fence. The fence of one Job is independent of every
other. The one path that can invert is a direct owner statement holding a child row lock while waiting for a Job lock held by a
purge cascading into that row: PostgreSQL's deadlock detector aborts one side, the runbook prevents it, and `lock_timeout` bounds
it. Trigger timing: `BEFORE ROW` takes the fence before the change is applied, so a waiting resolver's next statement (READ
COMMITTED, fresh snapshot per statement) sees what the writer committed; deferred or `AFTER` triggers are not used for the
fence because they would let a change become visible to a lock-free reader first. Writers cannot change evidence while the
resolver holds the shared fence, and the packet does not claim otherwise: a writer waits until the resolver ends its transaction.

## 7. Receipt immutability and the lawful lifecycle (Q3)

A search of `backend/src` for `UPDATE signed_results` and `DELETE FROM signed_results` finds none; the only writer is
`repositories/finalization.py` (`INSERT INTO signed_results`). No runtime login holds `UPDATE` or `DELETE` on it (0007, 0017,
0018, 0028). The refusal conflicts with no lawful lifecycle I found. Replacement is `DELETE` plus `INSERT`: both fire the fence
and the new row has a new, generated version, so a verdict compared against the old pair cannot match. Same identifiers
re-inserted are still a different row version (the version is not derived from the identifiers).

## 8. Readiness, fingerprints, drift

`rollout_readiness` gains a pinned `EVIDENCE_GUARDS` list: the two functions (exact name, owner, `prosecdef` false, `proconfig`
= `search_path=pg_catalog`, SHA-256 of `prosrc`), the two triggers (exact definition, enabled state `O`, row-level, `BEFORE`,
event list), the group and its login (section 3.6), the Manager and reader privileges of
section 1, and the absence of any other privilege on the three tables for any runtime role. 0031 `verify()` runs the 0030
state check, then the 0031 state check, and reads both back before commit, like 0028. The exact new id is added to the approved
heads of the revisions that pin descendants by name; no descendant is accepted automatically. A drifted trigger, body hash, grant
or membership makes readiness fail closed and the resolver defers.

### 8.1 Readiness contract of the resolver (TV1 review 8025901199, item 1, and decision 8031686563)

- `PostgresDisputeResolution` takes a required `readiness` operation of the shape of `PostgresPhase2ReadinessOperation`
  (returns when ready, raises `RolloutNotReady` otherwise). There is no default and no skip.
- The operation is the whole rollout inspection, not an evidence-only subset: deployed revision, guard triggers and
  function bodies, `evidence_version` shape, the runtime privilege matrix and the reader group with its login. Unrelated drift
  therefore defers adjudication too.
- It runs before the verdict is requested and again before the write unit of work. Not ready ends the call as
  `DEFERRED_NOT_READY`: no correction, no `RESOLVED`, no retry time, no attempt counted.
- It does not close the window between the second check and the COMMIT. Restore and grant changes still need
  adjudication fenced off (section 9).
- An unreadable database counts as not ready: the operation raises `RolloutNotReady` for a database error too.
- Only the Manager runs it. The reader login cannot: the inspection needs the Manager's own reads. The reader is protected by
  its exact privileges and by the Manager's gate on both sides of the verdict.
- TV5's Manager composes an operation that admits its own database work and decides when to call again for a deferred
  Dispute (it stays due).

## 9. Restore runbook (D3, no epoch column)

Allowed only while adjudication is fenced off. (1) Make readiness fail closed so the resolver and reader do not run. (2) Stop
and drain the resolver and the reader and discard every outstanding verdict. (3) Restore under a controlled identity. (4) Lock
each affected Job row, then for every restored or affected Job, or for all references when the scope cannot be bounded, run
`UPDATE public.simulation_references SET evidence_version = evidence_version WHERE job_id = :job;` (the trigger generates the
new value). (5) Verify effective ACLs, guards, trigger inventory, fingerprints and version readiness. (6) Restart only through the
authorized operational procedure. The receipt is never updated: a restored old receipt keeps its old version, and because the
reference version is new, no pair captured before the restore can match after it. If that guarantee cannot be shown by test 11,
I will return with a bounded epoch proposal rather than weaken the invariant. A malicious superuser or a privileged trigger
bypass is outside the claim (Q1).

## 10. Native tests mapped to invariants (written; the result is the CI run on the exact head)

1. Every `INSERT` of either table overwrites a caller-supplied version; a plain read changes nothing.
2. `UPDATE signed_results` refused for the owner and every runtime login; a reference `UPDATE` of any column but re-versioning
   refused; a re-versioning changes only the version.
3. R291-03, both orders by barrier, never sleeps, real writers: (a) a writer commits before the resolver's locked recheck, so
   the stale verdict is refused and deferred; (b) the resolver takes the shared fence first, so the writer waits and commits only
   after the resolver ends; no claim that a writer commits under the shared fence. Writers: receipt `INSERT` through the real
   finalization, reference `INSERT` through the real admission, owner re-versioning and `DELETE`, and the purge cascade.
4. `DELETE` then re-`INSERT` with the same identifiers invalidates the old verdict (different version pair).
5. Effective-privilege matrix of section 4 for the real logins, including that the Manager reads neither `seed_value` nor any
   receipt bytes through the new grants, and that no runtime login reaches the reader group.
6. The group has no `LOGIN` and no `PUBLIC` path; it is ready when empty and with the exact login, and not ready for every other
   member, attribute, membership option, privilege or ownership; no migration or bootstrap creates the login
   (`test_dispute_evidence_reader_login_postgres.py`).
7. Downgrade refuses with an `OPEN` Dispute, and a concurrent Dispute creation cannot slip past the check (barrier); it refuses a
   member or an extra privilege on the group; with none of these it removes exactly the section 1 objects and keeps every
   inherited grant and every row; upgrade, downgrade and re-upgrade succeeds.
8. Readiness fails closed on a changed body, a missing or disabled trigger, an extra grant and a drifted membership.
9. Job purge cascade with the fence, and the purge refusal while a Dispute is `OPEN`.
10. `search_path` and qualification: every function pins `pg_catalog`; a hostile object in `public` or the session path changes
    nothing.
11. Restore: after the runbook of section 9, a restored old receipt and reference pair cannot reuse a verdict captured before.
12. An incompatible or in-flight consumer fails closed: with a drifted fingerprint, a drifted login or a database error the resolver
    defers and applies nothing; after the repair the same Dispute resolves.
13. The verdict is reachable with the login provisioned: the resolver passes the real inspection, and the evidence is read by a native
    `gpm_evidence_app` session. The comparison in that test is TV2's stand-in; the real reader process is TV3's test.

## 11. Rollback and landing

Rollback before apply: delete this document. After apply: the downgrade of section 3.5. Landing order: after 0030 and before any
resolver change that reads the pair; the resolver recheck, TV3's reader and the native R291-03 tests land after G3 disposition and
a native run on a disposable database. Not approved by this document: any grant, login, production activation, adjudication
activation, G4, merge or delivery acceptance.
