from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from uuid import UUID

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gpu_marketplace_simulator.active_signer import (
    ActiveSignerBundle,
    ActiveSignerUnavailable,
    ActiveSignerUnavailableCode,
    WorkerKeyBundleNotFound,
    sign_active_signer_proof,
)


_VECTOR_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "fixtures"
    / "g1_signer_proof_v1.json"
)
_VECTOR = json.loads(_VECTOR_PATH.read_text(encoding="utf-8"))
_TEST_PRIVATE_SEED = bytes(range(32))


class _TestOnlyBoundSigner:
    def __init__(self, private_key: Ed25519PrivateKey, *, reported_public_key: bytes | None = None):
        self._private_key = private_key
        self.public_key_raw = reported_public_key or private_key.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        self.calls: list[bytes] = []

    def sign(self, message: bytes) -> bytes:
        self.calls.append(message)
        return self._private_key.sign(message)


def _bundle(
    *,
    key_id: str | None = None,
    private_key: Ed25519PrivateKey | None = None,
    signer: _TestOnlyBoundSigner | None = None,
    public_key_raw: bytes | None = None,
) -> ActiveSignerBundle:
    selected_key = private_key or Ed25519PrivateKey.from_private_bytes(_TEST_PRIVATE_SEED)
    selected_signer = signer or _TestOnlyBoundSigner(selected_key)
    return ActiveSignerBundle(
        worker_id=UUID(_VECTOR["worker_id"]),
        key_id=UUID(key_id or _VECTOR["key_id"]),
        public_key_raw=public_key_raw or selected_signer.public_key_raw,
        signer=selected_signer,
    )


class _TestOnlyFixedProvider:
    def __init__(self, bundle: ActiveSignerBundle):
        self.bundle = bundle
        self.requested_worker_ids: list[UUID] = []

    @contextmanager
    def acquire_active(self, *, worker_id: UUID) -> Iterator[ActiveSignerBundle]:
        self.requested_worker_ids.append(worker_id)
        yield self.bundle


def test_test_only_provider_signs_atomic_bundle_and_matches_cross_runtime_vector() -> None:
    signer = _TestOnlyBoundSigner(Ed25519PrivateKey.from_private_bytes(_TEST_PRIVATE_SEED))
    bundle = _bundle(signer=signer)
    provider = _TestOnlyFixedProvider(bundle)

    proof = sign_active_signer_proof(
        provider,
        worker_id=UUID(_VECTOR["worker_id"]),
        nonce_raw=bytes.fromhex(_VECTOR["nonce_raw_hex"]),
    )

    assert proof.worker_id == UUID(_VECTOR["worker_id"])
    assert proof.key_id == UUID(_VECTOR["key_id"])
    assert proof.signer_identity == _VECTOR["public_key_fingerprint"]
    assert proof.signature_raw.hex() == _VECTOR["signature_hex"]
    assert signer.calls == [bytes.fromhex(_VECTOR["message_hex"])]
    assert provider.requested_worker_ids == [bundle.worker_id]


def test_bundle_rejects_declared_signer_key_identity_mismatch_before_signing() -> None:
    expected = Ed25519PrivateKey.from_private_bytes(_TEST_PRIVATE_SEED)
    other = Ed25519PrivateKey.from_private_bytes(bytes(reversed(range(32))))
    expected_public = expected.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    signer = _TestOnlyBoundSigner(other)

    with pytest.raises(ActiveSignerUnavailable) as caught:
        _bundle(signer=signer, public_key_raw=expected_public)

    assert caught.value.code is ActiveSignerUnavailableCode.IDENTITY_MISMATCH
    assert signer.calls == []


def test_signature_is_verified_against_the_bundle_even_if_signer_lies_about_its_key() -> None:
    expected = Ed25519PrivateKey.from_private_bytes(_TEST_PRIVATE_SEED)
    other = Ed25519PrivateKey.from_private_bytes(bytes(reversed(range(32))))
    expected_public = expected.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    signer = _TestOnlyBoundSigner(other, reported_public_key=expected_public)
    bundle = _bundle(signer=signer, public_key_raw=expected_public)

    with pytest.raises(ActiveSignerUnavailable) as caught:
        sign_active_signer_proof(
            _TestOnlyFixedProvider(bundle),
            worker_id=bundle.worker_id,
            nonce_raw=bytes.fromhex(_VECTOR["nonce_raw_hex"]),
        )

    assert caught.value.code is ActiveSignerUnavailableCode.SIGNATURE_MISMATCH
    assert len(signer.calls) == 1


def test_wrong_worker_binding_fails_closed_without_signing() -> None:
    signer = _TestOnlyBoundSigner(Ed25519PrivateKey.from_private_bytes(_TEST_PRIVATE_SEED))
    bundle = _bundle(signer=signer)

    with pytest.raises(ActiveSignerUnavailable) as caught:
        sign_active_signer_proof(
            _TestOnlyFixedProvider(bundle), worker_id=UUID(int=1), nonce_raw=bytes(32)
        )

    assert caught.value.code is ActiveSignerUnavailableCode.IDENTITY_MISMATCH
    assert signer.calls == []


@pytest.mark.parametrize("signature", [b"short", bytearray(64), "not-bytes"])
def test_bad_signer_output_fails_closed(signature: object) -> None:
    class BadSigner(_TestOnlyBoundSigner):
        def sign(self, message: bytes) -> bytes:
            self.calls.append(message)
            return signature  # type: ignore[return-value]

    signer = BadSigner(Ed25519PrivateKey.from_private_bytes(_TEST_PRIVATE_SEED))
    with pytest.raises(ActiveSignerUnavailable) as caught:
        sign_active_signer_proof(
            _TestOnlyFixedProvider(_bundle(signer=signer)),
            worker_id=UUID(_VECTOR["worker_id"]),
            nonce_raw=bytes.fromhex(_VECTOR["nonce_raw_hex"]),
        )

    assert caught.value.code is ActiveSignerUnavailableCode.SIGNER_FAILURE


def test_not_found_and_unavailable_faults_are_distinct_consumer_contracts() -> None:
    assert WorkerKeyBundleNotFound.http_status == 404
    assert ActiveSignerUnavailable.http_status == 503


def test_provider_absence_is_preserved_but_untyped_provider_failure_fails_closed() -> None:
    class MissingProvider:
        def acquire_active(self, *, worker_id: UUID):
            raise WorkerKeyBundleNotFound()

    class BrokenProvider:
        def acquire_active(self, *, worker_id: UUID):
            raise OSError("secret-store detail must not escape")

    with pytest.raises(WorkerKeyBundleNotFound):
        sign_active_signer_proof(
            MissingProvider(), worker_id=UUID(_VECTOR["worker_id"]), nonce_raw=bytes(32)
        )

    with pytest.raises(ActiveSignerUnavailable) as caught:
        sign_active_signer_proof(
            BrokenProvider(), worker_id=UUID(_VECTOR["worker_id"]), nonce_raw=bytes(32)
        )

    assert caught.value.code is ActiveSignerUnavailableCode.PROVIDER_UNAVAILABLE
    assert "secret-store detail" not in str(caught.value)


class _TestOnlyLeasedProvider:
    """In-memory test model of the required lease/quiesce contract; never production wiring."""

    def __init__(self, bundle: ActiveSignerBundle):
        self._condition = threading.Condition()
        self._bundle = bundle
        self._leases = 0
        self._quiescing = False
        self.quiesce_started = threading.Event()
        self.rotation_finished = threading.Event()

    def acquire_active(self, *, worker_id: UUID):
        @contextmanager
        def lease() -> Iterator[ActiveSignerBundle]:
            with self._condition:
                if self._quiescing:
                    raise ActiveSignerUnavailable(ActiveSignerUnavailableCode.QUIESCING)
                if worker_id != self._bundle.worker_id:
                    raise WorkerKeyBundleNotFound()
                pinned = self._bundle
                self._leases += 1
            try:
                yield pinned
            finally:
                with self._condition:
                    self._leases -= 1
                    self._condition.notify_all()

        return lease()

    def quiesce_and_rotate(self, replacement: ActiveSignerBundle) -> None:
        with self._condition:
            self._quiescing = True
            self.quiesce_started.set()
            self._condition.wait_for(lambda: self._leases == 0)
            self._bundle = replacement
            self._quiescing = False
            self.rotation_finished.set()


def test_quiesce_blocks_new_leases_and_waits_for_atomic_signer_snapshot_drain() -> None:
    old_bundle = _bundle()
    new_key = UUID("11111111-1111-4111-8111-111111111111")
    rotated_key = Ed25519PrivateKey.from_private_bytes(bytes(reversed(range(32))))
    new_bundle = _bundle(key_id=str(new_key), private_key=rotated_key)
    provider = _TestOnlyLeasedProvider(old_bundle)
    old_lease = provider.acquire_active(worker_id=old_bundle.worker_id)
    pinned = old_lease.__enter__()

    rotation = threading.Thread(target=provider.quiesce_and_rotate, args=(new_bundle,))
    rotation.start()
    assert provider.quiesce_started.wait(timeout=1)
    assert not provider.rotation_finished.is_set()

    with pytest.raises(ActiveSignerUnavailable) as caught:
        with provider.acquire_active(worker_id=old_bundle.worker_id):
            pytest.fail("quiescing provider issued a new lease")
    assert caught.value.code is ActiveSignerUnavailableCode.QUIESCING

    old_lease.__exit__(None, None, None)
    rotation.join(timeout=1)
    assert not rotation.is_alive()
    assert provider.rotation_finished.is_set()

    with provider.acquire_active(worker_id=old_bundle.worker_id) as rotated:
        assert pinned.key_id != rotated.key_id
        assert rotated.key_id == new_key
        assert rotated.signer_identity != pinned.signer_identity
