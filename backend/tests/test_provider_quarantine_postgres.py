"""B04B-P ``0029_provider_quarantine_guard``: a quarantined action is never evidence for the no-event clear.

``DEC-P3-B04BP-QUARANTINE-06``. The relay's close of an action is written by the owner connection as a fixture
(``close_action``), a quarantine as the relay writes it (``quarantine_reason`` on a PENDING action). The Manager clear is
the SQL of the HANDOFF-04 tests, not a Manager method: none exists, and nothing here activates one.

Written, not verified: CI is the test run. Concurrent quarantine is covered by its absence of a window, not by a thread:
a quarantine only applies to a PENDING action and a closed row can no longer change (see the last tests).
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.common import rollout_readiness as readiness
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.repositories.provider_registrations import (
    ClosedNoEventEvidence,
    PostgresProviderPreparationStore,
    ProviderStoreUnavailable,
)
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork
from test_provider_registrations_handoff04_postgres import (  # noqa: F401 - fixtures are used by name
    CLEAR,
    KINDS,
    clear_as_manager,
    close_action,
)
from test_provider_registrations_postgres import (  # noqa: F401 - fixtures are used by name
    API,
    CHAIN,
    DEPLOYMENT,
    INDEXER,
    MANAGER,
    REGISTRY,
    Scene,
    api_engine,
    database,
    fence_sql,
    guard_refusal,
    h,
    held,
    manager_engine,
    privilege_refusal,
    registered,
    scene,
)
from test_rollout_readiness_postgres import blocked_with, logins, owner, probe, script  # noqa: F401 - fixtures

STREAM_KEY = DeploymentKey(CHAIN, REGISTRY, DEPLOYMENT)
REASON = "TEST_QUARANTINE"
PARENT = "0025_provider_registrations"
HEAD = "0029_provider_quarantine_guard"
CURRENT_HEAD = "0031_dispute_evidence_version"


@pytest.fixture
def store(manager_engine: Engine) -> PostgresProviderPreparationStore:
    return PostgresProviderPreparationStore(
        PostgresUnitOfWork(
            sessionmaker(manager_engine), identity=MANAGER_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000
        )
    )


def quarantine_action(scene: Scene, action_id: bytes) -> None:
    """What the relay's ``quarantine_action`` writes: a reason on a PENDING action, version + 1."""
    with scene.owner.begin() as connection:
        updated = connection.execute(
            text(
                "UPDATE chain_actions SET quarantine_reason = :reason, version = version + 1"
                " WHERE action_id = :action AND state = 'PENDING' AND quarantine_reason IS NULL"
            ),
            {"reason": REASON, "action": action_id},
        )
        assert updated.rowcount == 1


def read_evidence(store: PostgresProviderPreparationStore, scene: Scene, action_id: bytes, digest: bytes):  # noqa: ANN201
    return store.read_no_event_close(
        row_id=UUID(scene.row_id), stream=STREAM_KEY, action_id=action_id, action_digest=digest
    )


@pytest.mark.parametrize("kind", KINDS)
def test_a_quarantined_action_closed_not_applicable_is_not_evidence_and_the_clear_is_refused(
    registered: Scene, store: PostgresProviderPreparationStore, kind: str
) -> None:
    if kind == "REACTIVATE":
        registered.prepare("DEACTIVATE")
        registered.apply()
    action_id, digest = registered.prepare(kind)
    quarantine_action(registered, action_id)
    close_action(registered, action_id, quarantine=REASON)
    before = registered.row()

    assert read_evidence(store, registered, action_id, digest) is None
    guard_refusal(lambda: clear_as_manager(registered))
    assert registered.row() == before and registered.row()["pending_action_id"] is not None


@pytest.mark.parametrize("kind", KINDS)
def test_an_ordinary_lawful_clear_still_succeeds_and_is_read_back_as_evidence(
    registered: Scene, store: PostgresProviderPreparationStore, kind: str
) -> None:
    if kind == "REACTIVATE":
        registered.prepare("DEACTIVATE")
        registered.apply()
    action_id, digest = registered.prepare(kind)
    close_action(registered, action_id)

    evidence = read_evidence(store, registered, action_id, digest)
    assert isinstance(evidence, ClosedNoEventEvidence) and evidence.action_id == action_id

    clear_as_manager(registered)
    assert registered.row()["pending_action_id"] is None
    assert read_evidence(store, registered, action_id, digest) is None


def test_the_direct_sql_clear_by_the_owner_is_refused_for_a_quarantined_action(registered: Scene) -> None:
    action_id, _ = registered.prepare("UPDATE")
    quarantine_action(registered, action_id)
    close_action(registered, action_id, quarantine=REASON)

    def owner_clear() -> None:
        with registered.owner.begin() as connection:
            connection.execute(text(fence_sql(False))).scalar_one_or_none()
            connection.execute(text(CLEAR), {"id": registered.row_id})

    guard_refusal(owner_clear)
    assert registered.row()["pending_action_id"] is not None


def test_a_role_that_cannot_read_the_quarantine_reason_fails_closed(
    registered: Scene, store: PostgresProviderPreparationStore
) -> None:
    action_id, digest = registered.prepare("UPDATE")
    close_action(registered, action_id)
    assert read_evidence(store, registered, action_id, digest) is not None
    with registered.owner.begin() as connection:
        connection.execute(text(f"REVOKE SELECT (quarantine_reason) ON public.chain_actions FROM {MANAGER}"))
    try:
        with pytest.raises(ProviderStoreUnavailable):
            read_evidence(store, registered, action_id, digest)
        privilege_refusal(lambda: clear_as_manager(registered))
        assert registered.row()["pending_action_id"] is not None
    finally:
        with registered.owner.begin() as connection:
            connection.execute(text(f"GRANT SELECT (quarantine_reason) ON public.chain_actions TO {MANAGER}"))
    clear_as_manager(registered)  # the grant back, the same evidence clears
    assert registered.row()["pending_action_id"] is None


def test_the_only_new_grant_is_the_managers_read_of_the_quarantine_reason(
    registered: Scene, manager_engine: Engine, api_engine: Engine
) -> None:
    with registered.owner.connect() as connection:
        assert "quarantine_reason" in held(connection, MANAGER, "chain_actions", "SELECT")
        assert "quarantine_reason" not in held(connection, API, "chain_actions", "SELECT")
        assert held(connection, INDEXER, "chain_actions", "SELECT") == set()
        for role in (MANAGER, API, INDEXER):
            assert "quarantine_reason" not in held(connection, role, "chain_actions", "UPDATE")
        assert held(connection, MANAGER, "chain_actions", "UPDATE") == set()
        assert not {"calldata", "selector", "business_id"} & held(connection, MANAGER, "chain_actions", "SELECT")
    with manager_engine.connect() as connection:
        privilege_refusal(lambda: connection.execute(text("UPDATE chain_actions SET quarantine_reason = 'X'")))
    with api_engine.connect() as connection:
        privilege_refusal(lambda: connection.execute(text("SELECT quarantine_reason FROM chain_actions")))


def test_the_manager_reads_the_reason_on_the_rows_its_policy_already_shows(
    registered: Scene, manager_engine: Engine
) -> None:
    """The row policy of 0022 is untouched: the new column is visible on the same rows as the others."""
    action_id, _ = registered.prepare("UPDATE")
    quarantine_action(registered, action_id)
    with manager_engine.connect() as connection:
        reasons = dict(connection.execute(text("SELECT action_id, quarantine_reason FROM chain_actions")).all())
    assert reasons[action_id] == REASON


def test_a_closed_action_can_no_longer_be_quarantined_so_no_quarantine_can_overtake_a_clear(
    registered: Scene,
) -> None:
    action_id, _ = registered.prepare("UPDATE")
    close_action(registered, action_id)

    def late_quarantine() -> None:
        with registered.owner.begin() as connection:
            connection.execute(
                text("UPDATE chain_actions SET quarantine_reason = :reason, version = version + 1 WHERE action_id = :a"),
                {"reason": REASON, "a": action_id},
            )

    with pytest.raises(DBAPIError) as caught:
        late_quarantine()
    assert caught.value.orig.diag.constraint_name == "trg_chain_actions_guard", caught.value.orig
    clear_as_manager(registered)  # the evidence the guard read is the closed row's, and it is final
    assert registered.row()["pending_action_id"] is None


def test_concurrent_quarantine_and_clear_cannot_change_closed_evidence(registered: Scene) -> None:
    action_id, _ = registered.prepare("UPDATE")
    close_action(registered, action_id)
    start = threading.Barrier(2)

    def quarantine() -> int:
        start.wait()
        with registered.owner.begin() as connection:
            result = connection.execute(
                text("UPDATE chain_actions SET quarantine_reason = :reason, version = version + 1 "
                     "WHERE action_id = :action AND state = 'PENDING' AND quarantine_reason IS NULL"),
                {"reason": REASON, "action": action_id},
            )
            return result.rowcount

    def clear() -> None:
        start.wait()
        clear_as_manager(registered)

    with ThreadPoolExecutor(max_workers=2) as executor:
        quarantine_result = executor.submit(quarantine)
        clear_result = executor.submit(clear)
        assert quarantine_result.result() == 0
        clear_result.result()
    assert registered.row()["pending_action_id"] is None
    with registered.owner.connect() as connection:
        assert connection.execute(
            text("SELECT quarantine_reason FROM chain_actions WHERE action_id = :action"), {"action": action_id}
        ).scalar_one() is None


@pytest.mark.parametrize(
    ("table", "trigger"),
    [(table, trigger) for table, trigger, _, _ in readiness.AUTHORITY_GUARDS + readiness.AUTHORITY_DISPUTE_GUARDS],
)
def test_head_readiness_detects_disabled_dispute_guard(registered: Scene, logins, script, table: str, trigger: str) -> None:
    assert probe(logins, script).problems == ()
    with registered.owner.begin() as connection:
        connection.exec_driver_sql(f"ALTER TABLE public.{table} DISABLE TRIGGER {trigger}")
    blocked_with(probe(logins, script), readiness.ProblemCode.GUARD_DISABLED, trigger)


def test_the_downgrade_restores_the_0025_guard_and_revokes_only_the_new_grant(
    registered: Scene, alembic_config: Config
) -> None:
    owner = registered.owner
    action_id, _ = registered.prepare("UPDATE")
    quarantine_action(registered, action_id)
    close_action(registered, action_id, quarantine=REASON)
    guard_refusal(lambda: clear_as_manager(registered))

    command.downgrade(alembic_config, PARENT)
    with owner.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == PARENT
        assert readiness.provider_registration_problems(connection) == []  # the exact 0025 body is back
        assert "quarantine_reason" not in held(connection, MANAGER, "chain_actions", "SELECT")
        assert "precondition_code" in held(connection, MANAGER, "chain_actions", "SELECT")
    # the 0025 guard did not know quarantine: this is the gap 0029 closes
    clear_as_manager(registered)
    assert registered.row()["pending_action_id"] is None

    command.upgrade(alembic_config, "head")
    with owner.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == CURRENT_HEAD
        assert readiness.provider_quarantine_problems(connection) == []
        assert "quarantine_reason" in held(connection, MANAGER, "chain_actions", "SELECT")


def test_one_step_downgrade_leaves_exactly_the_parent_state_and_the_upgrade_returns(
    registered: Scene, alembic_config: Config
) -> None:
    """Downgrade by one revision only: the database is at the actual Alembic predecessor of 0029, with the 0025 guard
    body, without the new grant, and with every object the predecessor itself verifies (settlement and admission)."""
    owner = registered.owner
    # First remove the current FaucetStore revision, then exercise 0029's one-step downgrade contract.
    command.downgrade(alembic_config, HEAD)
    parent = ScriptDirectory.from_config(alembic_config).get_revision(HEAD).down_revision
    assert parent != PARENT  # the predecessor is the current head of main, not 0025

    command.downgrade(alembic_config, "-1")
    with owner.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == parent
        assert parent == "0028_dispute_authority"
        assert readiness.provider_registration_problems(connection) == []
        assert readiness.admission_problems(connection) == []
        assert readiness.settlement_problems(connection) == []
        assert readiness.dispute_problems(connection, authority=True) == []
        guards = tuple(g for g in readiness.GUARDS if g[0] in {a[0] for a in readiness.AUTHORITY_GUARDS}) + readiness.AUTHORITY_GUARDS
        assert readiness.guard_problems(connection, guards) == []
        assert {"id", "job_id", "status", "decision", "signed_result_id", "resolved_at", "next_retry_at", "resolution_attempts"} <= held(connection, MANAGER, "disputes", "SELECT")
        assert "quarantine_reason" not in held(connection, MANAGER, "chain_actions", "SELECT")
        assert "precondition_code" in held(connection, MANAGER, "chain_actions", "SELECT")

    command.upgrade(alembic_config, "head")
    with owner.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == CURRENT_HEAD
        assert readiness.provider_quarantine_problems(connection) == []
        assert readiness.dispute_problems(connection, authority=True) == []
        assert readiness.guard_problems(connection, guards) == []
        assert "quarantine_reason" in held(connection, MANAGER, "chain_actions", "SELECT")
