"""B-STORE: ``storage_quotas``, ``storage_objects`` and ``storage_operations`` (PROPOSED, not authorized).

Authorization: none yet. Phase 3 delivery ``B-STORE`` (issue #189, TV2 scope; legacy IDs ``B05B`` and ``B05C``) has only a
G3 proposal (handoff ``B-STORE_attachment_port_PROPOSED.md`` section 9). This revision is local preparation. Applying it
to a deployment is not authorized.

The three tables reference only ``users`` (``RESTRICT``). No wallet, escrow, intent or Job table, so this revision does
not depend on ``B-FIN-SCHEMA``. The pin table is a later revision.

* ``storage_objects``: one row per object identity and state (``RESERVED`` to ``DELETED``), the owner, the declared size
  and SHA-256, the reservation expiry and the idempotency scope ``(owner, origin, request_key)``. A snapshot names its
  source object and the exact source content version. ``generation`` is the latest operation generation; completion is
  a compare-and-set on it.
* ``storage_operations``: every object write is recorded before it starts, with a per-object ``generation``, a lease and
  the bytes charged. An operation stays ``OPEN`` until the writer or reconciliation closes it.
* ``storage_quotas``: the logical ledger per owner and purpose (``used``, ``reserved``) and one global row for the
  physical ledger. Limits are configuration, not data.

Runtime privileges (``RUNTIME_GRANTS``): ``gpm_api_rw`` only, column ``SELECT``, ``INSERT`` and ``UPDATE``; nobody gets
``DELETE``. Identity and charge columns are not updatable. Guards (``SECURITY INVOKER``, no table read): a ``DELETED``
object and a ``CLOSED`` operation never change, and an object's ``generation`` never goes back. No new role.

Preconditions, all fail closed: exact parent revision, one approved head, privileges as ``0018`` leaves them, none of the
three tables present. Downgrade refuses while any table holds a row, then drops the tables.

Revision ID: 0019_storage_schema
Revises: 0018_signed_result_read_grants
Create Date: 2026-12-12
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import context, op

revision: str = "0019_storage_schema"
down_revision: Union[str, None] = "0018_signed_result_read_grants"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0018_signed_result_read_grants"
ADMIN = "0017_admin_aggregate_grants"  # owns the preflight and the privilege read-back this chain reuses
# A later revision adds its exact id here; no descendant is accepted automatically.
APPROVED_HEADS = (revision, "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
TABLES = ("storage_quotas", "storage_objects", "storage_operations")
LOCK_TIMEOUT = "10s"
API_GROUP = "gpm_api_rw"
_COLUMNS = {
    "storage_objects": (
        "id owner_id purpose state origin request_key size_bytes sha256 content_type source_object_id"
        " source_content_version staging_version_id content_version generation attempts reserved_until created_at"
        " updated_at available_at delete_requested_at deleted_at",
        "id owner_id purpose origin request_key size_bytes sha256 content_type source_object_id"
        " source_content_version reserved_until",
        "state staging_version_id content_version generation attempts updated_at available_at delete_requested_at"
        " deleted_at",
    ),
    "storage_operations": (
        "id object_id generation kind state lease_expires_at charged_bytes version_id started_at closed_at",
        "id object_id generation kind lease_expires_at charged_bytes",
        "state version_id lease_expires_at closed_at",
    ),
    "storage_quotas": (
        "id scope owner_id purpose used_bytes reserved_bytes physical_bytes updated_at",
        "id scope owner_id purpose",
        "used_bytes reserved_bytes physical_bytes updated_at",
    ),
}
# (group, privilege, table, columns): what this revision adds to the runtime roles, in the shape of revision 0007.
RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = tuple(
    (API_GROUP, privilege, table, tuple(columns.split()))
    for table, sets in _COLUMNS.items()
    for privilege, columns in zip(("SELECT", "INSERT", "UPDATE"), sets, strict=True)
)
GUARDS = (
    (
        "storage_objects",
        "fn_storage_objects_guard_update",
        "trg_storage_objects_guard_update",
        "OLD.state = 'DELETED' AND NEW IS DISTINCT FROM OLD OR NEW.generation < OLD.generation",
        "storage_object_frozen",
    ),
    (
        "storage_operations",
        "fn_storage_operations_guard_update",
        "trg_storage_operations_guard_update",
        "OLD.state = 'CLOSED' AND NEW IS DISTINCT FROM OLD",
        "storage_operation_closed",
    ),
)

DDL = (
    """
CREATE TABLE public.storage_objects (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    owner_id uuid NOT NULL,
    purpose text NOT NULL,
    state text NOT NULL DEFAULT 'RESERVED',
    origin text NOT NULL,
    request_key varchar(128) NOT NULL,
    size_bytes bigint NOT NULL,
    sha256 char(64) NOT NULL,
    content_type varchar(127) NOT NULL,
    source_object_id uuid,
    source_content_version text,
    staging_version_id text,
    content_version text,
    generation bigint NOT NULL DEFAULT 0,
    attempts integer NOT NULL DEFAULT 0,
    reserved_until timestamptz(6) NOT NULL,
    created_at timestamptz(6) NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz(6) NOT NULL DEFAULT clock_timestamp(),
    available_at timestamptz(6),
    delete_requested_at timestamptz(6),
    deleted_at timestamptz(6),
    CONSTRAINT pk_storage_objects PRIMARY KEY (id),
    CONSTRAINT fk_storage_objects_owner FOREIGN KEY (owner_id) REFERENCES public.users (id) ON DELETE RESTRICT,
    CONSTRAINT fk_storage_objects_source FOREIGN KEY (source_object_id) REFERENCES public.storage_objects (id)
        ON DELETE RESTRICT,
    CONSTRAINT uq_storage_objects_owner_origin_request_key UNIQUE (owner_id, origin, request_key),
    CONSTRAINT ck_storage_objects_purpose CHECK (purpose IN ('TEMP_JOB', 'DURABLE_USER')),
    CONSTRAINT ck_storage_objects_state CHECK (
        state IN ('RESERVED', 'STAGING', 'VERIFYING', 'AVAILABLE', 'DELETE_PENDING', 'DELETED')),
    CONSTRAINT ck_storage_objects_origin CHECK (origin IN ('UPLOAD', 'SNAPSHOT')),
    CONSTRAINT ck_storage_objects_size CHECK (size_bytes > 0),
    CONSTRAINT ck_storage_objects_sha256 CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_storage_objects_attempts CHECK (attempts >= 0 AND generation >= 0),
    CONSTRAINT ck_storage_objects_snapshot_source CHECK (
        (origin = 'SNAPSHOT') = (source_object_id IS NOT NULL AND source_content_version IS NOT NULL)),
    CONSTRAINT ck_storage_objects_available_has_version CHECK (state <> 'AVAILABLE' OR content_version IS NOT NULL),
    CONSTRAINT ck_storage_objects_deleted_at CHECK ((state = 'DELETED') = (deleted_at IS NOT NULL))
)""",
    """
CREATE TABLE public.storage_operations (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    object_id uuid NOT NULL,
    generation bigint NOT NULL,
    kind text NOT NULL,
    state text NOT NULL DEFAULT 'OPEN',
    lease_expires_at timestamptz(6) NOT NULL,
    charged_bytes bigint NOT NULL,
    version_id text,
    started_at timestamptz(6) NOT NULL DEFAULT clock_timestamp(),
    closed_at timestamptz(6),
    CONSTRAINT pk_storage_operations PRIMARY KEY (id),
    CONSTRAINT fk_storage_operations_object FOREIGN KEY (object_id) REFERENCES public.storage_objects (id)
        ON DELETE RESTRICT,
    CONSTRAINT uq_storage_operations_object_generation UNIQUE (object_id, generation),
    CONSTRAINT ck_storage_operations_kind CHECK (kind IN ('UPLOAD', 'PROMOTE', 'SNAPSHOT_COPY', 'REMOVE')),
    CONSTRAINT ck_storage_operations_state CHECK (state IN ('OPEN', 'CLOSED')),
    CONSTRAINT ck_storage_operations_generation CHECK (generation > 0 AND charged_bytes >= 0),
    CONSTRAINT ck_storage_operations_closed_at CHECK ((state = 'CLOSED') = (closed_at IS NOT NULL))
)""",
    """
CREATE TABLE public.storage_quotas (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    scope text NOT NULL,
    owner_id uuid,
    purpose text,
    used_bytes bigint NOT NULL DEFAULT 0,
    reserved_bytes bigint NOT NULL DEFAULT 0,
    physical_bytes bigint NOT NULL DEFAULT 0,
    updated_at timestamptz(6) NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT pk_storage_quotas PRIMARY KEY (id),
    CONSTRAINT fk_storage_quotas_owner FOREIGN KEY (owner_id) REFERENCES public.users (id) ON DELETE RESTRICT,
    CONSTRAINT ck_storage_quotas_scope CHECK (
        (scope = 'GLOBAL' AND owner_id IS NULL AND purpose IS NULL)
        OR (scope = 'OWNER' AND owner_id IS NOT NULL AND purpose IN ('TEMP_JOB', 'DURABLE_USER'))),
    CONSTRAINT ck_storage_quotas_nonnegative CHECK (used_bytes >= 0 AND reserved_bytes >= 0 AND physical_bytes >= 0),
    CONSTRAINT ck_storage_quotas_physical_is_global CHECK (scope = 'GLOBAL' OR physical_bytes = 0)
)""",
    "CREATE UNIQUE INDEX uq_storage_quotas_owner_purpose ON public.storage_quotas (owner_id, purpose) WHERE scope = 'OWNER'",
    "CREATE UNIQUE INDEX uq_storage_quotas_global ON public.storage_quotas (scope) WHERE scope = 'GLOBAL'",
    "CREATE INDEX ix_storage_objects_state_reserved_until ON public.storage_objects (state, reserved_until)",
    "CREATE INDEX ix_storage_operations_open ON public.storage_operations (object_id) WHERE state = 'OPEN'",
)


def guard_statements() -> list[str]:
    statements = []
    for table, function, trigger, condition, code in GUARDS:
        statements.append(
            f"""
CREATE FUNCTION public.{function}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $storage$
BEGIN
    IF {condition} THEN
        RAISE EXCEPTION '{code}' USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = '{trigger}';
    END IF;
    RETURN NEW;
END;
$storage$
"""
        )
        statements.append(f"REVOKE ALL ON FUNCTION public.{function}() FROM PUBLIC")
        statements.append(
            f"CREATE TRIGGER {trigger} BEFORE UPDATE ON public.{table} FOR EACH ROW EXECUTE FUNCTION public.{function}()"
        )
    return statements


def grant(statement: str) -> None:
    for group, privilege, table, columns in RUNTIME_GRANTS:
        op.execute(statement.format(target=f"{privilege} ({', '.join(columns)})", table=table, group=group))


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"Storage schema refused: {message}. The revision is rolled back as a whole; nothing was changed")


def preflight(bind: sa.engine.Connection, script) -> None:  # noqa: ANN001
    script.get_revision(ADMIN).module.preflight(bind, script)


def verify(bind: sa.engine.Connection, script, added: tuple = ()) -> None:  # noqa: ANN001
    """The state ``0018`` leaves, plus ``added`` privileges, judged with ``0017``'s read-back."""
    admin = script.get_revision(ADMIN).module
    receipt = script.get_revision(PARENT).module
    admin.verify(bind, script, admin.RUNTIME_GRANTS + receipt.RUNTIME_GRANTS + added)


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
    verify(bind, script)
    existing = sorted(
        bind.execute(
            sa.text("SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relname = ANY(:names)"),
            {"names": list(TABLES)},
        ).scalars()
    )
    if existing:
        raise refuse(f"these tables already exist: {existing!r}")

    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    for statement in (*DDL, *guard_statements()):
        op.execute(statement)
    grant("GRANT {target} ON public.{table} TO {group}")
    verify(bind, script, RUNTIME_GRANTS)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    preflight(bind, script)
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute("LOCK TABLE public.storage_quotas, public.storage_objects, public.storage_operations IN ACCESS EXCLUSIVE MODE")
    for table in TABLES:
        if bind.execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM public.{table})")).scalar():
            raise refuse(f"{table} holds rows; they are evidence and there is no override")
    for table in ("storage_operations", "storage_objects", "storage_quotas"):
        op.execute(f"DROP TABLE public.{table}")
    for _, function, _, _, _ in GUARDS:
        op.execute(f"DROP FUNCTION public.{function}()")
