"""E-INTENT persistence: ``escrow_intents`` and ``storage_attachment_pins`` with a once-only guard (PROPOSED).

``TV2_B_FIN_SCHEMA_INTERFACE.md`` section 2.2.1 and section 5 of the B-STORE handoff. Direction approved by
``DEC-P3-EINTENT-IMPLEMENTATION-01``; the exact DDL and ACL still need G3. Applying it to a deployment is not
authorized.

Runtime privileges: ``gpm_api_rw`` only. It inserts identity and request columns, writes the quote terms once and then the
signature once, and inserts pins; nobody gets ``DELETE``. The decision columns get no ``UPDATE`` grant until B-ADMIT names the admission
role. Reads for the Indexer, Relayer and Manager wait for their consumers. No new role. The downgrade refuses while a
table of this revision holds a row.

Revision ID: 0023_escrow_intent_schema
Revises: 0022_chain_relay_schema
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

revision: str = "0023_escrow_intent_schema"
down_revision: str | None = "0022_chain_relay_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PARENT = "0022_chain_relay_schema"
CHAIN = "0020_chain_index_schema"
STORAGE = "0019_storage_schema"
WALLET = "0021_wallet_binding_schema"
ADMIN = "0017_admin_aggregate_grants"
RECEIPT = "0018_signed_result_read_grants"

LOCK_TIMEOUT = "10s"
APPROVED_HEADS = (revision, "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
API_GROUP = "gpm_api_rw"
TABLES = ("escrow_intents", "storage_attachment_pins")  # creation order

_REQUEST = (
    "intent_id client_id request_key listing_id requested_gpu_count duration_seconds attachment_object_id"
    " created_at admit_by"
)
_QUOTE = (
    "quote_committed_at request_sha256 price_per_gpu_second_base_units price_version listing_version chain_id contract"
    " deployment_id escrow_id payer payee amount expires_at provider_ref provider_version payer_binding_id"
    " payer_binding_version"
)
_SIGNATURE = "signature quote_published_at"
_DECISION = "state decided_at job_id"
_PIN = "intent_id object_id content_version sha256 size_bytes"

RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = tuple(
    (API_GROUP, privilege, table, tuple(columns.split()))
    for privilege, table, columns in (
        ("SELECT", "escrow_intents", f"{_REQUEST} {_QUOTE} {_SIGNATURE} {_DECISION}"),
        ("INSERT", "escrow_intents", _REQUEST),
        ("UPDATE", "escrow_intents", f"{_QUOTE} {_SIGNATURE}"),
        ("SELECT", "storage_attachment_pins", f"{_PIN} pinned_at"),
        ("INSERT", "storage_attachment_pins", _PIN),
    )
)

_U256 = 2**256 - 1


def _uint256(column: str) -> str:
    # numeric without scale: a fraction, NaN, zero and 2^256 are refused, never rounded.
    return f"{column} = trunc({column}) AND {column} > 0 AND {column} <= {_U256}"


def _nonzero(column: str, size: int) -> str:
    return f"octet_length({column}) = {size} AND {column} <> decode(repeat('00', {size}), 'hex')"


DDL = (
    f"""
CREATE TABLE public.escrow_intents (
    intent_id uuid NOT NULL,
    client_id uuid NOT NULL,
    request_key varchar(128) NOT NULL,
    listing_id uuid NOT NULL,
    requested_gpu_count integer NOT NULL,
    duration_seconds integer NOT NULL,
    attachment_object_id uuid,
    created_at timestamptz(6) NOT NULL,
    admit_by timestamptz(6) NOT NULL,
    quote_committed_at timestamptz(6),
    request_sha256 bytea,
    price_per_gpu_second_base_units numeric,
    price_version bigint,
    listing_version bigint,
    chain_id bigint,
    contract bytea,
    deployment_id bytea,
    escrow_id bytea,
    payer bytea,
    payee bytea,
    amount numeric,
    expires_at bigint,
    provider_ref bytea,
    provider_version bigint,
    payer_binding_id uuid,
    payer_binding_version bigint,
    signature bytea,
    quote_published_at timestamptz(6),
    state text NOT NULL DEFAULT 'PENDING',
    decided_at timestamptz(6),
    job_id uuid,
    CONSTRAINT pk_escrow_intents PRIMARY KEY (intent_id),
    CONSTRAINT fk_escrow_intents_client FOREIGN KEY (client_id) REFERENCES public.users (id) ON DELETE RESTRICT,
    CONSTRAINT uq_escrow_intents_client_request_key UNIQUE (client_id, request_key),
    CONSTRAINT uq_escrow_intents_job UNIQUE (job_id),
    CONSTRAINT ck_escrow_intents_request CHECK (
        requested_gpu_count > 0 AND duration_seconds > 0 AND admit_by > created_at),
    CONSTRAINT ck_escrow_intents_quote_together CHECK (num_nonnulls(
        quote_committed_at, request_sha256, price_per_gpu_second_base_units, price_version, listing_version, chain_id,
        contract, deployment_id, escrow_id, payer, payee, amount, expires_at, provider_ref, provider_version,
        payer_binding_id, payer_binding_version) IN (0, 17)),
    CONSTRAINT ck_escrow_intents_quote_values CHECK (
        octet_length(request_sha256) = 32 AND {_uint256("price_per_gpu_second_base_units")}
        AND price_version > 0 AND listing_version > 0 AND chain_id >= 0 AND {_nonzero("contract", 20)}
        AND {_nonzero("deployment_id", 32)} AND {_nonzero("escrow_id", 32)} AND {_nonzero("payer", 20)}
        AND {_nonzero("payee", 20)} AND {_uint256("amount")} AND expires_at > 0 AND {_nonzero("provider_ref", 32)}
        AND provider_version > 0 AND payer_binding_version > 0),
    CONSTRAINT ck_escrow_intents_signature CHECK (
        num_nonnulls(signature, quote_published_at) IN (0, 2)
        AND (signature IS NULL OR quote_committed_at IS NOT NULL AND {_nonzero("signature", 65)})),
    CONSTRAINT ck_escrow_intents_state CHECK (state IN ('PENDING', 'ADMITTED', 'ABORTED_NO_JOB')),
    CONSTRAINT ck_escrow_intents_decision CHECK (
        (state = 'PENDING') = (decided_at IS NULL) AND (state = 'ADMITTED') = (job_id IS NOT NULL))
)""",
    "CREATE UNIQUE INDEX uq_escrow_intents_escrow ON public.escrow_intents"
    " (chain_id, contract, deployment_id, escrow_id) WHERE quote_committed_at IS NOT NULL",
    """
CREATE TABLE public.storage_attachment_pins (
    intent_id uuid NOT NULL,
    object_id uuid NOT NULL,
    content_version text NOT NULL,
    sha256 char(64) NOT NULL,
    size_bytes bigint NOT NULL,
    pinned_at timestamptz(6) NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT pk_storage_attachment_pins PRIMARY KEY (intent_id),
    CONSTRAINT fk_storage_attachment_pins_intent FOREIGN KEY (intent_id)
        REFERENCES public.escrow_intents (intent_id) ON DELETE RESTRICT,
    CONSTRAINT fk_storage_attachment_pins_object FOREIGN KEY (object_id)
        REFERENCES public.storage_objects (id) ON DELETE RESTRICT,
    CONSTRAINT ck_storage_attachment_pins_content CHECK (
        content_version <> '' AND sha256 ~ '^[0-9a-f]{64}$' AND size_bytes > 0)
)""",
    "CREATE INDEX ix_storage_attachment_pins_object ON public.storage_attachment_pins (object_id)",
)

# Identity and request never change, the terms and then the signature are set once and a decided row is frozen.
GUARD_FUNCTION = f"""
CREATE FUNCTION public.fn_escrow_intents_guard_update() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $intent$
BEGIN
    IF OLD.state <> 'PENDING' AND NEW IS DISTINCT FROM OLD
        OR (NEW.{", NEW.".join(_REQUEST.split())}) IS DISTINCT FROM (OLD.{", OLD.".join(_REQUEST.split())})
        OR OLD.quote_committed_at IS NOT NULL
        AND (NEW.{", NEW.".join(_QUOTE.split())}) IS DISTINCT FROM (OLD.{", OLD.".join(_QUOTE.split())})
        OR OLD.signature IS NOT NULL
        AND (NEW.{", NEW.".join(_SIGNATURE.split())}) IS DISTINCT FROM (OLD.{", OLD.".join(_SIGNATURE.split())}) THEN
        RAISE EXCEPTION 'escrow_intent_frozen' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = 'trg_escrow_intents_guard_update';
    END IF;
    RETURN NEW;
END;
$intent$
"""


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"Escrow intent schema refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


def _verify(bind: sa.engine.Connection, script, *, granted: bool) -> None:  # noqa: ANN001
    admin = script.get_revision(ADMIN).module
    predecessors = admin.RUNTIME_GRANTS
    for earlier in (RECEIPT, STORAGE, CHAIN, WALLET, PARENT):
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
    existing = sorted(
        bind.execute(
            sa.text("SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relname = ANY(:names)"),
            {"names": list(TABLES)},
        ).scalars()
    )
    if existing:
        raise refuse(f"these tables already exist: {existing!r}")

    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    for statement in (*DDL, GUARD_FUNCTION):
        op.execute(statement)
    op.execute("REVOKE ALL ON FUNCTION public.fn_escrow_intents_guard_update() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER trg_escrow_intents_guard_update BEFORE UPDATE ON public.escrow_intents"
        " FOR EACH ROW EXECUTE FUNCTION public.fn_escrow_intents_guard_update()"
    )
    for group, privilege, table, columns in RUNTIME_GRANTS:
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
    op.execute("DROP FUNCTION public.fn_escrow_intents_guard_update()")
