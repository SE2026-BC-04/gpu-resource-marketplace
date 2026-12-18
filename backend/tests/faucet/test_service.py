"""C-FAUCET claim service over STUB doubles of the B04A ports.

``StubWalletStore`` and ``StubFaucetStore`` are not adapters. They keep rows in memory and take no lock, so they show
what the service does with each answer of a port and nothing about PostgreSQL. Atomic reserve and enqueue, concurrent
claims, cooldown and cap under lock and real roles are NOT_RUN until the TV2 ``FaucetStore`` adapter exists.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.chain_accounts.ports import (
    ClaimFacts,
    ClaimRequest,
    ClaimState,
    ClaimStatus,
    CurrentBinding,
    FaucetLimits,
    Reservation,
    ReserveResult,
    check_claim_action,
    claim_request_fingerprint,
)
from gpu_marketplace.chain_relay.ports import ActionKind, NewAction
from gpu_marketplace.common.chain_values import ChainValueError, CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.faucet import eligibility
from gpu_marketplace.faucet.service import (
    ClaimOutcome,
    ClaimOutcomeStatus,
    FaucetConfig,
    FaucetService,
    FaucetStoreConflict,
    FaucetUnavailable,
    mint_claim_action,
)

FXTC = 10**18
AMOUNT = 100 * FXTC
CAP = 100_000 * FXTC  # test value: the release cap is PENDING_PARAMS
LIFETIME = 1800  # test value: the claim lifetime is PENDING_PARAMS
EPOCH = 21915
DAY_START = EPOCH * 86400
NOON = DAY_START + 43200
TOKEN = DeploymentKey(chain_id=31337, contract=b"\x11" * 20, deployment_id=b"\xdd" * 32)
LIMITS = FaucetLimits(amount=AMOUNT, cooldown=timedelta(hours=24), daily_cap=CAP)
ADDRESS = bytes.fromhex("70997970c51812dc3a010c7d01b50e0d17dc79c8")
FINGERPRINT = claim_request_fingerprint(TOKEN)
OTHER_TOKEN = DeploymentKey(chain_id=31337, contract=TOKEN.contract, deployment_id=b"\xee" * 32)
VECTORS = Path(__file__).resolve().parents[3] / "docs/architecture/phases/phase3-mvp/c-abi/vectors"


class StubWalletStore:
    """STUB, not an adapter: only ``read_binding``, which is all the service calls."""

    def __init__(self) -> None:
        self.bindings: dict[tuple[UUID, int], CurrentBinding] = {}
        self.failure: Exception | None = None

    def bind(self, user_id: UUID, address: bytes = ADDRESS) -> CurrentBinding:
        binding = CurrentBinding(binding_id=uuid4(), address=address, version=1)
        self.bindings[(user_id, TOKEN.chain_id)] = binding
        return binding

    def read_binding(self, user_id: UUID, chain_id: int) -> CurrentBinding | None:
        if self.failure is not None:
            raise self.failure
        return self.bindings.get((user_id, chain_id))


class StubFaucetStore:
    """STUB, not an adapter: in-memory claims, no lock, no transaction, no action row.

    It applies the merged ``eligibility.decide`` to facts it counts itself, with ``now`` standing for database time.
    """

    def __init__(self, wallets: StubWalletStore) -> None:
        self.wallets = wallets
        self.now = datetime.fromtimestamp(NOON, UTC)
        self.claims: dict[tuple[UUID, UUID], tuple[datetime, ClaimRequest, NewAction]] = {}
        self.reserved: list[tuple[ClaimRequest, FaucetLimits, NewAction]] = []
        self.reads: list[tuple[DeploymentKey, UUID, UUID]] = []
        self.unknown_commit: str | None = None  # "applied" or "lost"
        self.reserve_failure: Exception | None = None
        self.read_failure: Exception | None = None

    def reserve_claim(self, request: ClaimRequest, limits: FaucetLimits, action: NewAction) -> Reservation:
        check_claim_action(action)
        self.reserved.append((request, limits, action))
        if self.reserve_failure is not None:
            raise self.reserve_failure
        key = (request.user_id, request.request_key)
        if key in self.claims:
            _, first, first_action = self.claims[key]
            if first.request_fingerprint != request.request_fingerprint:
                return Reservation(ReserveResult.KEY_REUSED, None, None)
            return Reservation(ReserveResult.ALREADY_RESERVED, first_action.action_id, None)
        binding = self.wallets.bindings.get((request.user_id, action.deployment.chain_id))
        if binding is None or (binding.binding_id, binding.address) != (request.binding_id, request.recipient):
            return Reservation(ReserveResult.BINDING_STALE, None, None)
        decision = eligibility.decide(self._facts(request), limits, self.now)
        if decision.result is not ReserveResult.RESERVED:
            return Reservation(decision.result, None, decision.cooldown_until)
        lost = self.unknown_commit == "lost"
        if not lost:
            self.claims[key] = (self.now, request, action)
        if self.unknown_commit is not None:
            self.unknown_commit = None
            raise CommitOutcomeUnknown
        return Reservation(ReserveResult.RESERVED, action.action_id, None)

    def _facts(self, request: ClaimRequest) -> ClaimFacts:
        rows = self.claims.values()
        return ClaimFacts(
            account_last_claim_at=max((at for at, r, _ in rows if r.user_id == request.user_id), default=None),
            wallet_last_claim_at=max((at for at, r, _ in rows if r.recipient == request.recipient), default=None),
            claimed_in_epoch=AMOUNT * sum(r.claim_epoch == request.claim_epoch for _, r, _ in rows),
        )

    def read_claim(self, deployment: DeploymentKey, user_id: UUID, request_key: UUID) -> ClaimState | None:
        self.reads.append((deployment, user_id, request_key))
        if self.read_failure is not None:
            raise self.read_failure
        row = self.claims.get((user_id, request_key))
        if row is None:
            return None
        _, request, action = row
        return ClaimState(
            claim_id=action.action_id,
            request_fingerprint=request.request_fingerprint,
            state=ClaimStatus.RESERVED,
            version=0,
            binding_id=request.binding_id,
            recipient=request.recipient,
            claim_epoch=request.claim_epoch,
            expires_at=request.expires_at,
        )


class Bench:
    def __init__(self, limits: FaucetLimits = LIMITS) -> None:
        self.wallets = StubWalletStore()
        self.store = StubFaucetStore(self.wallets)
        self.drawn: list[bytes] = []
        self.service = FaucetService(
            self.wallets,
            self.store,
            FaucetConfig(token=TOKEN, limits=limits, claim_lifetime_seconds=LIFETIME),
            new_claim_id=self._claim_id,
        )
        self.user = uuid4()

    def _claim_id(self) -> bytes:
        self.drawn.append(len(self.drawn).to_bytes(1, "big").rjust(32, b"\xc1"))
        return self.drawn[-1]

    def claim(
        self,
        *,
        user: UUID | None = None,
        key: UUID | None = None,
        chain_time: int = NOON,
    ) -> ClaimOutcome:
        return self.service.claim(user or self.user, key or uuid4(), chain_time)

    def other_deployment(self, key: UUID) -> ClaimOutcome:
        service = FaucetService(self.wallets, self.store, FaucetConfig(OTHER_TOKEN, LIMITS, LIFETIME))
        return service.claim(self.user, key, NOON)


@pytest.fixture
def bench() -> Bench:
    made = Bench()
    made.wallets.bind(made.user)
    return made


def outcome(status: ClaimOutcomeStatus, claim_id: bytes | None = None, until: datetime | None = None) -> ClaimOutcome:
    return ClaimOutcome(status, claim_id, until)


def test_no_binding_reserves_nothing_and_draws_no_identifier() -> None:
    bench = Bench()
    assert bench.claim() == outcome(ClaimOutcomeStatus.WALLET_NOT_BOUND)
    assert bench.store.reserved == []
    assert bench.drawn == []


def test_the_request_takes_the_binding_recipient_and_the_chain_day(bench: Bench) -> None:
    key = uuid4()
    assert bench.claim(key=key) == outcome(ClaimOutcomeStatus.RESERVED, bench.drawn[0])

    [(request, limits, action)] = bench.store.reserved
    binding = bench.wallets.bindings[(bench.user, TOKEN.chain_id)]
    assert (request.user_id, request.request_key, request.request_fingerprint) == (bench.user, key, FINGERPRINT)
    assert (request.binding_id, request.recipient) == (binding.binding_id, ADDRESS)
    assert (request.claim_epoch, request.expires_at) == (EPOCH, NOON + LIFETIME)
    assert limits is LIMITS
    assert action.kind is ActionKind.MINT_CLAIM
    assert action.deployment == TOKEN
    assert action.action_id == action.business_id == bench.drawn[0]
    assert action.decision is None


def test_mint_claim_action_matches_vector_ad_001() -> None:
    vector = json.loads((VECTORS / "action_digest.json").read_text(encoding="utf-8"))["cases"][0]
    assert vector["id"] == "AD-001"
    values = {argument["name"]: argument["value"] for argument in vector["arguments"]}
    token = DeploymentKey(31337, bytes.fromhex(vector["target"][2:]), bytes.fromhex(vector["deploymentId"][2:]))
    claim_id, obligation_id = b"\x0a" * 32, uuid4()
    recipient = bytes.fromhex(values["recipient"][2:])

    action = mint_claim_action(token, claim_id, recipient, values["claimEpoch"], values["expiresAt"], obligation_id)

    assert action.selector.hex() == vector["selector"][2:]
    assert action.expected_digest.hex() == vector["actionDigest"][2:]
    assert action.calldata == b"".join(
        (
            action.selector,
            claim_id,
            recipient.rjust(32, b"\0"),
            values["claimEpoch"].to_bytes(32, "big"),
            values["expiresAt"].to_bytes(32, "big"),
        )
    )
    assert action.obligation_id == obligation_id
    check_claim_action(action)


def test_a_claim_id_that_is_not_the_action_id_is_refused(bench: Bench) -> None:
    bench.claim()
    [(_, _, action)] = bench.store.reserved
    with pytest.raises(ChainValueError, match="business_id"):
        check_claim_action(replace(action, business_id=b"\x0b" * 32))


@pytest.mark.parametrize(
    ("chain_time", "expires_at"),
    [
        (DAY_START, DAY_START + LIFETIME),
        (DAY_START + 86400 - LIFETIME - 1, DAY_START + 86400 - 1),
        (DAY_START + 86400 - 60, DAY_START + 86400),
        (DAY_START + 86400 - 1, DAY_START + 86400),
    ],
)
def test_expiry_stays_inside_the_utc_day_of_the_claim(bench: Bench, chain_time: int, expires_at: int) -> None:
    bench.claim(chain_time=chain_time)
    [(request, _, _)] = bench.store.reserved
    assert (request.claim_epoch, request.expires_at) == (EPOCH, expires_at)


def test_epoch_and_expiry_are_captured_before_a_store_lock_wait(bench: Bench) -> None:
    boundary = (EPOCH + 1) * 86400
    entered, release = Event(), Event()
    reserve = bench.store.reserve_claim

    def wait_in_store(request: ClaimRequest, limits: FaucetLimits, action: NewAction) -> Reservation:
        entered.set()
        assert release.wait(timeout=5), "the simulated store lock was not released"
        return reserve(request, limits, action)

    bench.store.reserve_claim = wait_in_store  # type: ignore[method-assign]
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(bench.claim, chain_time=boundary - 1)
        assert entered.wait(timeout=5), "the service did not reach its store call"
        bench.store.now = datetime.fromtimestamp(boundary + 1, UTC)
        release.set()
        assert attempt.result(timeout=5) == outcome(ClaimOutcomeStatus.RESERVED, bench.drawn[0])

    [(request, _, action)] = bench.store.reserved
    assert (request.claim_epoch, request.expires_at) == (EPOCH, boundary)
    assert int.from_bytes(action.calldata[68:100], "big") == EPOCH
    assert int.from_bytes(action.calldata[100:132], "big") == boundary


def test_a_replay_returns_the_first_claim(bench: Bench) -> None:
    key = uuid4()
    first = bench.claim(key=key)
    again = bench.claim(key=key, chain_time=NOON + 86400)
    assert again == outcome(ClaimOutcomeStatus.ALREADY_RESERVED, first.claim_id)
    assert len(bench.store.claims) == 1


def test_the_same_key_for_another_deployment_makes_no_second_claim(bench: Bench) -> None:
    key = uuid4()
    bench.claim(key=key)
    assert bench.other_deployment(key) == outcome(ClaimOutcomeStatus.KEY_REUSED)
    assert len(bench.store.claims) == 1


def test_request_fingerprint_golden_vector() -> None:
    preimage = bytes.fromhex(
        "464f5849534d3a4641554345542d524551554553543a563100"  # domain and its zero byte
        "0000000000007a69"  # chain 31337
        + "11" * 20
        + "dd" * 32
    )
    golden = "583ae2b0879705cc0f1d80fd86e3161cfec5ca702bdab5d1a368888474af1c95"
    assert sha256(preimage).hexdigest() == golden
    assert claim_request_fingerprint(TOKEN).hex() == golden


@pytest.mark.parametrize(
    "token",
    [replace(TOKEN, chain_id=1), replace(TOKEN, contract=b"\x12" * 20), replace(TOKEN, deployment_id=b"\xee" * 32)],
)
def test_every_field_of_the_deployment_is_in_the_fingerprint(token: DeploymentKey) -> None:
    assert claim_request_fingerprint(token) != claim_request_fingerprint(TOKEN)


def test_a_replay_after_the_wallet_is_gone_still_returns_the_claim(bench: Bench) -> None:
    key = uuid4()
    first = bench.claim(key=key)
    bench.wallets.bindings.clear()

    assert bench.claim(key=key) == outcome(ClaimOutcomeStatus.ALREADY_RESERVED, first.claim_id)
    assert bench.other_deployment(key) == outcome(ClaimOutcomeStatus.KEY_REUSED)
    assert bench.claim() == outcome(ClaimOutcomeStatus.WALLET_NOT_BOUND)
    assert bench.store.reads[0] == (TOKEN, bench.user, key)
    assert len(bench.store.reserved) == 1


def test_cooldown_of_the_account(bench: Bench) -> None:
    bench.claim()
    bench.wallets.bind(bench.user, b"\x22" * 20)
    until = bench.store.now + LIMITS.cooldown
    assert bench.claim() == outcome(ClaimOutcomeStatus.COOLDOWN, until=until)


def test_cooldown_of_the_wallet(bench: Bench) -> None:
    bench.claim()
    other = uuid4()
    bench.wallets.bind(other)
    until = bench.store.now + LIMITS.cooldown
    assert bench.claim(user=other) == outcome(ClaimOutcomeStatus.COOLDOWN, until=until)


def test_the_daily_cap(bench: Bench) -> None:
    capped = Bench(FaucetLimits(amount=AMOUNT, cooldown=LIMITS.cooldown, daily_cap=2 * AMOUNT - 1))
    other = uuid4()
    capped.wallets.bind(capped.user)
    capped.wallets.bind(other, b"\x22" * 20)

    assert capped.claim().status is ClaimOutcomeStatus.RESERVED
    assert capped.claim(user=other) == outcome(ClaimOutcomeStatus.CAP_REACHED)
    assert len(capped.store.claims) == 1


def test_a_recipient_that_no_longer_matches_the_binding(bench: Bench) -> None:
    stale = bench.wallets.bindings[(bench.user, TOKEN.chain_id)]
    bench.wallets.bind(bench.user, b"\x22" * 20)
    wallets = StubWalletStore()
    wallets.bindings[(bench.user, TOKEN.chain_id)] = stale  # the service read it just before the rebind
    service = FaucetService(wallets, bench.store, FaucetConfig(TOKEN, LIMITS, LIFETIME))

    assert service.claim(bench.user, uuid4(), NOON) == outcome(ClaimOutcomeStatus.BINDING_STALE)
    assert bench.store.claims == {}


def test_unknown_commit_that_was_applied_is_read_back(bench: Bench) -> None:
    key = uuid4()
    bench.store.unknown_commit = "applied"
    assert bench.claim(key=key) == outcome(ClaimOutcomeStatus.RESERVED, bench.drawn[0])
    assert bench.store.reads == [(TOKEN, bench.user, key)]
    assert (len(bench.store.reserved), len(bench.drawn)) == (1, 1)


def test_unknown_commit_that_was_rolled_back_is_not_resent(bench: Bench) -> None:
    key = uuid4()
    bench.store.unknown_commit = "lost"
    assert bench.claim(key=key) == outcome(ClaimOutcomeStatus.NOT_RECORDED)
    assert (len(bench.store.reserved), len(bench.drawn), bench.store.claims) == (1, 1, {})

    assert bench.claim(key=key) == outcome(ClaimOutcomeStatus.RESERVED, bench.drawn[1])


@pytest.mark.parametrize(
    ("other", "status"), [(False, ClaimOutcomeStatus.ALREADY_RESERVED), (True, ClaimOutcomeStatus.KEY_REUSED)]
)
def test_unknown_commit_that_finds_the_claim_of_another_call(
    bench: Bench, other: bool, status: ClaimOutcomeStatus
) -> None:
    key = uuid4()
    first = bench.claim(key=key)
    bench.wallets.bind(bench.user, b"\x22" * 20)  # the stored claim keeps its old recipient and day

    def unknown(*_: object) -> Reservation:
        raise CommitOutcomeUnknown

    bench.store.reserve_claim = unknown  # type: ignore[method-assign]
    if other:
        assert bench.other_deployment(key) == outcome(status)
    else:
        assert bench.claim(key=key, chain_time=NOON + 86400) == outcome(status, first.claim_id)


def _read_returns(bench: Bench, change: Callable[[ClaimState], object]) -> None:
    read = bench.store.read_claim

    def changed(deployment: DeploymentKey, user_id: UUID, request_key: UUID) -> object:
        return change(read(deployment, user_id, request_key))

    bench.store.read_claim = changed  # type: ignore[method-assign]


@pytest.mark.parametrize(
    "change",
    [
        {"request_fingerprint": b"\x02" * 32},
        {"binding_id": UUID(int=1)},
        {"recipient": b"\x22" * 20},
        {"claim_epoch": EPOCH + 1, "expires_at": DAY_START + 86400 + 1},
        {"expires_at": NOON + LIFETIME + 1},
    ],
)
def test_unknown_commit_with_the_own_claim_id_and_other_fields_is_no_success(
    bench: Bench, change: dict[str, object]
) -> None:
    bench.store.unknown_commit = "applied"
    _read_returns(bench, lambda state: replace(state, **change))

    with pytest.raises(FaucetStoreConflict) as raised:
        bench.claim()

    assert str(raised.value) == "faucet unavailable" and raised.value.__suppress_context__
    assert (len(bench.store.reserved), len(bench.drawn)) == (1, 1)


MALFORMED = [
    {"claim_id": b"\x01" * 31},
    {"claim_id": bytes(32)},
    {"claim_id": None},
    {"request_fingerprint": None},
    {"state": "RESERVED"},
    {"version": -1},
    {"binding_id": None},
    {"recipient": bytes(20)},
    {"claim_epoch": None},
    {"expires_at": DAY_START},
    {"expires_at": DAY_START + 86400 + 1},
]


@pytest.mark.parametrize("change", [*MALFORMED, None])
@pytest.mark.parametrize("path", ["unknown commit", "unbound replay"])
def test_a_malformed_readback_is_neither_a_claim_nor_a_rollback(
    bench: Bench, path: str, change: dict[str, object] | None
) -> None:
    key = uuid4()
    if path == "unknown commit":
        bench.store.unknown_commit = "applied"
    else:
        bench.claim(key=key)
        bench.wallets.bindings.clear()
    _read_returns(bench, lambda state: object() if change is None else replace(state, **change))

    with pytest.raises(FaucetStoreConflict):
        bench.claim(key=key)
    assert len(bench.store.reserved) == 1


@pytest.mark.parametrize(
    "answer",
    [
        lambda own: None,
        lambda own: Reservation("RESERVED", own, None),  # type: ignore[arg-type]
        lambda own: Reservation(ReserveResult.RESERVED, None, None),
        lambda own: Reservation(ReserveResult.RESERVED, b"\x05" * 32, None),
        lambda own: Reservation(ReserveResult.ALREADY_RESERVED, None, None),
        lambda own: Reservation(ReserveResult.ALREADY_RESERVED, own, None),
        lambda own: Reservation(ReserveResult.KEY_REUSED, own, None),
        lambda own: Reservation(ReserveResult.COOLDOWN, None, None),
        lambda own: Reservation(ReserveResult.CAP_REACHED, None, datetime.fromtimestamp(NOON, UTC)),
    ],
)
def test_a_reservation_that_cannot_be_true_is_no_success(
    bench: Bench, answer: Callable[[bytes], Reservation]
) -> None:
    def reserve(request: ClaimRequest, limits: FaucetLimits, action: NewAction) -> Reservation:
        return answer(action.action_id)

    bench.store.reserve_claim = reserve  # type: ignore[method-assign]
    with pytest.raises(FaucetStoreConflict):
        bench.claim()
    assert len(bench.drawn) == 1


@pytest.mark.parametrize("broken", ["binding", "reserve", "readback", "unbound readback"])
def test_a_store_failure_surfaces_as_fixed_text(bench: Bench, broken: str) -> None:
    failure = RuntimeError("password=hunter2 host=db.internal")
    if broken == "binding":
        bench.wallets.failure = failure
    elif broken == "reserve":
        bench.store.reserve_failure = failure
    elif broken == "readback":
        bench.store.unknown_commit = "applied"
        bench.store.read_failure = failure
    else:
        bench.wallets.bindings.clear()
        bench.store.read_failure = failure

    with pytest.raises(FaucetUnavailable) as raised:
        bench.claim()

    assert str(raised.value) == "faucet unavailable"
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("user_id", "7f0c"),
        ("request_key", 1),
        ("chain_time", float(NOON)),
        ("chain_time", str(NOON)),
        ("chain_time", True),
        ("chain_time", -1),
        ("chain_time", None),
    ],
)
def test_a_value_of_another_type_reaches_no_store(bench: Bench, field: str, value: object) -> None:
    arguments = {"user_id": bench.user, "request_key": uuid4(), "chain_time": NOON}
    arguments[field] = value
    with pytest.raises(ChainValueError, match=field):
        bench.service.claim(**arguments)  # type: ignore[arg-type]
    assert (bench.store.reserved, bench.store.reads, bench.drawn) == ([], [], [])


@pytest.mark.parametrize("lifetime", [0, -1, 1800.0, True, None])
def test_the_claim_lifetime_is_a_positive_int(lifetime: object) -> None:
    with pytest.raises(ChainValueError, match="claim_lifetime_seconds"):
        FaucetConfig(token=TOKEN, limits=LIMITS, claim_lifetime_seconds=lifetime)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("amount", "daily_cap", "field"),
    [(CAP + 1, CAP, "daily_cap"), (float(AMOUNT), CAP, "amount"), (AMOUNT, str(CAP), "daily_cap")],
)
def test_an_amount_above_the_cap_or_not_an_int_is_refused(amount: object, daily_cap: object, field: str) -> None:
    with pytest.raises(ChainValueError, match=field):
        FaucetLimits(amount=amount, cooldown=timedelta(hours=24), daily_cap=daily_cap)  # type: ignore[arg-type]


def test_default_claim_ids_are_random_32_bytes() -> None:
    wallets = StubWalletStore()
    store = StubFaucetStore(wallets)
    service = FaucetService(wallets, store, FaucetConfig(TOKEN, LIMITS, LIFETIME))
    for address in (ADDRESS, b"\x22" * 20):
        user = uuid4()
        wallets.bind(user, address)
        service.claim(user, uuid4(), NOON)

    ids = [action.action_id for _, _, action in store.reserved]
    obligations = [action.obligation_id for _, _, action in store.reserved]
    assert len(set(ids)) == 2 and all(len(claim_id) == 32 for claim_id in ids)
    assert len(set(obligations)) == 2
