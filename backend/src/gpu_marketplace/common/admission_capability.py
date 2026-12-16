"""The B-ADMIT capability: two ``SECURITY DEFINER`` functions, the owner-based decision guard and the inert C-3 pair.

Revision ``0026_b_admit_admission`` installs exactly these statements (``INSTALL``, one statement each) and the privileges
of ``OWNER_GRANTS``. Source of the function bodies for the readiness fingerprints and for the native tests. Nothing here
activates a funded path: the manifest pin returns no row, the cutover marker is ``NULL`` and the abort gate is ``false``.

The boundary (``TV2_B_ADMIT_G3_CANDIDATE.md`` revision 4, ``DEC-P3-BADMIT-G3-02``): the decision columns of ``escrow_intents``
and the funded ``jobs`` insert are written by exactly two ``SECURITY DEFINER`` functions owned by the dedicated ``NOLOGIN``
role ``gpm_admission_owner``; no runtime role holds a direct ``UPDATE (state, decided_at, job_id)``.

* ``fn_admit_intent``: ``EXECUTE`` for ``gpm_api_rw`` only.
* ``fn_abort_intent``: ``EXECUTE`` for ``gpm_manager_rw`` only; fails closed until the abort gate is activated.

The provider and payee fence and the registry stream evidence of B04B-P (``DEC-P3-BADMIT-CLOSEOUT-05``) are read by
``fn_admit_intent`` for a NEW admission only, from the two inert trusted inputs below. Not here: the funded cutover value
(G4), the admitted pin lifecycle (B-CLEAN) and the settlement obligation (B-SETTLE).
"""

from __future__ import annotations

import re

OWNER = "gpm_admission_owner"

ADMIT_SIGNATURE = (
    "public.fn_admit_intent(uuid, uuid, uuid, uuid, uuid, integer, integer, bigint, text, text, text, text)"
)
ABORT_SIGNATURE = "public.fn_abort_intent(uuid)"

# C-1: the decision guard. A decision write is legal only in the context of the capability that owns it: the invoker is
# the owner of the admit function (for ADMITTED) or of the abort function (for ABORTED_NO_JOB). Under SECURITY DEFINER
# ``current_user`` is that owner; a runtime login (or a role it can SET) is never the owner.
DECISION_GUARD = f"""
CREATE FUNCTION public.fn_escrow_intents_guard_decision() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $decision$
BEGIN
    IF NEW.state = OLD.state AND (NEW.decided_at, NEW.job_id) IS DISTINCT FROM (OLD.decided_at, OLD.job_id)
        OR NEW.state = 'PENDING'
        OR NEW.state = 'ADMITTED' AND (OLD.state <> 'PENDING' OR OLD.quote_committed_at IS NULL
            OR OLD.signature IS NULL OR NEW.job_id IS NULL OR NEW.decided_at IS NULL
            OR current_user::text IS DISTINCT FROM (
                SELECT pg_catalog.pg_get_userbyid(p.proowner)::text FROM pg_catalog.pg_proc p
                 WHERE p.oid = '{ADMIT_SIGNATURE}'::pg_catalog.regprocedure))
        OR NEW.state = 'ABORTED_NO_JOB' AND (OLD.state <> 'PENDING' OR NEW.job_id IS NOT NULL
            OR NEW.decided_at IS NULL
            OR current_user::text IS DISTINCT FROM (
                SELECT pg_catalog.pg_get_userbyid(p.proowner)::text FROM pg_catalog.pg_proc p
                 WHERE p.oid = '{ABORT_SIGNATURE}'::pg_catalog.regprocedure)) THEN
        RAISE EXCEPTION 'escrow_intent_decision_refused' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = 'trg_escrow_intents_guard_decision';
    END IF;
    RETURN NEW;
END;
$decision$;
REVOKE ALL ON FUNCTION public.fn_escrow_intents_guard_decision() FROM PUBLIC;
CREATE TRIGGER trg_escrow_intents_guard_decision BEFORE UPDATE ON public.escrow_intents
    FOR EACH ROW WHEN (NEW.state IS DISTINCT FROM OLD.state OR (NEW.decided_at, NEW.job_id) IS DISTINCT FROM
                       (OLD.decided_at, OLD.job_id))
    EXECUTE FUNCTION public.fn_escrow_intents_guard_decision();
"""

# The guard reads the two functions, so it is created after them (see ``INSTALL`` order).
# The manifest pin of the JobEscrow stream and of the EscrowBound kind topic. No table: the body is installed by the
# deployment from the validated manifest, like the cutover marker. Shipped inert: no row means "not pinned", and the
# admit function then fails closed. Only the definer owner calls it; no runtime role holds ``EXECUTE``.
PIN_FUNCTION = """
CREATE FUNCTION public.fn_job_escrow_pin() RETURNS TABLE (p_chain bigint, p_contract bytea, p_deployment bytea,
    p_bound_topic bytea)
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $pin$ SELECT NULL::bigint, NULL::bytea, NULL::bytea, NULL::bytea WHERE false $pin$;
REVOKE ALL ON FUNCTION public.fn_job_escrow_pin() FROM PUBLIC;
"""




# The registry stream (GPURegistry) of the validated manifest and its freshness bound. Both are the deployment's and ship
# inert: no row means "not pinned" and ``NULL`` means "no approved bound", and a NEW funded admission then refuses.
# Neither is an argument and neither is a session setting. Only the definer owner calls them.
REGISTRY_PIN_FUNCTION = """
CREATE FUNCTION public.fn_registry_pin() RETURNS TABLE (p_chain bigint, p_contract bytea, p_deployment bytea)
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $registry$ SELECT NULL::bigint, NULL::bytea, NULL::bytea WHERE false $registry$;
REVOKE ALL ON FUNCTION public.fn_registry_pin() FROM PUBLIC;
"""

FRESHNESS_BOUND_FUNCTION = """
CREATE FUNCTION public.fn_registry_freshness_bound() RETURNS interval
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $bound$ SELECT NULL::interval $bound$;
REVOKE ALL ON FUNCTION public.fn_registry_freshness_bound() FROM PUBLIC;
"""


# C-3: the inert funded-cutover marker and the deferred consistency pair. The marker is ``NULL`` (inert): the ``WHEN``
# predicate of the Job trigger is false and a Phase 2 insert is unchanged. A deployment's G4 revision replaces the body.
CUTOVER_MARKER = """
CREATE FUNCTION public.fn_funded_cutover_seq() RETURNS bigint
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $cutover$ SELECT NULL::bigint $cutover$;
REVOKE ALL ON FUNCTION public.fn_funded_cutover_seq() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.fn_funded_cutover_seq() TO gpm_api_rw
"""

ADMITTED_CONSISTENCY = """
CREATE FUNCTION public.fn_escrow_intents_admitted_consistency() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $consistency$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.jobs j
         WHERE j.id = NEW.job_id AND j.client_id = NEW.client_id AND j.listing_id = NEW.listing_id
           AND j.requested_gpu_count = NEW.requested_gpu_count AND j.duration_seconds = NEW.duration_seconds
           AND j.idempotency_key IS NULL AND j.request_sha256 IS NULL AND j.status = 'QUEUED') THEN
        RAISE EXCEPTION 'escrow_intent_admitted_without_job' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = 'trg_escrow_intents_admitted_consistency';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.chain_escrows e
         WHERE e.chain_id = NEW.chain_id AND e.contract = NEW.contract AND e.deployment_id = NEW.deployment_id
           AND e.escrow_id = NEW.escrow_id AND e.state = 2 AND e.payer = NEW.payer AND e.payee = NEW.payee
           AND e.amount = NEW.amount AND e.expires_at = NEW.expires_at) THEN
        RAISE EXCEPTION 'escrow_intent_admitted_without_bound_escrow'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_escrow_intents_admitted_consistency';
    END IF;
    RETURN NULL;
END;
$consistency$;
REVOKE ALL ON FUNCTION public.fn_escrow_intents_admitted_consistency() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER trg_escrow_intents_admitted_consistency
    AFTER UPDATE ON public.escrow_intents
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (NEW.state = 'ADMITTED' AND OLD.state = 'PENDING')
    EXECUTE FUNCTION public.fn_escrow_intents_admitted_consistency();
"""

FUNDED_JOB_CONSISTENCY = """
CREATE FUNCTION public.fn_jobs_funded_consistency() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $funded$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.escrow_intents i
         WHERE i.job_id = NEW.id AND i.state = 'ADMITTED' AND i.client_id = NEW.client_id
           AND i.listing_id = NEW.listing_id AND i.requested_gpu_count = NEW.requested_gpu_count
           AND i.duration_seconds = NEW.duration_seconds) THEN
        RAISE EXCEPTION 'job_without_admitted_intent' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = 'trg_jobs_funded_consistency';
    END IF;
    RETURN NULL;
END;
$funded$;
REVOKE ALL ON FUNCTION public.fn_jobs_funded_consistency() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER trg_jobs_funded_consistency
    AFTER INSERT ON public.jobs
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (public.fn_funded_cutover_seq() IS NOT NULL
                       AND NEW.enqueue_seq > public.fn_funded_cutover_seq())
    EXECUTE FUNCTION public.fn_jobs_funded_consistency();
"""





# The abort capability stays unavailable until its authorization and reconciliation contract (Q18, Q20) is integrated: the
# function asks this marker first and fails closed. The shipped body is ``false``; the activation revision replaces it.
ABORT_GATE = """
CREATE FUNCTION public.fn_intent_abort_authorized() RETURNS boolean
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $gate$ SELECT false $gate$;
REVOKE ALL ON FUNCTION public.fn_intent_abort_authorized() FROM PUBLIC
"""

ADMIT_FUNCTION = f"""
CREATE FUNCTION public.fn_admit_intent(p_intent uuid, p_client uuid, p_correlation uuid, p_job uuid, p_worker uuid,
    p_count integer, p_duration integer, p_seed bigint, p_algorithm text, p_outcome text, p_reason text, p_digest text)
RETURNS TABLE (r_result text, r_job uuid)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $admit$
DECLARE
    v_worker uuid;
    v_i RECORD;
    v_l RECORD;
    v_c RECORD;
    v_e RECORD;
    v_a RECORD;
    v_mp RECORD;
    v_o RECORD;
    v_s RECORD;
    v_held boolean;
    v_stream text;
    v_pin RECORD;
    v_rp RECORD;
    v_account uuid;
    v_r RECORD;
    v_rc RECORD;
    v_bound interval;
    v_verified timestamptz;
BEGIN
    -- 1. the Worker fence, from an unlocked locator read (the Listing's Worker is immutable)
    SELECT l.worker_id INTO v_worker FROM public.escrow_intents i
        JOIN public.gpu_listings l ON l.id = i.listing_id WHERE i.intent_id = p_intent AND i.client_id = p_client;
    IF v_worker IS NULL THEN
        RETURN QUERY SELECT 'INTENT_NOT_FOUND'::text, NULL::uuid; RETURN;
    END IF;
    PERFORM pg_catalog.pg_advisory_xact_lock_shared(pg_catalog.hashtextextended('gpm:worker-key:' || v_worker::text, 0));
    -- 2. the intent row
    SELECT * INTO v_i FROM public.escrow_intents WHERE intent_id = p_intent AND client_id = p_client FOR UPDATE;
    IF NOT FOUND THEN
        RETURN QUERY SELECT 'INTENT_NOT_FOUND'::text, NULL::uuid; RETURN;
    END IF;
    IF v_i.state = 'ADMITTED' THEN
        RETURN QUERY SELECT 'ALREADY_ADMITTED'::text, v_i.job_id; RETURN;
    ELSIF v_i.state = 'ABORTED_NO_JOB' THEN
        RETURN QUERY SELECT 'ALREADY_ABORTED'::text, NULL::uuid; RETURN;
    END IF;
    -- 3. the Listing row
    SELECT l.id, l.worker_id, l.status, l.total_gpu_count, l.listing_version, l.price_version,
           l.price_per_gpu_second_base_units INTO v_l
        FROM public.gpu_listings l WHERE l.id = v_i.listing_id FOR UPDATE;
    IF NOT FOUND OR v_l.worker_id <> v_worker OR p_worker <> v_worker
       OR p_count <> v_i.requested_gpu_count OR p_duration <> v_i.duration_seconds THEN
        RETURN QUERY SELECT 'TRUSTED_STATE_FAILURE'::text, NULL::uuid; RETURN;
    END IF;
    -- the manifest pin is a database fact the caller cannot choose; no row means "not pinned": fail closed
    SELECT * INTO v_mp FROM public.fn_job_escrow_pin();
    IF NOT FOUND OR (v_i.quote_committed_at IS NOT NULL AND (v_i.chain_id, v_i.contract, v_i.deployment_id)
       IS DISTINCT FROM (v_mp.p_chain, v_mp.p_contract, v_mp.p_deployment)) THEN
        RETURN QUERY SELECT 'TRUSTED_STATE_FAILURE'::text, NULL::uuid; RETURN;
    END IF;
    -- the registry stream is the manifest's too: a database fact, distinct from the JobEscrow stream
    SELECT * INTO v_rp FROM public.fn_registry_pin();
    IF NOT FOUND OR (v_rp.p_chain, v_rp.p_contract, v_rp.p_deployment)
       IS NOT DISTINCT FROM (v_mp.p_chain, v_mp.p_contract, v_mp.p_deployment) THEN
        RETURN QUERY SELECT 'TRUSTED_STATE_FAILURE'::text, NULL::uuid; RETURN;
    END IF;
    -- 4. the JobEscrow stream fence (shared) and the registry stream fence (shared), 5. the payer wallet lock,
    -- 6. the escrow lock
    IF v_i.quote_committed_at IS NOT NULL THEN
        v_stream := 'chain_index:' || v_i.chain_id::text || ':' || pg_catalog.encode(v_i.contract, 'hex') || ':'
                    || pg_catalog.encode(v_i.deployment_id, 'hex');
        PERFORM pg_catalog.pg_advisory_xact_lock_shared(pg_catalog.hashtextextended(v_stream, 0));
        PERFORM pg_catalog.pg_advisory_xact_lock_shared(pg_catalog.hashtextextended(
            'chain_index:' || v_rp.p_chain::text || ':' || pg_catalog.encode(v_rp.p_contract, 'hex') || ':'
            || pg_catalog.encode(v_rp.p_deployment, 'hex'), 0));
        PERFORM pg_catalog.pg_advisory_xact_lock(
            pg_catalog.hashtextextended('wallet:' || p_client::text || ':' || v_i.chain_id::text, 0));
        PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(
            'escrow_id:' || v_i.chain_id::text || ':' || pg_catalog.encode(v_i.contract, 'hex') || ':'
            || pg_catalog.encode(v_i.escrow_id, 'hex'), 0));
    END IF;
    -- every currentness fact below is read after the last wait, in later statements
    IF pg_catalog.clock_timestamp() >= v_i.admit_by THEN
        RETURN QUERY SELECT 'DEADLINE_PASSED'::text, NULL::uuid; RETURN;
    END IF;
    IF v_i.quote_committed_at IS NULL THEN
        RETURN QUERY SELECT 'NOT_COMMITTED'::text, NULL::uuid; RETURN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.wallet_bindings b WHERE b.id = v_i.payer_binding_id AND b.user_id = p_client
                   AND b.chain_id = v_i.chain_id AND b.address = v_i.payer AND b.version = v_i.payer_binding_version
                   AND b.state = 'ACTIVE') THEN
        RETURN QUERY SELECT 'PAYER_BINDING_STALE'::text, NULL::uuid; RETURN;
    END IF;
    IF v_i.signature IS NULL THEN
        RETURN QUERY SELECT 'NOT_PUBLISHED'::text, NULL::uuid; RETURN;
    END IF;
    SELECT w.security_hold INTO v_held FROM public.workers w WHERE w.id = v_worker;
    IF v_held IS NULL THEN
        RETURN QUERY SELECT 'TRUSTED_STATE_FAILURE'::text, NULL::uuid; RETURN;
    END IF;
    IF v_held OR v_l.status <> 'ACTIVE' THEN
        RETURN QUERY SELECT 'LISTING_UNAVAILABLE'::text, NULL::uuid; RETURN;
    END IF;
    IF v_i.requested_gpu_count > v_l.total_gpu_count
       OR v_l.listing_version IS DISTINCT FROM v_i.listing_version
       OR v_l.price_version IS DISTINCT FROM v_i.price_version
       OR v_l.price_per_gpu_second_base_units IS DISTINCT FROM v_i.price_per_gpu_second_base_units THEN
        RETURN QUERY SELECT 'LISTING_CHANGED'::text, NULL::uuid; RETURN;
    END IF;
    -- the provider and payee fence and the registry stream evidence (B04B-P), read after the last wait. Anything missing,
    -- mismatched, pending, stale, quarantined or unverifiable refuses; a pending registration is never finalized evidence
    -- the Worker's account: the owner holds no ``workers (user_id)`` grant in this revision (it is a separate request),
    -- so the read is refused and the account stays unknown: a NEW admission then refuses, it never guesses
    BEGIN
        SELECT w.user_id INTO v_account FROM public.workers w WHERE w.id = v_worker;
    EXCEPTION WHEN insufficient_privilege THEN
        v_account := NULL;
    END;
    SELECT r.chain_version, r.chain_active, r.wallet, r.wallet_binding_id, r.wallet_binding_version, r.block_number,
           r.tx_hash, r.log_index, r.provider_ref, r.pending_action_id INTO v_r
        FROM public.provider_registrations r
        WHERE r.chain_id = v_rp.p_chain AND r.contract = v_rp.p_contract AND r.deployment_id = v_rp.p_deployment
          AND r.worker_id = v_worker;
    IF NOT FOUND OR v_account IS NULL OR v_rp.p_chain <> v_i.chain_id OR v_r.chain_version <= 0
       OR NOT coalesce(v_r.chain_active, false) OR v_r.pending_action_id IS NOT NULL
       OR v_r.provider_ref IS DISTINCT FROM v_i.provider_ref OR v_r.chain_version <> v_i.provider_version
       OR v_r.wallet IS DISTINCT FROM v_i.payee THEN
        RETURN QUERY SELECT 'PROVIDER_STALE'::text, NULL::uuid; RETURN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.wallet_bindings b WHERE b.id = v_r.wallet_binding_id
                   AND b.version = v_r.wallet_binding_version AND b.user_id = v_account AND b.chain_id = v_rp.p_chain
                   AND b.address = v_r.wallet AND b.state = 'ACTIVE') THEN
        RETURN QUERY SELECT 'PROVIDER_STALE'::text, NULL::uuid; RETURN;
    END IF;
    SELECT k.quarantine_reason, k.block_number, k.block_hash, k.generation INTO v_rc FROM public.indexer_checkpoints k
        WHERE k.chain_id = v_rp.p_chain AND k.contract = v_rp.p_contract AND k.deployment_id = v_rp.p_deployment;
    IF NOT FOUND OR v_rc.quarantine_reason IS NOT NULL OR v_rc.block_number < v_r.block_number THEN
        RETURN QUERY SELECT 'PROVIDER_STALE'::text, NULL::uuid; RETURN;
    END IF;
    -- the registration's own event, on the canonical chain at or below the checkpoint
    IF NOT EXISTS (
        SELECT 1 FROM public.chain_events ev
          JOIN public.chain_blocks cb ON cb.chain_id = ev.chain_id AND cb.contract = ev.contract
           AND cb.deployment_id = ev.deployment_id AND cb.block_number = ev.block_number AND cb.block_hash = ev.block_hash
         WHERE ev.chain_id = v_rp.p_chain AND ev.contract = v_rp.p_contract AND ev.deployment_id = v_rp.p_deployment
           AND ev.tx_hash = v_r.tx_hash AND ev.log_index = v_r.log_index AND ev.block_number = v_r.block_number
           AND ev.block_number <= v_rc.block_number) THEN
        RETURN QUERY SELECT 'PROVIDER_STALE'::text, NULL::uuid; RETURN;
    END IF;
    -- the verified observation of the very head the checkpoint holds, inside the approved bound; no bound, no admission
    v_bound := public.fn_registry_freshness_bound();
    IF v_bound IS NULL OR v_bound <= interval '0' THEN
        RETURN QUERY SELECT 'PROVIDER_STALE'::text, NULL::uuid; RETURN;
    END IF;
    SELECT s.verified_at INTO v_verified FROM public.indexer_stream_verifications s
        WHERE s.chain_id = v_rp.p_chain AND s.contract = v_rp.p_contract AND s.deployment_id = v_rp.p_deployment
          AND s.verified_block_number = v_rc.block_number AND s.verified_block_hash = v_rc.block_hash
          AND s.verified_generation = v_rc.generation;
    IF NOT FOUND OR v_verified > pg_catalog.clock_timestamp()
       OR pg_catalog.clock_timestamp() - v_verified > v_bound THEN
        RETURN QUERY SELECT 'PROVIDER_STALE'::text, NULL::uuid; RETURN;
    END IF;
    -- the finalized stream, checkpoint and escrow
    SELECT k.quarantine_reason, k.block_number, k.generation INTO v_c FROM public.indexer_checkpoints k
        WHERE k.chain_id = v_i.chain_id AND k.contract = v_i.contract AND k.deployment_id = v_i.deployment_id;
    IF NOT FOUND OR v_c.quarantine_reason IS NOT NULL THEN
        RETURN QUERY SELECT 'TRUSTED_STATE_FAILURE'::text, NULL::uuid; RETURN;
    END IF;
    SELECT e.state, e.payer, e.payee, e.amount, e.expires_at, e.binding_tx_hash, e.binding_log_index INTO v_e
        FROM public.chain_escrows e WHERE e.chain_id = v_i.chain_id AND e.contract = v_i.contract
        AND e.deployment_id = v_i.deployment_id AND e.escrow_id = v_i.escrow_id;
    IF NOT FOUND OR v_e.state < 2 THEN
        RETURN QUERY SELECT 'ESCROW_NOT_FINALIZED'::text, NULL::uuid; RETURN;
    END IF;
    IF v_e.state <> 2 OR v_e.binding_tx_hash IS NULL OR v_e.binding_log_index IS NULL
       OR v_e.payer <> v_i.payer OR v_e.payee <> v_i.payee OR v_e.amount <> v_i.amount
       OR v_e.expires_at <> v_i.expires_at THEN
        RETURN QUERY SELECT 'TRUSTED_STATE_FAILURE'::text, NULL::uuid; RETURN;
    END IF;
    -- the exact finalized BIND: this intent's BIND action, for this escrow, closed by this event, on the canonical chain
    SELECT a.action_id, a.expected_digest INTO v_a FROM public.chain_actions a
        WHERE a.kind = 'BIND' AND a.obligation_id = p_intent AND a.chain_id = v_i.chain_id
        AND a.target_contract = v_i.contract AND a.deployment_id = v_i.deployment_id
        AND a.business_id = v_i.escrow_id AND a.state = 'SUCCEEDED'
        AND a.event_tx_hash = v_e.binding_tx_hash AND a.event_log_index = v_e.binding_log_index;
    IF NOT FOUND THEN
        IF EXISTS (SELECT 1 FROM public.chain_actions a WHERE a.kind = 'BIND' AND a.obligation_id = p_intent
                   AND a.state = 'PENDING') THEN
            RETURN QUERY SELECT 'ESCROW_NOT_FINALIZED'::text, NULL::uuid; RETURN;  -- retryable: not closed yet
        END IF;
        RETURN QUERY SELECT 'TRUSTED_STATE_FAILURE'::text, NULL::uuid; RETURN;  -- a BOUND row no BIND of ours explains
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.chain_events ev
          JOIN public.chain_blocks b ON b.chain_id = ev.chain_id AND b.contract = ev.contract
           AND b.deployment_id = ev.deployment_id AND b.block_number = ev.block_number AND b.block_hash = ev.block_hash
         WHERE ev.chain_id = v_i.chain_id AND ev.contract = v_i.contract AND ev.deployment_id = v_i.deployment_id
           AND ev.tx_hash = v_e.binding_tx_hash AND ev.log_index = v_e.binding_log_index
           AND ev.action_id = v_a.action_id AND ev.action_digest = v_a.expected_digest
           -- the decoded EscrowBound: pinned kind topic, this escrow, this action, the action digest as data
           AND pg_catalog.cardinality(ev.topics) = 3 AND ev.topics[1] = v_mp.p_bound_topic
           AND ev.topics[2] = v_i.escrow_id AND ev.topics[3] = v_a.action_id AND ev.data = v_a.expected_digest
           AND ev.block_number <= v_c.block_number) THEN
        RETURN QUERY SELECT 'TRUSTED_STATE_FAILURE'::text, NULL::uuid; RETURN;
    END IF;
    -- the attachment, from the object rows and not from the quote
    SELECT p.object_id, p.content_version, p.sha256, p.size_bytes INTO v_pin
        FROM public.storage_attachment_pins p WHERE p.intent_id = p_intent;
    IF NOT FOUND THEN
        IF v_i.attachment_object_id IS NOT NULL THEN
            RETURN QUERY SELECT 'PIN_MISMATCH'::text, NULL::uuid; RETURN;
        END IF;
    ELSE
        IF v_i.attachment_object_id IS NULL THEN
            RETURN QUERY SELECT 'PIN_MISMATCH'::text, NULL::uuid; RETURN;
        END IF;
        SELECT o.owner_id, o.purpose, o.state, o.origin, o.content_version, o.sha256, o.size_bytes,
               o.source_object_id, o.source_content_version INTO v_o
            FROM public.storage_objects o WHERE o.id = v_pin.object_id FOR SHARE;
        IF NOT FOUND OR v_o.owner_id <> p_client OR v_o.state <> 'AVAILABLE' OR v_o.purpose <> 'TEMP_JOB'
           OR v_o.content_version <> v_pin.content_version OR pg_catalog.btrim(v_o.sha256) <> pg_catalog.btrim(v_pin.sha256)
           OR v_o.size_bytes <> v_pin.size_bytes THEN
            RETURN QUERY SELECT 'PIN_MISMATCH'::text, NULL::uuid; RETURN;
        END IF;
        IF v_o.origin = 'SNAPSHOT' THEN
            IF v_o.source_object_id IS DISTINCT FROM v_i.attachment_object_id OR v_o.source_content_version IS NULL THEN
                RETURN QUERY SELECT 'PIN_MISMATCH'::text, NULL::uuid; RETURN;
            END IF;
            SELECT s.owner_id, s.purpose, s.content_version, s.sha256, s.size_bytes INTO v_s
                FROM public.storage_objects s WHERE s.id = v_o.source_object_id;
            IF NOT FOUND OR v_s.owner_id <> p_client OR v_s.purpose <> 'DURABLE_USER'
               OR v_s.content_version <> v_o.source_content_version
               OR pg_catalog.btrim(v_s.sha256) <> pg_catalog.btrim(v_o.sha256) OR v_s.size_bytes <> v_o.size_bytes THEN
                RETURN QUERY SELECT 'PIN_MISMATCH'::text, NULL::uuid; RETURN;
            END IF;
        ELSIF v_o.origin <> 'UPLOAD' OR v_pin.object_id IS DISTINCT FROM v_i.attachment_object_id THEN
            RETURN QUERY SELECT 'PIN_MISMATCH'::text, NULL::uuid; RETURN;
        END IF;
    END IF;
    -- the one write set
    INSERT INTO public.jobs (id, client_id, listing_id, worker_id, requested_gpu_count, duration_seconds,
                             submitted_at, correlation_id)
        VALUES (p_job, p_client, v_i.listing_id, v_worker, v_i.requested_gpu_count, v_i.duration_seconds,
                pg_catalog.clock_timestamp(), p_correlation);
    INSERT INTO public.simulation_references (job_id, seed_value, algorithm_version, expected_outcome,
                                              expected_failure_reason, expected_digest)
        VALUES (p_job, p_seed, p_algorithm, p_outcome, p_reason, p_digest);
    INSERT INTO public.audit_events (actor_kind, actor_ref, correlation_id, subject_type, subject_id, event_type,
                                     outcome, metadata_redacted)
        VALUES ('USER', p_client::text, p_correlation, 'JOB', p_job, 'JOB_SUBMIT', 'SUCCESS',
                pg_catalog.jsonb_build_object('requested_gpu_count', v_i.requested_gpu_count,
                                              'duration_seconds', v_i.duration_seconds));
    UPDATE public.escrow_intents SET state = 'ADMITTED', decided_at = pg_catalog.clock_timestamp(), job_id = p_job
        WHERE intent_id = p_intent AND state = 'PENDING';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'escrow_admission_decision_lost' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN QUERY SELECT 'ADMITTED'::text, p_job;
END;
$admit$;
REVOKE ALL ON FUNCTION {ADMIT_SIGNATURE} FROM PUBLIC;
GRANT EXECUTE ON FUNCTION {ADMIT_SIGNATURE} TO gpm_api_rw;
"""

ABORT_FUNCTION = f"""
CREATE FUNCTION public.fn_abort_intent(p_intent uuid)
RETURNS TABLE (r_result text, r_job uuid)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $abort$
DECLARE
    v_i RECORD;
BEGIN
    -- fails closed until the abort contract is integrated (the shipped marker is false)
    IF NOT public.fn_intent_abort_authorized() THEN
        RETURN QUERY SELECT 'NOT_ELIGIBLE'::text, NULL::uuid; RETURN;
    END IF;
    -- the intent row and nothing else: no Worker fence, Listing, stream, wallet or Job lock
    SELECT * INTO v_i FROM public.escrow_intents WHERE intent_id = p_intent FOR UPDATE;
    IF NOT FOUND THEN
        RETURN QUERY SELECT 'INTENT_NOT_FOUND'::text, NULL::uuid; RETURN;
    END IF;
    IF v_i.state = 'ADMITTED' THEN
        RETURN QUERY SELECT 'ALREADY_ADMITTED'::text, v_i.job_id; RETURN;
    ELSIF v_i.state = 'ABORTED_NO_JOB' THEN
        RETURN QUERY SELECT 'ALREADY_ABORTED'::text, NULL::uuid; RETURN;
    END IF;
    -- Eligibility, read under the intent lock, for every intent (quoted or not): ``admit_by`` passed is necessary and
    -- never sufficient, and there is no early abort. An in-flight (PENDING) BIND attempt must be reconciled first,
    -- because it may still become a finalized BOUND.
    IF pg_catalog.clock_timestamp() < v_i.admit_by THEN
        RETURN QUERY SELECT 'NOT_ELIGIBLE'::text, NULL::uuid; RETURN;
    END IF;
    IF EXISTS (SELECT 1 FROM public.chain_actions a WHERE a.kind = 'BIND' AND a.obligation_id = p_intent
               AND a.state = 'PENDING') THEN
        RETURN QUERY SELECT 'NOT_ELIGIBLE'::text, NULL::uuid; RETURN;
    END IF;
    UPDATE public.escrow_intents SET state = 'ABORTED_NO_JOB', decided_at = pg_catalog.clock_timestamp()
        WHERE intent_id = p_intent AND state = 'PENDING';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'escrow_abort_decision_lost' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN QUERY SELECT 'ABORTED'::text, NULL::uuid;
END;
$abort$;
REVOKE ALL ON FUNCTION {ABORT_SIGNATURE} FROM PUBLIC;
GRANT EXECUTE ON FUNCTION {ABORT_SIGNATURE} TO gpm_manager_rw;
"""



def _statements(*blocks: str) -> tuple[str, ...]:
    """One statement each: a function body never has REVOKE, GRANT or CREATE TRIGGER at the start of a line."""
    parts: list[str] = []
    for block in blocks:
        parts += [part.strip().rstrip(";") for part in re.split(r";\n(?=REVOKE|GRANT|CREATE TRIGGER|CREATE CONSTRAINT TRIGGER)", block.strip())]
    return tuple(part for part in parts if part)


# The functions first, then the guard that names them.
INSTALL = _statements(
    PIN_FUNCTION, REGISTRY_PIN_FUNCTION, FRESHNESS_BOUND_FUNCTION, CUTOVER_MARKER, ABORT_GATE, ADMIT_FUNCTION, ABORT_FUNCTION, DECISION_GUARD, ADMITTED_CONSISTENCY,
    FUNDED_JOB_CONSISTENCY,
)


# What ``gpm_admission_owner`` may do, derived from the two function bodies and the trigger functions that fire in
# their transaction (column level; no table-wide grant, no ``DELETE``, no ``TRUNCATE``, no sequence). A row lock
# (``FOR UPDATE`` / ``FOR SHARE``) needs ``UPDATE`` on one column in PostgreSQL, so ``updated_at`` is named for the two
# rows the functions lock and never write.
OWNER_GRANTS: tuple[tuple[str, str, tuple[str, ...]], ...] = tuple(
    (privilege, table, tuple(columns.split()))
    for privilege, table, columns in (
        (
            "SELECT",
            "escrow_intents",
            "intent_id client_id request_key listing_id requested_gpu_count duration_seconds attachment_object_id"
            " created_at admit_by quote_committed_at request_sha256 price_per_gpu_second_base_units price_version"
            " listing_version chain_id contract deployment_id escrow_id payer payee amount expires_at provider_ref"
            " provider_version payer_binding_id payer_binding_version signature quote_published_at state decided_at"
            " job_id",
        ),
        ("UPDATE", "escrow_intents", "state decided_at job_id"),
        (
            "SELECT",
            "gpu_listings",
            "id worker_id status total_gpu_count listing_version price_version price_per_gpu_second_base_units",
        ),
        ("UPDATE", "gpu_listings", "updated_at"),
        ("SELECT", "workers", "id security_hold"),
        ("SELECT", "wallet_bindings", "id user_id chain_id address version state"),
        (
            "SELECT",
            "indexer_checkpoints",
            "chain_id contract deployment_id quarantine_reason block_number block_hash generation",
        ),
        # The registry stream's finalized provider projection and its verified observation (B04B-P, 0025): read only. The
        # identity and projection columns, the pending marker (a pending registration refuses) and the observation. No
        # pending-action detail, no write, and no grant to any runtime role.
        (
            "SELECT",
            "provider_registrations",
            "worker_id chain_id contract deployment_id provider_ref chain_version chain_active wallet"
            " wallet_binding_id wallet_binding_version block_number tx_hash log_index pending_action_id",
        ),
        (
            "SELECT",
            "indexer_stream_verifications",
            "chain_id contract deployment_id verified_block_number verified_block_hash verified_generation verified_at",
        ),
        (
            "SELECT",
            "chain_escrows",
            "chain_id contract deployment_id escrow_id state payer payee amount expires_at binding_tx_hash"
            " binding_log_index",
        ),
        (
            "SELECT",
            "chain_actions",
            "kind obligation_id chain_id target_contract deployment_id business_id state event_tx_hash"
            " event_log_index action_id expected_digest",
        ),
        (
            "SELECT",
            "chain_events",
            "chain_id contract deployment_id tx_hash log_index block_number block_hash topics data action_id"
            " action_digest",
        ),
        ("SELECT", "chain_blocks", "chain_id contract deployment_id block_number block_hash"),
        ("SELECT", "storage_attachment_pins", "intent_id object_id content_version sha256 size_bytes"),
        (
            "SELECT",
            "storage_objects",
            "id owner_id purpose state origin content_version sha256 size_bytes source_object_id"
            " source_content_version",
        ),
        ("UPDATE", "storage_objects", "updated_at"),
        (
            "INSERT",
            "jobs",
            "id client_id listing_id worker_id requested_gpu_count duration_seconds submitted_at correlation_id",
        ),
        (
            "INSERT",
            "simulation_references",
            "job_id seed_value algorithm_version expected_outcome expected_failure_reason expected_digest",
        ),
        (
            "INSERT",
            "audit_events",
            "actor_kind actor_ref correlation_id subject_type subject_id event_type outcome metadata_redacted",
        ),
    )
)
# ``EXECUTE`` the owner needs for the functions it calls but does not own (their body is the deployment's or G4's).
OWNER_EXECUTE = (
    "fn_job_escrow_pin()",
    "fn_registry_pin()",
    "fn_registry_freshness_bound()",
    "fn_funded_cutover_seq()",
    "fn_intent_abort_authorized()",
)
# The one policy delta: ``chain_actions`` has row level security and the function owner is not the table owner.
OWNER_POLICY = "pl_chain_actions_admission_read"
OWNER_POLICY_SQL = (
    f"CREATE POLICY {OWNER_POLICY} ON public.chain_actions FOR SELECT TO {OWNER} USING (kind = 'BIND')"
)
OWNED_FUNCTIONS = (ADMIT_SIGNATURE, ABORT_SIGNATURE)
