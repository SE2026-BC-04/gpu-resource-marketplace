"""D-LIST persistence: funded unit price and database-owned versions on ``gpu_listings`` (PROPOSED).

``docs/development/handoffs/phase3/TV2_D_LIST_PERSISTENCE.md`` (#277), sections 2.1 to 2.5. The design is closed by
``DEC-P3-DLIST-COMMERCIAL-FENCE-02``; the exact DDL and ACL still need G3, so applying this revision to a deployment is
not authorized.

Adds ``price_per_gpu_second_base_units`` (null on every existing Listing), ``listing_version`` and ``price_version``
(both 1 on every existing Listing, no row is updated) with their CHECKs. ``trg_gpu_listings_versions`` owns both
versions, so no runtime role writes them and the v1 writers move them without a code change. ``trg_escrow_intents_guard_listing``
is the backstop that refuses quote terms differing from the current Listing. Runtime privileges: ``gpm_api_rw`` gets
``UPDATE (price_per_gpu_second_base_units)`` only (no ``INSERT`` on the price, none on the versions); nothing for any
other role. No new role, login, table or ``DELETE``.

The downgrade refuses once any funded price, edited Listing or committed quote exists, because versions never decrease:
a downgrade followed by an upgrade would restart them at 1 and an old version could match again.

Revision ID: 0024_listing_versions
Revises: 0023_escrow_intent_schema
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common import rollout_readiness

revision: str = "0024_listing_versions"
down_revision: str | None = "0023_escrow_intent_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PARENT = "0023_escrow_intent_schema"
INTENT = "0023_escrow_intent_schema"
CHAIN_PARENTS = (
    "0018_signed_result_read_grants",
    "0019_storage_schema",
    "0020_chain_index_schema",
    "0021_wallet_binding_schema",
    "0022_chain_relay_schema",
)
ADMIN = "0017_admin_aggregate_grants"

LOCK_TIMEOUT = "10s"
APPROVED_HEADS = (revision, "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
API_GROUP = "gpm_api_rw"
PRICE = "price_per_gpu_second_base_units"
COLUMNS = (PRICE, "listing_version", "price_version")
FUNCTIONS = ("fn_gpu_listings_versions", "fn_escrow_intents_guard_listing")
TRIGGERS = (("gpu_listings", "trg_gpu_listings_versions"), ("escrow_intents", "trg_escrow_intents_guard_listing"))

RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (API_GROUP, "UPDATE", "gpu_listings", (PRICE,)),
)

_MAX_BIGINT = 2**63 - 1
_U256 = 2**256 - 1

DDL = (
    f"""
ALTER TABLE public.gpu_listings
    ADD COLUMN {PRICE} numeric,
    ADD COLUMN listing_version bigint NOT NULL DEFAULT 1,
    ADD COLUMN price_version bigint NOT NULL DEFAULT 1,
    ADD CONSTRAINT ck_gpu_listings_price_base_units CHECK (
        {PRICE} IS NULL
        OR ({PRICE} > 0 AND {PRICE} <= {_U256} AND scale({PRICE}) = 0)),
    ADD CONSTRAINT ck_gpu_listings_versions CHECK (listing_version > 0 AND price_version > 0)
""",
)

# The text between the dollar quotes is what ``pg_proc.prosrc`` keeps; the readiness probe pins its SHA-256.
VERSIONS_BODY = f"""
DECLARE
    refused text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.listing_version IS DISTINCT FROM 1 OR NEW.price_version IS DISTINCT FROM 1 THEN
            refused := 'ck_gpu_listings_version_managed';
        END IF;
    ELSIF NEW.listing_version IS DISTINCT FROM OLD.listing_version
            OR NEW.price_version IS DISTINCT FROM OLD.price_version THEN
        refused := 'ck_gpu_listings_version_managed';
    ELSE
        IF (NEW.gpu_model, NEW.vram_gb, NEW.total_gpu_count, NEW.status, NEW.{PRICE})
                IS DISTINCT FROM
                (OLD.gpu_model, OLD.vram_gb, OLD.total_gpu_count, OLD.status, OLD.{PRICE}) THEN
            IF OLD.listing_version = {_MAX_BIGINT} THEN
                refused := 'ck_gpu_listings_version_overflow';
            ELSE
                NEW.listing_version := OLD.listing_version + 1;
            END IF;
        END IF;
        IF refused IS NULL
                AND NEW.{PRICE} IS DISTINCT FROM OLD.{PRICE} THEN
            IF OLD.price_version = {_MAX_BIGINT} THEN
                refused := 'ck_gpu_listings_version_overflow';
            ELSE
                NEW.price_version := OLD.price_version + 1;
            END IF;
        END IF;
    END IF;
    IF refused IS NOT NULL THEN
        RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = refused, SCHEMA = 'public', TABLE = 'gpu_listings',
            MESSAGE = 'Listing version refused.';
    END IF;
    RETURN NEW;
END;
"""

FENCE_BODY = f"""
BEGIN
    PERFORM 1 FROM public.gpu_listings l
        WHERE l.id = NEW.listing_id
          AND l.status = 'ACTIVE'
          AND l.listing_version = NEW.listing_version
          AND l.price_version = NEW.price_version
          AND l.{PRICE} = NEW.{PRICE}
          AND NEW.requested_gpu_count <= l.total_gpu_count
          AND NEW.amount = NEW.{PRICE} * NEW.requested_gpu_count * NEW.duration_seconds
        FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'trg_escrow_intents_guard_listing',
            SCHEMA = 'public', TABLE = 'escrow_intents', MESSAGE = 'escrow_intent_listing_stale';
    END IF;
    RETURN NEW;
END;
"""


def _function(name: str, tag: str, body: str) -> str:
    return (
        f"CREATE FUNCTION public.{name}() RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER"
        f" SET search_path = pg_catalog AS ${tag}${body}${tag}$"
    )


FUNCTION_SQL = (
    _function("fn_gpu_listings_versions", "versions", VERSIONS_BODY),
    _function("fn_escrow_intents_guard_listing", "fence", FENCE_BODY),
)
TRIGGER_SQL = (
    "CREATE TRIGGER trg_gpu_listings_versions BEFORE INSERT OR UPDATE ON public.gpu_listings"
    " FOR EACH ROW EXECUTE FUNCTION public.fn_gpu_listings_versions()",
    "CREATE TRIGGER trg_escrow_intents_guard_listing BEFORE UPDATE ON public.escrow_intents"
    " FOR EACH ROW WHEN (OLD.quote_committed_at IS NULL AND NEW.quote_committed_at IS NOT NULL)"
    " EXECUTE FUNCTION public.fn_escrow_intents_guard_listing()",
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"Listing versions refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


def _verify(bind: sa.engine.Connection, script, *, granted: bool) -> None:  # noqa: ANN001
    admin = script.get_revision(ADMIN).module
    predecessors = admin.RUNTIME_GRANTS
    for earlier in (*CHAIN_PARENTS, INTENT):
        predecessors += script.get_revision(earlier).module.RUNTIME_GRANTS
    admin.verify(bind, script, predecessors + (RUNTIME_GRANTS if granted else ()))


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    script.get_revision(ADMIN).module.preflight(bind, script)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    heads = script.get_heads()
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    _verify(bind, script, granted=False)
    existing_columns = sorted(
        bind.execute(
            sa.text(
                "SELECT attname FROM pg_attribute WHERE attrelid = 'public.gpu_listings'::regclass"
                " AND attnum > 0 AND NOT attisdropped AND attname = ANY(:names)"
            ),
            {"names": list(COLUMNS)},
        ).scalars()
    )
    existing_functions = sorted(
        bind.execute(
            sa.text(
                "SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND proname = ANY(:names)"
            ),
            {"names": list(FUNCTIONS)},
        ).scalars()
    )
    if existing_columns or existing_functions:
        raise refuse(f"these objects already exist: {existing_columns + existing_functions!r}")

    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute("LOCK TABLE public.gpu_listings, public.escrow_intents IN ACCESS EXCLUSIVE MODE")
    for statement in DDL:
        op.execute(statement)
    for group, privilege, table, columns in RUNTIME_GRANTS:
        op.execute(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {group}")
    # Before the triggers exist: the predecessor guard check treats any further trigger on gpu_listings as drift.
    _verify(bind, script, granted=True)
    for statement in FUNCTION_SQL:
        op.execute(statement)
    for name in FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC")
    for statement in TRIGGER_SQL:
        op.execute(statement)
    problems = rollout_readiness.listing_version_problems(bind)
    if problems:
        raise refuse("the columns, CHECKs or guards differ from the reviewed definition: " + ", ".join(map(str, problems)))


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    script.get_revision(ADMIN).module.preflight(bind, script)
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute("LOCK TABLE public.gpu_listings, public.escrow_intents IN ACCESS EXCLUSIVE MODE")
    touched = bind.execute(
        sa.text(
            f"SELECT EXISTS (SELECT 1 FROM public.gpu_listings WHERE {PRICE} IS NOT NULL"
            " OR listing_version <> 1 OR price_version <> 1)"
        )
    ).scalar_one()
    quoted = bind.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM public.escrow_intents WHERE quote_committed_at IS NOT NULL)")
    ).scalar_one()
    if touched or quoted:
        raise refuse(
            "a funded price, an edited Listing or a committed quote exists; versions never decrease, so there is no"
            " override"
        )
    for table, trigger in TRIGGERS:
        op.execute(f"DROP TRIGGER {trigger} ON public.{table}")
    for name in FUNCTIONS:
        op.execute(f"DROP FUNCTION public.{name}()")
    op.execute(
        "ALTER TABLE public.gpu_listings DROP CONSTRAINT ck_gpu_listings_versions,"
        " DROP CONSTRAINT ck_gpu_listings_price_base_units, "
        + ", ".join(f"DROP COLUMN {column}" for column in COLUMNS)
    )
