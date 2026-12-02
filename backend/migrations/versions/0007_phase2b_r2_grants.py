"""Phase 2B R2: column grants for the Phase 2 matrix and the two guard triggers.

Hand-written from ``PHASE2_ROLE_GRANTS.md`` sections 1-3 and ``GUARDS_TRIGGER_PLAN.md`` section 2. Coding
authorization: ``AUTHORIZE_PHASE2B_CODE - TV2-P2B-08 / G1-R2 (grants and guards only)`` (TV1, PR #66 comment
7341337690). No table, column or Phase 1 grant is changed; no role is created; nothing is granted to PUBLIC or to a
login role, and no runtime role gets DELETE, TRUNCATE, REFERENCES, TRIGGER or DDL.

The API privileges on ``result_inbox`` (D-01 option C: seven insert columns, ``SELECT(id, received_at)`` and the
restricted duplicate probe; never ``SELECT(original_envelope_raw)``) and ``INSERT(attempt_id)`` on
``execution_attempts`` / ``INSERT(event_id)`` on ``execution_outbox`` (D-05/D-13 P1, caller-generated identifiers)
rest on ``DEC-P2B-R2-SCOPED-ACK-01`` (TV1, PR #112 comment 7349305070): a delegated, scoped owner acceptance for
TV3/TV4/TV5, not their signatures and not an independent human review.

Also not here: D-19 repair columns, the optional D-09 index, Manager audit grants (D-04), any
``worker_public_keys`` provisioning writer (D-03/S-10) and the optional ``signed_results`` trigger (D-15, omitted by
the same decision).

Applying this revision does not activate Phase 2: the readiness probe (P2B-MIG-05) and the Manager loops are
separate, separately authorized work.

Fail closed: before any grant the revision requires exactly R1 as the current revision, one head, schema ``public``,
the approved role definitions and memberships, effective runtime privileges equal to the Phase 1 matrix, no relation
or column ACL entry for PUBLIC, a runtime login or with the grant option, and the database and schema baseline of
revision 0002: all four runtime roles can CONNECT to this database and use schema ``public``; each group holds exactly
that, explicitly and without the grant option; PUBLIC holds nothing on the database and the logins nothing directly
(the default PUBLIC USAGE on schema ``public`` is left alone). After the last grant it re-reads all of it and requires
the full matrix exactly; anything else (however it was obtained) rolls the whole revision back. Nothing is repaired.

Downgrade revokes only what this revision granted and drops its two triggers and functions. It removes no data.

Revision ID: 0007_phase2b_r2_grants
Revises: 0006_phase2b_schema
Create Date: 2026-12-02
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common.db_roles import role_definition_problems

revision: str = "0007_phase2b_r2_grants"
down_revision: Union[str, None] = "0006_phase2b_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0006_phase2b_schema"
API_GROUP = "gpm_api_rw"
MANAGER_GROUP = "gpm_manager_rw"
API_LOGIN = "gpm_api_app"
MANAGER_LOGIN = "gpm_manager_app"
GROUPS = (API_GROUP, MANAGER_GROUP)
LOGINS = (API_LOGIN, MANAGER_LOGIN)
RUNTIME_ROLES = GROUPS + LOGINS

ALL = None  # every column: granted at table level

# What this revision adds: (group, privilege, table, columns).
R2_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = (
    (API_GROUP, "SELECT", "execution_attempts", ("job_id", "attempt_id", "hard_deadline_at")),
    (
        API_GROUP,
        "INSERT",
        "result_inbox",
        (
            "result_id",
            "claimed_job_id",
            "claimed_attempt_id",
            "bound_job_id",
            "bound_attempt_id",
            "original_envelope_raw",
            "envelope_sha256",
        ),
    ),
    # RETURNING (id, received_at) and the duplicate probe on the digest and trusted binding; never the envelope.
    (
        API_GROUP,
        "SELECT",
        "result_inbox",
        ("id", "received_at", "result_id", "bound_job_id", "bound_attempt_id", "envelope_sha256"),
    ),
    (MANAGER_GROUP, "SELECT", "gpu_listings", ("id", "worker_id", "status", "total_gpu_count", "allocated_gpu_count")),
    (MANAGER_GROUP, "UPDATE", "gpu_listings", ("allocated_gpu_count",)),
    (
        MANAGER_GROUP,
        "SELECT",
        "jobs",
        (
            "id",
            "listing_id",
            "worker_id",
            "status",
            "requested_gpu_count",
            "duration_seconds",
            "submitted_at",
            "enqueue_seq",
            "started_at",
            "terminal_at",
            "failure_reason",
        ),
    ),
    (MANAGER_GROUP, "UPDATE", "jobs", ("status", "started_at", "terminal_at", "failure_reason")),
    (
        MANAGER_GROUP,
        "SELECT",
        "worker_public_keys",
        ("key_id", "worker_id", "public_key_raw", "registered_at", "retired_at"),
    ),
    (MANAGER_GROUP, "SELECT", "worker_reputation_aggregates", ("worker_id", "successful_jobs", "worker_fault_jobs")),
    (
        MANAGER_GROUP,
        "INSERT",
        "worker_reputation_aggregates",
        ("worker_id", "successful_jobs", "worker_fault_jobs", "updated_at"),
    ),
    (MANAGER_GROUP, "UPDATE", "worker_reputation_aggregates", ("successful_jobs", "worker_fault_jobs", "updated_at")),
    (MANAGER_GROUP, "SELECT", "execution_attempts", ALL),
    (
        MANAGER_GROUP,
        "INSERT",
        "execution_attempts",
        ("attempt_id", "job_id", "started_at", "finish_due_at", "hard_deadline_at"),
    ),
    (MANAGER_GROUP, "SELECT", "allocations", ALL),
    (MANAGER_GROUP, "INSERT", "allocations", ("job_id", "listing_id", "gpu_count", "allocated_at")),
    (MANAGER_GROUP, "UPDATE", "allocations", ("state", "released_at")),
    (MANAGER_GROUP, "SELECT", "execution_outbox", ALL),
    (
        MANAGER_GROUP,
        "INSERT",
        "execution_outbox",
        ("event_id", "attempt_id", "event_type", "dispatch_payload", "next_retry_at"),
    ),
    (
        MANAGER_GROUP,
        "UPDATE",
        "execution_outbox",
        (
            "state",
            "delivery_attempts",
            "next_retry_at",
            "lease_owner",
            "lease_until",
            "lease_version",
            "acked_at",
            "updated_at",
        ),
    ),
    (MANAGER_GROUP, "SELECT", "result_inbox", ALL),
    (MANAGER_GROUP, "UPDATE", "result_inbox", ("state", "rejection_code", "processed_at")),
    (MANAGER_GROUP, "SELECT", "signed_results", ALL),
    (
        MANAGER_GROUP,
        "INSERT",
        "signed_results",
        (
            "result_id",
            "job_id",
            "attempt_id",
            "worker_id",
            "listing_id",
            "key_id",
            "schema_version",
            "outcome",
            "failure_reason",
            "result_digest",
            "finished_at_wire",
            "payload_jcs_raw",
            "original_envelope_raw",
            "signature_raw",
            "verified_at",
            "accepted_at",
        ),
    ),
    (MANAGER_GROUP, "SELECT", "job_reputation_contributions", ALL),
    (
        MANAGER_GROUP,
        "INSERT",
        "job_reputation_contributions",
        ("job_id", "worker_id", "initial_category", "effective_category", "applied_at", "updated_at"),
    ),
)

# What the API already holds from revision 0002 (unchanged by R2). The Manager holds no table privilege before R2.
PHASE1_API_GRANTS: tuple[tuple[str, str, str, tuple[str, ...] | None], ...] = tuple(
    (API_GROUP, "SELECT", table, ALL)
    for table in ("roles", "users", "user_roles", "workers", "gpu_listings", "jobs", "worker_reputation_aggregates")
) + (
    (API_GROUP, "SELECT", "worker_public_keys", ("key_id", "worker_id", "registered_at", "retired_at")),
    (API_GROUP, "INSERT", "gpu_listings", ("worker_id", "gpu_model", "vram_gb", "total_gpu_count", "mock_price_per_hour")),
    (API_GROUP, "UPDATE", "gpu_listings", ("gpu_model", "vram_gb", "total_gpu_count", "status", "mock_price_per_hour")),
    (
        API_GROUP,
        "INSERT",
        "jobs",
        (
            "client_id",
            "listing_id",
            "worker_id",
            "requested_gpu_count",
            "duration_seconds",
            "submitted_at",
            "idempotency_key",
            "request_sha256",
            "correlation_id",
        ),
    ),
    (API_GROUP, "UPDATE", "jobs", ("status", "terminal_at")),
    (
        API_GROUP,
        "INSERT",
        "simulation_references",
        ("job_id", "seed_value", "algorithm_version", "expected_outcome", "expected_failure_reason", "expected_digest"),
    ),
    (
        API_GROUP,
        "INSERT",
        "audit_events",
        (
            "actor_kind",
            "actor_ref",
            "correlation_id",
            "subject_type",
            "subject_id",
            "event_type",
            "outcome",
            "metadata_redacted",
        ),
    ),
)

COLUMN_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "REFERENCES")
TABLE_PRIVILEGES = ("DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
SEQUENCE_PRIVILEGES = ("USAGE", "SELECT", "UPDATE")
# Unqualified names this revision relies on; each must resolve to its table in schema public.
SEARCH_PATH_NAMES = ("alembic_version", "gpu_listings", "jobs", "allocations", "result_inbox")
MAX_REPORTED_FINDINGS = 20


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"Phase 2B R2 refused: {message}. The revision is rolled back as a whole; nothing was changed")


def explicit_acl_problems(bind: sa.engine.Connection) -> list[str]:
    """ACL entries the matrix never allows: to PUBLIC, directly to a runtime login, or with the grant option."""
    rows = bind.execute(
        sa.text(
            "WITH entries AS ("
            " SELECT c.relname AS object, '' AS attname, a.grantee, a.privilege_type, a.is_grantable"
            " FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) AS a"
            " WHERE c.relnamespace = 'public'::regnamespace"
            " UNION ALL"
            " SELECT c.relname, att.attname, a.grantee, a.privilege_type, a.is_grantable"
            " FROM pg_class c JOIN pg_attribute att ON att.attrelid = c.oid AND NOT att.attisdropped"
            " CROSS JOIN LATERAL aclexplode(att.attacl) AS a"
            " WHERE c.relnamespace = 'public'::regnamespace) "
            "SELECT coalesce(r.rolname, 'PUBLIC'), e.privilege_type, e.object, e.attname, e.is_grantable "
            "FROM entries e LEFT JOIN pg_roles r ON r.oid = e.grantee "
            "WHERE e.grantee = 0 OR r.rolname = ANY(CAST(:logins AS text[])) "
            "OR (e.is_grantable AND r.rolname = ANY(CAST(:groups AS text[]))) "
            "ORDER BY 1, 3, 4, 2"
        ),
        {"logins": list(LOGINS), "groups": list(GROUPS)},
    ).all()
    return [
        f"explicit {privilege}{' with grant option' if grantable else ''} to {grantee} on {name}"
        + (f"({column})" if column else "")
        for grantee, privilege, name, column, grantable in rows
    ]


def database_and_schema_problems(bind: sa.engine.Connection) -> list[str]:
    """Differences from the database and schema privileges of revision 0002. Read-only; nothing is repaired."""
    findings: list[str] = []
    for role in RUNTIME_ROLES:
        connect, usage = bind.execute(
            sa.text(
                "SELECT has_database_privilege(CAST(:role AS name), current_database(), 'CONNECT'), "
                "has_schema_privilege(CAST(:role AS name), 'public', 'USAGE')"
            ),
            {"role": role},
        ).one()
        if not connect:
            findings.append(f"{role} lacks CONNECT on this database")
        if not usage:
            findings.append(f"{role} lacks USAGE on schema public")

    # A NULL ACL means the built-in default, which for a database includes PUBLIC CONNECT and TEMPORARY.
    explicit = {
        tuple(row)
        for row in bind.execute(
            sa.text(
                "SELECT e.scope, coalesce(r.rolname, 'PUBLIC'), a.privilege_type, a.is_grantable FROM ("
                " SELECT 'this database' AS scope, coalesce(d.datacl, acldefault('d', d.datdba)) AS acl"
                " FROM pg_database d WHERE d.datname = current_database()"
                " UNION ALL"
                " SELECT 'schema public', coalesce(n.nspacl, acldefault('n', n.nspowner))"
                " FROM pg_namespace n WHERE n.nspname = 'public') AS e "
                "CROSS JOIN LATERAL aclexplode(e.acl) AS a LEFT JOIN pg_roles r ON r.oid = a.grantee "
                "WHERE a.grantee = 0 OR r.rolname = ANY(CAST(:roles AS text[]))"
            ),
            {"roles": list(RUNTIME_ROLES)},
        )
    }
    baseline = {
        (scope, group, privilege, False)
        for group in GROUPS
        for scope, privilege in (("this database", "CONNECT"), ("schema public", "USAGE"))
    }
    tolerated = baseline | {("schema public", "PUBLIC", "USAGE", False)}
    findings.extend(
        f"explicit {privilege}{' with grant option' if grantable else ''} to {grantee} on {scope}"
        for scope, grantee, privilege, grantable in sorted(explicit - tolerated)
    )
    held = {entry[:3] for entry in explicit}
    findings.extend(
        f"{grantee} has no explicit {privilege} on {scope}"
        for scope, grantee, privilege, _ in sorted(baseline)
        if (scope, grantee, privilege) not in held
    )
    return findings


def report(problems: Sequence[str]) -> str:
    shown = "; ".join(problems[:MAX_REPORTED_FINDINGS])
    more = len(problems) - MAX_REPORTED_FINDINGS
    return shown + (f"; and {more} more" if more > 0 else "")


def run_preflight(bind: sa.engine.Connection, heads: Sequence[str]) -> None:
    """Fail closed, before any grant or DDL, when the database is not what this revision was written for."""
    current = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    shadowed = [
        name
        for name in SEARCH_PATH_NAMES
        if bind.execute(
            sa.text("SELECT to_regclass(:bare) IS NOT NULL AND to_regclass(:bare) IS DISTINCT FROM to_regclass(:full)"),
            {"bare": name, "full": f"public.{name}"},
        ).scalar_one()
    ]
    if current != "public" or shadowed:
        raise refuse(f"search_path must resolve to schema public (current_schema() is {current!r}, shadowed: {shadowed})")

    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    if len(heads) != 1:
        raise refuse(f"the migration graph must have exactly one head, found {len(heads)} ({', '.join(sorted(heads))})")

    missing = [
        role
        for role in RUNTIME_ROLES
        if bind.execute(sa.text("SELECT count(*) FROM pg_roles WHERE rolname = :role"), {"role": role}).scalar_one() == 0
    ]
    if missing:
        raise refuse(f"runtime role(s) {', '.join(missing)} not found; run the role bootstrap")
    drift = role_definition_problems(bind)
    if drift:
        raise refuse("runtime roles differ from the approved definition: " + report(drift))
    # The starting point must be exactly the Phase 1 matrix: anything else is either excess or a hand-made grant
    # that the downgrade of this revision would silently take away.
    run_privilege_check(bind, PHASE1_API_GRANTS)


def allowed(grants: Sequence[tuple[str, str, str, tuple[str, ...] | None]]) -> dict[tuple[str, str, str], set[str] | None]:
    """{(group, privilege, table): columns}; ``None`` means every column."""
    result: dict[tuple[str, str, str], set[str] | None] = {}
    for group, privilege, table, columns in grants:
        key = (group, privilege, table)
        if columns is None:
            result[key] = None
        elif result.get(key, set()) is not None:
            result[key] = result.get(key, set()) | set(columns)  # type: ignore[operator]
    return result


def run_privilege_check(
    bind: sa.engine.Connection,
    grants: Sequence[tuple[str, str, str, tuple[str, ...] | None]] = PHASE1_API_GRANTS + R2_GRANTS,
) -> None:
    """Effective privileges must equal ``grants`` exactly, on top of the 0002 database/schema baseline. Read-only."""
    matrix = allowed(grants)
    group_of = {API_GROUP: API_GROUP, API_LOGIN: API_GROUP, MANAGER_GROUP: MANAGER_GROUP, MANAGER_LOGIN: MANAGER_GROUP}
    columns: dict[str, set[str]] = {}
    for table, column in bind.execute(
        sa.text(
            "SELECT c.relname, a.attname FROM pg_class c "
            "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
            "WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
        )
    ):
        columns.setdefault(table, set()).add(column)

    effective: dict[tuple[str, str, str], set[str]] = {}
    for role, privilege, table, column in bind.execute(
        sa.text(
            "SELECT r.rolname, p.privilege, c.relname, a.attname "
            "FROM unnest(CAST(:roles AS text[])) AS r(rolname) "
            "CROSS JOIN unnest(CAST(:privileges AS text[])) AS p(privilege) "
            "JOIN pg_class c ON c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
            "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
            "WHERE has_column_privilege(CAST(r.rolname AS name), c.oid, a.attnum, p.privilege)"
        ),
        {"roles": list(RUNTIME_ROLES), "privileges": list(COLUMN_PRIVILEGES)},
    ):
        effective.setdefault((role, privilege, table), set()).add(column)

    findings: list[str] = []
    for role in RUNTIME_ROLES:
        expected = {
            (role, privilege, table): columns[table] if names is None else names
            for (group, privilege, table), names in matrix.items()
            if group == group_of[role]
        }
        actual = {key: value for key, value in effective.items() if key[0] == role}
        for key in sorted(set(expected) | set(actual)):
            _, privilege, table = key
            extra = actual.get(key, set()) - expected.get(key, set())
            lacking = expected.get(key, set()) - actual.get(key, set())
            if extra:
                findings.append(f"{role} has unexpected {privilege} on {table}({', '.join(sorted(extra))})")
            if lacking:
                findings.append(f"{role} lacks {privilege} on {table}({', '.join(sorted(lacking))})")

    for kind, relkinds, function, privileges in (
        ("table", ("r", "p", "v", "m", "f"), "has_table_privilege", TABLE_PRIVILEGES),
        ("sequence", ("S",), "has_sequence_privilege", SEQUENCE_PRIVILEGES),
    ):
        rows = bind.execute(
            sa.text(
                "SELECT r.rolname, p.privilege, c.relname FROM unnest(CAST(:roles AS text[])) AS r(rolname) "
                "CROSS JOIN unnest(CAST(:privileges AS text[])) AS p(privilege) "
                "JOIN pg_class c ON c.relnamespace = 'public'::regnamespace AND c.relkind = ANY(CAST(:kinds AS \"char\"[])) "
                f"WHERE {function}(CAST(r.rolname AS name), c.oid, p.privilege) ORDER BY 1, 3, 2"  # noqa: S608
            ),
            {"roles": list(RUNTIME_ROLES), "privileges": list(privileges), "kinds": list(relkinds)},
        )
        findings.extend(f"{role} has {privilege} on {kind} {name}" for role, privilege, name in rows)

    for role in RUNTIME_ROLES:
        for scope, query in (
            ("CREATE on schema public", "SELECT has_schema_privilege(CAST(:role AS name), 'public', 'CREATE')"),
            ("CREATE on this database", "SELECT has_database_privilege(CAST(:role AS name), current_database(), 'CREATE')"),
            (
                "TEMPORARY on this database",
                "SELECT has_database_privilege(CAST(:role AS name), current_database(), 'TEMPORARY')",
            ),
        ):
            if bind.execute(sa.text(query), {"role": role}).scalar_one():
                findings.append(f"{role} has {scope}")

    findings.extend(explicit_acl_problems(bind))
    findings.extend(database_and_schema_problems(bind))
    if findings:
        raise refuse("effective privileges do not equal the approved matrix: " + report(findings))


def _grant_target(privilege: str, columns: tuple[str, ...] | None) -> str:
    return privilege if columns is None else f"{privilege} ({', '.join(columns)})"


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Phase 2B R2 needs a live connection for its preflight; offline SQL generation is refused")
    bind = op.get_bind()
    run_preflight(bind, op.get_context().script.get_heads())

    for group, privilege, table, columns in R2_GRANTS:
        op.execute(f"GRANT {_grant_target(privilege, columns)} ON public.{table} TO {group}")

    # Release once: the only legal change of an allocation. Comparing the whole row minus the two release columns
    # also refuses a change to any column a later revision adds.
    op.execute("""
        CREATE FUNCTION public.fn_allocations_guard_update()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY INVOKER
        SET search_path = pg_catalog
        AS $r2$
        BEGIN
            IF OLD.state = 'ACTIVE' AND NEW.state = 'RELEASED' AND NEW.released_at IS NOT NULL
               AND (to_jsonb(NEW) - ARRAY['state', 'released_at'])
                   = (to_jsonb(OLD) - ARRAY['state', 'released_at']) THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION USING
                ERRCODE = '23514',
                CONSTRAINT = 'ck_allocations_release_once',
                SCHEMA = 'public',
                TABLE = 'allocations',
                MESSAGE = 'An allocation can only be released, once.';
        END;
        $r2$
    """)
    op.execute("""
        CREATE FUNCTION public.fn_result_inbox_guard_update()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY INVOKER
        SET search_path = pg_catalog
        AS $r2$
        BEGIN
            IF OLD.state = 'PENDING' AND NEW.state IN ('ACCEPTED', 'REJECTED') AND NEW.processed_at IS NOT NULL
               AND (NEW.state = 'REJECTED') = (NEW.rejection_code IS NOT NULL)
               AND (to_jsonb(NEW) - ARRAY['state', 'rejection_code', 'processed_at'])
                   = (to_jsonb(OLD) - ARRAY['state', 'rejection_code', 'processed_at']) THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION USING
                ERRCODE = '23514',
                CONSTRAINT = 'ck_result_inbox_transition',
                SCHEMA = 'public',
                TABLE = 'result_inbox',
                MESSAGE = 'A pending result can only be accepted or rejected, once.';
        END;
        $r2$
    """)
    for function, trigger, table in (
        ("fn_allocations_guard_update", "trg_allocations_guard_update", "allocations"),
        ("fn_result_inbox_guard_update", "trg_result_inbox_guard_update", "result_inbox"),
    ):
        op.execute(f"REVOKE ALL ON FUNCTION public.{function}() FROM PUBLIC")
        op.execute(
            f"CREATE TRIGGER {trigger} BEFORE UPDATE ON public.{table} "
            f"FOR EACH ROW EXECUTE FUNCTION public.{function}()"
        )

    # Last statement before the revision can commit.
    run_privilege_check(bind)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Phase 2B R2 needs a live connection for its downgrade; offline SQL is refused")
    op.execute("DROP TRIGGER trg_result_inbox_guard_update ON public.result_inbox")
    op.execute("DROP FUNCTION public.fn_result_inbox_guard_update()")
    op.execute("DROP TRIGGER trg_allocations_guard_update ON public.allocations")
    op.execute("DROP FUNCTION public.fn_allocations_guard_update()")
    for group, privilege, table, columns in reversed(R2_GRANTS):
        op.execute(f"REVOKE {_grant_target(privilege, columns)} ON public.{table} FROM {group}")
