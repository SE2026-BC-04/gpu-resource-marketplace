"""The disposable-database reset leaves no runtime login behind.

A connection that an earlier test leaked would otherwise make a later upgrade refuse, because ``0010_settlement_fence``
needs no connected ``gpm_manager_app``. Without the disposable cluster this test is NOT_RUN.
"""

from __future__ import annotations

import secrets

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.pool import NullPool

from conftest import reset_schema
from db_safety import TestDatabase
from role_credentials import RUNTIME_LOGIN_ROLES, restored_login_role_credentials


def test_a_reset_ends_the_sessions_of_the_runtime_logins(
    migrated_database_with_teardown: Engine, test_database: TestDatabase
) -> None:
    owner = migrated_database_with_teardown
    leaked = []
    with restored_login_role_credentials(owner):
        for role in RUNTIME_LOGIN_ROLES:
            password = secrets.token_hex(16)
            with owner.begin() as connection:
                connection.exec_driver_sql(f"ALTER ROLE {role} PASSWORD '{password}'")
            url = make_url(test_database.url).set(username=role, password=password)
            engine = create_engine(url.render_as_string(hide_password=False), poolclass=NullPool)
            leaked.append((engine, engine.connect()))
        try:
            reset_schema(owner, test_database)

            with owner.connect() as connection:
                connected = connection.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND usename = ANY(:roles)"
                    ),
                    {"roles": list(RUNTIME_LOGIN_ROLES)},
                ).scalar_one()
            assert connected == 0
        finally:
            for engine, held in leaked:
                held.invalidate()
                held.close()
                engine.dispose()
