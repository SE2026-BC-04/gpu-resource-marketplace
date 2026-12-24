"""One column read and one count-only view for the API role, so that the Admin Dashboard can count in PostgreSQL.

Authorization: TV1's request on issue #159 (comment 7610765529) after ``0016_dispute_schema`` landed. Applying this
revision to a deployment is not authorized; TV1 approves the landing.

``gpm_api_rw`` gets ``SELECT(job_id)`` on ``signed_results`` and ``SELECT`` on the view
``public.admin_rejected_inbox_count``, which returns one row with the number of ``REJECTED`` Inbox rows. The view runs
with its owner's rights, so the API gets no new privilege on ``result_inbox``: no Inbox row or ``state`` is exposed and
the Manager's candidate reads stay ``42501`` for the API (``P2B-DRT-40``). No function or role is added. Neither grant
is row-scoped: ADMIN authorization and returning counts only stay with the API.

Preconditions, all fail closed: no relation has the view name, exact parent revision, one approved head, and every
role, privilege and guard exactly as ``0016`` leaves them (so a database that already holds a wider read is refused,
not narrowed). Privileges and the view are read back before commit. Downgrade revokes the column and drops the view.

Revision ID: 0017_admin_aggregate_grants
Revises: 0016_dispute_schema
Create Date: 2026-12-11
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common import rollout_readiness
from gpu_marketplace.common.db_roles import role_definition_problems

revision: str = "0017_admin_aggregate_grants"
down_revision: Union[str, None] = "0016_dispute_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0016_dispute_schema"
PURGE = "0015_job_purge"
# A later revision adds its exact id here; no descendant is accepted automatically.
APPROVED_HEADS = (revision, "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")

API_GROUP = "gpm_api_rw"

# (group, privilege, table, columns): what this revision adds to the runtime roles, in the shape of revision 0007.
RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = (
    (API_GROUP, "SELECT", "signed_results", ("job_id",)),
    (API_GROUP, "SELECT", rollout_readiness.ADMIN_VIEW, ("rejected_inbox_results",)),
)

CREATE_VIEW = (
    f"CREATE VIEW public.{rollout_readiness.ADMIN_VIEW} AS "
    "SELECT count(*) AS rejected_inbox_results FROM public.result_inbox WHERE state = 'REJECTED'"
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"Admin aggregate grants refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


def verify(bind: sa.engine.Connection, script, added: tuple) -> None:  # noqa: ANN001
    """The predecessor state of ``0016`` plus ``added`` privileges, judged with the earlier revisions' own checks."""
    parent = script.get_revision(PARENT).module
    matrix = script.get_revision(parent.MATRIX).module
    script.get_revision(parent.READER).module.check_privileges(
        bind, matrix, parent.base_grants(script, matrix) + parent.RUNTIME_GRANTS + added
    )
    keys = script.get_revision(parent.KEYS).module
    hold = script.get_revision(parent.HOLD).module
    keys.check_provisioning(bind, matrix, keys.PROVISION_GRANTS + hold.PROVISION_GRANTS, granted=True)
    problems = parent.predecessor_findings(bind, script)
    problems += script.get_revision(PURGE).module.purge_problems(bind, script, granted=True)
    problems += [str(problem) for problem in rollout_readiness.dispute_problems(bind)]
    if any(grant[2] == rollout_readiness.ADMIN_VIEW for grant in added):
        problems += [str(problem) for problem in rollout_readiness.admin_view_problems(bind)]
    if problems:
        raise refuse("privileges or guards differ from the matrix: " + matrix.report(problems))


def preflight(bind: sa.engine.Connection, script) -> None:  # noqa: ANN001
    purge = script.get_revision(PURGE).module
    purge.require_public_resolution(bind)
    purge.bound_lock_waits(bind)


def grant(statement: str) -> None:
    for group, privilege, table, columns in RUNTIME_GRANTS:
        op.execute(statement.format(target=f"{privilege} ({', '.join(columns)})", table=table, group=group))


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    preflight(bind, script)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    heads = script.get_heads()
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    drift = role_definition_problems(bind)
    if drift:
        matrix = script.get_revision(script.get_revision(PARENT).module.MATRIX).module
        raise refuse("roles differ from the approved definition: " + matrix.report(drift))
    verify(bind, script, ())
    exists = bind.execute(
        sa.text("SELECT to_regclass(:name) IS NOT NULL"), {"name": f"public.{rollout_readiness.ADMIN_VIEW}"}
    ).scalar_one()
    if exists:
        raise refuse(f"{rollout_readiness.ADMIN_VIEW} already exists")

    op.execute(CREATE_VIEW)
    grant("GRANT {target} ON public.{table} TO {group}")
    verify(bind, script, RUNTIME_GRANTS)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    preflight(op.get_bind(), op.get_context().script)
    grant("REVOKE {target} ON public.{table} FROM {group}")
    op.execute(f"DROP VIEW public.{rollout_readiness.ADMIN_VIEW}")
