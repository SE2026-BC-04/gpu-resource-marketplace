"""The accepted receipt columns for the API role, for ``GET /api/v1/jobs/{job_id}/signed-result``.

Authorization: TV1 DEC-P3-API-ACL-01 ACL-B (issue #189, comment 7619038792): preparation only. Landing needs the
separate security compatibility review. Applying this revision to a deployment is not authorized.

``gpm_api_rw`` additionally gets ``SELECT(payload_jcs_raw, signature_raw, accepted_at)`` on ``signed_results``. No
original envelope, verification metadata, key or write access. A column grant is NOT row isolation: every API session
can read these columns of every row, so ownership, assignment, ADMIN and terminal-status rules live in the same
statement of the API reader.

Preconditions, all fail closed: exact parent revision, one approved head, and every role, privilege and guard exactly
as ``0017`` leaves them. Privileges are read back before commit. Downgrade revokes the three columns.

Revision ID: 0018_signed_result_read_grants
Revises: 0017_admin_aggregate_grants
Create Date: 2026-12-11
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import context, op

revision: str = "0018_signed_result_read_grants"
down_revision: Union[str, None] = "0017_admin_aggregate_grants"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0017_admin_aggregate_grants"
# A later revision adds its exact id here; no descendant is accepted automatically.
APPROVED_HEADS = (revision, "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")

# (group, privilege, table, columns): what this revision adds to the runtime roles, in the shape of revision 0007.
RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = (
    ("gpm_api_rw", "SELECT", "signed_results", ("payload_jcs_raw", "signature_raw", "accepted_at")),
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"Signed Result read grants refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


def grant(statement: str) -> None:
    for group, privilege, table, columns in RUNTIME_GRANTS:
        op.execute(statement.format(target=f"{privilege} ({', '.join(columns)})", table=table, group=group))


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    parent = script.get_revision(PARENT).module
    parent.preflight(bind, script)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    heads = script.get_heads()
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    parent.verify(bind, script, parent.RUNTIME_GRANTS)

    grant("GRANT {target} ON public.{table} TO {group}")
    parent.verify(bind, script, parent.RUNTIME_GRANTS + RUNTIME_GRANTS)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    script.get_revision(PARENT).module.preflight(bind, script)
    grant("REVOKE {target} ON public.{table} FROM {group}")
