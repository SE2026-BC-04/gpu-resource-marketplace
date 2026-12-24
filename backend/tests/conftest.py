import os
import secrets
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

from gpu_marketplace.common.db_roles import bootstrap_roles
from ci_shard import SHARD_VAR, assign_files, item_weight, parse_shard
from db_safety import TestDatabase, UnsafeTestDatabase, resolve_test_database, verify_cluster

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

BACKEND_ROOT = Path(__file__).resolve().parents[1]
NOT_RUN_REASON = (
    "NOT_RUN: PostgreSQL tests need GPU_MARKETPLACE_TEST_DATABASE_URL, "
    "GPU_MARKETPLACE_ALLOW_DESTRUCTIVE_DB_TESTS=1 and GPU_MARKETPLACE_TEST_CLUSTER_TOKEN "
    "for a disposable cluster (schema matrix 9.2/9.3)"
)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep only this CI shard's files when GPM_TEST_SHARD is set (see ci_shard)."""
    try:
        shard = parse_shard(os.environ.get(SHARD_VAR))
    except ValueError as error:
        raise pytest.UsageError(str(error)) from error
    if shard is None:
        return
    index, total = shard
    weights: dict[str, float] = {}
    for item in items:
        path = item.nodeid.partition("::")[0]
        weights[path] = weights.get(path, 0.0) + item_weight(getattr(item, "fixturenames", ()))
    assignment = assign_files(weights, total)
    kept: list[pytest.Item] = []
    dropped: list[pytest.Item] = []
    for item in items:
        (kept if assignment[item.nodeid.partition("::")[0]] == index else dropped).append(item)
    config.hook.pytest_deselected(items=dropped)
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_line(
            "GPM shard collection: "
            f"shard={index}/{total} files={len(weights)} "
            f"collected={len(items)} selected={len(kept)} deselected={len(dropped)}"
        )
    items[:] = kept


@pytest.fixture(scope="session")
def test_database() -> TestDatabase:
    try:
        target = resolve_test_database(os.environ)
    except UnsafeTestDatabase as error:
        pytest.exit(f"Unsafe test database configuration, aborting session: {error}", returncode=2)
    if target is None:
        pytest.skip(NOT_RUN_REASON)
    return target


@pytest.fixture(scope="session")
def db_engine(test_database: TestDatabase) -> Iterator[Engine]:
    engine = create_engine(
        test_database.url,
        connect_args={"application_name": "gpm-pytest", "connect_timeout": 5},
    )
    try:
        with engine.connect() as connection:
            try:
                verify_cluster(connection, test_database)
            except UnsafeTestDatabase as error:
                pytest.exit(f"Unsafe test cluster, aborting session: {error}", returncode=2)
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def cluster_roles(db_engine: Engine) -> None:
    """Bootstrap the API/Manager roles on the vetted disposable cluster, create-only (C4).

    Passwords are random and discarded: tests switch role with SET ROLE and never log in as them.
    """
    with db_engine.begin() as connection:
        bootstrap_roles(connection, secrets.token_hex(16), secrets.token_hex(16))


def reset_schema(engine: Engine, target: TestDatabase) -> None:
    """Empty the test database. The cluster and database guards are re-checked on every call (G8)."""
    with engine.begin() as connection:
        try:
            verify_cluster(connection, target)
        except UnsafeTestDatabase as error:
            pytest.exit(f"Unsafe test cluster, aborting session: {error}", returncode=2)
        # A runtime session leaked by an earlier test would make a later upgrade refuse (0010 allows none).
        connection.execute(
            text(
                "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity "
                "WHERE datname = current_database() AND usename IN ('gpm_api_app', 'gpm_manager_app')"
            )
        )
        # A schema reset does not undo a database-level privilege: drop the evidence reader's CONNECT (0031) so the next
        # upgrade starts from the approved pre-install state instead of tolerating a leftover entry.
        connection.execute(
            text(
                "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gpm_evidence_reader') THEN "
                "EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM gpm_evidence_reader', current_database()); "
                "END IF; END $$"
            )
        )
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))


@pytest.fixture
def clean_database(db_engine: Engine, test_database: TestDatabase) -> Engine:
    reset_schema(db_engine, test_database)
    return db_engine


@pytest.fixture
def alembic_config(test_database: TestDatabase, cluster_roles: None, monkeypatch: pytest.MonkeyPatch) -> Config:
    # migrations/env.py reads the database URL from Settings, so point it at the vetted test database.
    monkeypatch.setenv("GPU_MARKETPLACE_DATABASE_URL", test_database.url)
    return Config(str(BACKEND_ROOT / "alembic.ini"))


@pytest.fixture
def migrated_database(clean_database: Engine, alembic_config: Config) -> Engine:
    command.upgrade(alembic_config, "head")
    return clean_database


@pytest.fixture
def migrated_database_with_teardown(
    migrated_database: Engine, test_database: TestDatabase
) -> Iterator[Engine]:
    """Use the migrated disposable database with verified per-test teardown.

    Reuse reset_schema's guard on every teardown rather than importing
    conftest directly from individual test modules.
    """
    try:
        yield migrated_database
    finally:
        reset_schema(migrated_database, test_database)


@pytest.fixture(scope="module")
def baseline_database(db_engine: Engine, test_database: TestDatabase, cluster_roles: None) -> Iterator[Engine]:
    """Schema at ``head`` for a whole module; tests isolate themselves with a rolled-back transaction."""
    reset_schema(db_engine, test_database)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GPU_MARKETPLACE_DATABASE_URL", test_database.url)
        command.upgrade(Config(str(BACKEND_ROOT / "alembic.ini")), "head")
    yield db_engine


@pytest.fixture
def conn(baseline_database: Engine) -> Iterator[Connection]:
    with baseline_database.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()
