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

Preconditions, all fail closed: exact parent revision, one approved head, approved role definitions, the runtime
matrix exactly, and provisioning roles that hold nothing, except that the group may already hold ``CONNECT`` on this
database. After the grants the provisioning privileges are read back and must equal the matrix. Nothing is repaired.
The read-back covers effective privileges on the relations of schema public, and any grant, default privilege or
ownership recorded for either role elsewhere in this database. It does not judge what ``PUBLIC`` may do outside those
relations, such as the default ``EXECUTE`` on a function.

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
APPROVED_HEADS = (revision, "0013_worker_security_hold")
GROUP = RoleNames().provision_group
LOGIN = RoleNames().provision_login
TABLE = "worker_public_keys"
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


def existing_roles(bind: sa.engine.Connection) -> list[str]:
    return list(
        bind.execute(
            sa.text("SELECT rolname FROM pg_roles WHERE rolname = ANY(CAST(:names AS text[])) ORDER BY rolname"),
            {"names": [GROUP, LOGIN]},
        ).scalars()
    )


def provisioning_problems(
    bind: sa.engine.Connection, grants: Sequence[tuple[str, str, str, tuple[str, ...]]]
) -> list[str]:
    """Differences between what the provisioning roles can do and ``grants``. Read-only.

    On the relations of schema public effective privileges count, however they were obtained. Elsewhere in this
    database any recorded grant, default privilege or ownership of either role counts; what ``PUBLIC`` may do there
    does not. ``CONNECT`` on this database and ``USAGE`` on schema public are not judged for the group. The login may
    hold nothing directly.
    """
    roles = existing_roles(bind)
    expected = {(privilege, table, column) for _, privilege, table, columns in grants for column in columns}
    found: list[str] = []
    held: dict[str, set[tuple[str, str, str]]] = {role: set() for role in roles}
    for role, privilege, table, column in bind.execute(
        sa.text(
            "SELECT r.rolname, p.privilege, c.relname, a.attname FROM unnest(CAST(:roles AS text[])) AS r(rolname) "
            "CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) AS p(privilege) "
            "JOIN pg_class c ON c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
            "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
            "WHERE has_column_privilege(CAST(r.rolname AS name), c.oid, a.attnum, p.privilege)"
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
                "SELECT r.rolname, p.privilege, c.relname FROM unnest(CAST(:roles AS text[])) AS r(rolname) "
                "CROSS JOIN unnest(ARRAY['DELETE','TRUNCATE','REFERENCES','TRIGGER']) AS p(privilege) "
                "JOIN pg_class c ON c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
                "WHERE has_table_privilege(CAST(r.rolname AS name), c.oid, p.privilege) "
                "UNION ALL SELECT r.rolname, 'a sequence privilege', c.relname "
                "FROM unnest(CAST(:roles AS text[])) AS r(rolname) "
                "JOIN pg_class c ON c.relnamespace = 'public'::regnamespace "
                # CASE: the planner may otherwise ask for a sequence privilege on a relation that is none.
                "WHERE CASE WHEN c.relkind = 'S' "
                "THEN has_sequence_privilege(CAST(r.rolname AS name), c.oid, 'USAGE, SELECT, UPDATE') ELSE false END "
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
                    "SELECT has_schema_privilege(CAST(:role AS name), 'public', 'CREATE'), "
                    "has_database_privilege(CAST(:role AS name), current_database(), 'CREATE'), "
                    "has_database_privilege(CAST(:role AS name), current_database(), 'TEMPORARY'), "
                    "has_parameter_privilege(CAST(:role AS name), 'session_replication_role', 'SET')"
                ),
                {"role": role},
            ).one(),
        ):
            if held_here:
                found.append(f"{role} has {label}")

    # Functions, other schemas and their relations, types, default privileges, ownership: pg_shdepend records every
    # grant to a role. Database entries are shared (dbid 0); public relations and schema public are judged around this.
    found += [
        f"{role} holds a grant or ownership on {name}"
        for role, name in bind.execute(
            sa.text(
                "SELECT r.rolname, pg_describe_object(d.classid, d.objid, d.objsubid) "
                "FROM pg_shdepend d JOIN pg_roles r ON r.oid = d.refobjid "
                "WHERE d.refclassid = 'pg_authid'::regclass AND r.rolname = ANY(CAST(:roles AS text[])) "
                "AND d.dbid = (SELECT oid FROM pg_database WHERE datname = current_database()) "
                "AND NOT (d.classid = 'pg_namespace'::regclass AND d.objid = 'public'::regnamespace) "
                "AND NOT (d.classid = 'pg_class'::regclass AND EXISTS (SELECT 1 FROM pg_class c "
                "WHERE c.oid = d.objid AND c.relnamespace = 'public'::regnamespace)) "
                "ORDER BY 1, 2"
            ),
            {"roles": roles},
        )
    ]

    found += [
        f"explicit {privilege}{' with grant option' if grantable else ''} to {role} on {name}"
        for role, privilege, name, grantable in bind.execute(
            sa.text(
                "WITH entries AS ("
                " SELECT c.relname AS object, a.grantee, a.privilege_type, a.is_grantable"
                " FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) AS a"
                " WHERE c.relnamespace = 'public'::regnamespace"
                " UNION ALL"
                " SELECT c.relname || '(' || att.attname || ')', a.grantee, a.privilege_type, a.is_grantable"
                " FROM pg_class c JOIN pg_attribute att ON att.attrelid = c.oid AND NOT att.attisdropped"
                " CROSS JOIN LATERAL aclexplode(att.attacl) AS a WHERE c.relnamespace = 'public'::regnamespace"
                " UNION ALL"
                " SELECT 'this database', a.grantee, a.privilege_type, a.is_grantable"
                " FROM pg_database d CROSS JOIN LATERAL aclexplode(d.datacl) AS a WHERE d.datname = current_database()"
                " UNION ALL"
                " SELECT 'schema public', a.grantee, a.privilege_type, a.is_grantable"
                " FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) AS a WHERE n.nspname = 'public') "
                "SELECT r.rolname, e.privilege_type, e.object, e.is_grantable "
                "FROM entries e JOIN pg_roles r ON r.oid = e.grantee "
                "WHERE r.rolname = :login OR (r.rolname = :group AND e.is_grantable) ORDER BY 1, 3, 2"
            ),
            {"group": GROUP, "login": LOGIN},
        )
    ]
    return found


def check_provisioning(
    bind: sa.engine.Connection, matrix: ModuleType, grants: Sequence[tuple[str, str, str, tuple[str, ...]]]
) -> None:
    found = provisioning_problems(bind, grants)
    if found:
        raise refuse("provisioning privileges do not equal the approved matrix: " + matrix.report(found))


def run_preflight(
    bind: sa.engine.Connection, heads: Sequence[str], matrix: ModuleType, reader: ModuleType, delta: ModuleType
) -> None:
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
    check_provisioning(bind, matrix, PROVISION_GRANTS)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade; offline SQL is refused")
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
