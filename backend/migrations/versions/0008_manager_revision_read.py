"""Let the Manager group read ``public.alembic_version.version_num`` (P2B-MIG-05 startup preflight).

Authorization: TV1 ``DEC-P2B-MIG05-01`` Q1 (PR #127 comment 7356637252). The only change is one column grant to
``gpm_manager_rw``, so that a Manager running as ``gpm_manager_app`` can verify the applied revision without owner
or migration credentials. Nothing is granted to the API roles, to PUBLIC or to a login role, and nothing may be
written. Applying this file to any database is not authorized by that decision.

The approved matrix stays one lineage: revision 0007 is not edited, ``METADATA_GRANTS`` is the whole delta, and its
read-only ``run_privilege_check`` is reused over the 0007 matrix plus that delta. Fail closed: the revision needs
exactly 0007 as the current revision, one head, schema ``public``, the approved runtime roles and effective
privileges equal to the 0007 matrix before it grants, and equal to the extended matrix before it can commit.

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
# The delta to the 0007 matrix, in its shape: (group, privilege, table, columns).
METADATA_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = (
    ("gpm_manager_rw", "SELECT", "alembic_version", ("version_num",)),
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"Manager revision read refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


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
    if len(heads) != 1:
        raise refuse(f"the migration graph must have exactly one head, found {len(heads)} ({', '.join(sorted(heads))})")
    drift = role_definition_problems(bind)
    if drift:
        raise refuse("runtime roles differ from the approved definition: " + r2.report(drift))
    r2.run_privilege_check(bind, r2.PHASE1_API_GRANTS + r2.R2_GRANTS)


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
    r2.run_privilege_check(bind, r2.PHASE1_API_GRANTS + r2.R2_GRANTS + METADATA_GRANTS)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade; offline SQL is refused")
    for group, privilege, table, columns in reversed(METADATA_GRANTS):
        op.execute(f"REVOKE {privilege} ({', '.join(columns)}) ON public.{table} FROM {group}")
