"""One public key is registered once: global ``UNIQUE`` on ``worker_public_keys.public_key_raw``.

Authorization: TV1 ``KL-D04-UNIQUE-01`` in ``DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-02`` (PR #167 comment 7429321476).
The constraint covers every Worker and retired rows. No table, role or grant changes.

Preconditions, all fail closed: a live ``READ COMMITTED`` session, exact parent revision, one approved head and no
reused key. The check runs under the table lock that adds the constraint, so an uncommitted insert is waited for and
then seen. Existing rows are never edited or deleted: a reused key is for the operator to resolve, and the refusal
names the ``key_id`` values, never key bytes.

Downgrade drops the constraint only; it keeps every row, and a later upgrade checks them again.

Revision ID: 0011_worker_key_raw_unique
Revises: 0010_settlement_fence
Create Date: 2026-12-05
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import context, op

revision: str = "0011_worker_key_raw_unique"
down_revision: Union[str, None] = "0010_settlement_fence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0010_settlement_fence"
# A later revision adds its exact id here; no descendant is accepted automatically.
APPROVED_HEADS = (revision, "0012_key_provisioning_grants", "0013_worker_security_hold")
TABLE = "worker_public_keys"
CONSTRAINT = "uq_worker_public_keys_raw"
NAMED_KEY_IDS = 20


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"Unique worker key refused: {message}. The revision is rolled back as a whole; nothing was changed")


def run_preflight(bind: sa.engine.Connection, heads: Sequence[str]) -> None:
    isolation = bind.execute(sa.text("SELECT current_setting('transaction_isolation')")).scalar_one()
    if isolation != "read committed":
        # A fixed snapshot would miss a key committed while the table lock is awaited.
        raise refuse(f"upgrade needs READ COMMITTED, the session runs {isolation!r}")
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    bind.execute(sa.text(f"LOCK TABLE public.{TABLE} IN ACCESS EXCLUSIVE MODE"))
    reused = bind.execute(
        sa.text(
            f"SELECT key_id FROM public.{TABLE} WHERE public_key_raw IN "
            f"(SELECT public_key_raw FROM public.{TABLE} GROUP BY public_key_raw HAVING count(*) > 1) ORDER BY key_id"
        )
    ).scalars().all()
    if reused:
        named = ", ".join(str(key_id) for key_id in reused[:NAMED_KEY_IDS])
        more = len(reused) - NAMED_KEY_IDS
        suffix = f" and {more} more" if more > 0 else ""
        raise refuse(f"{len(reused)} rows hold a reused public key, key_id {named}{suffix}")


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    run_preflight(op.get_bind(), op.get_context().script.get_heads())
    op.create_unique_constraint(CONSTRAINT, TABLE, ["public_key_raw"], schema="public")


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade; offline SQL is refused")
    op.drop_constraint(CONSTRAINT, TABLE, schema="public", type_="unique")
