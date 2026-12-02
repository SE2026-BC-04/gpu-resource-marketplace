"""Read-only Phase 2B rollout readiness probe (``P2B-MIG-05``), pinned to revision ``0007_phase2b_r2_grants``.

``probe_phase2_rollout`` reports why a database does not carry the complete R1 + R2 rollout: the applied revision, the
tables of the approved matrix, the runtime role definitions, the effective privileges and the guard triggers. It
reuses the checks the migrations already own (``run_privilege_check`` of the R2 revision, ``role_definition_problems``)
so there is one privilege matrix, and it runs inside a ``READ ONLY`` transaction that is always rolled back. It repairs
nothing and fails closed: whatever it cannot verify is a problem.

Nothing calls it yet. Wiring it into Manager activation, and the database identity that runs it, are open TV1
decisions: no runtime role may read ``alembic_version``, so under a runtime login the report is never ready. See
``docs/development/handoffs/phase2/TV2_P2B_MIG05_READINESS.md``.

A report is a point-in-time observation. It does not compare function bodies, constraints, indexes or column types,
and it does not replace ``tools/verify_alembic_head.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import ModuleType

from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from gpu_marketplace.common.db_roles import role_definition_problems

PHASE2_ROLLOUT_REVISION = "0007_phase2b_r2_grants"

# pg_trigger.tgtype bits: ROW = 1, BEFORE = 2, DELETE = 8, UPDATE = 16.
_TRIGGER_TYPES = {"UPDATE": 19, "DELETE": 11}

# The guards of revisions 0003, 0004, 0005 and 0007: (table, trigger, function, event).
_GUARDS = (
    ("jobs", "trg_jobs_guard_update", "fn_jobs_guard_update", "UPDATE"),
    ("jobs", "trg_jobs_guard_delete", "fn_jobs_guard_delete", "DELETE"),
    ("gpu_listings", "trg_gpu_listings_guard_update", "fn_gpu_listings_guard_update", "UPDATE"),
    ("allocations", "trg_allocations_guard_update", "fn_allocations_guard_update", "UPDATE"),
    ("result_inbox", "trg_result_inbox_guard_update", "fn_result_inbox_guard_update", "UPDATE"),
)

_TRIGGER_QUERY = text("""
    SELECT t.tgenabled IN ('O', 'A') AS enabled,
           t.tgtype AS kind,
           t.tgqual IS NULL AS unconditional,
           t.tgattr = ''::pg_catalog.int2vector AS all_columns,
           n.nspname = 'public' AND p.proname = :function AND p.pronargs = 0
               AND p.prorettype = 'pg_catalog.trigger'::pg_catalog.regtype AS expected_function,
           p.prosecdef AS security_definer,
           coalesce('search_path=pg_catalog' = ANY(p.proconfig), false) AS pinned_search_path,
           EXISTS (
               SELECT 1 FROM pg_catalog.aclexplode(coalesce(p.proacl, pg_catalog.acldefault('f', p.proowner))) AS a
               WHERE a.grantee = 0
           ) AS public_execute
    FROM pg_catalog.pg_trigger AS t
    JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
    JOIN pg_catalog.pg_namespace AS cn ON cn.oid = c.relnamespace
    JOIN pg_catalog.pg_proc AS p ON p.oid = t.tgfoid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    WHERE cn.nspname = 'public' AND c.relname = :table AND t.tgname = :trigger AND NOT t.tgisinternal
""")


@dataclass(frozen=True)
class RolloutReadiness:
    """Every reason found against activation. Messages name database objects only, never a URL or a credential."""

    problems: tuple[str, ...]

    @property
    def ready(self) -> bool:
        return not self.problems


def probe_phase2_rollout(engine: Engine, script: ScriptDirectory) -> RolloutReadiness:
    """Inspect the database behind ``engine``; ``script`` is the repository migration directory."""
    try:
        revision = script.get_revision(PHASE2_ROLLOUT_REVISION).module
    except Exception as error:
        return RolloutReadiness(
            (f"revision: {PHASE2_ROLLOUT_REVISION} is not available in the migration scripts ({type(error).__name__})",)
        )

    try:
        with engine.connect() as connection:
            # An explicit isolation level also overrides an AUTOCOMMIT engine, where READ ONLY would not hold.
            connection.execution_options(isolation_level="REPEATABLE READ")
            try:
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                problems = [
                    *_revision_problems(connection),
                    *_matrix_problems(connection, revision),
                    *_trigger_problems(connection),
                ]
            finally:
                connection.rollback()
    except SQLAlchemyError as error:
        # The driver message can carry the connection target, so only the error class is reported.
        return RolloutReadiness((f"database: readiness check failed ({type(error).__name__})",))
    return RolloutReadiness(tuple(problems))


def _revision_problems(connection: Connection) -> list[str]:
    exists = connection.execute(text("SELECT pg_catalog.to_regclass('public.alembic_version') IS NOT NULL")).scalar_one()
    if not exists:
        return ["revision: public.alembic_version does not exist"]
    readable, user = connection.execute(
        text("SELECT pg_catalog.has_table_privilege('public.alembic_version', 'SELECT'), current_user")
    ).one()
    if not readable:
        return [f"revision: public.alembic_version is not readable by {user}; the applied revision is unverified"]
    versions = sorted(connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PHASE2_ROLLOUT_REVISION]:
        return [f"revision: public.alembic_version must hold exactly [{PHASE2_ROLLOUT_REVISION!r}], found {versions!r}"]
    return []


def _matrix_problems(connection: Connection, revision: ModuleType) -> list[str]:
    """Tables and roles of the approved matrix, then the self-check of the R2 revision over them."""
    tables = sorted({table for _, _, table, _ in revision.PHASE1_API_GRANTS + revision.R2_GRANTS})
    present = set(
        connection.execute(
            text(
                "SELECT c.relname FROM pg_catalog.pg_class AS c "
                "WHERE c.relnamespace = 'public'::pg_catalog.regnamespace AND c.relkind IN ('r', 'p')"
            )
        ).scalars()
    )
    problems = [f"schema: table public.{table} is missing" for table in tables if table not in present]

    roles = set(connection.execute(text("SELECT rolname FROM pg_catalog.pg_roles")).scalars())
    problems += [f"roles: {role} does not exist" for role in revision.RUNTIME_ROLES if role not in roles]

    incomplete = bool(problems)
    problems += [f"roles: {problem}" for problem in role_definition_problems(connection)]
    # The privilege self-check cannot run over a missing table or role.
    if incomplete:
        return [*problems, "privileges: not evaluated while tables or runtime roles are missing"]
    try:
        revision.run_privilege_check(connection)
    except RuntimeError as error:
        # The revision words its refusal for a migration run; the findings are inside the message.
        problems.append(f"privileges: {error}")
    return problems


def _trigger_problems(connection: Connection) -> list[str]:
    mode = connection.execute(text("SELECT pg_catalog.current_setting('session_replication_role')")).scalar_one()
    problems = [] if mode == "origin" else [f"trigger: session_replication_role is {mode!r}, expected 'origin'"]

    for table, trigger, function, operation in _GUARDS:
        name = f"trigger: {trigger} on public.{table}"
        row = connection.execute(
            _TRIGGER_QUERY, {"table": table, "trigger": trigger, "function": function}
        ).mappings().one_or_none()
        if row is None:
            problems.append(f"{name} is missing")
            continue
        if not row["enabled"]:
            problems.append(f"{name} is not enabled for ordinary sessions")
        if row["kind"] != _TRIGGER_TYPES[operation]:
            problems.append(f"{name} is not BEFORE {operation} FOR EACH ROW")
        if not row["unconditional"]:
            problems.append(f"{name} has a WHEN condition")
        if not row["all_columns"]:
            problems.append(f"{name} is limited to some columns")
        if not row["expected_function"]:
            problems.append(f"{name} does not execute public.{function}()")
            continue
        if row["security_definer"]:
            problems.append(f"{name}: its function is SECURITY DEFINER")
        if not row["pinned_search_path"]:
            problems.append(f"{name}: its function does not pin search_path to pg_catalog")
        if row["public_execute"]:
            problems.append(f"{name}: its function is executable by PUBLIC")
    return problems
