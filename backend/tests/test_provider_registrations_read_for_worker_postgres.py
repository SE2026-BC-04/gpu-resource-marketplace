"""B04B-P reads for the provider service: ``read_for_worker`` and ``read_no_event_close`` under the real Manager login.

Both reads use only the columns ``0025`` already grants (no migration, no new grant). The relay's close of an action is
written by the owner connection as a fixture (``close_action`` of the HANDOFF-04 tests), not by the relay, so these tests
prove the store's read of stored evidence, not the relay's writer.

Written, not verified: CI is the test run.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.repositories.provider_registrations import (
    ClosedNoEventEvidence,
    PostgresProviderPreparationStore,
    ProviderKind,
    ProviderRecord,
)
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork
from test_provider_registrations_handoff04_postgres import KINDS, close_action
from test_provider_registrations_postgres import (  # noqa: F401 - fixtures
    CHAIN,
    DEPLOYMENT,
    REGISTRY,
    Scene,
    api_engine,
    database,
    h,
    manager_engine,
    registered,
    scene,
)
from test_rollout_readiness_postgres import logins, owner  # noqa: F401 - fixtures
from test_schema_constraints import add_worker

STREAM_KEY = DeploymentKey(CHAIN, REGISTRY, DEPLOYMENT)


@pytest.fixture
def store(manager_engine: Engine) -> PostgresProviderPreparationStore:
    return PostgresProviderPreparationStore(
        PostgresUnitOfWork(
            sessionmaker(manager_engine), identity=MANAGER_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000
        )
    )


def test_read_for_worker_returns_the_workers_registration_and_its_reference(
    registered: Scene, store: PostgresProviderPreparationStore
) -> None:
    record = store.read_for_worker(STREAM_KEY, UUID(registered.worker_id))
    assert isinstance(record, ProviderRecord)
    assert record.provider_ref == registered.ref
    assert record.state == store.read(STREAM_KEY, registered.ref)
    assert record.state.chain_version == 1 and record.state.chain_active and record.state.pending is None


def test_read_for_worker_shows_a_pending_intent(registered: Scene, store: PostgresProviderPreparationStore) -> None:
    action_id, digest = registered.prepare("UPDATE")
    record = store.read_for_worker(STREAM_KEY, UUID(registered.worker_id))
    assert record is not None and record.state.pending is not None
    assert record.state.pending.kind is ProviderKind.UPDATE
    assert (record.state.pending.action_id, record.state.pending.action_digest) == (action_id, digest)


def test_read_for_worker_is_none_for_a_worker_without_a_registration(
    registered: Scene, store: PostgresProviderPreparationStore
) -> None:
    with registered.owner.begin() as connection:
        _, other_worker = add_worker(connection)
    assert store.read_for_worker(STREAM_KEY, UUID(other_worker)) is None
    assert store.read_for_worker(STREAM_KEY, uuid4()) is None


def test_read_for_worker_is_per_stream(registered: Scene, store: PostgresProviderPreparationStore) -> None:
    other = DeploymentKey(CHAIN, REGISTRY, h(0x51DE))
    assert store.read_for_worker(other, UUID(registered.worker_id)) is None


@pytest.mark.parametrize("kind", KINDS)
def test_a_no_event_close_is_read_back_from_the_stored_action_row(
    registered: Scene, store: PostgresProviderPreparationStore, kind: str
) -> None:
    if kind == "REACTIVATE":
        registered.prepare("DEACTIVATE")
        registered.apply()
    action_id, digest = registered.prepare(kind)
    close_action(registered, action_id)
    evidence = store.read_no_event_close(
        row_id=UUID(registered.row_id), stream=STREAM_KEY, action_id=action_id, action_digest=digest
    )
    assert isinstance(evidence, ClosedNoEventEvidence)
    assert evidence.kind is ProviderKind(kind) and evidence.worker_id == UUID(registered.worker_id)
    assert (evidence.action_id, evidence.action_digest, evidence.row_id) == (action_id, digest, UUID(registered.row_id))


def test_an_open_action_is_not_evidence(registered: Scene, store: PostgresProviderPreparationStore) -> None:
    action_id, digest = registered.prepare("UPDATE")
    assert (
        store.read_no_event_close(
            row_id=UUID(registered.row_id), stream=STREAM_KEY, action_id=action_id, action_digest=digest
        )
        is None
    )


def test_a_conflict_close_is_not_evidence(registered: Scene, store: PostgresProviderPreparationStore) -> None:
    action_id, digest = registered.prepare("UPDATE")
    close_action(registered, action_id, state="CONFLICT")
    assert (
        store.read_no_event_close(
            row_id=UUID(registered.row_id), stream=STREAM_KEY, action_id=action_id, action_digest=digest
        )
        is None
    )


def test_evidence_needs_the_exact_action_digest_row_and_stream(
    registered: Scene, store: PostgresProviderPreparationStore
) -> None:
    action_id, digest = registered.prepare("UPDATE")
    close_action(registered, action_id)
    row = UUID(registered.row_id)
    assert store.read_no_event_close(row_id=row, stream=STREAM_KEY, action_id=action_id, action_digest=h(0xBAD)) is None
    assert store.read_no_event_close(row_id=row, stream=STREAM_KEY, action_id=h(0xBAD), action_digest=digest) is None
    assert store.read_no_event_close(row_id=uuid4(), stream=STREAM_KEY, action_id=action_id, action_digest=digest) is None
    other = DeploymentKey(CHAIN, REGISTRY, h(0x51DE))
    assert store.read_no_event_close(row_id=row, stream=other, action_id=action_id, action_digest=digest) is None


def test_a_register_has_no_no_event_evidence(scene: Scene, store: PostgresProviderPreparationStore) -> None:
    action_id, digest = scene.register()
    close_action(scene, action_id, state="CONFLICT")
    assert (
        store.read_no_event_close(
            row_id=UUID(scene.row_id), stream=STREAM_KEY, action_id=action_id, action_digest=digest
        )
        is None
    )


def test_a_cleared_intent_is_no_longer_evidence(registered: Scene, store: PostgresProviderPreparationStore) -> None:
    from test_provider_registrations_handoff04_postgres import clear_as_manager

    action_id, digest = registered.prepare("UPDATE")
    close_action(registered, action_id)
    clear_as_manager(registered)
    assert (
        store.read_no_event_close(
            row_id=UUID(registered.row_id), stream=STREAM_KEY, action_id=action_id, action_digest=digest
        )
        is None
    )
