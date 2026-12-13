"""``0019_storage_schema`` on real PostgreSQL: the three B-STORE tables and their constraints (PROPOSED, local only).

Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN. Constraint names
are asserted because the repository will map database errors by them.
"""

from __future__ import annotations

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Engine

from test_schema_constraints import add_user, new_id, violated
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, rolled_out and script are fixtures
    owner,
    rolled_out,
    script,
)

REVISION = "0019_storage_schema"
PARENT = "0018_signed_result_read_grants"
TABLES = ("storage_quotas", "storage_objects", "storage_operations")
SHA = "a" * 64


@pytest.fixture
def migrated(owner: Engine, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, REVISION)
    return owner


def violation(connection, statement: str, params: dict[str, object] | None = None) -> str:  # noqa: ANN001
    return violated(connection, statement, **(params or {}))


def add_object(connection, owner_id: str, **overrides: object) -> str:  # noqa: ANN001
    values = {
        "id": new_id(),
        "owner": owner_id,
        "purpose": "TEMP_JOB",
        "state": "RESERVED",
        "origin": "UPLOAD",
        "key": f"key-{new_id()}",
        "size": 10,
        "sha": SHA,
        "until": "2030-01-01T00:00:00Z",
    } | overrides
    connection.execute(
        text(
            "INSERT INTO storage_objects (id, owner_id, purpose, state, origin, request_key, size_bytes, sha256,"
            " content_type, reserved_until) VALUES (:id, :owner, :purpose, :state, :origin, :key, :size, :sha,"
            " 'text/plain', :until)"
        ),
        values,
    )
    return values["id"]  # type: ignore[return-value]


def test_upgrade_creates_the_three_tables_and_downgrade_refuses_data_then_removes_them(
    owner: Engine, alembic_config: Config  # noqa: F811
) -> None:
    command.upgrade(alembic_config, REVISION)
    with owner.begin() as connection:
        present = set(connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars())
        assert set(TABLES) <= present
        add_object(connection, add_user(connection, "CLIENT"))

    with pytest.raises(RuntimeError):
        command.downgrade(alembic_config, PARENT)

    with owner.begin() as connection:
        connection.execute(text("DELETE FROM storage_objects"))
    command.downgrade(alembic_config, PARENT)
    with owner.begin() as connection:
        present = set(connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars())
    assert not set(TABLES) & present


def test_object_identity_and_idempotency_scope(migrated: Engine) -> None:
    with migrated.begin() as connection:
        owner_id = add_user(connection, "CLIENT")
        add_object(connection, owner_id, key="same-request-key")
        assert violation(connection, "INSERT INTO storage_objects (id, owner_id, purpose, state, origin, request_key,"
                         " size_bytes, sha256, content_type, reserved_until) VALUES (:id, :owner, 'TEMP_JOB',"
                         " 'RESERVED', 'UPLOAD', 'same-request-key', 10, :sha, 'text/plain', now())",
                         {"id": new_id(), "owner": owner_id, "sha": SHA}) == "uq_storage_objects_owner_origin_request_key"
        other = add_user(connection, "CLIENT")
        add_object(connection, other, key="same-request-key")  # scope is the owner


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    (
        ({"purpose": "OTHER"}, "ck_storage_objects_purpose"),
        ({"state": "GONE"}, "ck_storage_objects_state"),
        ({"origin": "COPY"}, "ck_storage_objects_origin"),
        ({"size": 0}, "ck_storage_objects_size"),
        ({"sha": "A" * 64}, "ck_storage_objects_sha256"),
        ({"state": "AVAILABLE"}, "ck_storage_objects_available_has_version"),
        ({"state": "DELETED"}, "ck_storage_objects_deleted_at"),
    ),
)
def test_object_checks(migrated: Engine, overrides: dict[str, object], constraint: str) -> None:
    with migrated.begin() as connection:
        owner_id = add_user(connection, "CLIENT")
        values = {"id": new_id(), "owner": owner_id, "purpose": "TEMP_JOB", "state": "RESERVED", "origin": "UPLOAD",
                  "key": f"key-{new_id()}", "size": 10, "sha": SHA} | overrides
        statement = (
            "INSERT INTO storage_objects (id, owner_id, purpose, state, origin, request_key, size_bytes, sha256,"
            " content_type, reserved_until) VALUES (:id, :owner, :purpose, :state, :origin, :key, :size, :sha,"
            " 'text/plain', now())"
        )
        assert violation(connection, statement, values) == constraint


def test_operation_generation_is_unique_per_object_and_closed_means_closed_at(migrated: Engine) -> None:
    with migrated.begin() as connection:
        object_id = add_object(connection, add_user(connection, "CLIENT"))
        insert = (
            "INSERT INTO storage_operations (id, object_id, generation, kind, state, lease_expires_at, charged_bytes,"
            " closed_at) VALUES (:id, :object, :generation, 'UPLOAD', :state, now(), 10, :closed)"
        )
        connection.execute(text(insert), {"id": new_id(), "object": object_id, "generation": 1, "state": "OPEN", "closed": None})
        assert violation(connection, insert, {"id": new_id(), "object": object_id, "generation": 1, "state": "OPEN", "closed": None}) == "uq_storage_operations_object_generation"
        assert violation(connection, insert, {"id": new_id(), "object": object_id, "generation": 2, "state": "CLOSED", "closed": None}) == "ck_storage_operations_closed_at"


def test_quota_rows_are_owner_scoped_or_one_global_row(migrated: Engine) -> None:
    with migrated.begin() as connection:
        owner_id = add_user(connection, "CLIENT")
        insert = "INSERT INTO storage_quotas (id, scope, owner_id, purpose) VALUES (:id, :scope, :owner, :purpose)"
        connection.execute(text(insert), {"id": new_id(), "scope": "GLOBAL", "owner": None, "purpose": None})
        assert violation(connection, insert, {"id": new_id(), "scope": "GLOBAL", "owner": None, "purpose": None}) == "uq_storage_quotas_global"
        connection.execute(text(insert), {"id": new_id(), "scope": "OWNER", "owner": owner_id, "purpose": "TEMP_JOB"})
        assert violation(connection, insert, {"id": new_id(), "scope": "OWNER", "owner": owner_id, "purpose": "TEMP_JOB"}) == "uq_storage_quotas_owner_purpose"
        assert violation(connection, insert, {"id": new_id(), "scope": "OWNER", "owner": None, "purpose": None}) == "ck_storage_quotas_scope"
        assert violation(
            connection,
            "INSERT INTO storage_quotas (id, scope, owner_id, purpose, used_bytes) VALUES (:id, 'GLOBAL', NULL, NULL, -1)",
            {"id": new_id()},
        ) == "ck_storage_quotas_nonnegative"
