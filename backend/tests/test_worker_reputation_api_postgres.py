"""Worker Reputation HTTP contract through a disposable PostgreSQL API login."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
import secrets
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.api.app import create_app
from gpu_marketplace.common.config import Settings
from gpu_marketplace.identity.tokens import AccessTokenCodec
from gpu_marketplace.repositories.worker_reputation import (
    PostgresWorkerReputationReader,
    WorkerReputationUnavailable,
)
from identity_fakes import HASHER, PASSWORD, SECRET
from role_credentials import restored_login_role_credentials
from gpu_marketplace.common.local_demo_accounts import _insert_demo_accounts

API_LOGIN = "gpm_api_app"
MANAGER_LOGIN = "gpm_manager_app"
LISTING_CURSOR_SECRET = "reputation-api-listing-cursor-key-at-least-32-bytes"
JOBS_CURSOR_SECRET = "reputation-api-jobs-cursor-key-at-least-32-bytes"


@pytest.fixture
def api_engine(migrated_database: Engine, test_database) -> Iterator[Engine]:
    """Connect through the actual runtime login, restoring its cluster credential afterwards."""
    with restored_login_role_credentials(migrated_database, (API_LOGIN,)):
        password = secrets.token_urlsafe(32)
        with migrated_database.begin() as owner:
            statement = owner.execute(
                text(
                    "SELECT format('ALTER ROLE %I LOGIN PASSWORD %L', "
                    "CAST(:role AS text), CAST(:password AS text))"
                ),
                {"role": API_LOGIN, "password": password},
            ).scalar_one()
            owner.exec_driver_sql(statement)
        engine = create_engine(
            make_url(test_database.url)
            .set(username=API_LOGIN, password=password)
            .render_as_string(hide_password=False),
            connect_args={"application_name": "gpm-worker-reputation-api", "connect_timeout": 5},
            hide_parameters=True,
        )
        try:
            with engine.connect() as connection:
                assert tuple(connection.execute(text("SELECT session_user, current_user")).one()) == (
                    API_LOGIN,
                    API_LOGIN,
                )
            yield engine
        finally:
            engine.dispose()


@pytest.fixture
def manager_engine(migrated_database: Engine, test_database) -> Iterator[Engine]:
    """Use the actual Manager login and restore its cluster credential afterwards."""
    with restored_login_role_credentials(migrated_database, (MANAGER_LOGIN,)):
        password = secrets.token_urlsafe(32)
        with migrated_database.begin() as owner:
            statement = owner.execute(
                text(
                    "SELECT format('ALTER ROLE %I LOGIN PASSWORD %L', "
                    "CAST(:role AS text), CAST(:password AS text))"
                ),
                {"role": MANAGER_LOGIN, "password": password},
            ).scalar_one()
            owner.exec_driver_sql(statement)
        engine = create_engine(
            make_url(test_database.url)
            .set(username=MANAGER_LOGIN, password=password)
            .render_as_string(hide_password=False),
            connect_args={"application_name": "gpm-worker-reputation-manager-identity", "connect_timeout": 5},
            hide_parameters=True,
        )
        try:
            with engine.connect() as connection:
                assert tuple(connection.execute(text("SELECT session_user, current_user")).one()) == (
                    MANAGER_LOGIN,
                    MANAGER_LOGIN,
                )
            yield engine
        finally:
            engine.dispose()


@pytest.fixture
def owner_set_api_role_engine(migrated_database: Engine, test_database) -> Iterator[Engine]:
    """Simulate an owner login that changes current_user to the API login with startup SET ROLE."""
    engine = create_engine(
        test_database.url,
        connect_args={
            "application_name": "gpm-worker-reputation-owner-set-role",
            "connect_timeout": 5,
            "options": f"-c role={API_LOGIN}",
        },
        hide_parameters=True,
    )
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def api_client(api_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setattr("gpu_marketplace.api.app.ScryptPasswordHasher", lambda: HASHER)
    app = create_app(
        Settings(
            _env_file=None,
            jwt_secret=SECRET.decode("ascii"),
            listing_cursor_secret=LISTING_CURSOR_SECRET,
            jobs_cursor_secret=JOBS_CURSOR_SECRET,
        ),
        database_probe=lambda: True,
        account_sessions=sessionmaker(bind=api_engine),
    )
    with TestClient(app) as client:
        yield client


@pytest.fixture
def actors(migrated_database: Engine, api_client: TestClient) -> Iterator[dict[str, object]]:
    """Seed two Workers through the existing local provisioning path and one Admin."""
    suffix = uuid4().hex
    password_hash = HASHER.hash_password(PASSWORD)
    worker_logins = (f"rep_worker_{suffix}", f"rep_worker_zero_{suffix}")
    client_login = f"rep_client_{suffix}_0"
    admin_login = f"rep_admin_{suffix}"
    user_ids: list[UUID] = []
    worker_ids: list[UUID] = []
    fixed_updated_at = datetime(2026, 11, 2, 1, 2, 3, tzinfo=UTC)
    try:
        with migrated_database.begin() as owner:
            for index, worker_login in enumerate(worker_logins):
                worker_user, _ = _insert_demo_accounts(
                    owner,
                    worker_login=worker_login,
                    worker_hash=password_hash,
                    worker_name=f"Reputation Worker {index}",
                    client_login=f"rep_client_{suffix}_{index}",
                    client_hash=password_hash,
                )
                user_ids.append(UUID(worker_user))
                worker_id = owner.execute(
                    text("SELECT id FROM workers WHERE user_id = :user"), {"user": worker_user}
                ).scalar_one()
                worker_ids.append(worker_id)
                if index == 0:
                    # The provisioning above created this row in this very transaction; 0025 allows one write per row.
                    owner.execute(text("SET LOCAL session_replication_role = replica"))
                    owner.execute(
                        text(
                            "UPDATE worker_reputation_aggregates SET successful_jobs = 7, "
                            "worker_fault_jobs = 3, updated_at = :updated_at WHERE worker_id = :worker"
                        ),
                        {"worker": worker_id, "updated_at": fixed_updated_at},
                    )
                    owner.execute(text("SET LOCAL session_replication_role = origin"))
            admin_id = uuid4()
            user_ids.append(admin_id)
            owner.execute(
                text(
                    "INSERT INTO users (id, login_name, password_hash, status) "
                    "VALUES (:id, :login, :password_hash, 'ACTIVE')"
                ),
                {"id": admin_id, "login": admin_login, "password_hash": password_hash},
            )
            owner.execute(
                text("INSERT INTO user_roles (user_id, role_code) VALUES (:id, 'ADMIN')"), {"id": admin_id}
            )
        yield {
            "worker_ids": worker_ids,
            "worker_logins": worker_logins,
            "client_login": client_login,
            "admin_login": admin_login,
            "user_ids": user_ids,
            "fixed_updated_at": fixed_updated_at,
        }
    finally:
        with migrated_database.begin() as owner:
            for worker_id in worker_ids:
                owner.execute(
                    text("DELETE FROM worker_reputation_aggregates WHERE worker_id = :worker"),
                    {"worker": worker_id},
                )
                owner.execute(text("DELETE FROM workers WHERE id = :worker"), {"worker": worker_id})
            for user_id in user_ids:
                owner.execute(text("DELETE FROM user_roles WHERE user_id = :user"), {"user": user_id})
                owner.execute(text("DELETE FROM users WHERE id = :user"), {"user": user_id})
            client_prefix = f"rep_client_{suffix}%"
            owner.execute(
                text(
                    "DELETE FROM user_roles WHERE user_id IN "
                    "(SELECT id FROM users WHERE login_name LIKE :prefix)"
                ),
                {"prefix": client_prefix},
            )
            owner.execute(text("DELETE FROM users WHERE login_name LIKE :prefix"), {"prefix": client_prefix})


def _login(client: TestClient, login_name: str) -> str:
    response = client.post(
        "/api/v1/auth/login",
        json={"login_name": login_name, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()["access_token"]


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _assert_private(response) -> None:
    assert response.headers["Cache-Control"] == "no-store"
    assert UUID(response.headers["X-Request-ID"]).version == 4


def test_reputation_http_roles_zero_aggregate_auth_and_no_writes(
    api_client: TestClient, actors: dict[str, object], migrated_database: Engine
) -> None:
    worker_ids = actors["worker_ids"]
    worker_logins = actors["worker_logins"]
    assert isinstance(worker_ids, list) and isinstance(worker_logins, tuple)
    worker_id, zero_worker_id = worker_ids

    role_logins = (actors["client_login"], worker_logins[0], actors["admin_login"])
    for login_name in role_logins:
        token = _login(api_client, str(login_name))
        response = api_client.get(f"/api/v1/workers/{worker_id}/reputation", headers=_headers(token))
        assert response.status_code == 200, response.text
        _assert_private(response)
        assert response.json() == {
            "worker_id": str(worker_id),
            "successful_jobs": 7,
            "worker_fault_jobs": 3,
            "success_rate": "0.7000",
            "updated_at": "2026-11-02T01:02:03.000000Z",
        }

    zero_token = _login(api_client, worker_logins[1])
    zero = api_client.get(f"/api/v1/workers/{zero_worker_id}/reputation", headers=_headers(zero_token))
    assert zero.status_code == 200, zero.text
    _assert_private(zero)
    assert zero.json()["successful_jobs"] == zero.json()["worker_fault_jobs"] == 0
    assert zero.json()["success_rate"] is None
    assert zero.json()["updated_at"]

    unknown = uuid4()
    not_found = api_client.get(f"/api/v1/workers/{unknown}/reputation", headers=_headers(zero_token))
    assert not_found.status_code == 404
    _assert_private(not_found)
    assert not_found.json()["error"]["code"] == "WORKER_NOT_FOUND"

    malformed = api_client.get(f"/api/v1/workers/{str(worker_id).upper()}/reputation", headers=_headers(zero_token))
    assert malformed.status_code == 422
    _assert_private(malformed)

    anonymous = api_client.get(f"/api/v1/workers/{worker_id}/reputation")
    assert anonymous.status_code == 401
    _assert_private(anonymous)
    service_token = api_client.get(
        f"/api/v1/workers/{worker_id}/reputation", headers=_headers("opaque-internal-service-token")
    )
    assert service_token.status_code == 401
    _assert_private(service_token)
    expired = AccessTokenCodec(SECRET, clock=lambda: 1_700_000_000_000_000).issue(actors["user_ids"][0]).token
    expired_response = api_client.get(f"/api/v1/workers/{worker_id}/reputation", headers=_headers(expired))
    assert expired_response.status_code == 401
    _assert_private(expired_response)

    before = migrated_database.connect()
    try:
        aggregate_before = before.execute(
            text("SELECT worker_id, successful_jobs, worker_fault_jobs, updated_at "
                 "FROM worker_reputation_aggregates WHERE worker_id IN (:w1, :w2) ORDER BY worker_id"),
            {"w1": worker_id, "w2": zero_worker_id},
        ).all()
    finally:
        before.close()
    rejected_mutation = api_client.post(
        f"/api/v1/workers/{worker_id}/reputation", headers=_headers(zero_token), json={"successful_jobs": 0}
    )
    assert rejected_mutation.status_code == 405
    _assert_private(rejected_mutation)
    with migrated_database.connect() as owner:
        aggregate_after = owner.execute(
            text("SELECT worker_id, successful_jobs, worker_fault_jobs, updated_at "
                 "FROM worker_reputation_aggregates WHERE worker_id IN (:w1, :w2) ORDER BY worker_id"),
            {"w1": worker_id, "w2": zero_worker_id},
        ).all()
    assert aggregate_after == aggregate_before


def test_reputation_refuses_to_expose_worker_without_provisioned_aggregate(
    api_client: TestClient, migrated_database: Engine
) -> None:
    suffix = uuid4().hex
    user_id, worker_id = uuid4(), uuid4()
    login_name = f"rep_unprovisioned_{suffix}"
    password_hash = HASHER.hash_password(PASSWORD)
    with migrated_database.begin() as owner:
        owner.execute(
            text(
                "INSERT INTO users (id, login_name, password_hash, status) "
                "VALUES (:id, :login, :password_hash, 'ACTIVE')"
            ),
            {"id": user_id, "login": login_name, "password_hash": password_hash},
        )
        owner.execute(text("INSERT INTO user_roles (user_id, role_code) VALUES (:id, 'WORKER')"), {"id": user_id})
        owner.execute(
            text("INSERT INTO workers (id, user_id, display_name) VALUES (:id, :user, 'Unprovisioned')"),
            {"id": worker_id, "user": user_id},
        )
    try:
        token = _login(api_client, login_name)
        response = api_client.get(f"/api/v1/workers/{worker_id}/reputation", headers=_headers(token))
        assert response.status_code == 503
        _assert_private(response)
        assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
        with migrated_database.connect() as owner:
            assert owner.execute(
                text("SELECT count(*) FROM worker_reputation_aggregates WHERE worker_id = :worker"),
                {"worker": worker_id},
            ).scalar_one() == 0
    finally:
        with migrated_database.begin() as owner:
            owner.execute(text("DELETE FROM workers WHERE id = :worker"), {"worker": worker_id})
            owner.execute(text("DELETE FROM user_roles WHERE user_id = :user"), {"user": user_id})
            owner.execute(text("DELETE FROM users WHERE id = :user"), {"user": user_id})


def _cleanup_demo_prefix(owner_engine: Engine, prefix: str) -> None:
    with owner_engine.begin() as owner:
        owner.execute(
            text(
                "DELETE FROM worker_reputation_aggregates WHERE worker_id IN ("
                "SELECT w.id FROM workers AS w JOIN users AS u ON u.id = w.user_id "
                "WHERE u.login_name LIKE :prefix)"
            ),
            {"prefix": prefix},
        )
        owner.execute(
            text("DELETE FROM workers WHERE user_id IN (SELECT id FROM users WHERE login_name LIKE :prefix)"),
            {"prefix": prefix},
        )
        owner.execute(
            text("DELETE FROM user_roles WHERE user_id IN (SELECT id FROM users WHERE login_name LIKE :prefix)"),
            {"prefix": prefix},
        )
        owner.execute(text("DELETE FROM users WHERE login_name LIKE :prefix"), {"prefix": prefix})


def test_reputation_reader_rejects_owner_manager_and_owner_set_role_identities(
    migrated_database: Engine,
    manager_engine: Engine,
    owner_set_api_role_engine: Engine,
) -> None:
    with migrated_database.connect() as owner:
        owner_identity = tuple(owner.execute(text("SELECT current_user, session_user")).one())
    assert owner_identity[0] == owner_identity[1]
    assert owner_identity != (API_LOGIN, API_LOGIN)

    with manager_engine.connect() as manager:
        assert tuple(manager.execute(text("SELECT current_user, session_user")).one()) == (
            MANAGER_LOGIN,
            MANAGER_LOGIN,
        )

    with owner_set_api_role_engine.connect() as simulated_api:
        assert tuple(simulated_api.execute(text("SELECT current_user, session_user")).one()) == (
            API_LOGIN,
            owner_identity[1],
        )

    for engine in (migrated_database, manager_engine, owner_set_api_role_engine):
        reader = PostgresWorkerReputationReader(sessionmaker(bind=engine))
        with pytest.raises(WorkerReputationUnavailable):
            reader.get(uuid4())
        assert engine.pool.checkedout() == 0


def test_demo_worker_aggregate_is_created_and_rolled_back_with_its_account(
    migrated_database: Engine,
) -> None:
    suffix = uuid4().hex
    worker_login = f"rep_provision_{suffix}_worker"
    client_login = f"rep_provision_{suffix}_client"
    worker_hash = HASHER.hash_password(PASSWORD)
    connection = migrated_database.connect()
    transaction = connection.begin()
    try:
        worker_user_id, _ = _insert_demo_accounts(
            connection,
            worker_login=worker_login,
            worker_hash=worker_hash,
            worker_name="Atomic Reputation Worker",
            client_login=client_login,
            client_hash=worker_hash,
        )
        worker_id = connection.execute(
            text("SELECT id FROM workers WHERE user_id = :user"), {"user": worker_user_id}
        ).scalar_one()
        aggregate = connection.execute(
            text(
                "SELECT successful_jobs, worker_fault_jobs, updated_at "
                "FROM worker_reputation_aggregates WHERE worker_id = :worker"
            ),
            {"worker": worker_id},
        ).one()
        assert (aggregate.successful_jobs, aggregate.worker_fault_jobs) == (0, 0)
        assert aggregate.updated_at is not None
        transaction.rollback()
    finally:
        if transaction.is_active:
            transaction.rollback()
        connection.close()

    with migrated_database.connect() as owner:
        assert owner.execute(
            text("SELECT count(*) FROM users WHERE login_name IN (:worker, :client)"),
            {"worker": worker_login, "client": client_login},
        ).scalar_one() == 0
        assert owner.execute(
            text("SELECT count(*) FROM workers WHERE id = :worker"), {"worker": worker_id}
        ).scalar_one() == 0
        assert owner.execute(
            text("SELECT count(*) FROM worker_reputation_aggregates WHERE worker_id = :worker"),
            {"worker": worker_id},
        ).scalar_one() == 0


def test_demo_worker_provisioning_never_backfills_or_resets_existing_aggregate(
    migrated_database: Engine,
) -> None:
    suffix = uuid4().hex
    prefix = f"rep_provision_{suffix}_%"
    unprovisioned_login = f"rep_provision_{suffix}_unprovisioned"
    existing_login = f"rep_provision_{suffix}_existing"
    password_hash = HASHER.hash_password(PASSWORD)
    unprovisioned_user_id, unprovisioned_worker_id = uuid4(), uuid4()
    fixed_updated_at = datetime(2026, 11, 5, 6, 7, 8, tzinfo=UTC)

    try:
        with migrated_database.begin() as owner:
            owner.execute(
                text(
                    "INSERT INTO users (id, login_name, password_hash, status) "
                    "VALUES (:id, :login, :password_hash, 'ACTIVE')"
                ),
                {"id": unprovisioned_user_id, "login": unprovisioned_login, "password_hash": password_hash},
            )
            owner.execute(
                text("INSERT INTO user_roles (user_id, role_code) VALUES (:id, 'WORKER')"),
                {"id": unprovisioned_user_id},
            )
            owner.execute(
                text("INSERT INTO workers (id, user_id, display_name) VALUES (:id, :user, 'Existing Worker')"),
                {"id": unprovisioned_worker_id, "user": unprovisioned_user_id},
            )

            _insert_demo_accounts(
                owner,
                worker_login=existing_login,
                worker_hash=password_hash,
                worker_name="Existing Provisioned Worker",
                client_login=f"rep_provision_{suffix}_client",
                client_hash=password_hash,
            )
            existing_worker_id = owner.execute(
                text("SELECT id FROM workers WHERE user_id = (SELECT id FROM users WHERE login_name = :login)"),
                {"login": existing_login},
            ).scalar_one()
            owner.execute(text("SET LOCAL session_replication_role = replica"))
            owner.execute(
                text(
                    "UPDATE worker_reputation_aggregates SET successful_jobs = 13, "
                    "worker_fault_jobs = 5, updated_at = :updated_at WHERE worker_id = :worker"
                ),
                {"worker": existing_worker_id, "updated_at": fixed_updated_at},
            )
            owner.execute(text("SET LOCAL session_replication_role = origin"))

        for worker_login, client_suffix in (
            (unprovisioned_login, "unprovisioned-retry"),
            (existing_login, "existing-retry"),
        ):
            with pytest.raises(ValueError, match="one or more login names already exist"):
                with migrated_database.begin() as owner:
                    _insert_demo_accounts(
                        owner,
                        worker_login=worker_login,
                        worker_hash=password_hash,
                        worker_name="Must Not Replace Existing Worker",
                        client_login=f"rep_provision_{suffix}_{client_suffix}",
                        client_hash=password_hash,
                    )

        with migrated_database.connect() as owner:
            assert owner.execute(
                text("SELECT count(*) FROM worker_reputation_aggregates WHERE worker_id = :worker"),
                {"worker": unprovisioned_worker_id},
            ).scalar_one() == 0
            aggregate_after = owner.execute(
                text(
                    "SELECT successful_jobs, worker_fault_jobs, updated_at "
                    "FROM worker_reputation_aggregates WHERE worker_id = :worker"
                ),
                {"worker": existing_worker_id},
            ).one()
        assert aggregate_after == (13, 5, fixed_updated_at)
    finally:
        _cleanup_demo_prefix(migrated_database, prefix)
