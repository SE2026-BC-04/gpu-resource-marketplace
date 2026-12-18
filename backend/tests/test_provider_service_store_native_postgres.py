"""The provider service over TV2's real store, relay enqueue and Worker hold read, under the real Manager login.

Needs migration ``0029_provider_quarantine_guard`` (#324, merged; on main 24a9ddcc).
The Worker directory and the binding reader are DISPOSABLE values of the scene (neither has a Manager adapter here); the Indexer's projection and the relay's close are
owner-written fixtures. So this proves the service against the store's SQL, guards and grants, not the composed system.
"""

# ruff: noqa: F811 - pytest fixtures are imported by name and then requested as parameters

from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker
from test_chain_relay_postgres import _LostAfterCommit, _LostWithRollback
from test_provider_registrations_handoff04_postgres import close_action
from test_provider_registrations_postgres import (  # noqa: F401 - fixtures are used by name
    CHAIN,
    DEPLOYMENT,
    MANAGER,
    REGISTRY,
    WALLET,
    Scene,
    api_engine,
    database,
    manager_engine,
    scene,
)
from test_rollout_readiness_postgres import logins, owner  # noqa: F401 - fixtures

from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.providers.service import (
    ProviderRegistrationService,
    ProviderServiceError,
    lawful_no_event_close,
)
from gpu_marketplace.repositories.chain_relay import enqueue_action
from gpu_marketplace.repositories.provider_registrations import (
    PostgresProviderPreparationStore,
    ProviderStoreUnavailable,
)
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork
from gpu_marketplace.repositories.worker_fence import worker_is_held

STREAM_KEY = DeploymentKey(CHAIN, REGISTRY, DEPLOYMENT)


@pytest.fixture
def store(manager_engine: Engine) -> PostgresProviderPreparationStore:
    return PostgresProviderPreparationStore(
        PostgresUnitOfWork(
            sessionmaker(manager_engine), identity=MANAGER_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000
        )
    )


class SceneDirectory:
    """The scene's one Worker account and its ACTIVE binding."""

    def __init__(self, scene: Scene) -> None:
        self.scene = scene

    def find_worker_id(self, user_id: UUID) -> UUID | None:
        return UUID(self.scene.worker_id) if user_id == UUID(self.scene.user_id) else None

    def read_binding(self, user_id: UUID, chain_id: int) -> CurrentBinding | None:
        return CurrentBinding(UUID(self.scene.binding_id), WALLET, self.scene.binding_version)


@pytest.fixture
def service(scene: Scene, store: PostgresProviderPreparationStore) -> ProviderRegistrationService:
    directory = SceneDirectory(scene)
    return ProviderRegistrationService(
        STREAM_KEY,
        workers=directory,
        bindings=directory,
        authority=store,
        worker_is_held=worker_is_held,
        enqueue_action=enqueue_action,
    )


def principal(scene: Scene) -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(UUID(scene.user_id), "WORKER")


def action_count(scene: Scene) -> int:
    with scene.owner.connect() as connection:
        return connection.execute(text("SELECT count(*) FROM chain_actions")).scalar_one()


def refused(code: str, call) -> None:
    with pytest.raises(ProviderServiceError) as error:
        call()
    assert error.value.code == code


def register(scene: Scene, service: ProviderRegistrationService) -> None:
    accepted = service.register(principal(scene))
    scene.row_id, scene.ref = str(accepted.row_id), accepted.provider_ref


def evidence_of(scene: Scene, store: PostgresProviderPreparationStore):
    record = store.read_for_worker(STREAM_KEY, UUID(scene.worker_id))
    pending = record.state.pending
    evidence = store.read_no_event_close(
        row_id=record.state.row_id,
        stream=STREAM_KEY,
        action_id=pending.action_id,
        action_digest=pending.action_digest,
    )
    return record.state.row_id, pending, evidence


def test_register_then_change_over_the_real_store(
    scene: Scene, service: ProviderRegistrationService, store: PostgresProviderPreparationStore
) -> None:
    register(scene, service)
    record = store.read_for_worker(STREAM_KEY, UUID(scene.worker_id))
    assert record.provider_ref == scene.ref and record.state.pending.kind == "REGISTER"
    refused("ALREADY_REGISTERED", lambda: service.register(principal(scene)))
    refused("PENDING_ACTION", lambda: service.update(principal(scene), expected_version=1))
    assert action_count(scene) == 1

    scene.apply()
    refused("STALE_VERSION", lambda: service.deactivate(principal(scene), expected_version=2))
    service.deactivate(principal(scene), expected_version=1)
    scene.apply()
    service.reactivate(principal(scene), expected_version=2)
    scene.apply()
    service.update(principal(scene), expected_version=3)
    assert store.read_for_worker(STREAM_KEY, UUID(scene.worker_id)).state.pending.kind == "UPDATE"
    assert action_count(scene) == 4


def test_a_pending_registration_has_no_lawful_close(
    scene: Scene, service: ProviderRegistrationService, store: PostgresProviderPreparationStore
) -> None:
    register(scene, service)
    action_id = store.read_for_worker(STREAM_KEY, UUID(scene.worker_id)).state.pending.action_id
    with pytest.raises(DBAPIError) as caught:  # 0022: this close code is not one a registration can take
        close_action(scene, action_id)
    assert caught.value.orig.diag.constraint_name == "trg_chain_actions_guard", caught.value.orig
    row_id, pending, evidence = evidence_of(scene, store)
    assert (
        evidence is None
        and lawful_no_event_close(STREAM_KEY, row_id, pending, evidence, worker_id=UUID(scene.worker_id)) is False
    )


@pytest.mark.parametrize("quarantine", [None, "TEST_QUARANTINE"])
def test_only_an_unquarantined_close_is_evidence_and_the_record_stays_pending(
    scene: Scene,
    service: ProviderRegistrationService,
    store: PostgresProviderPreparationStore,
    quarantine: str | None,
) -> None:
    register(scene, service)
    scene.apply()
    service.update(principal(scene), expected_version=1)
    action_id = store.read_for_worker(STREAM_KEY, UUID(scene.worker_id)).state.pending.action_id
    close_action(scene, action_id, quarantine=quarantine)

    row_id, pending, evidence = evidence_of(scene, store)
    assert lawful_no_event_close(STREAM_KEY, row_id, pending, evidence, worker_id=UUID(scene.worker_id)) is (
        quarantine is None
    )
    other = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")  # evidence read for this row is not another Worker's
    assert lawful_no_event_close(STREAM_KEY, row_id, pending, evidence, worker_id=other) is False
    refused("PENDING_ACTION", lambda: service.update(principal(scene), expected_version=1))  # no clear is wired


def test_without_the_quarantine_grant_the_evidence_read_fails_closed(
    scene: Scene, service: ProviderRegistrationService, store: PostgresProviderPreparationStore
) -> None:
    register(scene, service)
    scene.apply()
    service.update(principal(scene), expected_version=1)
    action_id = store.read_for_worker(STREAM_KEY, UUID(scene.worker_id)).state.pending.action_id
    close_action(scene, action_id)
    with scene.owner.begin() as connection:
        connection.execute(text(f"REVOKE SELECT (quarantine_reason) ON public.chain_actions FROM {MANAGER}"))
    try:
        with pytest.raises(ProviderStoreUnavailable):
            evidence_of(scene, store)
    finally:
        with scene.owner.begin() as connection:
            connection.execute(text(f"GRANT SELECT (quarantine_reason) ON public.chain_actions TO {MANAGER}"))


@pytest.mark.parametrize("unit_class", (_LostAfterCommit, _LostWithRollback), ids=("committed", "rolled-back"))
def test_an_unknown_commit_is_read_back_from_the_real_store(
    scene: Scene, store: PostgresProviderPreparationStore, manager_engine: Engine, unit_class
) -> None:
    """The unknown answer is simulated in the unit of work, not by a network fault."""
    directory = SceneDirectory(scene)
    lost = PostgresProviderPreparationStore(
        unit_class(
            sessionmaker(manager_engine), identity=MANAGER_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000
        )
    )

    def service_over(authority: PostgresProviderPreparationStore) -> ProviderRegistrationService:
        return ProviderRegistrationService(
            STREAM_KEY,
            workers=directory,
            bindings=directory,
            authority=authority,
            worker_is_held=worker_is_held,
            enqueue_action=enqueue_action,
        )

    register(scene, service_over(store))
    scene.apply()
    update = lambda: service_over(lost).update(principal(scene), expected_version=1)

    if unit_class is _LostAfterCommit:
        accepted = update()
        pending = store.read_for_worker(STREAM_KEY, UUID(scene.worker_id)).state.pending
        assert pending.action_id == accepted.action_id and pending.kind == "UPDATE"
        refused("PENDING_ACTION", lambda: service_over(store).update(principal(scene), expected_version=1))
        assert action_count(scene) == 2  # the registration and this one: the replay mints nothing
    else:
        refused("OUTCOME_UNKNOWN", update)
        assert store.read_for_worker(STREAM_KEY, UUID(scene.worker_id)).state.pending is None
        assert action_count(scene) == 1
