"""B04B: finalized escrow projection tables and the Indexer role (PROPOSED).

Phase 3 delivery ``B-FIN-SCHEMA`` (issue #189, TV2 scope), slice ``B04B`` of ``TV2_B_FIN_SCHEMA_INTERFACE.md`` sections
2.2, 3 and 5.2, with the atomic deployment initialization and its immutable proof as amended for A-IDX. Applying it to a
deployment is not authorized. Provider-registration projection (``B04B-P``), ``B04A`` and ``B04D`` are not here.

* ``indexer_checkpoints``: one row per stream ``(chain_id, contract, deployment_id)``; the deployment block is fixed,
  ``block_number`` and ``generation`` only rise, a quarantine is final.
* ``chain_blocks``, ``chain_events``: append-only. A block follows its stored parent; history at or below the checkpoint
  takes no new block or event; a block cannot commit without a checkpoint that covers it.
* ``chain_escrows``: immutable terms; ``FUNDED``, ``BOUND``, ``PAID`` or ``REFUNDED`` (1 to 4), each step proven by an
  event of the same stream.
* ``indexer_initialization_changes``: the projection changes of the deployment block, written only before the checkpoint
  exists. Together with the block and its events, which never change, it is the initialization proof.

``gpm_indexer_rw`` (``NOLOGIN``, created by the role bootstrap) holds ``SELECT``, ``INSERT`` and the named column
``UPDATE``; the API and the Manager only read checkpoints and escrows; nobody gets ``DELETE``. Guards are
``SECURITY INVOKER`` and read only tables the Indexer may read. The login ``gpm_indexer_app`` is not created here.

Preconditions, all fail closed: exact parent revision, one approved head, privileges as ``0019`` leaves them, the group
present and holding nothing, none of the tables present. Downgrade refuses while any table holds a row.

Revision ID: 0020_chain_index_schema
Revises: 0019_storage_schema
Create Date: 2026-12-14
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common.db_roles import RoleNames

revision: str = "0020_chain_index_schema"
down_revision: Union[str, None] = "0019_storage_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0019_storage_schema"
ADMIN = "0017_admin_aggregate_grants"  # owns the preflight and the privilege read-back this chain reuses
RECEIPT = "0018_signed_result_read_grants"
KEYS = "0012_key_provisioning_grants"  # owns the role-agnostic privilege findings
MATRIX = "0007_phase2b_r2_grants"
# A later revision adds its exact id here; no descendant is accepted automatically.
APPROVED_HEADS = (revision, "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
LOCK_TIMEOUT = "10s"
GROUP = RoleNames().indexer_group
LOGIN = RoleNames().indexer_login
# Creation order; the reverse order drops them.
TABLES = ("chain_blocks", "chain_events", "indexer_checkpoints", "chain_escrows", "indexer_initialization_changes")

_COLUMNS = {
    "indexer_checkpoints": (
        "chain_id contract deployment_id deploy_block_number block_number block_hash generation quarantine_reason",
        "block_number block_hash generation quarantine_reason",
    ),
    "chain_blocks": ("chain_id contract deployment_id block_number block_hash parent_hash block_timestamp", ""),
    "chain_events": (
        "chain_id tx_hash log_index contract deployment_id block_number block_hash topics data action_id action_digest",
        "",
    ),
    "chain_escrows": (
        "chain_id contract deployment_id escrow_id payer payee amount expires_at state funding_tx_hash"
        " funding_log_index binding_tx_hash binding_log_index terminal_tx_hash terminal_log_index version",
        "state binding_tx_hash binding_log_index terminal_tx_hash terminal_log_index version",
    ),
    "indexer_initialization_changes": (
        "chain_id contract deployment_id tx_hash log_index escrow_id change payer payee amount expires_at",
        "",
    ),
}
# (group, privilege, table, columns), in the shape of revision 0007. The Indexer group is judged on its own.
INDEXER_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = tuple(
    (GROUP, privilege, table, tuple(columns.split()))
    for table, (all_columns, updated) in _COLUMNS.items()
    for privilege, columns in (("SELECT", all_columns), ("INSERT", all_columns), ("UPDATE", updated))
    if columns
)
RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = tuple(
    (group, "SELECT", table, tuple(_COLUMNS[table][0].split()))
    for group in ("gpm_api_rw", "gpm_manager_rw")
    for table in ("indexer_checkpoints", "chain_escrows")
)

_STREAM = "chain_id, contract, deployment_id"
_KEY_COLUMNS = """
    chain_id bigint NOT NULL,
    contract bytea NOT NULL,
    deployment_id bytea NOT NULL,"""


def _key_check(table: str) -> str:
    return (
        f"CONSTRAINT ck_{table}_stream CHECK (chain_id >= 0"
        " AND octet_length(contract) = 20 AND contract <> decode(repeat('00', 20), 'hex')"
        " AND octet_length(deployment_id) = 32 AND deployment_id <> decode(repeat('00', 32), 'hex'))"
    )


def _address(column: str) -> str:
    return f"octet_length({column}) = 20 AND {column} <> decode(repeat('00', 20), 'hex')"


# numeric without scale: a fraction, NaN, zero and 2^256 are refused, never rounded.
_AMOUNT = f"amount = trunc(amount) AND amount > 0 AND amount <= {2**256 - 1}"


def _event_fk(table: str, name: str, prefix: str) -> str:
    return (
        f"CONSTRAINT fk_{table}_{name} FOREIGN KEY ({_STREAM}, {prefix}tx_hash, {prefix}log_index)"
        f" REFERENCES public.chain_events ({_STREAM}, tx_hash, log_index) ON DELETE RESTRICT"
    )


DDL = (
    f"""
CREATE TABLE public.chain_blocks ({_KEY_COLUMNS}
    block_number bigint NOT NULL,
    block_hash bytea NOT NULL,
    parent_hash bytea NOT NULL,
    block_timestamp bigint NOT NULL,
    CONSTRAINT pk_chain_blocks PRIMARY KEY ({_STREAM}, block_number),
    CONSTRAINT uq_chain_blocks_hash UNIQUE ({_STREAM}, block_number, block_hash),
    {_key_check("chain_blocks")},
    CONSTRAINT ck_chain_blocks_values CHECK (block_number >= 0 AND block_timestamp >= 0
        AND octet_length(block_hash) = 32 AND octet_length(parent_hash) = 32)
)""",
    f"""
CREATE TABLE public.chain_events (
    chain_id bigint NOT NULL,
    tx_hash bytea NOT NULL,
    log_index bigint NOT NULL,
    contract bytea NOT NULL,
    deployment_id bytea NOT NULL,
    block_number bigint NOT NULL,
    block_hash bytea NOT NULL,
    topics bytea[] NOT NULL,
    data bytea NOT NULL,
    action_id bytea,
    action_digest bytea,
    CONSTRAINT pk_chain_events PRIMARY KEY (chain_id, tx_hash, log_index),
    CONSTRAINT uq_chain_events_stream UNIQUE ({_STREAM}, tx_hash, log_index),
    CONSTRAINT fk_chain_events_block FOREIGN KEY ({_STREAM}, block_number, block_hash)
        REFERENCES public.chain_blocks ({_STREAM}, block_number, block_hash) ON DELETE RESTRICT,
    CONSTRAINT ck_chain_events_values CHECK (log_index >= 0 AND octet_length(tx_hash) = 32),
    CONSTRAINT ck_chain_events_topics CHECK (
        COALESCE(array_ndims(topics), 0) = 1 AND cardinality(topics) BETWEEN 1 AND 4
        AND array_position(topics, NULL) IS NULL
        AND octet_length(topics[array_lower(topics, 1)]) = 32
        AND (cardinality(topics) < 2 OR octet_length(topics[array_lower(topics, 1) + 1]) = 32)
        AND (cardinality(topics) < 3 OR octet_length(topics[array_lower(topics, 1) + 2]) = 32)
        AND (cardinality(topics) < 4 OR octet_length(topics[array_lower(topics, 1) + 3]) = 32)),
    CONSTRAINT ck_chain_events_action CHECK (
        (action_id IS NULL) = (action_digest IS NULL)
        AND (action_id IS NULL OR (
            octet_length(action_id) = 32 AND action_id <> decode(repeat('00', 32), 'hex')
            AND octet_length(action_digest) = 32 AND action_digest <> decode(repeat('00', 32), 'hex'))))
)""",
    f"CREATE INDEX ix_chain_events_block ON public.chain_events ({_STREAM}, block_number, log_index)",
    f"""
CREATE TABLE public.indexer_checkpoints ({_KEY_COLUMNS}
    deploy_block_number bigint NOT NULL,
    block_number bigint NOT NULL,
    block_hash bytea NOT NULL,
    generation bigint NOT NULL DEFAULT 0,
    quarantine_reason varchar(64),
    CONSTRAINT pk_indexer_checkpoints PRIMARY KEY ({_STREAM}),
    CONSTRAINT fk_indexer_checkpoints_block FOREIGN KEY ({_STREAM}, block_number, block_hash)
        REFERENCES public.chain_blocks ({_STREAM}, block_number, block_hash) ON DELETE RESTRICT,
    CONSTRAINT fk_indexer_checkpoints_deploy_block FOREIGN KEY ({_STREAM}, deploy_block_number)
        REFERENCES public.chain_blocks ({_STREAM}, block_number) ON DELETE RESTRICT,
    {_key_check("indexer_checkpoints")},
    CONSTRAINT ck_indexer_checkpoints_position CHECK (deploy_block_number >= 0
        AND block_number >= deploy_block_number AND generation >= 0 AND octet_length(block_hash) = 32),
    CONSTRAINT ck_indexer_checkpoints_quarantine_reason CHECK (quarantine_reason ~ '^[A-Z][A-Z0-9_]{{0,63}}$')
)""",
    f"""
CREATE TABLE public.chain_escrows ({_KEY_COLUMNS}
    escrow_id bytea NOT NULL,
    payer bytea NOT NULL,
    payee bytea NOT NULL,
    amount numeric NOT NULL,
    expires_at bigint NOT NULL,
    state smallint NOT NULL,
    funding_tx_hash bytea NOT NULL,
    funding_log_index bigint NOT NULL,
    binding_tx_hash bytea,
    binding_log_index bigint,
    terminal_tx_hash bytea,
    terminal_log_index bigint,
    version bigint NOT NULL DEFAULT 1,
    CONSTRAINT pk_chain_escrows PRIMARY KEY ({_STREAM}, escrow_id),
    {_event_fk("chain_escrows", "funding_event", "funding_")},
    {_event_fk("chain_escrows", "binding_event", "binding_")},
    {_event_fk("chain_escrows", "terminal_event", "terminal_")},
    CONSTRAINT ck_chain_escrows_terms CHECK (
        octet_length(escrow_id) = 32 AND escrow_id <> decode(repeat('00', 32), 'hex')
        AND {_address("payer")} AND {_address("payee")} AND {_AMOUNT} AND expires_at >= 0),
    CONSTRAINT ck_chain_escrows_state_events CHECK (
        version >= 1
        AND (binding_tx_hash IS NULL) = (binding_log_index IS NULL)
        AND (terminal_tx_hash IS NULL) = (terminal_log_index IS NULL)
        AND ((state = 1 AND binding_tx_hash IS NULL AND terminal_tx_hash IS NULL)
            OR (state = 2 AND binding_tx_hash IS NOT NULL AND terminal_tx_hash IS NULL)
            OR (state = 3 AND binding_tx_hash IS NOT NULL AND terminal_tx_hash IS NOT NULL)
            OR (state = 4 AND terminal_tx_hash IS NOT NULL)))
)""",
    f"""
CREATE TABLE public.indexer_initialization_changes (
    chain_id bigint NOT NULL,
    tx_hash bytea NOT NULL,
    log_index bigint NOT NULL,
    contract bytea NOT NULL,
    deployment_id bytea NOT NULL,
    escrow_id bytea NOT NULL,
    change text NOT NULL,
    payer bytea,
    payee bytea,
    amount numeric,
    expires_at bigint,
    CONSTRAINT pk_indexer_initialization_changes PRIMARY KEY (chain_id, tx_hash, log_index),
    {_event_fk("indexer_initialization_changes", "event", "")},
    CONSTRAINT ck_indexer_initialization_changes_terms CHECK (
        change IN ('FUNDED', 'BOUND', 'PAID', 'REFUNDED')
        AND octet_length(escrow_id) = 32 AND escrow_id <> decode(repeat('00', 32), 'hex')
        AND CASE WHEN change = 'FUNDED'
            THEN num_nulls(payer, payee, amount, expires_at) = 0
                AND {_address("payer")} AND {_address("payee")} AND {_AMOUNT} AND expires_at >= 0
            ELSE num_nonnulls(payer, payee, amount, expires_at) = 0 END)
)""",
    f"CREATE INDEX ix_indexer_initialization_changes_stream ON public.indexer_initialization_changes ({_STREAM})",
)

_SAME_STREAM = "chain_id = NEW.chain_id AND contract = NEW.contract AND deployment_id = NEW.deployment_id"
# One lock per deployment key, held to the end of the transaction. The adapter takes the same one. Without it a writer
# that cannot yet see the checkpoint of a committing initialization could still append to the deployment block: its
# foreign key is checked after this guard and would find the block or event committed in between.
_LOCK_STREAM = (
    "PERFORM pg_advisory_xact_lock(hashtextextended('chain_index:' || NEW.chain_id::text || ':'"
    " || encode(NEW.contract, 'hex') || ':' || encode(NEW.deployment_id, 'hex'), 0));"
)
# FOR SHARE: a writer waits for a concurrent quarantine or advance, even if the adapter did not lock the row first.
_READ_CHECKPOINT = (
    f"{_LOCK_STREAM}\n    SELECT * INTO stream FROM public.indexer_checkpoints WHERE {_SAME_STREAM} FOR SHARE;"
)
_FROZEN_HISTORY = "FOUND AND (stream.quarantine_reason IS NOT NULL OR NEW.block_number <= stream.block_number)"


def _function(name: str, code: str, body: str, declare: str = "") -> list[str]:
    """``code`` is the error message; the trigger name is reported as the constraint."""
    return [
        f"""
CREATE FUNCTION public.{name}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $chain$
DECLARE
    refused boolean := false;
    {declare}
BEGIN
    {body}
    IF refused THEN
        RAISE EXCEPTION '{code}' USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$chain$
""",
        f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC",
    ]


_STREAM_ROW = "stream public.indexer_checkpoints%ROWTYPE;"

# (function, trigger, table, timing) in creation order; the bodies are below.
GUARDS = (
    ("fn_chain_blocks_guard_insert", "trg_chain_blocks_guard_insert", "chain_blocks", "BEFORE INSERT"),
    ("fn_chain_blocks_require_checkpoint", "trg_chain_blocks_require_checkpoint", "chain_blocks", "AFTER INSERT"),
    ("fn_chain_events_guard_insert", "trg_chain_events_guard_insert", "chain_events", "BEFORE INSERT"),
    ("fn_indexer_checkpoints_guard", "trg_indexer_checkpoints_guard", "indexer_checkpoints", "BEFORE INSERT OR UPDATE"),
    ("fn_chain_escrows_guard", "trg_chain_escrows_guard", "chain_escrows", "BEFORE INSERT OR UPDATE"),
    (
        "fn_indexer_initialization_changes_guard_insert",
        "trg_indexer_initialization_changes_guard_insert",
        "indexer_initialization_changes",
        "BEFORE INSERT",
    ),
    (
        "fn_indexer_initialization_changes_deploy_block",
        "trg_indexer_initialization_changes_deploy_block",
        "indexer_initialization_changes",
        "AFTER INSERT",
    ),
)
DEFERRED = ("trg_chain_blocks_require_checkpoint", "trg_indexer_initialization_changes_deploy_block")

FUNCTIONS = (
    *_function(
        "fn_chain_blocks_guard_insert",
        "chain_block_refused",
        f"""{_READ_CHECKPOINT}
    refused := {_FROZEN_HISTORY};
    IF NOT refused AND EXISTS (SELECT 1 FROM public.chain_blocks WHERE {_SAME_STREAM}) THEN
        refused := NOT EXISTS (SELECT 1 FROM public.chain_blocks WHERE {_SAME_STREAM}
            AND block_number = NEW.block_number - 1 AND block_hash = NEW.parent_hash);
    END IF;""",
        _STREAM_ROW,
    ),
    *_function(
        "fn_chain_blocks_require_checkpoint",
        "chain_block_without_checkpoint",
        f"""refused := NOT EXISTS (SELECT 1 FROM public.indexer_checkpoints
        WHERE {_SAME_STREAM} AND block_number >= NEW.block_number);""",
    ),
    *_function(
        "fn_chain_events_guard_insert",
        "chain_event_refused",
        f"""{_READ_CHECKPOINT}
    refused := {_FROZEN_HISTORY};""",
        _STREAM_ROW,
    ),
    *_function(
        "fn_indexer_checkpoints_guard",
        "indexer_checkpoint_refused",
        f"""IF TG_OP = 'INSERT' THEN
        {_LOCK_STREAM}
        refused := NEW.generation <> 0 OR NEW.quarantine_reason IS NOT NULL
            OR NEW.block_number <> NEW.deploy_block_number;
    ELSE
        refused := OLD.quarantine_reason IS NOT NULL
            OR (NEW.chain_id, NEW.contract, NEW.deployment_id, NEW.deploy_block_number)
                IS DISTINCT FROM (OLD.chain_id, OLD.contract, OLD.deployment_id, OLD.deploy_block_number)
            OR NEW.block_number < OLD.block_number
            OR (NEW.block_number = OLD.block_number AND NEW.block_hash <> OLD.block_hash)
            OR NEW.generation <> OLD.generation + (NEW.quarantine_reason IS NOT NULL)::int;
    END IF;""",
    ),
    *_function(
        "fn_chain_escrows_guard",
        "chain_escrow_refused",
        f"""{_READ_CHECKPOINT}
    refused := FOUND AND stream.quarantine_reason IS NOT NULL;
    IF TG_OP = 'INSERT' THEN
        refused := refused OR NEW.state <> 1 OR NEW.version <> 1;
    ELSE
        refused := refused
            OR (NEW.chain_id, NEW.contract, NEW.deployment_id, NEW.escrow_id, NEW.payer, NEW.payee, NEW.amount,
                NEW.expires_at, NEW.funding_tx_hash, NEW.funding_log_index)
                IS DISTINCT FROM (OLD.chain_id, OLD.contract, OLD.deployment_id, OLD.escrow_id, OLD.payer, OLD.payee,
                    OLD.amount, OLD.expires_at, OLD.funding_tx_hash, OLD.funding_log_index)
            OR NOT ((OLD.state = 1 AND NEW.state IN (2, 4)) OR (OLD.state = 2 AND NEW.state IN (3, 4)))
            OR NEW.version <> OLD.version + 1
            OR (OLD.binding_tx_hash IS NOT NULL
                AND (NEW.binding_tx_hash, NEW.binding_log_index)
                    IS DISTINCT FROM (OLD.binding_tx_hash, OLD.binding_log_index))
            OR (NEW.state = 4 AND OLD.binding_tx_hash IS NULL AND NEW.binding_tx_hash IS NOT NULL);
    END IF;""",
        _STREAM_ROW,
    ),
    *_function(
        "fn_indexer_initialization_changes_guard_insert",
        "indexer_initialization_closed",
        f"""{_LOCK_STREAM}
    refused := EXISTS (SELECT 1 FROM public.indexer_checkpoints WHERE {_SAME_STREAM});""",
    ),
    # At COMMIT, when the checkpoint fixes the deployment block: every initialization fact comes from that block.
    *_function(
        "fn_indexer_initialization_changes_deploy_block",
        "indexer_initialization_outside_deployment_block",
        """refused := NOT EXISTS (SELECT 1 FROM public.chain_events AS e
        JOIN public.indexer_checkpoints AS c ON c.chain_id = e.chain_id AND c.contract = e.contract
            AND c.deployment_id = e.deployment_id AND c.deploy_block_number = e.block_number
        WHERE e.chain_id = NEW.chain_id AND e.contract = NEW.contract AND e.deployment_id = NEW.deployment_id
            AND e.tx_hash = NEW.tx_hash AND e.log_index = NEW.log_index);""",
    ),
)


def trigger_statements() -> list[str]:
    statements = []
    for function, trigger, table, timing in GUARDS:
        kind, deferral = ("CONSTRAINT TRIGGER", " DEFERRABLE INITIALLY DEFERRED") if trigger in DEFERRED else ("TRIGGER", "")
        statements.append(
            f"CREATE {kind} {trigger} {timing} ON public.{table}{deferral}"
            f" FOR EACH ROW EXECUTE FUNCTION public.{function}()"
        )
    return statements


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"Chain index schema refused: {message}. The revision is rolled back as a whole; nothing was changed")


def grant(statement: str) -> None:
    for group, privilege, table, columns in INDEXER_GRANTS + RUNTIME_GRANTS:
        op.execute(statement.format(target=f"{privilege} ({', '.join(columns)})", table=table, group=group))


def indexer_problems(bind: sa.engine.Connection, script, *, granted: bool) -> list[str]:  # noqa: ANN001
    """What the Indexer roles can do against ``INDEXER_GRANTS``. Read-only, catalog only."""
    keys = script.get_revision(KEYS).module
    roles = list(
        bind.execute(
            sa.text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names) ORDER BY rolname"),
            {"names": [GROUP, LOGIN]},
        ).scalars()
    )
    expected = (
        {(privilege, table, column) for _, privilege, table, columns in INDEXER_GRANTS for column in columns}
        if granted
        else set()
    )
    found = keys.effective_findings(bind, roles, expected) + keys.ownership_findings(bind, roles)
    # A whole-table grant adds up to the same column privileges, so the entries themselves are checked too.
    found += [
        f"explicit table-wide privilege to {role} on {table}"
        for role, table in bind.execute(
            sa.text(
                "SELECT DISTINCT r.rolname, c.relname FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) AS a "
                "JOIN pg_roles r ON r.oid = a.grantee "
                "WHERE c.relnamespace = 'public'::regnamespace AND r.rolname = ANY(:roles) ORDER BY 1, 2"
            ),
            {"roles": roles},
        )
    ]
    return found


def verify(bind: sa.engine.Connection, script, *, granted: bool) -> None:  # noqa: ANN001
    """The state ``0019`` leaves, judged with ``0017``'s read-back, plus what this revision adds."""
    admin = script.get_revision(ADMIN).module
    predecessors = (
        admin.RUNTIME_GRANTS
        + script.get_revision(RECEIPT).module.RUNTIME_GRANTS
        + script.get_revision(PARENT).module.RUNTIME_GRANTS
    )
    admin.verify(bind, script, predecessors + (RUNTIME_GRANTS if granted else ()))
    found = indexer_problems(bind, script, granted=granted)
    if found:
        raise refuse(
            "Indexer privileges differ from the matrix: " + script.get_revision(MATRIX).module.report(found)
        )


def preflight(bind: sa.engine.Connection, script) -> None:  # noqa: ANN001
    script.get_revision(ADMIN).module.preflight(bind, script)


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
    if not bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": GROUP}).scalar():
        raise refuse(f"role {GROUP} not found; run the role bootstrap")
    verify(bind, script, granted=False)
    existing = sorted(
        bind.execute(
            sa.text("SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relname = ANY(:names)"),
            {"names": list(TABLES)},
        ).scalars()
    )
    if existing:
        raise refuse(f"these tables already exist: {existing!r}")

    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    for statement in (*DDL, *FUNCTIONS, *trigger_statements()):
        op.execute(statement)
    op.execute(
        "DO $$ BEGIN "
        f"EXECUTE format('GRANT CONNECT ON DATABASE %I TO {GROUP}', current_database()); "
        "END $$"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public TO {GROUP}")
    grant("GRANT {target} ON public.{table} TO {group}")
    verify(bind, script, granted=True)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    preflight(bind, script)
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute(f"LOCK TABLE {', '.join(f'public.{table}' for table in TABLES)} IN ACCESS EXCLUSIVE MODE")
    for table in TABLES:
        if bind.execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM public.{table})")).scalar():
            raise refuse(f"{table} holds rows; they are evidence and there is no override")
    for group, privilege, table, columns in RUNTIME_GRANTS:
        op.execute(f"REVOKE {privilege} ({', '.join(columns)}) ON public.{table} FROM {group}")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE public.{table}")
    for function, _, _, _ in GUARDS:
        op.execute(f"DROP FUNCTION public.{function}()")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {GROUP}")
    op.execute(
        "DO $$ BEGIN "
        f"EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM {GROUP}', current_database()); "
        "END $$"
    )
