"""Gate B step 4: offline recovery of a held settlement slot, as two ``SECURITY DEFINER`` functions.

Authorization: TV1 ``DEC-P2B-GATEB-STEP4-10`` (issue #159 comment 7441587406), test-first on disposable PostgreSQL,
approved scope only (GB4-D01 to GB4-D05). Proposal: #159 comment 7440134875. Applying this file to any other
database is not authorized by that decision, and the functions stay disabled until an owner installs bounds.

What it adds, and nothing else: ``settlement_approve`` and ``settlement_apply`` owned by the ``NOLOGIN`` role
``gpm_recovery_owner`` (no members), their ``EXECUTE`` for the groups ``gpm_recovery_approver`` and
``gpm_recovery_executor``, the owner's column grants, ``fn_settlement_recovery_bounds()`` (returns no row: disabled)
and one branch of the slot guard for the owner. No table, no ledger, no service. The roles are created by the role
bootstrap as ``NOLOGIN`` groups; personal logins, their appointment and every bound value are not part of this file.

A call is refused, with nothing written, unless: the session is ``READ COMMITTED``; the actor is ``session_user``
(never ``current_user``), a role that may still log in, not a superuser, database owner or holder of a privileged
attribute, in exactly the matching recovery group, with no other membership, no ADMIN OPTION on a recovery group and no
schema, function or relation of its own; the bounds are valid; the slot is held and named exactly (operation and
version). A FINALIZE or REJECT slot is KEEP-only while the offline evidence access (GB4-D05)
is on hold. Approval and application are different persons. An application needs the last log record to be an approval
of the same operation, version, decision and digest by the same role (name and OID) that still logs in, is not the
database owner and is still only an approver, by the same rule as the actor. A replay is answered only for the role (name and OID) that wrote it. A non-``KEEP`` approval and every application need every Manager stopped
(``pg_stat_clear_snapshot()``, no backend of a ``gpm_manager_rw`` member, no prepared transaction); that read is
necessary, not sufficient: the offline cessation evidence is bound by the digest. The graph is judged under the
Listing, Job and attempt locks, and no business row is written.

The slot guard accepts the owner for exactly two shapes: one appended log record with every other column unchanged,
or the lift edge (``IDLE`` / ``LIFTED``, reason cleared, ``version + 1``, identity unchanged) with one appended record.

Preconditions, all fail closed: ``search_path`` resolving to schema ``public``, exact parent revision, one approved
head, approved roles including the three recovery roles, the exact runtime and provisioning privileges, a superuser
migration role (the owner of a ``SECURITY DEFINER`` function must be assigned by one), and none of the new objects.

Downgrade needs ``READ COMMITTED``, takes ``ACCESS EXCLUSIVE`` on ``execution_attempts`` and refuses while any slot
carries a recovery record: recovery history is never erased. Both directions bound every lock wait like ``0010``.

Revision ID: 0014_gate_b_recovery
Revises: 0013_worker_security_hold
Create Date: 2026-12-06
"""

import hashlib
from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common import rollout_readiness
from gpu_marketplace.common.db_roles import RoleNames, role_definition_problems

revision: str = "0014_gate_b_recovery"
down_revision: Union[str, None] = "0013_worker_security_hold"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0013_worker_security_hold"
FENCE = "0010_settlement_fence"
KEYS = "0012_key_provisioning_grants"
READER = "0008_manager_revision_read"
MATRIX = "0007_phase2b_r2_grants"
# A later revision adds its exact id here; no descendant is accepted automatically.
APPROVED_HEADS = (revision, "0015_job_purge", "0016_dispute_schema", "0017_admin_aggregate_grants", "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
NAMES = RoleNames()
OWNER = NAMES.recovery_owner
APPROVER = NAMES.recovery_approver
EXECUTOR = NAMES.recovery_executor
TABLE = "execution_attempts"
FENCE_TABLES = (TABLE, "gpu_listings", "jobs", "allocations", "result_inbox", "signed_results", "job_reputation_contributions")
DEFAULT_LOCK_TIMEOUT = "10s"  # the value of revisions 0006 and 0009
APPROVE = "settlement_approve"
APPLY = "settlement_apply"
BOUNDS = "fn_settlement_recovery_bounds"
SLOT_GUARD = "fn_execution_attempts_guard_update"
# SHA-256 of ``pg_proc.prosrc`` of every other guard function as revision 0013 leaves it. Frozen here: the rollout probe
# pins the head, which a later revision may move.
PREDECESSOR_BODIES = {
    "fn_jobs_guard_update": "37e76fceaa2cbd40571fd73dca1ea55f49b362308a736198df161bbdf3f3cdcd",
    "fn_jobs_guard_delete": "79163853ba732c7cda5e335aa79ce6157a5917989edc67cf8a69ed60d3cee75e",
    "fn_workers_security_hold_guard": "89f9631445bfb2fab9e44459ba7bbc8d01e51f04c092f77f725cf906947daa16",
    "fn_gpu_listings_guard_update": "3bde72b3c0f1e529bcf604d89fb11f53e7c77cf265a0f79610601fff690d7d36",
    "fn_allocations_guard_update": "a0fc55897b120f4f3edb7e19e85b6b1c3c45004132d8d25eb5a3fdff33f2a05d",
    "fn_result_inbox_guard_update": "ac094aea08d624a07ddb0351e5c7f7191d02d0ccbeb70a2fde5323a4af2d5446",
    "fn_settlement_effect_guard": "1021fa399f671abafb95eb5a1ca8ae54a4664b53f32f251f5fa9f2623b637625",
    "fn_settlement_closure_guard": "43e9fe417cc5b35666a587ebb8940302d9bdef7ebc82a59081cb80d66942e467",
    "fn_execution_outbox_repair_guard": "da0649546d2ff6cfde600bb4fd5b754f76051e16e80e3ed805eba972d047078e",
    "fn_worker_public_keys_guard_update": "d5f3894370d7d00977ea18c71d03e05d64f4e1b9e65dfc3b9a4dc5d06bb89dde",
}
# The largest record, in jsonb text bytes, over every value the columns and closed sets allow: 10-digit entry numbers,
# a 19-digit version, the longest enumerated values, an oid (written as a string) and a 63-byte role name in which every
# byte is written as six (````). The tests rebuild both records from these maxima.
APPROVAL_FIXED = 931
APPROVAL_PER_REFERENCE_BYTE = 2  # two references, ASCII by their format, so one byte per character
APPLY_WORST = 916
SEPARATOR = 2  # ", " between two records of the log

# What the owner reads and writes: the minimum the two functions use. The groups get the same reads and no write.
READS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        TABLE,
        (
            "job_id", "attempt_id", "settlement_state", "settlement_version", "settlement_operation_id",
            "settlement_kind", "settlement_inbox_id", "settlement_result_id", "settlement_rejection_code",
            "settlement_unresolved_reason", "settlement_closed_as", "settlement_recovery_log",
        ),
    ),
    ("gpu_listings", ("id",)),
    ("jobs", ("id", "listing_id", "status", "failure_reason", "requested_gpu_count")),
    ("allocations", ("job_id", "state", "gpu_count")),
    ("result_inbox", ("id", "bound_job_id", "bound_attempt_id", "result_id", "state", "rejection_code")),
    ("signed_results", ("job_id", "attempt_id", "result_id")),
    ("job_reputation_contributions", ("job_id",)),
)
WRITES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        TABLE,
        (
            "settlement_state", "settlement_version", "settlement_closed_as", "settlement_unresolved_reason",
            "settlement_recovery_log",
        ),
    ),
    # Only to lock the rows; neither function writes a Listing or a Job.
    ("gpu_listings", ("id",)),
    ("jobs", ("id",)),
)
RECOVERY_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = tuple(
    (role, "SELECT", table, columns) for role in (OWNER, APPROVER, EXECUTOR) for table, columns in READS
) + tuple((OWNER, "UPDATE", table, columns) for table, columns in WRITES)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"Gate B recovery refused: {message}. The revision is rolled back as a whole; nothing was changed")


def _refusal(reason: str) -> str:
    return f"RAISE EXCEPTION 'recovery_{reason}' USING ERRCODE = 'integrity_constraint_violation';"


# --- the slot guard branch of the owner --------------------------------------------------------------------------

OWNER_BRANCH = f"""
    IF current_user = '{OWNER}' THEN
        appended := pg_catalog.jsonb_array_length(NEW.settlement_recovery_log)
                    - pg_catalog.jsonb_array_length(OLD.settlement_recovery_log);
        IF appended <> 1 OR (NEW.settlement_recovery_log - (pg_catalog.jsonb_array_length(NEW.settlement_recovery_log) - 1))
                            IS DISTINCT FROM OLD.settlement_recovery_log THEN
            RAISE EXCEPTION 'settlement_recovery_log_append_only'
                USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
        END IF;
        IF (pg_catalog.to_jsonb(NEW) - 'settlement_recovery_log') IS NOT DISTINCT FROM
           (pg_catalog.to_jsonb(OLD) - 'settlement_recovery_log') THEN
            RETURN NEW;
        END IF;
        IF OLD.settlement_state IN ('OPEN', 'UNRESOLVED', 'CLOSED') AND NEW.settlement_state = 'IDLE'
           AND NEW.settlement_closed_as = 'LIFTED' AND NEW.settlement_unresolved_reason IS NULL
           AND NEW.settlement_version = OLD.settlement_version + 1
           AND (pg_catalog.to_jsonb(NEW) - ARRAY['settlement_recovery_log', 'settlement_state', 'settlement_closed_as',
                                                'settlement_unresolved_reason', 'settlement_version'])
               IS NOT DISTINCT FROM
               (pg_catalog.to_jsonb(OLD) - ARRAY['settlement_recovery_log', 'settlement_state', 'settlement_closed_as',
                                                'settlement_unresolved_reason', 'settlement_version']) THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'settlement_recovery_edge'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
"""


def guard_function(parent, restore: bool) -> str:  # noqa: ANN001 (the 0010 module)
    """The ``0010`` slot guard; without ``restore`` the owner branch comes in front of it."""
    body = parent.SLOT_BODY if restore else OWNER_BRANCH + parent.SLOT_BODY
    declare = "" if restore else "    appended integer;"
    return parent._guard_function(SLOT_GUARD, declare, body).replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


# --- the two functions -------------------------------------------------------------------------------------------

COMMON_DECLARE = """
    actor text;
    actor_oid oid;
    isolation text;
    max_entries integer;
    max_bytes integer;
    ref_max integer;
    bound_rows integer;
    v_listing uuid;
    v_listing_again uuid;
    v_status text;
    v_failure text;
    v_gpus integer;
    s_attempt uuid;
    s_state text;
    s_version bigint;
    s_op uuid;
    s_kind text;
    s_inbox uuid;
    s_result uuid;
    s_code text;
    s_reason text;
    s_closed_as text;
    s_log jsonb;
    prior jsonb;
    last_record jsonb;
    n_alloc integer;
    n_active integer;
    n_released integer;
    n_gpu_match integer;
    n_signed integer;
    n_signed_match integer;
    n_contrib integer;
    n_accepted integer;
    n_accepted_slot integer;
    ri_found boolean;
    ri_state text;
    ri_result uuid;
    ri_job uuid;
    ri_attempt uuid;
    ri_code text;
    graph text;
    rec jsonb;
    changed integer;
    approver_ok boolean;
    need_entries integer;
    reserve_bytes integer;
"""

def _forbidden(role_oid: str) -> str:
    """What a person must not hold, as one predicate for the actor and for the approver an apply relies on.

    Their only memberships are the recovery groups: any other role (a runtime, provisioning or owner role, a predefined
    ``pg_`` role or one made for something else) could reach past the callable matrix. ADMIN OPTION on a recovery group
    is refused too, because the login could give itself the other group. Neither the login nor a group it uses owns a
    schema, a function or a relation (temporary tables apart): an owner holds rights no grant check shows.
    """
    admin = " OR ".join(
        f"pg_catalog.pg_has_role({role_oid}, '{group}', 'MEMBER WITH ADMIN OPTION')" for group in (APPROVER, EXECUTOR)
    )
    other = (
        f"EXISTS (SELECT 1 FROM pg_catalog.pg_roles g WHERE g.oid <> {role_oid} "
        f"AND g.rolname NOT IN ('{APPROVER}', '{EXECUTOR}') AND pg_catalog.pg_has_role({role_oid}, g.oid, 'MEMBER'))"
    )
    holders = f"({role_oid}, '{APPROVER}'::pg_catalog.regrole::oid, '{EXECUTOR}'::pg_catalog.regrole::oid)"
    owns = " OR ".join(
        f"EXISTS (SELECT 1 FROM pg_catalog.{catalog} o WHERE o.{column} IN {holders}{extra})"
        for catalog, column, extra in (
            ("pg_namespace", "nspowner", ""),
            ("pg_proc", "proowner", ""),
            ("pg_class", "relowner", " AND o.relpersistence <> 't'"),
        )
    )
    return f"({admin} OR {other} OR {owns})"


# Steps 1 and 2: isolation, then the actor.
ACTOR_CHECK = f"""
    isolation := pg_catalog.current_setting('transaction_isolation');
    IF isolation <> 'read committed' THEN
        {_refusal("isolation")}
    END IF;
    actor := session_user;
    SELECT r.oid INTO actor_oid
      FROM pg_catalog.pg_roles r, pg_catalog.pg_database d
     WHERE r.rolname = actor AND d.datname = pg_catalog.current_database()
       AND r.rolcanlogin AND NOT (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls
                OR r.oid = d.datdba);
    IF actor_oid IS NULL
       OR {_forbidden("actor_oid")}
       OR (pg_catalog.pg_has_role(actor_oid, '{APPROVER}', 'MEMBER')
           AND pg_catalog.pg_has_role(actor_oid, '{EXECUTOR}', 'MEMBER')) THEN
        {_refusal("actor")}
    END IF;
"""

# Step 3: the bounds, installed by the owner. Two worst approval records, their separator and the brackets must fit;
# the arithmetic is 64-bit because the reference length is an operator's value.
BOUNDS_CHECK = f"""
    SELECT count(*), min(b.max_entries), min(b.max_bytes), min(b.evidence_ref_max_length)
      INTO bound_rows, max_entries, max_bytes, ref_max
      FROM public.{BOUNDS}() b;
    IF bound_rows <> 1 OR max_entries IS NULL OR max_bytes IS NULL OR ref_max IS NULL
       OR max_entries < 2 OR ref_max < 1
       OR max_bytes < 2 * ({APPROVAL_FIXED}::bigint + {APPROVAL_PER_REFERENCE_BYTE} * ref_max::bigint) + 4 THEN
        {_refusal("bounds_invalid")}
    END IF;
"""

# Step 4: Listing, Job, attempt, in this order. Nothing else is locked.
LOCKS = f"""
    SELECT j.listing_id INTO v_listing FROM public.jobs j WHERE j.id = p_job;
    IF NOT FOUND THEN
        {_refusal("unknown_job")}
    END IF;
    PERFORM 1 FROM public.gpu_listings l WHERE l.id = v_listing FOR UPDATE;
    SELECT j.listing_id, j.status, j.failure_reason, j.requested_gpu_count
      INTO v_listing_again, v_status, v_failure, v_gpus
      FROM public.jobs j WHERE j.id = p_job FOR UPDATE;
    IF NOT FOUND OR v_listing_again IS DISTINCT FROM v_listing THEN
        {_refusal("unknown_job")}
    END IF;
    SELECT a.attempt_id, a.settlement_state, a.settlement_version, a.settlement_operation_id, a.settlement_kind,
           a.settlement_inbox_id, a.settlement_result_id, a.settlement_rejection_code, a.settlement_unresolved_reason,
           a.settlement_closed_as, a.settlement_recovery_log
      INTO s_attempt, s_state, s_version, s_op, s_kind, s_inbox, s_result, s_code, s_reason, s_closed_as, s_log
      FROM public.execution_attempts a WHERE a.job_id = p_job FOR UPDATE;
    IF NOT FOUND THEN
        {_refusal("unknown_job")}
    END IF;
    SELECT e INTO prior
      FROM pg_catalog.jsonb_array_elements(s_log) AS e
     WHERE e ->> 'request_id' = p_request::text LIMIT 1;
"""

HELD = f"""
    IF NOT (s_state IN ('OPEN', 'UNRESOLVED')
            OR (s_state = 'CLOSED' AND NOT (s_closed_as = 'COMMITTED' AND s_kind IN ('FINALIZE', 'FALLBACK')))) THEN
        {_refusal("not_held")}
    END IF;
    IF s_op IS DISTINCT FROM p_operation OR s_version <> p_version THEN
        {_refusal("stale")}
    END IF;
"""

# GB4-D05 (offline evidence access) is HOLD: a recovery of a FINALIZE or REJECT slot is KEEP-only until it is decided.
EVIDENCE_HOLD = f"""
    IF s_kind IN ('FINALIZE', 'REJECT') THEN
        {_refusal("evidence_hold")}
    END IF;
"""

# The offline cessation read: necessary, not sufficient (the operator evidence is bound by the digest).
CESSATION = f"""
    PERFORM pg_catalog.pg_stat_clear_snapshot();
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_stat_activity a
                 JOIN pg_catalog.pg_roles r ON r.rolname = a.usename
                WHERE a.datname = pg_catalog.current_database() AND a.pid <> pg_catalog.pg_backend_pid()
                  AND NOT r.rolsuper AND pg_catalog.pg_has_role(r.oid, 'gpm_manager_rw', 'MEMBER'))
       OR EXISTS (SELECT 1 FROM pg_catalog.pg_prepared_xacts x WHERE x.database = pg_catalog.current_database()) THEN
        {_refusal("cessation")}
    END IF;
"""

GRAPH = """
    SELECT count(*), count(*) FILTER (WHERE l.state = 'ACTIVE'), count(*) FILTER (WHERE l.state = 'RELEASED'),
           count(*) FILTER (WHERE l.state = 'ACTIVE' AND l.gpu_count = v_gpus)
      INTO n_alloc, n_active, n_released, n_gpu_match
      FROM public.allocations l WHERE l.job_id = p_job;
    SELECT count(*), count(*) FILTER (WHERE s.result_id IS NOT DISTINCT FROM s_result AND s.attempt_id = s_attempt)
      INTO n_signed, n_signed_match FROM public.signed_results s WHERE s.job_id = p_job;
    SELECT count(*) INTO n_contrib FROM public.job_reputation_contributions c WHERE c.job_id = p_job;
    SELECT count(*) FILTER (WHERE i.state = 'ACCEPTED'),
           count(*) FILTER (WHERE i.state = 'ACCEPTED' AND i.id = s_inbox)
      INTO n_accepted, n_accepted_slot FROM public.result_inbox i WHERE i.bound_job_id = p_job;
    SELECT i.state, i.result_id, i.bound_job_id, i.bound_attempt_id, i.rejection_code
      INTO ri_state, ri_result, ri_job, ri_attempt, ri_code
      FROM public.result_inbox i WHERE i.id = s_inbox;
    ri_found := FOUND;

    graph := 'OTHER';
    IF v_status = 'RUNNING' AND n_alloc = 1 AND n_active = 1 AND n_gpu_match = 1
       AND n_signed = 0 AND n_contrib = 0 AND n_accepted = 0
       AND (s_kind = 'FALLBACK'
            OR (ri_found AND ri_state = 'PENDING' AND ri_result IS NOT DISTINCT FROM s_result
                AND ri_job = p_job AND ri_attempt = s_attempt)) THEN
        graph := 'EFFECTS_ABSENT';
    ELSIF s_kind = 'FINALIZE' AND v_status IN ('COMPLETED', 'FAILED') AND v_failure IS DISTINCT FROM 'SYSTEM_FAULT'
          AND n_alloc = 1 AND n_released = 1 AND n_signed = 1 AND n_signed_match = 1 AND n_contrib = 1
          AND n_accepted = 1 AND n_accepted_slot = 1 THEN
        graph := 'SETTLED_FINALIZE';
    ELSIF s_kind = 'FALLBACK' AND v_status = 'FAILED' AND v_failure = 'SYSTEM_FAULT'
          AND n_alloc = 1 AND n_released = 1 AND n_signed = 0 AND n_contrib = 0 AND n_accepted = 0 THEN
        graph := 'SETTLED_FALLBACK';
    ELSIF s_kind = 'REJECT' AND ri_found AND ri_state = 'REJECTED' AND ri_code IS NOT DISTINCT FROM s_code
          AND ri_result IS NOT DISTINCT FROM s_result AND ri_job = p_job AND ri_attempt = s_attempt
          AND n_signed = 0 AND n_contrib = 0 AND n_accepted = 0
          AND ((v_status = 'RUNNING' AND n_alloc = 1 AND n_active = 1)
               OR (v_status IN ('COMPLETED', 'FAILED', 'CANCELLED') AND n_active = 0)) THEN
        graph := 'SETTLED_REJECT';
    END IF;
"""

GRAPH_ALLOWS = f"""
    IF p_decision = 'RELEASE' AND graph <> 'EFFECTS_ABSENT' THEN
        {_refusal("graph")}
    END IF;
    IF p_decision = 'CONFIRM_SETTLED' AND graph <> 'SETTLED_' || s_kind THEN
        {_refusal("graph")}
    END IF;
"""

# No record exceeds the sizes the bounds validation relies on; the entry and byte limits leave room.
APPROVE_BODY = f"""
{ACTOR_CHECK}
    IF NOT pg_catalog.pg_has_role(actor_oid, '{APPROVER}', 'MEMBER') THEN
        {_refusal("actor")}
    END IF;
    IF p_decision IS NULL OR p_decision NOT IN ('RELEASE', 'CONFIRM_SETTLED', 'KEEP') OR p_digest IS NULL
       OR pg_catalog.octet_length(p_digest) <> 32 OR p_job IS NULL OR p_operation IS NULL OR p_version IS NULL
       OR p_request IS NULL OR p_operator_ref IS NULL OR p_evidence_ref IS NULL THEN
        {_refusal("argument")}
    END IF;
{BOUNDS_CHECK}
    IF p_operator_ref !~ '^[A-Za-z0-9][A-Za-z0-9._:/-]*$' OR p_evidence_ref !~ '^[A-Za-z0-9][A-Za-z0-9._:/-]*$'
       OR pg_catalog.length(p_operator_ref) > ref_max OR pg_catalog.length(p_evidence_ref) > ref_max THEN
        {_refusal("reference")}
    END IF;
{LOCKS}
    IF prior IS NOT NULL THEN
        IF prior ->> 'type' = 'APPROVAL' AND prior ->> 'actor' = actor AND (prior ->> 'actor_oid')::oid = actor_oid
           AND prior ->> 'decision' = p_decision
           AND prior ->> 'operation_id' = p_operation::text AND (prior ->> 'version')::bigint = p_version
           AND prior ->> 'evidence_sha256' = pg_catalog.encode(p_digest, 'hex')
           AND prior ->> 'operator_ref' = p_operator_ref AND prior ->> 'evidence_ref' = p_evidence_ref THEN
            RETURN prior;
        END IF;
        {_refusal("replay_conflict")}
    END IF;
{HELD}
    IF p_decision <> 'KEEP' THEN
{EVIDENCE_HOLD}
{CESSATION}
    END IF;
{GRAPH}
    IF p_decision <> 'KEEP' THEN
{GRAPH_ALLOWS}
    END IF;
    rec := pg_catalog.jsonb_build_object(
        'seq', pg_catalog.jsonb_array_length(s_log) + 1, 'type', 'APPROVAL', 'decision', p_decision,
        'request_id', p_request::text, 'operation_id', p_operation::text, 'version', p_version, 'kind', s_kind,
        'prior_state', s_state, 'reason', s_reason, 'closed_as', s_closed_as, 'graph', graph, 'actor', actor,
        'actor_oid', actor_oid,
        'at', pg_catalog.replace(pg_catalog.to_char(pg_catalog.clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24 MI SS.US"Z"'), ' ', pg_catalog.chr(58)),
        'evidence_sha256', pg_catalog.encode(p_digest, 'hex'), 'operator_ref', p_operator_ref,
        'evidence_ref', p_evidence_ref);
    need_entries := CASE WHEN p_decision = 'KEEP' THEN 1 ELSE 2 END;
    -- after a non-KEEP approval the operator must still be able to apply it or to withdraw it with a KEEP record,
    -- and a withdrawal is an approval-sized record: reserve the larger of the two
    reserve_bytes := CASE WHEN p_decision = 'KEEP' THEN 0
                          ELSE {SEPARATOR}
                               + GREATEST({APPLY_WORST}, {APPROVAL_FIXED} + {APPROVAL_PER_REFERENCE_BYTE} * ref_max) END;
    IF pg_catalog.jsonb_array_length(s_log) + need_entries > max_entries
       OR pg_catalog.octet_length((s_log || pg_catalog.jsonb_build_array(rec))::text) + reserve_bytes > max_bytes THEN
        {_refusal("log_full")}
    END IF;
    UPDATE public.execution_attempts
       SET settlement_recovery_log = settlement_recovery_log || pg_catalog.jsonb_build_array(rec)
     WHERE job_id = p_job AND settlement_operation_id = s_op AND settlement_version = s_version
       AND settlement_state = s_state;
    GET DIAGNOSTICS changed = ROW_COUNT;
    IF changed <> 1 THEN
        {_refusal("stale")}
    END IF;
    RETURN rec;"""

APPLY_BODY = f"""
{ACTOR_CHECK}
    IF NOT pg_catalog.pg_has_role(actor_oid, '{EXECUTOR}', 'MEMBER') THEN
        {_refusal("actor")}
    END IF;
    IF p_decision IS NULL OR p_decision NOT IN ('RELEASE', 'CONFIRM_SETTLED') OR p_digest IS NULL
       OR pg_catalog.octet_length(p_digest) <> 32 OR p_job IS NULL OR p_operation IS NULL OR p_version IS NULL
       OR p_request IS NULL THEN
        {_refusal("argument")}
    END IF;
{BOUNDS_CHECK}
{LOCKS}
    IF prior IS NOT NULL THEN
        IF prior ->> 'type' = 'APPLY' AND prior ->> 'actor' = actor AND (prior ->> 'actor_oid')::oid = actor_oid
           AND prior ->> 'decision' = p_decision
           AND prior ->> 'operation_id' = p_operation::text AND (prior ->> 'version')::bigint = p_version
           AND prior ->> 'evidence_sha256' = pg_catalog.encode(p_digest, 'hex') THEN
            RETURN prior;
        END IF;
        {_refusal("replay_conflict")}
    END IF;
{HELD}
{EVIDENCE_HOLD}
    last_record := s_log -> (pg_catalog.jsonb_array_length(s_log) - 1);
    IF last_record IS NULL OR last_record ->> 'type' <> 'APPROVAL' OR last_record ->> 'decision' <> p_decision
       OR last_record ->> 'operation_id' <> p_operation::text OR (last_record ->> 'version')::bigint <> p_version
       OR last_record ->> 'evidence_sha256' <> pg_catalog.encode(p_digest, 'hex') THEN
        {_refusal("binding")}
    END IF;
    SELECT true INTO approver_ok
      FROM pg_catalog.pg_roles r, pg_catalog.pg_database d
     WHERE d.datname = pg_catalog.current_database()
       AND r.rolname = last_record ->> 'actor' AND r.oid = (last_record ->> 'actor_oid')::oid
       AND r.rolcanlogin AND NOT (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb OR r.rolreplication OR r.rolbypassrls
                                  OR r.oid = d.datdba)
       AND r.rolname <> actor AND r.oid <> actor_oid
       AND pg_catalog.pg_has_role(r.oid, '{APPROVER}', 'MEMBER')
       AND NOT pg_catalog.pg_has_role(r.oid, '{EXECUTOR}', 'MEMBER')
       AND NOT {_forbidden("r.oid")};
    IF approver_ok IS NOT TRUE THEN
        {_refusal("approver")}
    END IF;
{CESSATION}
{GRAPH}
{GRAPH_ALLOWS}
    rec := pg_catalog.jsonb_build_object(
        'seq', pg_catalog.jsonb_array_length(s_log) + 1, 'type', 'APPLY', 'decision', p_decision,
        'request_id', p_request::text, 'operation_id', p_operation::text, 'version', p_version, 'kind', s_kind,
        'prior_state', s_state, 'reason', s_reason, 'closed_as', s_closed_as, 'graph', graph, 'actor', actor,
        'actor_oid', actor_oid,
        'at', pg_catalog.replace(pg_catalog.to_char(pg_catalog.clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24 MI SS.US"Z"'), ' ', pg_catalog.chr(58)),
        'evidence_sha256', pg_catalog.encode(p_digest, 'hex'),
        'approval_seq', (last_record ->> 'seq')::integer);
    IF pg_catalog.jsonb_array_length(s_log) + 1 > max_entries
       OR pg_catalog.octet_length((s_log || pg_catalog.jsonb_build_array(rec))::text) > max_bytes THEN
        {_refusal("log_full")}
    END IF;
    UPDATE public.execution_attempts
       SET settlement_state = 'IDLE', settlement_closed_as = 'LIFTED', settlement_unresolved_reason = NULL,
           settlement_version = p_version + 1,
           settlement_recovery_log = settlement_recovery_log || pg_catalog.jsonb_build_array(rec)
     WHERE job_id = p_job AND settlement_operation_id = s_op AND settlement_version = s_version
       AND settlement_state = s_state;
    GET DIAGNOSTICS changed = ROW_COUNT;
    IF changed <> 1 THEN
        {_refusal("stale")}
    END IF;
    RETURN rec;"""


def function_sql(name: str, arguments: str, body: str) -> str:
    return f"""
CREATE FUNCTION public.{name}({arguments}) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $recovery$
DECLARE{COMMON_DECLARE}
BEGIN{body}
END;
$recovery$
"""


APPROVE_ARGS = (
    "p_job uuid, p_operation uuid, p_version bigint, p_decision text, p_digest bytea, p_operator_ref text, "
    "p_evidence_ref text, p_request uuid"
)
APPLY_ARGS = "p_job uuid, p_operation uuid, p_version bigint, p_decision text, p_digest bytea, p_request uuid"
SIGNATURES = (
    (APPROVE, APPROVE_ARGS, "uuid, uuid, bigint, text, bytea, text, text, uuid", APPROVER),
    (APPLY, APPLY_ARGS, "uuid, uuid, bigint, text, bytea, uuid", EXECUTOR),
)
BOUNDS_SQL = f"""
CREATE FUNCTION public.{BOUNDS}() RETURNS TABLE(max_entries integer, max_bytes integer, evidence_ref_max_length integer)
LANGUAGE sql STABLE SECURITY INVOKER
SET search_path = pg_catalog
AS $bounds$ SELECT 1, 1, 1 WHERE false $bounds$
"""


# --- preconditions -----------------------------------------------------------------------------------------------


def require_public_resolution(bind: sa.engine.Connection) -> None:
    names = ("alembic_version", *FENCE_TABLES)
    resolves = bind.execute(
        sa.text(
            "SELECT current_schema() = 'public' AND bool_and(to_regclass(n) IS NOT DISTINCT FROM "
            "to_regclass('public.' || n)) FROM unnest(CAST(:names AS text[])) AS n"
        ),
        {"names": list(names)},
    ).scalar_one()
    if not resolves:
        raise refuse("search_path must resolve to schema public")


def bound_lock_waits(bind: sa.engine.Connection) -> None:
    if bind.execute(sa.text("SELECT current_setting('lock_timeout')")).scalar_one() == "0":
        bind.execute(sa.text(f"SET LOCAL lock_timeout = '{DEFAULT_LOCK_TIMEOUT}'"))


def predecessor_problems(bind: sa.engine.Connection) -> list[str]:
    """The invariants revisions 0010 to 0013 leave behind: guard triggers and bodies, key uniqueness, hold columns."""
    functions = {SLOT_GUARD, *PREDECESSOR_BODIES}
    guards = tuple(guard for guard in rollout_readiness.GUARDS if guard[2] in functions)
    found = [
        str(problem)
        for problem in rollout_readiness.guard_problems(bind, guards)
        # Bodies are judged against the pins of this revision, not against the head the probe expects.
        if problem.code is not rollout_readiness.ProblemCode.GUARD_FUNCTION_BODY
    ]
    for problem in rollout_readiness.unique_key_problems(bind) + rollout_readiness.hold_problems(bind):
        found.append(str(problem))
    bodies = bind.execute(
        sa.text(
            "SELECT proname, prosrc FROM pg_proc WHERE pronamespace = 'public'::regnamespace "
            "AND proname = ANY(CAST(:n AS text[])) AND pronargs = 0"
        ),
        {"n": list(PREDECESSOR_BODIES)},
    ).all()
    installed = {name: hashlib.sha256(source.encode("utf-8")).hexdigest() for name, source in bodies}
    found += [f"body of {name}" for name, digest in PREDECESSOR_BODIES.items() if installed.get(name) != digest]
    return found


def recovery_problems(bind: sa.engine.Connection, *, installed: bool = True) -> list[str]:
    """Effective privileges of the three recovery roles against the approved set; nothing else, nothing wider."""
    problems: list[str] = []
    expected = {
        wanted: {(role, table, column) for role, privilege, table, columns in RECOVERY_GRANTS if privilege == wanted for column in columns}
        for wanted in ("SELECT", "UPDATE")
    }
    rows = bind.execute(
        sa.text(
            "SELECT r.rolname, c.relname, a.attname, p.privilege FROM pg_roles r "
            "CROSS JOIN pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
            "CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) AS p(privilege) "
            "WHERE r.rolname = ANY(CAST(:roles AS text[])) AND c.relnamespace = 'public'::regnamespace "
            "AND c.relkind IN ('r','p','v','m','f') AND has_column_privilege(r.oid, c.oid, a.attnum, p.privilege)"
        ),
        {"roles": [OWNER, APPROVER, EXECUTOR]},
    ).all()
    actual: dict[str, set[tuple[str, str, str]]] = {"SELECT": set(), "UPDATE": set(), "INSERT": set(), "REFERENCES": set()}
    for role, table, column, privilege in rows:
        actual[privilege].add((role, table, column))
    if installed:
        for privilege in ("SELECT", "UPDATE"):
            for entry in sorted(actual[privilege] ^ expected[privilege]):
                problems.append(f"{privilege} {entry[0]} {entry[1]}.{entry[2]} differs from the approved grants")
    else:
        for privilege in ("SELECT", "UPDATE"):
            for entry in sorted(actual[privilege]):
                problems.append(f"{privilege} {entry[0]} {entry[1]}.{entry[2]} is held before the revision")
    for privilege in ("INSERT", "REFERENCES"):
        for entry in sorted(actual[privilege]):
            problems.append(f"{privilege} {entry[0]} {entry[1]}.{entry[2]} is not approved")
    broad = bind.execute(
        sa.text(
            "SELECT r.rolname, c.relname, p.privilege FROM pg_roles r CROSS JOIN pg_class c "
            "CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) AS p(privilege) "
            "WHERE r.rolname = ANY(CAST(:roles AS text[])) AND c.relnamespace = 'public'::regnamespace "
            "AND c.relkind IN ('r','p','v','m','f') AND has_table_privilege(r.oid, c.oid, p.privilege)"
        ),
        {"roles": [OWNER, APPROVER, EXECUTOR]},
    ).all()
    problems += [f"{p} on table {t} for {r} is table-wide" for r, t, p in broad]
    optioned = bind.execute(
        sa.text(
            "SELECT r.rolname, c.relname, a.attname, p.privilege FROM pg_roles r "
            "CROSS JOIN pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
            "CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) AS p(privilege) "
            "WHERE r.rolname = ANY(CAST(:roles AS text[])) AND c.relnamespace = 'public'::regnamespace "
            "AND c.relkind IN ('r','p','v','m','f') "
            "AND has_column_privilege(r.oid, c.oid, a.attnum, p.privilege || ' WITH GRANT OPTION')"
        ),
        {"roles": [OWNER, APPROVER, EXECUTOR]},
    ).all()
    problems += [f"{p} on {t}.{c} for {r} carries the grant option" for r, t, c, p in optioned]
    callable_rows = bind.execute(
        sa.text(
            "SELECT r.rolname, p.proname, pg_get_function_identity_arguments(p.oid), pg_get_userbyid(p.proowner), p.prokind "
            "FROM pg_roles r CROSS JOIN pg_proc p "
            "WHERE r.rolname = ANY(CAST(:roles AS text[])) AND p.pronamespace = 'public'::regnamespace "
            "AND has_function_privilege(r.oid, p.oid, 'EXECUTE')"
        ),
        {"roles": [OWNER, APPROVER, EXECUTOR]},
    ).all()
    # The exact matrix: role, name, argument identity, owner and kind. No name prefix is exempt, no overload is ignored.
    allowed = (
        {
            (OWNER, APPROVE, APPROVE_ARGS, OWNER, "f"),
            (OWNER, APPLY, APPLY_ARGS, OWNER, "f"),
            (OWNER, BOUNDS, "", OWNER, "f"),
            (APPROVER, APPROVE, APPROVE_ARGS, OWNER, "f"),
            (EXECUTOR, APPLY, APPLY_ARGS, OWNER, "f"),
        }
        if installed
        else set()
    )
    problems += [
        f"{role} can execute public.{name}({arguments}) owned by {function_owner}"
        for role, name, arguments, function_owner, kind in callable_rows
        if (role, name, arguments, function_owner, kind) not in allowed
    ]
    problems += [
        f"{role} cannot execute public.{name}({arguments})"
        for role, name, arguments, function_owner, kind in sorted(allowed)
        if (role, name, arguments, function_owner, kind) not in {tuple(row) for row in callable_rows}
    ]
    for name in (APPROVE, APPLY, BOUNDS):
        public_can = bind.execute(
            sa.text(
                "SELECT coalesce(bool_or(has_function_privilege(0, p.oid, 'EXECUTE')), false) FROM pg_proc p "
                "WHERE p.pronamespace = 'public'::regnamespace AND p.proname = :n"
            ),
            {"n": name},
        ).scalar_one()
        if public_can:
            problems.append(f"PUBLIC can execute public.{name}")
    # The ACL of each function, whoever the grantee is: its owner and its one group, never with the grant option.
    acl = {(APPROVE, APPROVE_ARGS): {OWNER, APPROVER}, (APPLY, APPLY_ARGS): {OWNER, EXECUTOR}, (BOUNDS, ""): {OWNER}}
    entries = bind.execute(
        sa.text(
            "SELECT p.proname, pg_get_function_identity_arguments(p.oid), "
            "CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END, a.is_grantable "
            "FROM pg_proc p CROSS JOIN aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a "
            "WHERE p.pronamespace = 'public'::regnamespace AND p.proname = ANY(CAST(:n AS text[]))"
        ),
        {"n": [APPROVE, APPLY, BOUNDS]},
    ).all()
    for name, arguments, grantee, grantable in entries:
        approved = acl.get((name, arguments))
        if approved is not None and (grantee not in approved or (grantable and grantee != OWNER)):
            problems.append(f"the ACL of public.{name} names {grantee}{' with grant option' if grantable else ''}")
    return problems + reach_problems(bind, installed=installed)


def reach_problems(bind: sa.engine.Connection, *, installed: bool) -> list[str]:
    """What the three roles own, may create in, or can use outside schema ``public``; the approved answer is nothing.

    The one exception is the three functions the recovery owner owns once the revision is installed. System schemas
    are not judged.
    """
    roles = "r.rolname = ANY(CAST(:roles AS text[]))"
    user_schema = "n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'"
    elsewhere = f"{user_schema} AND n.nspname <> 'public' AND has_schema_privilege(r.oid, n.oid, 'USAGE')"
    queries = (
        f"SELECT r.rolname, 'owns schema ' || n.nspname FROM pg_roles r JOIN pg_namespace n ON n.nspowner = r.oid WHERE {roles}",
        "SELECT r.rolname, 'owns relation ' || c.oid::regclass::text FROM pg_roles r JOIN pg_class c ON c.relowner = r.oid "
        f"WHERE {roles}",
        "SELECT r.rolname, 'owns function ' || p.oid::regprocedure::text FROM pg_roles r JOIN pg_proc p ON p.proowner = r.oid "
        f"WHERE {roles} AND NOT (CAST(:installed AS boolean) AND r.rolname = :owner "
        "AND p.pronamespace = 'public'::regnamespace AND p.proname = ANY(CAST(:functions AS text[])))",
        "SELECT r.rolname, 'owns the database' FROM pg_roles r JOIN pg_database d ON d.datdba = r.oid "
        f"WHERE {roles} AND d.datname = current_database()",
        "SELECT r.rolname, 'may create schemas in the database' FROM pg_roles r "
        f"WHERE {roles} AND has_database_privilege(r.oid, current_database(), 'CREATE')",
        "SELECT r.rolname, 'may create in schema ' || n.nspname FROM pg_roles r CROSS JOIN pg_namespace n "
        f"WHERE {roles} AND {user_schema} AND has_schema_privilege(r.oid, n.oid, 'CREATE')",
        "SELECT r.rolname, 'can execute ' || p.oid::regprocedure::text FROM pg_roles r CROSS JOIN pg_proc p "
        f"JOIN pg_namespace n ON n.oid = p.pronamespace WHERE {roles} AND {elsewhere} "
        "AND has_function_privilege(r.oid, p.oid, 'EXECUTE')",
        "SELECT r.rolname, 'can use relation ' || c.oid::regclass::text FROM pg_roles r CROSS JOIN pg_class c "
        f"JOIN pg_namespace n ON n.oid = c.relnamespace WHERE {roles} AND {elsewhere} AND c.relkind IN ('r','p','v','m','f') "
        "AND (has_table_privilege(r.oid, c.oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') "
        "OR has_any_column_privilege(r.oid, c.oid, 'SELECT,INSERT,UPDATE,REFERENCES'))",
    )
    values = {"roles": [OWNER, APPROVER, EXECUTOR], "installed": installed, "owner": OWNER, "functions": [APPROVE, APPLY, BOUNDS]}
    return [f"{role} {finding}" for query in queries for role, finding in bind.execute(sa.text(query), values).all()]


def run_preflight(bind: sa.engine.Connection, heads: Sequence[str], script) -> None:  # noqa: ANN001
    require_public_resolution(bind)
    bound_lock_waits(bind)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    matrix = script.get_revision(MATRIX).module
    existing = set(
        bind.execute(
            sa.text("SELECT rolname FROM pg_roles WHERE rolname = ANY(CAST(:n AS text[]))"), {"n": [OWNER, APPROVER, EXECUTOR]}
        ).scalars()
    )
    for role in (OWNER, APPROVER, EXECUTOR):
        if role not in existing:
            raise refuse(f"role {role} not found; run the role bootstrap")
    drift = role_definition_problems(bind)
    if drift:
        raise refuse("roles differ from the approved definition: " + matrix.report(drift))
    if not bind.execute(sa.text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar_one():
        raise refuse("the migration role must be a superuser to assign the recovery owner to the functions")
    fence = script.get_revision(FENCE).module
    hold = script.get_revision(PARENT).module
    reader = script.get_revision(READER).module
    reader.check_privileges(bind, matrix, matrix.PHASE1_API_GRANTS + matrix.R2_GRANTS + hold.METADATA_GRANTS)
    keys = script.get_revision(KEYS).module
    keys.check_provisioning(bind, matrix, keys.PROVISION_GRANTS + hold.PROVISION_GRANTS, granted=True)
    present = bind.execute(
        sa.text(
            "SELECT count(*) FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND proname = ANY(CAST(:n AS text[]))"
        ),
        {"n": [APPROVE, APPLY, BOUNDS]},
    ).scalar_one()
    if present:
        raise refuse("a recovery function already exists")
    leftover = recovery_problems(bind, installed=False)
    if leftover:
        raise refuse("recovery roles hold privileges before the revision: " + "; ".join(leftover[:5]))
    installed = bind.execute(
        sa.text("SELECT prosrc FROM pg_proc WHERE oid = to_regprocedure(:f)"), {"f": f"public.{SLOT_GUARD}()"}
    ).scalar_one_or_none()
    expected = fence._guard_function(SLOT_GUARD, "", fence.SLOT_BODY).split("$fence$")[1]
    if installed != expected:
        raise refuse("fn_execution_attempts_guard_update is not the body of revision 0010")
    drifted = predecessor_problems(bind)
    if drifted:
        raise refuse("a predecessor revision drifted: " + "; ".join(drifted[:5]))


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    run_preflight(bind, script.get_heads(), script)
    fence = script.get_revision(FENCE).module

    op.execute(
        "DO $$ BEGIN "
        f"EXECUTE format('GRANT CONNECT ON DATABASE %I TO {APPROVER}, {EXECUTOR}', current_database()); "
        "END $$"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public TO {OWNER}, {APPROVER}, {EXECUTOR}")
    for role, privilege, table, columns in RECOVERY_GRANTS:
        op.execute(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {role}")

    op.execute(BOUNDS_SQL)
    for name, arguments, types, group in SIGNATURES:
        op.execute(function_sql(name, arguments, APPROVE_BODY if name == APPROVE else APPLY_BODY))
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}({types}) FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{name}({types}) TO {group}")
        op.execute(f"ALTER FUNCTION public.{name}({types}) OWNER TO {OWNER}")
    op.execute(f"REVOKE ALL ON FUNCTION public.{BOUNDS}() FROM PUBLIC")
    op.execute(f"ALTER FUNCTION public.{BOUNDS}() OWNER TO {OWNER}")
    op.execute(guard_function(fence, restore=False))

    # Last statements before the revision can commit.
    problems = recovery_problems(bind)
    if problems:
        raise refuse("recovery privileges differ from the approved set: " + "; ".join(problems[:5]))
    matrix = script.get_revision(MATRIX).module
    hold = script.get_revision(PARENT).module
    script.get_revision(READER).module.check_privileges(
        bind, matrix, matrix.PHASE1_API_GRANTS + matrix.R2_GRANTS + hold.METADATA_GRANTS
    )
    keys = script.get_revision(KEYS).module
    keys.check_provisioning(bind, matrix, keys.PROVISION_GRANTS + hold.PROVISION_GRANTS, granted=True)


def run_downgrade_guard(bind: sa.engine.Connection) -> None:
    """Lock the attempts, then refuse to drop recovery history. The lock lasts until the transaction ends."""
    isolation = bind.execute(sa.text("SELECT current_setting('transaction_isolation')")).scalar_one()
    if isolation != "read committed":
        raise refuse(f"downgrade needs READ COMMITTED, the session runs {isolation!r}")
    require_public_resolution(bind)
    bound_lock_waits(bind)
    bind.execute(sa.text(f"LOCK TABLE public.{TABLE} IN ACCESS EXCLUSIVE MODE"))
    recorded = bind.execute(
        sa.text("SELECT count(*) FROM public.execution_attempts WHERE settlement_recovery_log <> '[]'::jsonb")
    ).scalar_one()
    if recorded:
        raise refuse(f"{recorded} settlement slot(s) carry a recovery record; recovery history is never erased")


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade; offline SQL is refused")
    script = op.get_context().script
    run_downgrade_guard(op.get_bind())
    fence = script.get_revision(FENCE).module
    op.execute(guard_function(fence, restore=True))
    for name, _, types, _ in reversed(SIGNATURES):
        op.execute(f"DROP FUNCTION public.{name}({types})")
    op.execute(f"DROP FUNCTION public.{BOUNDS}()")
    for role, privilege, table, columns in reversed(RECOVERY_GRANTS):
        op.execute(f"REVOKE {privilege} ({', '.join(columns)}) ON public.{table} FROM {role}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {OWNER}, {APPROVER}, {EXECUTOR}")
    op.execute(
        "DO $$ BEGIN "
        f"EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM {APPROVER}, {EXECUTOR}', current_database()); "
        "END $$"
    )
