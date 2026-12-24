"""Gate B settlement fence: one slot per Job on ``execution_attempts``, its guards and the Manager column grant.

Authorization: TV1 ``DEC-P2B-GATE-B-MVP-CODE-AUTH-05`` (PR #139 comment 7371536282), steps 1 to 3, on development
and test databases only. Applying this file to any other database is not authorized by that decision. Contract:
``docs/design/database-design.md`` 11.1.2 and ``TV2_GATE_B_FENCE_LEDGER_V03_DELTA.md``.

No table is added. Recovery roles, functions and the ``LIFTED`` edge are not part of this revision: until a later,
separately authorized one, nothing but the database owner can leave a held slot.

The runtime guards apply to every role except the database owner and superusers, against which the database cannot
prove anything. It also cannot prove that a verdict is true or which process sends an acknowledgement.

Preconditions, all fail closed: ``search_path`` resolving to schema ``public``, exact parent revision, one approved head,
approved roles and effective privileges, no connected Manager login, a coherent graph for every ``RUNNING`` Job, and
either a database that never numbered a Job or the operator attestation ``GPM_SETTLEMENT_NEVER_ENABLED=1``. Empty
result tables are not proof: retention purges them.

**Mandatory operator precondition:** settlement writers are stopped and cannot reconnect until the revision has
committed, old binaries included. The connected-login check reads ``pg_stat_activity`` once: it catches a forgotten
process and serializes nothing, so it does not replace that quiescence.

Downgrade needs ``READ COMMITTED`` and refuses while a slot is not ``IDLE`` or a recovery record exists. Both
directions need ``search_path`` to resolve to ``public`` and bound every lock wait: the session's ``lock_timeout``, or
``10s`` when it has none. A timeout rolls the whole transaction back.

Revision ID: 0010_settlement_fence
Revises: 0009_outbox_repair_fence
Create Date: 2026-12-04
"""

import os
from collections.abc import Sequence
from types import ModuleType
from typing import Union

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

from gpu_marketplace.common.db_roles import role_definition_problems

revision: str = "0010_settlement_fence"
down_revision: Union[str, None] = "0009_outbox_repair_fence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0009_outbox_repair_fence"
# The revision whose ``check_privileges`` compares an arbitrary grant list, column by column.
READER = "0008_manager_revision_read"
MATRIX = "0007_phase2b_r2_grants"
ATTESTATION_VAR = "GPM_SETTLEMENT_NEVER_ENABLED"
# A later revision adds its exact id here; no descendant is accepted automatically.
APPROVED_HEADS = (revision, "0011_worker_key_raw_unique", "0012_key_provisioning_grants", "0013_worker_security_hold", "0014_gate_b_recovery", "0015_job_purge", "0016_dispute_schema", "0017_admin_aggregate_grants", "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
TABLE = "execution_attempts"
# Every table the revision reads, alters or puts a trigger on; the unqualified DDL must find these in ``public``.
FENCE_TABLES = (TABLE, "jobs", "allocations", "result_inbox", "signed_results", "job_reputation_contributions")
DEFAULT_LOCK_TIMEOUT = "10s"  # the value of revisions 0006 and 0009
UUID = postgresql.UUID(as_uuid=False)


class XID8(sa.types.UserDefinedType):
    """``xid8``: the closing transaction id, which SQLAlchemy has no type for."""

    cache_ok = True

    def get_col_spec(self, **_: object) -> str:
        return "xid8"


TIMESTAMPTZ = postgresql.TIMESTAMP(timezone=True, precision=6)

# Every settlement column the Manager writes. ``closed_xid`` is assigned by the guard, ``recovery_log`` by nobody yet.
MANAGER_COLUMNS = tuple(
    f"settlement_{name}"
    for name in (
        "state", "version", "operation_id", "kind", "inbox_id", "result_id", "rejection_code", "opened_at",
        "owner_instance", "unresolved_reason", "closed_as",
    )
)
FENCE_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = (
    ("gpm_manager_rw", "UPDATE", TABLE, MANAGER_COLUMNS),
)
# The whole delta over the 0007 matrix once this revision is applied (0008's column read, the 0009 repair columns
# and the fence grant); the rollout probe reads it from the head revision.
METADATA_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = (
    ("gpm_manager_rw", "SELECT", "alembic_version", ("version_num",)),
    (
        "gpm_manager_rw", "UPDATE", "execution_outbox",
        ("repair_owner", "repair_lease_until", "repair_version", "repair_count", "repair_next_at"),
    ),
) + FENCE_GRANTS

DEFINITIVE = "'UNKNOWN_KEY','KEY_WORKER_MISMATCH','CONTEXT_MISMATCH','INVALID_SIGNATURE'"
IDENTITY_SHAPE = (
    "settlement_operation_id IS NOT NULL AND settlement_kind IS NOT NULL AND settlement_opened_at IS NOT NULL "
    "AND settlement_owner_instance IS NOT NULL"
)
NO_IDENTITY = (
    "settlement_operation_id IS NULL AND settlement_kind IS NULL AND settlement_inbox_id IS NULL "
    "AND settlement_result_id IS NULL AND settlement_rejection_code IS NULL AND settlement_opened_at IS NULL "
    "AND settlement_owner_instance IS NULL"
)
CHECKS = (
    ("ck_execution_attempts_settlement_state", "settlement_state IN ('IDLE','OPEN','CLOSED','UNRESOLVED')"),
    ("ck_execution_attempts_settlement_version", "settlement_version >= 0"),
    (
        "ck_execution_attempts_settlement_kind",
        "settlement_kind IS NULL OR COALESCE(CASE settlement_kind "
        "WHEN 'FINALIZE' THEN settlement_inbox_id IS NOT NULL AND settlement_result_id IS NOT NULL "
        "AND settlement_rejection_code IS NULL "
        "WHEN 'REJECT' THEN settlement_inbox_id IS NOT NULL AND settlement_result_id IS NOT NULL "
        f"AND settlement_rejection_code IN ({DEFINITIVE}) "
        "WHEN 'FALLBACK' THEN settlement_inbox_id IS NULL AND settlement_result_id IS NULL "
        "AND settlement_rejection_code IS NULL "
        "ELSE false END, false)",
    ),
    (
        "ck_execution_attempts_settlement_shape",
        "COALESCE(CASE settlement_state "
        f"WHEN 'IDLE' THEN settlement_unresolved_reason IS NULL AND (({NO_IDENTITY} AND settlement_closed_as IS NULL) "
        f"OR ({IDENTITY_SHAPE} AND settlement_closed_as IS NOT NULL)) "
        f"WHEN 'OPEN' THEN {IDENTITY_SHAPE} AND settlement_closed_as IS NULL AND settlement_unresolved_reason IS NULL "
        f"WHEN 'CLOSED' THEN {IDENTITY_SHAPE} AND settlement_closed_as IN ('COMMITTED','NO_EFFECT','ROLLED_BACK') "
        "AND settlement_unresolved_reason IS NULL "
        f"WHEN 'UNRESOLVED' THEN {IDENTITY_SHAPE} AND settlement_unresolved_reason IS NOT NULL "
        "ELSE false END, false)",
    ),
    (
        "ck_execution_attempts_settlement_values",
        "COALESCE(settlement_closed_as IN ('COMMITTED','NO_EFFECT','ROLLED_BACK','LIFTED'), true) AND "
        "COALESCE(settlement_unresolved_reason IN "
        "('COMMIT_UNKNOWN','VERDICT_CHANGED','ROLLBACK_UNPROVEN','CONTRADICTION'), true) AND "
        "jsonb_typeof(settlement_recovery_log) = 'array'",
    ),
)

# Shared head of the three guards: owner and superuser pass, any other caller must be exactly a Manager.
CALLER = """
    WITH RECURSIVE held(oid) AS (
        SELECT r.oid FROM pg_catalog.pg_roles r WHERE r.rolname = current_user
        UNION
        SELECT m.roleid FROM pg_catalog.pg_auth_members m JOIN held ON m.member = held.oid
    )
    SELECT coalesce(bool_or(g.rolname = 'gpm_api_rw'), false),
           coalesce(bool_or(g.rolname = 'gpm_manager_rw'), false)
      INTO in_api, in_manager
      FROM held JOIN pg_catalog.pg_roles g ON g.oid = held.oid;

    IF NOT in_api AND NOT in_manager THEN
        SELECT r.rolsuper OR r.oid = d.datdba INTO is_maintenance
          FROM pg_catalog.pg_roles r, pg_catalog.pg_database d
         WHERE r.rolname = current_user AND d.datname = current_database();
        IF coalesce(is_maintenance, false) THEN
            RETURN NEW;
        END IF;
    END IF;
    IF in_api OR NOT in_manager THEN
        RAISE EXCEPTION 'settlement_role_not_permitted'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
"""


def _guard_function(name: str, declare: str, body: str) -> str:
    return f"""
CREATE FUNCTION public.{name}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $fence$
DECLARE
    in_api boolean;
    in_manager boolean;
    is_maintenance boolean;
{declare}
BEGIN
{body}
END;
$fence$
"""


def _refuse(reason: str) -> str:
    return f"RAISE EXCEPTION '{reason}' USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;"


SLOT_BODY = f"""{CALLER}
    IF (to_jsonb(NEW) - ARRAY[{", ".join(f"'{c}'" for c in MANAGER_COLUMNS)}, 'settlement_closed_xid'])
       IS DISTINCT FROM
       (to_jsonb(OLD) - ARRAY[{", ".join(f"'{c}'" for c in MANAGER_COLUMNS)}, 'settlement_closed_xid']) THEN
        {_refuse("settlement_attempt_immutable")}
    END IF;
    IF NEW.settlement_version IS DISTINCT FROM OLD.settlement_version + 1 THEN
        {_refuse("settlement_version_step")}
    END IF;

    IF OLD.settlement_state = 'IDLE' AND NEW.settlement_state = 'OPEN' THEN
        IF NEW.settlement_operation_id IS NOT DISTINCT FROM OLD.settlement_operation_id THEN
            {_refuse("settlement_operation_reused")}
        END IF;
        IF NOT EXISTS (SELECT 1 FROM public.jobs j WHERE j.id = NEW.job_id AND j.status = 'RUNNING') THEN
            {_refuse("settlement_open_needs_running_job")}
        END IF;
        IF NEW.settlement_kind <> 'FALLBACK' AND NOT EXISTS (
            SELECT 1 FROM public.result_inbox i
             WHERE i.id = NEW.settlement_inbox_id AND i.result_id = NEW.settlement_result_id
               AND i.bound_job_id = NEW.job_id AND i.bound_attempt_id = NEW.attempt_id AND i.state = 'PENDING') THEN
            {_refuse("settlement_open_needs_pending_row")}
        END IF;
        NEW.settlement_closed_xid = NULL;
        RETURN NEW;
    END IF;

    IF ROW(NEW.settlement_operation_id, NEW.settlement_kind, NEW.settlement_inbox_id, NEW.settlement_result_id,
           NEW.settlement_rejection_code, NEW.settlement_opened_at, NEW.settlement_owner_instance)
       IS DISTINCT FROM
       ROW(OLD.settlement_operation_id, OLD.settlement_kind, OLD.settlement_inbox_id, OLD.settlement_result_id,
           OLD.settlement_rejection_code, OLD.settlement_opened_at, OLD.settlement_owner_instance) THEN
        {_refuse("settlement_identity_immutable")}
    END IF;

    IF OLD.settlement_state = 'OPEN' AND NEW.settlement_state = 'CLOSED' THEN
        -- The intent must already be committed: a row written by this transaction is not durable yet.
        IF OLD.xmin = pg_current_xact_id()::xid THEN
            {_refuse("settlement_intent_not_durable")}
        END IF;
        NEW.settlement_closed_xid = pg_current_xact_id();
        RETURN NEW;
    END IF;

    IF NEW.settlement_closed_as IS DISTINCT FROM OLD.settlement_closed_as
       OR NEW.settlement_closed_xid IS DISTINCT FROM OLD.settlement_closed_xid THEN
        {_refuse("settlement_closure_immutable")}
    END IF;
    IF OLD.settlement_state = 'CLOSED' AND NEW.settlement_state = 'IDLE' THEN
        IF OLD.settlement_closed_xid = pg_current_xact_id() THEN
            {_refuse("settlement_acknowledgement_too_early")}
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.settlement_state IN ('OPEN', 'CLOSED') AND NEW.settlement_state = 'UNRESOLVED' THEN
        RETURN NEW;
    END IF;
    {_refuse("settlement_illegal_edge")}"""

# One COMMIT-time check per effect row: which closure, if any, entitles this transaction to write it.
EFFECT_BODY = f"""
    IF TG_TABLE_NAME = 'jobs' THEN
        IF NOT (OLD.status = 'RUNNING' AND NEW.status IN ('COMPLETED', 'FAILED')) THEN
            RETURN NEW;
        END IF;
        target_job = NEW.id;
    ELSIF TG_TABLE_NAME = 'allocations' THEN
        IF NOT (OLD.state = 'ACTIVE' AND NEW.state = 'RELEASED') THEN
            RETURN NEW;
        END IF;
        target_job = NEW.job_id;
    ELSIF TG_TABLE_NAME = 'result_inbox' THEN
        IF NOT (OLD.state = 'PENDING' AND NEW.state IN ('ACCEPTED', 'REJECTED')) THEN
            RETURN NEW;
        END IF;
        target_job = NEW.bound_job_id;
    ELSE
        target_job = NEW.job_id;
    END IF;
{CALLER}
    SELECT * INTO slot FROM public.execution_attempts a WHERE a.job_id = target_job;
    IF NOT FOUND THEN
        {_refuse("settlement_effect_without_attempt")}
    END IF;
    own = coalesce(slot.settlement_closed_xid = pg_current_xact_id(), false);

    IF TG_TABLE_NAME = 'result_inbox' THEN
        IF NEW.state = 'REJECTED' AND NEW.rejection_code IN ('NOT_SELECTED', 'ALREADY_TERMINAL') THEN
            -- Post-terminal housekeeping: no operation of its own, and only on an unheld terminal Job.
            IF NOT own
               AND EXISTS (SELECT 1 FROM public.jobs j
                            WHERE j.id = target_job AND j.status IN ('COMPLETED', 'FAILED', 'CANCELLED'))
               AND (slot.settlement_state = 'IDLE'
                    OR (slot.settlement_state = 'CLOSED' AND slot.settlement_closed_as = 'COMMITTED'
                        AND slot.settlement_kind IN ('FINALIZE', 'FALLBACK'))) THEN
                RETURN NEW;
            END IF;
            {_refuse("settlement_housekeeping_held")}
        END IF;
    END IF;

    IF NOT (own AND slot.settlement_state = 'CLOSED' AND slot.settlement_closed_as = 'COMMITTED') THEN
        {_refuse("settlement_effect_without_closure")}
    END IF;

    IF TG_TABLE_NAME = 'jobs' THEN
        bound = slot.settlement_kind
                = CASE WHEN NEW.failure_reason IS NOT DISTINCT FROM 'SYSTEM_FAULT' THEN 'FALLBACK' ELSE 'FINALIZE' END;
    ELSIF TG_TABLE_NAME = 'allocations' THEN
        bound = slot.settlement_kind IN ('FINALIZE', 'FALLBACK');
    ELSIF TG_TABLE_NAME = 'result_inbox' THEN
        bound = NEW.id = slot.settlement_inbox_id AND NEW.result_id IS NOT DISTINCT FROM slot.settlement_result_id
                AND NEW.bound_attempt_id = slot.attempt_id
                AND CASE NEW.state
                        WHEN 'ACCEPTED' THEN slot.settlement_kind = 'FINALIZE'
                        ELSE slot.settlement_kind = 'REJECT' AND NEW.rejection_code = slot.settlement_rejection_code
                    END;
    ELSIF TG_TABLE_NAME = 'signed_results' THEN
        bound = slot.settlement_kind = 'FINALIZE' AND NEW.result_id = slot.settlement_result_id
                AND NEW.attempt_id = slot.attempt_id;
    ELSE
        bound = slot.settlement_kind = 'FINALIZE';
    END IF;
    IF NOT coalesce(bound, false) THEN
        {_refuse("settlement_effect_binding")}
    END IF;
    RETURN NEW;"""

# The other direction: a COMMITTED closure must find the effect set of its own kind and identity at COMMIT.
CLOSURE_BODY = f"""
    IF NOT (OLD.settlement_state = 'OPEN' AND NEW.settlement_state = 'CLOSED'
            AND NEW.settlement_closed_as = 'COMMITTED') THEN
        RETURN NEW;
    END IF;
{CALLER}
    IF NEW.settlement_kind = 'REJECT' THEN
        present = EXISTS (SELECT 1 FROM public.result_inbox i
                           WHERE i.id = NEW.settlement_inbox_id AND i.state = 'REJECTED'
                             AND i.rejection_code = NEW.settlement_rejection_code);
    ELSE
        present = NOT EXISTS (SELECT 1 FROM public.allocations l WHERE l.job_id = NEW.job_id AND l.state = 'ACTIVE')
                  AND EXISTS (SELECT 1 FROM public.allocations l WHERE l.job_id = NEW.job_id AND l.state = 'RELEASED');
        IF NEW.settlement_kind = 'FINALIZE' THEN
            present = present
                AND EXISTS (SELECT 1 FROM public.jobs j
                             WHERE j.id = NEW.job_id AND j.status IN ('COMPLETED', 'FAILED')
                               AND j.failure_reason IS DISTINCT FROM 'SYSTEM_FAULT')
                AND EXISTS (SELECT 1 FROM public.result_inbox i
                             WHERE i.id = NEW.settlement_inbox_id AND i.state = 'ACCEPTED')
                AND EXISTS (SELECT 1 FROM public.signed_results s
                             WHERE s.job_id = NEW.job_id AND s.result_id = NEW.settlement_result_id);
        ELSE
            present = present
                AND EXISTS (SELECT 1 FROM public.jobs j
                             WHERE j.id = NEW.job_id AND j.status = 'FAILED' AND j.failure_reason = 'SYSTEM_FAULT')
                AND NOT EXISTS (SELECT 1 FROM public.signed_results s WHERE s.job_id = NEW.job_id);
        END IF;
    END IF;
    IF NOT coalesce(present, false) THEN
        {_refuse("settlement_closure_without_effect")}
    END IF;
    RETURN NEW;"""

FUNCTIONS = (
    ("fn_execution_attempts_guard_update", "", SLOT_BODY),
    (
        "fn_settlement_effect_guard",
        "    target_job uuid;\n    slot public.execution_attempts%ROWTYPE;\n    own boolean;\n    bound boolean;",
        EFFECT_BODY,
    ),
    ("fn_settlement_closure_guard", "    present boolean;", CLOSURE_BODY),
)
# (table, trigger, function, timing): the slot guard is a plain row trigger, the others are checked at COMMIT.
TRIGGERS = (
    (TABLE, "trg_execution_attempts_guard_update", "fn_execution_attempts_guard_update", "BEFORE UPDATE"),
    (TABLE, "trg_execution_attempts_settlement_closure", "fn_settlement_closure_guard", "AFTER UPDATE"),
    ("jobs", "trg_jobs_settlement_effect", "fn_settlement_effect_guard", "AFTER UPDATE"),
    ("allocations", "trg_allocations_settlement_effect", "fn_settlement_effect_guard", "AFTER UPDATE"),
    ("result_inbox", "trg_result_inbox_settlement_effect", "fn_settlement_effect_guard", "AFTER UPDATE"),
    ("signed_results", "trg_signed_results_settlement_effect", "fn_settlement_effect_guard", "AFTER INSERT"),
    (
        "job_reputation_contributions",
        "trg_job_reputation_contributions_settlement_effect",
        "fn_settlement_effect_guard",
        "AFTER INSERT",
    ),
)

JOBS_DELETE_FENCE = """    IF EXISTS (
        SELECT 1 FROM public.execution_attempts a
         WHERE a.job_id = OLD.id AND NOT (
               a.settlement_state = 'IDLE'
               OR (a.settlement_state = 'CLOSED' AND a.settlement_closed_as = 'COMMITTED'
                   AND a.settlement_kind IN ('FINALIZE', 'FALLBACK')))) THEN
        RAISE EXCEPTION 'job_delete_settlement_held'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_jobs_guard_delete';
    END IF;
    RETURN OLD;"""


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"Settlement fence refused: {message}. The revision is rolled back as a whole; nothing was changed")


def jobs_delete_function(script, fenced: bool) -> str:  # noqa: ANN001 (alembic ScriptDirectory)
    """The 0004 body, with the fence check added in front of its only ``RETURN``."""
    original = script.get_revision("0004_phase1b_jobs_guard_delete").module.FUNCTION
    original = original.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    if not fenced:
        return original
    if original.count("    RETURN OLD;") != 1:
        raise refuse("fn_jobs_guard_delete of revision 0004 is not the expected body")
    return original.replace("    RETURN OLD;", JOBS_DELETE_FENCE, 1)


def require_public_resolution(bind: sa.engine.Connection) -> None:
    """``fn_jobs_guard_delete`` is replaced and the columns are added by unqualified name."""
    names = ("alembic_version", *FENCE_TABLES)
    resolves = bind.execute(
        sa.text(
            "SELECT current_schema() = 'public' AND bool_and(to_regclass(n) IS NOT DISTINCT FROM "
            "to_regclass('public.' || n)) FROM unnest(CAST(:names AS text[])) AS n"
        ),
        {"names": list(names)},
    ).scalar_one()
    if not resolves:
        raise refuse("search_path must resolve to schema public")


def bound_lock_waits(bind: sa.engine.Connection) -> None:
    if bind.execute(sa.text("SELECT current_setting('lock_timeout')")).scalar_one() == "0":
        bind.execute(sa.text(f"SET LOCAL lock_timeout = '{DEFAULT_LOCK_TIMEOUT}'"))


def run_preflight(
    bind: sa.engine.Connection, heads: Sequence[str], matrix: ModuleType, parent: ModuleType, reader: ModuleType
) -> None:
    require_public_resolution(bind)
    bound_lock_waits(bind)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    drift = role_definition_problems(bind)
    if drift:
        raise refuse("runtime roles differ from the approved definition: " + matrix.report(drift))
    reader.check_privileges(bind, matrix, matrix.PHASE1_API_GRANTS + matrix.R2_GRANTS + parent.METADATA_GRANTS)
    connected = bind.execute(
        sa.text(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND usename = 'gpm_manager_app'"
        )
    ).scalar_one()
    if connected:
        raise refuse("settlement writers are connected as gpm_manager_app")
    incoherent = bind.execute(
        sa.text(
            "SELECT count(*) FROM public.jobs j WHERE j.status = 'RUNNING' AND NOT ("
            "(SELECT count(*) FROM public.execution_attempts a WHERE a.job_id = j.id) = 1 "
            "AND (SELECT count(*) FROM public.allocations l WHERE l.job_id = j.id AND l.state = 'ACTIVE') = 1 "
            "AND NOT EXISTS (SELECT 1 FROM public.signed_results s WHERE s.job_id = j.id) "
            "AND NOT EXISTS (SELECT 1 FROM public.job_reputation_contributions c WHERE c.job_id = j.id) "
            "AND NOT EXISTS (SELECT 1 FROM public.result_inbox i WHERE i.bound_job_id = j.id AND i.state = 'ACCEPTED'))"
        )
    ).scalar_one()
    if incoherent:
        raise refuse(f"{incoherent} RUNNING Job(s) have an incoherent graph")
    never_numbered = not bind.execute(sa.text("SELECT is_called FROM public.jobs_enqueue_seq_seq")).scalar_one()
    if not never_numbered and os.environ.get(ATTESTATION_VAR) != "1":
        raise refuse(
            "this database has Job history and nothing attests that settlement was never enabled on it; "
            f"set {ATTESTATION_VAR}=1 only from deployment and activation records"
        )


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    matrix = script.get_revision(MATRIX).module
    parent = script.get_revision(PARENT).module
    reader = script.get_revision(READER).module
    run_preflight(bind, script.get_heads(), matrix, parent, reader)

    for column in (
        sa.Column("settlement_state", sa.String(10), nullable=False, server_default="IDLE"),
        sa.Column("settlement_version", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("settlement_operation_id", UUID),
        sa.Column("settlement_kind", sa.String(8)),
        sa.Column("settlement_inbox_id", UUID),
        sa.Column("settlement_result_id", UUID),
        sa.Column("settlement_rejection_code", sa.String(48)),
        sa.Column("settlement_opened_at", TIMESTAMPTZ),
        sa.Column("settlement_owner_instance", UUID),
        sa.Column("settlement_unresolved_reason", sa.String(32)),
        sa.Column("settlement_closed_as", sa.String(16)),
        sa.Column("settlement_closed_xid", XID8()),
        sa.Column("settlement_recovery_log", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    ):
        op.add_column(TABLE, column)
    for name, condition in CHECKS:
        op.create_check_constraint(name, TABLE, condition)

    for name, declare, body in FUNCTIONS:
        op.execute(_guard_function(name, declare, body))
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC")
    for table, trigger, function, timing in TRIGGERS:
        if timing.startswith("BEFORE"):
            op.execute(
                f"CREATE TRIGGER {trigger} {timing} ON public.{table} "
                f"FOR EACH ROW EXECUTE FUNCTION public.{function}()"
            )
        else:
            op.execute(
                f"CREATE CONSTRAINT TRIGGER {trigger} {timing} ON public.{table} DEFERRABLE INITIALLY DEFERRED "
                f"FOR EACH ROW EXECUTE FUNCTION public.{function}()"
            )
    op.execute(jobs_delete_function(script, fenced=True))

    for group, privilege, table, columns in FENCE_GRANTS:
        op.execute(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {group}")

    # Last statement before the revision can commit.
    reader.check_privileges(bind, matrix, matrix.PHASE1_API_GRANTS + matrix.R2_GRANTS + METADATA_GRANTS)


def run_downgrade_guard(bind: sa.engine.Connection) -> None:
    """Lock the attempts, then refuse to drop a held slot or a recovery record.

    The ``ACCESS EXCLUSIVE`` lock lasts until the surrounding transaction ends, so the drops run behind it.
    """
    # A stronger level keeps the snapshot of Alembic's own reads, which would hide a slot opened while the table
    # lock is awaited; the drop below would then destroy it.
    isolation = bind.execute(sa.text("SELECT current_setting('transaction_isolation')")).scalar_one()
    if isolation != "read committed":
        raise refuse(f"downgrade needs READ COMMITTED, the session runs {isolation!r}")
    require_public_resolution(bind)
    bound_lock_waits(bind)
    bind.execute(sa.text(f"LOCK TABLE public.{TABLE} IN ACCESS EXCLUSIVE MODE"))
    held = bind.execute(
        sa.text(
            "SELECT count(*) FROM public.execution_attempts "
            "WHERE settlement_state <> 'IDLE' OR settlement_recovery_log <> '[]'::jsonb"
        )
    ).scalar_one()
    if held:
        raise refuse(f"{held} settlement slot(s) are not IDLE or carry recovery records")


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade; offline SQL is refused")
    run_downgrade_guard(op.get_bind())  # locks the attempts; the drops below run in the same transaction
    for group, privilege, table, columns in reversed(FENCE_GRANTS):
        op.execute(f"REVOKE {privilege} ({', '.join(columns)}) ON public.{table} FROM {group}")
    op.execute(jobs_delete_function(op.get_context().script, fenced=False))
    for table, trigger, _, _ in reversed(TRIGGERS):
        op.execute(f"DROP TRIGGER {trigger} ON public.{table}")
    for name, _, _ in reversed(FUNCTIONS):
        op.execute(f"DROP FUNCTION public.{name}()")
    for name, _ in reversed(CHECKS):
        op.drop_constraint(name, TABLE, type_="check")
    for column in (*MANAGER_COLUMNS, "settlement_closed_xid", "settlement_recovery_log"):
        op.drop_column(TABLE, column)
