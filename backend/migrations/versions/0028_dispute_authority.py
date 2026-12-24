"""B-DIS authority: the Dispute resolution and correction capability of ``gpm_manager_rw`` and four commit-time guards.

``docs/development/handoffs/phase3/TV2_B_DIS_IMPLEMENTATION.md`` sections 5.1 to 5.7, authorized by
``DEC-P3-BDIS-G3-01`` (scoped G3 implementation, issue #291). Applying this revision to a deployment is not authorized:
it is for disposable native verification and review. Its accepted predecessor is ``0027_settlement_obligation``.

Runtime privileges (``RUNTIME_GRANTS``), exactly the increment missing from ``0027``, no table-level privilege:

* ``gpm_api_rw``: ``SELECT (result_id)`` on ``signed_results`` (``job_id`` is held since ``0017``).
* ``gpm_manager_rw``: ``SELECT`` of the Dispute lifecycle columns, ``UPDATE`` of the Dispute resolution columns and
  ``UPDATE`` of the contribution correction columns. Never ``reason``, ``decision_reason`` as a read, ``client_id``,
  ``filed_at``, any identity column, ``INSERT`` or ``DELETE``, nothing on ``simulation_references``.

Guards (four functions, four triggers; ``SECURITY INVOKER``, ``search_path = pg_catalog``, no ``PUBLIC`` ``EXECUTE``, owned by
the table owner; their bodies are pinned by SHA-256 in ``rollout_readiness``):

* ``trg_job_reputation_contributions_guard_update`` (``BEFORE UPDATE``): a correction is written once, only while its
  Dispute is ``OPEN``, never changed or undone; the same statement applies its net lifetime delta to the Worker aggregate
  (also a zero delta) and a missing aggregate row refuses it.
* ``trg_job_reputation_contributions_check_correction`` and ``trg_disputes_check_resolution`` (deferred constraint triggers,
  checked at ``COMMIT``): a correction commits only with the same Dispute ``RESOLVED`` as ``UPHELD``; ``UPHELD`` commits only
  with exactly its correction, ``REJECTED`` with none, and an existing retention marker must be ``CLOSED`` with either.
* ``trg_worker_reputation_aggregates_guard_update`` (``BEFORE UPDATE``): an aggregate row is written once per transaction.
  The writer of the old version (a subtransaction id inside a SAVEPOINT) is compared by ``pg_xact_status``, not by id.

Not changed: the ``next_retry_at`` column has no default (``NULL`` means due), no row is updated, no bulk backfill.

Preconditions, all fail closed: exact parent revision, one approved head, and every role, privilege, guard and constraint
exactly as ``0027`` leaves them. Privileges and guards are read back before commit. Downgrade drops exactly the four
triggers and four functions and revokes exactly these grants; inherited grants and every stored Dispute, correction,
aggregate and marker row stay.

Revision ID: 0028_dispute_authority
Revises: 0027_settlement_obligation
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common import rollout_readiness

revision: str = "0028_dispute_authority"
down_revision: str | None = "0027_settlement_obligation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PARENT = "0027_settlement_obligation"
PROVIDER = "0025_provider_registrations"
ADMISSION = "0026_b_admit_admission"
ADMIN = "0017_admin_aggregate_grants"
DISPUTE = "0016_dispute_schema"
INTENT = "0023_escrow_intent_schema"
LISTING = "0024_listing_versions"
CHAIN = "0020_chain_index_schema"
WALLET = "0021_wallet_binding_schema"
CHAIN_PARENTS = (
    "0018_signed_result_read_grants",
    "0019_storage_schema",
    "0020_chain_index_schema",
    "0021_wallet_binding_schema",
    "0022_chain_relay_schema",
)

LOCK_TIMEOUT = "10s"
# A later revision adds its exact id here; no descendant is accepted automatically.
APPROVED_HEADS = (revision, "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
API_GROUP = "gpm_api_rw"
MANAGER_GROUP = "gpm_manager_rw"

RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (API_GROUP, "SELECT", "signed_results", ("result_id",)),
    (
        MANAGER_GROUP,
        "SELECT",
        "disputes",
        ("signed_result_id", "resolved_at", "next_retry_at", "resolution_attempts"),
    ),
    (
        MANAGER_GROUP,
        "UPDATE",
        "disputes",
        ("status", "decision", "resolved_at", "decision_reason", "next_retry_at", "resolution_attempts"),
    ),
    (
        MANAGER_GROUP,
        "UPDATE",
        "job_reputation_contributions",
        ("effective_category", "correction_version", "corrected_by_dispute_id", "updated_at"),
    ),
)

# (table, trigger, function, creation clause)
GUARD_DEFINITIONS = (
    (
        "job_reputation_contributions",
        "trg_job_reputation_contributions_guard_update",
        "fn_job_reputation_contributions_guard_update",
        "BEFORE UPDATE ON public.job_reputation_contributions FOR EACH ROW",
    ),
    (
        "job_reputation_contributions",
        "trg_job_reputation_contributions_check_correction",
        "fn_job_reputation_contributions_check_correction",
        "AFTER UPDATE ON public.job_reputation_contributions DEFERRABLE INITIALLY DEFERRED FOR EACH ROW",
    ),
    (
        "disputes",
        "trg_disputes_check_resolution",
        "fn_disputes_check_resolution",
        "AFTER UPDATE ON public.disputes DEFERRABLE INITIALLY DEFERRED FOR EACH ROW"
        " WHEN (OLD.status = 'OPEN' AND NEW.status = 'RESOLVED')",
    ),
    (
        "worker_reputation_aggregates",
        "trg_worker_reputation_aggregates_guard_update",
        "fn_worker_reputation_aggregates_guard_update",
        "BEFORE UPDATE ON public.worker_reputation_aggregates FOR EACH ROW",
    ),
)
FUNCTIONS = tuple(function for _, _, function, _ in GUARD_DEFINITIONS)


# The text between the dollar quotes is what ``pg_proc.prosrc`` keeps; the readiness probe pins its SHA-256. Each body is the
# reviewed text of ``tests/dispute_pg_support.py::CANDIDATE_G3_GUARDS``, byte for byte.
CORRECTION_GUARD_BODY = """
BEGIN
    IF NEW.correction_version IS DISTINCT FROM OLD.correction_version
       OR NEW.corrected_by_dispute_id IS DISTINCT FROM OLD.corrected_by_dispute_id
       OR NEW.effective_category IS DISTINCT FROM OLD.effective_category THEN
        IF OLD.correction_version <> 0 THEN
            RAISE EXCEPTION 'contribution_correction_immutable'
                USING ERRCODE = 'integrity_constraint_violation',
                      CONSTRAINT = 'trg_job_reputation_contributions_guard_update';
        END IF;
        IF NEW.correction_version <> 1 OR NOT EXISTS (
               SELECT 1 FROM public.disputes d
                WHERE d.id = NEW.corrected_by_dispute_id AND d.job_id = NEW.job_id AND d.status = 'OPEN') THEN
            RAISE EXCEPTION 'contribution_correction_without_open_dispute'
                USING ERRCODE = 'integrity_constraint_violation',
                      CONSTRAINT = 'trg_job_reputation_contributions_guard_update';
        END IF;
        -- The net lifetime delta is part of the correction: the same statement moves the aggregate, once, because a
        -- correction can only be written once. The aggregate is written even for a zero delta, so that the single
        -- write per transaction below also fences a separate aggregate UPDATE next to a zero-delta correction. A missing
        -- aggregate row refuses the whole correction.
        UPDATE public.worker_reputation_aggregates a
           SET successful_jobs = a.successful_jobs
                   + (CASE WHEN NEW.effective_category = 'SUCCESS' THEN 1 ELSE 0 END)
                   - (CASE WHEN OLD.effective_category = 'SUCCESS' THEN 1 ELSE 0 END),
               worker_fault_jobs = a.worker_fault_jobs
                   + (CASE WHEN NEW.effective_category = 'WORKER_FAULT' THEN 1 ELSE 0 END)
                   - (CASE WHEN OLD.effective_category = 'WORKER_FAULT' THEN 1 ELSE 0 END),
               updated_at = clock_timestamp()
         WHERE a.worker_id = NEW.worker_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'contribution_correction_without_aggregate'
                USING ERRCODE = 'integrity_constraint_violation',
                      CONSTRAINT = 'trg_job_reputation_contributions_guard_update';
        END IF;
    END IF;
    RETURN NEW;
END;
"""

CORRECTION_CHECK_BODY = """
BEGIN
    IF NEW.correction_version = 1 AND NOT EXISTS (
           SELECT 1 FROM public.disputes d
            WHERE d.id = NEW.corrected_by_dispute_id AND d.job_id = NEW.job_id
              AND d.status = 'RESOLVED' AND d.decision = 'UPHELD') THEN
        RAISE EXCEPTION 'contribution_correction_without_upheld_dispute'
            USING ERRCODE = 'integrity_constraint_violation',
                  CONSTRAINT = 'trg_job_reputation_contributions_check_correction';
    END IF;
    RETURN NULL;
END;
"""

RESOLUTION_CHECK_BODY = """
BEGIN
    IF NEW.decision = 'UPHELD' AND NOT EXISTS (
           SELECT 1 FROM public.job_reputation_contributions c
            WHERE c.job_id = NEW.job_id AND c.correction_version = 1 AND c.corrected_by_dispute_id = NEW.id) THEN
        RAISE EXCEPTION 'dispute_upheld_without_correction'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_disputes_check_resolution';
    END IF;
    IF EXISTS (SELECT 1 FROM public.retention_exceptions e WHERE e.dispute_id = NEW.id AND e.status = 'OPEN') THEN
        RAISE EXCEPTION 'dispute_resolved_with_open_marker'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_disputes_check_resolution';
    END IF;
    IF NEW.decision = 'REJECTED' AND EXISTS (
           SELECT 1 FROM public.job_reputation_contributions c WHERE c.corrected_by_dispute_id = NEW.id) THEN
        RAISE EXCEPTION 'dispute_rejected_with_correction'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_disputes_check_resolution';
    END IF;
    RETURN NULL;
END;
"""

AGGREGATE_GUARD_BODY = """
DECLARE
    writer xid8;
BEGIN
    -- One write per aggregate row per transaction. A resolution transaction writes the aggregate exactly once, through the
    -- correction; any other aggregate write in it, before or after, is a second write and is refused. Finalization writes one
    -- aggregate row once per transaction and is unchanged.
    -- ``OLD.xmin`` is the transaction that wrote the old version, and inside a SAVEPOINT that is the SUBTRANSACTION id, which
    -- never equals the top-level id of ``pg_current_xact_id()``. So the test is not an id comparison: the old version was
    -- written by this very transaction exactly when its writer is still ``in progress`` (a released savepoint stays in
    -- progress until the top-level COMMIT; a rolled-back one is aborted and leaves no visible version). A version written
    -- by another transaction that we can see has committed.
    writer := (((pg_current_xact_id()::text::bigint >> 32) << 32) | OLD.xmin::text::bigint)::text::xid8;
    IF pg_xact_status(writer) = 'in progress' THEN
        RAISE EXCEPTION 'aggregate_second_write_in_transaction'
            USING ERRCODE = 'integrity_constraint_violation',
                  CONSTRAINT = 'trg_worker_reputation_aggregates_guard_update';
    END IF;
    RETURN NEW;
END;
"""

BODIES = {
    "fn_job_reputation_contributions_guard_update": ("correction", CORRECTION_GUARD_BODY),
    "fn_job_reputation_contributions_check_correction": ("check", CORRECTION_CHECK_BODY),
    "fn_disputes_check_resolution": ("resolution", RESOLUTION_CHECK_BODY),
    "fn_worker_reputation_aggregates_guard_update": ("aggregate", AGGREGATE_GUARD_BODY),
}


def _function(name: str, tag: str, body: str) -> str:
    return (
        f"CREATE FUNCTION public.{name}() RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER"
        f" SET search_path = pg_catalog AS ${tag}${body}${tag}$"
    )


FUNCTION_SQL = tuple(_function(name, tag, body) for name, (tag, body) in BODIES.items())
TRIGGER_SQL = tuple(
    f"CREATE {'CONSTRAINT ' if 'DEFERRABLE' in clause else ''}TRIGGER {trigger} {clause} EXECUTE FUNCTION public.{function}()"
    for _, trigger, function, clause in GUARD_DEFINITIONS
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"Dispute authority refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


def grant(statement: str) -> None:
    for group, privilege, table, columns in RUNTIME_GRANTS:
        op.execute(statement.format(target=f"{privilege} ({', '.join(columns)})", table=table, group=group))


def verify(bind: sa.engine.Connection, script, *, granted: bool, guarded: bool) -> None:  # noqa: ANN001
    """The state of ``0027`` (``granted`` and ``guarded`` False) or of this revision (both True), read-only.

    ``0017.verify`` judges the guards of ``0003`` to ``0015`` by the default list, which does not know the ``0024`` Listing
    guards, so the same checks are assembled here with the guard list of the deployed state."""
    admin = script.get_revision(ADMIN).module
    dispute = script.get_revision(DISPUTE).module
    matrix = script.get_revision(dispute.MATRIX).module
    added = admin.RUNTIME_GRANTS
    for earlier in (*CHAIN_PARENTS, INTENT, LISTING, PROVIDER, ADMISSION, PARENT):
        added += script.get_revision(earlier).module.RUNTIME_GRANTS
    if granted:
        added += RUNTIME_GRANTS
    script.get_revision(dispute.READER).module.check_privileges(
        bind, matrix, dispute.base_grants(script, matrix) + dispute.RUNTIME_GRANTS + added
    )
    keys = script.get_revision(dispute.KEYS).module
    hold = script.get_revision(dispute.HOLD).module
    keys.check_provisioning(bind, matrix, keys.PROVISION_GRANTS + hold.PROVISION_GRANTS, granted=True)
    problems: list[str] = []
    drift = dispute.role_definition_problems(bind)
    if drift:
        problems.append("roles differ from the approved definition: " + matrix.report(drift))
    problems += script.get_revision(dispute.RECOVERY).module.recovery_problems(bind)
    guards = (
        rollout_readiness.GUARDS
        + rollout_readiness.LISTING_VERSION_GUARDS
        + rollout_readiness.QUOTE_GUARDS
        + rollout_readiness.PROVIDER_GUARDS
        + rollout_readiness.ADMISSION_GUARDS
    )
    if guarded:
        guards += rollout_readiness.AUTHORITY_GUARDS
    problems += [
        str(problem)
        for problem in rollout_readiness.guard_problems(bind, guards)
        + rollout_readiness.unique_key_problems(bind)
        + rollout_readiness.hold_problems(bind)
        + rollout_readiness.listing_version_shape_problems(bind)
        + rollout_readiness.provider_registration_problems(bind)
        + rollout_readiness.admission_problems(bind)
        + rollout_readiness.settlement_problems(bind)
        + rollout_readiness.dispute_problems(bind, authority=guarded)
    ]
    problems += script.get_revision(admin.PURGE).module.purge_problems(bind, script, granted=True)
    problems += [str(problem) for problem in rollout_readiness.admin_view_problems(bind)]
    if problems:
        raise refuse("privileges or guards differ from the matrix: " + matrix.report(problems))
    # The Indexer group is not touched by this revision; it must still read exactly as 0025 leaves it.
    chain = script.get_revision(CHAIN).module
    chain_keys = script.get_revision(chain.KEYS).module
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
            + script.get_revision(PROVIDER).module.INDEXER_GRANTS
        )
        for column in columns
    }
    indexer = chain_keys.effective_findings(bind, roles, expected) + chain_keys.ownership_findings(bind, roles)
    if indexer:
        raise refuse("Indexer privileges differ from the matrix: " + matrix.report(indexer))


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
    verify(bind, script, granted=False, guarded=False)
    existing = sorted(
        bind.execute(
            sa.text("SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND proname = ANY(:names)"),
            {"names": list(FUNCTIONS)},
        ).scalars()
    )
    if existing:
        raise refuse(f"these objects already exist: {existing!r}")

    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute(
        "LOCK TABLE public.disputes, public.job_reputation_contributions, public.worker_reputation_aggregates,"
        " public.retention_exceptions IN ACCESS EXCLUSIVE MODE"
    )
    grant("GRANT {target} ON public.{table} TO {group}")
    # Before the triggers exist: the predecessor guard checks treat any further trigger on these tables as drift.
    verify(bind, script, granted=True, guarded=False)
    for statement in FUNCTION_SQL:
        op.execute(statement)
    for name in FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC")
    for statement in TRIGGER_SQL:
        op.execute(statement)
    verify(bind, script, granted=True, guarded=True)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    script.get_revision(ADMIN).module.preflight(bind, script)
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute(
        "LOCK TABLE public.disputes, public.job_reputation_contributions, public.worker_reputation_aggregates,"
        " public.retention_exceptions IN ACCESS EXCLUSIVE MODE"
    )
    for table, trigger, _, _ in reversed(GUARD_DEFINITIONS):
        op.execute(f"DROP TRIGGER {trigger} ON public.{table}")
    for name in reversed(FUNCTIONS):
        op.execute(f"DROP FUNCTION public.{name}()")
    grant("REVOKE {target} ON public.{table} FROM {group}")
