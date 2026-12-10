import base64
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from uuid import UUID

from gpu_marketplace_simulator.committed_signer import CommittedKeyBundleProvider
from gpu_marketplace_simulator.runtime_profile import (
    SimulatorRuntimeProfileError,
    build_runtime,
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


def _perf736_identity_manifest_path() -> Path:
    return (
        Path(__file__).resolve().parents[2]
        / "docs/development/handoffs/phase2/manifests/perf736-active-test-workers.test-profile.json"
    )


def _perf736_profile(signer_source_path: str, worker_identity_manifest_path: str) -> dict[str, object]:
    value = _profile("/run/simulator/signer-bundle.json")
    value.pop("signer_bundle_path")
    value.update(
        {
            "signer_source_mode": "PERF736_MULTI_KEY",
            "signer_source_path": signer_source_path,
            "worker_identity_manifest_path": worker_identity_manifest_path,
        }
    )
    return value


def _perf736_signer_source(worker_ids: list[str]) -> tuple[bytes, dict[str, tuple[str, bytes]]]:
    records = []
    identities: dict[str, tuple[str, bytes]] = {}
    for index, worker_id in enumerate(worker_ids):
        key_id = str(uuid4())
        seed = hashlib.sha256(f"synthetic-disposable-perf736-signer-{index}".encode()).digest()
        private = Ed25519PrivateKey.from_private_bytes(seed)
        public = private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        records.append(
            {
                "worker_id": worker_id,
                "key_id": key_id,
                "public_key_raw": _encoded(public),
                "private_key_seed": _encoded(seed),
                "registration_outcome": "REGISTERED",
            }
        )
        identities[worker_id] = (key_id, public)
    return json.dumps({"schema_version": 1, "bundles": records}).encode(), identities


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


def test_perf736_profile_rejects_incomplete_or_malformed_worker_identity_manifest(tmp_path) -> None:
    manifest = json.loads(_perf736_identity_manifest_path().read_text(encoding="utf-8"))
    manifest["worker_ids"].pop()
    manifest_path = tmp_path / "worker-identities.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    profile_path = tmp_path / "runtime-profile.json"
    profile_path.write_text(
        json.dumps(_perf736_profile("/run/simulator/perf736-signer-source.json", str(manifest_path))),
        encoding="utf-8",
    )

    with pytest.raises(SimulatorRuntimeProfileError) as error:
        load_runtime_profile(profile_path)

    assert str(error.value) == "Invalid explicit Simulator TEST_PROFILE or provisioned signer bundle"
    assert str(manifest_path) not in str(error.value)


def test_committed_perf736_profile_is_explicit_and_uses_the_plan_identity_manifest(tmp_path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    profile_value = json.loads(
        (
            repo_root
            / "docs/development/handoffs/phase2/manifests/simulator-runtime.perf736.test-profile.json"
        ).read_text(encoding="utf-8")
    )
    profile_value["worker_identity_manifest_path"] = str(_perf736_identity_manifest_path())
    profile_path = tmp_path / "committed-perf736-profile.json"
    profile_path.write_text(json.dumps(profile_value), encoding="utf-8")

    profile = load_runtime_profile(profile_path)

    assert profile.signer_source_mode == "PERF736_MULTI_KEY"
    assert profile.signer_bundle_path is None
    assert profile.signer_source_path == "/run/simulator/perf736-signer-source.json"
    assert profile.worker_identity_manifest_path == str(_perf736_identity_manifest_path())
    assert len(profile.expected_worker_ids) == 147
    assert profile.expected_worker_ids == tuple(
        UUID(worker_id)
        for worker_id in json.loads(_perf736_identity_manifest_path().read_text(encoding="utf-8"))[
            "worker_ids"
        ]
    )


@pytest.mark.parametrize(
    "mutation",
    [
        lambda value: value.pop("signer_source_path"),
        lambda value: value.pop("worker_identity_manifest_path"),
        lambda value: value.update(signer_source_mode="UNRECOGNIZED"),
    ],
)
def test_perf736_profile_requires_explicit_mode_and_both_read_only_source_paths(
    tmp_path, mutation
) -> None:
    value = _perf736_profile(
        "/run/simulator/perf736-signer-source.json",
        "/run/simulator/perf736-active-test-workers.json",
    )
    mutation(value)
    profile_path = tmp_path / "invalid-perf736-profile.json"
    profile_path.write_text(json.dumps(value), encoding="utf-8")

    with pytest.raises(SimulatorRuntimeProfileError):
        load_runtime_profile(profile_path)


def test_perf736_runtime_rejects_signer_source_with_wrong_worker_identity_set(tmp_path) -> None:
    manifest_path = _perf736_identity_manifest_path()
    expected_ids = json.loads(manifest_path.read_text(encoding="utf-8"))["worker_ids"]
    wrong_ids = [*expected_ids[:-1], str(uuid4())]
    source_payload, _ = _perf736_signer_source(wrong_ids)
    source_path = tmp_path / "wrong-perf736-signer-source.json"
    source_path.write_bytes(source_payload)
    source_path.chmod(0o444)
    profile_path = tmp_path / "runtime-profile.json"
    profile_path.write_text(
        json.dumps(_perf736_profile(str(source_path), str(manifest_path))), encoding="utf-8"
    )
    profile = load_runtime_profile(profile_path)

    with pytest.raises(SimulatorRuntimeProfileError) as error:
        build_runtime(
            profile,
            env={
                "SIMULATOR_MANAGER_DISPATCH_TOKEN": _encoded(b"d" * 32),
                "SIMULATOR_CALLBACK_TOKEN": _encoded(b"c" * 32),
            },
        )

    assert str(error.value) == "Invalid explicit Simulator TEST_PROFILE or provisioned signer bundle"
    assert str(source_path) not in str(error.value)
    assert wrong_ids[-1] not in str(error.value)


def test_perf736_multikey_runtime_signs_for_all_fixture_workers_without_deriving_ids_from_source(
    tmp_path, monkeypatch
) -> None:
    from gpu_marketplace_simulator import runtime_profile as runtime_profile_module
    from gpu_marketplace_simulator.signer_proof import signer_proof_message
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    manifest_path = _perf736_identity_manifest_path()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    worker_ids = manifest["worker_ids"]
    source_payload, keys = _perf736_signer_source(worker_ids)
    source_path = tmp_path / "perf736-signer-source.json"
    source_path.write_bytes(source_payload)
    source_path.chmod(0o444)
    profile_path = tmp_path / "runtime-profile.json"
    profile_path.write_text(
        json.dumps(_perf736_profile(str(source_path), str(manifest_path))), encoding="utf-8"
    )
    profile = load_runtime_profile(profile_path)
    assert profile.expected_worker_ids == tuple(UUID(worker_id) for worker_id in worker_ids)

    expected_ids_seen: list[tuple[UUID, ...]] = []
    real_load_source = runtime_profile_module.load_disposable_signer_source

    def capture_expected_ids(path, *, expected_worker_ids):
        expected_ids_seen.append(tuple(expected_worker_ids))
        return real_load_source(path, expected_worker_ids=expected_worker_ids)

    monkeypatch.setattr(runtime_profile_module, "load_disposable_signer_source", capture_expected_ids)
    dispatch_token = _encoded(b"d" * 32)
    callback_token = _encoded(b"c" * 32)
    runtime = build_runtime(
        profile,
        env={
            "SIMULATOR_MANAGER_DISPATCH_TOKEN": dispatch_token,
            "SIMULATOR_CALLBACK_TOKEN": callback_token,
        },
    )

    nonce_raw = b"n" * 32
    nonce = _encoded(nonce_raw)
    with TestClient(runtime.create_app()) as client:
        for worker_id in worker_ids:
            response = client.post(
                "/internal/v1/signer-proof",
                headers={"Authorization": f"Bearer {dispatch_token}"},
                json={"worker_id": worker_id, "nonce": nonce},
            )
            assert response.status_code == 200
            proof = response.json()
            key_id, public_key = keys[worker_id]
            assert proof["worker_id"] == worker_id
            assert proof["key_id"] == key_id
            signature = base64.urlsafe_b64decode(proof["signature"] + "==")
            Ed25519PublicKey.from_public_bytes(public_key).verify(
                signature,
                signer_proof_message(worker_id, key_id, nonce_raw),
            )

    assert expected_ids_seen == [profile.expected_worker_ids]
    assert source_path.read_bytes() == source_payload
    assert source_path.stat().st_mode & 0o222 == 0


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
