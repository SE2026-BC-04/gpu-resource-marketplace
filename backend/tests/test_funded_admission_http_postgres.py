"""Native disposable-PostgreSQL HTTP composition tests for funded admission.

The public route is included only in a test-created app. These tests require
the guarded disposable PostgreSQL cluster and exercise FastAPI's real
``run_in_threadpool`` path through ``TestClient``.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.api.app import create_app
from gpu_marketplace.api.funded_admission import create_funded_admission_router
from gpu_marketplace.common.config import Settings
from gpu_marketplace.escrow_intents.admission_consumer import AdmissionConsumer
from gpu_marketplace.escrow_intents.ports import IntentStoreUnavailable
from gpu_marketplace.identity.tokens import AccessTokenCodec
from gpu_marketplace.repositories.escrow_admission import PostgresIntentAdmission
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, PostgresUnitOfWork
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_escrow_admission_postgres import (
    ACTION_DIGEST,
    ACTION_ID,
    BOUND_TOPIC,
    _chain_block,
    _chain_event,
    admission,
    candidate,
    counts,
    database,
    decision,
    funded_intent,
    logins,
    market,
    owner,
    seed_escrow,
    shipped,
    store,
    terms,
    unit,
)
from test_escrow_intent_store_postgres import _LostAfterCommit
from test_schema_constraints import add_user

JWT_SECRET = "native-funded-admission-http-jwt-secret-32-bytes"
LISTING_SECRET = "native-funded-admission-listing-cursor-secret-32-bytes"
JOBS_SECRET = "native-funded-admission-jobs-cursor-secret-32-bytes"


def _compose_test_app(logins, consumer: AdmissionConsumer) -> tuple[FastAPI, AccessTokenCodec]:  # noqa: ANN001
    """Use real gpm_api_app sessions; mount the route only in this test app."""
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    api_sessions = sessionmaker(engine)
    settings = Settings(
        _env_file=None,
        jwt_secret=JWT_SECRET,
        listing_cursor_secret=LISTING_SECRET,
        jobs_cursor_secret=JOBS_SECRET,
    )
    app = create_app(
        settings,
        database_probe=lambda: True,
        account_sessions=api_sessions,
    )
    app.include_router(
        create_funded_admission_router(
            consumer=consumer,
            jobs=app.state.jobs_read_service,
            principal_provider=app.state.require_authenticated_principal,
        )
    )
    return app, AccessTokenCodec(JWT_SECRET.encode("utf-8"))


def _bearer(codec: AccessTokenCodec, user_id: UUID) -> dict[str, str]:
    return {"Authorization": "Bearer " + codec.issue(user_id).token}


def _project_bound(owner: Engine, intent_id: UUID, value) -> None:  # noqa: ANN001
    """Advance only disposable Indexer/relay projections after the first refusal."""
    stream = value.deployment
    with owner.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        _chain_block(connection, stream, 12)
        binding = _chain_event(
            connection,
            stream,
            12,
            [BOUND_TOPIC, value.escrow_id, ACTION_ID],
            action=(ACTION_ID, ACTION_DIGEST),
        )
        escrow_update = connection.execute(
            text(
                "UPDATE chain_escrows SET state = 2, binding_tx_hash = :tx, binding_log_index = 0, "
                "version = version + 1 WHERE escrow_id = :escrow"
            ),
            {"tx": binding, "escrow": value.escrow_id},
        )
        action_update = connection.execute(
            text(
                "UPDATE chain_actions SET state = 'SUCCEEDED', close_block_number = 12, "
                "close_block_hash = :block_hash, close_digest = :close_digest, event_tx_hash = :tx, "
                "event_log_index = 0 WHERE obligation_id = :intent AND business_id = :escrow AND kind = 'BIND'"
            ),
            {
                "block_hash": (12).to_bytes(32, "big"),
                "close_digest": b"\x05" * 32,
                "tx": binding,
                "intent": intent_id,
                "escrow": value.escrow_id,
            },
        )
        checkpoint_update = connection.execute(
            text(
                "UPDATE indexer_checkpoints SET block_number = 12, block_hash = :block_hash "
                "WHERE chain_id = :chain AND contract = :contract AND deployment_id = :deployment"
            ),
            {
                "block_hash": (12).to_bytes(32, "big"),
                "chain": stream.chain_id,
                "contract": stream.contract,
                "deployment": stream.deployment_id,
            },
        )
    assert escrow_update.rowcount == action_update.rowcount == checkpoint_update.rowcount == 1


def test_native_http_shipped_acl_refuses_provider_stale_without_creating_job(
    shipped: Engine,
    store,
    unit: PostgresUnitOfWork,
    market: tuple[UUID, UUID],
    logins,
) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(shipped, terms())
    consumer = AdmissionConsumer(
        store=store,
        admission=PostgresIntentAdmission(unit),
    )
    app, codec = _compose_test_app(logins, consumer)

    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/escrow-intents/{intent_id}/admit",
            headers=_bearer(codec, market[0]),
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PROVIDER_STALE"
    assert "job" not in response.json()
    assert decision(shipped, intent_id) == ("PENDING", None, False)
    assert counts(shipped) == {
        "jobs": 0,
        "simulation_references": 0,
        "allocations": 0,
        "chain_actions": 0,
    }


def test_native_http_candidate_config_supports_owner_isolation_and_replay(
    candidate: Engine,
    store,
    admission,
    market: tuple[UUID, UUID],
    logins,
) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    with candidate.begin() as connection:
        foreign_client_id = UUID(add_user(connection, "CLIENT"))
    consumer = AdmissionConsumer(store=store, admission=admission)
    app, codec = _compose_test_app(logins, consumer)
    path = f"/api/v1/escrow-intents/{intent_id}/admit"

    with TestClient(app) as client:
        foreign = client.post(path, headers=_bearer(codec, foreign_client_id))
        assert foreign.status_code == 404
        assert foreign.json()["error"]["code"] == "INTENT_NOT_FOUND"
        assert decision(candidate, intent_id) == ("PENDING", None, False)
        assert counts(candidate)["jobs"] == 0

        created = client.post(path, headers=_bearer(codec, market[0]))
        replayed = client.post(path, headers=_bearer(codec, market[0]))

    assert created.status_code == 201
    assert created.json()["admission_disposition"] == "ADMITTED"
    assert created.headers["location"] == f"/api/v1/jobs/{created.json()['job']['id']}"
    assert replayed.status_code == 200
    assert replayed.json()["admission_disposition"] == "ALREADY_ADMITTED"
    assert replayed.json()["job"] == created.json()["job"]
    assert replayed.headers["location"] == created.headers["location"]
    assert decision(candidate, intent_id) == (
        "ADMITTED",
        UUID(created.json()["job"]["id"]),
        True,
    )
    assert counts(candidate) == {
        "jobs": 1,
        "simulation_references": 1,
        "allocations": 0,
        "chain_actions": 0,
    }


def test_native_http_concurrent_replay_returns_one_created_and_one_existing_job(
    candidate: Engine,
    store,
    admission,
    market: tuple[UUID, UUID],
    logins,
) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    consumer = AdmissionConsumer(store=store, admission=admission)
    app_a, codec_a = _compose_test_app(logins, consumer)
    app_b, codec_b = _compose_test_app(logins, consumer)
    barrier = Barrier(2)

    def post(app: FastAPI, codec: AccessTokenCodec):
        with TestClient(app) as client:
            barrier.wait(timeout=10)
            return client.post(
                f"/api/v1/escrow-intents/{intent_id}/admit",
                headers=_bearer(codec, market[0]),
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(post, app_a, codec_a)
        second_future = executor.submit(post, app_b, codec_b)
        responses = [first_future.result(timeout=30), second_future.result(timeout=30)]

    assert sorted(response.status_code for response in responses) == [200, 201]
    assert sorted(response.json()["admission_disposition"] for response in responses) == [
        "ADMITTED",
        "ALREADY_ADMITTED",
    ]
    assert len({response.json()["job"]["id"] for response in responses}) == 1
    assert all(response.headers["location"].endswith(responses[0].json()["job"]["id"]) for response in responses)
    assert counts(candidate)["jobs"] == 1


def test_native_http_finality_refusal_can_retry_same_intent_after_bound(
    candidate: Engine,
    store,
    admission,
    market: tuple[UUID, UUID],
    logins,
) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    quote_terms = terms()
    seed_escrow(candidate, quote_terms, state=1)
    consumer = AdmissionConsumer(store=store, admission=admission)
    app, codec = _compose_test_app(logins, consumer)
    path = f"/api/v1/escrow-intents/{intent_id}/admit"

    with TestClient(app) as client:
        refused = client.post(path, headers=_bearer(codec, market[0]))
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "ESCROW_NOT_FINALIZED"
        assert "job" not in refused.json()
        assert decision(candidate, intent_id) == ("PENDING", None, False)
        assert counts(candidate)["jobs"] == 0

        _project_bound(candidate, intent_id, quote_terms)
        retried = client.post(path, headers=_bearer(codec, market[0]))

    assert retried.status_code == 201
    assert retried.json()["admission_disposition"] == "ADMITTED"
    assert decision(candidate, intent_id) == (
        "ADMITTED",
        UUID(retried.json()["job"]["id"]),
        True,
    )
    assert counts(candidate)["jobs"] == 1


def test_native_http_unknown_commit_readback_returns_confirmed_existing_job(
    candidate: Engine,
    store,
    market: tuple[UUID, UUID],
    logins,
) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    lost_engine = logins.track(create_engine(logins.url(API_LOGIN)))
    lost_unit = _LostAfterCommit(
        sessionmaker(lost_engine),
        identity=API_IDENTITY,
        lock_timeout_ms=5000,
        statement_timeout_ms=5000,
    )
    consumer = AdmissionConsumer(
        store=store,
        admission=PostgresIntentAdmission(lost_unit),
    )
    app, codec = _compose_test_app(logins, consumer)

    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/escrow-intents/{intent_id}/admit",
            headers=_bearer(codec, market[0]),
        )

    assert response.status_code == 200
    assert response.json()["admission_disposition"] == "ALREADY_ADMITTED"
    assert response.headers["location"] == f"/api/v1/jobs/{response.json()['job']['id']}"
    assert decision(candidate, intent_id) == (
        "ADMITTED",
        UUID(response.json()["job"]["id"]),
        True,
    )
    assert counts(candidate)["jobs"] == 1


def test_native_http_unresolved_unknown_commit_readback_returns_503_then_replays(
    candidate: Engine,
    store,
    admission,
    market: tuple[UUID, UUID],
    logins,
) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())

    class FailSecondRead:
        def __init__(self) -> None:
            self.calls = 0

        def read_intent(self, **kwargs):  # noqa: ANN003, ANN201
            self.calls += 1
            if self.calls == 2:
                raise IntentStoreUnavailable("injected readback outage")
            return store.read_intent(**kwargs)

    lost_engine = logins.track(create_engine(logins.url(API_LOGIN)))
    lost_unit = _LostAfterCommit(
        sessionmaker(lost_engine),
        identity=API_IDENTITY,
        lock_timeout_ms=5000,
        statement_timeout_ms=5000,
    )
    uncertain_consumer = AdmissionConsumer(
        store=FailSecondRead(),
        admission=PostgresIntentAdmission(lost_unit),  # type: ignore[arg-type]
    )
    uncertain_app, uncertain_codec = _compose_test_app(logins, uncertain_consumer)
    recovery_app, recovery_codec = _compose_test_app(
        logins,
        AdmissionConsumer(store=store, admission=admission),
    )
    path = f"/api/v1/escrow-intents/{intent_id}/admit"

    with TestClient(uncertain_app) as client:
        unresolved = client.post(path, headers=_bearer(uncertain_codec, market[0]))
    with TestClient(recovery_app) as client:
        replay = client.post(path, headers=_bearer(recovery_codec, market[0]))

    assert unresolved.status_code == 503
    assert unresolved.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "injected readback outage" not in unresolved.text
    assert "job" not in unresolved.json()
    assert replay.status_code == 200
    assert replay.json()["admission_disposition"] == "ALREADY_ADMITTED"
    assert decision(candidate, intent_id) == (
        "ADMITTED",
        UUID(replay.json()["job"]["id"]),
        True,
    )
    assert counts(candidate)["jobs"] == 1
