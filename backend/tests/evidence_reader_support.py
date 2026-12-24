"""The reserved protected-reader login ``gpm_evidence_app`` as an approved operator step would create it.

Only for the disposable cluster that passed ``db_safety.py``. Roles are cluster-wide and a schema reset does not remove
them, and 0031 refuses to upgrade or downgrade while the group has a member, so the login lives only inside the block.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

from gpu_marketplace.common.db_roles import RoleNames

READER = RoleNames().evidence_reader
READER_LOGIN = RoleNames().evidence_login
ATTRIBUTES = "INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"


def drop_reader_login(owner: Engine) -> None:
    with owner.begin() as connection:
        if connection.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": READER_LOGIN}).first() is None:
            return
        connection.execute(
            text("SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename = :name"), {"name": READER_LOGIN}
        )
        connection.exec_driver_sql(f"DROP OWNED BY {READER_LOGIN}")  # a drift case may have granted it something
        connection.exec_driver_sql(f"DROP ROLE {READER_LOGIN}")


@contextmanager
def provisioned_reader(
    owner: Engine, *, attributes: str = ATTRIBUTES, membership: str = f"GRANT {READER} TO {READER_LOGIN}"
) -> Iterator[Engine]:
    """Yield an engine that logs in as the reader. The password is random, used here only and never stored."""
    password = secrets.token_hex(16)
    drop_reader_login(owner)
    try:
        with owner.begin() as connection:  # one transaction: no inspection sees the login without its membership
            connection.exec_driver_sql(f"CREATE ROLE {READER_LOGIN} LOGIN {attributes} PASSWORD '{password}'")
            if membership:
                connection.exec_driver_sql(membership)
        engine = create_engine(owner.url.set(username=READER_LOGIN, password=password), poolclass=NullPool)
        try:
            yield engine
        finally:
            engine.dispose()
    finally:
        drop_reader_login(owner)
