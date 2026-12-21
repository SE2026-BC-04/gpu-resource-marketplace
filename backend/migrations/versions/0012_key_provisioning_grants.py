"""Worker key provisioning: column grants for the provisioning group and the key update guard.

Authorization: TV1 ``DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01`` (PR #167 comment 7429273789, KL-D02 and KL-D03) and the TV2
queue of issue #159 comment 7429432197. Contract: ``TV3_KEY_LIFECYCLE_PROVISIONING_CONTRACT.md`` KL-02, KL-04, KL-06
and KL-35.

``gpm_provision_rw`` (``NOLOGIN``, created by the role bootstrap) receives exactly what the writer of section 4 reads
and writes: no ``DELETE``, ``TRUNCATE``, DDL or update of a key fact. The login that would act through it is not
created here: real credentials need a separate deployment authorization. No runtime privilege changes and nothing is
granted to ``PUBLIC``.

``trg_worker_public_keys_guard_update`` allows one change of a key row, from active to retired, and stores database
time. It applies to every caller, the owner included.

Preconditions, all fail closed: ``search_path`` resolving to schema ``public`` (``alembic_version``, ``workers``,
``jobs`` and ``worker_public_keys`` must not be shadowed, for example by a temporary table), exact parent revision, one
approved head, approved role definitions, the runtime matrix exactly, and provisioning roles that hold nothing, except
that the group may already hold ``CONNECT`` on this database. Upgrade and downgrade bound every lock wait (the session's
``lock_timeout``, or ``10s`` when it has none); a timeout rolls the whole transaction back.

After the grants the provisioning privileges are read back and must equal the matrix exactly, as effective privileges
and as ACL entries. The group holds column grants only (never a table-wide one), no grant option, ``CONNECT`` on this
database and ``USAGE`` on schema public as its own entries and not through ``PUBLIC``, and owns nothing. The login holds
no entry at all and reaches the group's privileges by membership alone. Beyond that, neither role can call a function
outside the system schemas (``PUBLIC`` holds ``EXECUTE`` by default, so the effective privilege is read), create in a
tablespace, or hold a parameter grant; any grant, default privilege or ownership recorded for either role elsewhere in
this database counts. Nothing is repaired. The rollout readiness probe runs the same check as the Manager.

Downgrade drops the guard and revokes what this revision granted. That includes ``CONNECT``, also one the group held
before the upgrade: no earlier state is recorded, and a downgrade never leaves more access. Roles and rows are kept.

Revision ID: 0012_key_provisioning_grants
Revises: 0011_worker_key_raw_unique
Create Date: 2026-12-05
"""

from collections.abc import Sequence
from types import ModuleType
from typing import Union

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common.db_roles import RoleNames, role_definition_problems

revision: str = "0012_key_provisioning_grants"
down_revision: Union[str, None] = "0011_worker_key_raw_unique"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PARENT = "0011_worker_key_raw_unique"
MATRIX = "0007_phase2b_r2_grants"
READER = "0008_manager_revision_read"  # its ``check_privileges`` compares an arbitrary grant list, column by column
RUNTIME_DELTA = "0010_settlement_fence"
# A later revision adds its exact id here; no descendant is accepted automatically.
APPROVED_HEADS = (revision, "0013_worker_security_hold", "0014_gate_b_recovery", "0015_job_purge", "0016_dispute_schema", "0017_admin_aggregate_grants", "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
GROUP = RoleNames().provision_group
LOGIN = RoleNames().provision_login
TABLE = "worker_public_keys"
DEFAULT_LOCK_TIMEOUT = "10s"  # the value of revisions 0006, 0009, 0010 and 0011
READ_NAMES = ("alembic_version", "workers", "jobs", TABLE)
FUNCTION = "fn_worker_public_keys_guard_update"
TRIGGER = "trg_worker_public_keys_guard_update"

# (group, privilege, table, columns); the writer's statements need nothing else.
PROVISION_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (GROUP, "SELECT", "workers", ("id",)),
    (GROUP, "SELECT", "jobs", ("worker_id", "status")),
    (GROUP, "SELECT", TABLE, ("key_id", "worker_id", "public_key_raw", "retired_at")),
    (GROUP, "INSERT", TABLE, ("key_id", "worker_id", "public_key_raw")),
    (GROUP, "UPDATE", TABLE, ("retired_at",)),
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"Key provisioning grants refused: {message}. The revision is rolled back as a whole; nothing was changed")


def require_public_resolution(bind: sa.engine.Connection) -> None:
    """The preflight and Alembic read these relations by unqualified name, as revisions 0010 and 0011 do."""
    resolves = bind.execute(
        sa.text(
            "SELECT current_schema() = 'public' AND bool_and(to_regclass(n) IS NOT DISTINCT FROM "
            "to_regclass('public.' || n)) FROM unnest(CAST(:names AS text[])) AS n"
        ),
        {"names": list(READ_NAMES)},
    ).scalar_one()
    if not resolves:
        raise refuse("search_path must resolve to schema public")


def bound_lock_waits(bind: sa.engine.Connection) -> None:
    if bind.execute(sa.text("SELECT current_setting('lock_timeout')")).scalar_one() == "0":
        bind.execute(sa.text(f"SET LOCAL lock_timeout = '{DEFAULT_LOCK_TIMEOUT}'"))


def existing_roles(bind: sa.engine.Connection) -> list[str]:
    return list(
        bind.execute(
            sa.text(
                "SELECT rolname FROM pg_catalog.pg_roles WHERE rolname = ANY(CAST(:names AS pg_catalog.text[])) "
                "ORDER BY rolname"
            ),
            {"names": [GROUP, LOGIN]},
        ).scalars()
    )


# Functions in these schemas are callable by PUBLIC by design; every other function a role can run is judged.
SYSTEM_SCHEMAS = ("pg_catalog", "information_schema")

_ROLES = "pg_catalog.unnest(CAST(:roles AS pg_catalog.text[])) AS r(rolname)"
_RELATIONS = "c.relnamespace = 'public'::pg_catalog.regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"

# Every explicit ACL entry that names one of the roles: (role, level, object, privilege, grantable).
_ACL_ENTRIES = (
    "WITH entries AS ("
    " SELECT 'relation' AS level, c.relname AS object, a.grantee, a.privilege_type, a.is_grantable"
    " FROM pg_catalog.pg_class c CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) AS a"
    " WHERE c.relnamespace = 'public'::pg_catalog.regnamespace"
    " UNION ALL"
    " SELECT 'column', c.relname || '(' || att.attname || ')', a.grantee, a.privilege_type, a.is_grantable"
    " FROM pg_catalog.pg_class c"
    " JOIN pg_catalog.pg_attribute att ON att.attrelid = c.oid AND NOT att.attisdropped"
    " CROSS JOIN LATERAL pg_catalog.aclexplode(att.attacl) AS a WHERE c.relnamespace = 'public'::pg_catalog.regnamespace"
    " UNION ALL"
    " SELECT 'database', 'this database', a.grantee, a.privilege_type, a.is_grantable"
    " FROM pg_catalog.pg_database d CROSS JOIN LATERAL pg_catalog.aclexplode(d.datacl) AS a"
    " WHERE d.datname = pg_catalog.current_database()"
    " UNION ALL"
    " SELECT 'schema', 'schema public', a.grantee, a.privilege_type, a.is_grantable"
    " FROM pg_catalog.pg_namespace n CROSS JOIN LATERAL pg_catalog.aclexplode(n.nspacl) AS a WHERE n.nspname = 'public'"
    " UNION ALL"
    " SELECT 'parameter', 'parameter ' || p.parname, a.grantee, a.privilege_type, a.is_grantable"
    " FROM pg_catalog.pg_parameter_acl p CROSS JOIN LATERAL pg_catalog.aclexplode(p.paracl) AS a) "
    "SELECT r.rolname, e.level, e.object, e.privilege_type, e.is_grantable "
    "FROM entries e JOIN pg_catalog.pg_roles r ON r.oid = e.grantee "
    "WHERE r.rolname = ANY(CAST(:roles AS pg_catalog.text[])) ORDER BY 1, 2, 3, 4"
)


def effective_findings(bind: sa.engine.Connection, roles: list[str], expected: set[tuple[str, str, str]]) -> list[str]:
    """What the roles can do, however they obtained it, against ``expected`` on the relations of schema public."""
    found: list[str] = []
    held: dict[str, set[tuple[str, str, str]]] = {role: set() for role in roles}
    for role, privilege, table, column in bind.execute(
        sa.text(
            f"SELECT r.rolname, p.privilege, c.relname, a.attname FROM {_ROLES} "
            "CROSS JOIN pg_catalog.unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) AS p(privilege) "
            f"JOIN pg_catalog.pg_class c ON {_RELATIONS} "
            "JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
            "WHERE pg_catalog.has_column_privilege(CAST(r.rolname AS name), c.oid, a.attnum, p.privilege)"
        ),
        {"roles": roles},
    ):
        held[role].add((privilege, table, column))
    for role in roles:
        found += [f"{role} has unexpected {p} on {t}({c})" for p, t, c in sorted(held[role] - expected)]
        found += [f"{role} lacks {p} on {t}({c})" for p, t, c in sorted(expected - held[role])]

    found += [
        f"{role} has {privilege} on {name}"
        for role, privilege, name in bind.execute(
            sa.text(
                f"SELECT r.rolname, p.privilege, c.relname FROM {_ROLES} "
                "CROSS JOIN pg_catalog.unnest(ARRAY['DELETE','TRUNCATE','REFERENCES','TRIGGER']) AS p(privilege) "
                f"JOIN pg_catalog.pg_class c ON {_RELATIONS} "
                "WHERE pg_catalog.has_table_privilege(CAST(r.rolname AS name), c.oid, p.privilege) "
                f"UNION ALL SELECT r.rolname, 'a sequence privilege', c.relname FROM {_ROLES} "
                "JOIN pg_catalog.pg_class c ON c.relnamespace = 'public'::pg_catalog.regnamespace "
                # CASE: the planner may otherwise ask for a sequence privilege on a relation that is none.
                "WHERE CASE WHEN c.relkind = 'S' THEN pg_catalog.has_sequence_privilege("
                "CAST(r.rolname AS name), c.oid, 'USAGE, SELECT, UPDATE') ELSE false END "
                "ORDER BY 1, 3, 2"
            ),
            {"roles": roles},
        )
    ]

    for role in roles:
        for label, held_here in zip(
            ("CREATE on schema public", "CREATE on this database", "TEMPORARY on this database",
             "SET on session_replication_role"),
            bind.execute(
                sa.text(
                    "SELECT pg_catalog.has_schema_privilege(CAST(:role AS name), 'public', 'CREATE'), "
                    "pg_catalog.has_database_privilege(CAST(:role AS name), pg_catalog.current_database(), 'CREATE'), "
                    "pg_catalog.has_database_privilege(CAST(:role AS name), pg_catalog.current_database(), 'TEMPORARY'), "
                    "pg_catalog.has_parameter_privilege(CAST(:role AS name), 'session_replication_role', 'SET')"
                ),
                {"role": role},
            ).one(),
        ):
            if held_here:
                found.append(f"{role} has {label}")

    # Callable functions: PUBLIC holds EXECUTE by default, so only the effective privilege tells.
    found += [
        f"{role} can execute function {name}"
        for role, name in bind.execute(
            sa.text(
                f"SELECT r.rolname, n.nspname || '.' || p.proname FROM {_ROLES} "
                "CROSS JOIN pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname <> ALL(CAST(:system AS pg_catalog.text[])) AND n.nspname NOT LIKE 'pg\\_toast%' "
                "AND n.nspname NOT LIKE 'pg\\_temp\\_%' "
                "AND pg_catalog.has_function_privilege(CAST(r.rolname AS name), p.oid, 'EXECUTE') ORDER BY 1, 2"
            ),
            {"roles": roles, "system": list(SYSTEM_SCHEMAS)},
        )
    ]
    found += [
        f"{role} can create in tablespace {name}"
        for role, name in bind.execute(
            sa.text(
                f"SELECT r.rolname, t.spcname FROM {_ROLES} CROSS JOIN pg_catalog.pg_tablespace t "
                "WHERE pg_catalog.has_tablespace_privilege(CAST(r.rolname AS name), t.oid, 'CREATE') ORDER BY 1, 2"
            ),
            {"roles": roles},
        )
    ]
    return found


def ownership_findings(bind: sa.engine.Connection, roles: list[str]) -> list[str]:
    """Ownership is an unlimited privilege on the object. ``pg_shdepend`` sees it elsewhere in this database."""
    return [
        f"{role} owns {name}"
        for role, name in bind.execute(
            sa.text(
                "SELECT r.rolname, c.relname FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_roles r ON r.oid = c.relowner "
                "WHERE c.relnamespace = 'public'::pg_catalog.regnamespace "
                "AND r.rolname = ANY(CAST(:roles AS pg_catalog.text[])) "
                "UNION ALL SELECT r.rolname, 'schema public' FROM pg_catalog.pg_namespace n "
                "JOIN pg_catalog.pg_roles r ON r.oid = n.nspowner WHERE n.nspname = 'public' "
                "AND r.rolname = ANY(CAST(:roles AS pg_catalog.text[])) "
                "UNION ALL SELECT r.rolname, 'this database' FROM pg_catalog.pg_database d "
                "JOIN pg_catalog.pg_roles r ON r.oid = d.datdba WHERE d.datname = pg_catalog.current_database() "
                "AND r.rolname = ANY(CAST(:roles AS pg_catalog.text[])) ORDER BY 1, 2"
            ),
            {"roles": roles},
        )
    ]


def explicit_findings(
    bind: sa.engine.Connection, expected: set[tuple[str, str, str]], *, granted: bool
) -> list[str]:
    """Which ACL entries exist, not only what they add up to.

    The group's privileges must be its own entries: a column grant, never a table-wide one, without grant option, and
    not borrowed from ``PUBLIC``. The login holds no entry at all. Before the upgrade the group may hold ``CONNECT``
    and nothing else; after it, ``CONNECT`` on this database and ``USAGE`` on schema public are required explicitly.
    """
    found: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    for role, level, name, privilege, grantable in bind.execute(sa.text(_ACL_ENTRIES), {"roles": [GROUP, LOGIN]}):
        label = f"explicit {privilege}{' with grant option' if grantable else ''} to {role} on {name}"
        if role == LOGIN:
            found.append(label)
        elif grantable:
            found.append(label)
        elif level == "relation":
            found.append(f"{label} (table-wide, the matrix names columns only)")
        elif level == "database" and privilege == "CONNECT":
            seen.add(("CONNECT", "this database", ""))
        elif level == "schema" and privilege == "USAGE" and granted:
            seen.add(("USAGE", "schema public", ""))
        elif level == "column" and granted and (privilege, *name.rstrip(")").split("(")) in expected:
            seen.add((privilege, *name.rstrip(")").split("(")))
        else:
            found.append(label)
    if granted:
        required = {("CONNECT", "this database", ""), ("USAGE", "schema public", "")} | expected
        for privilege, table, column in sorted(required - seen):
            target = table if not column else f"{table}({column})"
            found.append(f"{GROUP} lacks explicit {privilege} on {target}")
    return found


def provisioning_problems(
    bind: sa.engine.Connection, grants: Sequence[tuple[str, str, str, tuple[str, ...]]], *, granted: bool = False
) -> list[str]:
    """Differences between what the provisioning roles can do and ``grants``. Read-only, catalog only.

    ``granted`` is the state after this revision: the group's own ``CONNECT`` and ``USAGE`` and each column grant must
    exist as explicit, non-grantable entries. Without it the group may hold ``CONNECT`` and nothing else.

    Effective privileges count, however they were obtained: on the relations of schema public, schema, database and
    parameter privileges, the functions the role can call outside the system schemas, and tablespaces. Explicit
    entries, ownership and, elsewhere in this database, any recorded grant, default privilege or ownership count too.
    The login may hold nothing directly. A login that does not exist is not judged: provisioning is then disabled.
    """
    roles = existing_roles(bind)
    expected = {(privilege, table, column) for _, privilege, table, columns in grants for column in columns}
    found = effective_findings(bind, roles, expected)
    found += ownership_findings(bind, roles)

    # Functions, other schemas and their relations, types, default privileges, ownership: pg_shdepend records every
    # grant to a role. Public relations and schema public are judged above and through the ACL entries.
    found += [
        f"{role} holds a grant or ownership on {name}"
        for role, name in bind.execute(
            sa.text(
                "SELECT r.rolname, pg_catalog.pg_describe_object(d.classid, d.objid, d.objsubid) "
                "FROM pg_catalog.pg_shdepend d JOIN pg_catalog.pg_roles r ON r.oid = d.refobjid "
                "WHERE d.refclassid = 'pg_catalog.pg_authid'::pg_catalog.regclass "
                "AND r.rolname = ANY(CAST(:roles AS pg_catalog.text[])) "
                "AND d.dbid = (SELECT oid FROM pg_catalog.pg_database WHERE datname = pg_catalog.current_database()) "
                "AND NOT (d.classid = 'pg_catalog.pg_namespace'::pg_catalog.regclass "
                "AND d.objid = 'public'::pg_catalog.regnamespace) "
                "AND NOT (d.classid = 'pg_catalog.pg_class'::pg_catalog.regclass AND EXISTS ("
                "SELECT 1 FROM pg_catalog.pg_class c WHERE c.oid = d.objid "
                "AND c.relnamespace = 'public'::pg_catalog.regnamespace)) "
                "ORDER BY 1, 2"
            ),
            {"roles": roles},
        )
    ]
    if roles:
        found += explicit_findings(bind, expected, granted=granted)
    return found


def check_provisioning(
    bind: sa.engine.Connection,
    matrix: ModuleType,
    grants: Sequence[tuple[str, str, str, tuple[str, ...]]],
    *,
    granted: bool = False,
) -> None:
    found = provisioning_problems(bind, grants, granted=granted)
    if found:
        raise refuse("provisioning privileges do not equal the approved matrix: " + matrix.report(found))


def run_preflight(
    bind: sa.engine.Connection, heads: Sequence[str], matrix: ModuleType, reader: ModuleType, delta: ModuleType
) -> None:
    require_public_resolution(bind)
    bound_lock_waits(bind)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    if GROUP not in existing_roles(bind):
        raise refuse(f"role {GROUP} not found; run the role bootstrap")
    drift = role_definition_problems(bind)
    if drift:
        raise refuse("roles differ from the approved definition: " + matrix.report(drift))
    reader.check_privileges(bind, matrix, matrix.PHASE1_API_GRANTS + matrix.R2_GRANTS + delta.METADATA_GRANTS)
    # Nothing to start from: a hand-made grant would be taken away by the downgrade of this revision.
    check_provisioning(bind, matrix, ())


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    matrix = script.get_revision(MATRIX).module
    reader = script.get_revision(READER).module
    delta = script.get_revision(RUNTIME_DELTA).module
    run_preflight(bind, script.get_heads(), matrix, reader, delta)

    op.execute(
        "DO $$ BEGIN "
        f"EXECUTE format('GRANT CONNECT ON DATABASE %I TO {GROUP}', current_database()); "
        "END $$"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public TO {GROUP}")
    for group, privilege, table, columns in PROVISION_GRANTS:
        op.execute(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {group}")

    # Comparing the whole row minus the retirement column also covers a column a later revision adds.
    op.execute("""
        CREATE FUNCTION public.fn_worker_public_keys_guard_update()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY INVOKER
        SET search_path = pg_catalog
        AS $kp$
        BEGIN
            IF OLD.retired_at IS NULL AND NEW.retired_at IS NOT NULL
               AND (to_jsonb(NEW) - ARRAY['retired_at']) = (to_jsonb(OLD) - ARRAY['retired_at']) THEN
                NEW.retired_at := clock_timestamp();
                RETURN NEW;
            END IF;
            RAISE EXCEPTION USING
                ERRCODE = '23514',
                CONSTRAINT = 'ck_worker_public_keys_retire_once',
                SCHEMA = 'public',
                TABLE = 'worker_public_keys',
                MESSAGE = 'A worker key can only be retired, once.';
        END;
        $kp$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION public.{FUNCTION}() FROM PUBLIC")
    op.execute(
        f"CREATE TRIGGER {TRIGGER} BEFORE UPDATE ON public.{TABLE} FOR EACH ROW EXECUTE FUNCTION public.{FUNCTION}()"
    )

    # Last statement before the revision can commit.
    check_provisioning(bind, matrix, PROVISION_GRANTS, granted=True)


def run_downgrade_guard(bind: sa.engine.Connection) -> None:
    require_public_resolution(bind)
    bound_lock_waits(bind)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade; offline SQL is refused")
    run_downgrade_guard(op.get_bind())
    op.execute(f"DROP TRIGGER {TRIGGER} ON public.{TABLE}")
    op.execute(f"DROP FUNCTION public.{FUNCTION}()")
    for group, privilege, table, columns in reversed(PROVISION_GRANTS):
        op.execute(f"REVOKE {privilege} ({', '.join(columns)}) ON public.{table} FROM {group}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {GROUP}")
    op.execute(
        "DO $$ BEGIN "
        f"EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM {GROUP}', current_database()); "
        "END $$"
    )
