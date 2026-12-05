"""Manager-side G1 signer-proof verification into ``SignerReadiness`` (api-contract 13.1.1).

Every key here is synthetic and created in memory. No database, socket or real
credential is used; every budget is an explicit test value.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gpu_marketplace.manager.allocation_ports import SignerReadiness
from gpu_marketplace.manager.signer_readiness import (
    ActiveWorkerKeySnapshotV1,
    ActiveWorkerKeyV1,
    SignerNotReady,
    SignerNotReadyReason as Reason,
    SignerProofHttpResponse,
    SignerReadinessVerifier,
)

# Deliberately far from the application clock: expiry may only come from here.
DB_NOW = datetime(2001, 2, 3, 4, 5, 6, 789012, tzinfo=UTC)
BUDGETS = {
    "proof_ttl_seconds": 7.0,
    "nonce_lifetime_seconds": 3.0,
    "http_timeout_seconds": 2.0,
    "max_response_bytes": 1024,
    "retry_spacing_seconds": 11.0,
}
SECRET_DETAIL = "token=super-secret-value /keys/worker.pem"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _raw_public(private: Ed25519PrivateKey) -> bytes:
    return private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


class Clock:
    def __init__(self) -> None:
        self.elapsed = 0.0

    def monotonic(self) -> float:
        return 500.0 + self.elapsed


class FakeKeys:
    """Records the short read as session open/close around the returned snapshot."""

    def __init__(self, rows, events, failure: Exception | None = None) -> None:
        self.rows, self.events, self.failure = rows, events, failure
        self.db_now: object = DB_NOW

    def read_active_worker_keys(self, worker_id: UUID):
        self.events.append("session_open")
        try:
            if self.failure is not None:
                raise self.failure
            return ActiveWorkerKeySnapshotV1(db_now=self.db_now, keys=self.rows)
        finally:
            self.events.append("session_close")


class Signer:
    """Synthetic Simulator: signs the contract bytes with a real Ed25519 key."""

    def __init__(self, events, key_id: UUID) -> None:
        self.events, self.key_id = events, key_id
        self.private = Ed25519PrivateKey.generate()
        self.requests: list[dict] = []
        self.calls: list[dict] = []
        self.status = 200
        self.mutate = lambda document: document
        self.sign_nonce = lambda nonce: nonce
        self.raw_body: bytes | None = None
        self.failure: BaseException | None = None
        self.delay = 0.0
        self.clock: Clock | None = None

    def post_signer_proof(self, *, body: bytes, timeout_seconds: float, max_response_bytes: int):
        self.events.append("http")
        self.calls.append(
            {"timeout_seconds": timeout_seconds, "max_response_bytes": max_response_bytes}
        )
        request = json.loads(body)
        self.requests.append(request)
        if self.clock is not None:
            self.clock.elapsed += self.delay
        if self.failure is not None:
            raise self.failure
        message = (
            b"GPU-MARKETPLACE:SIGNER-PROOF:V1\n"
            + request["worker_id"].encode()
            + b"\n"
            + str(self.key_id).encode()
            + b"\n"
            + self.sign_nonce(_unb64(request["nonce"]))
        )
        document = self.mutate(
            {
                "worker_id": request["worker_id"],
                "key_id": str(self.key_id),
                "signature": _b64(self.private.sign(message)),
            }
        )
        raw = self.raw_body if self.raw_body is not None else json.dumps(document).encode()
        return SignerProofHttpResponse(status=self.status, body=raw)


class World:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.clock = Clock()
        self.worker_id, self.key_id = uuid4(), uuid4()
        self.signer = Signer(self.events, self.key_id)
        self.signer.clock = self.clock
        self.public = _raw_public(self.signer.private)
        self.keys = FakeKeys((self.row(),), self.events)

    def row(self, **changes) -> ActiveWorkerKeyV1:
        values = {"worker_id": self.worker_id, "key_id": self.key_id, "public_key_raw": self.public}
        return ActiveWorkerKeyV1(**{**values, **changes})

    def verifier(self, **changes) -> SignerReadinessVerifier:
        return SignerReadinessVerifier(
            keys=self.keys,
            transport=self.signer,
            monotonic=self.clock.monotonic,
            **{**BUDGETS, **changes},
        )

    def verify(self):
        return self.verifier().verify(self.worker_id)


@pytest.fixture
def world() -> World:
    return World()


def _assert_not_ready(world: World, outcome, reason: Reason) -> None:
    assert type(outcome) is SignerNotReady
    assert outcome == SignerNotReady(world.worker_id, reason, 11.0)


def test_valid_proof_yields_readiness_bound_to_the_trusted_key(world) -> None:
    world.signer.delay = 1.0

    outcome = world.verify()

    assert outcome == SignerReadiness(
        worker_id=world.worker_id,
        key_id=world.key_id,
        public_key_fingerprint=hashlib.sha256(world.public).hexdigest(),
        proof_expires_at=DB_NOW + timedelta(seconds=7.0),
    )
    assert world.signer.calls == [{"timeout_seconds": 2.0, "max_response_bytes": 1024}]


@pytest.mark.parametrize("delay", [0.0, 1.0, 2.999])
def test_a_slower_response_does_not_move_the_expiry_later(world, delay) -> None:
    world.signer.delay = delay

    assert world.verify().proof_expires_at == DB_NOW + timedelta(seconds=7.0)


def test_expiry_follows_the_database_time_of_each_snapshot(world) -> None:
    world.keys.db_now = DB_NOW + timedelta(days=9000)

    assert world.verify().proof_expires_at == DB_NOW + timedelta(days=9000, seconds=7.0)


def test_application_clock_cannot_be_supplied(world) -> None:
    with pytest.raises(TypeError):
        world.verifier(utc_now=lambda: DB_NOW)


@pytest.mark.parametrize(
    "db_now",
    [
        DB_NOW.replace(tzinfo=None),
        DB_NOW.astimezone(timezone(timedelta(hours=7))),
        None,
        DB_NOW.isoformat(),
        DB_NOW.timestamp(),
        datetime.max.replace(tzinfo=UTC),
    ],
    ids=["naive", "non-utc", "none", "text", "epoch", "expiry-overflow"],
)
def test_unusable_database_time_sends_nothing(world, db_now) -> None:
    world.keys.db_now = db_now

    _assert_not_ready(world, world.verify(), Reason.KEY_SNAPSHOT_UNAVAILABLE)
    assert world.events == ["session_open", "session_close"]


@pytest.mark.parametrize("value", [None, (), object()], ids=["none", "bare-tuple", "foreign"])
def test_port_returning_something_other_than_a_snapshot_sends_nothing(world, value) -> None:
    world.keys.read_active_worker_keys = lambda _worker_id: value

    _assert_not_ready(world, world.verify(), Reason.KEY_SNAPSHOT_UNAVAILABLE)
    assert "http" not in world.events


def test_key_read_session_is_closed_before_http(world) -> None:
    world.verify()

    assert world.events == ["session_open", "session_close", "http"]


def test_request_is_exactly_two_members_with_a_fresh_32_byte_nonce(world) -> None:
    world.verify()
    world.verify()

    first, second = world.signer.requests
    assert set(first) == {"worker_id", "nonce"}
    assert first["worker_id"] == str(world.worker_id)
    assert len(first["nonce"]) == 43 and len(_unb64(first["nonce"])) == 32
    assert first["nonce"] != second["nonce"]


def test_replayed_response_for_an_earlier_nonce_is_rejected(world) -> None:
    captured: list[dict] = []
    world.signer.mutate = lambda document: captured.append(document) or document
    assert type(world.verify()) is SignerReadiness

    world.signer.mutate = lambda _document: captured[0]
    _assert_not_ready(world, world.verify(), Reason.SIGNATURE_INVALID)


@pytest.mark.parametrize(
    "sign_nonce",
    [lambda nonce: bytes(32), lambda nonce: nonce[:-1] + bytes([nonce[-1] ^ 1]), _b64],
    ids=["other-nonce", "one-bit", "base64url-text"],
)
def test_signature_over_a_nonce_other_than_the_sent_raw_bytes_is_rejected(world, sign_nonce) -> None:
    if sign_nonce is _b64:
        world.signer.sign_nonce = lambda nonce: _b64(nonce).encode()
    else:
        world.signer.sign_nonce = sign_nonce

    _assert_not_ready(world, world.verify(), Reason.SIGNATURE_INVALID)


def test_other_worker_in_response_is_rejected(world) -> None:
    world.signer.mutate = lambda document: {**document, "worker_id": str(uuid4())}

    _assert_not_ready(world, world.verify(), Reason.WORKER_MISMATCH)


def test_key_id_other_than_the_active_key_is_rejected(world) -> None:
    world.signer.key_id = uuid4()

    _assert_not_ready(world, world.verify(), Reason.KEY_ID_MISMATCH)


def test_signer_holding_a_key_with_another_fingerprint_is_rejected(world) -> None:
    other = _raw_public(Ed25519PrivateKey.generate())
    world.keys.rows = (world.row(public_key_raw=other),)

    _assert_not_ready(world, world.verify(), Reason.SIGNATURE_INVALID)


def test_tampered_signature_is_rejected(world) -> None:
    def tamper(document):
        raw = bytearray(_unb64(document["signature"]))
        raw[0] ^= 1
        return {**document, "signature": _b64(bytes(raw))}

    world.signer.mutate = tamper

    _assert_not_ready(world, world.verify(), Reason.SIGNATURE_INVALID)


@pytest.mark.parametrize("delay", [3.0, 3.5])
def test_response_after_the_nonce_lifetime_is_rejected(world, delay) -> None:
    world.signer.delay = delay

    _assert_not_ready(world, world.verify(), Reason.NONCE_EXPIRED)


@pytest.mark.parametrize(
    ("count", "reason"),
    [(0, Reason.NO_ACTIVE_KEY), (2, Reason.MULTIPLE_ACTIVE_KEYS)],
    ids=["absent-or-retired", "rotation-quiesce"],
)
def test_anything_but_one_active_key_sends_nothing(world, count, reason) -> None:
    world.keys.rows = tuple(world.row(key_id=uuid4()) for _ in range(count))

    _assert_not_ready(world, world.verify(), reason)
    assert world.events == ["session_open", "session_close"]


@pytest.mark.parametrize(
    "rows",
    [lambda w: None, lambda w: [w.row()], lambda w: (object(),), lambda w: (w.row(worker_id=uuid4()),)],
    ids=["none", "list", "foreign-type", "other-worker-row"],
)
def test_unusable_snapshot_sends_nothing(world, rows) -> None:
    world.keys.rows = rows(world)

    _assert_not_ready(world, world.verify(), Reason.KEY_SNAPSHOT_UNAVAILABLE)
    assert "http" not in world.events


@pytest.mark.parametrize(
    "public_key",
    [b"", bytes(31), bytes(32), (1).to_bytes(32, "little")],
    ids=["empty", "short", "small-order-zero", "identity"],
)
def test_unusable_registered_key_sends_nothing(world, public_key) -> None:
    world.keys.rows = (world.row(public_key_raw=public_key),)

    _assert_not_ready(world, world.verify(), Reason.TRUSTED_KEY_UNUSABLE)
    assert "http" not in world.events


def test_key_read_failure_is_redacted_and_sends_nothing(world, caplog) -> None:
    world.keys.failure = RuntimeError(SECRET_DETAIL)

    outcome = world.verify()

    _assert_not_ready(world, outcome, Reason.KEY_SNAPSHOT_UNAVAILABLE)
    assert "http" not in world.events
    assert SECRET_DETAIL not in repr(outcome) + caplog.text


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (TimeoutError(SECRET_DETAIL), Reason.HTTP_TIMEOUT),
        (ConnectionError(SECRET_DETAIL), Reason.HTTP_FAILED),
        (RuntimeError(SECRET_DETAIL), Reason.HTTP_FAILED),
    ],
)
def test_transport_failure_is_closed_and_redacted(world, caplog, failure, reason) -> None:
    world.signer.failure = failure

    outcome = world.verify()

    _assert_not_ready(world, outcome, reason)
    assert SECRET_DETAIL not in repr(outcome) + caplog.text
    assert len(world.signer.requests) == 1


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, Reason.AUTHENTICATION_REFUSED),
        (404, Reason.KEY_BUNDLE_NOT_FOUND),
        (422, Reason.REQUEST_REFUSED),
        (503, Reason.SIGNER_UNAVAILABLE),
        (202, Reason.UNEXPECTED_STATUS),
        (302, Reason.UNEXPECTED_STATUS),
        (500, Reason.UNEXPECTED_STATUS),
    ],
)
def test_non_200_status_never_yields_readiness_even_with_a_valid_body(world, status, reason) -> None:
    world.signer.status = status

    _assert_not_ready(world, world.verify(), reason)


def test_oversized_body_is_rejected(world) -> None:
    world.signer.raw_body = b" " * 1025

    _assert_not_ready(world, world.verify(), Reason.RESPONSE_TOO_LARGE)


def _duplicate_member(document):
    return json.dumps(document)[:-1] + f', "key_id": "{document["key_id"]}"}}'


@pytest.mark.parametrize(
    "body",
    [
        lambda d: "",
        lambda d: "not json",
        lambda d: "[]",
        lambda d: "[" * 500 + "]" * 500,
        lambda d: _duplicate_member(d),
        lambda d: json.dumps({**d, "public_key_fingerprint": "0" * 64}),
        lambda d: json.dumps({k: v for k, v in d.items() if k != "signature"}),
        lambda d: json.dumps({**d, "worker_id": d["worker_id"].upper()}),
        lambda d: json.dumps({**d, "key_id": 7}),
        lambda d: json.dumps({**d, "signature": d["signature"] + "=="}),
        lambda d: json.dumps({**d, "signature": d["signature"][:-1]}),
        lambda d: json.dumps({**d, "signature": "!" * 86}),
        lambda d: json.dumps({**d, "signature": d["signature"][:-1] + "B"}),
        lambda d: "﻿" + json.dumps(d),
    ],
    ids=[
        "empty", "text", "array", "deep", "duplicate", "extra", "missing", "uppercase",
        "non-string", "padded", "short", "alphabet", "noncanonical-tail", "bom",
    ],
)
def test_response_outside_the_exact_contract_is_rejected(world, body) -> None:
    original = world.signer.post_signer_proof

    def post(**kwargs):
        response = original(**kwargs)
        return SignerProofHttpResponse(200, body(json.loads(response.body)).encode("utf-8"))

    world.signer.post_signer_proof = post

    _assert_not_ready(world, world.verify(), Reason.RESPONSE_INVALID)


@pytest.mark.parametrize(
    "response",
    [None, object(), SignerProofHttpResponse(200, "text"), SignerProofHttpResponse("200", b"{}")],
)
def test_transport_returning_a_foreign_value_is_rejected(world, response) -> None:
    world.signer.post_signer_proof = lambda **_kwargs: response

    _assert_not_ready(world, world.verify(), Reason.HTTP_FAILED)


def test_response_repr_does_not_expose_the_body() -> None:
    assert SECRET_DETAIL not in repr(SignerProofHttpResponse(200, SECRET_DETAIL.encode()))


def test_cancellation_is_not_swallowed(world) -> None:
    world.signer.failure = KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        world.verify()


@pytest.mark.parametrize("name", list(BUDGETS))
def test_every_budget_is_mandatory(world, name) -> None:
    values = {key: value for key, value in BUDGETS.items() if key != name}

    with pytest.raises(TypeError):
        SignerReadinessVerifier(keys=world.keys, transport=world.signer, **values)


@pytest.mark.parametrize("name", list(BUDGETS))
@pytest.mark.parametrize("value", [None, True, 0, -1, float("nan"), float("inf"), "5"])
def test_invalid_budget_is_refused(world, name, value) -> None:
    with pytest.raises(ValueError):
        world.verifier(**{name: value})


@pytest.mark.parametrize("worker_id", ["x", None, UUID(int=1)])
def test_non_uuid4_worker_is_a_caller_error(world, worker_id) -> None:
    with pytest.raises(ValueError):
        world.verifier().verify(worker_id)
    assert world.events == []
