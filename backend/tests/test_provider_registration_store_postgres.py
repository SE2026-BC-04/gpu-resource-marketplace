"""B04B-P adapter tests for ``PostgresProviderPreparationStore`` under the real Manager login (PROPOSED).

The relay action, the registry events and the Indexer observation are disposable fixtures written by ``Scene``; they are
not integrated evidence from TV1/Agent C or TV3. The Indexer adapter (``PostgresProviderProjection``) needs the
``gpm_indexer_app`` login, which does not exist yet: NOT_RUN, never PASS.

Written, not verified: CI is the test run.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.repositories.provider_registrations import (
    NotVerified,
    NotVerifiedReason,
    PendingIntent,
    PostgresProviderPreparationStore,
    ProviderKind,
    ProviderRefused,
    ProviderStoreUnavailable,
    VerifiedProviderObligation,
)
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork, Transaction
from test_provider_registrations_postgres import (  # noqa: F401 - fixtures
    CHAIN,
    DEPLOYMENT,
    REGISTRY,
    WALLET,
    Scene,
    fence_sql,
    api_engine,
    database,
    h,
    manager_engine,
    registered,
    scene,
)
from test_schema_constraints import add_worker
from test_rollout_readiness_postgres import Logins, logins, owner, rolled_out, script  # noqa: F401

STREAM_KEY = DeploymentKey(CHAIN, REGISTRY, DEPLOYMENT)


@pytest.fixture
def store(manager_engine: Engine) -> PostgresProviderPreparationStore:
    return PostgresProviderPreparationStore(
        PostgresUnitOfWork(
            sessionmaker(manager_engine), identity=MANAGER_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000
        )
    )


def enqueue_for(
    scene: Scene, kind: str, action_id: bytes, digest: bytes, *, fail: bool = False, obligation: str | None = None
):  # noqa: ANN201
    """A relay action as the Manager may write it (fixture values; the TV3 builder vectors are not integrated)."""

    def enqueue(tx: Transaction) -> None:
        tx.execute(
            text(
                "INSERT INTO chain_actions (id, chain_id, target_contract, deployment_id, action_id, kind, selector,"
                " calldata, expected_digest, business_id, obligation_id) VALUES (:id, :chain, :contract, :deployment,"
                " :action, :kind, :selector, :calldata, :digest, :business, :obligation)"
            ),
            {
                "id": str(uuid4()),
                "chain": CHAIN,
                "contract": REGISTRY,
                "deployment": DEPLOYMENT,
                "action": action_id,
                "kind": f"{kind}_PROVIDER",
                "selector": b"\x01\x02\x03\x04",
                "calldata": b"\x01\x02\x03\x04" + h(1),
                "digest": digest,
                "business": scene.ref,
                "obligation": obligation or scene.row_id,
            },
        )
        if fail:
            raise RuntimeError("enqueue failed after the action was written")

    return enqueue


def register_intent(scene: Scene, action_id: bytes, digest: bytes) -> PendingIntent:
    return PendingIntent(
        ProviderKind.REGISTER, action_id, digest, 0, UUID(scene.binding_id), scene.binding_version, WALLET
    )


def test_prepare_writes_the_action_and_the_pending_intent_in_one_transaction(
    scene: Scene, store: PostgresProviderPreparationStore
) -> None:
    action_id, digest = h(0xA1), h(0xD1)
    state = store.prepare(
        STREAM_KEY,
        row_id=UUID(scene.row_id),
        worker_id=UUID(scene.worker_id),
        provider_ref=scene.ref,
        intent=register_intent(scene, action_id, digest),
        enqueue=enqueue_for(scene, "REGISTER", action_id, digest),
    )
    assert state.pending is not None and state.pending.action_id == action_id and state.chain_version == 0
    with scene.owner.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM chain_actions")).scalar_one() == 1
    assert store.read(STREAM_KEY, scene.ref) == state


def test_an_update_is_refused_when_the_provider_reference_belongs_to_another_registration(
    registered: Scene, store: PostgresProviderPreparationStore
) -> None:
    """Row A's id and Worker with row B's reference must not commit an intent on A and then describe B (Codex P2)."""
    with registered.owner.begin() as connection:
        user_b, worker_b = add_worker(connection)
        binding_b, version_b = registered.bind(connection, b"\x55" * 20, user_id=user_b)
    row_b, ref_b = uuid4(), h(0xB2F)
    store.prepare(
        STREAM_KEY,
        row_id=row_b,
        worker_id=UUID(worker_b),
        provider_ref=ref_b,
        intent=PendingIntent(ProviderKind.REGISTER, h(0xA9), h(0xD9), 0, UUID(binding_b), version_b, b"\x55" * 20),
        enqueue=enqueue_for(registered, "REGISTER", h(0xA9), h(0xD9), obligation=str(row_b)),
    )

    def snapshot() -> tuple[list[object], int]:
        with registered.owner.connect() as connection:
            rows = connection.execute(text("SELECT * FROM provider_registrations ORDER BY id")).all()
            actions = connection.execute(text("SELECT count(*) FROM chain_actions")).scalar_one()
        return [tuple(row) for row in rows], actions

    before = snapshot()
    update = PendingIntent(
        ProviderKind.UPDATE, h(0xAA), h(0xDA), 1, UUID(registered.binding_id), registered.binding_version, WALLET
    )
    with pytest.raises((ProviderStoreUnavailable, ProviderRefused)):
        store.prepare(
            STREAM_KEY,
            row_id=UUID(registered.row_id),
            worker_id=UUID(registered.worker_id),
            provider_ref=ref_b,  # B's reference with A's row and Worker
            intent=update,
            enqueue=enqueue_for(registered, "UPDATE", h(0xAA), h(0xDA)),
        )
    assert snapshot() == before  # neither registration changed, and no action was left behind


def test_a_failed_enqueue_leaves_neither_the_action_nor_the_intent(
    scene: Scene, store: PostgresProviderPreparationStore
) -> None:
    action_id, digest = h(0xA2), h(0xD2)
    with pytest.raises(Exception):  # the rolled-back unit surfaces the callback's failure
        store.prepare(
            STREAM_KEY,
            row_id=UUID(scene.row_id),
            worker_id=UUID(scene.worker_id),
            provider_ref=scene.ref,
            intent=register_intent(scene, action_id, digest),
            enqueue=enqueue_for(scene, "REGISTER", action_id, digest, fail=True),
        )
    with scene.owner.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM chain_actions")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM provider_registrations")).scalar_one() == 0
    assert store.read(STREAM_KEY, scene.ref) is None


def test_a_digest_that_does_not_match_the_action_is_refused_and_nothing_is_durable(
    scene: Scene, store: PostgresProviderPreparationStore
) -> None:
    action_id, digest = h(0xA3), h(0xD3)
    with pytest.raises(ProviderRefused):
        store.prepare(
            STREAM_KEY,
            row_id=UUID(scene.row_id),
            worker_id=UUID(scene.worker_id),
            provider_ref=scene.ref,
            intent=register_intent(scene, action_id, h(0xBAD)),
            enqueue=enqueue_for(scene, "REGISTER", action_id, digest),
        )
    with scene.owner.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM chain_actions")).scalar_one() == 0


def test_read_current_answers_only_for_current_fresh_state(
    registered: Scene, store: PostgresProviderPreparationStore
) -> None:
    arguments = {
        "worker_id": UUID(registered.worker_id),
        "provider_ref": registered.ref,
        "version": 1,
        "payee": WALLET,
    }
    assert store.read_current(STREAM_KEY, freshness_bound_seconds=60.0, **arguments)
    assert not store.read_current(STREAM_KEY, freshness_bound_seconds=None, **arguments)  # PENDING_PARAMS
    assert not store.read_current(STREAM_KEY, freshness_bound_seconds=0.0, **arguments)
    assert not store.read_current(STREAM_KEY, freshness_bound_seconds=float("inf"), **arguments)
    assert not store.read_current(STREAM_KEY, freshness_bound_seconds=60.0, **(arguments | {"version": 2}))
    registered.prepare("DEACTIVATE")  # an open action fails the quote path closed
    assert not store.read_current(STREAM_KEY, freshness_bound_seconds=60.0, **arguments)


# --- verify_provider_obligation: the Relay's send gate, answered by the Manager's existing identity ----------------


def obligation(scene: Scene, action: tuple[bytes, bytes], **overrides: object) -> dict[str, object]:
    return {
        "row_id": UUID(scene.row_id),
        "stream": STREAM_KEY,
        "provider_ref": scene.ref,
        "worker_id": UUID(scene.worker_id),
        "kind": ProviderKind.REGISTER,
        "action_id": action[0],
        "action_digest": action[1],
        "expected_version": 0,
    } | overrides


def test_a_pending_registration_bound_to_the_action_is_verified(
    scene: Scene, store: PostgresProviderPreparationStore
) -> None:
    action = scene.register()
    result = store.verify_provider_obligation(**obligation(scene, action))
    assert result == VerifiedProviderObligation(
        UUID(scene.row_id), STREAM_KEY, scene.ref, UUID(scene.worker_id), ProviderKind.REGISTER, action[0], action[1], 0
    )


@pytest.mark.parametrize(
    "field",
    ["row_id", "stream", "provider_ref", "worker_id", "kind", "action_id", "action_digest", "expected_version"],
)
def test_one_wrong_field_is_never_verified(
    field: str, scene: Scene, store: PostgresProviderPreparationStore
) -> None:
    action = scene.register()
    wrong = {
        "row_id": UUID(int=1),
        "stream": DeploymentKey(CHAIN, REGISTRY, b"\x23" * 32),
        "provider_ref": h(0x7E0),
        "worker_id": UUID(int=2),
        "kind": ProviderKind.UPDATE,
        "action_id": h(0xAAAA),
        "action_digest": h(0xDDDD),
        "expected_version": 1,
    }[field]
    result = store.verify_provider_obligation(**obligation(scene, action, **{field: wrong}))
    assert isinstance(result, NotVerified)
    assert result.reason in {NotVerifiedReason.CONTRADICTORY, NotVerifiedReason.NOT_FOUND}


def test_a_missing_registration_is_not_found(scene: Scene, store: PostgresProviderPreparationStore) -> None:
    result = store.verify_provider_obligation(**obligation(scene, (h(0xA1), h(0xD1))))
    assert result == NotVerified(NotVerifiedReason.NOT_FOUND)


def test_a_cleared_intent_is_not_pending(registered: Scene, store: PostgresProviderPreparationStore) -> None:
    # registered() applied the REGISTER event: the intent is gone, so the old action is no longer eligible
    result = store.verify_provider_obligation(**obligation(registered, (h(0xA001), h(0xD001))))
    assert result == NotVerified(NotVerifiedReason.NOT_PENDING)


def test_malformed_input_is_a_closed_gate_not_an_exception(
    scene: Scene, store: PostgresProviderPreparationStore
) -> None:
    action = scene.register()
    result = store.verify_provider_obligation(**obligation(scene, action, action_id=b"short"))
    assert result == NotVerified(NotVerifiedReason.CONTRADICTORY)


def test_an_unreadable_store_and_a_lock_timeout_are_unavailable(
    scene: Scene, manager_engine: Engine
) -> None:
    action = scene.register()
    quick = PostgresProviderPreparationStore(
        PostgresUnitOfWork(
            sessionmaker(manager_engine), identity=MANAGER_IDENTITY, lock_timeout_ms=300, statement_timeout_ms=2000
        )
    )
    with scene.owner.begin() as connection:  # an exclusive stream fence held by another transaction
        connection.execute(text(fence_sql(False))).scalar_one_or_none()
        assert quick.verify_provider_obligation(**obligation(scene, action)) == NotVerified(NotVerifiedReason.UNAVAILABLE)

    class Broken:
        def read(self, body):  # noqa: ANN001, ANN201
            raise RuntimeError("database unreachable")

    broken = PostgresProviderPreparationStore(Broken())  # type: ignore[arg-type]
    assert broken.verify_provider_obligation(**obligation(scene, action)) == NotVerified(NotVerifiedReason.UNAVAILABLE)


@pytest.mark.skip(
    reason=(
        "NOT_RUN: PostgresProviderProjection runs as gpm_indexer_app, whose login does not exist yet. The group-role "
        "switch used in test_provider_registrations_postgres.py is not authenticated Indexer login evidence."
    )
)
def test_not_run_the_indexer_adapter_under_its_own_login() -> None:
    raise AssertionError("not reachable")
