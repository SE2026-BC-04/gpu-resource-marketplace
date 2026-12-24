"""B04A wallet binding: ``wallet_bindings`` and ``wallet_challenges`` with their guards and grants (PROPOSED interface).

Tables of ``TV2_B_FIN_SCHEMA_INTERFACE.md`` section 2.1, column-level grants from the matrix of section 3.

* ``wallet_bindings``: at most one ``ACTIVE`` binding per account and chain and per chain and address. Versions per
  account and chain rise by one. The only change is ``ACTIVE`` to ``REVOKED``.
* ``wallet_challenges``: the exact text to sign, looked up by nonce digest. The only change is one consumption, while
  the database clock is before ``expires_at``. Both times are whole milliseconds, as the signed message states them.

No login is created. The downgrade refuses while a table of this revision holds a row.

Revision ID: 0021_wallet_binding_schema
Revises: 0020_chain_index_schema
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

revision: str = "0021_wallet_binding_schema"
down_revision: str | None = "0020_chain_index_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PARENT = "0020_chain_index_schema"
STORAGE = "0019_storage_schema"
ADMIN = "0017_admin_aggregate_grants"
RECEIPT = "0018_signed_result_read_grants"
MATRIX = "0012_key_provisioning_grants"  # report()

LOCK_TIMEOUT = "5s"
APPROVED_HEADS = (revision, "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
TABLES = ("wallet_bindings", "wallet_challenges")

_BINDING_COLUMNS = "id user_id chain_id address version state verified_at revoked_at"
_CHALLENGE_COLUMNS = (
    "id user_id chain_id address domain purpose binding_version message nonce_digest issued_at expires_at consumed_at"
)


def _grant(group: str, privilege: str, table: str, columns: str) -> tuple[str, str, str, tuple[str, ...]]:
    return (group, privilege, table, tuple(columns.split()))


RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    _grant("gpm_api_rw", "SELECT", "wallet_bindings", _BINDING_COLUMNS),
    _grant("gpm_api_rw", "INSERT", "wallet_bindings", _BINDING_COLUMNS),
    _grant("gpm_api_rw", "UPDATE", "wallet_bindings", "state revoked_at"),
    _grant("gpm_api_rw", "SELECT", "wallet_challenges", _CHALLENGE_COLUMNS),
    _grant("gpm_api_rw", "INSERT", "wallet_challenges", _CHALLENGE_COLUMNS),
    _grant("gpm_api_rw", "UPDATE", "wallet_challenges", "consumed_at"),
    _grant("gpm_manager_rw", "SELECT", "wallet_bindings", _BINDING_COLUMNS),
)
# On top of the 0020 matrix; the Indexer group is judged on its own.
INDEXER_GRANTS = (_grant("gpm_indexer_rw", "SELECT", "wallet_bindings", _BINDING_COLUMNS),)


def _address(column: str) -> str:
    return f"octet_length({column}) = 20 AND {column} <> decode(repeat('00', 20), 'hex')"


DDL = (
    f"""
CREATE TABLE public.wallet_bindings (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    chain_id bigint NOT NULL,
    address bytea NOT NULL,
    version bigint NOT NULL,
    state varchar(8) NOT NULL DEFAULT 'ACTIVE',
    verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    revoked_at timestamptz,
    CONSTRAINT pk_wallet_bindings PRIMARY KEY (id),
    CONSTRAINT fk_wallet_bindings_user_id FOREIGN KEY (user_id) REFERENCES public.users (id) ON DELETE RESTRICT,
    CONSTRAINT uq_wallet_bindings_version UNIQUE (user_id, chain_id, version),
    CONSTRAINT ck_wallet_bindings_values CHECK (chain_id >= 0 AND version >= 1 AND {_address("address")}),
    CONSTRAINT ck_wallet_bindings_state CHECK (state IN ('ACTIVE', 'REVOKED')
        AND (state = 'ACTIVE') = (revoked_at IS NULL))
)""",
    "CREATE UNIQUE INDEX uq_wallet_bindings_active_user ON public.wallet_bindings (user_id, chain_id)"
    " WHERE state = 'ACTIVE'",
    "CREATE UNIQUE INDEX uq_wallet_bindings_active_address ON public.wallet_bindings (chain_id, address)"
    " WHERE state = 'ACTIVE'",
    f"""
CREATE TABLE public.wallet_challenges (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    chain_id bigint NOT NULL,
    address bytea NOT NULL,
    domain varchar(255) NOT NULL,
    purpose varchar(8) NOT NULL,
    binding_version bigint NOT NULL,
    message text NOT NULL,
    nonce_digest bytea NOT NULL,
    issued_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    consumed_at timestamptz,
    CONSTRAINT pk_wallet_challenges PRIMARY KEY (id),
    CONSTRAINT fk_wallet_challenges_user_id FOREIGN KEY (user_id) REFERENCES public.users (id) ON DELETE RESTRICT,
    CONSTRAINT uq_wallet_challenges_nonce_digest UNIQUE (nonce_digest),
    CONSTRAINT ck_wallet_challenges_values CHECK (chain_id >= 0 AND binding_version >= 0
        AND {_address("address")} AND domain <> '' AND message <> '' AND octet_length(nonce_digest) = 32),
    CONSTRAINT ck_wallet_challenges_purpose CHECK (purpose IN ('BIND', 'REBIND')),
    CONSTRAINT ck_wallet_challenges_times CHECK (expires_at > issued_at
        AND issued_at = date_trunc('milliseconds', issued_at)
        AND expires_at = date_trunc('milliseconds', expires_at)
        AND (consumed_at IS NULL OR consumed_at < expires_at))
)""",
    "CREATE INDEX ix_wallet_challenges_user ON public.wallet_challenges (user_id, issued_at)",
)


def _function(name: str, code: str, body: str) -> tuple[str, str]:
    """``code`` is the error message; the trigger name is reported as the constraint."""
    return (
        f"""
CREATE FUNCTION public.{name}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $wallet$
DECLARE
    refused boolean := false;
BEGIN
    {body}
    IF refused THEN
        RAISE EXCEPTION '{code}' USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$wallet$
""",
        f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC",
    )


# (function, trigger, table) in creation order.
GUARDS = (
    ("fn_wallet_bindings_guard", "trg_wallet_bindings_guard", "wallet_bindings"),
    ("fn_wallet_challenges_guard", "trg_wallet_challenges_guard", "wallet_challenges"),
)

FUNCTIONS = (
    *_function(
        "fn_wallet_bindings_guard",
        "wallet_binding_refused",
        """IF TG_OP = 'INSERT' THEN
        refused := NEW.state <> 'ACTIVE' OR NEW.version <> 1 + COALESCE((SELECT max(version)
            FROM public.wallet_bindings WHERE user_id = NEW.user_id AND chain_id = NEW.chain_id), 0);
    ELSE
        refused := NOT (OLD.state = 'ACTIVE' AND NEW.state = 'REVOKED')
            OR (NEW.id, NEW.user_id, NEW.chain_id, NEW.address, NEW.version, NEW.verified_at)
                IS DISTINCT FROM (OLD.id, OLD.user_id, OLD.chain_id, OLD.address, OLD.version, OLD.verified_at);
    END IF;""",
    ),
    *_function(
        "fn_wallet_challenges_guard",
        "wallet_challenge_refused",
        """IF TG_OP = 'INSERT' THEN
        refused := NEW.consumed_at IS NOT NULL;
    ELSE
        refused := OLD.consumed_at IS NOT NULL OR NEW.consumed_at IS NULL
            OR clock_timestamp() >= OLD.expires_at
            OR (NEW.id, NEW.user_id, NEW.chain_id, NEW.address, NEW.domain, NEW.purpose, NEW.binding_version,
                NEW.message, NEW.nonce_digest, NEW.issued_at, NEW.expires_at)
                IS DISTINCT FROM (OLD.id, OLD.user_id, OLD.chain_id, OLD.address, OLD.domain, OLD.purpose,
                    OLD.binding_version, OLD.message, OLD.nonce_digest, OLD.issued_at, OLD.expires_at);
    END IF;""",
    ),
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"Wallet binding schema refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


def _verify(bind: sa.engine.Connection, script, *, granted: bool) -> None:  # noqa: ANN001
    """API and Manager with ``0017``'s read-back; the Indexer group against the ``0020`` matrix plus this one."""
    admin = script.get_revision(ADMIN).module
    chain = script.get_revision(PARENT).module
    predecessors = (
        admin.RUNTIME_GRANTS
        + script.get_revision(RECEIPT).module.RUNTIME_GRANTS
        + script.get_revision(STORAGE).module.RUNTIME_GRANTS
        + chain.RUNTIME_GRANTS
    )
    admin.verify(bind, script, predecessors + (RUNTIME_GRANTS if granted else ()))

    keys = script.get_revision(chain.KEYS).module
    roles = list(
        bind.execute(
            sa.text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names) ORDER BY rolname"),
            {"names": [chain.GROUP, chain.LOGIN]},
        ).scalars()
    )
    expected = {
        (privilege, table, column)
        for _, privilege, table, columns in chain.INDEXER_GRANTS + (INDEXER_GRANTS if granted else ())
        for column in columns
    }
    found = keys.effective_findings(bind, roles, expected) + keys.ownership_findings(bind, roles)
    if found:
        raise refuse(
            "Indexer privileges differ from the matrix: " + script.get_revision(MATRIX).module.report(found)
        )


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
    existing = sorted(
        bind.execute(
            sa.text("SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relname = ANY(:names)"),
            {"names": list(TABLES)},
        ).scalars()
    )
    if existing:
        raise refuse(f"these tables already exist: {existing!r}")

    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    for statement in (*DDL, *FUNCTIONS):
        op.execute(statement)
    for function, trigger, table in GUARDS:
        op.execute(
            f"CREATE TRIGGER {trigger} BEFORE INSERT OR UPDATE ON public.{table}"
            f" FOR EACH ROW EXECUTE FUNCTION public.{function}()"
        )
    for group, privilege, table, columns in RUNTIME_GRANTS + INDEXER_GRANTS:
        op.execute(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {group}")
    _verify(bind, script, granted=True)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    script.get_revision(ADMIN).module.preflight(bind, script)
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute(f"LOCK TABLE {', '.join(f'public.{table}' for table in TABLES)} IN ACCESS EXCLUSIVE MODE")
    for table in TABLES:
        if bind.execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM public.{table})")).scalar():
            raise refuse(f"{table} holds rows; they are evidence and there is no override")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE public.{table}")
    for function, _, _ in GUARDS:
        op.execute(f"DROP FUNCTION public.{function}()")
