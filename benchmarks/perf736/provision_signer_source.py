"""Emit the disposable PERF-736 signer source after known key-registration commits.

This is a provisioner-side benchmark tool, not a Manager or Simulator runtime.
It delegates every registry write to the existing provisioning CLI, never
passes private material to that CLI, and publishes no signer file until all
147 registrations have a known accepted result.
"""
from __future__ import annotations

import argparse
import base64
from collections.abc import Callable, Mapping, Sequence
from importlib import import_module
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from benchmarks.perf736.fixture_provisioner import write_private_bytes
from gpu_marketplace.key_provisioning.__main__ import (
    DATABASE_URL_VARIABLE,
    EXPECTED_ROLE_VARIABLE,
)
from gpu_marketplace.key_provisioning.service import PROVISION_LOGIN
from gpu_marketplace.result_verification.verifier_v1 import key_registration_message_v1


_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_WORKER_MANIFEST_FIELDS = frozenset(
    {
        "schema",
        "source_revision",
        "dataset",
        "fixture_epoch_utc",
        "fixture_plan_sha256",
        "worker_ids",
    }
)
_WORKER_MANIFEST_SCHEMA = "perf736.active-test-workers.v1"
_HEX_40 = re.compile(r"[0-9a-f]{40}\Z")
_HEX_64 = re.compile(r"[0-9a-f]{64}\Z")
_REGISTRATION_OUTCOMES = frozenset({"REGISTERED", "ALREADY_REGISTERED"})
_CLI_RESULT_FIELDS = frozenset({"outcome", "worker_id", "key_id", "reconciled"})
_SAFE_FAILURE_CODES = frozenset(
    {
        "COMMIT_OUTCOME_UNKNOWN",
        "DATABASE_URL_REQUIRED",
        "DATABASE_UNAVAILABLE",
        "DISPOSABLE_SIGNER_SOURCE_NOT_PUBLISHED",
        "EXPECTED_ROLE_REQUIRED",
        "IDENTITY_NOT_ALLOWED",
        "IDENTITY_NOT_UUID4",
        "INVALID_INPUT",
        "JOB_RUNNING",
        "KEY_ID_CONFLICT",
        "KEY_NOT_FOUND",
        "KEY_RETIRED",
        "HOLD_NOT_COMMITTED",
        "HOLD_STATE_UNKNOWN",
        "PROVISIONING_IMPORT_FAILED",
        "PROVISIONER_PERMISSION_DENIED",
        "PUBLIC_KEY_ALREADY_REGISTERED",
        "PUBLIC_KEY_NOT_32_BYTES",
        "REGISTRATION_COMMAND_FAILED",
        "ROTATION_REQUIRED",
        "SELF_CHECK_FAILED",
        "SELF_CHECK_SIGNATURE_MALFORMED",
        "SIGNER_SELF_CHECK_REQUIRED",
        "SOURCE_PARSE_REJECTED",
        "SOURCE_PUBLICATION_FAILED",
        "STALE_VERSION",
        "TOO_MANY_ACTIVE_KEYS",
        "UNEXPECTED_ACTIVE_KEYS",
        "UNEXPECTED_FAILURE",
        "UNEXPECTED_HOLD_STATE",
        "WORKER_NOT_FOUND",
    }
)
_CLI_FAILURE_CODE = re.compile(r"(?:REFUSED|ERROR|ESCALATE): ([A-Z][A-Z0-9_]*)\b")


class SignerSourceProvisioningError(RuntimeError):
    """Redacted refusal or source-emission failure."""

    def __init__(self, reason_code: str = "DISPOSABLE_SIGNER_SOURCE_NOT_PUBLISHED") -> None:
        self.reason_code = (
            reason_code if reason_code in _SAFE_FAILURE_CODES else "DISPOSABLE_SIGNER_SOURCE_NOT_PUBLISHED"
        )
        super().__init__("DISPOSABLE_SIGNER_SOURCE_NOT_PUBLISHED")


class RegistrationCommitUnknown(SignerSourceProvisioningError):
    """The existing writer could not establish whether a registration committed."""

    def __init__(self) -> None:
        self.reason_code = "COMMIT_OUTCOME_UNKNOWN"
        RuntimeError.__init__(self, "REGISTRATION_COMMIT_OUTCOME_UNKNOWN")


def _unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate JSON member")
        result[name] = value
    return result


def _decode_json(payload: str) -> Any:
    return json.loads(payload, object_pairs_hook=_unique_members)


def _positive_milliseconds(value: object) -> bool:
    return type(value) is int and value > 0


def _worker_ids(value: object) -> tuple[UUID, ...]:
    if type(value) not in (tuple, list) or len(value) != 147:
        raise SignerSourceProvisioningError
    try:
        parsed = tuple(UUID(item) if type(item) is str else item for item in value)
    except (ValueError, AttributeError):
        raise SignerSourceProvisioningError from None
    if (
        any(type(worker_id) is not UUID or worker_id.version != 4 for worker_id in parsed)
        or len(set(parsed)) != 147
    ):
        raise SignerSourceProvisioningError
    return parsed


def load_active_worker_ids(path: str | Path) -> tuple[UUID, ...]:
    """Load the exact bounded Worker identity set from a PERF-736 test manifest."""
    try:
        document = _decode_json(Path(path).read_text(encoding="utf-8"))
        if type(document) is not dict or set(document) != _WORKER_MANIFEST_FIELDS:
            raise SignerSourceProvisioningError
        if document["schema"] != _WORKER_MANIFEST_SCHEMA:
            raise SignerSourceProvisioningError
        if document["dataset"] not in ("SCA-1X", "SCA-5X"):
            raise SignerSourceProvisioningError
        if type(document["source_revision"]) is not str or not _HEX_40.fullmatch(
            document["source_revision"]
        ):
            raise SignerSourceProvisioningError
        if type(document["fixture_plan_sha256"]) is not str or not _HEX_64.fullmatch(
            document["fixture_plan_sha256"]
        ):
            raise SignerSourceProvisioningError
        if type(document["fixture_epoch_utc"]) is not str or not document[
            "fixture_epoch_utc"
        ]:
            raise SignerSourceProvisioningError
        return _worker_ids(document["worker_ids"])
    except SignerSourceProvisioningError:
        raise
    except (OSError, UnicodeError, ValueError, TypeError):
        raise SignerSourceProvisioningError from None


def validate_output_path(path: str | Path, *, repository_root: str | Path) -> Path:
    """Require a new absolute artifact path outside the source repository."""
    raw_path = Path(path)
    if not raw_path.is_absolute():
        raise SignerSourceProvisioningError
    try:
        output = raw_path.resolve(strict=False)
        root = Path(repository_root).resolve(strict=True)
    except (OSError, RuntimeError):
        raise SignerSourceProvisioningError from None
    if output == root or root in output.parents:
        raise SignerSourceProvisioningError
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise SignerSourceProvisioningError
    return output


def register_public_material(
    worker_id: UUID,
    key_id: UUID,
    public_key_raw: bytes,
    self_check_signature: bytes,
    *,
    lock_timeout_ms: int,
    statement_timeout_ms: int,
    env: Mapping[str, str],
    runner: Callable[..., Any] = subprocess.run,
) -> str:
    """Register public facts through the existing CLI, never passing private bytes."""
    if (
        not _positive_milliseconds(lock_timeout_ms)
        or not _positive_milliseconds(statement_timeout_ms)
        or type(worker_id) is not UUID
        or worker_id.version != 4
        or type(key_id) is not UUID
        or key_id.version != 4
        or type(public_key_raw) is not bytes
        or len(public_key_raw) != 32
        or type(self_check_signature) is not bytes
        or len(self_check_signature) != 64
    ):
        raise SignerSourceProvisioningError

    encode = lambda data: base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")
    argv = [
        sys.executable,
        "-m",
        "gpu_marketplace.key_provisioning",
        "register",
        "--lock-timeout-ms",
        str(lock_timeout_ms),
        "--statement-timeout-ms",
        str(statement_timeout_ms),
        "--worker-id",
        str(worker_id),
        "--key-id",
        str(key_id),
        f"--public-key={encode(public_key_raw)}",
        f"--self-check-signature={encode(self_check_signature)}",
    ]
    try:
        completed = runner(
            argv,
            capture_output=True,
            text=True,
            check=False,
            env=dict(env),
        )
    except Exception:
        # Driver text, process arguments and environment details are not evidence.
        raise SignerSourceProvisioningError from None

    if completed.returncode == 3:
        raise RegistrationCommitUnknown
    if completed.returncode != 0:
        combined = completed.stdout + "\n" + completed.stderr
        match = _CLI_FAILURE_CODE.search(combined)
        reason_code = match.group(1) if match and match.group(1) in _SAFE_FAILURE_CODES else None
        if reason_code is None and "ModuleNotFoundError" in completed.stderr:
            reason_code = "PROVISIONING_IMPORT_FAILED"
        elif reason_code is None and "PermissionError" in completed.stderr:
            reason_code = "PROVISIONER_PERMISSION_DENIED"
        elif reason_code is None:
            reason_code = "REGISTRATION_COMMAND_FAILED"
        raise SignerSourceProvisioningError(reason_code)
    try:
        result = _decode_json(completed.stdout)
        if (
            type(result) is not dict
            or set(result) != _CLI_RESULT_FIELDS
            or result["worker_id"] != str(worker_id)
            or result["key_id"] != str(key_id)
            or type(result["reconciled"]) is not bool
            or result["outcome"] not in _REGISTRATION_OUTCOMES
        ):
            raise SignerSourceProvisioningError
        return result["outcome"]
    except SignerSourceProvisioningError:
        raise
    except (AttributeError, TypeError, ValueError):
        raise SignerSourceProvisioningError from None


def _parse_with_disposable_contract(payload: bytes, worker_ids: tuple[UUID, ...]) -> None:
    simulator_source = _REPOSITORY_ROOT / "simulator" / "src"
    parser_path = (
        simulator_source
        / "gpu_marketplace_simulator"
        / "disposable_signer_source.py"
    ).resolve(strict=True)
    source_text = str(simulator_source)
    if source_text not in sys.path:
        sys.path.insert(0, source_text)
    try:
        parser = import_module("gpu_marketplace_simulator.disposable_signer_source")
        if Path(parser.__file__).resolve(strict=True) != parser_path:
            raise SignerSourceProvisioningError

        parser.parse_disposable_signer_source(payload, expected_worker_ids=worker_ids)
    except (Exception, OSError):
        raise SignerSourceProvisioningError("SOURCE_PARSE_REJECTED") from None


def build_source_payload(
    worker_ids: Sequence[UUID],
    *,
    register: Callable[[UUID, UUID, bytes, bytes], str],
) -> bytes:
    """Generate and register one ephemeral Ed25519 key per Worker in memory."""
    identities = _worker_ids(tuple(worker_ids))
    records: list[dict[str, str]] = []
    for worker_id in identities:
        key_id = uuid4()
        private_key = Ed25519PrivateKey.generate()
        private_seed = private_key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        public_key_raw = private_key.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        signature = private_key.sign(key_registration_message_v1(worker_id, key_id))
        try:
            outcome = register(worker_id, key_id, public_key_raw, signature)
        except RegistrationCommitUnknown:
            raise
        except SignerSourceProvisioningError:
            raise
        except Exception:
            raise SignerSourceProvisioningError from None
        if type(outcome) is not str or outcome not in _REGISTRATION_OUTCOMES:
            raise SignerSourceProvisioningError
        records.append(
            {
                "worker_id": str(worker_id),
                "key_id": str(key_id),
                "public_key_raw": base64.urlsafe_b64encode(public_key_raw)
                .rstrip(b"=")
                .decode("ascii"),
                "private_key_seed": base64.urlsafe_b64encode(private_seed)
                .rstrip(b"=")
                .decode("ascii"),
                "registration_outcome": outcome,
            }
        )

    payload = json.dumps(
        {"schema_version": 1, "bundles": records},
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    _parse_with_disposable_contract(payload, identities)
    return payload


def _publish_source(path: Path, payload: bytes) -> None:
    try:
        write_private_bytes(path, payload, repository_root=_REPOSITORY_ROOT)
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise OSError("private signer source could not be published") from None


def provision_source(
    worker_manifest_path: str | Path,
    output_path: str | Path,
    *,
    lock_timeout_ms: int,
    statement_timeout_ms: int,
    register: Callable[[UUID, UUID, bytes, bytes], str],
    repository_root: str | Path = _REPOSITORY_ROOT,
) -> int:
    """Publish only after all registrations are positively known and parser-valid."""
    if (
        not _positive_milliseconds(lock_timeout_ms)
        or not _positive_milliseconds(statement_timeout_ms)
    ):
        raise SignerSourceProvisioningError
    output = validate_output_path(output_path, repository_root=repository_root)
    workers = load_active_worker_ids(worker_manifest_path)
    payload = build_source_payload(workers, register=register)
    try:
        _publish_source(output, payload)
    except OSError:
        raise SignerSourceProvisioningError("SOURCE_PUBLICATION_FAILED") from None
    return len(workers)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Provision a disposable PERF-736 multi-Worker signer source."
    )
    parser.add_argument("--profile", choices=("TEST_PROFILE",), required=True)
    parser.add_argument("--worker-manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--lock-timeout-ms", required=True, type=int)
    parser.add_argument("--statement-timeout-ms", required=True, type=int)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    runner: Callable[..., Any] = subprocess.run,
) -> int:
    args = _parser().parse_args(argv)
    environment = os.environ if env is None else env
    if args.profile != "TEST_PROFILE":
        print("ERROR: TEST_PROFILE_REQUIRED", file=sys.stderr)
        return 2
    if (
        not environment.get(DATABASE_URL_VARIABLE, "").startswith("postgresql+psycopg://")
        or environment.get(EXPECTED_ROLE_VARIABLE) != PROVISION_LOGIN
    ):
        print("ERROR: PROVISIONER_CONFIGURATION_REQUIRED", file=sys.stderr)
        return 2
    try:
        count = provision_source(
            args.worker_manifest,
            args.output,
            lock_timeout_ms=args.lock_timeout_ms,
            statement_timeout_ms=args.statement_timeout_ms,
            register=lambda worker_id, key_id, public_key, signature: register_public_material(
                worker_id,
                key_id,
                public_key,
                signature,
                lock_timeout_ms=args.lock_timeout_ms,
                statement_timeout_ms=args.statement_timeout_ms,
                env=environment,
                runner=runner,
            ),
        )
    except RegistrationCommitUnknown:
        print(
            "ERROR: REGISTRATION_OUTCOME_UNKNOWN; NO_SOURCE_PUBLISHED",
            file=sys.stderr,
        )
        return 3
    except SignerSourceProvisioningError as error:
        print(f"ERROR: {error.reason_code}", file=sys.stderr)
        return 1
    print(f"OK: PERF736_SIGNER_SOURCE_EMITTED ({count} records)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
