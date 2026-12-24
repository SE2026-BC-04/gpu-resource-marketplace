"""Worker-level incident fence, set-hold only: three columns, their guard, the Job delete check and the grants.

Authorization: TV1 ``DEC-P2C-FENCE-FINAL-04`` (issue #159 comment 7432985035), test-first implementation of set-hold on
development and test databases. Applying this file to any other database is not authorized by that decision. Contract:
``TV3_INCIDENT_FENCE_DELTA.md`` (#171) sections 1, 2 and 6, and the TV2 review of it (PR #171 comment 7439166355).

**No domain path reads the fence in this revision.** Setting a hold blocks no allocation, settlement or claim until
the fenced code is deployed with it. Clear, lift and recovery are on hold: the guard accepts one edge, clear to held,
from every caller, the owner included, and stores database time.

``fn_jobs_guard_delete`` also refuses a Job of a held Worker, and any isolation level but ``READ COMMITTED``, because
an older snapshot would read the fence as clear after waiting for the setter. It is defence in depth: a cleanup path
still takes the Worker lock first and rereads. It is ``SECURITY INVOKER``, so a deleting role needs ``SELECT`` on
``workers(id, security_hold)`` as well as the columns revision 0010 reads.

Preconditions, all fail closed: ``search_path`` resolving to schema ``public``, exact parent revision, one approved
head, approved roles, the exact runtime and provisioning privileges, the ``fn_jobs_guard_delete`` body of revision
0010, no connected Manager login, and the predecessors' own checks: the global ``UNIQUE`` of revision 0011 and the key
guard of revision 0012 (the functions the rollout probe runs). Privileges are read back after the grants as ACL
entries as well as effective privileges. Nothing is repaired.

**Mandatory operator precondition:** every Manager binary without the fence is stopped and cannot reconnect until both
this revision and the fenced code are deployed. The connected-login check reads ``pg_stat_activity`` once: it catches
a forgotten process and serializes nothing.

Downgrade needs ``READ COMMITTED``, takes ``ACCESS EXCLUSIVE`` on ``workers`` before it reads any hold, refuses while a
fenced Manager is connected and refuses while any Worker carries a hold record. Both directions need ``search_path`` to resolve to ``public`` and bound every lock wait: the session's
``lock_timeout``, or ``10s`` when it has none. A timeout rolls the whole transaction back.

Revision ID: 0013_worker_security_hold
Revises: 0012_key_provisioning_grants
Create Date: 2026-12-05
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

from gpu_marketplace.common import rollout_readiness
from gpu_marketplace.common.db_roles import RoleNames, role_definition_problems

revision: str = "0013_worker_security_hold"
down_revision: Union[str, None] = "0012_key_provisioning_grants"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0012_key_provisioning_grants"
FENCE = "0010_settlement_fence"  # the last revision of the runtime privileges and of the delete guard
READER = "0008_manager_revision_read"  # its ``check_privileges`` compares an arbitrary grant list, column by column
MATRIX = "0007_phase2b_r2_grants"
# A later revision adds its exact id here; no descendant is accepted automatically.
APPROVED_HEADS = (revision, "0014_gate_b_recovery", "0015_job_purge", "0016_dispute_schema", "0017_admin_aggregate_grants", "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
TABLE = "workers"
# Every table the revision reads, alters or names in a function; the unqualified DDL must find these in ``public``.
FENCE_TABLES = (TABLE, "jobs", "execution_attempts", "worker_public_keys")
COLUMNS = ("security_hold", "security_hold_at", "security_hold_version")
FUNCTION_NAME = "fn_workers_security_hold_guard"
TRIGGER = "trg_workers_security_hold_guard"
DEFAULT_LOCK_TIMEOUT = "10s"  # the value of revisions 0006 and 0009
PROVISION_GROUP = RoleNames().provision_group
MANAGER_LOGIN = RoleNames().manager_login
# The predecessor guards this revision builds on, judged by the same function the rollout probe uses.
KEY_GUARDS = tuple(guard for guard in rollout_readiness.GUARDS if guard[0] == "worker_public_keys")

CHECKS = (
    ("ck_workers_security_hold_version", "security_hold_version >= 0"),
    ("ck_workers_security_hold_at", "(security_hold_version = 0) = (security_hold_at IS NULL)"),
    ("ck_workers_security_hold_state", "NOT security_hold OR security_hold_version > 0"),
)

# The Manager reads the fence and holds nothing else on workers, so it cannot lock a Worker row.
MANAGER_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = (
    ("gpm_manager_rw", "SELECT", TABLE, ("id", "security_hold", "security_hold_version")),
)
# On top of revision 0012, which already gives the group ``SELECT(id)``. A column ``UPDATE`` also allows a row lock:
# the writer takes none (accepted residual risk of FINAL-04).
PROVISION_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (PROVISION_GROUP, "SELECT", TABLE, COLUMNS),
    (PROVISION_GROUP, "UPDATE", TABLE, COLUMNS),
)
# The whole runtime delta over the 0007 matrix once this revision is applied; the rollout probe reads it from here.
METADATA_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = (
    ("gpm_manager_rw", "SELECT", "alembic_version", ("version_num",)),
    (
        "gpm_manager_rw", "UPDATE", "execution_outbox",
        ("repair_owner", "repair_lease_until", "repair_version", "repair_count", "repair_next_at"),
    ),
    (
        "gpm_manager_rw", "UPDATE", "execution_attempts",
        (
            "settlement_state", "settlement_version", "settlement_operation_id", "settlement_kind",
            "settlement_inbox_id", "settlement_result_id", "settlement_rejection_code", "settlement_opened_at",
            "settlement_owner_instance", "settlement_unresolved_reason", "settlement_closed_as",
        ),
    ),
) + MANAGER_GRANTS

FUNCTION = """
CREATE FUNCTION public.fn_workers_security_hold_guard() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $hold$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NOT NEW.security_hold AND NEW.security_hold_at IS NULL AND NEW.security_hold_version = 0 THEN
            RETURN NEW;
        END IF;
    ELSIF ROW(NEW.security_hold, NEW.security_hold_at, NEW.security_hold_version)
          IS NOT DISTINCT FROM ROW(OLD.security_hold, OLD.security_hold_at, OLD.security_hold_version) THEN
        RETURN NEW;
    ELSIF NOT OLD.security_hold AND NEW.security_hold
          AND NEW.security_hold_version = OLD.security_hold_version + 1 THEN
        NEW.security_hold_at := clock_timestamp();
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'worker_security_hold_transition'
        USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
END;
$hold$
"""

HOLD_DELETE_FENCE = """    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'job_delete_needs_read_committed'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_jobs_guard_delete';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.workers w WHERE w.id = OLD.worker_id AND NOT w.security_hold) THEN
        RAISE EXCEPTION 'job_delete_security_hold'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_jobs_guard_delete';
    END IF;
    RETURN OLD;"""


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"Security hold fence refused: {message}. The revision is rolled back as a whole; nothing was changed")


def jobs_delete_function(script, held: bool) -> str:  # noqa: ANN001 (alembic ScriptDirectory)
    """The 0010 body, with the Worker fence check added in front of its only ``RETURN`` when ``held``."""
    fenced = script.get_revision(FENCE).module.jobs_delete_function(script, fenced=True)
    if not held:
        return fenced
    if fenced.count("    RETURN OLD;") != 1:
        raise refuse("fn_jobs_guard_delete of revision 0010 is not the expected body")
    return fenced.replace("    RETURN OLD;", HOLD_DELETE_FENCE, 1)


def require_public_resolution(bind: sa.engine.Connection) -> None:
    """The columns are added and the guard is replaced by unqualified name."""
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


def connected_managers(bind: sa.engine.Connection) -> int:
    """A point-in-time count of Manager sessions: it catches a forgotten process and is no proof against a reconnect."""
    return bind.execute(
        sa.text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND usename = :login"),
        {"login": MANAGER_LOGIN},
    ).scalar_one()


def run_preflight(bind: sa.engine.Connection, heads: Sequence[str], script) -> None:  # noqa: ANN001
    require_public_resolution(bind)
    bound_lock_waits(bind)
    fence = script.get_revision(FENCE).module
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    matrix = script.get_revision(MATRIX).module
    drift = role_definition_problems(bind)
    if drift:
        raise refuse("roles differ from the approved definition: " + matrix.report(drift))
    script.get_revision(READER).module.check_privileges(
        bind, matrix, matrix.PHASE1_API_GRANTS + matrix.R2_GRANTS + fence.METADATA_GRANTS
    )
    keys = script.get_revision(PARENT).module
    if PROVISION_GROUP not in keys.existing_roles(bind):
        raise refuse(f"role {PROVISION_GROUP} not found; run the role bootstrap")
    keys.check_provisioning(bind, matrix, keys.PROVISION_GRANTS, granted=True)
    # The predecessors' own checks, not a second matrix: the global key uniqueness of 0011 and the key guard of 0012.
    drifted = rollout_readiness.unique_key_problems(bind) + rollout_readiness.guard_problems(bind, KEY_GUARDS)
    if drifted:
        raise refuse("a predecessor revision drifted: " + ", ".join(str(problem) for problem in drifted))
    installed = bind.execute(
        sa.text("SELECT prosrc FROM pg_proc WHERE oid = to_regprocedure('public.fn_jobs_guard_delete()')")
    ).scalar_one_or_none()
    if installed != jobs_delete_function(script, held=False).split("$guard$")[1]:
        raise refuse("fn_jobs_guard_delete is not the body of revision 0010")
    if connected_managers(bind):
        raise refuse("Managers without the fence may be running: gpm_manager_app is connected")


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    run_preflight(bind, script.get_heads(), script)

    for column in (
        sa.Column("security_hold", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("security_hold_at", postgresql.TIMESTAMP(timezone=True, precision=6)),
        sa.Column("security_hold_version", sa.BigInteger(), nullable=False, server_default="0"),
    ):
        op.add_column(TABLE, column)
    for name, condition in CHECKS:
        op.create_check_constraint(name, TABLE, condition)
    op.execute(FUNCTION)
    op.execute(f"REVOKE ALL ON FUNCTION public.{FUNCTION_NAME}() FROM PUBLIC")
    op.execute(
        f"CREATE TRIGGER {TRIGGER} BEFORE INSERT OR UPDATE ON public.{TABLE} "
        f"FOR EACH ROW EXECUTE FUNCTION public.{FUNCTION_NAME}()"
    )
    op.execute(jobs_delete_function(script, held=True))
    for group, privilege, table, columns in MANAGER_GRANTS + PROVISION_GRANTS:
        op.execute(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {group}")

    # Last statements before the revision can commit.
    matrix = script.get_revision(MATRIX).module
    script.get_revision(READER).module.check_privileges(
        bind, matrix, matrix.PHASE1_API_GRANTS + matrix.R2_GRANTS + METADATA_GRANTS
    )
    keys = script.get_revision(PARENT).module
    keys.check_provisioning(bind, matrix, keys.PROVISION_GRANTS + PROVISION_GRANTS, granted=True)


def run_downgrade_guard(bind: sa.engine.Connection, script) -> None:  # noqa: ANN001
    """Lock the Workers, then refuse to drop a hold record.

    The ``ACCESS EXCLUSIVE`` lock lasts until the surrounding transaction ends, so the drops run behind it.
    """
    # A stronger level keeps the snapshot of Alembic's own reads, which would hide a hold set while the table lock is
    # awaited; the drop below would then destroy it.
    isolation = bind.execute(sa.text("SELECT current_setting('transaction_isolation')")).scalar_one()
    if isolation != "read committed":
        raise refuse(f"downgrade needs READ COMMITTED, the session runs {isolation!r}")
    require_public_resolution(bind)
    bound_lock_waits(bind)
    bind.execute(sa.text(f"LOCK TABLE public.{TABLE} IN ACCESS EXCLUSIVE MODE"))
    # A fenced Manager reads the columns about to be dropped; one connected now would fail on them or, worse, go on
    # with a stale view. Like the upgrade check this reads ``pg_stat_activity`` once and serializes nothing.
    if connected_managers(bind):
        raise refuse("fenced Managers may be running: gpm_manager_app is connected")
    recorded = bind.execute(sa.text("SELECT count(*) FROM public.workers WHERE security_hold_version > 0")).scalar_one()
    if recorded:
        raise refuse(f"{recorded} Worker(s) carry a security hold record, which lift on HOLD cannot remove")


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade; offline SQL is refused")
    script = op.get_context().script
    run_downgrade_guard(op.get_bind(), script)  # locks the Workers; the drops below run in the same transaction
    for group, privilege, table, columns in reversed(MANAGER_GRANTS + PROVISION_GRANTS):
        op.execute(f"REVOKE {privilege} ({', '.join(columns)}) ON public.{table} FROM {group}")
    op.execute(jobs_delete_function(script, held=False))
    op.execute(f"DROP TRIGGER {TRIGGER} ON public.{TABLE}")
    op.execute(f"DROP FUNCTION public.{FUNCTION_NAME}()")
    for name, _ in reversed(CHECKS):
        op.drop_constraint(name, TABLE, type_="check")
    for column in reversed(COLUMNS):
        op.drop_column(TABLE, column)
