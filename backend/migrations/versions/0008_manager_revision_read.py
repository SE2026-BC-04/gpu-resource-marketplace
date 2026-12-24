"""Let the Manager group read ``public.alembic_version.version_num`` (P2B-MIG-05 startup preflight).

Authorization: TV1 ``DEC-P2B-MIG05-01`` Q1 (PR #127 comment 7356637252). The only change is one column grant to
``gpm_manager_rw``, so that a Manager running as ``gpm_manager_app`` can verify the applied revision without owner
or migration credentials. Nothing is granted to the API roles, to PUBLIC or to a login role, and nothing may be
written. Applying this file to any database is not authorized by that decision.

The approved matrix stays one lineage: revision 0007 is not edited, ``METADATA_GRANTS`` is the whole delta, and its
read-only ``run_privilege_check`` is reused over the 0007 matrix plus that delta. That check compares effective
privileges column by column, so ``table_level_problems`` adds the case it cannot see: a whole-table privilege where
the matrix names columns only. Fail closed: the revision needs exactly 0007 as the current revision, an approved
head (``APPROVED_HEADS``), schema ``public``, the approved runtime roles and effective privileges equal to the 0007
matrix before it grants, and equal to the extended matrix before it can commit. A later revision that descends from
the D-19 descendant extends ``APPROVED_HEADS`` in its reviewed change; any other head is refused.

Downgrade revokes only this grant.

Revision ID: 0008_manager_revision_read
Revises: 0007_phase2b_r2_grants
Create Date: 2026-12-03
"""

from collections.abc import Sequence
from types import ModuleType
from typing import Union

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common.db_roles import role_definition_problems

revision: str = "0008_manager_revision_read"
down_revision: Union[str, None] = "0007_phase2b_r2_grants"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0007_phase2b_r2_grants"
# The graphs this revision may run in, named by their single head.
APPROVED_HEADS = (revision, "0009_outbox_repair_fence", "0010_settlement_fence", "0011_worker_key_raw_unique", "0012_key_provisioning_grants", "0013_worker_security_hold", "0014_gate_b_recovery", "0015_job_purge", "0016_dispute_schema", "0017_admin_aggregate_grants", "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
# The delta to the 0007 matrix, in its shape: (group, privilege, table, columns).
METADATA_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = (
    ("gpm_manager_rw", "SELECT", "alembic_version", ("version_num",)),
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"Manager revision read refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


def table_level_problems(
    bind: sa.engine.Connection, r2: ModuleType, grants: Sequence[tuple[str, str, str, tuple[str, ...] | None]]
) -> list[str]:
    """Runtime roles that hold, on the whole table, a privilege ``grants`` allows on named columns only. Read-only.

    The effective privilege is asked, so a grant to PUBLIC or one that is inherited counts too. While the named
    columns are all the table has, only this question tells the two apart; a later column would be covered silently.
    """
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
    rows = bind.execute(
        sa.text(
            "SELECT e.role, e.privilege, e.name "
            "FROM unnest(CAST(:roles AS text[]), CAST(:privileges AS text[]), CAST(:tables AS text[])) "
            "AS e(role, privilege, name) "
            "WHERE has_table_privilege(CAST(e.role AS name), 'public.' || e.name, e.privilege) ORDER BY 1, 3, 2"
        ),
        {"roles": roles, "privileges": privileges, "tables": tables},
    )
    return [f"{role} holds {privilege} on the whole table {table}" for role, privilege, table in rows]


def check_privileges(
    bind: sa.engine.Connection, r2: ModuleType, grants: Sequence[tuple[str, str, str, tuple[str, ...] | None]]
) -> None:
    """Effective privileges equal ``grants``, column by column and never wider than the columns. Read-only."""
    r2.run_privilege_check(bind, grants)
    widened = table_level_problems(bind, r2, grants)
    if widened:
        raise refuse("column privileges are held on whole tables: " + r2.report(widened))


def run_preflight(bind: sa.engine.Connection, heads: Sequence[str], r2: ModuleType) -> None:
    """Fail closed, before the grant, when the database is not what this revision was written for."""
    resolves = bind.execute(
        sa.text(
            "SELECT current_schema() = 'public' "
            "AND to_regclass('alembic_version') IS NOT DISTINCT FROM to_regclass('public.alembic_version')"
        )
    ).scalar_one()
    if not resolves:
        raise refuse("search_path must resolve to schema public")
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(
            f"the migration graph must have exactly one approved head {list(APPROVED_HEADS)!r}, "
            f"found {sorted(heads)!r}"
        )
    drift = role_definition_problems(bind)
    if drift:
        raise refuse("runtime roles differ from the approved definition: " + r2.report(drift))
    check_privileges(bind, r2, r2.PHASE1_API_GRANTS + r2.R2_GRANTS)


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    r2 = script.get_revision(PARENT).module
    run_preflight(bind, script.get_heads(), r2)

    for group, privilege, table, columns in METADATA_GRANTS:
        op.execute(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {group}")

    # Last statement before the revision can commit.
    check_privileges(bind, r2, r2.PHASE1_API_GRANTS + r2.R2_GRANTS + METADATA_GRANTS)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade; offline SQL is refused")
    for group, privilege, table, columns in reversed(METADATA_GRANTS):
        op.execute(f"REVOKE {privilege} ({', '.join(columns)}) ON public.{table} FROM {group}")
