"""The database facts that B-SETTLE relies on, on real PostgreSQL at ``0022_chain_relay_schema`` (BSET-N-15 to 20).

These tests need nothing that is not on main (the B04D native fixtures migrate to 0022, which every later revision keeps). They pin what ``0022`` already enforces for ``SETTLE`` rows, so the
settlement store can lean on it (R290-02: one SETTLE per obligation whatever action id a decider proposes) and so the
gaps that need a scoped G3 are stated by a failing-closed test and not by a comment (the Manager cannot insert a
``SETTLE`` row and cannot read its ``decision``). The owner seeds rows the way a granted writer would; the Manager login
is the real ``gpm_manager_app`` runtime identity. Only the disposable cluster that passes ``db_safety.py`` is used;
otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from gpu_marketplace.chain_relay.ports import ActionKind, NewAction
from gpu_marketplace.repositories.chain_relay import PostgresChainActionStore
from test_chain_relay_postgres import (  # noqa: F401, F811 - fixtures and helpers of the B04D native suite
    STREAM,
    action,
    api,
    database,
    engines,
    manager,
    rows,
    w,
)
from test_rollout_readiness_postgres import Logins, logins, owner  # noqa: F401

INSERT = (
    "INSERT INTO chain_actions (id, chain_id, target_contract, deployment_id, action_id, kind, selector, calldata,"
    " decision, expected_digest, business_id, obligation_id, call_fingerprint) VALUES (:id, :chain, :contract,"
    " :deployment, :action, :kind, :selector, :calldata, :decision, :digest, :business, :obligation,"
    " decode(repeat('00', 32), 'hex'))"
)
INTENT = UUID(int=0x1CE)


def settle(number: int, decision: int = 1, obligation: UUID = INTENT, **overrides: object) -> NewAction:
    return action(number, ActionKind.SETTLE, decision=decision, obligation_id=obligation, **overrides)


def seed(engine: Engine, wanted: NewAction) -> None:
    """Insert as the owner. The insert guard replaces the placeholder fingerprint with the stored row's own."""
    with engine.begin() as connection:
        connection.execute(
            text(INSERT),
            {
                "id": uuid4(),
                "chain": wanted.deployment.chain_id,
                "contract": wanted.deployment.contract,
                "deployment": wanted.deployment.deployment_id,
                "action": wanted.action_id,
                "kind": wanted.kind.value,
                "selector": wanted.selector,
                "calldata": wanted.calldata,
                "decision": wanted.decision,
                "digest": wanted.expected_digest,
                "business": wanted.business_id,
                "obligation": wanted.obligation_id,
            },
        )


def sqlstate(caught: pytest.ExceptionInfo) -> str:
    assert isinstance(caught.value, DBAPIError)
    return caught.value.orig.sqlstate


def test_bset_n_15_r290_02_a_second_settle_for_one_obligation_is_refused_whatever_its_action_id(database: Engine) -> None:
    seed(database, settle(1, decision=1))
    with pytest.raises(DBAPIError) as caught:
        seed(database, settle(2, decision=2))  # another action id AND another decision
    assert sqlstate(caught) == "23505"
    assert rows(database, "SELECT kind, decision FROM chain_actions") == [("SETTLE", 1)]


def test_bset_n_15_r290_02_two_sessions_with_different_ids_commit_exactly_one_settle(database: Engine) -> None:
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def decider(number: int) -> None:
        try:
            with database.begin() as connection:
                barrier.wait(timeout=30)
                connection.execute(
                    text(INSERT),
                    {
                        "id": uuid4(), "chain": STREAM.chain_id, "contract": STREAM.contract,
                        "deployment": STREAM.deployment_id, "action": w(100 + number), "kind": "SETTLE",
                        "selector": b"\x01\x02\x03\x04", "calldata": b"\x01\x02\x03\x04" + w(number),
                        "decision": number, "digest": w(200 + number), "business": w(300 + number),
                        "obligation": INTENT,
                    },
                )
            outcomes.append("committed")
        except DBAPIError as error:
            outcomes.append(error.orig.sqlstate)

    threads = [threading.Thread(target=decider, args=(number,)) for number in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["23505", "committed"]
    assert len(rows(database, "SELECT 1 FROM chain_actions")) == 1


def test_bset_n_16_bind_and_settle_may_share_the_intent_id_as_their_obligation(database: Engine) -> None:
    """Q4: ``obligation_id = intent_id`` for SETTLE. BIND already keys on the intent, and uniqueness is per kind."""
    seed(database, action(1, ActionKind.BIND, obligation_id=INTENT))
    seed(database, settle(2))
    assert rows(database, "SELECT kind FROM chain_actions ORDER BY kind") == [("BIND",), ("SETTLE",)]


@pytest.mark.parametrize(
    ("kind", "decision"),
    [("SETTLE", 3), ("SETTLE", 0), ("SETTLE", None), ("BIND", 1), ("PUBLISH", 2)],
)
def test_bset_n_17_decision_is_exactly_one_or_two_and_only_for_settle(database: Engine, kind: str, decision) -> None:  # noqa: ANN001
    with pytest.raises(DBAPIError) as caught:
        with database.begin() as connection:
            connection.execute(
                text(INSERT),
                {
                    "id": uuid4(), "chain": STREAM.chain_id, "contract": STREAM.contract,
                    "deployment": STREAM.deployment_id, "action": w(101), "kind": kind,
                    "selector": b"\x01\x02\x03\x04", "calldata": b"\x01\x02\x03\x04" + w(1),
                    "decision": decision, "digest": w(201), "business": w(301), "obligation": INTENT,
                },
            )
    assert sqlstate(caught) == "23514"
    assert rows(database, "SELECT 1 FROM chain_actions") == []


def test_bset_n_18_a_stored_settle_is_immutable_so_a_verdict_cannot_be_rewritten(database: Engine) -> None:
    seed(database, settle(1, decision=1))
    for assignment in ("decision = 2", "obligation_id = gen_random_uuid()", "business_id = decode(repeat('ab', 32), 'hex')"):
        with pytest.raises(DBAPIError) as caught:
            with database.begin() as connection:
                connection.execute(text(f"UPDATE chain_actions SET {assignment}, version = version + 1"))
        assert sqlstate(caught) in {"23000", "23514"}, assignment
    assert rows(database, "SELECT decision, state, version FROM chain_actions") == [(1, "PENDING", 1)]


def test_bset_n_19_the_manager_reads_the_settle_identity_and_recovers_its_decision_by_fingerprint(
    database: Engine, manager: PostgresChainActionStore
) -> None:
    """R290-02 readback without any new grant: ``read_action`` returns the fingerprint, which commits to the decision,
    so the store compares it with the rebuilt PAY and REFUND actions and learns the stored one."""
    stored_pay = settle(1, decision=1)
    seed(database, stored_pay)
    stored = manager.read_action(STREAM, stored_pay.action_id)
    assert stored is not None and stored.kind is ActionKind.SETTLE and stored.obligation_id == INTENT
    assert stored.records(stored_pay) is True
    assert stored.records(replace(stored_pay, decision=2)) is False
    assert stored.call_fingerprint != replace(stored_pay, decision=2).call_fingerprint()


def test_bset_n_19_the_api_cannot_see_a_settle_row(database: Engine, api: PostgresChainActionStore) -> None:
    wanted = settle(1)
    seed(database, wanted)
    assert api.read_action(STREAM, wanted.action_id) is None


def test_bset_n_20_g3_gap_the_manager_cannot_insert_a_settle_row_or_read_its_decision(
    database: Engine, engines: dict, manager: PostgresChainActionStore  # noqa: ARG001
) -> None:
    """Fails closed today and must change only with the settlement G3: the Manager has no SETTLE insert policy, and the
    ``decision``, ``calldata`` and ``business_id`` columns are outside its read set. When G3 lands this test is replaced
    by the G3 candidate's own grant matrix, not loosened here."""
    seed(database, settle(1))
    with pytest.raises(Exception) as caught:
        manager.enqueue(settle(2, obligation=UUID(int=2)))
    assert type(caught.value).__name__ == "ChainStoreUnavailable"
    for column in ("decision", "calldata", "business_id"):
        with pytest.raises(DBAPIError) as denied:
            with engines["manager"].connect() as connection:
                connection.execute(text(f"SELECT {column} FROM chain_actions"))
        assert sqlstate(denied) == "42501", column
    assert len(rows(database, "SELECT 1 FROM chain_actions")) == 1
