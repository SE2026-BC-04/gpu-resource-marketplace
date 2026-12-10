from __future__ import annotations

import base64
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID, uuid4

import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
PROVISIONER_DIRECTORY = REPOSITORY_ROOT / "benchmarks" / "perf736"
sys.path.insert(0, str(REPOSITORY_ROOT / "backend" / "src"))
sys.path.insert(0, str(PROVISIONER_DIRECTORY))

from provision_signer_source import (  # noqa: E402
    RegistrationCommitUnknown,
    SignerSourceProvisioningError,
    load_active_worker_ids,
    main,
    provision_source,
    register_public_material,
    _publish_source,
)


def _worker_manifest(path: Path, worker_ids: tuple[UUID, ...]) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema": "perf736.active-test-workers.v1",
                "source_revision": "a" * 40,
                "dataset": "SCA-1X",
                "fixture_epoch_utc": "2026-12-09T00:00:00.000Z",
                "fixture_plan_sha256": "b" * 64,
                "worker_ids": [str(worker_id) for worker_id in worker_ids],
            }
        ),
        encoding="utf-8",
    )
    return path


def _workers() -> tuple[UUID, ...]:
    return tuple(uuid4() for _ in range(147))


def _repo_external_path(tmp_path: Path, name: str = "signers.json") -> Path:
    return tmp_path / name


def test_repository_perf736_manifest_has_the_exact_147_worker_population() -> None:
    manifest = (
        REPOSITORY_ROOT
        / "docs"
        / "development"
        / "handoffs"
        / "phase2"
        / "manifests"
        / "perf736-active-test-workers.test-profile.json"
    )

    worker_ids = load_active_worker_ids(manifest)

    assert len(worker_ids) == 147
    assert len(set(worker_ids)) == 147
    assert all(worker_id.version == 4 for worker_id in worker_ids)


def test_emits_parser_accepted_source_only_after_all_147_registrations(
    tmp_path: Path,
) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    simulator_source = REPOSITORY_ROOT / "simulator" / "src"
    sys.path.insert(0, str(simulator_source))
    from gpu_marketplace_simulator.disposable_signer_source import (  # noqa: E402
        parse_disposable_signer_source,
    )
    from gpu_marketplace.result_verification.verifier_v1 import (  # noqa: E402
        key_registration_message_v1,
    )

    worker_ids = _workers()
    manifest = _worker_manifest(tmp_path / "workers.json", worker_ids)
    output = _repo_external_path(tmp_path)
    registered: list[tuple[UUID, UUID, bytes, bytes]] = []

    def register(worker_id: UUID, key_id: UUID, public_key: bytes, signature: bytes) -> str:
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            signature, key_registration_message_v1(worker_id, key_id)
        )
        registered.append((worker_id, key_id, public_key, signature))
        return "ALREADY_REGISTERED" if len(registered) == 1 else "REGISTERED"

    provision_source(
        manifest,
        output,
        lock_timeout_ms=100,
        statement_timeout_ms=500,
        register=register,
        repository_root=REPOSITORY_ROOT,
    )

    records = parse_disposable_signer_source(
        output.read_bytes(), expected_worker_ids=worker_ids
    )
    assert len(registered) == 147
    assert len(records) == 147
    assert {record.worker_id for record in records} == set(worker_ids)
    assert len({record.key_id for record in records}) == 147
    assert all(record.private_key_raw for record in records)
    envelope = json.loads(output.read_text(encoding="utf-8"))
    assert envelope["bundles"][0]["registration_outcome"] == "ALREADY_REGISTERED"
    if os.name == "posix":
        assert output.stat().st_mode & 0o777 == 0o600


def test_unknown_commit_stops_without_retry_or_publishing_partial_source(tmp_path: Path) -> None:
    worker_ids = _workers()
    manifest = _worker_manifest(tmp_path / "workers.json", worker_ids)
    output = _repo_external_path(tmp_path)
    calls: list[UUID] = []

    def register(worker_id: UUID, _key_id: UUID, _public: bytes, _signature: bytes) -> str:
        calls.append(worker_id)
        if len(calls) == 3:
            raise RegistrationCommitUnknown
        return "REGISTERED"

    with pytest.raises(RegistrationCommitUnknown):
        provision_source(
            manifest,
            output,
            lock_timeout_ms=100,
            statement_timeout_ms=500,
            register=register,
            repository_root=REPOSITORY_ROOT,
        )

    assert calls == list(worker_ids[:3])
    assert not output.exists()


def test_invalid_registration_result_fails_closed_without_publishing(tmp_path: Path) -> None:
    worker_ids = _workers()
    manifest = _worker_manifest(tmp_path / "workers.json", worker_ids)
    output = _repo_external_path(tmp_path)

    with pytest.raises(SignerSourceProvisioningError):
        provision_source(
            manifest,
            output,
            lock_timeout_ms=100,
            statement_timeout_ms=500,
            register=lambda *_args: "COMMIT_OUTCOME_UNKNOWN",
            repository_root=REPOSITORY_ROOT,
        )

    assert not output.exists()


def test_manifest_requires_exactly_147_unique_uuid4_workers(tmp_path: Path) -> None:
    worker_ids = _workers()
    manifest = _worker_manifest(tmp_path / "workers.json", worker_ids[:-1] + (worker_ids[0],))

    with pytest.raises(SignerSourceProvisioningError):
        load_active_worker_ids(manifest)


@pytest.mark.parametrize("existing", [True, False])
def test_output_path_must_be_external_and_never_overwritten(tmp_path: Path, existing: bool) -> None:
    worker_ids = _workers()
    manifest = _worker_manifest(tmp_path / "workers.json", worker_ids)
    output = (
        REPOSITORY_ROOT / "benchmarks" / "perf736" / "must-not-exist.json"
        if not existing
        else tmp_path / "existing.json"
    )
    if existing:
        output.write_text("sentinel", encoding="utf-8")
    register_calls: list[UUID] = []

    def register(worker_id: UUID, *_args) -> str:
        register_calls.append(worker_id)
        return "REGISTERED"

    with pytest.raises(SignerSourceProvisioningError):
        provision_source(
            manifest,
            output,
            lock_timeout_ms=100,
            statement_timeout_ms=500,
            register=register,
            repository_root=REPOSITORY_ROOT,
        )

    assert register_calls == []
    if existing:
        assert output.read_text(encoding="utf-8") == "sentinel"
    else:
        assert not output.exists()


@pytest.mark.parametrize("outcome", ["REGISTERED", "ALREADY_REGISTERED"])
def test_cli_adapter_passes_public_material_only_and_maps_known_commit(outcome: str) -> None:
    worker_id, key_id = uuid4(), uuid4()
    public_key, signature, private_seed = b"p" * 32, b"s" * 64, b"k" * 32
    captured: dict[str, object] = {}

    def runner(argv, *, capture_output, text, check, env):
        captured.update(argv=argv, env=env, capture_output=capture_output, text=text, check=check)
        return subprocess.CompletedProcess(
            argv,
            0,
            json.dumps(
                {
                    "outcome": outcome,
                    "worker_id": str(worker_id),
                    "key_id": str(key_id),
                    "reconciled": False,
                }
            ),
            "",
        )

    result = register_public_material(
        worker_id,
        key_id,
        public_key,
        signature,
        lock_timeout_ms=100,
        statement_timeout_ms=500,
        env={"GPU_MARKETPLACE_PROVISIONING_DATABASE_URL": "postgresql+psycopg://hidden"},
        runner=runner,
    )

    argv = captured["argv"]
    assert result == outcome
    assert isinstance(argv, list)
    assert base64.urlsafe_b64encode(private_seed).rstrip(b"=").decode() not in argv
    assert "postgresql+psycopg://hidden" not in argv
    assert (
        captured["env"]["GPU_MARKETPLACE_PROVISIONING_DATABASE_URL"]
        == "postgresql+psycopg://hidden"
    )


def test_cli_unknown_commit_diagnostic_is_redacted_and_not_retried() -> None:
    sentinel = "DO_NOT_ECHO_SECRET_OR_DRIVER_TEXT"
    calls: list[object] = []

    def runner(argv, **_kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 3, "", sentinel)

    with pytest.raises(RegistrationCommitUnknown) as caught:
        register_public_material(
            uuid4(),
            uuid4(),
            b"p" * 32,
            b"s" * 64,
            lock_timeout_ms=100,
            statement_timeout_ms=500,
            env={},
            runner=runner,
        )

    assert len(calls) == 1
    assert sentinel not in str(caught.value)


def test_cli_refusal_keeps_only_a_fixed_reason_code_and_discards_raw_output() -> None:
    sentinel = "DO_NOT_ECHO_DRIVER_DETAIL"

    def runner(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 1, "", f"REFUSED: IDENTITY_NOT_ALLOWED {sentinel}")

    with pytest.raises(SignerSourceProvisioningError) as caught:
        register_public_material(
            uuid4(),
            uuid4(),
            b"p" * 32,
            b"s" * 64,
            lock_timeout_ms=100,
            statement_timeout_ms=500,
            env={},
            runner=runner,
        )

    assert caught.value.reason_code == "IDENTITY_NOT_ALLOWED"
    assert sentinel not in str(caught.value)


def test_cli_refuses_untrusted_provisioner_configuration_before_registration(
    tmp_path: Path, capsys
) -> None:
    sentinel = "DO_NOT_ECHO_PROVISIONING_SECRET"
    output = _repo_external_path(tmp_path)
    calls: list[object] = []

    def runner(argv, **_kwargs):
        calls.append(argv)
        raise AssertionError("provisioner CLI must not run")

    result = main(
        [
            "--profile",
            "TEST_PROFILE",
            "--worker-manifest",
            str(tmp_path / "workers.json"),
            "--output",
            str(output),
            "--lock-timeout-ms",
            "100",
            "--statement-timeout-ms",
            "500",
        ],
        env={
            "GPU_MARKETPLACE_PROVISIONING_DATABASE_URL": f"postgresql+psycopg://{sentinel}",
            "GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE": "untrusted-role",
        },
        runner=runner,
    )

    captured = capsys.readouterr()
    assert result == 2
    assert not calls
    assert not output.exists()
    assert sentinel not in captured.out + captured.err


def test_cli_does_not_accept_a_production_profile(tmp_path: Path) -> None:
    output = _repo_external_path(tmp_path)
    calls: list[object] = []

    with pytest.raises(SystemExit) as caught:
        main(
            [
                "--profile",
                "APPROVED_PRODUCTION",
                "--worker-manifest",
                str(tmp_path / "workers.json"),
                "--output",
                str(output),
                "--lock-timeout-ms",
                "100",
                "--statement-timeout-ms",
                "500",
            ],
            env={},
            runner=lambda *args, **kwargs: calls.append((args, kwargs)),
        )

    assert caught.value.code == 2
    assert calls == []
    assert not output.exists()


def test_signer_source_publication_uses_owner_only_permissions(tmp_path: Path) -> None:
    output = _repo_external_path(tmp_path)
    payload = b'{"schema_version":1,"bundles":[]}'

    _publish_source(output, payload)

    assert output.read_bytes() == payload
    if os.name == "posix":
        assert output.stat().st_mode & 0o777 == 0o600
    else:
        acl = subprocess.run(["icacls.exe", str(output)], check=True, capture_output=True, text=True).stdout
        whoami = subprocess.run(["whoami.exe", "/user", "/fo", "csv", "/nh"], check=True, capture_output=True, text=True).stdout
        current_account = next(csv.reader(whoami.splitlines()))[0]
        acl_entries = [line.strip() for line in acl.splitlines() if ":" in line and "(" in line and ")" in line]
        assert len(acl_entries) == 1
        assert current_account.casefold() in acl_entries[0].casefold()
        assert "(F)" in acl_entries[0] and "(I)" not in acl_entries[0]


def test_cli_uses_private_output_writer_on_windows_instead_of_refusing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    calls: list[object] = []

    def fake_provision_source(*args, **kwargs):
        calls.append((args, kwargs))
        return 147

    monkeypatch.setattr("provision_signer_source.provision_source", fake_provision_source)
    output = _repo_external_path(tmp_path)
    result = main(
        [
            "--profile", "TEST_PROFILE",
            "--worker-manifest", str(tmp_path / "workers.json"),
            "--output", str(output),
            "--lock-timeout-ms", "1000",
            "--statement-timeout-ms", "5000",
        ],
        env={
            "GPU_MARKETPLACE_PROVISIONING_DATABASE_URL": "postgresql+psycopg://gpm_provision_app:disposable@127.0.0.1/test",
            "GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE": "gpm_provision_app",
        },
    )

    captured = capsys.readouterr()
    assert result == 0
    assert len(calls) == 1
    assert "PERF736_SIGNER_SOURCE_EMITTED (147 records)" in captured.out
