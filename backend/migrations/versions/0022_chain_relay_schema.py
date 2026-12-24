"""B04D relay: ``chain_actions``, ``chain_tx_attempts`` and ``chain_nonce_lanes`` with guards, rows and grants (PROPOSED).

Tables of ``TV2_B_FIN_SCHEMA_INTERFACE.md`` section 2.3, grants of section 3. ``chain_actions`` has row level security:
the API reads and inserts ``MINT_CLAIM``, the Manager inserts the four provider kinds, the Relayer reads and updates
all. ``BIND`` and ``SETTLE`` inserts wait for B-ADMIT and B-SETTLE, ``PUBLISH`` for the anchor slice. No login is
created. The downgrade refuses while a table of this revision holds a row.

Revision ID: 0022_chain_relay_schema
Revises: 0021_wallet_binding_schema
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common.db_roles import RoleNames

revision: str = "0022_chain_relay_schema"
down_revision: str | None = "0021_wallet_binding_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PARENT = "0021_wallet_binding_schema"
CHAIN = "0020_chain_index_schema"
STORAGE = "0019_storage_schema"
ADMIN = "0017_admin_aggregate_grants"
RECEIPT = "0018_signed_result_read_grants"
MATRIX = "0012_key_provisioning_grants"  # report()

LOCK_TIMEOUT = "5s"
APPROVED_HEADS = (revision, "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
GROUP = RoleNames().relay_group
LOGIN = RoleNames().relay_login
# Creation order; the reverse order drops them.
TABLES = ("chain_actions", "chain_nonce_lanes", "chain_tx_attempts")

_ACTION_IDENTITY = (
    "id chain_id target_contract deployment_id action_id kind selector calldata decision expected_digest business_id"
    " obligation_id"
)
_ACTION_CLOSE = "close_block_number close_block_hash close_digest precondition_code event_tx_hash event_log_index"
_ACTION_ALL = f"{_ACTION_IDENTITY} call_fingerprint state quarantine_reason due_at {_ACTION_CLOSE} version purged_at"
_ACTION_READ_SET = (
    "id chain_id target_contract deployment_id action_id kind expected_digest obligation_id call_fingerprint state"
)
_LANE_ALL = (
    "chain_id signer signer_role next_nonce open_nonce open_action_ref lease_owner lease_expires_at lease_generation"
    " quarantine_reason version"
)
_LANE_UPDATED = (
    "next_nonce open_nonce open_action_ref lease_owner lease_expires_at lease_generation quarantine_reason version"
)
_ATTEMPT_WRITTEN = (
    "id action_ref chain_id target_contract signer nonce signed_tx tx_hash replaces cleared_block_number"
    " cleared_block_hash"
)
_ATTEMPT_FINALITY = "outcome block_number block_hash receipt_status event_tx_hash event_log_index"


def _grant(group: str, privilege: str, table: str, columns: str) -> tuple[str, str, str, tuple[str, ...]]:
    return (group, privilege, table, tuple(columns.split()))


RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = tuple(
    _grant(group, privilege, "chain_actions", columns)
    for group in ("gpm_api_rw", "gpm_manager_rw")
    for privilege, columns in (("SELECT", _ACTION_READ_SET), ("INSERT", _ACTION_IDENTITY))
)
# The Relayer group is judged on its own. The chain reads are the ones 0020 deferred to this slice.
RELAY_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    _grant(GROUP, "SELECT", "chain_actions", _ACTION_ALL),
    _grant(GROUP, "UPDATE", "chain_actions", f"state quarantine_reason due_at {_ACTION_CLOSE} version"),
    _grant(GROUP, "SELECT", "chain_nonce_lanes", _LANE_ALL),
    _grant(GROUP, "INSERT", "chain_nonce_lanes", _LANE_ALL),
    _grant(GROUP, "UPDATE", "chain_nonce_lanes", _LANE_UPDATED),
    _grant(GROUP, "SELECT", "chain_tx_attempts", f"seq {_ATTEMPT_WRITTEN} {_ATTEMPT_FINALITY}"),
    _grant(GROUP, "INSERT", "chain_tx_attempts", _ATTEMPT_WRITTEN),
    _grant(GROUP, "UPDATE", "chain_tx_attempts", _ATTEMPT_FINALITY),
    _grant(
        GROUP, "SELECT", "indexer_checkpoints",
        "chain_id contract deployment_id deploy_block_number block_number block_hash generation quarantine_reason",
    ),
    _grant(
        GROUP, "SELECT", "chain_blocks",
        "chain_id contract deployment_id block_number block_hash parent_hash block_timestamp",
    ),
    _grant(
        GROUP, "SELECT", "chain_events",
        "chain_id tx_hash log_index contract deployment_id block_number block_hash topics data action_id action_digest",
    ),
    _grant(
        GROUP, "SELECT", "chain_escrows",
        "chain_id contract deployment_id escrow_id payer payee amount expires_at state funding_tx_hash"
        " funding_log_index binding_tx_hash binding_log_index terminal_tx_hash terminal_log_index version",
    ),
)

_PROVIDER = "'REGISTER_PROVIDER', 'UPDATE_PROVIDER', 'DEACTIVATE_PROVIDER', 'REACTIVATE_PROVIDER'"
_KINDS = f"'MINT_CLAIM', {_PROVIDER}, 'BIND', 'SETTLE', 'PUBLISH'"
_ZERO32 = "decode(repeat('00', 32), 'hex')"

# (name, group, command, using, check)
POLICIES = (
    ("pl_chain_actions_api_read", "gpm_api_rw", "SELECT", "kind = 'MINT_CLAIM'", None),
    ("pl_chain_actions_api_insert", "gpm_api_rw", "INSERT", None, "kind = 'MINT_CLAIM'"),
    ("pl_chain_actions_manager_read", "gpm_manager_rw", "SELECT",
     f"kind IN ('MINT_CLAIM', {_PROVIDER}, 'BIND', 'SETTLE')", None),
    ("pl_chain_actions_manager_insert", "gpm_manager_rw", "INSERT", None, f"kind IN ({_PROVIDER})"),
    ("pl_chain_actions_relay_read", GROUP, "SELECT", "true", None),
    ("pl_chain_actions_relay_update", GROUP, "UPDATE", "true", "true"),
)


def _bytes(column: str, size: int, *, zero: bool = False) -> str:
    nonzero = "" if zero else f" AND {column} <> decode(repeat('00', {size}), 'hex')"
    return f"octet_length({column}) = {size}{nonzero}"


DDL = (
    f"""
CREATE TABLE public.chain_actions (
    id uuid NOT NULL,
    chain_id bigint NOT NULL,
    target_contract bytea NOT NULL,
    deployment_id bytea NOT NULL,
    action_id bytea NOT NULL,
    kind varchar(24) NOT NULL,
    selector bytea NOT NULL,
    calldata bytea NOT NULL,
    call_fingerprint bytea NOT NULL,
    decision smallint,
    expected_digest bytea NOT NULL,
    business_id bytea NOT NULL,
    obligation_id uuid NOT NULL,
    state varchar(16) NOT NULL DEFAULT 'PENDING',
    quarantine_reason varchar(64),
    due_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    close_block_number bigint,
    close_block_hash bytea,
    close_digest bytea,
    precondition_code varchar(32),
    event_tx_hash bytea,
    event_log_index bigint,
    version bigint NOT NULL DEFAULT 1,
    purged_at timestamptz,
    CONSTRAINT pk_chain_actions PRIMARY KEY (id),
    CONSTRAINT uq_chain_actions_action UNIQUE (chain_id, target_contract, deployment_id, action_id),
    CONSTRAINT uq_chain_actions_target UNIQUE (id, chain_id, target_contract),
    CONSTRAINT ck_chain_actions_values CHECK (chain_id >= 0 AND {_bytes("target_contract", 20)}
        AND {_bytes("deployment_id", 32)} AND {_bytes("action_id", 32)} AND octet_length(selector) = 4
        AND substring(calldata FROM 1 FOR 4) = selector AND {_bytes("call_fingerprint", 32, zero=True)}
        AND {_bytes("expected_digest", 32)} AND {_bytes("business_id", 32)} AND version >= 1),
    CONSTRAINT ck_chain_actions_kind CHECK (kind IN ({_KINDS}) AND (kind = 'SETTLE') = (decision IS NOT NULL)
        AND (decision IS NULL OR decision IN (1, 2))),
    CONSTRAINT ck_chain_actions_state CHECK (state IN ('PENDING', 'SUCCEEDED', 'NOT_APPLICABLE', 'CONFLICT')
        AND (state = 'PENDING') = (close_block_number IS NULL)
        AND (close_block_number IS NULL) = (close_block_hash IS NULL)
        AND (close_block_number IS NULL) = (close_digest IS NULL)
        AND (state = 'SUCCEEDED') = (event_tx_hash IS NOT NULL)
        AND (event_tx_hash IS NULL) = (event_log_index IS NULL)
        AND (state = 'NOT_APPLICABLE') = (precondition_code IS NOT NULL)
        AND (state <> 'CONFLICT' OR quarantine_reason IS NOT NULL))
)""",
    "CREATE UNIQUE INDEX uq_chain_actions_obligation ON public.chain_actions (kind, obligation_id)"
    " WHERE kind IN ('BIND', 'SETTLE', 'PUBLISH')",
    "CREATE INDEX ix_chain_actions_due ON public.chain_actions (due_at, id)"
    " WHERE state = 'PENDING' AND quarantine_reason IS NULL",
    f"""
CREATE TABLE public.chain_nonce_lanes (
    chain_id bigint NOT NULL,
    signer bytea NOT NULL,
    signer_role varchar(24) NOT NULL,
    next_nonce bigint NOT NULL,
    open_nonce bigint,
    open_action_ref uuid,
    lease_owner varchar(128),
    lease_expires_at timestamptz,
    lease_generation bigint NOT NULL DEFAULT 0,
    quarantine_reason varchar(64),
    version bigint NOT NULL DEFAULT 1,
    CONSTRAINT pk_chain_nonce_lanes PRIMARY KEY (chain_id, signer),
    CONSTRAINT fk_chain_nonce_lanes_open_action FOREIGN KEY (open_action_ref)
        REFERENCES public.chain_actions (id) ON DELETE RESTRICT,
    CONSTRAINT ck_chain_nonce_lanes_values CHECK (chain_id >= 0 AND {_bytes("signer", 20)} AND next_nonce >= 0
        AND lease_generation >= 0 AND version >= 1
        AND signer_role IN ('FAUCET_MINTER', 'REGISTRAR', 'BINDER', 'SETTLEMENT', 'ANCHOR_PUBLISHER')),
    CONSTRAINT ck_chain_nonce_lanes_open CHECK ((open_nonce IS NULL) = (open_action_ref IS NULL)
        AND (open_nonce IS NULL OR (open_nonce >= 0 AND open_nonce < next_nonce))),
    CONSTRAINT ck_chain_nonce_lanes_lease CHECK ((lease_owner IS NULL) = (lease_expires_at IS NULL))
)""",
    f"""
CREATE TABLE public.chain_tx_attempts (
    id uuid NOT NULL,
    seq bigint GENERATED ALWAYS AS IDENTITY,
    action_ref uuid NOT NULL,
    chain_id bigint NOT NULL,
    target_contract bytea NOT NULL,
    signer bytea NOT NULL,
    nonce bigint NOT NULL,
    signed_tx bytea NOT NULL,
    tx_hash bytea NOT NULL,
    replaces uuid,
    cleared_block_number bigint,
    cleared_block_hash bytea,
    outcome varchar(20) NOT NULL DEFAULT 'UNRESOLVED',
    block_number bigint,
    block_hash bytea,
    receipt_status smallint,
    event_tx_hash bytea,
    event_log_index bigint,
    CONSTRAINT pk_chain_tx_attempts PRIMARY KEY (id),
    CONSTRAINT fk_chain_tx_attempts_action FOREIGN KEY (action_ref, chain_id, target_contract)
        REFERENCES public.chain_actions (id, chain_id, target_contract) ON DELETE RESTRICT,
    CONSTRAINT fk_chain_tx_attempts_lane FOREIGN KEY (chain_id, signer)
        REFERENCES public.chain_nonce_lanes (chain_id, signer) ON DELETE RESTRICT,
    CONSTRAINT fk_chain_tx_attempts_replaces FOREIGN KEY (replaces)
        REFERENCES public.chain_tx_attempts (id) ON DELETE RESTRICT,
    CONSTRAINT uq_chain_tx_attempts_hash UNIQUE (chain_id, tx_hash),
    CONSTRAINT uq_chain_tx_attempts_replaces UNIQUE (replaces),
    CONSTRAINT ck_chain_tx_attempts_values CHECK (nonce >= 0 AND octet_length(signed_tx) > 0
        AND {_bytes("tx_hash", 32)} AND (cleared_block_number IS NULL) = (cleared_block_hash IS NULL)),
    CONSTRAINT ck_chain_tx_attempts_outcome CHECK (CASE outcome
        WHEN 'MINED_SUCCESS' THEN block_number IS NOT NULL AND block_hash IS NOT NULL
            AND receipt_status IS NOT DISTINCT FROM 1 AND event_tx_hash IS NOT NULL AND event_log_index IS NOT NULL
        WHEN 'MINED_REVERTED' THEN block_number IS NOT NULL AND block_hash IS NOT NULL
            AND receipt_status IS NOT DISTINCT FROM 0 AND event_tx_hash IS NULL AND event_log_index IS NULL
        ELSE outcome IN ('UNRESOLVED', 'CANNOT_TAKE_EFFECT') AND block_number IS NULL AND block_hash IS NULL
            AND receipt_status IS NULL AND event_tx_hash IS NULL AND event_log_index IS NULL
        END)
)""",
    "CREATE UNIQUE INDEX uq_chain_tx_attempts_mined ON public.chain_tx_attempts (chain_id, signer, nonce)"
    " WHERE outcome IN ('MINED_SUCCESS', 'MINED_REVERTED')",
    "CREATE INDEX ix_chain_tx_attempts_action ON public.chain_tx_attempts (action_ref, seq)",
)


def _function(name: str, code: str, body: str) -> tuple[str, str]:
    """``code`` is the error message; the trigger name is reported as the constraint."""
    return (
        f"""
CREATE FUNCTION public.{name}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $relay$
DECLARE
    refused boolean := false;
BEGIN
    {body}
    IF refused THEN
        RAISE EXCEPTION '{code}' USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$relay$
""",
        f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC",
    )


# R215-07: uint32 length before each field, in the order of the port's ``call_fingerprint``.
_FRAMED = " || ".join(
    f"int4send(octet_length({value})) || {value}"
    for value in (
        "int8send(NEW.chain_id)",
        "NEW.target_contract",
        "NEW.deployment_id",
        "NEW.action_id",
        "convert_to(NEW.kind, 'UTF8')",
        "NEW.selector",
        "NEW.calldata",
        "COALESCE(int8send(NEW.decision::bigint), ''::bytea)",
        "NEW.expected_digest",
        "NEW.business_id",
        "uuid_send(NEW.obligation_id)",
    )
)
_STREAM_OF_ACTION = (
    "chain_id = NEW.chain_id AND contract = NEW.target_contract AND deployment_id = NEW.deployment_id"
)
_SIBLING_MINED = (
    "EXISTS (SELECT 1 FROM public.chain_tx_attempts WHERE chain_id = NEW.chain_id AND signer = NEW.signer"
    " AND nonce = NEW.nonce AND action_ref = NEW.action_ref AND outcome IN ('MINED_SUCCESS', 'MINED_REVERTED'))"
)

# (function, trigger, table) in creation order.
GUARDS = (
    ("fn_chain_actions_guard", "trg_chain_actions_guard", "chain_actions"),
    ("fn_chain_nonce_lanes_guard", "trg_chain_nonce_lanes_guard", "chain_nonce_lanes"),
    ("fn_chain_tx_attempts_guard", "trg_chain_tx_attempts_guard", "chain_tx_attempts"),
)

FUNCTIONS = (
    *_function(
        "fn_chain_actions_guard",
        "chain_action_refused",
        f"""IF TG_OP = 'INSERT' THEN
        refused := NEW.state <> 'PENDING' OR NEW.version <> 1 OR NEW.quarantine_reason IS NOT NULL
            OR NEW.close_block_number IS NOT NULL OR NEW.purged_at IS NOT NULL;
        NEW.call_fingerprint := sha256(convert_to('GPM:CHAIN-ACTION:V1', 'UTF8') || '\\x0a'::bytea || {_FRAMED});
    ELSE
        refused := OLD.state <> 'PENDING' OR NEW.version <> OLD.version + 1
            OR (OLD.quarantine_reason IS NOT NULL AND NEW.quarantine_reason IS DISTINCT FROM OLD.quarantine_reason)
            OR (NEW.id, NEW.chain_id, NEW.target_contract, NEW.deployment_id, NEW.action_id, NEW.kind, NEW.selector,
                NEW.calldata, NEW.call_fingerprint, NEW.decision, NEW.expected_digest, NEW.business_id,
                NEW.obligation_id, NEW.purged_at)
                IS DISTINCT FROM (OLD.id, OLD.chain_id, OLD.target_contract, OLD.deployment_id, OLD.action_id,
                    OLD.kind, OLD.selector, OLD.calldata, OLD.call_fingerprint, OLD.decision, OLD.expected_digest,
                    OLD.business_id, OLD.obligation_id, OLD.purged_at);
        IF NOT refused AND NEW.state <> 'PENDING' THEN
            refused := NOT EXISTS (SELECT 1 FROM public.chain_blocks WHERE {_STREAM_OF_ACTION}
                    AND block_number = NEW.close_block_number AND block_hash = NEW.close_block_hash)
                OR NOT EXISTS (SELECT 1 FROM public.indexer_checkpoints WHERE {_STREAM_OF_ACTION}
                    AND block_number >= NEW.close_block_number AND quarantine_reason IS NULL)
                OR EXISTS (SELECT 1 FROM public.chain_tx_attempts WHERE action_ref = NEW.id
                    AND GREATEST(block_number, cleared_block_number) > NEW.close_block_number);
            IF NEW.state = 'SUCCEEDED' THEN
                refused := refused OR NEW.close_digest IS DISTINCT FROM NEW.expected_digest
                    OR EXISTS (SELECT 1 FROM public.chain_tx_attempts WHERE action_ref = NEW.id
                        AND outcome = 'UNRESOLVED')
                    OR NOT EXISTS (SELECT 1 FROM public.chain_events WHERE {_STREAM_OF_ACTION}
                        AND tx_hash = NEW.event_tx_hash AND log_index = NEW.event_log_index
                        AND action_id = NEW.action_id AND action_digest = NEW.expected_digest
                        AND block_number <= NEW.close_block_number);
            ELSIF NEW.state = 'NOT_APPLICABLE' THEN
                refused := refused OR NEW.close_digest IS DISTINCT FROM {_ZERO32}
                    OR NOT COALESCE(CASE
                        WHEN NEW.kind = 'BIND' THEN NEW.precondition_code IN ('ESCROW_STATE_PASSED', 'ESCROW_EXPIRED')
                        WHEN NEW.kind = 'SETTLE' THEN NEW.precondition_code = 'ESCROW_STATE_PASSED'
                        WHEN NEW.kind = 'MINT_CLAIM' THEN NEW.precondition_code = 'CLAIM_EXPIRED'
                        WHEN NEW.kind IN ('UPDATE_PROVIDER', 'DEACTIVATE_PROVIDER', 'REACTIVATE_PROVIDER')
                            THEN NEW.precondition_code = 'PROVIDER_VERSION_PASSED'
                    END, false)
                    OR EXISTS (SELECT 1 FROM public.chain_tx_attempts WHERE action_ref = NEW.id
                        AND outcome IN ('UNRESOLVED', 'MINED_SUCCESS'));
            ELSE
                refused := refused OR NEW.close_digest IS NOT DISTINCT FROM NEW.expected_digest
                    OR NEW.close_digest IS NOT DISTINCT FROM {_ZERO32};
            END IF;
        END IF;
    END IF;""",
    ),
    *_function(
        "fn_chain_nonce_lanes_guard",
        "chain_lane_refused",
        """IF TG_OP = 'INSERT' THEN
        refused := NEW.version <> 1 OR NEW.lease_generation <> 0 OR NEW.open_nonce IS NOT NULL
            OR NEW.lease_owner IS NOT NULL OR NEW.quarantine_reason IS NOT NULL;
    ELSE
        refused := (NEW.chain_id, NEW.signer, NEW.signer_role) IS DISTINCT FROM (OLD.chain_id, OLD.signer, OLD.signer_role)
            OR NEW.version <> OLD.version + 1
            OR (OLD.quarantine_reason IS NOT NULL AND NEW.quarantine_reason IS DISTINCT FROM OLD.quarantine_reason);
        IF NEW.lease_generation <> OLD.lease_generation THEN
            -- A new lease: one step up, and another owner only after the old lease ran out.
            refused := refused OR NEW.lease_generation <> OLD.lease_generation + 1 OR NEW.lease_owner IS NULL
                OR (NEW.lease_owner IS DISTINCT FROM OLD.lease_owner
                    AND COALESCE(clock_timestamp() < OLD.lease_expires_at, false))
                OR (NEW.next_nonce, NEW.open_nonce, NEW.open_action_ref)
                    IS DISTINCT FROM (OLD.next_nonce, OLD.open_nonce, OLD.open_action_ref);
        ELSIF (NEW.lease_owner, NEW.lease_expires_at) IS DISTINCT FROM (OLD.lease_owner, OLD.lease_expires_at) THEN
            refused := true;
        ELSIF (NEW.next_nonce, NEW.open_nonce, NEW.open_action_ref)
                IS DISTINCT FROM (OLD.next_nonce, OLD.open_nonce, OLD.open_action_ref) THEN
            refused := refused OR NOT COALESCE(clock_timestamp() < OLD.lease_expires_at, false);
            IF OLD.open_nonce IS NULL THEN
                refused := refused OR NEW.open_nonce IS DISTINCT FROM OLD.next_nonce
                    OR NEW.next_nonce <> OLD.next_nonce + 1
                    OR NOT EXISTS (SELECT 1 FROM public.chain_actions WHERE id = NEW.open_action_ref
                        AND state = 'PENDING' AND quarantine_reason IS NULL);
            ELSE
                refused := refused OR NEW.open_nonce IS NOT NULL OR NEW.next_nonce <> OLD.next_nonce
                    OR NOT EXISTS (SELECT 1 FROM public.chain_tx_attempts WHERE chain_id = OLD.chain_id
                        AND signer = OLD.signer AND nonce = OLD.open_nonce AND action_ref = OLD.open_action_ref
                        AND outcome IN ('MINED_SUCCESS', 'MINED_REVERTED'));
            END IF;
        END IF;
    END IF;""",
    ),
    *_function(
        "fn_chain_tx_attempts_guard",
        "chain_attempt_refused",
        f"""IF TG_OP = 'INSERT' THEN
        refused := NEW.outcome <> 'UNRESOLVED'
            OR NOT EXISTS (SELECT 1 FROM public.chain_nonce_lanes l JOIN public.chain_actions a ON a.id = NEW.action_ref
                WHERE l.chain_id = NEW.chain_id AND l.signer = NEW.signer AND l.open_nonce = NEW.nonce
                    AND l.open_action_ref = NEW.action_ref AND l.quarantine_reason IS NULL
                    AND clock_timestamp() < l.lease_expires_at AND a.state = 'PENDING' AND a.quarantine_reason IS NULL
                    AND l.signer_role = CASE
                        WHEN a.kind = 'MINT_CLAIM' THEN 'FAUCET_MINTER'
                        WHEN a.kind IN ({_PROVIDER}) THEN 'REGISTRAR'
                        WHEN a.kind = 'BIND' THEN 'BINDER'
                        WHEN a.kind = 'SETTLE' THEN 'SETTLEMENT'
                        ELSE 'ANCHOR_PUBLISHER' END);
        IF NEW.replaces IS NULL THEN
            refused := refused OR EXISTS (SELECT 1 FROM public.chain_tx_attempts WHERE action_ref = NEW.action_ref
                    AND outcome NOT IN ('MINED_REVERTED', 'CANNOT_TAKE_EFFECT'))
                OR (NEW.cleared_block_number IS NOT NULL)
                    <> EXISTS (SELECT 1 FROM public.chain_tx_attempts WHERE action_ref = NEW.action_ref);
        ELSE
            refused := refused OR NEW.cleared_block_number IS NOT NULL
                OR NOT EXISTS (SELECT 1 FROM public.chain_tx_attempts WHERE id = NEW.replaces
                    AND action_ref = NEW.action_ref AND signer = NEW.signer AND nonce = NEW.nonce
                    AND outcome = 'UNRESOLVED');
        END IF;
    ELSE
        refused := OLD.outcome <> 'UNRESOLVED' OR NEW.outcome = 'UNRESOLVED'
            OR (NEW.id, NEW.seq, NEW.action_ref, NEW.chain_id, NEW.target_contract, NEW.signer, NEW.nonce,
                NEW.signed_tx, NEW.tx_hash, NEW.replaces, NEW.cleared_block_number, NEW.cleared_block_hash)
                IS DISTINCT FROM (OLD.id, OLD.seq, OLD.action_ref, OLD.chain_id, OLD.target_contract, OLD.signer,
                    OLD.nonce, OLD.signed_tx, OLD.tx_hash, OLD.replaces, OLD.cleared_block_number,
                    OLD.cleared_block_hash)
            OR NOT EXISTS (SELECT 1 FROM public.chain_nonce_lanes WHERE chain_id = OLD.chain_id
                AND signer = OLD.signer AND clock_timestamp() < lease_expires_at)
            OR (NEW.outcome = 'CANNOT_TAKE_EFFECT' AND NOT {_SIBLING_MINED});
    END IF;""",
    ),
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"Chain relay schema refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


def _verify(bind: sa.engine.Connection, script, *, granted: bool) -> None:  # noqa: ANN001
    """API and Manager with ``0017``'s read-back; the Relayer group against this matrix alone."""
    admin = script.get_revision(ADMIN).module
    predecessors = (
        admin.RUNTIME_GRANTS
        + script.get_revision(RECEIPT).module.RUNTIME_GRANTS
        + script.get_revision(STORAGE).module.RUNTIME_GRANTS
        + script.get_revision(CHAIN).module.RUNTIME_GRANTS
        + script.get_revision(PARENT).module.RUNTIME_GRANTS
    )
    admin.verify(bind, script, predecessors + (RUNTIME_GRANTS if granted else ()))

    keys = script.get_revision(script.get_revision(CHAIN).module.KEYS).module
    roles = list(
        bind.execute(
            sa.text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names) ORDER BY rolname"),
            {"names": [GROUP, LOGIN]},
        ).scalars()
    )
    expected = (
        {(privilege, table, column) for _, privilege, table, columns in RELAY_GRANTS for column in columns}
        if granted
        else set()
    )
    found = keys.effective_findings(bind, roles, expected) + keys.ownership_findings(bind, roles)
    if found:
        raise refuse(
            "Relayer privileges differ from the matrix: " + script.get_revision(MATRIX).module.report(found)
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
    if not bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": GROUP}).scalar():
        raise refuse(f"role {GROUP} not found; run the role bootstrap")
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
    op.execute("ALTER TABLE public.chain_actions ENABLE ROW LEVEL SECURITY")
    for name, group, verb, using, check in POLICIES:
        clauses = (f" USING ({using})" if using else "") + (f" WITH CHECK ({check})" if check else "")
        op.execute(f"CREATE POLICY {name} ON public.chain_actions FOR {verb} TO {group}{clauses}")
    op.execute(
        "DO $$ BEGIN "
        f"EXECUTE format('GRANT CONNECT ON DATABASE %I TO {GROUP}', current_database()); "
        "END $$"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public TO {GROUP}")
    for group, privilege, table, columns in RUNTIME_GRANTS + RELAY_GRANTS:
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
    for table in ("indexer_checkpoints", "chain_blocks", "chain_events", "chain_escrows"):
        columns = next(c for _, _, name, c in RELAY_GRANTS if name == table)
        op.execute(f"REVOKE SELECT ({', '.join(columns)}) ON public.{table} FROM {GROUP}")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE public.{table}")
    for function, _, _ in GUARDS:
        op.execute(f"DROP FUNCTION public.{function}()")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {GROUP}")
    op.execute(
        "DO $$ BEGIN "
        f"EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM {GROUP}', current_database()); "
        "END $$"
    )
