"""Add the isolated ACKED-Outbox repair fence (D-19 / B-IF-06R).

This revision is authorized as provider schema only. It does not activate a
repair worker, choose runtime budgets, or alter any execution identity.

Revision ID: 0009_outbox_repair_fence
Revises: 0008_manager_revision_read
"""

from collections.abc import Sequence
from types import ModuleType
from typing import Union

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common.db_roles import role_definition_problems

revision: str = "0009_outbox_repair_fence"
down_revision: Union[str, None] = "0008_manager_revision_read"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0008_manager_revision_read"
APPROVED_HEADS = (revision, "0010_settlement_fence", "0011_worker_key_raw_unique", "0012_key_provisioning_grants", "0013_worker_security_hold", "0014_gate_b_recovery", "0015_job_purge", "0016_dispute_schema", "0017_admin_aggregate_grants", "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
REPAIR_GRANTS = (
    ("gpm_manager_rw", "UPDATE", "execution_outbox", (
        "repair_owner", "repair_lease_until", "repair_version", "repair_count", "repair_next_at"
    )),
)
METADATA_GRANTS = (
    ("gpm_manager_rw", "SELECT", "alembic_version", ("version_num",)),
    *REPAIR_GRANTS,
)
REPAIR_COLUMNS = ("repair_owner", "repair_lease_until", "repair_version", "repair_count", "repair_next_at")
DEFAULT_LOCK_TIMEOUT = "10s"


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"Outbox repair migration refused: {message}. Nothing was changed")


def run_preflight(bind: sa.engine.Connection, heads: Sequence[str], parent: ModuleType, r2: ModuleType) -> None:
    resolves = bind.execute(sa.text(
        "SELECT current_schema() = 'public' AND "
        "to_regclass('alembic_version') IS NOT DISTINCT FROM to_regclass('public.alembic_version')"
    )).scalar_one()
    if not resolves:
        raise refuse("search_path must resolve to schema public")
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"migration graph must have one approved head {APPROVED_HEADS!r}")
    drift = role_definition_problems(bind)
    if drift:
        raise refuse("runtime role definition drift: " + "; ".join(drift))
    parent.check_privileges(bind, r2, r2.PHASE1_API_GRANTS + r2.R2_GRANTS + parent.METADATA_GRANTS)


def check_privileges(bind: sa.engine.Connection, parent: ModuleType, r2: ModuleType) -> None:
    parent.check_privileges(
        bind, r2, r2.PHASE1_API_GRANTS + r2.R2_GRANTS + parent.METADATA_GRANTS + REPAIR_GRANTS
    )


def table_level_problems(
    bind: sa.engine.Connection, r2: ModuleType, grants: Sequence[tuple[str, str, str, tuple[str, ...] | None]]
) -> list[str]:
    members = {r2.API_GROUP: (r2.API_GROUP, r2.API_LOGIN), r2.MANAGER_GROUP: (r2.MANAGER_GROUP, r2.MANAGER_LOGIN)}
    entries = [
        (role, privilege, table)
        for (group, privilege, table), columns in sorted(r2.allowed(grants).items())
        if columns is not None
        for role in members[group]
    ]
    if not entries:
        return []
    roles, privileges, tables = (list(values) for values in zip(*entries))
    rows = bind.execute(sa.text(
        "SELECT e.role, e.privilege, e.name FROM unnest(CAST(:roles AS text[]), "
        "CAST(:privileges AS text[]), CAST(:tables AS text[])) AS e(role, privilege, name) "
        "WHERE has_table_privilege(CAST(e.role AS name), 'public.' || e.name, e.privilege) ORDER BY 1, 3, 2"
    ), {"roles": roles, "privileges": privileges, "tables": tables})
    return [f"{role} holds {privilege} on the whole table {table}" for role, privilege, table in rows]


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision requires live privilege preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    parent = script.get_revision(PARENT).module
    r2 = script.get_revision("0007_phase2b_r2_grants").module
    run_preflight(bind, script.get_heads(), parent, r2)

    op.add_column("execution_outbox", sa.Column("repair_owner", sa.String(128), nullable=True))
    op.add_column("execution_outbox", sa.Column("repair_lease_until", sa.TIMESTAMP(timezone=True), nullable=True))
    op.add_column("execution_outbox", sa.Column("repair_version", sa.BigInteger(), server_default="0", nullable=False))
    op.add_column("execution_outbox", sa.Column("repair_count", sa.Integer(), server_default="0", nullable=False))
    op.add_column("execution_outbox", sa.Column("repair_next_at", sa.TIMESTAMP(timezone=True), nullable=True))
    op.create_check_constraint("ck_execution_outbox_repair_version_nonneg", "execution_outbox", "repair_version >= 0")
    op.create_check_constraint("ck_execution_outbox_repair_count_nonneg", "execution_outbox", "repair_count >= 0")
    op.create_check_constraint(
        "ck_execution_outbox_repair_lease_pair", "execution_outbox",
        "(repair_owner IS NULL) = (repair_lease_until IS NULL)"
    )
    op.create_check_constraint(
        "ck_execution_outbox_repair_state_lease", "execution_outbox",
        "repair_owner IS NULL OR state = 'ACKED'"
    )
    op.execute("""
        CREATE FUNCTION public.fn_execution_outbox_repair_guard() RETURNS trigger
        LANGUAGE plpgsql VOLATILE PARALLEL UNSAFE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $repair$
        DECLARE
            old_base jsonb := to_jsonb(OLD) - ARRAY['repair_owner','repair_lease_until','repair_version','repair_count','repair_next_at','updated_at'];
            new_base jsonb := to_jsonb(NEW) - ARRAY['repair_owner','repair_lease_until','repair_version','repair_count','repair_next_at','updated_at'];
        BEGIN
            IF NEW.repair_owner IS NOT DISTINCT FROM OLD.repair_owner
               AND NEW.repair_lease_until IS NOT DISTINCT FROM OLD.repair_lease_until
               AND NEW.repair_version IS NOT DISTINCT FROM OLD.repair_version
               AND NEW.repair_count IS NOT DISTINCT FROM OLD.repair_count
               AND NEW.repair_next_at IS NOT DISTINCT FROM OLD.repair_next_at THEN
                RETURN NEW;
            END IF;
            IF OLD.state <> 'ACKED' OR old_base IS DISTINCT FROM new_base THEN
                RAISE EXCEPTION 'execution outbox repair update refused'
                    USING ERRCODE = '23514', CONSTRAINT = 'ck_execution_outbox_repair_only';
            END IF;
            IF NEW.repair_owner IS NOT NULL THEN
                IF NEW.repair_version <> OLD.repair_version + 1
                   OR NEW.repair_count <> OLD.repair_count + 1
                   OR NEW.repair_owner = ''
                   OR NEW.repair_lease_until <= clock_timestamp()
                   OR NEW.repair_next_at IS DISTINCT FROM OLD.repair_next_at
                   OR (OLD.repair_owner IS NOT NULL AND OLD.repair_lease_until > clock_timestamp()) THEN
                    RAISE EXCEPTION 'execution outbox repair claim refused'
                        USING ERRCODE = '23514', CONSTRAINT = 'ck_execution_outbox_repair_only';
                END IF;
            ELSE
                IF OLD.repair_owner IS NULL OR NEW.repair_version <> OLD.repair_version
                   OR NEW.repair_count <> OLD.repair_count THEN
                    RAISE EXCEPTION 'execution outbox repair finish refused'
                        USING ERRCODE = '23514', CONSTRAINT = 'ck_execution_outbox_repair_only';
                END IF;
            END IF;
            RETURN NEW;
        END
        $repair$
    """)
    op.execute("""
        CREATE TRIGGER trg_execution_outbox_repair_guard
        BEFORE UPDATE ON public.execution_outbox
        FOR EACH ROW EXECUTE FUNCTION public.fn_execution_outbox_repair_guard()
    """)
    op.execute("REVOKE ALL ON FUNCTION public.fn_execution_outbox_repair_guard() FROM PUBLIC")
    op.execute("GRANT UPDATE (repair_owner, repair_lease_until, repair_version, repair_count, repair_next_at) "
               "ON public.execution_outbox TO gpm_manager_rw")
    check_privileges(bind, parent, r2)


def run_downgrade_guard(bind: sa.engine.Connection) -> None:
    """Lock the Outbox, then refuse to drop durable repair state.

    The ACCESS EXCLUSIVE lock is taken before the check and lasts until the surrounding transaction ends, so no
    repair claim can commit between the check and the drops in ``downgrade()``. The check after the lock sees a
    writer that committed while it waited only at READ COMMITTED (see ``require_read_committed`` in revision
    ``0006``), so any other level is refused before a lock is requested.
    """
    isolation = bind.execute(sa.text("SELECT current_setting('transaction_isolation')")).scalar_one()
    if isolation != "read committed":
        raise refuse(f"downgrade needs READ COMMITTED, the transaction isolation level is {isolation!r}")
    resolves = bind.execute(sa.text(
        "SELECT current_schema() = 'public' AND "
        "to_regclass('alembic_version') IS NOT DISTINCT FROM to_regclass('public.alembic_version') AND "
        "to_regclass('execution_outbox') IS NOT DISTINCT FROM to_regclass('public.execution_outbox')"
    )).scalar_one()
    if not resolves:
        raise refuse("search_path must resolve to schema public")
    if bind.execute(sa.text("SELECT current_setting('lock_timeout')")).scalar_one() == "0":
        bind.execute(sa.text(f"SET LOCAL lock_timeout = '{DEFAULT_LOCK_TIMEOUT}'"))
    bind.execute(sa.text("LOCK TABLE public.execution_outbox IN ACCESS EXCLUSIVE MODE"))
    active = bind.execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM public.execution_outbox WHERE repair_owner IS NOT NULL "
        "OR repair_lease_until IS NOT NULL OR repair_version <> 0 OR repair_count <> 0 OR repair_next_at IS NOT NULL)"
    )).scalar_one()
    if active:
        raise refuse("repair fence has durable state")


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision requires live ownership preflight; offline SQL is refused")
    run_downgrade_guard(op.get_bind())  # locks the Outbox; the drops below run in the same transaction
    op.execute("REVOKE UPDATE (repair_owner, repair_lease_until, repair_version, repair_count, repair_next_at) "
               "ON public.execution_outbox FROM gpm_manager_rw")
    op.execute("DROP TRIGGER trg_execution_outbox_repair_guard ON public.execution_outbox")
    op.execute("DROP FUNCTION public.fn_execution_outbox_repair_guard()")
    for name in ("ck_execution_outbox_repair_state_lease", "ck_execution_outbox_repair_lease_pair",
                 "ck_execution_outbox_repair_count_nonneg", "ck_execution_outbox_repair_version_nonneg"):
        op.drop_constraint(name, "execution_outbox", type_="check")
    for column in reversed(REPAIR_COLUMNS):
        op.drop_column("execution_outbox", column)
