"""``0021_wallet_binding_schema`` and ``repositories/wallet.py`` as ``gpm_api_app`` on real PostgreSQL (FIN-04, 05).

Signature recovery is C-WALLET's and happens before ``consume_and_bind``; the message here is an opaque string. Only the
disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.chain_accounts.ports import BindResult, ChallengePurpose, NewChallenge
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, Abandon, CommitUnknown, PostgresUnitOfWork
from gpu_marketplace.repositories.wallet import PostgresWalletStore
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins, rolled_out and script are fixtures
    Logins,
    logins,
    owner,
    rolled_out,
    script,
)
from test_schema_constraints import add_user

REVISION = "0021_wallet_binding_schema"
PARENT = "0020_chain_index_schema"
CHAIN = 11155111
ADDRESS, OTHER = b"\x44" * 20, b"\x55" * 20


@pytest.fixture
def database(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, REVISION)
    return owner


@pytest.fixture
def make_store(database: Engine, logins: Logins) -> Iterator[object]:  # noqa: F811
    engine = logins.track(create_engine(logins.url(API_LOGIN)))

    def build(unit_class: type[PostgresUnitOfWork] = PostgresUnitOfWork) -> PostgresWalletStore:
        unit = unit_class(
            sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=10000, statement_timeout_ms=10000
        )
        return PostgresWalletStore(unit)

    yield build


@pytest.fixture
def store(make_store) -> PostgresWalletStore:  # noqa: ANN001
    return make_store()


def new_user(database: Engine) -> UUID:
    with database.begin() as connection:
        return UUID(add_user(connection, "CLIENT"))


@pytest.fixture
def user(database: Engine) -> UUID:
    return new_user(database)


_nonce = iter(range(1, 10**6))


def render(challenge_id: UUID, issued_at: datetime, expires_at: datetime) -> str:
    return f"{challenge_id} {issued_at.isoformat()} {expires_at.isoformat()}"


def request(user: UUID, address: bytes = ADDRESS, version: int = 0, **overrides: object) -> NewChallenge:
    values: dict[str, object] = {
        "user_id": user,
        "chain_id": CHAIN,
        "address": address,
        "domain": "marketplace.test",
        "purpose": ChallengePurpose.REBIND if version else ChallengePurpose.BIND,
        "binding_version": version,
        "nonce_digest": next(_nonce).to_bytes(32, "big"),
        "render": render,
        "ttl": timedelta(minutes=5),
    }
    return NewChallenge(**(values | overrides))  # type: ignore[arg-type]


def bind(store: PostgresWalletStore, user: UUID, address: bytes = ADDRESS, version: int = 0):  # noqa: ANN201
    issued = store.issue_challenge(request(user, address, version))
    return store.consume_and_bind(issued.challenge_id, user)


def count(database: Engine, table: str) -> int:
    with database.connect() as c:
        return c.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()


# --- challenges -----------------------------------------------------------------------


def test_a_challenge_keeps_the_signed_text_and_millisecond_times(store, user: UUID) -> None:  # noqa: ANN001
    wanted = request(user)
    issued = store.issue_challenge(wanted)

    assert issued.message == render(issued.challenge_id, issued.issued_at, issued.expires_at)
    assert issued.expires_at - issued.issued_at == timedelta(minutes=5)
    assert issued.issued_at.microsecond % 1000 == 0 and issued.expires_at.microsecond % 1000 == 0

    loaded = store.load_challenge(issued.challenge_id, user)
    assert loaded.challenge == issued and loaded.consumed_at is None
    assert (loaded.user_id, loaded.address, loaded.purpose, loaded.binding_version) == (
        user, ADDRESS, ChallengePurpose.BIND, 0,
    )
    state = store.read_challenge(wanted.nonce_digest)
    assert (state.challenge, state.consumed_at, state.binding_id, state.version) == (issued, None, None, None)


def test_another_account_sees_and_binds_nothing(store, database: Engine, user: UUID) -> None:  # noqa: ANN001
    issued = store.issue_challenge(request(user))
    stranger = new_user(database)
    assert store.load_challenge(issued.challenge_id, stranger) is None
    assert store.consume_and_bind(issued.challenge_id, stranger).result is BindResult.NOT_FOUND
    with database.begin() as c:
        c.execute(text("UPDATE users SET status = 'DISABLED' WHERE id = :id"), {"id": user})
    assert store.consume_and_bind(issued.challenge_id, user).result is BindResult.NOT_FOUND
    assert count(database, "wallet_bindings") == 0


def test_a_consumed_challenge_binds_once(store, database: Engine, user: UUID) -> None:  # noqa: ANN001
    wanted = request(user)
    issued = store.issue_challenge(wanted)
    bound = store.consume_and_bind(issued.challenge_id, user)
    assert (bound.result, bound.version) == (BindResult.BOUND, 1)
    assert store.consume_and_bind(issued.challenge_id, user).result is BindResult.CONSUMED

    current = store.read_binding(user, CHAIN)
    assert (current.binding_id, current.address, current.version) == (bound.binding_id, ADDRESS, 1)
    state = store.read_challenge(wanted.nonce_digest)
    assert state.consumed_at is not None and (state.binding_id, state.version) == (bound.binding_id, 1)
    assert count(database, "wallet_bindings") == 1


def test_fin04_an_expired_challenge_never_binds(store, database: Engine, user: UUID) -> None:  # noqa: ANN001
    issued = store.issue_challenge(request(user, ttl=timedelta(milliseconds=50)))
    time.sleep(0.2)
    assert store.consume_and_bind(issued.challenge_id, user).result is BindResult.EXPIRED
    assert count(database, "wallet_bindings") == 0


# --- bindings (FIN-05) ----------------------------------------------------------------


def test_rebind_revokes_and_raises_the_version(store, database: Engine, user: UUID) -> None:  # noqa: ANN001
    assert bind(store, user).version == 1
    stale = store.issue_challenge(request(user, OTHER, 0))
    assert store.consume_and_bind(stale.challenge_id, user).result is BindResult.STALE_VERSION
    assert bind(store, user, OTHER, 1).version == 2
    assert bind(store, user, OTHER, 2).version == 3  # the same address again is a new verification
    with database.connect() as c:
        rows = c.execute(text("SELECT version, state FROM wallet_bindings ORDER BY version")).all()
    assert [tuple(r) for r in rows] == [(1, "REVOKED"), (2, "REVOKED"), (3, "ACTIVE")]


def test_an_address_is_active_for_one_account_and_the_loser_keeps_its_challenge(
    store, database: Engine, user: UUID  # noqa: ANN001
) -> None:
    assert bind(store, user).result is BindResult.BOUND
    other = new_user(database)
    issued = store.issue_challenge(request(other))
    refused = store.consume_and_bind(issued.challenge_id, other)
    assert (refused.result, refused.binding_id) == (BindResult.ADDRESS_IN_USE, None)
    assert store.load_challenge(issued.challenge_id, other).consumed_at is None
    assert store.read_binding(other, CHAIN) is None


# --- purpose and history --------------------------------------------------------------


def test_the_stored_purpose_must_match_the_binding_state(store, database: Engine, user: UUID) -> None:  # noqa: ANN001
    early = store.issue_challenge(request(user, purpose=ChallengePurpose.REBIND))
    refused_early = store.consume_and_bind(early.challenge_id, user)
    assert (refused_early.result, refused_early.binding_id) == (BindResult.PURPOSE_MISMATCH, None)
    assert store.load_challenge(early.challenge_id, user).consumed_at is None
    assert count(database, "wallet_bindings") == 0

    first = bind(store, user)
    late = store.issue_challenge(request(user, OTHER, 1, purpose=ChallengePurpose.BIND))
    assert store.consume_and_bind(late.challenge_id, user).result is BindResult.PURPOSE_MISMATCH
    assert store.load_challenge(late.challenge_id, user).consumed_at is None
    current = store.read_binding(user, CHAIN)
    assert (current.binding_id, current.address, current.version) == (first.binding_id, ADDRESS, 1)
    assert count(database, "wallet_bindings") == 1


@pytest.mark.parametrize("later", (ADDRESS, OTHER), ids=("same-address", "other-address"))
def test_a_later_rebind_does_not_change_what_a_consumed_challenge_made(store, user: UUID, later: bytes) -> None:  # noqa: ANN001
    wanted = request(user)
    first = store.consume_and_bind(store.issue_challenge(wanted).challenge_id, user)
    second = bind(store, user, later, 1)
    assert second.result is BindResult.BOUND

    state = store.read_challenge(wanted.nonce_digest)
    assert (state.binding_id, state.version) == (first.binding_id, 1)  # history
    assert store.read_binding(user, CHAIN).binding_id == second.binding_id  # current state


# --- concurrency ----------------------------------------------------------------------


def _race(database: Engine, table: str, calls: list) -> list:
    """Start every call while ``table`` is locked against writes, so that they overlap when it is released."""
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        with database.begin() as blocker:
            blocker.execute(text(f"LOCK TABLE {table} IN SHARE MODE"))
            attempts = [pool.submit(call) for call in calls]
            time.sleep(0.5)
            assert not any(attempt.done() for attempt in attempts)
        return [attempt.result(timeout=30) for attempt in attempts]


def test_fin04_two_consumes_of_one_challenge_make_one_binding(make_store, database: Engine, user: UUID) -> None:  # noqa: ANN001
    issued = make_store().issue_challenge(request(user))
    calls = [lambda s=make_store(): s.consume_and_bind(issued.challenge_id, user).result for _ in range(2)]
    assert sorted(_race(database, "wallet_bindings", calls)) == [BindResult.BOUND, BindResult.CONSUMED]
    assert count(database, "wallet_bindings") == 1


def test_fin05_two_accounts_and_one_address(make_store, database: Engine, user: UUID) -> None:  # noqa: ANN001
    contenders = [user, new_user(database)]
    issued = [make_store().issue_challenge(request(who)) for who in contenders]
    calls = [
        lambda s=make_store(), c=c, who=who: s.consume_and_bind(c.challenge_id, who).result
        for c, who in zip(issued, contenders, strict=True)
    ]
    assert sorted(_race(database, "wallet_bindings", calls)) == [BindResult.ADDRESS_IN_USE, BindResult.BOUND]


def test_fin05_a_rebind_race_keeps_one_active_row(make_store, database: Engine, user: UUID) -> None:  # noqa: ANN001
    assert bind(make_store(), user).version == 1
    issued = [make_store().issue_challenge(request(user, address, 1)) for address in (OTHER, b"\x66" * 20)]
    calls = [lambda s=make_store(), c=c: s.consume_and_bind(c.challenge_id, user).result for c in issued]
    assert sorted(_race(database, "wallet_bindings", calls)) == [BindResult.BOUND, BindResult.STALE_VERSION]
    with database.connect() as c:
        assert c.execute(text("SELECT version FROM wallet_bindings WHERE state = 'ACTIVE'")).scalar_one() == 2


# --- unknown COMMIT -------------------------------------------------------------------


class _LostAfterCommit(PostgresUnitOfWork):
    """Commits for real and then reports that the answer was lost."""

    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        result = super().write(work, report=report)
        return CommitUnknown(None, result.value)


class _LostWithRollback(PostgresUnitOfWork):
    """Runs every statement, rolls back and reports an unknown answer (simulated, not a network fault)."""

    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        def then_abandon(tx):  # noqa: ANN001, ANN202
            value = work(tx)
            return value if isinstance(value, Abandon) else Abandon(value)

        return CommitUnknown(None, super().write(then_abandon, report=report).value)


def test_an_unknown_answer_after_a_rollback_leaves_nothing_and_the_retry_binds_once(
    make_store, database: Engine, user: UUID  # noqa: ANN001
) -> None:
    lost, retry = make_store(_LostWithRollback), make_store()
    wanted = request(user)
    with pytest.raises(CommitOutcomeUnknown):
        lost.issue_challenge(wanted)
    assert retry.read_challenge(wanted.nonce_digest) is None
    issued = retry.issue_challenge(wanted)

    with pytest.raises(CommitOutcomeUnknown):
        lost.consume_and_bind(issued.challenge_id, user)
    state = retry.read_challenge(wanted.nonce_digest)
    assert (state.consumed_at, state.binding_id, state.version) == (None, None, None)
    assert count(database, "wallet_bindings") == 0

    assert retry.consume_and_bind(issued.challenge_id, user).result is BindResult.BOUND
    assert retry.consume_and_bind(issued.challenge_id, user).result is BindResult.CONSUMED
    assert count(database, "wallet_bindings") == 1


def test_an_unknown_commit_is_raised_and_the_readback_settles_it(make_store, user: UUID) -> None:  # noqa: ANN001
    lost, reader = make_store(_LostAfterCommit), make_store()
    wanted = request(user)
    with pytest.raises(CommitOutcomeUnknown):
        lost.issue_challenge(wanted)
    issued = reader.read_challenge(wanted.nonce_digest).challenge
    with pytest.raises(CommitOutcomeUnknown):
        lost.consume_and_bind(issued.challenge_id, user)
    state = reader.read_challenge(wanted.nonce_digest)
    assert state.consumed_at is not None and state.version == 1
    assert reader.consume_and_bind(issued.challenge_id, user).result is BindResult.CONSUMED
    assert reader.read_challenge(b"\x99" * 32) is None


# --- the schema itself ----------------------------------------------------------------


def refused(database: Engine, statement: str, **parameters: object) -> str:
    with pytest.raises(DBAPIError) as caught:
        with database.begin() as c:
            c.execute(text(statement), parameters)
    return caught.value.orig.diag.constraint_name


def test_bindings_and_challenges_change_only_once_and_only_one_way(store, database: Engine, user: UUID) -> None:  # noqa: ANN001
    assert bind(store, user).result is BindResult.BOUND
    for statement in (
        "UPDATE wallet_bindings SET address = decode(repeat('77', 20), 'hex')",
        "UPDATE wallet_bindings SET version = 7",
    ):
        assert refused(database, statement) == "trg_wallet_bindings_guard", statement
    for statement in (
        "UPDATE wallet_challenges SET consumed_at = NULL",
        "UPDATE wallet_challenges SET message = 'other'",
    ):
        assert refused(database, statement) == "trg_wallet_challenges_guard", statement
    insert = (
        "INSERT INTO wallet_bindings (id, user_id, chain_id, address, version)"
        " VALUES (gen_random_uuid(), :user, 1, decode(repeat('88', 20), 'hex'), :version)"
    )
    assert refused(database, insert, user=user, version=2) == "trg_wallet_bindings_guard"  # versions start at 1
    with database.begin() as c:
        c.execute(text("UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp()"))
    assert refused(
        database, "UPDATE wallet_bindings SET state = 'ACTIVE', revoked_at = NULL"
    ) == "trg_wallet_bindings_guard"


def test_the_database_itself_refuses_a_late_consumption(store, database: Engine, user: UUID) -> None:  # noqa: ANN001
    store.issue_challenge(request(user, ttl=timedelta(milliseconds=50)))
    time.sleep(0.2)
    for instant in ("clock_timestamp()", "issued_at"):  # a backdated instant does not help either
        statement = f"UPDATE wallet_challenges SET consumed_at = {instant}"
        assert refused(database, statement) == "trg_wallet_challenges_guard", instant


def test_the_grant_matrix_is_exact(database: Engine) -> None:
    held = (
        "SELECT c.relname, p.privilege, string_agg(a.attname, ' ' ORDER BY a.attname) FROM pg_class c"
        " JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped"
        " CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE']) AS p(privilege)"
        " WHERE c.relname IN ('wallet_bindings', 'wallet_challenges')"
        " AND has_column_privilege(:role, c.oid, a.attnum, p.privilege) GROUP BY 1, 2"
    )
    with database.connect() as c:

        def matrix(role: str) -> dict[tuple[str, str], str]:
            return {(t, p): columns for t, p, columns in c.execute(text(held), {"role": role})}

        api = matrix("gpm_api_rw")
        assert {key for key in api if key[1] != "UPDATE"} == {
            (table, privilege)
            for table in ("wallet_bindings", "wallet_challenges")
            for privilege in ("SELECT", "INSERT")
        }
        assert {key: value for key, value in api.items() if key[1] == "UPDATE"} == {
            ("wallet_bindings", "UPDATE"): "revoked_at state",
            ("wallet_challenges", "UPDATE"): "consumed_at",
        }
        for role in ("gpm_manager_rw", "gpm_indexer_rw"):
            assert set(matrix(role)) == {("wallet_bindings", "SELECT")}, role
        for role in ("gpm_api_rw", "gpm_manager_rw", "gpm_indexer_rw"):
            for table in ("wallet_bindings", "wallet_challenges"):
                assert not c.execute(
                    text("SELECT has_table_privilege(:role, :table, 'DELETE')"), {"role": role, "table": table}
                ).scalar_one(), (role, table)


def test_the_downgrade_refuses_data_and_then_removes_everything(
    store, database: Engine, user: UUID, alembic_config: Config  # noqa: ANN001
) -> None:
    store.issue_challenge(request(user))
    with pytest.raises(RuntimeError):
        command.downgrade(alembic_config, PARENT)
    with database.begin() as c:
        c.execute(text("DELETE FROM wallet_challenges"))
    command.downgrade(alembic_config, PARENT)
    with database.connect() as c:
        tables = set(c.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars())
    assert not {"wallet_bindings", "wallet_challenges"} & tables
    command.upgrade(alembic_config, REVISION)
