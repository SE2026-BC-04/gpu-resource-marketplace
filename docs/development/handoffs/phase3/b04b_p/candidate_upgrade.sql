-- B04B-P provider registration projection: G3 CANDIDATE SQL (PROPOSED, NOT A MIGRATION).
--
-- Not an Alembic revision, no revision id is reserved, and nothing here is applied to any deployment. The migration lane
-- is a single lane after the accepted 0024 (DEC-P3-B04BP-PREPARATION-01). The native tests in
-- backend/tests/test_provider_registrations_candidate_postgres.py apply this file to a disposable database that is at
-- 0023_escrow_intent_schema, so every statement here is exercised as written. A later revision wraps these statements
-- in the 0020 to 0023 pattern (preflight, lock_timeout, privilege read-back before and after).
--
-- Source: docs/development/handoffs/phase3/TV2_B04B_P_G3_CANDIDATE.md.
-- Quoted identifiers are never used. Guards are SECURITY INVOKER, search_path = pg_catalog, every name qualified.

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
    CONSTRAINT ck_provider_registrations_identity CHECK (chain_id >= 0
        AND octet_length(contract) = 20 AND contract <> decode(repeat('00', 20), 'hex')
        AND octet_length(deployment_id) = 32 AND deployment_id <> decode(repeat('00', 32), 'hex')
        AND octet_length(provider_ref) = 32 AND provider_ref <> decode(repeat('00', 32), 'hex')),
    CONSTRAINT ck_provider_registrations_projection CHECK (chain_version >= 0 AND version >= 1
        AND (chain_version > 0 OR NOT chain_active)
        AND num_nonnulls(wallet, wallet_binding_id, wallet_binding_version, block_number, tx_hash, log_index)
            = CASE WHEN chain_version = 0 THEN 0 ELSE 6 END
        AND (wallet IS NULL OR (octet_length(wallet) = 20 AND wallet <> decode(repeat('00', 20), 'hex')))
        AND (wallet_binding_version IS NULL OR wallet_binding_version >= 1)
        AND (block_number IS NULL OR block_number >= 0)
        AND (tx_hash IS NULL OR octet_length(tx_hash) = 32)
        AND (log_index IS NULL OR log_index >= 0)),
    CONSTRAINT ck_provider_registrations_pending CHECK (
        (pending_action_id IS NULL
            AND num_nonnulls(pending_kind, pending_action_digest, pending_expected_version, pending_binding_id,
                pending_binding_version, pending_wallet) = 0)
        OR (pending_action_id IS NOT NULL
            AND octet_length(pending_action_id) = 32 AND pending_action_id <> decode(repeat('00', 32), 'hex')
            AND pending_kind IN ('REGISTER', 'UPDATE', 'DEACTIVATE', 'REACTIVATE')
            AND pending_action_digest IS NOT NULL AND octet_length(pending_action_digest) = 32
            AND pending_action_digest <> decode(repeat('00', 32), 'hex')
            AND pending_expected_version IS NOT NULL AND pending_expected_version >= 0
            AND (pending_kind = 'REGISTER') = (pending_expected_version = 0)
            AND CASE WHEN pending_kind = 'DEACTIVATE'
                THEN num_nonnulls(pending_binding_id, pending_binding_version, pending_wallet) = 0
                ELSE num_nonnulls(pending_binding_id, pending_binding_version, pending_wallet) = 3
                    AND pending_binding_version >= 1
                    AND octet_length(pending_wallet) = 20 AND pending_wallet <> decode(repeat('00', 20), 'hex')
            END))
);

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
    CONSTRAINT ck_indexer_stream_verifications_values CHECK (chain_id >= 0
        AND octet_length(contract) = 20 AND contract <> decode(repeat('00', 20), 'hex')
        AND octet_length(deployment_id) = 32 AND deployment_id <> decode(repeat('00', 32), 'hex')
        AND verified_block_number >= 0 AND octet_length(verified_block_hash) = 32 AND verified_generation >= 0)
);

-- Evidence guard. The database clock alone sets verified_at; a caller value is overwritten. A row can only describe the
-- checkpoint as it is at that moment, so a later advance or quarantine makes it stale without any write here.
CREATE FUNCTION public.fn_indexer_stream_verifications_guard() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $evidence$
DECLARE
    refused boolean := false;
    stream public.indexer_checkpoints%ROWTYPE;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('chain_index:' || NEW.chain_id::text || ':'
        || encode(NEW.contract, 'hex') || ':' || encode(NEW.deployment_id, 'hex'), 0));
    SELECT * INTO stream FROM public.indexer_checkpoints
        WHERE chain_id = NEW.chain_id AND contract = NEW.contract AND deployment_id = NEW.deployment_id;
    refused := NOT FOUND OR stream.quarantine_reason IS NOT NULL
        OR NEW.verified_block_number <> stream.block_number OR NEW.verified_block_hash <> stream.block_hash
        OR NEW.verified_generation <> stream.generation;
    IF TG_OP = 'UPDATE' THEN
        refused := refused
            OR (NEW.chain_id, NEW.contract, NEW.deployment_id) IS DISTINCT FROM (OLD.chain_id, OLD.contract, OLD.deployment_id)
            OR NEW.verified_block_number < OLD.verified_block_number
            OR NEW.verified_generation < OLD.verified_generation;
    END IF;
    IF refused THEN
        RAISE EXCEPTION 'indexer_stream_verification_refused'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
    NEW.verified_at := clock_timestamp();
    RETURN NEW;
END;
$evidence$;
REVOKE ALL ON FUNCTION public.fn_indexer_stream_verifications_guard() FROM PUBLIC;

-- Provider guard. Three row changes are legal and every other one is refused:
--   prepare  (INSERT, or UPDATE that sets a pending action on a row that has none): the Manager's durable intent.
--   apply    (UPDATE that clears the pending action and moves the finalized columns by exactly one version): the
--            Indexer's projection of the one verified finalized event of that pending action.
-- Topic0 values are those of abi/signatures.json (GPURegistry). Data is the ABI head encoding of the two non-indexed
-- parameters, uint64 version then bytes32 actionDigest, 64 bytes; this layout is standard ABI encoding and is listed as
-- a TV3 confirmation item.
CREATE FUNCTION public.fn_provider_registrations_guard() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $provider$
DECLARE
    refused boolean := false;
    stream public.indexer_checkpoints%ROWTYPE;
    ev public.chain_events%ROWTYPE;
    binding public.wallet_bindings%ROWTYPE;
    owner_user uuid;
    owner_held boolean;
    topic0 bytea;
    expected_topic0 bytea;
    event_wallet bytea;
    event_version numeric;
    first_topic integer;
BEGIN
    -- The registry stream fence, exclusive. Same key text as the 0020 guards and the adapter, so a shared reader waits.
    PERFORM pg_advisory_xact_lock(hashtextextended('chain_index:' || NEW.chain_id::text || ':'
        || encode(NEW.contract, 'hex') || ':' || encode(NEW.deployment_id, 'hex'), 0));
    SELECT * INTO stream FROM public.indexer_checkpoints
        WHERE chain_id = NEW.chain_id AND contract = NEW.contract AND deployment_id = NEW.deployment_id;
    IF FOUND AND stream.quarantine_reason IS NOT NULL THEN
        refused := true;
    END IF;

    IF TG_OP = 'INSERT' THEN
        refused := refused OR NEW.version <> 1 OR NEW.chain_version <> 0 OR NEW.chain_active
            OR NEW.pending_kind IS DISTINCT FROM 'REGISTER';
    ELSE
        refused := refused
            OR (NEW.id, NEW.worker_id, NEW.chain_id, NEW.contract, NEW.deployment_id, NEW.provider_ref)
                IS DISTINCT FROM (OLD.id, OLD.worker_id, OLD.chain_id, OLD.contract, OLD.deployment_id, OLD.provider_ref)
            OR NEW.version <> OLD.version + 1;
    END IF;

    IF NOT refused AND (TG_OP = 'INSERT' OR (OLD.pending_action_id IS NULL AND NEW.pending_action_id IS NOT NULL)) THEN
        -- prepare
        IF TG_OP = 'UPDATE' THEN
            refused := ROW(NEW.chain_version, NEW.chain_active, NEW.wallet, NEW.wallet_binding_id,
                    NEW.wallet_binding_version, NEW.block_number, NEW.tx_hash, NEW.log_index)
                IS DISTINCT FROM ROW(OLD.chain_version, OLD.chain_active, OLD.wallet, OLD.wallet_binding_id,
                    OLD.wallet_binding_version, OLD.block_number, OLD.tx_hash, OLD.log_index)
                OR NEW.pending_kind = 'REGISTER'
                OR NEW.pending_expected_version <> OLD.chain_version
                OR OLD.chain_version < 1
                OR (NEW.pending_kind IN ('UPDATE', 'DEACTIVATE') AND NOT OLD.chain_active)
                OR (NEW.pending_kind = 'REACTIVATE' AND OLD.chain_active);
        END IF;
        IF NOT refused THEN
            refused := NOT EXISTS (SELECT 1 FROM public.chain_actions AS a
                WHERE a.chain_id = NEW.chain_id AND a.target_contract = NEW.contract
                    AND a.deployment_id = NEW.deployment_id AND a.action_id = NEW.pending_action_id
                    AND a.expected_digest = NEW.pending_action_digest
                    AND a.kind = NEW.pending_kind || '_PROVIDER');
        END IF;
        IF NOT refused AND NEW.pending_kind <> 'DEACTIVATE' THEN
            -- Register, update and reactivate need an eligible Worker and its current ACTIVE binding. Deactivate needs
            -- neither, so it can never be blocked by a revoked wallet or a security hold.
            SELECT w.user_id, w.security_hold INTO owner_user, owner_held FROM public.workers AS w WHERE w.id = NEW.worker_id;
            SELECT * INTO binding FROM public.wallet_bindings WHERE id = NEW.pending_binding_id;
            refused := owner_user IS NULL OR owner_held OR NOT FOUND
                OR binding.state <> 'ACTIVE' OR binding.user_id <> owner_user OR binding.chain_id <> NEW.chain_id
                OR binding.version <> NEW.pending_binding_version OR binding.address <> NEW.pending_wallet;
        END IF;
    ELSIF NOT refused AND TG_OP = 'UPDATE' AND OLD.pending_action_id IS NOT NULL AND NEW.pending_action_id IS NULL THEN
        -- apply: exactly the verified finalized event of the pending action, nothing inferred from an address
        SELECT * INTO ev FROM public.chain_events
            WHERE chain_id = NEW.chain_id AND contract = NEW.contract AND deployment_id = NEW.deployment_id
                AND tx_hash = NEW.tx_hash AND log_index = NEW.log_index;
        refused := NOT FOUND OR NEW.block_number <> ev.block_number
            OR NEW.chain_version <> OLD.chain_version + 1 OR OLD.pending_expected_version + 1 <> NEW.chain_version
            OR (OLD.tx_hash IS NOT NULL AND (NEW.block_number, NEW.log_index) <= (OLD.block_number, OLD.log_index));
        IF NOT refused THEN
            first_topic := array_lower(ev.topics, 1);
            topic0 := ev.topics[first_topic];
            expected_topic0 := CASE OLD.pending_kind
                WHEN 'REGISTER' THEN decode('92afd7cab1ef5403ef75cd35b9a572550bc48b3c0ba16288db6a90ce0ffeb2d2', 'hex')
                WHEN 'UPDATE' THEN decode('51d6900ace108933d62c839dfd6510f0ae5690a8c4efbe9b2b7db5858e9a0fc1', 'hex')
                WHEN 'DEACTIVATE' THEN decode('a6f8aa18403defc236aa9c2c084d7904102f9e5d6739d43e2bd1a8e4161ecdfc', 'hex')
                WHEN 'REACTIVATE' THEN decode('608ce237c120f570457d3976ee35a327afd58fa4cb2ad526cc1f119e353f3091', 'hex')
            END;
            IF octet_length(ev.data) = 64 THEN
                event_version := 0;
                FOR i IN 24..31 LOOP
                    event_version := event_version * 256 + get_byte(ev.data, i);
                END LOOP;
            END IF;
            refused := topic0 IS DISTINCT FROM expected_topic0
                OR ev.topics[first_topic + 1] IS DISTINCT FROM NEW.provider_ref
                OR ev.action_id IS DISTINCT FROM OLD.pending_action_id
                OR ev.action_digest IS DISTINCT FROM OLD.pending_action_digest
                OR octet_length(ev.data) <> 64
                OR substring(ev.data FROM 1 FOR 24) <> decode(repeat('00', 24), 'hex')
                OR substring(ev.data FROM 33 FOR 32) <> OLD.pending_action_digest
                OR event_version <> NEW.chain_version;
        END IF;
        IF NOT refused THEN
            IF OLD.pending_kind = 'DEACTIVATE' THEN
                refused := cardinality(ev.topics) <> 3 OR ev.topics[first_topic + 2] <> ev.action_id
                    OR NOT OLD.chain_active OR NEW.chain_active
                    OR ROW(NEW.wallet, NEW.wallet_binding_id, NEW.wallet_binding_version)
                        IS DISTINCT FROM ROW(OLD.wallet, OLD.wallet_binding_id, OLD.wallet_binding_version);
            ELSE
                refused := cardinality(ev.topics) <> 4 OR ev.topics[first_topic + 3] <> ev.action_id
                    OR substring(ev.topics[first_topic + 2] FROM 1 FOR 12) <> decode(repeat('00', 12), 'hex');
                IF NOT refused THEN
                    event_wallet := substring(ev.topics[first_topic + 2] FROM 13 FOR 20);
                    refused := NOT NEW.chain_active
                        OR NEW.wallet IS DISTINCT FROM event_wallet OR event_wallet <> OLD.pending_wallet
                        OR NEW.wallet_binding_id IS DISTINCT FROM OLD.pending_binding_id
                        OR NEW.wallet_binding_version IS DISTINCT FROM OLD.pending_binding_version
                        OR (OLD.pending_kind = 'REGISTER' AND OLD.chain_version <> 0)
                        OR (OLD.pending_kind = 'UPDATE' AND NOT OLD.chain_active)
                        OR (OLD.pending_kind = 'REACTIVATE' AND OLD.chain_active);
                END IF;
            END IF;
        END IF;
    ELSIF NOT refused THEN
        refused := true;
    END IF;

    IF refused THEN
        RAISE EXCEPTION 'provider_registration_refused'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$provider$;
REVOKE ALL ON FUNCTION public.fn_provider_registrations_guard() FROM PUBLIC;

CREATE TRIGGER trg_indexer_stream_verifications_guard BEFORE INSERT OR UPDATE ON public.indexer_stream_verifications
    FOR EACH ROW EXECUTE FUNCTION public.fn_indexer_stream_verifications_guard();
CREATE TRIGGER trg_provider_registrations_guard BEFORE INSERT OR UPDATE ON public.provider_registrations
    FOR EACH ROW EXECUTE FUNCTION public.fn_provider_registrations_guard();

-- Grants (column grants only; nobody holds DELETE, TRUNCATE, REFERENCES or TRIGGER).
-- API: read-only to provider state.
GRANT SELECT (id, worker_id, chain_id, contract, deployment_id, provider_ref, chain_version, chain_active, wallet,
    wallet_binding_id, wallet_binding_version, block_number, tx_hash, log_index, version, pending_action_id, pending_kind,
    pending_action_digest, pending_expected_version, pending_binding_id, pending_binding_version, pending_wallet)
    ON public.provider_registrations TO gpm_api_rw;
-- Manager: creates the row and sets or replaces nothing else than the pending intent. NEW AUTHORITY, see section 9.2.
GRANT SELECT (id, worker_id, chain_id, contract, deployment_id, provider_ref, chain_version, chain_active, wallet,
    wallet_binding_id, wallet_binding_version, block_number, tx_hash, log_index, version, pending_action_id, pending_kind,
    pending_action_digest, pending_expected_version, pending_binding_id, pending_binding_version, pending_wallet)
    ON public.provider_registrations TO gpm_manager_rw;
GRANT INSERT (id, worker_id, chain_id, contract, deployment_id, provider_ref, pending_action_id, pending_kind,
    pending_action_digest, pending_expected_version, pending_binding_id, pending_binding_version, pending_wallet)
    ON public.provider_registrations TO gpm_manager_rw;
GRANT UPDATE (version, pending_action_id, pending_kind, pending_action_digest, pending_expected_version,
    pending_binding_id, pending_binding_version, pending_wallet)
    ON public.provider_registrations TO gpm_manager_rw;
-- Indexer: projects a verified finalized event and clears the pending intent in the same statement. NEW AUTHORITY.
GRANT SELECT (id, worker_id, chain_id, contract, deployment_id, provider_ref, chain_version, chain_active, wallet,
    wallet_binding_id, wallet_binding_version, block_number, tx_hash, log_index, version, pending_action_id, pending_kind,
    pending_action_digest, pending_expected_version, pending_binding_id, pending_binding_version, pending_wallet)
    ON public.provider_registrations TO gpm_indexer_rw;
GRANT UPDATE (chain_version, chain_active, wallet, wallet_binding_id, wallet_binding_version, block_number, tx_hash,
    log_index, version, pending_action_id, pending_kind, pending_action_digest, pending_expected_version,
    pending_binding_id, pending_binding_version, pending_wallet)
    ON public.provider_registrations TO gpm_indexer_rw;

-- Manager reads the Worker's account so the guard can check that the binding is that account's. NEW AUTHORITY: 0013 pins the
-- Manager's workers reads to id, security_hold and security_hold_version, so the rollout read-back must learn this column.
GRANT SELECT (user_id) ON public.workers TO gpm_manager_rw;

GRANT SELECT (chain_id, contract, deployment_id, verified_block_number, verified_block_hash, verified_generation,
    verified_at) ON public.indexer_stream_verifications TO gpm_api_rw, gpm_manager_rw, gpm_indexer_rw;
GRANT INSERT (chain_id, contract, deployment_id, verified_block_number, verified_block_hash, verified_generation)
    ON public.indexer_stream_verifications TO gpm_indexer_rw;
GRANT UPDATE (verified_block_number, verified_block_hash, verified_generation)
    ON public.indexer_stream_verifications TO gpm_indexer_rw;
