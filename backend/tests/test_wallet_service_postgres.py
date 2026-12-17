"""``chain_accounts/wallet_service.py`` over ``PostgresWalletStore`` as ``gpm_api_app`` on real PostgreSQL.

Signatures are real, made with a throwaway test key. The store judges expiry with the database clock, so only times
clearly before and clearly after it are checked here; the exact boundary is the unit test's. Only the disposable
cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from coincurve import PrivateKey
from sqlalchemy.engine import Engine
from test_rollout_readiness_postgres import logins, owner, rolled_out, script  # noqa: F401 - fixtures
from test_wallet_store_postgres import (  # noqa: F401 - database, make_store, store and user are fixtures
    CHAIN,
    _LostAfterCommit,
    _LostWithRollback,
    count,
    database,
    make_store,
    new_user,
    store,
    user,
)

from gpu_marketplace.chain_accounts.ports import BindResult, ChallengePurpose, IssuedChallenge
from gpu_marketplace.chain_accounts.recovery_adapter import CoincurveAddressRecovery
from gpu_marketplace.chain_accounts.siwe_v1 import ProofRefusal, erc191_digest, keccak256
from gpu_marketplace.chain_accounts.wallet_service import (
    ProofOutcome,
    WalletConfig,
    WalletService,
    WalletUnavailable,
)
from gpu_marketplace.repositories.wallet import PostgresWalletStore

CONFIG = WalletConfig(
    chain_id=CHAIN,
    domain="marketplace.test",
    uri="https://marketplace.test/wallet",
    challenge_ttl=timedelta(minutes=5),
)


def _address(key: PrivateKey) -> bytes:
    return keccak256(key.public_key.format(compressed=False)[1:])[12:]


KEY, OTHER_KEY = PrivateKey(b"\x01" * 32), PrivateKey(b"\x02" * 32)


def _service(wallets: PostgresWalletStore, config: WalletConfig = CONFIG, **options: object) -> WalletService:
    return WalletService(wallets, config, CoincurveAddressRecovery(), **options)  # type: ignore[arg-type]


def _prove(service: WalletService, who: UUID, issued: IssuedChallenge, key: PrivateKey = KEY) -> ProofOutcome:
    signature = key.sign_recoverable(erc191_digest(issued.message), hasher=None)
    signature = signature[:64] + bytes([signature[64] + 27])
    return service.prove_and_bind(who, issued.challenge_id, issued.message, signature)


def test_bind_replay_and_rebind(store: PostgresWalletStore, database: Engine, user: UUID) -> None:  # noqa: F811
    service = _service(store)
    issued = service.issue_challenge(user, _address(KEY))
    first = _prove(service, user, issued)
    assert (first.status, first.version, first.purpose) == (BindResult.BOUND, 1, ChallengePurpose.BIND)
    assert _prove(service, user, issued) == ProofOutcome(BindResult.CONSUMED)

    second = _prove(service, user, service.issue_challenge(user, _address(OTHER_KEY)), OTHER_KEY)
    assert (second.status, second.version, second.purpose) == (BindResult.BOUND, 2, ChallengePurpose.REBIND)
    assert store.read_binding(user, CHAIN).binding_id == second.binding_id


def test_refusals_of_the_store_and_of_the_proof(store: PostgresWalletStore, database: Engine, user: UUID) -> None:  # noqa: F811
    service, stranger = _service(store), new_user(database)
    issued = service.issue_challenge(user, _address(KEY))
    assert _prove(service, stranger, issued) == ProofOutcome(BindResult.NOT_FOUND)
    assert _prove(service, user, issued, OTHER_KEY) == ProofOutcome(ProofRefusal.SIGNER_MISMATCH)
    assert _prove(service, user, issued).status is BindResult.BOUND

    taken = service.issue_challenge(stranger, _address(KEY))
    assert _prove(service, stranger, taken) == ProofOutcome(BindResult.ADDRESS_IN_USE)
    assert count(database, "wallet_bindings") == 1


def test_before_and_after_expiry_by_the_database_clock(
    store: PostgresWalletStore,  # noqa: F811
    database: Engine,  # noqa: F811
    user: UUID,  # noqa: F811
) -> None:
    before = _service(store)
    assert _prove(before, user, before.issue_challenge(user, _address(KEY))).status is BindResult.BOUND

    # A service clock that lags cannot extend a challenge: the database still refuses it.
    short = _service(
        store,
        WalletConfig(CHAIN, CONFIG.domain, CONFIG.uri, timedelta(milliseconds=50)),
        clock=lambda: datetime.now(UTC) - timedelta(hours=1),
    )
    issued = short.issue_challenge(user, _address(OTHER_KEY))
    time.sleep(0.2)
    assert _prove(short, user, issued, OTHER_KEY) == ProofOutcome(BindResult.EXPIRED)
    assert count(database, "wallet_bindings") == 1


def test_unknown_commits_are_settled_by_the_readback(make_store, database: Engine, user: UUID) -> None:  # noqa: F811
    lost = _service(make_store(_LostAfterCommit))
    issued = lost.issue_challenge(user, _address(KEY))
    outcome = _prove(lost, user, issued)

    assert (outcome.status, outcome.version) == (BindResult.BOUND, 1)
    assert make_store().read_binding(user, CHAIN).binding_id == outcome.binding_id
    assert count(database, "wallet_challenges") == 1 and count(database, "wallet_bindings") == 1


def test_an_unknown_consumption_that_rolled_back_leaves_the_challenge_usable(
    make_store,  # noqa: F811
    database: Engine,  # noqa: F811
    user: UUID,  # noqa: F811
) -> None:
    lost, retry = _service(make_store(_LostWithRollback)), _service(make_store())
    with pytest.raises(WalletUnavailable):
        lost.issue_challenge(user, _address(KEY))
    assert count(database, "wallet_challenges") == 0

    issued = retry.issue_challenge(user, _address(KEY))
    with pytest.raises(WalletUnavailable):
        _prove(lost, user, issued)
    assert count(database, "wallet_bindings") == 0
    assert _prove(retry, user, issued).status is BindResult.BOUND
