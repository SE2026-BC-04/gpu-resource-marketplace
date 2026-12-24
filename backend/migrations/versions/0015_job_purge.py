"""Job retention purge: the purge role's grants, a stronger delete guard and a Listing write refusal.

Authorization: TV1 ``DEC-P2B-CLOSEOUT-15`` (issue #159 comment 7461135961), ``DEC-P2B-PURGE-PROVIDER-16`` (PR #182
comment 7481912526): corrections and preparation of this migration, and the final targeted review of PR #182
(comment 7490731990: R182-07 and R182-08). The exact grant matrix and landing this revision
remain TV1 decisions. Applying it to a deployment is not authorized.

``gpm_purge_rw`` (``NOLOGIN``, created by the role bootstrap) receives what the provider of
``repositories/job_purge.py`` reads, the ``UPDATE`` columns it needs only to lock rows, and ``DELETE`` on ``jobs``.
The login ``gpm_purge_app`` is not created here. No runtime privilege changes and nothing goes to ``PUBLIC``.

``fn_jobs_guard_delete`` additionally refuses

* a Job with an allocation that is not ``RELEASED``, for every caller (nothing is released or repaired), and
* a caller that is neither a superuser nor the database owner and does not already hold the Job's Worker advisory
  lock. The guard reads ``pg_locks`` first: waiting for that lock after the Job row lock would invert the lock order.
  Only for a lock found held does it then take the transaction-level shared form with ``pg_try_...``, which never
  waits, so that releasing a session lock before ``COMMIT`` does not let the hold setter in (R182-07).

Owner and superuser deletes skip the lock checks. They are an explicitly authorized offline maintenance procedure that
requires quiescence and drain: no hold setter and no runtime effect running at the same time (R182-08).

``trg_gpu_listings_refuse_purge`` refuses every ``UPDATE`` of a Listing by a member of ``gpm_purge_rw``, one that
changes no value included. ``SELECT ... FOR UPDATE`` fires no ``UPDATE`` trigger and keeps working.

A Dispute hold does not exist yet. Before Disputes are activated, the provider and this guard must be extended
(``DEC-P2B-PURGE-PROVIDER-16`` R182-04).

Preconditions, all fail closed: ``search_path`` resolving to schema ``public``, exact parent revision, one approved
head, approved roles, the exact runtime, provisioning and recovery privileges, purge roles that hold nothing except
possibly ``CONNECT``, and the guard bodies the earlier revisions leave behind. Privileges are read back before commit.

Downgrade restores the guard of ``0013``, drops the Listing trigger and revokes the grants. Roles and rows are kept.

Revision ID: 0015_job_purge
Revises: 0014_gate_b_recovery
Create Date: 2026-12-07
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common.db_roles import RoleNames, role_definition_problems

revision: str = "0015_job_purge"
down_revision: Union[str, None] = "0014_gate_b_recovery"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0014_gate_b_recovery"
HOLD = "0013_worker_security_hold"
FENCE = "0010_settlement_fence"
KEYS = "0012_key_provisioning_grants"
READER = "0008_manager_revision_read"
MATRIX = "0007_phase2b_r2_grants"
# A later revision adds its exact id here; no descendant is accepted automatically.
APPROVED_HEADS = (revision, "0016_dispute_schema", "0017_admin_aggregate_grants", "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
GROUP = RoleNames().purge_group
LOGIN = RoleNames().purge_login
DEFAULT_LOCK_TIMEOUT = "10s"  # the value of revisions 0006 and 0009
READ_NAMES = ("alembic_version", "jobs", "gpu_listings", "execution_attempts", "workers", "allocations")
DELETE_TABLE = "jobs"
LISTING_FUNCTION = "fn_gpu_listings_refuse_purge"
LISTING_TRIGGER = "trg_gpu_listings_refuse_purge"

# (group, privilege, table, columns); besides these only DELETE on jobs.
PURGE_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (GROUP, "SELECT", "jobs", ("id", "listing_id", "worker_id", "status", "terminal_at")),
    (GROUP, "UPDATE", "jobs", ("id",)),  # row lock only: the update guard of 0003 refuses this role
    (GROUP, "SELECT", "gpu_listings", ("id",)),
    (GROUP, "UPDATE", "gpu_listings", ("id",)),  # row lock only: the trigger below refuses every UPDATE
    (GROUP, "SELECT", "execution_attempts", ("job_id", "settlement_state", "settlement_closed_as", "settlement_kind")),
    (GROUP, "UPDATE", "execution_attempts", ("job_id",)),  # row lock only: the slot guard refuses this role
    (GROUP, "SELECT", "workers", ("id", "security_hold")),
    (GROUP, "SELECT", "allocations", ("job_id", "state")),
)

PURGE_DELETE_CHECKS = """    IF EXISTS (SELECT 1 FROM public.allocations l WHERE l.job_id = OLD.id AND l.state <> 'RELEASED') THEN
        RAISE EXCEPTION 'job_delete_active_allocation'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_jobs_guard_delete';
    END IF;
    IF NOT EXISTS (
           SELECT 1 FROM pg_catalog.pg_roles r, pg_catalog.pg_database d
            WHERE r.rolname = current_user AND d.datname = current_database() AND (r.rolsuper OR r.oid = d.datdba)) THEN
        -- Nested on purpose: the second step may only run once the first has found the lock held.
        IF NOT EXISTS (
               SELECT 1 FROM pg_catalog.pg_locks k
                 JOIN pg_catalog.pg_database d ON d.oid = k.database AND d.datname = current_database()
                WHERE k.locktype = 'advisory' AND k.granted AND k.pid = pg_backend_pid() AND k.objsubid = 1
                  AND ((k.classid::bigint << 32) | k.objid::bigint)
                      = hashtextextended('gpm:worker-key:' || OLD.worker_id::text, 0)) THEN
            RAISE EXCEPTION 'job_delete_without_worker_lock'
                USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_jobs_guard_delete';
        END IF;
        -- What is held may be a session lock the caller can drop before COMMIT. Extend it to the transaction. The try
        -- form never waits, so the lock order is unchanged.
        IF NOT pg_try_advisory_xact_lock_shared(hashtextextended('gpm:worker-key:' || OLD.worker_id::text, 0)) THEN
            RAISE EXCEPTION 'job_delete_without_worker_lock'
                USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_jobs_guard_delete';
        END IF;
    END IF;
    RETURN OLD;"""

LISTING_GUARD = f"""
CREATE FUNCTION public.{LISTING_FUNCTION}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $purge$
BEGIN
    IF EXISTS (
        WITH RECURSIVE held(oid) AS (
            SELECT r.oid FROM pg_catalog.pg_roles r WHERE r.rolname IN (current_user, session_user)
            UNION
            SELECT m.roleid FROM pg_catalog.pg_auth_members m JOIN held ON m.member = held.oid
        )
        SELECT 1 FROM held JOIN pg_catalog.pg_roles g ON g.oid = held.oid WHERE g.rolname = '{GROUP}'
    ) THEN
        RAISE EXCEPTION 'listing_update_by_purge'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = '{LISTING_TRIGGER}';
    END IF;
    RETURN NEW;
END;
$purge$
"""


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"Job purge refused: {message}. The revision is rolled back as a whole; nothing was changed")


def jobs_delete_function(script, purge: bool) -> str:  # noqa: ANN001 (alembic ScriptDirectory)
    """The 0013 body, with the two checks added in front of its only ``RETURN`` when ``purge``."""
    held = script.get_revision(HOLD).module.jobs_delete_function(script, held=True)
    if not purge:
        return held
    if held.count("    RETURN OLD;") != 1:
        raise refuse("fn_jobs_guard_delete of revision 0013 is not the expected body")
    return held.replace("    RETURN OLD;", PURGE_DELETE_CHECKS, 1)


def require_public_resolution(bind: sa.engine.Connection) -> None:
    resolves = bind.execute(
        sa.text(
            "SELECT current_schema() = 'public' AND bool_and(to_regclass(n) IS NOT DISTINCT FROM "
            "to_regclass('public.' || n)) FROM unnest(CAST(:names AS text[])) AS n"
        ),
        {"names": list(READ_NAMES)},
    ).scalar_one()
    if not resolves:
        raise refuse("search_path must resolve to schema public")


def bound_lock_waits(bind: sa.engine.Connection) -> None:
    if bind.execute(sa.text("SELECT current_setting('lock_timeout')")).scalar_one() == "0":
        bind.execute(sa.text(f"SET LOCAL lock_timeout = '{DEFAULT_LOCK_TIMEOUT}'"))


def existing_roles(bind: sa.engine.Connection) -> list[str]:
    return list(
        bind.execute(
            sa.text(
                "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(CAST(:names AS pg_catalog.text[])) "
                "ORDER BY rolname"
            ),
            {"names": [GROUP, LOGIN]},
        ).scalars()
    )


def purge_problems(bind: sa.engine.Connection, script, *, granted: bool = True) -> list[str]:  # noqa: ANN001
    """Differences between what the purge roles can do and the matrix. Read-only, catalog only.

    The effective and ownership checks are those of revision 0012. ``DELETE`` on ``jobs`` is the one table privilege.
    The group's grants must be its own entries; the login holds no entry at all. A login that does not exist is not
    judged: the purge is then disabled. ``granted=False`` is the state before this revision: nothing but ``CONNECT``.
    """
    keys = script.get_revision(KEYS).module
    roles = existing_roles(bind)
    expected = (
        {(privilege, table, column) for _, privilege, table, columns in PURGE_GRANTS for column in columns}
        if granted
        else set()
    )
    found = keys.effective_findings(bind, roles, expected)
    if granted:
        for role in roles:
            delete = f"{role} has DELETE on {DELETE_TABLE}"
            if delete in found:
                found.remove(delete)
            else:
                found.append(f"{role} lacks DELETE on {DELETE_TABLE}")
    found += keys.ownership_findings(bind, roles)
    found += [
        f"{role} holds a grant or ownership on {name}"
        for role, name in bind.execute(
            sa.text(
                "SELECT r.rolname, pg_catalog.pg_describe_object(d.classid, d.objid, d.objsubid) "
                "FROM pg_catalog.pg_shdepend d JOIN pg_catalog.pg_roles r ON r.oid = d.refobjid "
                "WHERE d.refclassid = 'pg_catalog.pg_authid'::pg_catalog.regclass "
                "AND r.rolname = ANY(CAST(:roles AS pg_catalog.text[])) "
                "AND d.dbid = (SELECT oid FROM pg_catalog.pg_database WHERE datname = pg_catalog.current_database()) "
                "AND NOT (d.classid = 'pg_catalog.pg_namespace'::pg_catalog.regclass "
                "AND d.objid = 'public'::pg_catalog.regnamespace) "
                "AND NOT (d.classid = 'pg_catalog.pg_class'::pg_catalog.regclass AND EXISTS ("
                "SELECT 1 FROM pg_catalog.pg_class c WHERE c.oid = d.objid "
                "AND c.relnamespace = 'public'::pg_catalog.regnamespace)) "
                "ORDER BY 1, 2"
            ),
            {"roles": roles},
        )
    ]

    # Which entries exist, not only what they add up to.
    seen: set[tuple[str, str, str]] = set()
    for role, level, name, privilege, grantable in bind.execute(sa.text(keys._ACL_ENTRIES), {"roles": [GROUP, LOGIN]}):
        label = f"explicit {privilege}{' with grant option' if grantable else ''} to {role} on {name}"
        if role == LOGIN or grantable:
            found.append(label)
        elif level == "database" and privilege == "CONNECT":
            seen.add(("CONNECT", "this database", ""))
        elif level == "schema" and privilege == "USAGE" and granted:
            seen.add(("USAGE", "schema public", ""))
        elif level == "relation" and privilege == "DELETE" and name == DELETE_TABLE and granted:
            seen.add(("DELETE", DELETE_TABLE, ""))
        elif level == "column" and (privilege, *name.rstrip(")").split("(")) in expected:
            seen.add((privilege, *name.rstrip(")").split("(")))
        else:
            found.append(label)
    if granted and GROUP in roles:
        required = {("CONNECT", "this database", ""), ("USAGE", "schema public", ""), ("DELETE", DELETE_TABLE, "")}
        for privilege, table, column in sorted((required | expected) - seen):
            target = table if not column else f"{table}({column})"
            found.append(f"{GROUP} lacks explicit {privilege} on {target}")
    return found


def run_preflight(bind: sa.engine.Connection, heads: Sequence[str], script) -> None:  # noqa: ANN001
    require_public_resolution(bind)
    bound_lock_waits(bind)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    if GROUP not in existing_roles(bind):
        raise refuse(f"role {GROUP} not found; run the role bootstrap")
    matrix = script.get_revision(MATRIX).module
    drift = role_definition_problems(bind)
    if drift:
        raise refuse("roles differ from the approved definition: " + matrix.report(drift))
    hold = script.get_revision(HOLD).module
    script.get_revision(READER).module.check_privileges(
        bind, matrix, matrix.PHASE1_API_GRANTS + matrix.R2_GRANTS + hold.METADATA_GRANTS
    )
    keys = script.get_revision(KEYS).module
    keys.check_provisioning(bind, matrix, keys.PROVISION_GRANTS + hold.PROVISION_GRANTS, granted=True)
    recovery = script.get_revision(PARENT).module
    drifted = recovery.recovery_problems(bind) + recovery.predecessor_problems(bind)
    if drifted:
        raise refuse("a predecessor revision drifted: " + matrix.report(drifted))
    # Nothing to start from: a hand-made grant would be taken away by the downgrade of this revision.
    held = purge_problems(bind, script, granted=False)
    if held:
        raise refuse("purge roles hold privileges before the revision: " + matrix.report(held))


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    run_preflight(bind, script.get_heads(), script)

    op.execute(
        "DO $$ BEGIN "
        f"EXECUTE format('GRANT CONNECT ON DATABASE %I TO {GROUP}', current_database()); "
        "END $$"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public TO {GROUP}")
    for group, privilege, table, columns in PURGE_GRANTS:
        op.execute(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {group}")
    op.execute(f"GRANT DELETE ON public.{DELETE_TABLE} TO {GROUP}")

    op.execute(jobs_delete_function(script, purge=True))
    op.execute(LISTING_GUARD)
    op.execute(f"REVOKE ALL ON FUNCTION public.{LISTING_FUNCTION}() FROM PUBLIC")
    op.execute(
        f"CREATE TRIGGER {LISTING_TRIGGER} BEFORE UPDATE ON public.gpu_listings "
        f"FOR EACH ROW EXECUTE FUNCTION public.{LISTING_FUNCTION}()"
    )

    # Last statement before the revision can commit.
    problems = purge_problems(bind, script)
    if problems:
        raise refuse("purge privileges differ from the matrix: " + script.get_revision(MATRIX).module.report(problems))


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    require_public_resolution(bind)
    bound_lock_waits(bind)
    op.execute(f"REVOKE DELETE ON public.{DELETE_TABLE} FROM {GROUP}")
    for group, privilege, table, columns in reversed(PURGE_GRANTS):
        op.execute(f"REVOKE {privilege} ({', '.join(columns)}) ON public.{table} FROM {group}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {GROUP}")
    op.execute(
        "DO $$ BEGIN "
        f"EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM {GROUP}', current_database()); "
        "END $$"
    )
    op.execute(f"DROP TRIGGER {LISTING_TRIGGER} ON public.gpu_listings")
    op.execute(f"DROP FUNCTION public.{LISTING_FUNCTION}()")
    op.execute(jobs_delete_function(script, purge=False))
