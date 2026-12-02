"""Native-login PostgreSQL proofs for the shared unit of work (TV2-P2B-09).

Phase 1 grants the Manager no table at all, so a probe table created by the test-cluster owner
stands in for business data. Nothing here proves a port or a Phase 2 grant.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from typing import Any

import pytest
from gpu_marketplace.repositories.unit_of_work import (
    API_IDENTITY,
    MANAGER_IDENTITY,
    Abandon,
    Abandoned,
    Cleanup,
    Committed,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    RuntimeIdentity,
    Transaction,
)
from role_credentials import RUNTIME_LOGIN_ROLES, restored_login_role_credentials
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

_INSERT = text("INSERT INTO uow_probe (id) VALUES (:id)")
_SETTINGS = text(
    "SELECT current_user, session_user, current_setting('transaction_isolation'), "
    "current_setting('lock_timeout'), current_setting('statement_timeout'), "
    "current_setting('transaction_read_only')"
)
_ADVISORY_KEY = 902_009


@pytest.fixture
def probe_database(migrated_database_with_teardown: Engine) -> Engine:
    with migrated_database_with_teardown.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE uow_probe (id integer NOT NULL, "
                "CONSTRAINT uq_uow_probe_id UNIQUE (id) DEFERRABLE INITIALLY DEFERRED)"
            )
        )
        connection.execute(text("GRANT SELECT, INSERT ON uow_probe TO gpm_manager_rw"))
    return migrated_database_with_teardown


@pytest.fixture
def native(probe_database: Engine, test_database: Any) -> Iterator[dict[str, sessionmaker[Session]]]:
    """Session factories that really log in as the runtime roles (no SET ROLE)."""
    with restored_login_role_credentials(probe_database):
        engines: list[Engine] = []
        factories: dict[str, sessionmaker[Session]] = {}
        try:
            for role in RUNTIME_LOGIN_ROLES:
                password = secrets.token_hex(16)
                with probe_database.begin() as connection:
                    connection.exec_driver_sql(f"ALTER ROLE {role} PASSWORD '{password}'")
                url = make_url(test_database.url).set(username=role, password=password)
                engine = create_engine(url.render_as_string(hide_password=False))
                engines.append(engine)
                factories[role] = sessionmaker(engine)
            yield factories
        finally:
            for engine in engines:
                engine.dispose()


def _unit(
    sessions: Any, identity: RuntimeIdentity = MANAGER_IDENTITY, *, lock_timeout_ms: int = 1_500
) -> PostgresUnitOfWork:
    return PostgresUnitOfWork(
        sessions, identity=identity, lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=7_000
    )


def _rows(owner: Engine) -> list[int]:
    with owner.connect() as connection:
        return list(connection.execute(text("SELECT id FROM uow_probe ORDER BY id")).scalars())


@pytest.mark.parametrize(
    ("role", "identity"),
    [("gpm_manager_app", MANAGER_IDENTITY), ("gpm_api_app", API_IDENTITY)],
)
def test_a_native_login_runs_read_committed_with_local_timeouts(
    native: dict[str, Any], role: str, identity: RuntimeIdentity
) -> None:
    result = _unit(native[role], identity).write(lambda tx: tuple(tx.execute(_SETTINGS).one()))

    assert result == Committed((role, role, "read committed", "1500ms", "7s", "off"))


def test_another_runtime_login_and_the_owner_are_refused_before_the_body(
    native: dict[str, Any], probe_database: Engine
) -> None:
    ran: list[Transaction] = []
    for sessions in (native["gpm_api_app"], sessionmaker(probe_database)):
        with pytest.raises(DependencyUnavailable):
            _unit(sessions).write(ran.append)

    assert ran == []


def test_only_a_committed_write_is_durable(native: dict[str, Any], probe_database: Engine) -> None:
    unit = _unit(native["gpm_manager_app"])

    def insert_then_abandon(tx: Transaction) -> Abandon[str]:
        tx.execute(_INSERT, {"id": 1})
        return Abandon("noop")

    assert unit.write(insert_then_abandon) == Abandoned("noop")
    assert _rows(probe_database) == []
    assert isinstance(unit.write(lambda tx: tx.execute(_INSERT, {"id": 2}) and None), Committed)
    assert _rows(probe_database) == [2]


def test_a_read_is_refused_any_write_by_postgresql(
    native: dict[str, Any], probe_database: Engine
) -> None:
    unit = _unit(native["gpm_manager_app"])

    assert unit.read(lambda tx: tx.execute(_SETTINGS).one()[5]) == "on"
    with pytest.raises(DependencyUnavailable) as caught:
        unit.read(lambda tx: tx.execute(_INSERT, {"id": 3}))

    assert caught.value.sqlstate == "25006"
    assert _rows(probe_database) == []


def test_a_swallowed_statement_failure_is_not_reported_as_committed(
    native: dict[str, Any], probe_database: Engine
) -> None:
    def insert_fail_and_carry_on(tx: Transaction) -> str:
        tx.execute(_INSERT, {"id": 4})
        with pytest.raises(DependencyUnavailable):
            tx.execute(text("SELECT 1 / 0"))
        return "pretend success"

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(native["gpm_manager_app"]).write(insert_fail_and_carry_on)

    assert caught.value.sqlstate == "22012"
    assert _rows(probe_database) == []


def test_a_constraint_deferred_to_commit_is_a_definite_rollback(
    native: dict[str, Any], probe_database: Engine
) -> None:
    def duplicate(tx: Transaction) -> str:
        tx.execute(_INSERT, {"id": 5})
        tx.execute(_INSERT, {"id": 5})
        return "intended"

    result = _unit(native["gpm_manager_app"]).write(duplicate)

    assert result == CommitRolledBack("23505", "intended")
    assert _rows(probe_database) == []


def test_a_connection_lost_before_commit_acknowledgement_is_unknown(
    native: dict[str, Any], probe_database: Engine
) -> None:
    def lose_the_backend(tx: Transaction) -> str:
        tx.execute(_INSERT, {"id": 6})
        pid = tx.execute(text("SELECT pg_backend_pid()")).scalar_one()
        with probe_database.begin() as owner:
            assert owner.execute(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid}).scalar_one()
        return "intended"

    result = _unit(native["gpm_manager_app"]).write(lose_the_backend)

    assert isinstance(result, CommitUnknown)
    assert result.intended == "intended"
    assert native["gpm_manager_app"].kw["bind"].pool.checkedout() == 0


def test_lock_wait_timeout_surfaces_its_sqlstate(
    native: dict[str, Any], probe_database: Engine
) -> None:
    unit = _unit(native["gpm_manager_app"], lock_timeout_ms=200)
    lock = text("SELECT pg_advisory_xact_lock(:key)")

    with probe_database.connect() as holder, holder.begin():
        holder.execute(lock, {"key": _ADVISORY_KEY})
        with pytest.raises(DependencyUnavailable) as caught:
            unit.write(lambda tx: tx.execute(lock, {"key": _ADVISORY_KEY}))

    assert caught.value.sqlstate == "55P03"
    assert isinstance(unit.write(lambda tx: tx.execute(lock, {"key": _ADVISORY_KEY}) and None), Committed)


def _watch_checkouts(sessions: sessionmaker[Session]) -> list[Any]:
    """The real psycopg connections handed out by this engine's pool."""
    seen: list[Any] = []
    event.listen(sessions.kw["bind"], "checkout", lambda driver, _record, _proxy: seen.append(driver))
    return seen


def _fail(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("injected driver fault")


def test_a_rollback_fault_on_a_real_connection_discards_it(
    native: dict[str, Any], probe_database: Engine
) -> None:
    sessions = native["gpm_manager_app"]
    seen = _watch_checkouts(sessions)
    unit = _unit(sessions)

    def break_rollback(tx: Transaction) -> Abandon[str]:
        tx.execute(_INSERT, {"id": 7})
        seen[-1].rollback = _fail
        return Abandon("noop")

    with pytest.raises((DependencyUnavailable, RuntimeError)) as caught:
        unit.write(break_rollback)

    broken = seen[-1]
    assert caught.value.uow_cleanup is Cleanup.INVALIDATED  # type: ignore[union-attr]
    assert broken.closed
    assert sessions.kw["bind"].pool.checkedout() == 0
    assert _rows(probe_database) == []
    assert unit.read(lambda tx: tx.execute(text("SELECT 1")).scalar_one()) == 1
    assert seen[-1] is not broken


def test_a_connection_that_cannot_be_closed_is_reported_unresolved(
    native: dict[str, Any], probe_database: Engine
) -> None:
    sessions = native["gpm_manager_app"]
    seen = _watch_checkouts(sessions)
    originals: list[Any] = []

    def break_rollback_and_close(tx: Transaction) -> Abandon[str]:
        tx.execute(_INSERT, {"id": 8})
        originals.append(seen[-1].close)
        seen[-1].rollback = _fail
        seen[-1].close = _fail
        return Abandon("noop")

    try:
        with pytest.raises((DependencyUnavailable, RuntimeError)) as caught:
            _unit(sessions).write(break_rollback_and_close)

        assert caught.value.uow_cleanup is Cleanup.UNRESOLVED  # type: ignore[union-attr]
        assert not seen[-1].closed
    finally:
        for close in originals:
            close()
    assert _rows(probe_database) == []
