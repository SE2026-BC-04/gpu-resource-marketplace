"""B-DIS-SCHEMA: the original ``disputes`` and ``retention_exceptions`` tables, the final correction constraints,
their guards and the scoped runtime privileges.

Authorization: Phase 3 MVP delivery ``B-DIS-SCHEMA`` (issue #189, TV2 scope; legacy IDs ``B01B`` and ``B01C``), prepared
as conditional work while the ``B-BASE`` prerequisite (Draft #111) is open. The grant matrix below was decided by the
TV2 owner: no new role (``gpm_adjudicator_app`` and the other Phase 3 identities stay unapproved), the API files and
reads Disputes, the Manager writes retention exceptions only. Applying this revision to a deployment is not authorized.

What it adds (``docs/design/database-design.md`` 9.2 tables 14 and 17, 9.3, 9.4):

* ``disputes``: one Client filing per accepted receipt. ``filed_at`` defaults to ``clock_timestamp()``; the filing
  transaction takes the Job lock first (``TX-OPEN-DISPUTE``), so the window ``[terminal_at, terminal_at + 7 days)`` is
  decided there and not by a same-row CHECK. The API holds no privilege on ``filed_at``.
* ``retention_exceptions``: the durable hold record of an OPEN Dispute; due times live in ``disputes.next_retry_at``.
* ``job_reputation_contributions``: the transitional CHECK of ``P2B-DEC-01`` is replaced by the final correction CHECK
  and the composite foreign key ``(job_id, corrected_by_dispute_id) -> disputes (job_id, id)``, ``NO ACTION``.
  Revision ``0006`` could not hold a correction; an existing row that names a Dispute refuses this revision and is never
  repaired.

Guards (``SECURITY INVOKER``, ``search_path = pg_catalog``, no table read, so no privilege is needed to run them):

* ``trg_disputes_guard_update``: identity and filing time never change, a RESOLVED Dispute never changes.
* ``trg_disputes_guard_delete``: an OPEN Dispute is never deleted, whoever deletes it. Because the Job FK cascades, this
  also refuses ``DELETE FROM jobs`` (the purge, an owner or a superuser) for a Job with an OPEN Dispute: the hold has no
  maximum. The delete guard of ``jobs`` and the Phase 2 probe pins are left untouched.
* ``trg_retention_exceptions_guard_update``: identity and clocks never change, a CLOSED exception never changes.

Runtime privileges (``RUNTIME_GRANTS``): the API ``INSERT`` on four Dispute columns and ``SELECT`` on the ten it may
show; the Manager ``SELECT``, ``INSERT`` and the progress ``UPDATE`` columns of ``retention_exceptions``. Nobody gets
``DELETE``, resolution columns, ``next_retry_at``, the protected reference or anything on the purge group. Resolution,
correction and the scoped comparison belong to the later, separately authorized ``B-DIS`` and ``C-COMPARE`` work.

Rollout readiness: the Phase 2 pin and matrix stay as they are. ``rollout_readiness`` accepts this revision as an
approved descendant and then expects ``RUNTIME_GRANTS`` in addition.

Preconditions, all fail closed: ``search_path`` resolving to schema ``public``, exact parent revision, one approved head,
approved roles, the exact runtime, provisioning, recovery and purge privileges, the guards, key uniqueness and fence
columns the earlier revisions leave behind, neither new table nor guard function present, and no contribution that
already names a Dispute. Privileges, guards and the constraints of this revision are read back before commit.

Downgrade refuses while either table holds a row (those rows are evidence and holds; there is no override), locks both
tables first, then restores the transitional CHECK, drops the foreign key, the guards and the tables and revokes the
grants. Reverting this file in Git does not undo an applied revision.

Revision ID: 0016_dispute_schema
Revises: 0015_job_purge
Create Date: 2026-12-09
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

from gpu_marketplace.common import rollout_readiness
from gpu_marketplace.common.db_roles import role_definition_problems

revision: str = "0016_dispute_schema"
down_revision: Union[str, None] = "0015_job_purge"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0015_job_purge"
RECOVERY = "0014_gate_b_recovery"
HOLD = "0013_worker_security_hold"
KEYS = "0012_key_provisioning_grants"
READER = "0008_manager_revision_read"
MATRIX = "0007_phase2b_r2_grants"
# A later revision adds its exact id here; no descendant is accepted automatically.
APPROVED_HEADS = (revision, "0017_admin_aggregate_grants", "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")

UUID = postgresql.UUID(as_uuid=True)
TIMESTAMPTZ = postgresql.TIMESTAMP(timezone=True, precision=6)
NEW_UUID = sa.text("gen_random_uuid()")
NOW = sa.text("clock_timestamp()")

API_GROUP = "gpm_api_rw"
MANAGER_GROUP = "gpm_manager_rw"
TABLES = ("disputes", "retention_exceptions")
FUNCTIONS = ("fn_disputes_guard_update", "fn_disputes_guard_delete", "fn_retention_exceptions_guard_update")
TRANSITIONAL_CHECK = "ck_job_reputation_contributions_phase2_no_correction"
FINAL_CHECK = "ck_job_reputation_contributions_correction"
VERSION_CHECK = "ck_job_reputation_contributions_correction_version"
CORRECTION_FK = "fk_job_reputation_contributions_dispute"
DEFAULT_LOCK_TIMEOUT = "10s"  # the value of revisions 0006, 0009 and 0015

# (group, privilege, table, columns): what this revision adds to the runtime roles, in the shape of revision 0007.
RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = (
    (API_GROUP, "INSERT", "disputes", ("job_id", "signed_result_id", "client_id", "reason")),
    (
        API_GROUP,
        "SELECT",
        "disputes",
        (
            "id",
            "job_id",
            "signed_result_id",
            "client_id",
            "reason",
            "status",
            "decision",
            "filed_at",
            "resolved_at",
            "decision_reason",
        ),
    ),
    (
        MANAGER_GROUP,
        "SELECT",
        "retention_exceptions",
        (
            "job_id",
            "dispute_id",
            "status",
            "reason_code",
            "detected_at",
            "warning_due_at",
            "warning_raised_at",
            "critical_due_at",
            "critical_raised_at",
            "last_retry_at",
            "resolved_at",
            "closed_at",
        ),
    ),
    (
        MANAGER_GROUP,
        "INSERT",
        "retention_exceptions",
        ("job_id", "dispute_id", "reason_code", "detected_at", "warning_due_at", "critical_due_at"),
    ),
    (
        MANAGER_GROUP,
        "UPDATE",
        "retention_exceptions",
        ("status", "warning_raised_at", "critical_raised_at", "last_retry_at", "resolved_at", "closed_at"),
    ),
)

FINAL_CHECK_SQL = (
    "(correction_version = 0 AND corrected_by_dispute_id IS NULL AND effective_category = initial_category) "
    "OR (correction_version = 1 AND corrected_by_dispute_id IS NOT NULL)"
)
TRANSITIONAL_CHECK_SQL = "correction_version = 0 AND corrected_by_dispute_id IS NULL AND effective_category = initial_category"


def _guard(name: str, body: str) -> str:
    return f"""
CREATE FUNCTION public.{name}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $dispute$
BEGIN
{body}
END;
$dispute$
"""


def _refuse_sql(code: str, trigger: str) -> str:
    return (
        f"        RAISE EXCEPTION '{code}'\n"
        f"            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = '{trigger}';"
    )


DISPUTE_UPDATE_BODY = f"""    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.job_id IS DISTINCT FROM OLD.job_id
       OR NEW.signed_result_id IS DISTINCT FROM OLD.signed_result_id OR NEW.client_id IS DISTINCT FROM OLD.client_id
       OR NEW.reason IS DISTINCT FROM OLD.reason OR NEW.filed_at IS DISTINCT FROM OLD.filed_at THEN
{_refuse_sql("dispute_identity_immutable", "trg_disputes_guard_update")}
    END IF;
    IF OLD.status = 'RESOLVED' AND NEW IS DISTINCT FROM OLD THEN
{_refuse_sql("dispute_resolved_immutable", "trg_disputes_guard_update")}
    END IF;
    RETURN NEW;"""

DISPUTE_DELETE_BODY = f"""    IF OLD.status = 'OPEN' THEN
{_refuse_sql("dispute_delete_open", "trg_disputes_guard_delete")}
    END IF;
    RETURN OLD;"""

EXCEPTION_UPDATE_BODY = f"""    IF NEW.job_id IS DISTINCT FROM OLD.job_id OR NEW.dispute_id IS DISTINCT FROM OLD.dispute_id
       OR NEW.reason_code IS DISTINCT FROM OLD.reason_code OR NEW.detected_at IS DISTINCT FROM OLD.detected_at
       OR NEW.warning_due_at IS DISTINCT FROM OLD.warning_due_at
       OR NEW.critical_due_at IS DISTINCT FROM OLD.critical_due_at THEN
{_refuse_sql("retention_exception_identity_immutable", "trg_retention_exceptions_guard_update")}
    END IF;
    IF OLD.status = 'CLOSED' AND NEW IS DISTINCT FROM OLD THEN
{_refuse_sql("retention_exception_closed_immutable", "trg_retention_exceptions_guard_update")}
    END IF;
    RETURN NEW;"""

GUARD_FUNCTIONS = (
    ("fn_disputes_guard_update", DISPUTE_UPDATE_BODY),
    ("fn_disputes_guard_delete", DISPUTE_DELETE_BODY),
    ("fn_retention_exceptions_guard_update", EXCEPTION_UPDATE_BODY),
)
# (table, trigger, function, event)
GUARD_TRIGGERS = (
    ("disputes", "trg_disputes_guard_update", "fn_disputes_guard_update", "BEFORE UPDATE"),
    ("disputes", "trg_disputes_guard_delete", "fn_disputes_guard_delete", "BEFORE DELETE"),
    ("retention_exceptions", "trg_retention_exceptions_guard_update", "fn_retention_exceptions_guard_update", "BEFORE UPDATE"),
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"Dispute schema refused: {message}. The revision is rolled back as a whole; nothing was changed")


def base_grants(script, matrix) -> tuple:  # noqa: ANN001 (alembic ScriptDirectory, revision module)
    """The runtime matrix this revision starts from: Phase 1, Phase 2 R2, the metadata read and the hold columns."""
    hold = script.get_revision(HOLD).module
    return matrix.PHASE1_API_GRANTS + matrix.R2_GRANTS + hold.METADATA_GRANTS


def predecessor_findings(bind: sa.engine.Connection, script) -> list[str]:  # noqa: ANN001
    """What revisions 0003 to 0015 leave behind, against the same pins the Phase 2 probe uses. Read-only."""
    matrix = script.get_revision(MATRIX).module
    found: list[str] = []
    drift = role_definition_problems(bind)
    if drift:
        found.append("roles differ from the approved definition: " + matrix.report(drift))
    recovery = script.get_revision(RECOVERY).module
    found += recovery.recovery_problems(bind)
    found += [
        str(problem)
        for problem in rollout_readiness.guard_problems(bind)
        + rollout_readiness.unique_key_problems(bind)
        + rollout_readiness.hold_problems(bind)
    ]
    return found


def run_preflight(bind: sa.engine.Connection, heads: Sequence[str], script) -> None:  # noqa: ANN001
    purge = script.get_revision(PARENT).module
    purge.require_public_resolution(bind)
    purge.bound_lock_waits(bind)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    matrix = script.get_revision(MATRIX).module
    drift = role_definition_problems(bind)
    if drift:
        raise refuse("roles differ from the approved definition: " + matrix.report(drift))
    present = [
        name
        for name in TABLES
        if bind.execute(sa.text("SELECT to_regclass(:n) IS NOT NULL"), {"n": f"public.{name}"}).scalar_one()
    ]
    present += [
        name
        for name in FUNCTIONS
        if bind.execute(sa.text("SELECT to_regprocedure(:n) IS NOT NULL"), {"n": f"public.{name}()"}).scalar_one()
    ]
    if present:
        raise refuse(f"{', '.join(present)} already exists")
    script.get_revision(READER).module.check_privileges(bind, matrix, base_grants(script, matrix))
    keys = script.get_revision(KEYS).module
    hold = script.get_revision(HOLD).module
    keys.check_provisioning(bind, matrix, keys.PROVISION_GRANTS + hold.PROVISION_GRANTS, granted=True)
    drifted = predecessor_findings(bind, script)
    if drifted:
        raise refuse("a predecessor revision drifted: " + matrix.report(drifted))
    held = purge.purge_problems(bind, script, granted=True)
    if held:
        raise refuse("purge roles differ from the matrix of revision 0015: " + matrix.report(held))
    cited = bind.execute(
        sa.text(
            "SELECT count(*) FROM public.job_reputation_contributions "
            "WHERE corrected_by_dispute_id IS NOT NULL OR correction_version <> 0"
        )
    ).scalar_one()
    if cited:
        raise refuse(f"{cited} contribution row(s) already hold a correction; historical reputation is never repaired")


def create_tables() -> None:
    op.create_table(
        "disputes",
        sa.Column("id", UUID, nullable=False, server_default=NEW_UUID),
        sa.Column("job_id", UUID, nullable=False),
        sa.Column("signed_result_id", UUID, nullable=False),
        sa.Column("client_id", UUID, nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(8), nullable=False, server_default=sa.text("'OPEN'")),
        sa.Column("decision", sa.String(8), nullable=True),
        sa.Column("filed_at", TIMESTAMPTZ, nullable=False, server_default=NOW),
        sa.Column("resolved_at", TIMESTAMPTZ, nullable=True),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.Column("next_retry_at", TIMESTAMPTZ, nullable=True),
        sa.Column("resolution_attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.PrimaryKeyConstraint("id", name="pk_disputes"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], name="fk_disputes_job_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["job_id", "signed_result_id"],
            ["signed_results.job_id", "signed_results.result_id"],
            name="fk_disputes_signed_result",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["job_id", "client_id"], ["jobs.id", "jobs.client_id"], name="fk_disputes_job_client", ondelete="CASCADE"
        ),
        sa.UniqueConstraint("job_id", name="uq_disputes_job_id"),
        sa.UniqueConstraint("job_id", "id", name="uq_disputes_job_id_id"),
        sa.CheckConstraint("status IN ('OPEN','RESOLVED')", name="ck_disputes_status"),
        sa.CheckConstraint("decision IS NULL OR decision IN ('UPHELD','REJECTED')", name="ck_disputes_decision"),
        sa.CheckConstraint(
            "COALESCE((status = 'OPEN' AND decision IS NULL AND resolved_at IS NULL) "
            "OR (status = 'RESOLVED' AND decision IS NOT NULL AND resolved_at IS NOT NULL), false)",
            name="ck_disputes_state",
        ),
        sa.CheckConstraint("resolution_attempts >= 0", name="ck_disputes_resolution_attempts"),
    )
    op.create_index(
        "ix_disputes_open_retry", "disputes", ["next_retry_at", "id"], postgresql_where=sa.text("status = 'OPEN'")
    )
    op.create_table(
        "retention_exceptions",
        sa.Column("job_id", UUID, nullable=False),
        sa.Column("dispute_id", UUID, nullable=False),
        sa.Column("status", sa.String(8), nullable=False, server_default=sa.text("'OPEN'")),
        sa.Column("reason_code", sa.String(48), nullable=False),
        sa.Column("detected_at", TIMESTAMPTZ, nullable=False, server_default=NOW),
        sa.Column("warning_due_at", TIMESTAMPTZ, nullable=False),
        sa.Column("warning_raised_at", TIMESTAMPTZ, nullable=True),
        sa.Column("critical_due_at", TIMESTAMPTZ, nullable=False),
        sa.Column("critical_raised_at", TIMESTAMPTZ, nullable=True),
        sa.Column("last_retry_at", TIMESTAMPTZ, nullable=True),
        sa.Column("resolved_at", TIMESTAMPTZ, nullable=True),
        sa.Column("closed_at", TIMESTAMPTZ, nullable=True),
        sa.PrimaryKeyConstraint("job_id", name="pk_retention_exceptions"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], name="fk_retention_exceptions_job_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["job_id", "dispute_id"],
            ["disputes.job_id", "disputes.id"],
            name="fk_retention_exceptions_dispute",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("dispute_id", name="uq_retention_exceptions_dispute_id"),
        sa.CheckConstraint("status IN ('OPEN','CLOSED')", name="ck_retention_exceptions_status"),
        sa.CheckConstraint("reason_code = 'UNRESOLVED_DISPUTE'", name="ck_retention_exceptions_reason_code"),
        sa.CheckConstraint(
            "warning_due_at = detected_at + interval '1 hour' AND critical_due_at = detected_at + interval '24 hours'",
            name="ck_retention_exceptions_clocks",
        ),
        sa.CheckConstraint("status = 'OPEN' OR closed_at IS NOT NULL", name="ck_retention_exceptions_closed"),
    )
    op.create_index(
        "ix_retention_exceptions_open_critical",
        "retention_exceptions",
        ["critical_due_at", "job_id"],
        postgresql_where=sa.text("status = 'OPEN'"),
    )


def grant(statement: str, grants=RUNTIME_GRANTS) -> None:  # noqa: ANN001
    for group, privilege, table, columns in grants:
        target = privilege if columns is None else f"{privilege} ({', '.join(columns)})"
        op.execute(statement.format(target=target, table=table, group=group))


def readback(bind: sa.engine.Connection, script) -> None:  # noqa: ANN001
    """Last statements before the revision can commit; anything unexpected rolls the whole revision back."""
    matrix = script.get_revision(MATRIX).module
    script.get_revision(READER).module.check_privileges(bind, matrix, base_grants(script, matrix) + RUNTIME_GRANTS)
    keys = script.get_revision(KEYS).module
    hold = script.get_revision(HOLD).module
    keys.check_provisioning(bind, matrix, keys.PROVISION_GRANTS + hold.PROVISION_GRANTS, granted=True)
    problems = predecessor_findings(bind, script)
    problems += script.get_revision(PARENT).module.purge_problems(bind, script, granted=True)
    problems += [str(problem) for problem in rollout_readiness.dispute_problems(bind)]
    if problems:
        raise refuse("privileges or guards differ from the matrix: " + matrix.report(problems))


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    run_preflight(bind, script.get_heads(), script)

    create_tables()
    for name, body in GUARD_FUNCTIONS:
        op.execute(_guard(name, body))
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC")
    for table, trigger, function, event in GUARD_TRIGGERS:
        op.execute(
            f"CREATE TRIGGER {trigger} {event} ON public.{table} FOR EACH ROW EXECUTE FUNCTION public.{function}()"
        )

    op.drop_constraint(TRANSITIONAL_CHECK, "job_reputation_contributions", type_="check")
    op.create_check_constraint(FINAL_CHECK, "job_reputation_contributions", FINAL_CHECK_SQL)
    op.create_check_constraint(VERSION_CHECK, "job_reputation_contributions", "correction_version IN (0, 1)")
    op.create_foreign_key(
        CORRECTION_FK,
        "job_reputation_contributions",
        "disputes",
        ["job_id", "corrected_by_dispute_id"],
        ["job_id", "id"],
    )

    grant("GRANT {target} ON public.{table} TO {group}")
    readback(bind, script)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    script.get_revision(PARENT).module.require_public_resolution(bind)
    script.get_revision(PARENT).module.bound_lock_waits(bind)
    if bind.execute(sa.text("SELECT current_setting('transaction_isolation')")).scalar_one() != "read committed":
        raise refuse("the downgrade guard needs READ COMMITTED")
    # Fixed order; the drops below run in the same transaction, so a writer cannot lose a row after the check.
    bind.execute(sa.text("LOCK TABLE public.disputes, public.retention_exceptions IN ACCESS EXCLUSIVE MODE"))
    kept = [
        name
        for name in TABLES
        if bind.execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM public.{name})")).scalar_one()  # noqa: S608 (fixed names)
    ]
    if kept:
        raise refuse(f"{', '.join(kept)} still hold rows: they are evidence and holds, and there is no override")

    grant("REVOKE {target} ON public.{table} FROM {group}", tuple(reversed(RUNTIME_GRANTS)))
    op.drop_constraint(CORRECTION_FK, "job_reputation_contributions", type_="foreignkey")
    op.drop_constraint(VERSION_CHECK, "job_reputation_contributions", type_="check")
    op.drop_constraint(FINAL_CHECK, "job_reputation_contributions", type_="check")
    op.create_check_constraint(TRANSITIONAL_CHECK, "job_reputation_contributions", TRANSITIONAL_CHECK_SQL)
    for table, trigger, _, _ in reversed(GUARD_TRIGGERS):
        op.execute(f"DROP TRIGGER {trigger} ON public.{table}")
    for name, _ in reversed(GUARD_FUNCTIONS):
        op.execute(f"DROP FUNCTION public.{name}()")
    op.drop_table("retention_exceptions")
    op.drop_table("disputes")
