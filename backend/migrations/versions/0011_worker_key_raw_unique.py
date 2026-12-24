"""One public key is registered once: global ``UNIQUE`` on ``worker_public_keys.public_key_raw``.

Authorization: TV1 ``KL-D04-UNIQUE-01`` in ``DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-02`` (PR #167 comment 7429321476).
The constraint covers every Worker and retired rows. No table, role or grant changes.

Preconditions, all fail closed: a live ``READ COMMITTED`` session, ``search_path`` resolving to schema ``public``,
exact parent revision, one approved head and no reused key. The check runs under the table lock that adds the
constraint, so an uncommitted insert is waited for and then seen. Existing rows are never edited or deleted: a reused
key is for the operator to resolve, and the refusal counts every affected row but names at most twenty ``key_id``
values, never key bytes.

Both directions bound every lock wait like ``0010``: the session's ``lock_timeout``, or ``10s`` when it has none. A
timeout rolls the whole transaction back and nothing changes.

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
APPROVED_HEADS = (revision, "0012_key_provisioning_grants", "0013_worker_security_hold", "0014_gate_b_recovery", "0015_job_purge", "0016_dispute_schema", "0017_admin_aggregate_grants", "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
TABLE = "worker_public_keys"
CONSTRAINT = "uq_worker_public_keys_raw"
NAMED_KEY_IDS = 20
DEFAULT_LOCK_TIMEOUT = "10s"  # the value of revisions 0006, 0009 and 0010


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"Unique worker key refused: {message}. The revision is rolled back as a whole; nothing was changed")


def require_public_resolution(bind: sa.engine.Connection) -> None:
    """The constraint is added by unqualified name and Alembic reads its version table the same way."""
    resolves = bind.execute(
        sa.text(
            "SELECT current_schema() = 'public' AND bool_and(to_regclass(n) IS NOT DISTINCT FROM "
            "to_regclass('public.' || n)) FROM unnest(CAST(:names AS text[])) AS n"
        ),
        {"names": ["alembic_version", TABLE]},
    ).scalar_one()
    if not resolves:
        raise refuse("search_path must resolve to schema public")


def bound_lock_waits(bind: sa.engine.Connection) -> None:
    if bind.execute(sa.text("SELECT current_setting('lock_timeout')")).scalar_one() == "0":
        bind.execute(sa.text(f"SET LOCAL lock_timeout = '{DEFAULT_LOCK_TIMEOUT}'"))


def run_preflight(bind: sa.engine.Connection, heads: Sequence[str]) -> None:
    isolation = bind.execute(sa.text("SELECT current_setting('transaction_isolation')")).scalar_one()
    if isolation != "read committed":
        # A fixed snapshot would miss a key committed while the table lock is awaited.
        raise refuse(f"upgrade needs READ COMMITTED, the session runs {isolation!r}")
    require_public_resolution(bind)
    bound_lock_waits(bind)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    bind.execute(sa.text(f"LOCK TABLE public.{TABLE} IN ACCESS EXCLUSIVE MODE"))
    reused = bind.execute(
        sa.text(
            f"SELECT count(*) FROM public.{TABLE} WHERE public_key_raw IN "
            f"(SELECT public_key_raw FROM public.{TABLE} GROUP BY public_key_raw HAVING count(*) > 1)"
        )
    ).scalar_one()
    if reused:
        # Only the first rows are fetched: the count is exact, the names are a bounded sample.
        named = bind.execute(
            sa.text(
                f"SELECT key_id FROM public.{TABLE} WHERE public_key_raw IN "
                f"(SELECT public_key_raw FROM public.{TABLE} GROUP BY public_key_raw HAVING count(*) > 1) "
                f"ORDER BY key_id LIMIT {NAMED_KEY_IDS}"
            )
        ).scalars().all()
        more = reused - len(named)
        suffix = f" and {more} more" if more > 0 else ""
        raise refuse(f"{reused} rows hold a reused public key, key_id {', '.join(str(key_id) for key_id in named)}{suffix}")


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    run_preflight(op.get_bind(), op.get_context().script.get_heads())
    op.create_unique_constraint(CONSTRAINT, TABLE, ["public_key_raw"], schema="public")


def run_downgrade_guard(bind: sa.engine.Connection) -> None:
    require_public_resolution(bind)
    bound_lock_waits(bind)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade; offline SQL is refused")
    run_downgrade_guard(op.get_bind())
    op.drop_constraint(CONSTRAINT, TABLE, schema="public", type_="unique")
