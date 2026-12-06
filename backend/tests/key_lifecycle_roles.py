"""Temporary writer roles on the disposable test cluster (test fixtures only).

The grants mirror KL-02 closely enough to run the lifecycle statements. They are not the
real provisioning role, its name or its grant matrix, which TV2 and TV3 decide.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

GRANTS = (
    'GRANT USAGE ON SCHEMA public TO "{role}"',
    'GRANT SELECT (id) ON workers TO "{role}"',
    'GRANT SELECT (worker_id, status) ON jobs TO "{role}"',
    'GRANT SELECT, INSERT ON worker_public_keys TO "{role}"',
    'GRANT UPDATE (retired_at) ON worker_public_keys TO "{role}"',
)


@contextmanager
def temporary_role(owner: Engine) -> Iterator[str]:
    role = f"gpm_test_writer_{uuid4().hex[:12]}"
    with owner.begin() as connection:
        connection.execute(text(f'CREATE ROLE "{role}" NOLOGIN'))
        for grant in GRANTS:
            connection.execute(text(grant.format(role=role)))
    try:
        yield role
    finally:
        with owner.begin() as connection:
            connection.execute(text(f'DROP OWNED BY "{role}"'))
            connection.execute(text(f'DROP ROLE "{role}"'))


def writer_connect(owner: Engine, role: str, *, statement: str = "SET SESSION AUTHORIZATION") -> Callable:
    """New connections that act as ``role``; nothing is pooled, so no state leaks."""
    engine = create_engine(owner.url, poolclass=NullPool)

    @event.listens_for(engine, "connect")
    def become(dbapi_connection, _record) -> None:
        autocommit, dbapi_connection.autocommit = dbapi_connection.autocommit, True
        dbapi_connection.execute(f'{statement} "{role}"')
        dbapi_connection.autocommit = autocommit

    return engine.connect
