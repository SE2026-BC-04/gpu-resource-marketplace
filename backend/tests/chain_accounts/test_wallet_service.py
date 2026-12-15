"""C-WALLET service over a STUB double of the B04A ``WalletStore`` port.

``StubWalletStore`` is not an adapter. It keeps rows in memory, takes no lock and uses the test's clock, so it shows
what the service does with each answer of the port and nothing about PostgreSQL; that is
``test_wallet_service_postgres.py``. Signatures are real, made with a throwaway test key.
"""

from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from coincurve import PrivateKey

from gpu_marketplace.chain_accounts.ports import (
    Binding,
    BindResult,
    ChallengePurpose,
    ChallengeState,
    CurrentBinding,
    IssuedChallenge,
    NewChallenge,
    StoredChallenge,
)
from gpu_marketplace.chain_accounts.recovery_adapter import CoincurveAddressRecovery
from gpu_marketplace.chain_accounts.siwe_v1 import ProofRefusal, erc191_digest, keccak256, to_eip55
from gpu_marketplace.chain_accounts.wallet_service import (
    ProofOutcome,
    WalletConfig,
    WalletService,
    WalletStoreConflict,
    WalletUnavailable,
)
from gpu_marketplace.common.chain_values import ChainValueError, CommitOutcomeUnknown

# Test values. The lifetime, domain and URI of a deployment are configuration.
CONFIG = WalletConfig(
    chain_id=31337, domain="marketplace.test", uri="https://marketplace.test/wallet", challenge_ttl=timedelta(minutes=5)
)
NOW = datetime(2026, 1, 2, 3, 4, 5, 123000, tzinfo=UTC)
RECOVERY = CoincurveAddressRecovery()


def _address(key: PrivateKey) -> bytes:
    return keccak256(key.public_key.format(compressed=False)[1:])[12:]


KEY, OTHER_KEY = PrivateKey(b"\x01" * 32), PrivateKey(b"\x02" * 32)
ADDRESS, OTHER_ADDRESS = _address(KEY), _address(OTHER_KEY)


def _sign(message: str, key: PrivateKey = KEY) -> bytes:
    signature = key.sign_recoverable(erc191_digest(message), hasher=None)
    return signature[:64] + bytes([signature[64] + 27])


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class StubWalletStore:
    """STUB, not an adapter: in-memory challenges and bindings, no lock, no transaction."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.challenges: dict[UUID, StoredChallenge] = {}
        self.digests: dict[bytes, UUID] = {}
        self.made: dict[UUID, CurrentBinding] = {}
        self.bindings: dict[tuple[UUID, int], CurrentBinding] = {}
        self.requests: list[NewChallenge] = []
        self.calls: list[str] = []
        self.failures: dict[str, Exception] = {}
        # "committed" applies the write and then loses the answer, "rolled_back" loses it without applying.
        self.lost: dict[str, str] = {}
        self.answer: Binding | None = None

    def _enter(self, name: str) -> None:
        self.calls.append(name)
        if name in self.failures:
            raise self.failures[name]

    def issue_challenge(self, challenge: NewChallenge) -> IssuedChallenge:
        self._enter("issue_challenge")
        self.requests.append(challenge)
        if self.lost.get("issue_challenge") == "rolled_back":
            raise CommitOutcomeUnknown
        challenge_id, expires_at = uuid4(), self.clock.now + challenge.ttl
        issued = IssuedChallenge(
            challenge_id, self.clock.now, expires_at, challenge.render(challenge_id, self.clock.now, expires_at)
        )
        self.challenges[challenge_id] = StoredChallenge(
            issued,
            challenge.user_id,
            challenge.chain_id,
            challenge.address,
            challenge.domain,
            challenge.purpose,
            challenge.binding_version,
            None,
        )
        self.digests[challenge.nonce_digest] = challenge_id
        if "issue_challenge" in self.lost:
            raise CommitOutcomeUnknown
        return issued

    def load_challenge(self, challenge_id: UUID, user_id: UUID) -> StoredChallenge | None:
        self._enter("load_challenge")
        stored = self.challenges.get(challenge_id)
        return stored if stored is not None and stored.user_id == user_id else None

    def read_binding(self, user_id: UUID, chain_id: int) -> CurrentBinding | None:
        self._enter("read_binding")
        return self.bindings.get((user_id, chain_id))

    def consume_and_bind(self, challenge_id: UUID, user_id: UUID) -> Binding:
        self._enter("consume_and_bind")
        if self.answer is not None:
            return self.answer
        if self.lost.get("consume_and_bind") == "rolled_back":
            raise CommitOutcomeUnknown
        stored = self.challenges[challenge_id]
        if stored.consumed_at is not None:
            return Binding(BindResult.CONSUMED, None, None)
        binding = CurrentBinding(uuid4(), stored.address, stored.binding_version + 1)
        self.challenges[challenge_id] = replace(stored, consumed_at=self.clock.now)
        self.made[challenge_id] = self.bindings[(user_id, stored.chain_id)] = binding
        if "consume_and_bind" in self.lost:
            raise CommitOutcomeUnknown
        return Binding(BindResult.BOUND, binding.binding_id, binding.version)

    def read_challenge(self, nonce_digest: bytes) -> ChallengeState | None:
        self._enter("read_challenge")
        challenge_id = self.digests.get(nonce_digest)
        if challenge_id is None:
            return None
        stored, binding = self.challenges[challenge_id], self.made.get(challenge_id)
        return ChallengeState(
            stored.challenge,
            stored.user_id,
            stored.consumed_at,
            None if binding is None else binding.binding_id,
            None if binding is None else binding.version,
        )


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(clock: Clock) -> StubWalletStore:
    return StubWalletStore(clock)


@pytest.fixture
def service(store: StubWalletStore, clock: Clock) -> WalletService:
    return WalletService(store, CONFIG, RECOVERY, clock=clock)


@pytest.fixture
def user() -> UUID:
    return uuid4()


def _nonce(message: str) -> str:
    return re.search(r"^Nonce: (.*)$", message, re.MULTILINE).group(1)


def _prove(service: WalletService, user: UUID, issued: IssuedChallenge, key: PrivateKey = KEY) -> ProofOutcome:
    return service.prove_and_bind(user, issued.challenge_id, issued.message, _sign(issued.message, key))


# --- configuration ----------------------------------------------------------------------


def test_configuration_has_no_default() -> None:
    with pytest.raises(TypeError):
        WalletConfig()  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "changes",
    [
        {"chain_id": 0},
        {"domain": ""},
        {"domain": "market place"},
        {"domain": "d" * 256},  # the column holds 255
        {"uri": "https://a.test/\nNonce: x"},
        {"challenge_ttl": timedelta(0)},
        {"challenge_ttl": timedelta(microseconds=999)},  # the store counts whole milliseconds
        {"challenge_ttl": 300},
    ],
)
def test_configuration_is_validated(changes: dict) -> None:
    with pytest.raises(ChainValueError):
        replace(CONFIG, **changes)


# --- issue ------------------------------------------------------------------------------


def test_a_first_challenge_is_a_bind_with_the_configured_context(service, store, user: UUID) -> None:
    issued = service.issue_challenge(user, ADDRESS)

    (request,) = store.requests
    assert (request.user_id, request.chain_id, request.address) == (user, 31337, ADDRESS)
    assert (request.domain, request.ttl) == ("marketplace.test", timedelta(minutes=5))
    assert (request.purpose, request.binding_version) == (ChallengePurpose.BIND, 0)
    lines = issued.message.split("\n")
    assert lines[0] == "marketplace.test wants you to sign in with your Ethereum account:"
    assert lines[1] == to_eip55(ADDRESS)
    assert "URI: https://marketplace.test/wallet" in lines and "Chain ID: 31337" in lines
    assert f"Request ID: {issued.challenge_id}" in lines


def test_the_nonce_is_fresh_and_only_its_digest_is_a_lookup_key(service, store, user: UUID) -> None:
    messages = [service.issue_challenge(user, ADDRESS).message for _ in range(3)]
    nonces = [_nonce(message) for message in messages]

    assert len(set(nonces)) == 3 and all(re.fullmatch(r"[A-Za-z0-9]{22,}", nonce) for nonce in nonces)
    assert [request.nonce_digest for request in store.requests] == [
        sha256(nonce.encode("ascii")).digest() for nonce in nonces
    ]


def test_an_account_with_a_binding_gets_a_rebind_of_its_version(service, store, user: UUID) -> None:
    store.bindings[(user, 31337)] = CurrentBinding(uuid4(), OTHER_ADDRESS, 4)
    service.issue_challenge(user, ADDRESS)

    assert (store.requests[0].purpose, store.requests[0].binding_version) == (ChallengePurpose.REBIND, 4)


@pytest.mark.parametrize(
    ("user_id", "address"), [("u", ADDRESS), (UUID(int=1), bytes(20)), (UUID(int=1), "0x" + "11" * 20)]
)
def test_issue_refuses_other_types_before_any_store_call(service, store, user_id, address) -> None:
    with pytest.raises(ChainValueError):
        service.issue_challenge(user_id, address)
    assert store.calls == []


def test_an_unknown_issue_that_committed_returns_the_stored_challenge(service, store, user: UUID) -> None:
    store.lost["issue_challenge"] = "committed"
    issued = service.issue_challenge(user, ADDRESS)

    assert issued == next(iter(store.challenges.values())).challenge
    assert store.calls == ["read_binding", "issue_challenge", "read_challenge"]


def test_an_unknown_issue_that_rolled_back_is_not_resent(service, store, user: UUID) -> None:
    store.lost["issue_challenge"] = "rolled_back"
    with pytest.raises(WalletUnavailable):
        service.issue_challenge(user, ADDRESS)
    assert store.calls == ["read_binding", "issue_challenge", "read_challenge"]


# --- prove and bind ---------------------------------------------------------------------


def test_a_valid_proof_binds_and_reports_the_purpose(service, user: UUID) -> None:
    first = _prove(service, user, service.issue_challenge(user, ADDRESS))
    assert (first.status, first.version, first.purpose) == (BindResult.BOUND, 1, ChallengePurpose.BIND)
    assert isinstance(first.binding_id, UUID)

    second = _prove(service, user, service.issue_challenge(user, OTHER_ADDRESS), OTHER_KEY)
    assert (second.status, second.version, second.purpose) == (BindResult.BOUND, 2, ChallengePurpose.REBIND)


@pytest.mark.parametrize(
    "result",
    [
        BindResult.NOT_FOUND,
        BindResult.EXPIRED,
        BindResult.CONSUMED,
        BindResult.ADDRESS_IN_USE,
        BindResult.STALE_VERSION,
        BindResult.PURPOSE_MISMATCH,
    ],
)
def test_a_store_refusal_is_reported_with_its_own_label(service, store, user: UUID, result: BindResult) -> None:
    issued = service.issue_challenge(user, ADDRESS)
    store.answer = Binding(result, None, None)

    assert _prove(service, user, issued) == ProofOutcome(result)


@pytest.mark.parametrize("stranger", [True, False], ids=("another-account", "unknown-id"))
def test_a_challenge_that_is_not_the_accounts_is_not_found(service, store, user: UUID, stranger: bool) -> None:
    issued = service.issue_challenge(user, ADDRESS)
    who, challenge_id = (uuid4(), issued.challenge_id) if stranger else (user, uuid4())

    outcome = service.prove_and_bind(who, challenge_id, issued.message, _sign(issued.message))
    assert outcome == ProofOutcome(BindResult.NOT_FOUND)
    assert "consume_and_bind" not in store.calls


@pytest.mark.parametrize(
    "changes",
    [{"chain_id": 1}, {"domain": "other.test"}, {"uri": "https://marketplace.test/other"}],
    ids=("chain", "domain", "uri"),
)
def test_a_challenge_of_another_configuration_is_not_found(store, clock, user: UUID, changes: dict) -> None:
    issued = WalletService(store, replace(CONFIG, **changes), RECOVERY, clock=clock).issue_challenge(user, ADDRESS)
    outcome = _prove(WalletService(store, CONFIG, RECOVERY, clock=clock), user, issued)

    assert outcome == ProofOutcome(BindResult.NOT_FOUND) and "consume_and_bind" not in store.calls


@pytest.mark.parametrize(
    "rewrite",
    [
        lambda m: "\n".join(line for line in m.split("\n") if not line.startswith("URI: ")),
        lambda m: m.replace("\nVersion: ", "\nURI: https://marketplace.test/wallet\nVersion: "),
    ],
    ids=("no-uri-line", "two-uri-lines"),
)
def test_a_stored_message_without_exactly_one_uri_line_is_a_conflict(
    service, store, user: UUID, rewrite: Callable
) -> None:
    issued = service.issue_challenge(user, ADDRESS)
    stored = store.challenges[issued.challenge_id]
    store.challenges[issued.challenge_id] = replace(stored, challenge=replace(issued, message=rewrite(issued.message)))
    assert len(re.findall(r"^URI: ", store.challenges[issued.challenge_id].challenge.message, re.MULTILINE)) in (0, 2)

    with pytest.raises(WalletStoreConflict):
        _prove(service, user, issued)
    assert "consume_and_bind" not in store.calls


@pytest.mark.parametrize(
    ("message", "signature", "refusal"),
    [
        (lambda m: m + " ", _sign, ProofRefusal.MESSAGE_MISMATCH),
        (lambda m: m, lambda m: _sign(m)[:64], ProofRefusal.SIGNATURE_LENGTH),
        (lambda m: m, lambda m: _sign(m, OTHER_KEY), ProofRefusal.SIGNER_MISMATCH),
    ],
)
def test_a_refused_proof_consumes_nothing(
    service, store, user: UUID, message: Callable, signature: Callable, refusal: ProofRefusal
) -> None:
    issued = service.issue_challenge(user, ADDRESS)
    outcome = service.prove_and_bind(user, issued.challenge_id, message(issued.message), signature(issued.message))

    assert outcome == ProofOutcome(refusal) and "consume_and_bind" not in store.calls


@pytest.mark.parametrize(
    ("age", "status"),
    [
        (timedelta(minutes=5, milliseconds=-1), BindResult.BOUND),
        (timedelta(minutes=5), ProofRefusal.CHALLENGE_EXPIRED),
        (timedelta(minutes=5, milliseconds=1), ProofRefusal.CHALLENGE_EXPIRED),
    ],
    ids=("1ms-before", "at-expiry", "1ms-after"),
)
def test_the_expiry_boundary_by_the_injected_clock(service, clock, user: UUID, age: timedelta, status) -> None:
    issued = service.issue_challenge(user, ADDRESS)
    clock.now = NOW + age

    assert _prove(service, user, issued).status is status


@pytest.mark.parametrize(
    "age",
    [timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=5, milliseconds=1)],
    ids=("before", "at", "after"),
)
def test_a_consumed_challenge_is_consumed_whatever_the_clock_says(service, store, clock, user: UUID, age) -> None:
    issued = service.issue_challenge(user, ADDRESS)
    assert _prove(service, user, issued).status is BindResult.BOUND
    clock.now = NOW + age
    writes = store.calls.count("consume_and_bind")

    # The store answers CONSUMED before it looks at the expiry; the service does the same and writes nothing.
    assert _prove(service, user, issued) == ProofOutcome(BindResult.CONSUMED)
    assert store.calls.count("consume_and_bind") == writes


def test_the_recovery_adapter_is_the_injected_one(store, clock, user: UUID) -> None:
    class Recovery:
        def recover_address(self, digest: bytes, signature: bytes) -> bytes:
            raise ValueError("library detail")

    service = WalletService(store, CONFIG, Recovery(), clock=clock)

    assert _prove(service, user, service.issue_challenge(user, ADDRESS)).status is ProofRefusal.RECOVERY_FAILED


# --- unknown COMMIT of the consumption --------------------------------------------------


def test_an_unknown_consumption_is_settled_by_the_nonce_readback(service, store, user: UUID) -> None:
    issued = service.issue_challenge(user, ADDRESS)
    store.lost["consume_and_bind"] = "committed"
    outcome = _prove(service, user, issued)

    binding = store.made[issued.challenge_id]
    assert outcome == ProofOutcome(BindResult.BOUND, binding.binding_id, 1, ChallengePurpose.BIND)
    assert store.calls[-3:] == ["load_challenge", "consume_and_bind", "read_challenge"]


def test_an_unknown_consumption_that_rolled_back_leaves_the_proof_usable(service, store, user: UUID) -> None:
    issued = service.issue_challenge(user, ADDRESS)
    store.lost["consume_and_bind"] = "rolled_back"
    with pytest.raises(WalletUnavailable):
        _prove(service, user, issued)
    assert store.calls.count("consume_and_bind") == 1  # no blind retry

    store.lost.clear()
    assert _prove(service, user, issued).status is BindResult.BOUND


@pytest.mark.parametrize(
    "broken",
    [
        lambda state: None,
        lambda state: replace(state, user_id=uuid4()),
        lambda state: replace(state, binding_id=None),
        lambda state: replace(state, version=state.version + 1),
        lambda state: replace(state, challenge=replace(state.challenge, challenge_id=uuid4())),
    ],
    ids=("absent", "other-account", "no-binding", "wrong-version", "other-challenge"),
)
def test_a_readback_that_cannot_be_true_is_not_an_outcome(service, store, user: UUID, broken: Callable) -> None:
    issued = service.issue_challenge(user, ADDRESS)
    store.lost["consume_and_bind"] = "committed"
    read = store.read_challenge
    store.read_challenge = lambda digest: broken(read(digest))

    with pytest.raises(WalletStoreConflict):
        _prove(service, user, issued)


@pytest.mark.parametrize(
    "answer",
    [
        Binding(BindResult.BOUND, None, 1),
        Binding(BindResult.BOUND, uuid4(), None),
        Binding(BindResult.BOUND, uuid4(), 2),
        Binding(BindResult.EXPIRED, uuid4(), 1),
        None,
    ],
)
def test_a_malformed_consumption_answer_is_a_conflict(service, store, user: UUID, answer: Binding | None) -> None:
    issued = service.issue_challenge(user, ADDRESS)
    store.consume_and_bind = lambda challenge_id, user_id: answer

    with pytest.raises(WalletStoreConflict):
        _prove(service, user, issued)


# --- failures and secrecy ---------------------------------------------------------------


@pytest.mark.parametrize(
    "operation", ["read_binding", "issue_challenge", "load_challenge", "consume_and_bind", "read_challenge"]
)
def test_a_store_failure_has_a_fixed_text(service, store, user: UUID, operation: str) -> None:
    failure = {operation: RuntimeError("driver detail with a secret")}
    with pytest.raises(WalletUnavailable) as caught:
        if operation in ("read_binding", "issue_challenge"):
            store.failures.update(failure)
            service.issue_challenge(user, ADDRESS)
        else:
            issued = service.issue_challenge(user, ADDRESS)
            store.failures.update(failure)
            store.lost["consume_and_bind"] = "committed"
            _prove(service, user, issued)

    assert str(caught.value) == "wallet service unavailable"
    assert "secret" not in "".join(traceback.format_exception(caught.value))


def test_neither_the_message_nor_the_signature_is_logged_or_raised(service, store, user: UUID, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    issued = service.issue_challenge(user, ADDRESS)
    signature = _sign(issued.message)
    store.failures["consume_and_bind"] = RuntimeError(issued.message + signature.hex())
    with pytest.raises(WalletUnavailable) as caught:
        service.prove_and_bind(user, issued.challenge_id, issued.message, signature)

    text = caplog.text + "".join(traceback.format_exception(caught.value))
    assert _nonce(issued.message) not in text and signature.hex() not in text
