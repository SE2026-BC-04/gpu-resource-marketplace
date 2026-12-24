"""B-SETTLE: the SETTLE-only Manager insert policy, the database backstop, the discovery index and the narrow reads (PROPOSED).

``TV2_B_SETTLE_PREPARATION.md``, ``TV2_B_SETTLE_G3_CANDIDATE.md`` and ``DEC-P3-BSETTLE-G3-02`` / ``-CLOSEOUT-04..06`` (#290).
Applying this revision to a deployment is not authorized.

Runtime privileges: ``gpm_manager_rw`` only, column ``SELECT`` on ``escrow_intents``, ``disputes``, ``chain_blocks`` and the
two event reference columns of ``chain_actions``. A permissive SETTLE-only ``INSERT`` policy, a ``SECURITY INVOKER`` backstop
trigger that re-judges the evidence under pre-held fences (it never waits for a lock the canonical order puts earlier), a
partial discovery index, and two owner-owned functions whose shipped bodies return ``NULL`` so that the production enqueue
fails closed: the checkpoint freshness bound (``PENDING_PARAMS``) and the BIND digest (no keccak in the database yet).
Nothing is revoked, no role, login or table is added and nothing is granted to any other group. The downgrade refuses once
any SETTLE action exists: it is evidence and there is no override.

Revision ID: 0027_settlement_obligation
Revises: 0026_b_admit_admission
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common import rollout_readiness
from gpu_marketplace.common.db_roles import role_definition_problems

revision: str = "0027_settlement_obligation"
down_revision: str | None = "0026_b_admit_admission"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PARENT = "0026_b_admit_admission"
CHAIN = "0020_chain_index_schema"
WALLET = "0021_wallet_binding_schema"
PARENT_CHAIN = (
    "0018_signed_result_read_grants",
    "0019_storage_schema",
    "0020_chain_index_schema",
    "0021_wallet_binding_schema",
    "0022_chain_relay_schema",
    "0023_escrow_intent_schema",
    "0024_listing_versions",
    "0025_provider_registrations",
    PARENT,
)
ADMIN = "0017_admin_aggregate_grants"
LOCK_TIMEOUT = "10s"
APPROVED_HEADS = (revision, "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
GROUP = "gpm_manager_rw"
POLICY = "pl_chain_actions_manager_settle_insert"
FUNCTION = "fn_chain_actions_settle_backstop"
TRIGGER = "trg_chain_actions_settle_backstop"
INDEX = "ix_escrow_intents_settle_discovery"

RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = tuple(
    (GROUP, "SELECT", table, tuple(columns.split()))
    for table, columns in (
        (
            "escrow_intents",
            "intent_id state job_id decided_at quote_committed_at chain_id contract deployment_id escrow_id payer payee"
            " amount expires_at",
        ),
        ("disputes", "id job_id status decision"),
        ("chain_blocks", "chain_id contract deployment_id block_number block_hash block_timestamp"),
        # DEC-P3-BSETTLE-CLOSEOUT-06: the only new privilege for the finalized BIND. No chain_events access.
        ("chain_actions", "event_tx_hash event_log_index"),
    )
)

def _held(key: str, modes: str) -> str:
    """Proof that this backend already holds the advisory lock ``key`` in one of ``modes`` (the pattern of 0015)."""
    return (
        "EXISTS (SELECT 1 FROM pg_catalog.pg_locks k"
        " JOIN pg_catalog.pg_database d ON d.oid = k.database AND d.datname = pg_catalog.current_database()"
        " WHERE k.locktype = 'advisory' AND k.granted AND k.pid = pg_catalog.pg_backend_pid() AND k.objsubid = 1"
        f" AND k.mode IN ({modes})"
        f" AND ((k.classid::bigint << 32) | k.objid::bigint) = pg_catalog.hashtextextended({key}, 0))"
    )


_SHARE = "'ShareLock', 'ExclusiveLock'"
_EXCLUSIVE = "'ExclusiveLock'"
_WORKER_KEY = "'gpm:worker-key:' || v_worker::text"
_INTENT_KEY = "'settle:' || NEW.obligation_id::text"
_STREAM_KEY = "'chain_index:' || v_chain::text || ':' || encode(v_contract, 'hex') || ':' || encode(v_deployment, 'hex')"
# The approved checkpoint freshness bound is PENDING_PARAMS. It lives in the body of an owner-owned function that a runtime
# login can neither replace nor shadow (the guard names it by schema, under ``search_path = pg_catalog``). It returns NULL, so
# the guard fails closed for every caller, direct SQL included, until the owner approves a value in a later revision.
# A native test replaces the body as the owner: that is the controlled test input and never an authorization path.
BOUND_FUNCTION = "fn_settle_checkpoint_max_age_seconds"
# The BIND digest is derived in the database from trusted inputs only. Keccak is not available there, so the shipped body
# returns NULL and the guard fails closed; a later owner revision supplies a trusted derivation. A native test replaces the
# body, as the owner, with a labelled fixture derivation. A caller-supplied digest is never accepted.
BIND_DIGEST_FUNCTION = "fn_settle_bind_digest"
BIND_DIGEST_SQL = (
    f"CREATE FUNCTION public.{BIND_DIGEST_FUNCTION}(bigint, bytea, bytea, bytea) RETURNS bytea LANGUAGE sql STABLE"
    " SECURITY INVOKER SET search_path = pg_catalog AS 'SELECT CAST(NULL AS bytea)'"
)
BOUND_SQL = (
    f"CREATE FUNCTION public.{BOUND_FUNCTION}() RETURNS numeric LANGUAGE sql STABLE SECURITY INVOKER"
    " SET search_path = pg_catalog AS 'SELECT CAST(NULL AS numeric)'"
)

_REFUSE = (
    "RAISE EXCEPTION 'settle_backstop_refused' USING ERRCODE = 'integrity_constraint_violation', "
    "CONSTRAINT = TG_NAME;"
)

POLICY_SQL = (
    f"CREATE POLICY {POLICY} ON public.chain_actions AS PERMISSIVE FOR INSERT TO {GROUP} WITH CHECK (kind = 'SETTLE')"
)

# The database copy of settlement/policy.py. Pre-held fences, canonical order Worker (shared) -> intent (exclusive) ->
# Listing (FOR UPDATE NOWAIT) -> stream (shared) -> Job (FOR SHARE); no-Job: intent -> stream. The Worker hold is read
# in a LATER statement than the fence. '168 hours' is elapsed time, never calendar days.
FUNCTION_SQL = f"""
CREATE FUNCTION public.{FUNCTION}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $settle$
DECLARE
    v_state text; v_job uuid; v_chain bigint; v_contract bytea; v_deployment bytea; v_escrow bytea;
    v_payer bytea; v_payee bytea; v_amount numeric; v_expires bigint; v_quoted timestamptz;
    v_worker uuid; v_status text; v_reason text; v_terminal timestamptz;
    v_initial text; v_category text; v_effective text; v_by uuid; v_version smallint; v_found boolean;
    v_listing uuid; v_age numeric; v_digest bytea; v_dispute uuid; v_dstatus text; v_ddecision text; v_expected smallint; v_held boolean;
BEGIN
    SELECT state, job_id, chain_id, contract, deployment_id, escrow_id, payer, payee, amount, expires_at,
           quote_committed_at
      INTO v_state, v_job, v_chain, v_contract, v_deployment, v_escrow, v_payer, v_payee, v_amount, v_expires,
           v_quoted
      FROM public.escrow_intents WHERE intent_id = NEW.obligation_id;
    IF NOT FOUND OR v_quoted IS NULL
       OR (NEW.chain_id, NEW.target_contract, NEW.deployment_id, NEW.business_id)
          IS DISTINCT FROM (v_chain, v_contract, v_deployment, v_escrow) THEN
        {_REFUSE}
    END IF;

    -- Pre-held fences (the pattern of 0015 and 0025): this guard never waits for a lock that the canonical order puts
    -- earlier than one the caller may already hold, so it cannot add a reverse edge. A caller that has not taken the
    -- fences in the order Worker -> intent -> Listing -> stream -> Job is refused, not serialized. What is held may be a
    -- session lock; the try form extends it to the transaction and never waits.
    IF v_state = 'ADMITTED' THEN
        SELECT worker_id, listing_id INTO v_worker, v_listing FROM public.jobs WHERE id = v_job;
        IF v_worker IS NULL OR v_listing IS NULL THEN {_REFUSE} END IF;
        IF NOT {_held(_WORKER_KEY, _SHARE)}
           OR NOT pg_try_advisory_xact_lock_shared(hashtextextended({_WORKER_KEY}, 0)) THEN {_REFUSE} END IF;
    ELSIF v_state <> 'ABORTED_NO_JOB' THEN
        {_REFUSE}
    END IF;

    IF NOT {_held(_INTENT_KEY, _EXCLUSIVE)}
       OR NOT pg_try_advisory_xact_lock(hashtextextended({_INTENT_KEY}, 0)) THEN
        {_REFUSE}
    END IF;

    IF v_state = 'ADMITTED' THEN
        BEGIN
            PERFORM 1 FROM public.gpu_listings WHERE id = v_listing AND worker_id = v_worker FOR UPDATE NOWAIT;
        EXCEPTION WHEN lock_not_available THEN
            {_REFUSE}
        END;
        IF NOT FOUND THEN {_REFUSE} END IF;
    END IF;

    IF NOT {_held(_STREAM_KEY, _SHARE)}
       OR NOT pg_try_advisory_xact_lock_shared(hashtextextended({_STREAM_KEY}, 0)) THEN
        {_REFUSE}
    END IF;

    v_age := public.{BOUND_FUNCTION}();
    IF v_age IS NULL OR v_age = 'NaN' OR v_age = 'Infinity' OR v_age = '-Infinity' OR v_age <= 0 THEN
        {_REFUSE}
    END IF;
    BEGIN
        SELECT true INTO v_found
          FROM public.indexer_checkpoints c
          JOIN public.chain_blocks b ON b.chain_id = c.chain_id AND b.contract = c.contract
               AND b.deployment_id = c.deployment_id AND b.block_number = c.block_number
               AND b.block_hash = c.block_hash
         WHERE c.chain_id = v_chain AND c.contract = v_contract AND c.deployment_id = v_deployment
           AND c.quarantine_reason IS NULL
           AND clock_timestamp() - to_timestamp(b.block_timestamp) <= make_interval(secs => v_age::double precision);
    EXCEPTION WHEN data_exception THEN  -- an oversized bound overflows the interval: refuse, never accept
        {_REFUSE}
    END;
    v_digest := public.{BIND_DIGEST_FUNCTION}(v_chain, v_contract, v_deployment, v_escrow);
    IF v_found IS NOT TRUE OR v_digest IS NULL
       OR NOT EXISTS (SELECT 1 FROM public.chain_escrows e
                       WHERE e.chain_id = v_chain AND e.contract = v_contract AND e.deployment_id = v_deployment
                         AND e.escrow_id = v_escrow AND e.state = 2
                         AND e.binding_tx_hash IS NOT NULL AND e.binding_log_index IS NOT NULL
                         AND e.payer = v_payer AND e.payee = v_payee AND e.amount = v_amount AND e.expires_at = v_expires
                         -- the finalized BIND: the canonical action of this intent, closed by the relay guard (0022),
                         -- with the digest derived here and the event the escrow itself references
                         AND EXISTS (SELECT 1 FROM public.chain_actions a
                                      WHERE a.kind = 'BIND' AND a.obligation_id = NEW.obligation_id
                                        AND a.state = 'SUCCEEDED' AND a.chain_id = v_chain
                                        AND a.target_contract = v_contract AND a.deployment_id = v_deployment
                                        AND a.expected_digest = v_digest
                                        AND a.event_tx_hash = e.binding_tx_hash
                                        AND a.event_log_index = e.binding_log_index)) THEN
        {_REFUSE}
    END IF;

    IF v_state = 'ABORTED_NO_JOB' THEN
        v_expected := 2;
    ELSE
        PERFORM 1 FROM public.jobs WHERE id = v_job FOR SHARE;
        SELECT true, status, failure_reason, terminal_at INTO v_found, v_status, v_reason, v_terminal
          FROM public.jobs WHERE id = v_job AND worker_id = v_worker;
        IF v_found IS NOT TRUE OR v_terminal IS NULL THEN {_REFUSE} END IF;
        IF v_status = 'CANCELLED' OR v_reason = 'SYSTEM_FAULT' THEN
            v_expected := 2;
        ELSE
            SELECT true, initial_category, effective_category, corrected_by_dispute_id, correction_version
              INTO v_found, v_initial, v_effective, v_by, v_version
              FROM public.job_reputation_contributions WHERE job_id = v_job;
            -- PL/pgSQL ends an IF condition at the first THEN, so a CASE must not sit inside one.
            v_category := CASE
                WHEN v_status = 'COMPLETED' THEN 'SUCCESS'
                WHEN v_reason = 'WORKER_FAULT' THEN 'WORKER_FAULT'
                WHEN v_reason = 'JOB_FAULT' THEN 'NONE' END;
            IF v_found IS NOT TRUE OR v_initial IS DISTINCT FROM v_category THEN
                {_REFUSE}
            END IF;
            SELECT id, status, decision INTO v_dispute, v_dstatus, v_ddecision
              FROM public.disputes WHERE job_id = v_job;
            IF v_dispute IS NULL THEN
                IF clock_timestamp() < v_terminal + interval '168 hours'
                   OR v_version <> 0 OR v_by IS NOT NULL OR v_effective <> v_initial THEN {_REFUSE} END IF;
            ELSIF v_dstatus <> 'RESOLVED' THEN
                {_REFUSE}
            ELSIF v_ddecision = 'UPHELD' THEN
                IF v_version <> 1 OR v_by IS DISTINCT FROM v_dispute THEN {_REFUSE} END IF;
            ELSIF v_version <> 0 OR v_by IS NOT NULL OR v_effective <> v_initial THEN
                {_REFUSE}
            END IF;
            v_expected := CASE WHEN v_effective = 'SUCCESS' THEN 1 ELSE 2 END;
        END IF;
        IF v_expected = 1 THEN
            SELECT security_hold INTO v_held FROM public.workers WHERE id = v_worker;  -- after the fence
            IF v_held IS DISTINCT FROM false THEN {_REFUSE} END IF;
        END IF;
    END IF;

    IF NEW.decision IS DISTINCT FROM v_expected THEN
        {_REFUSE}
    END IF;
    RETURN NEW;
END;
$settle$
"""

TRIGGER_SQL = (
    f"CREATE TRIGGER {TRIGGER} BEFORE INSERT ON public.chain_actions FOR EACH ROW WHEN (NEW.kind = 'SETTLE')"
    f" EXECUTE FUNCTION public.{FUNCTION}()"
)
INDEX_SQL = (
    f"CREATE INDEX {INDEX} ON public.escrow_intents (decided_at, intent_id)"
    " WHERE state IN ('ADMITTED', 'ABORTED_NO_JOB')"
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"Settlement schema refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


def predecessor_grants(script) -> tuple:  # noqa: ANN001
    admin = script.get_revision(ADMIN).module
    grants = admin.RUNTIME_GRANTS
    for earlier in PARENT_CHAIN:
        grants += script.get_revision(earlier).module.RUNTIME_GRANTS
    return grants


def _verify(bind: sa.engine.Connection, script, *, granted: bool) -> None:  # noqa: ANN001
    """The predecessor state judged with the earlier revisions' own checks, as ``0017.verify`` does, except that the
    guard pass includes the guards of 0024, 0025 and 0026 (``0017.verify`` knows only 0003 to 0015), and the Indexer group,
    the provider tables and the admission capability are judged as 0025 and 0026 do. The delta's own pins are judged by
    ``rollout_readiness.settlement_problems`` once it is installed (``granted``)."""
    admin = script.get_revision(ADMIN).module
    parent = script.get_revision(admin.PARENT).module
    matrix = script.get_revision(parent.MATRIX).module
    added = predecessor_grants(script) + (RUNTIME_GRANTS if granted else ())
    script.get_revision(parent.READER).module.check_privileges(
        bind, matrix, parent.base_grants(script, matrix) + parent.RUNTIME_GRANTS + added
    )
    keys = script.get_revision(parent.KEYS).module
    hold = script.get_revision(parent.HOLD).module
    keys.check_provisioning(bind, matrix, keys.PROVISION_GRANTS + hold.PROVISION_GRANTS, granted=True)
    found: list[str] = []
    drift = role_definition_problems(bind)
    if drift:
        found.append("roles differ from the approved definition: " + matrix.report(drift))
    found += script.get_revision(parent.RECOVERY).module.recovery_problems(bind)
    found += [
        str(problem)
        for problem in rollout_readiness.guard_problems(
            bind,
            rollout_readiness.GUARDS
            + rollout_readiness.LISTING_VERSION_GUARDS
            + rollout_readiness.QUOTE_GUARDS
            + rollout_readiness.PROVIDER_GUARDS
            + rollout_readiness.ADMISSION_GUARDS,
        )
        + rollout_readiness.unique_key_problems(bind)
        + rollout_readiness.hold_problems(bind)
    ]
    found += script.get_revision(admin.PURGE).module.purge_problems(bind, script, granted=True)
    found += [str(problem) for problem in rollout_readiness.dispute_problems(bind)]
    found += [str(problem) for problem in rollout_readiness.admin_view_problems(bind)]
    found += [str(problem) for problem in rollout_readiness.listing_version_shape_problems(bind)]
    found += [str(problem) for problem in rollout_readiness.provider_registration_problems(bind)]
    found += [str(problem) for problem in rollout_readiness.admission_problems(bind)]
    if granted:
        found += [str(problem) for problem in rollout_readiness.settlement_problems(bind)]
    chain = script.get_revision(CHAIN).module
    chain_keys = script.get_revision(chain.KEYS).module
    indexer = list(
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
            + script.get_revision("0025_provider_registrations").module.INDEXER_GRANTS
        )
        for column in columns
    }
    found += chain_keys.effective_findings(bind, indexer, expected) + chain_keys.ownership_findings(bind, indexer)
    if found:
        raise refuse("privileges or guards differ from the matrix: " + matrix.report(found))


def _present(bind: sa.engine.Connection) -> list[str]:
    found = list(
        bind.execute(
            sa.text("SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND proname = ANY(:n)"),
            {"n": [FUNCTION, BOUND_FUNCTION, BIND_DIGEST_FUNCTION]},
        ).scalars()
    )
    found += list(
        bind.execute(
            sa.text("SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relname = :n"),
            {"n": INDEX},
        ).scalars()
    )
    found += list(
        bind.execute(
            sa.text("SELECT polname FROM pg_policy WHERE polrelid = 'public.chain_actions'::regclass AND polname = :n"),
            {"n": POLICY},
        ).scalars()
    )
    return found


def apply_upgrade(bind: sa.engine.Connection, script) -> None:  # noqa: ANN001
    script.get_revision(ADMIN).module.preflight(bind, script)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    heads = script.get_heads()
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    existing = _present(bind)
    if existing:
        raise refuse(f"these objects already exist: {existing!r}")
    _verify(bind, script, granted=False)
    bind.execute(sa.text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
    bind.execute(sa.text("LOCK TABLE public.chain_actions, public.escrow_intents IN ACCESS EXCLUSIVE MODE"))
    for statement in (POLICY_SQL, INDEX_SQL, BOUND_SQL, BIND_DIGEST_SQL, FUNCTION_SQL):
        bind.execute(sa.text(statement))
    bind.execute(sa.text(f"REVOKE ALL ON FUNCTION public.{FUNCTION}() FROM PUBLIC"))
    bind.execute(sa.text(f"REVOKE ALL ON FUNCTION public.{BOUND_FUNCTION}() FROM PUBLIC"))
    bind.execute(sa.text(f"GRANT EXECUTE ON FUNCTION public.{BOUND_FUNCTION}() TO {GROUP}"))
    bind.execute(sa.text(f"REVOKE ALL ON FUNCTION public.{BIND_DIGEST_FUNCTION}(bigint, bytea, bytea, bytea) FROM PUBLIC"))
    bind.execute(sa.text(f"GRANT EXECUTE ON FUNCTION public.{BIND_DIGEST_FUNCTION}(bigint, bytea, bytea, bytea) TO {GROUP}"))
    for group, privilege, table, columns in RUNTIME_GRANTS:
        bind.execute(sa.text(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {group}"))
    bind.execute(sa.text(TRIGGER_SQL))
    _verify(bind, script, granted=True)


def apply_downgrade(bind: sa.engine.Connection, script) -> None:  # noqa: ANN001
    script.get_revision(ADMIN).module.preflight(bind, script)
    bind.execute(sa.text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
    bind.execute(sa.text("LOCK TABLE public.chain_actions, public.escrow_intents IN ACCESS EXCLUSIVE MODE"))
    if bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM public.chain_actions WHERE kind = 'SETTLE')")).scalar():
        raise refuse("a SETTLE action exists; it is evidence and there is no override")
    for statement in (
        f"DROP TRIGGER {TRIGGER} ON public.chain_actions",
        f"DROP FUNCTION public.{FUNCTION}()",
        f"DROP FUNCTION public.{BOUND_FUNCTION}()",
        f"DROP FUNCTION public.{BIND_DIGEST_FUNCTION}(bigint, bytea, bytea, bytea)",
        f"DROP POLICY {POLICY} ON public.chain_actions",
        f"DROP INDEX public.{INDEX}",
    ):
        bind.execute(sa.text(statement))
    # Revoke exactly the grants this delta added; an inherited column is never touched (none overlaps: see tests).
    for group, privilege, table, columns in RUNTIME_GRANTS:
        bind.execute(sa.text(f"REVOKE {privilege} ({', '.join(columns)}) ON public.{table} FROM {group}"))
    _verify(bind, script, granted=False)


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    apply_upgrade(op.get_bind(), op.get_context().script)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    apply_downgrade(op.get_bind(), op.get_context().script)
