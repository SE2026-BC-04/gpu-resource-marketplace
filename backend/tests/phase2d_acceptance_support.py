"""Read-only prerequisites for Phase 2D native-session acceptance tests."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.engine import Connection

from db_safety import TestDatabase, verify_cluster


class Phase2DAcceptanceSetupError(RuntimeError):
    """A bound test fixture does not meet the Phase 2D acceptance prerequisites."""


SESSION_QUERY = text(
    "SELECT current_database(), current_user, session_user, pg_backend_pid(), "
    "current_setting('server_version_num')::integer, inet_server_addr()::text, "
    "inet_server_port(), pg_postmaster_start_time()"
)

ROLE_SECURITY_QUERY = text(
    "WITH RECURSIVE closure(login_oid, role_oid) AS ("
    " SELECT oid, oid FROM pg_roles WHERE rolname IN ('gpm_api_app', 'gpm_manager_app')"
    " UNION"
    " SELECT c.login_oid, m.roleid FROM closure c"
    " JOIN pg_auth_members m ON m.member = c.role_oid"
    ")"
    " SELECT login.rolname AS login_role, inherited.rolname AS inherited_role,"
    " inherited.rolsuper, inherited.rolcreatedb, inherited.rolcreaterole,"
    " inherited.rolreplication, inherited.rolbypassrls,"
    " inherited.oid = database.datdba AS is_database_owner"
    " FROM closure c"
    " JOIN pg_roles login ON login.oid = c.login_oid"
    " JOIN pg_roles inherited ON inherited.oid = c.role_oid"
    " JOIN pg_database database ON database.datname = current_database()"
)

EXPECTED_EFFECTIVE_ROLES = {
    "gpm_api_app": {"gpm_api_app", "gpm_api_rw"},
    "gpm_manager_app": {"gpm_manager_app", "gpm_manager_rw"},
}


@dataclass(frozen=True, slots=True)
class SessionSample:
    database: str
    current_role: str
    login_role: str
    pid: int
    version: int
    address: str | None
    port: int | None
    started_at: datetime

    @property
    def cluster_identity(self) -> tuple[str | None, int | None, datetime]:
        return self.address, self.port, self.started_at


def require_phase2d_acceptance_sessions(
    target: TestDatabase,
    *,
    expected_revision: str,
    operator: Connection,
    api: Connection,
    managers: tuple[Connection, Connection],
) -> tuple[SessionSample, ...]:
    """Check one guarded cluster and three distinct native actors before a race."""
    verify_cluster(operator, target)
    local = SessionSample(*operator.execute(SESSION_QUERY).one())
    if local.current_role in EXPECTED_EFFECTIVE_ROLES or local.login_role in EXPECTED_EFFECTIVE_ROLES:
        raise Phase2DAcceptanceSetupError("operator must be distinct from application roles")
    if local.address is None or local.port is None:
        raise Phase2DAcceptanceSetupError("Phase 2D acceptance requires one TCP endpoint")
    if not 160000 <= local.version < 170000:
        raise Phase2DAcceptanceSetupError("Phase 2D acceptance requires PostgreSQL 16")
    revisions = tuple(operator.execute(text("SELECT version_num FROM public.alembic_version")).scalars())
    if revisions != (expected_revision,):
        raise Phase2DAcceptanceSetupError("unexpected or multiple Alembic revisions")

    effective_roles = {role: set() for role in EXPECTED_EFFECTIVE_ROLES}
    restricted_flags = (
        "rolsuper",
        "rolcreatedb",
        "rolcreaterole",
        "rolreplication",
        "rolbypassrls",
    )
    for row in operator.execute(ROLE_SECURITY_QUERY).mappings().all():
        login_role = row["login_role"]
        if login_role not in effective_roles:
            raise Phase2DAcceptanceSetupError("unexpected application role definition")
        effective_roles[login_role].add(row["inherited_role"])
        if row["is_database_owner"] or any(row[flag] for flag in restricted_flags):
            raise Phase2DAcceptanceSetupError("application role has privileged effective membership")
    if effective_roles != EXPECTED_EFFECTIVE_ROLES:
        raise Phase2DAcceptanceSetupError("application role has unexpected effective membership")

    actors = []
    for connection, role in (
        (api, "gpm_api_app"),
        (managers[0], "gpm_manager_app"),
        (managers[1], "gpm_manager_app"),
    ):
        sample = SessionSample(*connection.execute(SESSION_QUERY).one())
        if sample.current_role != role or sample.login_role != role:
            raise Phase2DAcceptanceSetupError(f"expected a native {role} login")
        if sample.address is None or sample.port is None:
            raise Phase2DAcceptanceSetupError("Phase 2D acceptance requires one TCP endpoint")
        if (
            sample.database != target.database
            or sample.cluster_identity != local.cluster_identity
            or sample.version != local.version
        ):
            raise Phase2DAcceptanceSetupError("actor does not use the guarded PostgreSQL database")
        actors.append(sample)

    if len({local.pid, *(actor.pid for actor in actors)}) != 4:
        raise Phase2DAcceptanceSetupError("need separate operator, API and Manager backends")
    return tuple(actors)
