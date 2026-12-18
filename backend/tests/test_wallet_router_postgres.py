"""``chain_accounts/wallet_router.py`` over ``PostgresWalletStore`` as ``gpm_api_app`` on real PostgreSQL.

The transport is the production ``WalletHttpTransport`` and the bound tests use the production R2 limiter; the default
limiter and the principal dependency are stubs, so user JWTs are not covered here. The router is included in a test application only. Only the disposable cluster that passes
``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from coincurve import PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from test_rollout_readiness_postgres import logins, owner, rolled_out, script  # noqa: F401 - fixtures
from test_wallet_store_postgres import (  # noqa: F401 - database, make_store and user are fixtures
    CHAIN,
    _LostAfterCommit,
    _LostWithRollback,
    count,
    database,
    make_store,
    new_user,
    user,
)
from wallet_doubles import CHALLENGE_PATH, CURRENT_PATH, PROOF_PATH, AlwaysAdmitLimiter

from gpu_marketplace.chain_accounts.recovery_adapter import CoincurveAddressRecovery
from gpu_marketplace.chain_accounts.siwe_v1 import erc191_digest, keccak256, to_eip55
from gpu_marketplace.chain_accounts.wallet_limiter import InProcessWalletRateLimit
from gpu_marketplace.chain_accounts.wallet_router import WalletRateLimit, create_wallet_router
from gpu_marketplace.chain_accounts.wallet_service import WalletConfig
from gpu_marketplace.chain_accounts.wallet_transport import WalletHttpTransport
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.repositories.unit_of_work import PostgresUnitOfWork

# Test values. The lifetime, domain, URI and body limit of a deployment are configuration.
TTL = timedelta(minutes=5)
BODY_LIMIT = 4096
KEY, OTHER_KEY = PrivateKey(b"\x01" * 32), PrivateKey(b"\x02" * 32)


def _address(key: PrivateKey) -> str:
    return to_eip55(keccak256(key.public_key.format(compressed=False)[1:])[12:])


class Api:
    """One account's requests to the router. ``who`` can be changed to another account."""

    def __init__(self, client: TestClient, who: UUID) -> None:
        self.client = client
        self.who = who

    def challenge(self, key: PrivateKey = KEY):
        return self.client.post(CHALLENGE_PATH, json={"address": _address(key)})

    def issued(self, key: PrivateKey = KEY) -> dict[str, str]:
        response = self.challenge(key)
        assert response.status_code == 201, response.text
        return response.json()

    def prove(self, issued: dict[str, str], key: PrivateKey = KEY):
        signature = key.sign_recoverable(erc191_digest(issued["message"]), hasher=None)
        body = {
            "challenge_id": issued["challenge_id"],
            "message": issued["message"],
            "signature": "0x" + (signature[:64] + bytes([signature[64] + 27])).hex(),
        }
        return self.client.post(PROOF_PATH, json=body)

    def current(self):
        return self.client.get(CURRENT_PATH)


Build = Callable[..., Api]


@pytest.fixture
def api(make_store, user: UUID) -> Iterator[Build]:  # noqa: F811
    clients: list[TestClient] = []

    def build(
        unit_class: type[PostgresUnitOfWork] = PostgresUnitOfWork,
        *,
        ttl: timedelta = TTL,
        limiter: WalletRateLimit | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> Api:
        app = FastAPI()
        client = TestClient(app)
        built = Api(client, user)
        app.include_router(
            create_wallet_router(
                wallets=make_store(unit_class),
                config=WalletConfig(CHAIN, "marketplace.test", "https://marketplace.test/wallet", ttl),
                recovery=CoincurveAddressRecovery(),
                clock=clock,
                principal_dependency=lambda: AuthenticatedPrincipal(user_id=built.who, role="CLIENT"),
                rate_limit=limiter or AlwaysAdmitLimiter(),
                transport=WalletHttpTransport(),
                max_body_bytes=BODY_LIMIT,
            )
        )
        clients.append(client)
        return built

    yield build
    for client in clients:
        client.close()


def _bound(response: Any) -> tuple[int, str]:
    assert response.status_code == 200, response.text
    return response.json()["version"], response.json()["purpose"]


def _refused(response: Any, status: int, code: str) -> None:
    assert (response.status_code, response.json()["error"]["code"]) == (status, code), response.text
    assert response.headers["Cache-Control"] == "no-store"


def test_bind_replay_and_rebind(api: Build, database: Engine) -> None:  # noqa: F811
    wallet = api()
    issued = wallet.issued()

    assert _bound(wallet.prove(issued)) == (1, "BIND")
    _refused(wallet.prove(issued), 409, "WALLET_CHALLENGE_CONSUMED")
    assert _bound(wallet.prove(wallet.issued(OTHER_KEY), OTHER_KEY)) == (2, "REBIND")
    assert count(database, "wallet_bindings") == 2


def test_another_account_cannot_use_a_challenge_or_take_a_bound_address(api: Build, database: Engine) -> None:  # noqa: F811
    wallet = api()
    owner_id, stranger = wallet.who, new_user(database)
    issued = wallet.issued()

    wallet.who = stranger
    _refused(wallet.prove(issued), 404, "WALLET_CHALLENGE_NOT_FOUND")
    assert count(database, "wallet_bindings") == 0

    wallet.who = owner_id
    _refused(wallet.prove(issued, OTHER_KEY), 422, "WALLET_PROOF_INVALID")
    assert _bound(wallet.prove(issued)) == (1, "BIND")

    wallet.who = stranger
    _refused(wallet.prove(wallet.issued()), 409, "WALLET_ADDRESS_IN_USE")
    assert count(database, "wallet_bindings") == 1


def test_a_challenge_issued_before_another_bind_is_stale(api: Build, database: Engine) -> None:  # noqa: F811
    wallet = api()
    first, second = wallet.issued(), wallet.issued(OTHER_KEY)

    assert _bound(wallet.prove(first)) == (1, "BIND")
    _refused(wallet.prove(second, OTHER_KEY), 409, "WALLET_BINDING_STALE")
    assert count(database, "wallet_bindings") == 1


@pytest.mark.parametrize("lag", [timedelta(0), timedelta(hours=1)], ids=["service-clock", "database-clock"])
def test_an_expired_challenge_never_binds(api: Build, database: Engine, lag: timedelta) -> None:  # noqa: F811
    # With a lagging service clock only the database refuses it.
    wallet = api(ttl=timedelta(milliseconds=50), clock=lambda: datetime.now(UTC) - lag)
    issued = wallet.issued()
    time.sleep(0.2)

    _refused(wallet.prove(issued), 409, "WALLET_CHALLENGE_EXPIRED")
    assert count(database, "wallet_bindings") == 0


def test_a_lost_commit_answer_is_settled_by_the_readback(api: Build, database: Engine) -> None:  # noqa: F811
    wallet = api(_LostAfterCommit)

    assert _bound(wallet.prove(wallet.issued())) == (1, "BIND")
    assert count(database, "wallet_challenges") == 1 and count(database, "wallet_bindings") == 1


def test_a_rolled_back_unknown_commit_is_503_and_can_be_retried(api: Build, database: Engine) -> None:  # noqa: F811
    lost, retry = api(_LostWithRollback), api()

    _refused(lost.challenge(), 503, "DEPENDENCY_UNAVAILABLE")
    assert count(database, "wallet_challenges") == 0
    issued = retry.issued()
    _refused(lost.prove(issued), 503, "DEPENDENCY_UNAVAILABLE")
    assert count(database, "wallet_bindings") == 0
    assert _bound(retry.prove(issued)) == (1, "BIND")


class _Time:
    def __init__(self) -> None:
        self.now = 500.0

    def __call__(self) -> float:
        return self.now


def _limiter(time_source: _Time, *, requests: int = 1, entries: int = 2) -> InProcessWalletRateLimit:
    return InProcessWalletRateLimit(
        window=timedelta(seconds=60), max_requests=requests, max_entries=entries, monotonic=time_source
    )


def test_a_refused_rate_limit_writes_no_row(api: Build, database: Engine) -> None:  # noqa: F811
    wallet = api(limiter=_limiter(_Time()))
    wallet.issued()

    response = wallet.challenge()

    _refused(response, 429, "RATE_LIMITED")
    assert "Retry-After" not in response.headers
    assert count(database, "wallet_challenges") == 1


def test_limiter_bounds_hold_over_many_accounts_without_reopening_a_blocked_one(
    api: Build,
    database: Engine,  # noqa: F811
) -> None:
    time_source = _Time()
    wallet = api(limiter=_limiter(time_source, requests=1, entries=2))
    owner_id, second, third = wallet.who, new_user(database), new_user(database)
    wallet.issued()
    _refused(wallet.challenge(), 429, "RATE_LIMITED")  # the owner is blocked for this window

    wallet.who = second
    wallet.issued()  # the table now holds two live entries
    wallet.who = third
    _refused(wallet.challenge(), 429, "RATE_LIMITED")  # no room: refused, no live entry was evicted
    wallet.who = owner_id
    _refused(wallet.challenge(), 429, "RATE_LIMITED")  # pressure did not reopen the blocked account

    assert count(database, "wallet_challenges") == 2
    time_source.now += 60
    assert wallet.challenge().status_code == 201  # only the end of the window reopens it


def test_the_current_binding_is_read_from_the_database(api: Build, database: Engine) -> None:  # noqa: F811
    wallet = api()
    _refused(wallet.current(), 404, "NOT_FOUND")

    assert _bound(wallet.prove(wallet.issued())) == (1, "BIND")
    first = wallet.current()
    assert first.status_code == 200, first.text
    assert first.headers["Cache-Control"] == "no-store"
    assert set(first.json()) == {"binding_id", "version", "address", "chain_id"}
    assert (first.json()["version"], first.json()["address"], first.json()["chain_id"]) == (1, _address(KEY), CHAIN)

    assert _bound(wallet.prove(wallet.issued(OTHER_KEY), OTHER_KEY)) == (2, "REBIND")
    second = wallet.current().json()
    assert (second["version"], second["address"]) == (2, _address(OTHER_KEY))
    assert second["binding_id"] != first.json()["binding_id"]


def test_another_account_reads_its_own_binding_only(api: Build, database: Engine) -> None:  # noqa: F811
    wallet = api()
    owner_id, stranger = wallet.who, new_user(database)
    assert _bound(wallet.prove(wallet.issued())) == (1, "BIND")

    wallet.who = stranger
    response = wallet.current()
    _refused(response, 404, "NOT_FOUND")
    assert _address(KEY) not in response.text

    wallet.who = owner_id
    assert wallet.current().json()["address"] == _address(KEY)


def test_after_an_unknown_commit_the_current_binding_is_the_authority(
    api: Build,
    database: Engine,  # noqa: F811
) -> None:
    lost, retry = api(_LostWithRollback), api()
    issued = retry.issued()

    _refused(lost.prove(issued), 503, "DEPENDENCY_UNAVAILABLE")
    _refused(retry.current(), 404, "NOT_FOUND")  # the rollback is visible to the owner
    assert _bound(retry.prove(issued)) == (1, "BIND")

    committed = api(_LostAfterCommit)
    other = committed.issued(OTHER_KEY)
    assert _bound(committed.prove(other, OTHER_KEY)) == (2, "REBIND")
    assert committed.current().json()["address"] == _address(OTHER_KEY)
    # CONSUMED alone does not say which wallet is current: the read does
    _refused(committed.prove(other, OTHER_KEY), 409, "WALLET_CHALLENGE_CONSUMED")
    assert committed.current().json()["version"] == 2


def test_the_current_binding_response_is_not_logged(
    api: Build,
    database: Engine,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    wallet = api()
    assert _bound(wallet.prove(wallet.issued())) == (1, "BIND")
    caplog.set_level(logging.DEBUG)
    caplog.clear()

    response = wallet.current()

    records = [repr(record.__dict__) for record in caplog.records if record.name.startswith("gpu_marketplace")]
    assert response.status_code == 200
    for text in records:
        assert _address(KEY) not in text and response.json()["binding_id"] not in text


def test_logs_and_refusals_carry_no_message_signature_or_address(
    api: Build,
    database: Engine,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    wallet = api()
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    issued = wallet.issued()
    signature = KEY.sign_recoverable(erc191_digest(issued["message"]), hasher=None)
    wrong = wallet.prove(issued, OTHER_KEY)
    assert wallet.prove(issued).status_code == 200
    replay = wallet.prove(issued)

    nonce = next(line for line in issued["message"].splitlines() if line.startswith("Nonce: "))[7:]
    records = [repr(record.__dict__) for record in caplog.records if record.name.startswith("gpu_marketplace")]
    for text in (wrong.text, replay.text, *records):
        for secret in (nonce, signature[:64].hex(), _address(KEY)):
            assert secret not in text
