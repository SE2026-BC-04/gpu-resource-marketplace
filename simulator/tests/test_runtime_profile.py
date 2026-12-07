import base64
import json
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from uuid import UUID

from gpu_marketplace_simulator.committed_signer import CommittedKeyBundleProvider
from gpu_marketplace_simulator.runtime_profile import (
    SimulatorRuntimeProfileError,
    load_provisioned_signer_provider,
    load_runtime_profile,
)
def _encoded(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _key_bundle(tmp_path, *, registered="REGISTERED", mismatched=False) -> tuple[str, bytes, bytes]:
    worker_id, key_id = uuid4(), uuid4()
    private = Ed25519PrivateKey.generate()
    seed = private.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    if mismatched:
        public = Ed25519PrivateKey.generate().public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
    value = {
        "worker_id": str(worker_id),
        "key_id": str(key_id),
        "public_key_raw": _encoded(public),
        "private_key_seed": _encoded(seed),
        "registration_outcome": registered,
    }
    path = tmp_path / "signer-bundle.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    return str(path), public, seed


def _profile(path: str) -> dict[str, object]:
    return {
        "profile": "TEST_PROFILE",
        "signer_bundle_path": path,
        "callback_url": "http://api:8000/internal/v1/results/callback",
        "host": "0.0.0.0",
        "port": 8080,
        "execution": {
            "worker_count": 1,
            "max_in_flight": 2,
            "proof_workers": 1,
            "proof_max_outstanding": 2,
        },
        "settings": {
            "dispatch_max_body_bytes": 16384,
            "attempt_cache_max_entries": 16,
            "attempt_cache_ttl_seconds": 30.0,
            "producer_concurrency_limit": 1,
            "admission_executor_workers": 2,
            "admission_max_outstanding": 4,
            "shutdown_drain_timeout_seconds": 2.0,
        },
        "callback_policy": {
            "max_request_bytes": 16384,
            "max_response_bytes": 2048,
            "connect_timeout_seconds": 1.0,
            "total_timeout_seconds": 3.0,
            "backoff_seconds": [0.1],
            "auth_retry_seconds": 0.2,
            "max_attempts": 2,
        },
    }


def test_profile_assembles_only_the_registered_signer_bundle(tmp_path) -> None:
    bundle, public, _ = _key_bundle(tmp_path)
    config_path = tmp_path / "runtime-profile.json"
    config_path.write_text(json.dumps(_profile("/run/simulator/signer-bundle.json")), encoding="utf-8")
    profile = load_runtime_profile(config_path)
    provider = load_provisioned_signer_provider(bundle)
    assert isinstance(provider, CommittedKeyBundleProvider)
    worker_id = UUID(json.loads((tmp_path / "signer-bundle.json").read_text())["worker_id"])
    with provider.acquire_active(worker_id=worker_id) as signer:
        assert signer.public_key_raw == public


@pytest.mark.parametrize(
    "mutate",
    [
        lambda value: value.pop("profile"),
        lambda value: value.update(extra=True),
        lambda value: value.update(profile="APPROVED_PRODUCTION"),
        lambda value: value["callback_policy"].update(total_timeout_seconds=float("nan")),
        lambda value: value["execution"].update(max_in_flight=0),
        lambda value: value.update(callback_url="http://api:8000/wrong-path"),
    ],
)
def test_runtime_profile_refuses_partial_or_unsafe_values(tmp_path, mutate) -> None:
    bundle, _, _ = _key_bundle(tmp_path)
    value = _profile(bundle)
    mutate(value)
    config_path = tmp_path / "invalid-profile.json"
    config_path.write_text(json.dumps(value, allow_nan=True), encoding="utf-8")
    with pytest.raises(SimulatorRuntimeProfileError):
        load_runtime_profile(config_path)


def test_signer_bundle_requires_successful_provisioning_and_matching_public_key(tmp_path) -> None:
    unregistered, _, _ = _key_bundle(tmp_path, registered="UNKNOWN")
    with pytest.raises(SimulatorRuntimeProfileError):
        load_provisioned_signer_provider(unregistered)
    mismatch, _, _ = _key_bundle(tmp_path, mismatched=True)
    with pytest.raises(SimulatorRuntimeProfileError):
        load_provisioned_signer_provider(mismatch)


def test_disposable_entrypoint_mounts_runtime_only_when_explicitly_authorized(
    tmp_path, monkeypatch
) -> None:
    from gpu_marketplace_simulator.__main__ import _runtime_application

    monkeypatch.delenv("SIMULATOR_RUNTIME_PROFILE", raising=False)
    monkeypatch.delenv("SIMULATOR_DISPOSABLE_TEST_PROFILE", raising=False)
    # The ordinary app starts without constructing an active signer provider.
    app, _, _ = _runtime_application()
    with TestClient(app) as client:
        assert client.post(
            "/internal/v1/signer-proof",
            json={"worker_id": str(uuid4()), "nonce": _encoded(b"n" * 32)},
        ).status_code == 404

    monkeypatch.setenv("SIMULATOR_DISPOSABLE_TEST_PROFILE", "1")
    with pytest.raises(RuntimeError, match="incomplete or unauthorized"):
        _runtime_application()
    monkeypatch.delenv("SIMULATOR_DISPOSABLE_TEST_PROFILE")

    bundle, public, _ = _key_bundle(tmp_path)
    config_path = tmp_path / "runtime-profile.json"
    config_path.write_text(json.dumps(_profile(bundle)), encoding="utf-8")
    monkeypatch.setenv("SIMULATOR_RUNTIME_PROFILE", str(config_path))
    monkeypatch.setenv("SIMULATOR_DISPOSABLE_TEST_PROFILE", "1")
    monkeypatch.setenv("SIMULATOR_MANAGER_DISPATCH_TOKEN", _encoded(b"d" * 32))
    monkeypatch.setenv("SIMULATOR_CALLBACK_TOKEN", _encoded(b"c" * 32))
    app, host, port = _runtime_application()
    assert (host, port) == ("0.0.0.0", 8080)
    provisioned = json.loads((tmp_path / "signer-bundle.json").read_text())
    worker_id, key_id = provisioned["worker_id"], provisioned["key_id"]
    nonce = _encoded(b"n" * 32)
    with TestClient(app) as client:
        response = client.post(
            "/internal/v1/signer-proof",
            headers={"Authorization": f"Bearer {_encoded(b'd' * 32)}"},
            json={"worker_id": worker_id, "nonce": nonce},
        )
        assert response.status_code == 200
        proof = response.json()
        assert proof["worker_id"] == worker_id
        assert proof["key_id"] == key_id
        signature = base64.urlsafe_b64decode(proof["signature"] + "==")
        from gpu_marketplace_simulator.signer_proof import signer_proof_message

        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        Ed25519PublicKey.from_public_bytes(public).verify(
            signature,
            signer_proof_message(worker_id, key_id, base64.urlsafe_b64decode(nonce + "=")),
        )
