"""Create-only PostgreSQL role bootstrap (schema matrix 6.2, approved as D1).

Run it as the database owner before ``alembic upgrade head``. Roles are cluster-wide objects, so the
default mode only creates what is missing and verifies what already exists: it never alters a
password, an attribute or a membership. Changing a password is a separate, explicit request
(``--rotate-password``) and is never done by migrations or tests.

The Worker key provisioning identity is a ``NOLOGIN`` group that holds the grants and one reserved login name. The
bootstrap creates only the group: a login for it is a real operator credential, created under a separate deployment
authorization. A login that exists is verified like any other. The retention purge, chain Indexer and protected
evidence reader identities follow the same rule: the ``NOLOGIN`` group is created here, its reserved login never.
"""

import argparse
import os
import re
import sys
from dataclasses import dataclass

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

OWNER_URL_VAR = "GPU_MARKETPLACE_MIGRATION_DATABASE_URL"
API_PASSWORD_VAR = "GPU_MARKETPLACE_API_DB_PASSWORD"
MANAGER_PASSWORD_VAR = "GPU_MARKETPLACE_MANAGER_DB_PASSWORD"

ROLE_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
LOCKED_DOWN = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
# (rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls) must all be false.
RESTRICTED_FLAGS = ("rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls")
FLAG_LABELS = {
    "rolsuper": "SUPERUSER",
    "rolcreatedb": "CREATEDB",
    "rolcreaterole": "CREATEROLE",
    "rolreplication": "REPLICATION",
    "rolbypassrls": "BYPASSRLS",
}


class RoleDriftError(Exception):
    """An existing role differs from the approved definition; an operator must fix it by hand."""


@dataclass(frozen=True)
class RoleNames:
    api_group: str = "gpm_api_rw"
    manager_group: str = "gpm_manager_rw"
    api_login: str = "gpm_api_app"
    manager_login: str = "gpm_manager_app"
    provision_group: str = "gpm_provision_rw"
    provision_login: str = "gpm_provision_app"
    recovery_owner: str = "gpm_recovery_owner"
    recovery_approver: str = "gpm_recovery_approver"
    recovery_executor: str = "gpm_recovery_executor"
    purge_group: str = "gpm_purge_rw"
    purge_login: str = "gpm_purge_app"
    indexer_group: str = "gpm_indexer_rw"
    indexer_login: str = "gpm_indexer_app"
    relay_group: str = "gpm_relay_rw"
    relay_login: str = "gpm_relay_app"
    admission_owner: str = "gpm_admission_owner"
    evidence_reader: str = "gpm_evidence_reader"
    evidence_login: str = "gpm_evidence_app"

    def __post_init__(self) -> None:
        for name in (
            self.api_group, self.manager_group, self.api_login, self.manager_login,
            self.provision_group, self.provision_login,
            self.recovery_owner, self.recovery_approver, self.recovery_executor,
            self.purge_group, self.purge_login,
            self.indexer_group, self.indexer_login,
            self.relay_group, self.relay_login,
            self.admission_owner,
            self.evidence_reader, self.evidence_login,
        ):
            if not ROLE_NAME_PATTERN.fullmatch(name):
                raise ValueError("role name must match ^[a-z][a-z0-9_]{0,62}$")


def _role_row(connection: Connection, name: str):
    return connection.execute(
        text(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolcanlogin, rolinherit "
            "FROM pg_roles WHERE rolname = :name"
        ),
        {"name": name},
    ).mappings().one_or_none()


def _memberships(connection: Connection, login: str):
    """Every membership row of the role, with the PostgreSQL 16 per-grant options.

    PostgreSQL 16 can hold several rows for the same pair (one per grantor), so each row is returned.
    """
    return connection.execute(
        text(
            "SELECT g.rolname AS grp, m.admin_option, m.inherit_option, m.set_option "
            "FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid "
            "JOIN pg_roles r ON r.oid = m.member WHERE r.rolname = :login"
        ),
        {"login": login},
    ).mappings().all()


def _effective_members(connection: Connection, group: str) -> set[str]:
    """Every role that holds the group directly or through any chain of memberships."""
    rows = connection.execute(
        text(
            "WITH RECURSIVE members(oid) AS ("
            "  SELECT m.member FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid WHERE g.rolname = :group"
            "  UNION"
            "  SELECT m.member FROM pg_auth_members m JOIN members ON m.roleid = members.oid"
            ") SELECT r.rolname FROM members JOIN pg_roles r ON r.oid = members.oid"
        ),
        {"group": group},
    )
    return set(rows.scalars())


def _drift(
    connection: Connection,
    name: str,
    *,
    login: bool,
    expected_groups: set[str],
    allowed_members: set[str] | None = None,
) -> list[str]:
    row = _role_row(connection, name)
    if row is None:
        return []
    problems = [f"{name}: {FLAG_LABELS[flag]} is set" for flag in RESTRICTED_FLAGS if row[flag]]
    if row["rolcanlogin"] != login:
        problems.append(f"{name}: expected {'LOGIN' if login else 'NOLOGIN'}")
    if not row["rolinherit"]:
        problems.append(f"{name}: expected INHERIT")
    memberships = _memberships(connection, name)
    actual_groups = {membership["grp"] for membership in memberships}
    if actual_groups != expected_groups:
        problems.append(f"{name}: unexpected membership {sorted(actual_groups)}, expected {sorted(expected_groups)}")
    # The bootstrap grants with the defaults ADMIN FALSE, INHERIT TRUE, SET TRUE. ADMIN would let the login role
    # hand its group to other roles; INHERIT/SET are per grant in PostgreSQL 16, independent of rolinherit.
    for membership in memberships:
        group = membership["grp"]
        if membership["admin_option"]:
            problems.append(f"{name}: membership in {group} has ADMIN OPTION")
        if not membership["inherit_option"]:
            problems.append(f"{name}: membership in {group} has INHERIT FALSE")
        if not membership["set_option"]:
            problems.append(f"{name}: membership in {group} has SET FALSE")
    if allowed_members is not None:
        extra = _effective_members(connection, name) - allowed_members
        if extra:
            problems.append(f"{name}: unexpected member(s) {sorted(extra)} would inherit its privileges")
    return problems


def _definitions(names: RoleNames) -> tuple[tuple[str, bool, set[str], set[str] | None], ...]:
    """(role, LOGIN, exact direct memberships, roles allowed to hold it directly or indirectly; ``None``: not judged).

    The recovery owner and the admission owner (the owner of the two B-ADMIT definer functions) are ``NOLOGIN`` and have
    no member at all and no membership. The approver and executor groups are ``NOLOGIN``;
    their personal logins are an operator's choice and are not named here (mutual exclusion is checked by the
    recovery functions, which see the actual caller).
    """
    return (
        (names.api_group, False, set(), {names.api_login}),
        (names.manager_group, False, set(), {names.manager_login}),
        (names.api_login, True, {names.api_group}, set()),
        (names.manager_login, True, {names.manager_group}, set()),
        (names.provision_group, False, set(), {names.provision_login}),
        (names.provision_login, True, {names.provision_group}, set()),
        (names.recovery_owner, False, set(), set()),
        (names.recovery_approver, False, set(), None),
        (names.recovery_executor, False, set(), None),
        (names.purge_group, False, set(), {names.purge_login}),
        (names.purge_login, True, {names.purge_group}, set()),
        (names.indexer_group, False, set(), {names.indexer_login}),
        (names.indexer_login, True, {names.indexer_group}, set()),
        (names.relay_group, False, set(), {names.relay_login}),
        (names.relay_login, True, {names.relay_group}, set()),
        (names.admission_owner, False, set(), set()),
        # The protected evidence reader (0031): the one reserved login is the only permitted member, and the group may be
        # empty. Migration 0031 is stricter: its upgrade and its downgrade refuse any member.
        (names.evidence_reader, False, set(), {names.evidence_login}),
        (names.evidence_login, True, {names.evidence_reader}, set()),
    )


def role_definition_problems(connection: Connection, names: RoleNames = RoleNames()) -> list[str]:
    """Read-only check of every existing runtime and provisioning role against the approved definition.

    Reports restricted attributes, LOGIN/NOLOGIN, INHERIT, exact memberships, membership options other than
    ADMIN FALSE / INHERIT TRUE / SET TRUE, and unexpected direct or indirect members. Missing roles are not reported here. Used by the bootstrap and by migration 0002 before it grants.
    """
    return [
        problem
        for name, login, groups, allowed in _definitions(names)
        for problem in _drift(connection, name, login=login, expected_groups=groups, allowed_members=allowed)
    ]


def _scram_verifier(connection: Connection, role: str, password: str) -> str:
    """Hash the password with libpq so the server, its logs and any statement trace only see the verifier."""
    pgconn = connection.connection.driver_connection.pgconn
    return pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256").decode()


def _execute_format(connection: Connection, template: str, **values: str) -> None:
    """Build the statement on the server with format(%I, %L) so identifiers and secrets are quoted there."""
    keys = list(values)
    arguments = ", ".join(f"CAST(:{key} AS text)" for key in keys)
    statement = connection.execute(text(f"SELECT format(CAST(:template AS text), {arguments})"), {"template": template, **values})
    connection.exec_driver_sql(statement.scalar_one())


def bootstrap_roles(
    connection: Connection,
    api_password: str,
    manager_password: str,
    *,
    names: RoleNames = RoleNames(),
    rotate_password: bool = False,
) -> None:
    """Create missing roles, verify existing ones, optionally rotate login passwords.

    The provisioning, purge, Indexer, Relayer and evidence reader logins and every recovery login are never created and
    no password of theirs is changed here.
    The three recovery roles are created as ``NOLOGIN`` groups without members.

    Raises ``RoleDriftError`` before changing anything when an existing role differs from the approved
    definition. The caller owns the transaction.
    """
    problems = role_definition_problems(connection, names)
    if problems:
        raise RoleDriftError("existing roles differ from the approved definition: " + "; ".join(problems))

    secrets = {names.api_login: api_password, names.manager_login: manager_password}
    for name, login, groups, _ in _definitions(names):
        secret = secrets.get(name)
        if _role_row(connection, name) is None:
            if login and secret is None:
                continue  # a reserved login (provisioning, purge, evidence reader, ...): no credential is chosen here
            if login:
                _execute_format(
                    connection,
                    f"CREATE ROLE %I LOGIN {LOCKED_DOWN} INHERIT PASSWORD %L",
                    name=name,
                    password=_scram_verifier(connection, name, secret),
                )
                (group,) = groups
                _execute_format(connection, "GRANT %I TO %I", group=group, login=name)
            else:
                _execute_format(connection, f"CREATE ROLE %I NOLOGIN {LOCKED_DOWN} INHERIT", name=name)
        elif secret is not None and rotate_password:
            _execute_format(
                connection,
                "ALTER ROLE %I PASSWORD %L",
                name=name,
                password=_scram_verifier(connection, name, secret),
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Create the API, Manager and provisioning PostgreSQL roles (create-only).", allow_abbrev=False
    )
    parser.add_argument(
        "--rotate-password",
        action="store_true",
        help="explicitly replace the password of existing login roles; never used by migrations or tests",
    )
    args = parser.parse_args(argv)

    owner_url = os.environ.get(OWNER_URL_VAR)
    api_password = os.environ.get(API_PASSWORD_VAR)
    manager_password = os.environ.get(MANAGER_PASSWORD_VAR)
    missing = [
        name
        for name, value in ((OWNER_URL_VAR, owner_url), (API_PASSWORD_VAR, api_password), (MANAGER_PASSWORD_VAR, manager_password))
        if not value
    ]
    if missing:
        print(f"missing environment variables: {', '.join(missing)}", file=sys.stderr)
        return 2

    engine = create_engine(owner_url)
    try:
        with engine.begin() as connection:
            bootstrap_roles(connection, api_password, manager_password, rotate_password=args.rotate_password)
    except RoleDriftError as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception as error:  # never print the URL or a password that may be inside the message
        print(f"role bootstrap failed: {type(error).__name__}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    print("role bootstrap completed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
