"""What every ``WalletRateLimit`` and ``WalletTransport`` implementation must do.

An implementation is added by putting it into ``LIMITERS`` or ``TRANSPORTS``. Today both hold the test doubles of
``wallet_doubles`` only: the package has no implementation of either.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from test_wallet_service import ADDRESS
from wallet_doubles import (
    CHALLENGE_PATH,
    PROOF_PATH,
    AlwaysAdmitLimiter,
    ContractTransport,
    CountingLimiter,
)

from gpu_marketplace.chain_accounts.ports import BindResult, ChallengePurpose, IssuedChallenge
from gpu_marketplace.chain_accounts.siwe_v1 import ProofRefusal, to_eip55
from gpu_marketplace.chain_accounts.wallet_router import (
    Refusal,
    WalletOperation,
    WalletRateLimit,
    WalletRequestRefused,
    WalletTransport,
)
from gpu_marketplace.chain_accounts.wallet_service import ProofOutcome

LIMIT = 3  # test value
LIMITERS: list[Callable[[], WalletRateLimit]] = [AlwaysAdmitLimiter, lambda: CountingLimiter(LIMIT)]
TRANSPORTS: list[Callable[[], WalletTransport]] = [ContractTransport]
REFUSED = [*(result for result in BindResult if result is not BindResult.BOUND), *ProofRefusal]


@pytest.fixture(params=LIMITERS, ids=["r1-always-admit", "r2-counting"])
def limiter(request: pytest.FixtureRequest) -> WalletRateLimit:
    return request.param()


@pytest.fixture(params=TRANSPORTS, ids=["contract"])
def transport(request: pytest.FixtureRequest) -> WalletTransport:
    return request.param()


@pytest.mark.parametrize("operation", list(WalletOperation))
def test_a_limiter_admits_a_first_call_and_answers_a_boolean(
    limiter: WalletRateLimit, operation: WalletOperation
) -> None:
    account = uuid4()
    answers = [limiter.admit(account, operation) for _ in range(LIMIT * 3)]

    assert answers[0] is True
    assert all(type(answer) is bool for answer in answers)


def test_one_account_or_operation_does_not_use_up_another(limiter: WalletRateLimit) -> None:
    account = uuid4()
    for _ in range(LIMIT * 3):
        limiter.admit(account, WalletOperation.CHALLENGE)

    assert limiter.admit(account, WalletOperation.PROOF) is True
    assert limiter.admit(uuid4(), WalletOperation.CHALLENGE) is True


def test_concurrent_calls_all_get_a_boolean(limiter: WalletRateLimit) -> None:
    account = uuid4()
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda _: limiter.admit(account, WalletOperation.PROOF), range(200)))

    assert {type(answer) for answer in answers} == {bool}


def test_the_counting_double_admits_exactly_its_limit_under_concurrency() -> None:
    counting, account = CountingLimiter(LIMIT), uuid4()
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda _: counting.admit(account, WalletOperation.PROOF), range(200)))

    assert answers.count(True) == LIMIT


def test_a_transport_has_public_paths_and_success_statuses(transport: WalletTransport) -> None:
    assert transport.challenge_path.startswith("/api/v1/") and transport.proof_path.startswith("/api/v1/")
    assert transport.challenge_path != transport.proof_path
    assert {transport.challenge_status, transport.bound_status} <= {200, 201}
    assert transport.unauthenticated_code


@pytest.mark.parametrize("status", REFUSED, ids=lambda status: status.value)
def test_a_transport_refuses_every_status_without_a_401(
    transport: WalletTransport, status: BindResult | ProofRefusal
) -> None:
    refusal = transport.refuse_outcome(status)

    # A refused proof is never read as an expired session.
    assert isinstance(refusal, Refusal) and 400 <= refusal.status < 500 and refusal.status != 401


@pytest.mark.parametrize("parser", ["parse_challenge", "parse_proof"])
@pytest.mark.parametrize("body", [{}, {"unknown": "x"}, {"address": 1, "challenge_id": None, "message": []}])
def test_a_transport_refuses_a_body_it_does_not_accept(
    transport: WalletTransport, parser: str, body: dict[str, object]
) -> None:
    with pytest.raises(WalletRequestRefused):
        getattr(transport, parser)(body)


def test_the_approved_paths_statuses_and_codes() -> None:
    approved = ContractTransport()
    limited = approved.refuse_rate_limited()

    assert (CHALLENGE_PATH, approved.challenge_status) == ("/api/v1/wallet/challenges", 201)
    assert (PROOF_PATH, approved.bound_status) == ("/api/v1/wallet/bindings", 200)
    assert approved.unauthenticated_code == "UNAUTHORIZED"
    assert (limited.status, limited.code) == (429, "RATE_LIMITED")
    table = {status.value: approved.refuse_outcome(status) for status in REFUSED}
    assert {name: (refusal.status, refusal.code) for name, refusal in table.items()} == {
        "NOT_FOUND": (404, "WALLET_CHALLENGE_NOT_FOUND"),
        "CONSUMED": (409, "WALLET_CHALLENGE_CONSUMED"),
        "EXPIRED": (409, "WALLET_CHALLENGE_EXPIRED"),
        "CHALLENGE_EXPIRED": (409, "WALLET_CHALLENGE_EXPIRED"),
        "STALE_VERSION": (409, "WALLET_BINDING_STALE"),
        "PURPOSE_MISMATCH": (409, "WALLET_BINDING_STALE"),
        "ADDRESS_IN_USE": (409, "WALLET_ADDRESS_IN_USE"),
        "MESSAGE_MISMATCH": (422, "WALLET_PROOF_INVALID"),
        "SIGNATURE_LENGTH": (422, "WALLET_PROOF_INVALID"),
        "SIGNATURE_V": (422, "WALLET_PROOF_INVALID"),
        "SIGNATURE_SCALAR": (422, "WALLET_PROOF_INVALID"),
        "SIGNATURE_HIGH_S": (422, "WALLET_PROOF_INVALID"),
        "RECOVERY_FAILED": (422, "WALLET_PROOF_INVALID"),
        "SIGNER_MISMATCH": (422, "WALLET_PROOF_INVALID"),
    }


def test_the_approved_request_dtos() -> None:
    approved, challenge_id = ContractTransport(), uuid4()
    address = to_eip55(ADDRESS)
    proof = {"challenge_id": str(challenge_id), "message": "a\nb", "signature": "0x" + "Ab" * 65}

    assert approved.parse_challenge({"address": address}) == ADDRESS
    parsed = approved.parse_proof(proof)
    assert (parsed.challenge_id, parsed.message, parsed.signature) == (challenge_id, "a\nb", b"\xab" * 65)

    refused = [
        (approved.parse_challenge, {"address": address.lower()}, "VALIDATION_ERROR"),
        (approved.parse_challenge, {"address": "0x" + "0" * 40}, "VALIDATION_ERROR"),
        (approved.parse_challenge, {"address": address, "purpose": "BIND"}, "UNKNOWN_FIELD"),
        (approved.parse_proof, proof | {"challenge_id": str(challenge_id).upper()}, "VALIDATION_ERROR"),
        (approved.parse_proof, proof | {"challenge_id": str(UUID(int=1))}, "VALIDATION_ERROR"),
        (approved.parse_proof, proof | {"signature": "ab" * 65}, "VALIDATION_ERROR"),
        (approved.parse_proof, proof | {"signature": "0x" + "ab" * 64}, "VALIDATION_ERROR"),
        (approved.parse_proof, proof | {"address": address}, "UNKNOWN_FIELD"),
    ]
    for parse, body, code in refused:
        with pytest.raises(WalletRequestRefused) as caught:
            parse(body)
        assert caught.value.refusal.code == code, body


def test_the_approved_response_dtos() -> None:
    approved = ContractTransport()
    challenge_id, binding_id = uuid4(), uuid4()
    at = datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=UTC)

    assert approved.render_challenge(IssuedChallenge(challenge_id, at, at, "text")) == {
        "challenge_id": str(challenge_id),
        "message": "text",
        "expires_at": "2026-01-02T03:04:05.123000Z",
    }
    assert approved.render_bound(ProofOutcome(BindResult.BOUND, binding_id, 2, ChallengePurpose.REBIND)) == {
        "binding_id": str(binding_id),
        "version": 2,
        "purpose": "REBIND",
    }
