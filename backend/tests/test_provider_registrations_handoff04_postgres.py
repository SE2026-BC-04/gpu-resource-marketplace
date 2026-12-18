"""HANDOFF-04 of B04B-P: the guarded Manager no-event clear and the forward checkpoint writer fence (``0025``).

Both are guard text of ``0025_provider_registrations`` and nothing else (``0020`` is not rewritten). The fixtures are the
ones of ``test_provider_registrations_postgres.py``: the disposable database is migrated to ``head`` with Alembic, the
Manager uses its real login, and the Indexer is the group ``gpm_indexer_rw`` entered with ``SET LOCAL ROLE`` on the owner
connection. That is NOT authenticated Indexer login evidence, and the relay's close of an action is written by the owner
connection as a fixture here, not by the relay.

What the database cannot say: whether an action's selector is the one of its kind, whether the action id is the last
call argument, and which expected version the calldata carries. Those are the relay builder's and validator's checks
(TV3); the guard compares the intent's digest, kind, action id and obligation with the action row.

Barriers are advisory-lock waits observed in ``pg_stat_activity``, not sleeps. Written, not verified: CI is the test run.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from test_provider_registrations_postgres import (  # noqa: F401 - the fixtures are used by name
    API,
    GUARD,
    INDEXER,
    MANAGER,
    STREAM,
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
    wait_blocked,
)
from test_rollout_readiness_postgres import logins, owner  # noqa: F401 - fixtures

FENCE_GUARD = "trg_indexer_checkpoints_fence"
CHECKPOINT_GUARD = "trg_indexer_checkpoints_guard"
KINDS = ("UPDATE", "DEACTIVATE", "REACTIVATE")

CLEAR = (
    "UPDATE provider_registrations SET version = version + 1, pending_action_id = NULL, pending_kind = NULL,"
    " pending_action_digest = NULL, pending_expected_version = NULL, pending_binding_id = NULL,"
    " pending_binding_version = NULL, pending_wallet = NULL WHERE id = :id"
)


def close_action(
    scene: Scene,
    action_id: bytes,
    *,
    state: str = "NOT_APPLICABLE",
    code: str | None = "PROVIDER_VERSION_PASSED",
    quarantine: str | None = None,
) -> None:
    """The relay's close of one action, as a fixture: a verified close block at the current head."""
    conflict = state == "CONFLICT"
    with scene.owner.begin() as connection:
        connection.execute(
            text(
                "UPDATE chain_actions SET state = :state, precondition_code = :code, close_block_number = :n,"
                " close_block_hash = :hash, close_digest = :digest, quarantine_reason = :quarantine, version = version + 1"
                " WHERE chain_id = :chain AND target_contract = :contract AND deployment_id = :deployment"
                " AND action_id = :action"
            ),
            STREAM
            | {
                "state": state,
                "code": None if conflict else code,
                "n": scene.head,
                "hash": h(scene.head),
                "digest": h(0xEEEE) if conflict else b"\x00" * 32,
                "quarantine": "TEST_CONFLICT" if conflict else quarantine,  # the reason of a quarantined action is kept
                "action": action_id,
            },
        )


def clear_as_manager(scene: Scene, *, omit: tuple[str, ...] = ()) -> None:
    with scene.manager.begin() as connection:
        scene.manager_locks(connection, "DEACTIVATE", omit=omit)  # the clear needs no wallet lock
        connection.execute(text(CLEAR), {"id": scene.row_id})


def pending_of(scene: Scene) -> tuple[object, ...]:
    row = scene.row()
    return (row["chain_version"], row["chain_active"], row["pending_action_id"] is not None, row["version"])


def prepared(scene: Scene, kind: str) -> tuple[bytes, bytes]:
    """The pending intent of ``kind`` on a registration that is at version 1 (active), or 2 (inactive) for a reactivate."""
    if kind == "REACTIVATE":
        scene.prepare("DEACTIVATE")
        scene.apply()
    return scene.prepare(kind)


# --- the guarded no-event clear -------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_the_manager_clears_a_pending_action_the_relay_closed_not_applicable_and_nothing_finalized_moves(
    registered: Scene, kind: str
) -> None:
    action_id, _ = prepared(registered, kind)
    before = registered.row()
    close_action(registered, action_id)

    clear_as_manager(registered)

    after = registered.row()
    assert all(after[column] is None for column in ("pending_action_id", "pending_kind", "pending_action_digest"))
    assert after["version"] == before["version"] + 1
    for column in ("chain_version", "chain_active", "wallet", "wallet_binding_id", "wallet_binding_version", "block_number", "tx_hash", "log_index"):
        assert after[column] == before[column], column


@pytest.mark.parametrize("kind", KINDS)
def test_a_second_clear_is_a_replay_and_refused(registered: Scene, kind: str) -> None:
    action_id, _ = prepared(registered, kind)
    close_action(registered, action_id)
    clear_as_manager(registered)
    guard_refusal(lambda: clear_as_manager(registered))


@pytest.mark.parametrize("closed", ("still-pending", "conflict", "another-action", "another-kind"))
def test_the_clear_needs_the_exact_actions_not_applicable_close(registered: Scene, closed: str) -> None:
    action_id, _ = registered.prepare("UPDATE")
    if closed == "conflict":
        close_action(registered, action_id, state="CONFLICT")
    elif closed == "another-action":
        close_action(registered, registered.new_action("UPDATE")[0])  # the registration's own, but not the pending one
    elif closed == "another-kind":
        close_action(registered, registered.new_action("DEACTIVATE")[0])
    before = pending_of(registered)

    guard_refusal(lambda: clear_as_manager(registered))

    assert pending_of(registered) == before


def test_a_register_is_never_cleared_without_its_event(scene: Scene) -> None:
    action_id, _ = scene.register()
    # the relay cannot close a register NOT_APPLICABLE at all: 0022 has no precondition code for it
    with pytest.raises(DBAPIError) as refused:
        close_action(scene, action_id)
    assert refused.value.orig.diag.constraint_name == "trg_chain_actions_guard"
    close_action(scene, action_id, state="CONFLICT")
    guard_refusal(lambda: clear_as_manager(scene))
    assert scene.row()["pending_kind"] == "REGISTER" and scene.row()["chain_version"] == 0


def test_a_clear_cannot_carry_a_finalized_change(registered: Scene) -> None:
    action_id, _ = registered.prepare("UPDATE")
    close_action(registered, action_id)

    def clear_and_move() -> None:
        with registered.owner.begin() as connection:
            connection.execute(text(fence_sql(False))).scalar_one_or_none()
            connection.execute(text(CLEAR.replace("WHERE", ", block_number = block_number + 1 WHERE")), {"id": registered.row_id})

    guard_refusal(clear_and_move)
    assert registered.row()["pending_action_id"] is not None


def test_the_clear_needs_the_stream_fence_and_an_unquarantined_stream(registered: Scene) -> None:
    action_id, _ = registered.prepare("UPDATE")
    close_action(registered, action_id)
    guard_refusal(lambda: clear_as_manager(registered, omit=("stream",)))

    from test_provider_registrations_postgres import quarantine

    quarantine(registered)
    guard_refusal(lambda: clear_as_manager(registered))
    assert registered.row()["pending_action_id"] is not None


def test_a_rolled_back_clear_leaves_the_intent_pending(registered: Scene) -> None:
    action_id, _ = registered.prepare("UPDATE")
    close_action(registered, action_id)
    before = pending_of(registered)
    with registered.manager.connect() as connection:
        transaction = connection.begin()
        registered.manager_locks(connection, "DEACTIVATE")
        connection.execute(text(CLEAR), {"id": registered.row_id})
        transaction.rollback()
    assert pending_of(registered) == before
    clear_as_manager(registered)  # and the same evidence still clears it


@pytest.mark.parametrize("role", ("owner", INDEXER))
def test_the_clear_branch_is_role_agnostic_and_the_evidence_decides(registered: Scene, role: str) -> None:
    """No role check in the guard: the evidence is the same whoever writes. A role that cannot read ``chain_actions``
    (the Indexer holds no grant on it) fails closed with a privilege error instead of clearing."""
    action_id, _ = registered.prepare("UPDATE")

    def clear_with_role() -> None:
        with registered.owner.begin() as connection:
            connection.execute(text(fence_sql(False))).scalar_one_or_none()
            if role != "owner":
                connection.execute(text(f"SET LOCAL ROLE {role}"))
            connection.execute(text(CLEAR), {"id": registered.row_id})

    check = guard_refusal if role == "owner" else privilege_refusal
    check(clear_with_role)  # without the close: refused (by the guard, or for the Indexer already by the missing read)
    assert registered.row()["pending_action_id"] is not None

    close_action(registered, action_id)
    if role == "owner":
        clear_with_role()
        assert registered.row()["pending_action_id"] is None
    else:
        privilege_refusal(clear_with_role)  # even with the evidence this role cannot read it
        assert registered.row()["pending_action_id"] is not None


def test_the_only_new_grant_is_the_managers_read_of_the_precondition_code(registered: Scene, manager_engine, api_engine) -> None:  # noqa: ANN001, F811
    with registered.owner.connect() as connection:
        assert "precondition_code" in held(connection, MANAGER, "chain_actions", "SELECT")
        assert "precondition_code" not in held(connection, API, "chain_actions", "SELECT")
        assert held(connection, INDEXER, "chain_actions", "SELECT") == set()
        assert held(connection, MANAGER, "chain_actions", "UPDATE") == set()
    action_id, _ = registered.prepare("UPDATE")
    close_action(registered, action_id)
    with manager_engine.connect() as connection:
        code = connection.execute(
            text("SELECT precondition_code FROM chain_actions WHERE action_id = :a"), {"a": action_id}
        ).scalar_one()
        assert code == "PROVIDER_VERSION_PASSED"
    with api_engine.connect() as connection:
        privilege_refusal(lambda: connection.execute(text("SELECT precondition_code FROM chain_actions")))


# --- the forward checkpoint writer fence ----------------------------------------------------------------------------


@pytest.mark.parametrize("role", ("owner", INDEXER))
@pytest.mark.parametrize("write", ("same-height", "quarantine"))
def test_a_direct_checkpoint_write_without_the_stream_fence_is_refused_and_with_it_is_not(
    registered: Scene, role: str, write: str
) -> None:
    statement = (
        "UPDATE indexer_checkpoints SET block_number = block_number"
        if write == "same-height"
        else "UPDATE indexer_checkpoints SET quarantine_reason = 'TEST', generation = generation + 1"
    )

    def attempt(fenced: bool) -> None:
        with registered.owner.connect() as connection:
            transaction = connection.begin()
            try:
                if fenced:
                    connection.execute(text(fence_sql(False))).scalar_one_or_none()
                if role != "owner":
                    connection.execute(text(f"SET LOCAL ROLE {role}"))
                connection.execute(text(statement))
            finally:
                transaction.rollback()

    guard_refusal(lambda: attempt(False), FENCE_GUARD)
    attempt(True)  # the fence held: the write itself is accepted (and rolled back here)


def test_a_shared_fence_is_not_the_writers_fence(registered: Scene) -> None:
    def attempt() -> None:
        with registered.owner.connect() as connection:
            transaction = connection.begin()
            try:
                connection.execute(text(fence_sql(True))).scalar_one_or_none()
                connection.execute(text("UPDATE indexer_checkpoints SET block_number = block_number"))
            finally:
                transaction.rollback()

    guard_refusal(attempt, FENCE_GUARD)


def _quarantine_second(scene: Scene, outcome: dict[str, object]) -> None:
    with scene.owner.connect() as connection:
        with connection.begin():
            connection.execute(text("SET LOCAL application_name = 'fence-second'"))
            connection.execute(text(fence_sql(False))).scalar_one_or_none()
            connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
            connection.execute(text("UPDATE indexer_checkpoints SET quarantine_reason = 'TEST', generation = generation + 1"))
    outcome["done"] = True


def _failed_with(call) -> str | None:  # noqa: ANN001
    try:
        call()
    except DBAPIError as error:
        return error.orig.diag.constraint_name
    return None


def test_race_order_advance_first_then_quarantine_both_commit_in_that_order(registered: Scene) -> None:
    number = registered.head + 1
    holds, release = threading.Event(), threading.Event()
    outcome: dict[str, object] = {}

    def first() -> None:
        with registered.owner.connect() as connection:
            with connection.begin():
                connection.execute(text("SET LOCAL application_name = 'fence-first'"))
                connection.execute(text(fence_sql(False))).scalar_one_or_none()
                registered.add_block(connection, number)
                connection.execute(
                    text("UPDATE indexer_checkpoints SET block_number = :n, block_hash = :h"), {"n": number, "h": h(number)}
                )
                holds.set()
                assert release.wait(30)

    with ThreadPoolExecutor(max_workers=2) as pool:
        advance = pool.submit(first)
        assert holds.wait(30)
        quarantine = pool.submit(_quarantine_second, registered, outcome)
        wait_blocked(registered.owner, "fence-second")
        assert "done" not in outcome  # the quarantine waits for the advance, it does not overtake it
        release.set()
        advance.result(30)
        quarantine.result(30)

    with registered.owner.connect() as connection:
        block, reason, generation = connection.execute(
            text("SELECT block_number, quarantine_reason, generation FROM indexer_checkpoints")
        ).one()
    assert (block, reason, generation) == (number, "TEST", 1)
    registered.head = number
    action = (h(0xAAAA), h(0xBBBB))
    guard_refusal(lambda: registered.prepare("DEACTIVATE", action=action))  # and no provider write follows


@pytest.mark.parametrize("second", ("advance", "same-height"))
def test_race_order_quarantine_first_then_advance_is_refused_and_the_stream_stays_quarantined(
    registered: Scene, second: str
) -> None:
    number = registered.head + 1
    holds, release = threading.Event(), threading.Event()

    def first() -> None:
        with registered.owner.connect() as connection:
            with connection.begin():
                connection.execute(text("SET LOCAL application_name = 'fence-first'"))
                connection.execute(text(fence_sql(False))).scalar_one_or_none()
                connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
                connection.execute(
                    text("UPDATE indexer_checkpoints SET quarantine_reason = 'TEST', generation = generation + 1")
                )
                holds.set()
                assert release.wait(30)

    def late() -> str | None:
        def write() -> None:
            with registered.owner.connect() as connection:
                with connection.begin():
                    connection.execute(text("SET LOCAL application_name = 'fence-second'"))
                    connection.execute(text(fence_sql(False))).scalar_one_or_none()
                    if second == "advance":
                        registered.add_block(connection, number)
                        connection.execute(
                            text("UPDATE indexer_checkpoints SET block_number = :n, block_hash = :h"),
                            {"n": number, "h": h(number)},
                        )
                    else:
                        connection.execute(text("UPDATE indexer_checkpoints SET block_number = block_number"))

        return _failed_with(write)

    with ThreadPoolExecutor(max_workers=2) as pool:
        quarantine = pool.submit(first)
        assert holds.wait(30)
        advance = pool.submit(late)
        wait_blocked(registered.owner, "fence-second")
        release.set()
        quarantine.result(30)
        refused = advance.result(30)

    # a frozen history refuses the block (0020's block guard) or the checkpoint (0020's checkpoint guard), never the write
    assert refused in {"trg_chain_blocks_guard_insert", CHECKPOINT_GUARD}, refused
    with registered.owner.connect() as connection:
        block, reason, generation = connection.execute(
            text("SELECT block_number, quarantine_reason, generation FROM indexer_checkpoints")
        ).one()
    assert (block, reason, generation) == (registered.head, "TEST", 1)
