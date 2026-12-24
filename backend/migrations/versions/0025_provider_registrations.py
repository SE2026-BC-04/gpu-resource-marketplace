"""B04B-P provider registration projection and Indexer stream verification (PROPOSED).

``docs/development/handoffs/phase3/TV2_B04B_P_PROVIDER_REGISTRATION.md`` (#285) and ``TV2_B04B_P_G3_CANDIDATE.md``,
under ``DEC-P3-B04BP-PREPARATION-01``, ``DEC-P3-B04BP-CANDIDATE-02`` and ``DEC-P3-B04BP-G3-03``. Applying this revision to
a deployment is not authorized by the scoped G3 implementation grant.

Adds ``provider_registrations`` (the one provider store: a finalized projection written only by the Indexer from a
verified registry event, and a pending intent the Manager sets and the matching event clears) and
``indexer_stream_verifications`` (the one freshness observation per stream). No role, login, extension or ``DELETE``.

Both guards are ``SECURITY INVOKER``. They do not take the registry stream fence: they require that the writer already
holds it (and, for a Manager prepare, the Worker fence and the account wallet lock), so a direct SQL writer can never
create the reverse lock edge. A writer that did not take the locks first is refused, not blocked.

Runtime privileges: API reads; Manager reads, inserts the identity and pending columns, updates the pending columns and
``version``; Indexer reads and updates the finalized and pending columns of the provider store and writes the stream
verification. ``gpm_manager_rw`` also gets ``SELECT (user_id)`` on ``workers`` and ``SELECT (precondition_code)`` on
``chain_actions``. The last one is read by the guard when the Manager clears a pending Update, Deactivate or Reactivate
whose action the relay closed ``NOT_APPLICABLE`` / ``PROVIDER_VERSION_PASSED`` (no event follows such a close). A register
is never cleared that way. A forward ``BEFORE UPDATE`` trigger on ``indexer_checkpoints`` (``0020`` is not rewritten)
requires the writer to hold the registry stream fence, so a checkpoint advance or quarantine can never overtake a provider
or verification writer, whichever order they arrive in.

The downgrade refuses while either table holds a row: the rows are evidence and there is no override.

Revision ID: 0025_provider_registrations
Revises: 0024_listing_versions
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common import rollout_readiness

revision: str = "0025_provider_registrations"
down_revision: str | None = "0024_listing_versions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PARENT = "0024_listing_versions"
LISTING = "0024_listing_versions"
INTENT = "0023_escrow_intent_schema"
WALLET = "0021_wallet_binding_schema"
CHAIN_PARENTS = (
    "0018_signed_result_read_grants",
    "0019_storage_schema",
    "0020_chain_index_schema",
    "0021_wallet_binding_schema",
    "0022_chain_relay_schema",
)
ADMIN = "0017_admin_aggregate_grants"
CHAIN = "0020_chain_index_schema"

LOCK_TIMEOUT = "10s"
APPROVED_HEADS = (revision, "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
API_GROUP = "gpm_api_rw"
MANAGER_GROUP = "gpm_manager_rw"
INDEXER_GROUP = "gpm_indexer_rw"
TABLES = ("provider_registrations", "indexer_stream_verifications")  # creation order
FUNCTIONS = ("fn_provider_registrations_guard", "fn_indexer_stream_verifications_guard", "fn_indexer_checkpoints_fence")
TRIGGERS = (
    ("provider_registrations", "trg_provider_registrations_guard"),
    ("indexer_stream_verifications", "trg_indexer_stream_verifications_guard"),
    ("indexer_checkpoints", "trg_indexer_checkpoints_fence"),
)

PROVIDER_COLUMNS = (
    "id worker_id chain_id contract deployment_id provider_ref chain_version chain_active wallet wallet_binding_id"
    " wallet_binding_version block_number tx_hash log_index version pending_action_id pending_kind"
    " pending_action_digest pending_expected_version pending_binding_id pending_binding_version pending_wallet"
).split()
PENDING_COLUMNS = (
    "pending_action_id pending_kind pending_action_digest pending_expected_version pending_binding_id"
    " pending_binding_version pending_wallet"
).split()
FINALIZED_COLUMNS = (
    "chain_version chain_active wallet wallet_binding_id wallet_binding_version block_number tx_hash log_index"
).split()
IDENTITY_COLUMNS = "id worker_id chain_id contract deployment_id provider_ref".split()
EVIDENCE_COLUMNS = (
    "chain_id contract deployment_id verified_block_number verified_block_hash verified_generation verified_at"
).split()
EVIDENCE_WRITTEN = "verified_block_number verified_block_hash verified_generation".split()


def _grant(group: str, privilege: str, table: str, columns: Sequence[str]) -> tuple[str, str, str, tuple[str, ...]]:
    return (group, privilege, table, tuple(columns))


# API and Manager, in the shape of revision 0007 (read back by the shared matrix check).
RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    _grant(API_GROUP, "SELECT", "provider_registrations", PROVIDER_COLUMNS),
    _grant(MANAGER_GROUP, "SELECT", "provider_registrations", PROVIDER_COLUMNS),
    _grant(MANAGER_GROUP, "INSERT", "provider_registrations", IDENTITY_COLUMNS + PENDING_COLUMNS),
    _grant(MANAGER_GROUP, "UPDATE", "provider_registrations", ["version", *PENDING_COLUMNS]),
    _grant(API_GROUP, "SELECT", "indexer_stream_verifications", EVIDENCE_COLUMNS),
    _grant(MANAGER_GROUP, "SELECT", "indexer_stream_verifications", EVIDENCE_COLUMNS),
    # The Worker's account, so a binding can be matched with the account that owns the Worker. 0013 pins the Manager's
    # reads of workers to id, security_hold and security_hold_version; this is the one column added.
    _grant(MANAGER_GROUP, "SELECT", "workers", ["user_id"]),
    # The no-event end of a pending Update, Deactivate or Reactivate: the guard reads the relay's close of the action
    # (state is already in the Manager's read set; the row policy of 0022 already shows it provider kinds only).
    _grant(MANAGER_GROUP, "SELECT", "chain_actions", ["precondition_code"]),
)
# The Indexer group is judged on its own, as in 0020 and 0021.
INDEXER_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    _grant(INDEXER_GROUP, "SELECT", "provider_registrations", PROVIDER_COLUMNS),
    _grant(INDEXER_GROUP, "UPDATE", "provider_registrations", [*FINALIZED_COLUMNS, "version", *PENDING_COLUMNS]),
    _grant(INDEXER_GROUP, "SELECT", "indexer_stream_verifications", EVIDENCE_COLUMNS),
    _grant(INDEXER_GROUP, "INSERT", "indexer_stream_verifications", ["chain_id", "contract", "deployment_id", *EVIDENCE_WRITTEN]),
    _grant(INDEXER_GROUP, "UPDATE", "indexer_stream_verifications", EVIDENCE_WRITTEN),
)

_ZERO20 = "decode(repeat('00', 20), 'hex')"
_ZERO32 = "decode(repeat('00', 32), 'hex')"

DDL = (
    f"""
CREATE TABLE public.provider_registrations (
    id uuid NOT NULL,
    worker_id uuid NOT NULL,
    chain_id bigint NOT NULL,
    contract bytea NOT NULL,
    deployment_id bytea NOT NULL,
    provider_ref bytea NOT NULL,
    chain_version bigint NOT NULL DEFAULT 0,
    chain_active boolean NOT NULL DEFAULT false,
    wallet bytea,
    wallet_binding_id uuid,
    wallet_binding_version bigint,
    block_number bigint,
    tx_hash bytea,
    log_index bigint,
    version bigint NOT NULL DEFAULT 1,
    pending_action_id bytea,
    pending_kind varchar(10),
    pending_action_digest bytea,
    pending_expected_version bigint,
    pending_binding_id uuid,
    pending_binding_version bigint,
    pending_wallet bytea,
    CONSTRAINT pk_provider_registrations PRIMARY KEY (id),
    CONSTRAINT uq_provider_registrations_ref UNIQUE (chain_id, contract, deployment_id, provider_ref),
    CONSTRAINT uq_provider_registrations_worker UNIQUE (chain_id, contract, deployment_id, worker_id),
    CONSTRAINT fk_provider_registrations_worker FOREIGN KEY (worker_id)
        REFERENCES public.workers (id) ON DELETE RESTRICT,
    CONSTRAINT fk_provider_registrations_binding FOREIGN KEY (wallet_binding_id)
        REFERENCES public.wallet_bindings (id) ON DELETE RESTRICT,
    CONSTRAINT fk_provider_registrations_pending_binding FOREIGN KEY (pending_binding_id)
        REFERENCES public.wallet_bindings (id) ON DELETE RESTRICT,
    CONSTRAINT fk_provider_registrations_event FOREIGN KEY (chain_id, contract, deployment_id, tx_hash, log_index)
        REFERENCES public.chain_events (chain_id, contract, deployment_id, tx_hash, log_index) ON DELETE RESTRICT,
    CONSTRAINT fk_provider_registrations_action FOREIGN KEY (chain_id, contract, deployment_id, pending_action_id)
        REFERENCES public.chain_actions (chain_id, target_contract, deployment_id, action_id) ON DELETE RESTRICT,
    CONSTRAINT ck_provider_registrations_identity CHECK (coalesce(chain_id >= 0
        AND octet_length(contract) = 20 AND contract <> {_ZERO20}
        AND octet_length(deployment_id) = 32 AND deployment_id <> {_ZERO32}
        AND octet_length(provider_ref) = 32 AND provider_ref <> {_ZERO32}, false)),
    CONSTRAINT ck_provider_registrations_projection CHECK (coalesce(chain_version >= 0 AND version >= 1
        AND (chain_version > 0 OR NOT chain_active)
        AND num_nonnulls(wallet, wallet_binding_id, wallet_binding_version, block_number, tx_hash, log_index)
            = CASE WHEN chain_version = 0 THEN 0 ELSE 6 END
        AND (wallet IS NULL OR (octet_length(wallet) = 20 AND wallet <> {_ZERO20}))
        AND (wallet_binding_version IS NULL OR wallet_binding_version >= 1)
        AND (block_number IS NULL OR block_number >= 0)
        AND (tx_hash IS NULL OR octet_length(tx_hash) = 32)
        AND (log_index IS NULL OR log_index >= 0), false)),
    CONSTRAINT ck_provider_registrations_pending CHECK (coalesce(
        (pending_action_id IS NULL
            AND num_nonnulls(pending_kind, pending_action_digest, pending_expected_version, pending_binding_id,
                pending_binding_version, pending_wallet) = 0)
        OR (pending_action_id IS NOT NULL
            AND octet_length(pending_action_id) = 32 AND pending_action_id <> {_ZERO32}
            AND pending_kind IS NOT NULL
            AND pending_kind IN ('REGISTER', 'UPDATE', 'DEACTIVATE', 'REACTIVATE')
            AND pending_action_digest IS NOT NULL AND octet_length(pending_action_digest) = 32
            AND pending_action_digest <> {_ZERO32}
            AND pending_expected_version IS NOT NULL AND pending_expected_version >= 0
            AND (pending_kind = 'REGISTER') = (pending_expected_version = 0)
            AND CASE WHEN pending_kind = 'DEACTIVATE'
                THEN num_nonnulls(pending_binding_id, pending_binding_version, pending_wallet) = 0
                ELSE num_nonnulls(pending_binding_id, pending_binding_version, pending_wallet) = 3
                    AND pending_binding_version >= 1
                    AND octet_length(pending_wallet) = 20 AND pending_wallet <> {_ZERO20}
            END), false))
)""",
    # A pending action belongs to one registration, and an action id is never pending on two rows.
    "CREATE UNIQUE INDEX uq_provider_registrations_pending_action ON public.provider_registrations"
    " (chain_id, contract, deployment_id, pending_action_id) WHERE pending_action_id IS NOT NULL",
    f"""
CREATE TABLE public.indexer_stream_verifications (
    chain_id bigint NOT NULL,
    contract bytea NOT NULL,
    deployment_id bytea NOT NULL,
    verified_block_number bigint NOT NULL,
    verified_block_hash bytea NOT NULL,
    verified_generation bigint NOT NULL,
    verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT pk_indexer_stream_verifications PRIMARY KEY (chain_id, contract, deployment_id),
    CONSTRAINT fk_indexer_stream_verifications_checkpoint FOREIGN KEY (chain_id, contract, deployment_id)
        REFERENCES public.indexer_checkpoints (chain_id, contract, deployment_id) ON DELETE RESTRICT,
    CONSTRAINT fk_indexer_stream_verifications_block
        FOREIGN KEY (chain_id, contract, deployment_id, verified_block_number, verified_block_hash)
        REFERENCES public.chain_blocks (chain_id, contract, deployment_id, block_number, block_hash)
        ON DELETE RESTRICT,
    CONSTRAINT ck_indexer_stream_verifications_values CHECK (coalesce(chain_id >= 0
        AND octet_length(contract) = 20 AND contract <> {_ZERO20}
        AND octet_length(deployment_id) = 32 AND deployment_id <> {_ZERO32}
        AND verified_block_number >= 0 AND octet_length(verified_block_hash) = 32 AND verified_generation >= 0, false))
)""",
)


def _held(key: str, modes: str) -> str:
    """Proof that this backend holds the advisory lock ``key`` in one of ``modes`` (as 0015 does for the Worker lock)."""
    return (
        "EXISTS (SELECT 1 FROM pg_catalog.pg_locks k"
        " JOIN pg_catalog.pg_database d ON d.oid = k.database AND d.datname = pg_catalog.current_database()"
        " WHERE k.locktype = 'advisory' AND k.granted AND k.pid = pg_catalog.pg_backend_pid() AND k.objsubid = 1"
        f" AND k.mode IN ({modes})"
        f" AND ((k.classid::bigint << 32) | k.objid::bigint) = pg_catalog.hashtextextended({key}, 0))"
    )


_STREAM_KEY = (
    "'chain_index:' || NEW.chain_id::text || ':' || pg_catalog.encode(NEW.contract, 'hex') || ':'"
    " || pg_catalog.encode(NEW.deployment_id, 'hex')"
)
_WORKER_KEY = "'gpm:worker-key:' || NEW.worker_id::text"
_WALLET_KEY = "'wallet:' || owner_user::text || ':' || NEW.chain_id::text"
_EXCLUSIVE = "'ExclusiveLock'"
_ANY = "'ShareLock', 'ExclusiveLock'"

# The text between the dollar quotes is what ``pg_proc.prosrc`` keeps; the readiness probe pins its SHA-256. Every
# refusal condition is wrapped in ``coalesce(..., true)``: a NULL (UNKNOWN) result is a refusal, never an acceptance.
EVIDENCE_BODY = f"""
DECLARE
    refused boolean := false;
    stream public.indexer_checkpoints%ROWTYPE;
BEGIN
    IF NOT {_held(_STREAM_KEY, _EXCLUSIVE)} THEN
        RAISE EXCEPTION 'indexer_stream_verification_fence_not_held'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
    PERFORM pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended({_STREAM_KEY}, 0));
    SELECT * INTO stream FROM public.indexer_checkpoints
        WHERE chain_id = NEW.chain_id AND contract = NEW.contract AND deployment_id = NEW.deployment_id;
    refused := NOT FOUND
        OR coalesce(stream.quarantine_reason IS NOT NULL
            OR NEW.verified_block_number <> stream.block_number OR NEW.verified_block_hash <> stream.block_hash
            OR NEW.verified_generation <> stream.generation, true);
    IF TG_OP = 'UPDATE' THEN
        refused := refused OR coalesce(
            (NEW.chain_id, NEW.contract, NEW.deployment_id) IS DISTINCT FROM (OLD.chain_id, OLD.contract, OLD.deployment_id)
            OR NEW.verified_block_number < OLD.verified_block_number
            OR NEW.verified_generation < OLD.verified_generation, true);
    END IF;
    IF refused THEN
        RAISE EXCEPTION 'indexer_stream_verification_refused'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
    NEW.verified_at := pg_catalog.clock_timestamp();
    RETURN NEW;
END;
"""

# A forward trigger on the existing checkpoint table (0020 is not rewritten). Every advance and quarantine must already hold
# the registry stream fence the Indexer store takes first; a writer that did not is refused at once, not blocked.
FENCE_BODY = f"""
BEGIN
    IF NOT {_held(_STREAM_KEY.replace("NEW.", "OLD."), _EXCLUSIVE)} THEN
        RAISE EXCEPTION 'indexer_checkpoint_fence_not_held'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
"""

PROVIDER_BODY = f"""
DECLARE
    refused boolean := false;
    stream public.indexer_checkpoints%ROWTYPE;
    ev public.chain_events%ROWTYPE;
    binding public.wallet_bindings%ROWTYPE;
    owner_user uuid;
    owner_held boolean;
    expected_topic0 bytea;
    event_wallet bytea;
    event_version numeric;
    first_topic integer;
BEGIN
    IF NOT {_held(_STREAM_KEY, _EXCLUSIVE)} THEN
        RAISE EXCEPTION 'provider_registration_fence_not_held'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
    PERFORM pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended({_STREAM_KEY}, 0));
    SELECT * INTO stream FROM public.indexer_checkpoints
        WHERE chain_id = NEW.chain_id AND contract = NEW.contract AND deployment_id = NEW.deployment_id;
    refused := NOT FOUND OR coalesce(stream.quarantine_reason IS NOT NULL, true);

    IF TG_OP = 'INSERT' THEN
        refused := refused OR coalesce(NEW.version <> 1 OR NEW.chain_version <> 0 OR NEW.chain_active
            OR NEW.pending_kind IS DISTINCT FROM 'REGISTER', true);
    ELSE
        refused := refused OR coalesce(
            (NEW.id, NEW.worker_id, NEW.chain_id, NEW.contract, NEW.deployment_id, NEW.provider_ref)
                IS DISTINCT FROM (OLD.id, OLD.worker_id, OLD.chain_id, OLD.contract, OLD.deployment_id, OLD.provider_ref)
            OR NEW.version <> OLD.version + 1, true);
    END IF;

    IF NOT refused AND (TG_OP = 'INSERT' OR (OLD.pending_action_id IS NULL AND NEW.pending_action_id IS NOT NULL)) THEN
        -- prepare: the Manager's durable intent. Worker fence first, then the stream fence (held above), then the wallet.
        refused := NOT {_held(_WORKER_KEY, _ANY)};
        IF TG_OP = 'UPDATE' THEN
            refused := refused OR coalesce(
                ROW(NEW.chain_version, NEW.chain_active, NEW.wallet, NEW.wallet_binding_id,
                    NEW.wallet_binding_version, NEW.block_number, NEW.tx_hash, NEW.log_index)
                    IS DISTINCT FROM ROW(OLD.chain_version, OLD.chain_active, OLD.wallet, OLD.wallet_binding_id,
                    OLD.wallet_binding_version, OLD.block_number, OLD.tx_hash, OLD.log_index)
                OR NEW.pending_kind IS NULL OR NEW.pending_kind NOT IN ('UPDATE', 'DEACTIVATE', 'REACTIVATE')
                OR NEW.pending_expected_version <> OLD.chain_version
                OR OLD.chain_version < 1
                OR (NEW.pending_kind IN ('UPDATE', 'DEACTIVATE') AND NOT OLD.chain_active)
                OR (NEW.pending_kind = 'REACTIVATE' AND OLD.chain_active), true);
        END IF;
        IF NOT refused THEN
            -- The action is this registration's own, still open, with the digest and kind of the intent. The
            -- obligation is the registration row; business id and selector are the relay builder's (TV3 vectors).
            refused := NOT EXISTS (SELECT 1 FROM public.chain_actions AS a
                WHERE a.chain_id = NEW.chain_id AND a.target_contract = NEW.contract
                    AND a.deployment_id = NEW.deployment_id AND a.action_id = NEW.pending_action_id
                    AND a.expected_digest = NEW.pending_action_digest
                    AND a.kind = NEW.pending_kind || '_PROVIDER'
                    AND a.obligation_id = NEW.id AND a.state = 'PENDING');
        END IF;
        IF NOT refused AND NEW.pending_kind <> 'DEACTIVATE' THEN
            -- Deactivate needs neither an ACTIVE wallet nor a clear Worker, so it is never blocked by either.
            SELECT w.user_id, w.security_hold INTO owner_user, owner_held FROM public.workers AS w WHERE w.id = NEW.worker_id;
            refused := NOT FOUND OR coalesce(owner_user IS NULL OR owner_held, true);
            IF NOT refused THEN
                refused := NOT {_held(_WALLET_KEY, _EXCLUSIVE)};
            END IF;
            IF NOT refused THEN
                SELECT * INTO binding FROM public.wallet_bindings WHERE id = NEW.pending_binding_id;
                refused := NOT FOUND OR coalesce(binding.state <> 'ACTIVE' OR binding.user_id <> owner_user
                    OR binding.chain_id <> NEW.chain_id OR binding.version <> NEW.pending_binding_version
                    OR binding.address <> NEW.pending_wallet, true);
            END IF;
        END IF;
    ELSIF NOT refused AND TG_OP = 'UPDATE' AND OLD.pending_action_id IS NOT NULL AND NEW.pending_action_id IS NULL
        AND ROW(NEW.chain_version, NEW.chain_active, NEW.wallet, NEW.wallet_binding_id, NEW.wallet_binding_version,
            NEW.block_number, NEW.tx_hash, NEW.log_index)
            IS NOT DISTINCT FROM ROW(OLD.chain_version, OLD.chain_active, OLD.wallet, OLD.wallet_binding_id,
            OLD.wallet_binding_version, OLD.block_number, OLD.tx_hash, OLD.log_index) THEN
        -- clear: the no-event end. Only the relay's close of this registration's own action as NOT_APPLICABLE with
        -- PROVIDER_VERSION_PASSED (0022 admits that code for Update, Deactivate and Reactivate alone, and only with a
        -- verified close block on an unquarantined stream), never for a register. Nothing finalized changes. The
        -- evidence is the same whichever role writes: a role that cannot read chain_actions fails closed.
        refused := coalesce(OLD.pending_kind = 'REGISTER', true)
            OR NOT EXISTS (SELECT 1 FROM public.chain_actions AS a
                WHERE a.chain_id = OLD.chain_id AND a.target_contract = OLD.contract
                    AND a.deployment_id = OLD.deployment_id AND a.action_id = OLD.pending_action_id
                    AND a.expected_digest = OLD.pending_action_digest
                    AND a.kind = OLD.pending_kind || '_PROVIDER'
                    AND a.obligation_id = OLD.id AND a.state = 'NOT_APPLICABLE'
                    AND a.precondition_code = 'PROVIDER_VERSION_PASSED');
    ELSIF NOT refused AND TG_OP = 'UPDATE' AND OLD.pending_action_id IS NOT NULL AND NEW.pending_action_id IS NULL THEN
        -- apply: exactly the verified finalized event of the pending action, nothing inferred from an address
        SELECT * INTO ev FROM public.chain_events
            WHERE chain_id = NEW.chain_id AND contract = NEW.contract AND deployment_id = NEW.deployment_id
                AND tx_hash = NEW.tx_hash AND log_index = NEW.log_index;
        refused := NOT FOUND OR coalesce(NEW.block_number <> ev.block_number
            OR NEW.chain_version <> OLD.chain_version + 1 OR OLD.pending_expected_version + 1 <> NEW.chain_version
            OR (OLD.tx_hash IS NOT NULL AND (NEW.block_number, NEW.log_index) <= (OLD.block_number, OLD.log_index)),
            true);
        IF NOT refused THEN
            -- The event lies on the verified finalized boundary: the stream's observation is the current checkpoint
            -- head, generation and hash, and the event is at or below it.
            refused := NOT EXISTS (SELECT 1 FROM public.indexer_stream_verifications v
                WHERE v.chain_id = NEW.chain_id AND v.contract = NEW.contract AND v.deployment_id = NEW.deployment_id
                    AND v.verified_block_number = stream.block_number AND v.verified_block_hash = stream.block_hash
                    AND v.verified_generation = stream.generation AND v.verified_block_number >= ev.block_number);
        END IF;
        IF NOT refused THEN
            first_topic := pg_catalog.array_lower(ev.topics, 1);
            expected_topic0 := CASE OLD.pending_kind
                WHEN 'REGISTER' THEN decode('92afd7cab1ef5403ef75cd35b9a572550bc48b3c0ba16288db6a90ce0ffeb2d2', 'hex')
                WHEN 'UPDATE' THEN decode('51d6900ace108933d62c839dfd6510f0ae5690a8c4efbe9b2b7db5858e9a0fc1', 'hex')
                WHEN 'DEACTIVATE' THEN decode('a6f8aa18403defc236aa9c2c084d7904102f9e5d6739d43e2bd1a8e4161ecdfc', 'hex')
                WHEN 'REACTIVATE' THEN decode('608ce237c120f570457d3976ee35a327afd58fa4cb2ad526cc1f119e353f3091', 'hex')
            END;
            IF pg_catalog.octet_length(ev.data) = 64 THEN
                event_version := 0;
                FOR i IN 24..31 LOOP
                    event_version := event_version * 256 + pg_catalog.get_byte(ev.data, i);
                END LOOP;
            END IF;
            refused := coalesce(ev.topics[first_topic] IS DISTINCT FROM expected_topic0
                OR ev.topics[first_topic + 1] IS DISTINCT FROM NEW.provider_ref
                OR ev.action_id IS DISTINCT FROM OLD.pending_action_id
                OR ev.action_digest IS DISTINCT FROM OLD.pending_action_digest
                OR pg_catalog.octet_length(ev.data) <> 64
                OR pg_catalog.substr(ev.data, 1, 24) <> decode(repeat('00', 24), 'hex')
                OR pg_catalog.substr(ev.data, 33, 32) <> OLD.pending_action_digest
                OR event_version <> NEW.chain_version, true);
        END IF;
        IF NOT refused THEN
            IF OLD.pending_kind = 'DEACTIVATE' THEN
                -- wallet-free: no wallet in the event, the finalized wallet and binding stay as they were
                refused := coalesce(pg_catalog.cardinality(ev.topics) <> 3 OR ev.topics[first_topic + 2] <> ev.action_id
                    OR NOT OLD.chain_active OR NEW.chain_active
                    OR ROW(NEW.wallet, NEW.wallet_binding_id, NEW.wallet_binding_version)
                        IS DISTINCT FROM ROW(OLD.wallet, OLD.wallet_binding_id, OLD.wallet_binding_version), true);
            ELSE
                refused := coalesce(pg_catalog.cardinality(ev.topics) <> 4 OR ev.topics[first_topic + 3] <> ev.action_id
                    OR pg_catalog.substr(ev.topics[first_topic + 2], 1, 12) <> decode(repeat('00', 12), 'hex'), true);
                IF NOT refused THEN
                    event_wallet := pg_catalog.substr(ev.topics[first_topic + 2], 13, 20);
                    refused := coalesce(NOT NEW.chain_active
                        OR NEW.wallet IS DISTINCT FROM event_wallet OR event_wallet <> OLD.pending_wallet
                        OR NEW.wallet_binding_id IS DISTINCT FROM OLD.pending_binding_id
                        OR NEW.wallet_binding_version IS DISTINCT FROM OLD.pending_binding_version
                        OR (OLD.pending_kind = 'REGISTER' AND OLD.chain_version <> 0)
                        OR (OLD.pending_kind = 'UPDATE' AND NOT OLD.chain_active)
                        OR (OLD.pending_kind = 'REACTIVATE' AND OLD.chain_active), true);
                END IF;
            END IF;
        END IF;
    ELSE
        refused := true;
    END IF;

    IF refused THEN
        RAISE EXCEPTION 'provider_registration_refused'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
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
    _function("fn_provider_registrations_guard", "provider", PROVIDER_BODY),
    _function("fn_indexer_stream_verifications_guard", "evidence", EVIDENCE_BODY),
    _function("fn_indexer_checkpoints_fence", "fence", FENCE_BODY),
)
TRIGGER_SQL = (
    "CREATE TRIGGER trg_provider_registrations_guard BEFORE INSERT OR UPDATE ON public.provider_registrations"
    " FOR EACH ROW EXECUTE FUNCTION public.fn_provider_registrations_guard()",
    "CREATE TRIGGER trg_indexer_stream_verifications_guard BEFORE INSERT OR UPDATE ON public.indexer_stream_verifications"
    " FOR EACH ROW EXECUTE FUNCTION public.fn_indexer_stream_verifications_guard()",
    "CREATE TRIGGER trg_indexer_checkpoints_fence BEFORE UPDATE ON public.indexer_checkpoints"
    " FOR EACH ROW EXECUTE FUNCTION public.fn_indexer_checkpoints_fence()",
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"Provider registrations refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


def _admin_verify(bind: sa.engine.Connection, script, added: tuple) -> None:  # noqa: ANN001
    """``0017``'s read-back, with the guards of 0024 known.

    ``admin.verify`` judges the guards of revisions 0003 to 0015 only, so a database at 0024 reads as drift: it has the
    Listing version trigger and the conditional quote guard. This is the same check with those guards added; nothing
    else differs.
    """
    admin = script.get_revision(ADMIN).module
    parent = script.get_revision(admin.PARENT).module
    matrix = script.get_revision(parent.MATRIX).module
    script.get_revision(parent.READER).module.check_privileges(
        bind, matrix, parent.base_grants(script, matrix) + parent.RUNTIME_GRANTS + added
    )
    keys = script.get_revision(parent.KEYS).module
    hold = script.get_revision(parent.HOLD).module
    keys.check_provisioning(bind, matrix, keys.PROVISION_GRANTS + hold.PROVISION_GRANTS, granted=True)
    problems: list[str] = []
    drift = rollout_readiness.role_definition_problems(bind)
    if drift:
        problems.append("roles differ from the approved definition: " + matrix.report(drift))
    problems += script.get_revision(parent.RECOVERY).module.recovery_problems(bind)
    guards = rollout_readiness.GUARDS + rollout_readiness.LISTING_VERSION_GUARDS + rollout_readiness.QUOTE_GUARDS
    problems += [
        str(problem)
        for problem in rollout_readiness.guard_problems(bind, guards)
        + rollout_readiness.unique_key_problems(bind)
        + rollout_readiness.hold_problems(bind)
    ]
    problems += script.get_revision(admin.PURGE).module.purge_problems(bind, script, granted=True)
    problems += [str(problem) for problem in rollout_readiness.dispute_problems(bind)]
    if any(grant[2] == rollout_readiness.ADMIN_VIEW for grant in added):
        problems += [str(problem) for problem in rollout_readiness.admin_view_problems(bind)]
    if problems:
        raise refuse("privileges or guards differ from the matrix: " + matrix.report(problems))


def _verify(bind: sa.engine.Connection, script, *, granted: bool) -> None:  # noqa: ANN001
    """API and Manager with 0017's read-back; the Indexer group against the 0020 and 0021 matrices plus this one."""
    admin = script.get_revision(ADMIN).module
    predecessors = admin.RUNTIME_GRANTS
    for earlier in (*CHAIN_PARENTS, INTENT, LISTING):
        predecessors += script.get_revision(earlier).module.RUNTIME_GRANTS
    _admin_verify(bind, script, predecessors + (RUNTIME_GRANTS if granted else ()))

    chain = script.get_revision(CHAIN).module
    keys = script.get_revision(chain.KEYS).module
    roles = list(
        bind.execute(
            sa.text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names) ORDER BY rolname"),
            {"names": [chain.GROUP, chain.LOGIN]},
        ).scalars()
    )
    expected = {
        (privilege, table, column)
        for _, privilege, table, columns in (
            chain.INDEXER_GRANTS
            + script.get_revision(WALLET).module.INDEXER_GRANTS
            + (INDEXER_GRANTS if granted else ())
        )
        for column in columns
    }
    found = keys.effective_findings(bind, roles, expected) + keys.ownership_findings(bind, roles)
    if found:
        raise refuse("Indexer privileges differ from the matrix: " + script.get_revision(chain.MATRIX).module.report(found))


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
            sa.text(
                "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relname = ANY(:names)"
                " UNION ALL SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace"
                " AND proname = ANY(:functions)"
            ),
            {"names": list(TABLES), "functions": list(FUNCTIONS)},
        ).scalars()
    )
    if existing:
        raise refuse(f"these objects already exist: {existing!r}")

    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    for statement in DDL:
        op.execute(statement)
    for group, privilege, table, columns in RUNTIME_GRANTS + INDEXER_GRANTS:
        op.execute(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {group}")
    for statement in FUNCTION_SQL:
        op.execute(statement)
    for name in FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC")
    for statement in TRIGGER_SQL:
        op.execute(statement)
    _verify(bind, script, granted=True)
    problems = rollout_readiness.provider_registration_problems(bind)
    if problems:
        raise refuse("the tables or guards differ from the reviewed definition: " + ", ".join(map(str, problems)))


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    script.get_revision(ADMIN).module.preflight(bind, script)
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute(
        "LOCK TABLE public.provider_registrations, public.indexer_stream_verifications IN ACCESS EXCLUSIVE MODE"
    )
    held = bind.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM public.provider_registrations)"
            " OR EXISTS (SELECT 1 FROM public.indexer_stream_verifications)"
        )
    ).scalar_one()
    if held:
        raise refuse("a provider registration or a stream verification exists; they are evidence and there is no override")
    for table, trigger in TRIGGERS:
        op.execute(f"DROP TRIGGER {trigger} ON public.{table}")
    for name in FUNCTIONS:
        op.execute(f"DROP FUNCTION public.{name}()")
    op.execute("REVOKE SELECT (user_id) ON public.workers FROM gpm_manager_rw")
    op.execute("REVOKE SELECT (precondition_code) ON public.chain_actions FROM gpm_manager_rw")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE public.{table}")
