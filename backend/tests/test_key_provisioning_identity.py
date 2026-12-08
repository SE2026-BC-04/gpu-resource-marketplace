"""KL-01 / KL-35, review R03: the writer proves who it is before it writes.

The expected provisioning role is a required argument, checked on the very connection that
runs the writer transaction. In-memory stand-in: the native refusal is in
``test_key_provisioning_identity_postgres.py``.
"""

from __future__ import annotations

import pytest

from gpu_marketplace.key_provisioning import __main__ as cli
from gpu_marketplace.key_provisioning.service import KeyLifecycleError, WorkerKeyLifecycleV1
from key_lifecycle_fakes import FakeDatabase, connection_lost, material
from test_key_lifecycle_service import TIMEOUTS, index_of, refused, service, writes
from test_key_provisioning_cli import TIMEOUTS as CLI_TIMEOUTS, URL, URL_VAR, flags

ROLE_VAR = "GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE"
IDENTITY_SQL = "SELECT current_user = "


@pytest.mark.parametrize("role", [None, "", 7])
def test_kl35_the_expected_role_has_no_default(role) -> None:
    db = FakeDatabase()
    with pytest.raises(TypeError):
        WorkerKeyLifecycleV1(db.connect, **TIMEOUTS)
    with pytest.raises(ValueError):
        WorkerKeyLifecycleV1(db.connect, expected_db_role=role, **TIMEOUTS)


def test_kl35_identity_is_checked_on_the_writer_connection_before_locks_and_writes() -> None:
    item = material()
    db = FakeDatabase(item.worker_id)
    service(db).register(item)
    assert db.connects == 1
    assert db.log.index("BEGIN") < index_of(db, IDENTITY_SQL) < index_of(db, "SELECT pg_catalog.pg_advisory_xact_lock")
    assert {"role": "gpm_provision_app", "table": "public.worker_public_keys"} in db.parameters


@pytest.mark.parametrize("operation", ["register", "retire"])
def test_kl35_another_identity_is_refused_before_any_lock_or_write(operation) -> None:
    item = material()
    db = FakeDatabase(item.worker_id)
    if operation == "retire":
        db.add_key(item)
    db.identity_allowed = False
    lifecycle = service(db)
    call = (lambda: lifecycle.register(item)) if operation == "register" else (
        lambda: lifecycle.retire(item.worker_id, item.key_id)
    )
    refused("IDENTITY_NOT_ALLOWED", call)
    assert writes(db) == [] and "COMMIT" not in db.log
    assert not any("pg_advisory" in sql for sql in db.log)


def test_kl11_a_reconnect_under_another_identity_leaves_the_commit_unknown() -> None:
    item = material()
    db = FakeDatabase(item.worker_id)
    db.commit_error, db.commit_applies = connection_lost(), True

    def connect():
        if db.connects == 1:
            db.identity_allowed = False
        return db.connect()

    lifecycle = WorkerKeyLifecycleV1(connect, expected_db_role="gpm_provision_app", **TIMEOUTS)
    refused("COMMIT_OUTCOME_UNKNOWN", lambda: lifecycle.register(item))


@pytest.fixture
def db(monkeypatch):
    database = FakeDatabase()
    monkeypatch.setattr(cli, "open_database", lambda url: database.connect)
    return database


def test_kl35_the_cli_requires_the_expected_role(db, capsys) -> None:
    item = material()
    db.workers.add(item.worker_id)
    assert cli.main(["register", *flags(item), *CLI_TIMEOUTS], env={URL_VAR: URL}) == 2
    assert "EXPECTED_ROLE_REQUIRED" in capsys.readouterr().err
    assert db.connects == 0


@pytest.mark.parametrize("source", ["argument", "environment"])
def test_kl35_the_cli_takes_the_role_from_the_argument_or_the_variable(db, capsys, source) -> None:
    item = material()
    db.workers.add(item.worker_id)
    argv, env = ["register", *flags(item), *CLI_TIMEOUTS], {URL_VAR: URL}
    if source == "argument":
        argv += ["--expected-db-role", "gpm_provision_app"]
        env[ROLE_VAR] = "role-from-environment"  # would be refused if it won
    else:
        env[ROLE_VAR] = "gpm_provision_app"
    assert cli.main(argv, env=env) == 0
    assert any(p.get("role") == "gpm_provision_app" for p in db.parameters)
