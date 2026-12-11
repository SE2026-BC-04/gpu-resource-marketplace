"""Two column reads for the API role, so that the Admin Dashboard can count in PostgreSQL.

Authorization: TV1's request on issue #159 (comment 7610765529) after ``0016_dispute_schema`` landed. Applying this
revision to a deployment is not authorized; TV1 approves the landing.

``gpm_api_rw`` gets ``SELECT(job_id)`` on ``signed_results`` and ``SELECT(state)`` on ``result_inbox``, and nothing
else: no table-wide read, no payload, signature or envelope column, no view, function or role. The grant is not
row-scoped: ADMIN authorization and returning counts only stay with the API.

Preconditions, all fail closed: exact parent revision, one approved head, and every role, privilege and guard exactly
as ``0016`` leaves them (so a database that already holds a wider read is refused, not narrowed). Privileges are read
back before commit. Downgrade revokes the two columns.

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
APPROVED_HEADS = (revision, "0018_signed_result_read_grants")

API_GROUP = "gpm_api_rw"

# (group, privilege, table, columns): what this revision adds to the runtime roles, in the shape of revision 0007.
RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = (
    (API_GROUP, "SELECT", "signed_results", ("job_id",)),
    (API_GROUP, "SELECT", "result_inbox", ("state",)),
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

    grant("GRANT {target} ON public.{table} TO {group}")
    verify(bind, script, RUNTIME_GRANTS)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    preflight(op.get_bind(), op.get_context().script)
    grant("REVOKE {target} ON public.{table} FROM {group}")
