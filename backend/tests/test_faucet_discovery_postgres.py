"""``PostgresFaucetStore.read_reserved_page`` (the read behind #338's ``ReservedClaimDiscovery``) and the uint256 mint amount.

Real PostgreSQL at ``0030`` through the store tests' own fixtures; ``gpm_api_app`` and ``gpm_manager_app`` do every
call. Skipped with the shared NOT_RUN reason when no disposable cluster is set. The concrete class of the TV3 port is
not imported here: it is not on main yet, so this proves the read, the cursor and the timeout and lock boundary only.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker
from test_faucet_store_postgres import (  # noqa: F401 - fixtures
    CHAIN,
    EPOCH,
    LIMITS,
    OTHER_TOKEN,
    TOKEN,
    call,
    close_action,
    counts,
    database,
    make_finisher,
    make_store,
    new_account,
    reserve,
    store,
)
from test_rollout_readiness_postgres import API_LOGIN, logins, owner, rolled_out, script  # noqa: F401 - fixtures

from gpu_marketplace.chain_accounts.ports import FaucetLimits, FinishResult, ReserveResult
from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey
from gpu_marketplace.faucet.eligibility import decide
from gpu_marketplace.repositories.faucet import (
    MAX_RESERVED_PAGE,
    FaucetStoreUnavailable,
    PostgresFaucetStore,
    ReservedClaim,
    decode_reserved_cursor,
    encode_reserved_cursor,
)
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, PostgresUnitOfWork

HUNDRED_TOKENS = 100 * 10**18  # above BIGINT (2**63 - 1), far below uint256


def reserve_in(store: PostgresFaucetStore, database: Engine, *, epoch: int, token: DeploymentKey = TOKEN) -> bytes:
    made = call(new_account(database), claim_epoch=epoch, expires=epoch * 86400 + 3600, token=token)
    assert reserve(store, made).result is ReserveResult.RESERVED
    return made.action.action_id


def traverse(reader: PostgresFaucetStore, deployment: DeploymentKey, limit: int) -> list[list[ReservedClaim]]:
    pages: list[list[ReservedClaim]] = []
    cursor: bytes | None = None
    while True:
        page = reader.read_reserved_page(deployment, cursor, limit)
        assert len(page.items) <= limit
        if page.next_cursor is not None:
            assert page.items and len(page.next_cursor) <= 64
        pages.append(list(page.items))
        if page.next_cursor is None:
            return pages
        cursor = page.next_cursor


# --- the uint256 mint amount ----------------------------------------------------------


def test_fd01_a_mint_of_one_hundred_tokens_is_accepted_and_stored_exactly(
    make_store: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    unit = make_store()._unit
    big = PostgresFaucetStore(unit, decide, HUNDRED_TOKENS)
    limits = FaucetLimits(amount=HUNDRED_TOKENS, cooldown=timedelta(hours=1), daily_cap=2 * HUNDRED_TOKENS)
    made = call(new_account(database))
    assert reserve(big, made, limits).result is ReserveResult.RESERVED
    with database.connect() as connection:
        stored = connection.execute(text("SELECT amount FROM faucet_claims")).scalar_one()
    assert int(stored) == HUNDRED_TOKENS
    second = call(new_account(database))
    assert reserve(big, second, limits).result is ReserveResult.RESERVED  # the sum of both is the cap, not above it
    third = call(new_account(database))
    assert reserve(big, third, limits).result is ReserveResult.CAP_REACHED


def test_fd01_the_largest_uint256_amount_is_accepted_and_one_more_is_refused(
    make_store: Callable[..., PostgresFaucetStore],
) -> None:
    unit = make_store()._unit
    PostgresFaucetStore(unit, decide, 2**256 - 1)
    for value in (0, -1, 2**256, True):
        with pytest.raises(ChainValueError):
            PostgresFaucetStore(unit, decide, value)


# --- the read -------------------------------------------------------------------------


def test_fd02_a_traversal_lists_every_reserved_claim_of_the_deployment_once_in_order(
    store: PostgresFaucetStore, database: Engine
) -> None:
    expected = sorted(
        (epoch, reserve_in(store, database, epoch=epoch))
        for epoch in (EPOCH + 2, EPOCH, EPOCH + 1, EPOCH, EPOCH + 2, EPOCH + 1)
    )
    reserve_in(store, database, epoch=EPOCH, token=OTHER_TOKEN)  # another deployment is never listed
    for limit in (1, 2, 4, 6, 7, MAX_RESERVED_PAGE):
        pages = traverse(store, TOKEN, limit)
        listed = [item.claim_id for page in pages for item in page]
        assert listed == [claim for _, claim in expected]
        assert all(item.version == 1 and item.expires_at > 0 for page in pages for item in page)
        assert all(page for page in pages[:-1])  # only the last page may be empty, and a full last page ends cleanly
    assert traverse(store, TOKEN, 6)[-1] != [] and len(traverse(store, TOKEN, 6)) == 1  # exactly full: no extra page


def test_fd02_a_traversal_ends_with_no_cursor_and_an_unknown_deployment_is_an_empty_page(
    store: PostgresFaucetStore, database: Engine
) -> None:
    reserve_in(store, database, epoch=EPOCH)
    assert store.read_reserved_page(DeploymentKey(CHAIN, b"\x99" * 20, b"\x98" * 32), None, 10).items == ()
    assert store.read_reserved_page(DeploymentKey(CHAIN, b"\x99" * 20, b"\x98" * 32), None, 10).next_cursor is None


def test_fd03_a_finished_claim_is_not_listed_and_a_claim_reserved_behind_the_cursor_waits_for_the_next_traversal(
    store: PostgresFaucetStore, make_finisher: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    first = reserve_in(store, database, epoch=EPOCH)
    second = reserve_in(store, database, epoch=EPOCH + 1)
    third = reserve_in(store, database, epoch=EPOCH + 2)
    page = store.read_reserved_page(TOKEN, None, 1)
    assert [item.claim_id for item in page.items] == [first] and page.next_cursor is not None
    close_action(database, second, "SUCCEEDED")
    assert make_finisher().finish_claim(second, 1) is FinishResult.MINTED  # leaves RESERVED between the pages
    behind = reserve_in(store, database, epoch=EPOCH - 1)  # sorts before the cursor: not part of this traversal
    rest = store.read_reserved_page(TOKEN, page.next_cursor, 10)
    assert [item.claim_id for item in rest.items] == [third] and rest.next_cursor is None
    again = [item.claim_id for page in traverse(store, TOKEN, 10) for item in page]
    assert sorted(again) == sorted([first, third, behind])  # the next traversal finds it


def test_fd04_the_version_read_is_the_version_the_finisher_needs(
    store: PostgresFaucetStore, make_finisher: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    claim = reserve_in(store, database, epoch=EPOCH)
    close_action(database, claim, "NOT_APPLICABLE")
    item = store.read_reserved_page(TOKEN, None, 1).items[0]
    assert (item.claim_id, item.version) == (claim, 1)
    assert make_finisher().finish_claim(item.claim_id, item.version) is FinishResult.RELEASED
    assert store.read_reserved_page(TOKEN, None, 1).items == ()


@pytest.mark.parametrize(
    "bad",
    [b"", b"\x00" * 39, b"\x00" * 41, b"\x00" * 64, "text", 7],
)
def test_fd05_a_malformed_cursor_is_refused_before_any_read(
    store: PostgresFaucetStore, database: Engine, bad: object
) -> None:
    reserve_in(store, database, epoch=EPOCH)
    before = counts(database)
    with pytest.raises(ChainValueError):
        store.read_reserved_page(TOKEN, bad, 5)  # type: ignore[arg-type]
    assert counts(database) == before


@pytest.mark.parametrize("limit", [0, -1, MAX_RESERVED_PAGE + 1, True, 1.5, "5"])
def test_fd05_a_limit_outside_one_to_the_page_ceiling_is_refused(store: PostgresFaucetStore, limit: object) -> None:
    with pytest.raises(ChainValueError):
        store.read_reserved_page(TOKEN, None, limit)  # type: ignore[arg-type]


def test_fd05_a_wrong_deployment_is_refused(store: PostgresFaucetStore) -> None:
    with pytest.raises(ChainValueError):
        store.read_reserved_page("deployment", None, 5)  # type: ignore[arg-type]


def test_fd05_the_cursor_round_trips_and_stays_inside_the_port_bound() -> None:
    cursor = encode_reserved_cursor(EPOCH, b"\x07" * 32)
    assert len(cursor) <= 64 and decode_reserved_cursor(cursor) == (EPOCH, b"\x07" * 32)
    top = encode_reserved_cursor(2**63 - 1, b"\xff" * 32)
    assert decode_reserved_cursor(top) == (2**63 - 1, b"\xff" * 32)
    with pytest.raises(ChainValueError):
        decode_reserved_cursor(b"\xff" * 40)  # an epoch above BIGINT is not a cursor this store ever issued


# --- boundary: no lock, no write, bounded, sanitized ----------------------------------


def test_fd06_the_read_neither_waits_for_nor_takes_a_lock_and_writes_nothing(
    store: PostgresFaucetStore, database: Engine
) -> None:
    claim = reserve_in(store, database, epoch=EPOCH)
    before = counts(database)
    with database.begin() as holder:
        # what a reservation, a finish and a claim readback hold: the claim row, the claim lock and the key lock
        holder.execute(text("SELECT 1 FROM faucet_claims WHERE claim_id = :c FOR UPDATE"), {"c": claim})
        holder.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:n, 0))"), {"n": f"faucet-claim:{claim.hex()}"})
        started = time.monotonic()
        page = store.read_reserved_page(TOKEN, None, 5)
        assert time.monotonic() - started < 5
        assert [item.claim_id for item in page.items] == [claim]
        with database.connect() as watcher:  # the read left no advisory lock or open transaction behind
            held = watcher.execute(
                text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted AND pid <> pg_backend_pid()")
            ).scalar_one()
        assert held == 1  # only the holder's
    assert counts(database) == before


def test_fd07_a_database_that_cannot_answer_is_unavailable_and_carries_no_detail(
    store: PostgresFaucetStore, database: Engine
) -> None:
    reserve_in(store, database, epoch=EPOCH)
    with database.begin() as connection:
        connection.exec_driver_sql("REVOKE SELECT (state) ON faucet_claims FROM gpm_api_rw")
    with pytest.raises(FaucetStoreUnavailable) as caught:
        store.read_reserved_page(TOKEN, None, 5)
    text_of = repr(caught.value) + str(caught.value)
    assert "faucet_claims" not in text_of and "state" not in text_of
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_fd07_a_statement_that_runs_past_its_timeout_is_unavailable_not_a_hang(
    database: Engine, logins
) -> None:  # noqa: ANN001
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    unit = PostgresUnitOfWork(sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=1000, statement_timeout_ms=50)
    slow = PostgresFaucetStore(unit, decide, LIMITS.amount)
    with database.begin() as connection:
        # the read cannot start while the table is locked, so only its own timeout ends the wait
        connection.exec_driver_sql("LOCK TABLE faucet_claims IN ACCESS EXCLUSIVE MODE")
        started = time.monotonic()
        with pytest.raises(FaucetStoreUnavailable):
            slow.read_reserved_page(TOKEN, None, 5)
        assert time.monotonic() - started < 5
