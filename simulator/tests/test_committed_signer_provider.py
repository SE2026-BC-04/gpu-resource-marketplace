"""Committed key-bundle ActiveSignerProvider. All keys here are synthetic."""
from __future__ import annotations

import hashlib
import json
import threading
import traceback
from pathlib import Path
from typing import Iterator
from uuid import UUID

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from gpu_marketplace_simulator.active_signer import (
    ActiveSignerUnavailable,
    ActiveSignerUnavailableCode as Code,
    WorkerKeyBundleNotFound,
    sign_active_signer_proof,
)
from gpu_marketplace_simulator.committed_signer import (
    CommittedKeyBundle,
    CommittedKeyBundleProvider,
)
from gpu_marketplace_simulator.signer_proof import signer_proof_message


_VECTOR = json.loads(
    (Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "g1_signer_proof_v1.json")
    .read_text(encoding="utf-8")
)
WORKER = UUID(_VECTOR["worker_id"])
OTHER_WORKER = UUID("22222222-2222-4222-8222-222222222222")
THIRD_WORKER = UUID("44444444-4444-4444-8444-444444444444")
K1 = UUID(_VECTOR["key_id"])
K2 = UUID("11111111-1111-4111-8111-111111111111")
K3 = UUID("33333333-3333-4333-8333-333333333333")
SEED1 = bytes(range(32))
SEED2 = bytes(reversed(range(32)))
CANARY = b"SYNTHETIC-SECRET-CANARY-0123456!"
NONCE = bytes.fromhex(_VECTOR["nonce_raw_hex"])


def _public(seed: bytes) -> bytes:
    return Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


def _perf736_fixture_id(kind: str, ordinal: int) -> UUID:
    """Match PERF-736-V1 fixture-plan.mjs IDs for test-only identities."""
    source = f"20261017|{kind}|{ordinal}"
    words = []
    for salt in range(4):
        value = (0x811C9DC5 ^ salt) & 0xFFFFFFFF
        for character in source:
            value ^= ord(character)
            value = (value * 0x01000193) & 0xFFFFFFFF
        words.append(f"{value:08x}")
    raw = "".join(words)
    return UUID(
        f"{raw[:8]}-{raw[8:12]}-4{raw[13:16]}-a{raw[17:20]}-{raw[20:32]}"
    )


def _record(
    *,
    worker_id: UUID = WORKER,
    key_id: UUID = K1,
    seed: bytes = SEED1,
    public_key_raw: bytes | None = None,
) -> CommittedKeyBundle:
    return CommittedKeyBundle(
        worker_id=worker_id,
        key_id=key_id,
        public_key_raw=_public(seed) if public_key_raw is None else public_key_raw,
        private_key_raw=seed,
    )


def _admit(public_key_raw: bytes) -> None:
    """Test-only admission stand-in; the real gate is injected by the owner."""


def _provider(*records: CommittedKeyBundle, admit=_admit) -> CommittedKeyBundleProvider:
    return CommittedKeyBundleProvider(
        records, admit_public_key=admit, max_records=max(1, len(records))
    )


def _unavailable(provider: CommittedKeyBundleProvider, worker_id: UUID = WORKER) -> Code:
    with pytest.raises(ActiveSignerUnavailable) as caught:
        with provider.acquire_active(worker_id=worker_id):
            pytest.fail("lease issued")
    return caught.value.code


def _key_id(provider: CommittedKeyBundleProvider, worker_id: UUID = WORKER) -> UUID:
    with provider.acquire_active(worker_id=worker_id) as bundle:
        return bundle.key_id


def test_signs_a_real_signer_proof_matching_the_cross_runtime_vector() -> None:
    provider = CommittedKeyBundleProvider(
        (_record(),), admit_public_key=_admit
    )
    proof = sign_active_signer_proof(provider, worker_id=WORKER, nonce_raw=NONCE)

    assert (proof.worker_id, proof.key_id) == (WORKER, K1)
    assert proof.signer_identity == _VECTOR["public_key_fingerprint"]
    assert proof.signature_raw.hex() == _VECTOR["signature_hex"]
    Ed25519PublicKey.from_public_bytes(_public(SEED1)).verify(
        proof.signature_raw, signer_proof_message(str(WORKER), str(K1), NONCE)
    )


def test_each_worker_gets_only_its_own_key() -> None:
    provider = _provider(_record(), _record(worker_id=OTHER_WORKER, key_id=K2, seed=SEED2))

    assert _key_id(provider) == K1
    assert _key_id(provider, OTHER_WORKER) == K2


def test_multi_worker_signing_is_order_independent_without_unknown_worker_fallback() -> None:
    first = _record()
    second = _record(worker_id=OTHER_WORKER, key_id=K2, seed=SEED2)
    providers = [
        CommittedKeyBundleProvider(records, admit_public_key=_admit, max_records=2)
        for records in ((first, second), (second, first))
    ]

    for worker_id, key_id, seed in (
        (WORKER, K1, SEED1),
        (OTHER_WORKER, K2, SEED2),
    ):
        proofs = [
            sign_active_signer_proof(provider, worker_id=worker_id, nonce_raw=NONCE)
            for provider in providers
        ]
        assert all(
            (proof.worker_id, proof.key_id) == (worker_id, key_id)
            for proof in proofs
        )
        assert proofs[0].signature_raw == proofs[1].signature_raw
        Ed25519PublicKey.from_public_bytes(_public(seed)).verify(
            proofs[0].signature_raw,
            signer_proof_message(str(worker_id), str(key_id), NONCE),
        )

    with pytest.raises(WorkerKeyBundleNotFound):
        sign_active_signer_proof(
            providers[0], worker_id=THIRD_WORKER, nonce_raw=NONCE
        )


def test_perf736_active_worker_fixture_resolves_and_signs_all_147_workers() -> None:
    assert _perf736_fixture_id("worker", 0) == UUID(
        "3ec82700-f07f-4997-a541-fb820bce7da1"
    )
    assert _perf736_fixture_id("worker", 146) == UUID(
        "95c62629-4895-4e52-a5f4-441f9458d9e8"
    )
    assert _perf736_fixture_id("worker", 147) == UUID(
        "94c62496-4995-4fe5-a4f4-428c9558db7b"
    )
    records: list[CommittedKeyBundle] = []
    expected: dict[UUID, tuple[UUID, bytes, bytes]] = {}
    for ordinal in range(147):
        worker_id = _perf736_fixture_id("worker", ordinal)
        key_id = _perf736_fixture_id("signer-key", ordinal)
        seed = hashlib.sha256(
            b"PERF-736-V1 synthetic signer seed only\x00"
            + ordinal.to_bytes(4, "big")
        ).digest()
        public_key = _public(seed)
        records.append(
            CommittedKeyBundle(worker_id, key_id, public_key, seed)
        )
        expected[worker_id] = (key_id, seed, public_key)

    assert len(expected) == 147
    assert all(worker_id.version == 4 for worker_id in expected)
    admitted: list[bytes] = []
    provider = CommittedKeyBundleProvider(
        reversed(records),
        admit_public_key=admitted.append,
        max_records=147,
    )
    assert len(admitted) == 147
    assert set(admitted) == {record.public_key_raw for record in records}

    overflow_ordinal = 147
    overflow_seed = hashlib.sha256(
        b"PERF-736-V1 synthetic signer seed only\x00"
        + overflow_ordinal.to_bytes(4, "big")
    ).digest()
    overflow_record = CommittedKeyBundle(
        _perf736_fixture_id("worker", overflow_ordinal),
        _perf736_fixture_id("signer-key", overflow_ordinal),
        _public(overflow_seed),
        overflow_seed,
    )
    overflow_admitted: list[bytes] = []
    with pytest.raises(ActiveSignerUnavailable) as overflow_error:
        CommittedKeyBundleProvider(
            (*records, overflow_record),
            admit_public_key=overflow_admitted.append,
            max_records=147,
        )
    assert overflow_error.value.code is Code.KEY_BUNDLE_UNREADABLE
    assert overflow_admitted == []

    for worker_id, (key_id, seed, public_key) in expected.items():
        proof = sign_active_signer_proof(
            provider, worker_id=worker_id, nonce_raw=NONCE
        )
        assert proof.worker_id == worker_id
        assert proof.key_id == key_id
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            proof.signature_raw,
            signer_proof_message(str(worker_id), str(key_id), NONCE),
        )
        assert public_key == _public(seed)

    with pytest.raises(WorkerKeyBundleNotFound):
        sign_active_signer_proof(
            provider,
            worker_id=_perf736_fixture_id("worker", 147),
            nonce_raw=NONCE,
        )


def test_bounded_snapshot_rejects_over_limit_before_any_key_is_admitted() -> None:
    records = (
        _record(),
        _record(worker_id=OTHER_WORKER, key_id=K2, seed=SEED2),
        _record(worker_id=THIRD_WORKER, key_id=K3, seed=bytes(range(1, 33))),
    )
    consumed: list[UUID] = []
    admitted: list[bytes] = []

    def source():
        for record in records:
            consumed.append(record.worker_id)
            yield record

    with pytest.raises(ActiveSignerUnavailable) as caught:
        CommittedKeyBundleProvider(
            source(), admit_public_key=admitted.append, max_records=2
        )

    assert caught.value.code is Code.KEY_BUNDLE_UNREADABLE
    assert consumed == [WORKER, OTHER_WORKER, THIRD_WORKER]
    assert admitted == []
    assert CANARY.decode() not in str(caught.value)


@pytest.mark.parametrize(
    ("max_records", "error"),
    [
        (True, TypeError),
        (1.5, TypeError),
        ("2", TypeError),
        (0, ValueError),
        (-1, ValueError),
    ],
)
def test_record_bound_must_be_a_positive_non_boolean_integer(
    max_records, error
) -> None:
    with pytest.raises(error):
        CommittedKeyBundleProvider(
            (_record(),), admit_public_key=_admit, max_records=max_records
        )


def test_admission_is_mandatory_and_sees_the_exact_public_key() -> None:
    with pytest.raises(TypeError):
        CommittedKeyBundleProvider([_record()])  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        CommittedKeyBundleProvider([], admit_public_key=None)  # type: ignore[arg-type]
    seen: list[bytes] = []
    _provider(_record(), admit=seen.append)
    assert seen == [_public(SEED1)]


def _reject(public_key_raw: bytes) -> None:
    raise ValueError("refused")


@pytest.mark.parametrize("admit", [_reject, lambda _: False, lambda _: True])
def test_anything_but_a_silent_admission_fails_closed(admit) -> None:
    assert _unavailable(_provider(_record(), admit=admit)) is Code.KEY_BUNDLE_UNREADABLE


@pytest.mark.parametrize("records", [(), (_record(worker_id=OTHER_WORKER),)])
def test_no_bundle_is_definitive_not_found(records) -> None:
    with pytest.raises(WorkerKeyBundleNotFound):
        sign_active_signer_proof(_provider(*records), worker_id=WORKER, nonce_raw=NONCE)


@pytest.mark.parametrize(
    "second", [_record(), _record(key_id=K2, seed=SEED2), _record(seed=b"short", public_key_raw=bytes(32))]
)
def test_more_than_one_bundle_for_a_worker_is_ambiguous(second) -> None:
    assert _unavailable(_provider(_record(), second)) is Code.IDENTITY_MISMATCH


def test_key_id_shared_by_two_workers_fails_closed_for_both() -> None:
    provider = _provider(_record(), _record(worker_id=OTHER_WORKER, seed=SEED2))

    assert _unavailable(provider) is Code.IDENTITY_MISMATCH
    assert _unavailable(provider, OTHER_WORKER) is Code.IDENTITY_MISMATCH


def test_private_key_that_does_not_derive_the_public_key_is_a_mismatch() -> None:
    provider = _provider(_record(public_key_raw=_public(SEED2)))

    assert _unavailable(provider) is Code.IDENTITY_MISMATCH


@pytest.mark.parametrize(
    "record",
    [
        _record(seed=b"short", public_key_raw=bytes(32)),
        _record(seed=bytes(64), public_key_raw=bytes(32)),
        CommittedKeyBundle(WORKER, K1, _public(SEED1), None),  # type: ignore[arg-type]
        CommittedKeyBundle(WORKER, K1, _public(SEED1), bytearray(SEED1)),  # type: ignore[arg-type]
        _record(public_key_raw=b"short"),
    ],
)
def test_corrupt_key_material_is_unreadable(record) -> None:
    assert _unavailable(_provider(record)) is Code.KEY_BUNDLE_UNREADABLE


def test_non_uuid4_key_id_fails_closed() -> None:
    assert _unavailable(_provider(_record(key_id=UUID(int=1)))) is Code.IDENTITY_MISMATCH


def _broken_source() -> Iterator[CommittedKeyBundle]:
    yield _record()
    raise OSError(CANARY.decode())


@pytest.mark.parametrize("source", [_broken_source(), None, [object()], [_record(worker_id="x")]])
def test_unreadable_source_never_becomes_a_partial_or_empty_provider(source) -> None:
    with pytest.raises(ActiveSignerUnavailable) as caught:
        CommittedKeyBundleProvider(source, admit_public_key=_admit)

    assert caught.value.code is Code.KEY_BUNDLE_UNREADABLE
    assert CANARY.decode() not in "".join(traceback.format_exception(caught.value))


def test_source_is_snapshotted_once() -> None:
    records = [_record()]
    provider = CommittedKeyBundleProvider(records, admit_public_key=_admit)
    records.clear()

    assert _key_id(provider) == K1


def test_secrets_do_not_appear_in_repr_or_errors() -> None:
    def leaky(_: bytes) -> None:
        raise ValueError(CANARY.decode())

    record = _record(seed=CANARY)
    ready = _provider(record)
    with ready.acquire_active(worker_id=WORKER) as bundle:
        shown = [repr(record), str(record), repr(ready), repr(bundle), repr(bundle.signer)]
    for failing in (
        _provider(record, admit=leaky),
        _provider(_record(seed=CANARY, public_key_raw=_public(SEED1))),
    ):
        with pytest.raises(ActiveSignerUnavailable) as caught:
            sign_active_signer_proof(failing, worker_id=WORKER, nonce_raw=NONCE)
        shown += [repr(failing), "".join(traceback.format_exception(caught.value))]

    for text in shown:
        for secret in (CANARY.decode(), CANARY.hex(), repr(CANARY)):
            assert secret not in text


def test_quiesce_refuses_new_leases_and_waits_for_old_ones() -> None:
    provider = _provider(_record(), _record(worker_id=OTHER_WORKER, key_id=K2, seed=SEED2))
    lease = provider.acquire_active(worker_id=WORKER)
    pinned = lease.__enter__()

    assert provider.quiesce(worker_id=WORKER, drain_timeout=0) is False
    assert _unavailable(provider) is Code.QUIESCING
    assert _key_id(provider, OTHER_WORKER) == K2
    assert pinned.signer.sign(b"still-usable")

    lease.__exit__(None, None, None)
    assert provider.quiesce(worker_id=WORKER, drain_timeout=0) is True
    assert _unavailable(provider) is Code.QUIESCING
    provider.resume(worker_id=WORKER)
    assert _key_id(provider) == K1


def test_lease_is_released_when_the_consumer_raises() -> None:
    provider = _provider(_record())
    with pytest.raises(RuntimeError):
        with provider.acquire_active(worker_id=WORKER):
            raise RuntimeError("consumer failure")

    assert provider.quiesce(worker_id=WORKER, drain_timeout=0) is True


def test_rotation_drains_then_publishes_a_new_key_id() -> None:
    quiescing = threading.Event()
    done = threading.Event()
    provider = _provider(_record())
    lease = provider.acquire_active(worker_id=WORKER)
    pinned = lease.__enter__()
    results: list[bool] = []

    def rotate() -> None:
        results.append(
            provider.rotate(_record(key_id=K2, seed=SEED2), drain_timeout=5)
        )
        done.set()

    thread = threading.Thread(target=rotate)
    thread.start()
    for _ in range(500):
        try:
            with provider.acquire_active(worker_id=WORKER):
                pass
        except ActiveSignerUnavailable:
            quiescing.set()
            break
        quiescing.wait(0.01)
    assert quiescing.is_set()
    assert not done.is_set()
    assert (pinned.key_id, pinned.public_key_raw) == (K1, _public(SEED1))

    lease.__exit__(None, None, None)
    thread.join(timeout=5)

    assert results == [True]
    proof = sign_active_signer_proof(provider, worker_id=WORKER, nonce_raw=NONCE)
    assert proof.key_id == K2
    Ed25519PublicKey.from_public_bytes(_public(SEED2)).verify(
        proof.signature_raw, signer_proof_message(str(WORKER), str(K2), NONCE)
    )
    assert pinned.key_id == K1


def test_rotation_that_cannot_drain_keeps_the_old_key_and_stays_quiesced() -> None:
    provider = _provider(_record())
    with provider.acquire_active(worker_id=WORKER):
        assert provider.rotate(_record(key_id=K2, seed=SEED2), drain_timeout=0) is False
        assert _unavailable(provider) is Code.QUIESCING

    provider.resume(worker_id=WORKER)
    assert _key_id(provider) == K1


def test_retired_or_foreign_key_ids_can_never_be_published_again() -> None:
    provider = _provider(_record(), _record(worker_id=OTHER_WORKER, key_id=K3, seed=SEED2))
    for key_id in (K1, K3):
        with pytest.raises(ActiveSignerUnavailable) as caught:
            provider.rotate(_record(key_id=key_id, seed=SEED2), drain_timeout=0)
        assert caught.value.code is Code.IDENTITY_MISMATCH
    assert provider.rotate(_record(key_id=K2, seed=SEED2), drain_timeout=0)
    with pytest.raises(ActiveSignerUnavailable):
        provider.rotate(_record(key_id=K1), drain_timeout=0)
    assert _key_id(provider) == K2


@pytest.mark.parametrize(
    ("replacement", "code"),
    [
        (_record(key_id=K2, seed=SEED2, public_key_raw=_public(SEED1)), Code.IDENTITY_MISMATCH),
        (_record(key_id=K2, seed=b"short", public_key_raw=bytes(32)), Code.KEY_BUNDLE_UNREADABLE),
    ],
)
def test_invalid_replacement_changes_nothing(replacement, code) -> None:
    provider = _provider(_record())
    with pytest.raises(ActiveSignerUnavailable) as caught:
        provider.rotate(replacement, drain_timeout=0)

    assert caught.value.code is code
    assert _key_id(provider) == K1


@pytest.mark.parametrize("operation", ["quiesce", "resume", "rotate"])
def test_lifecycle_of_an_unknown_worker_is_not_found(operation) -> None:
    provider = _provider()
    calls = {
        "quiesce": lambda: provider.quiesce(worker_id=WORKER, drain_timeout=0),
        "resume": lambda: provider.resume(worker_id=WORKER),
        "rotate": lambda: provider.rotate(_record(), drain_timeout=0),
    }
    with pytest.raises(WorkerKeyBundleNotFound):
        calls[operation]()
