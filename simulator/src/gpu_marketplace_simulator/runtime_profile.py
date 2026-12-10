"""Explicit disposable runtime assembly for an already provisioned Worker signer."""
from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from dataclasses import dataclass
import json
import math
from pathlib import PureWindowsPath
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import SecretStr
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gpu_marketplace_simulator.callback_client import CALLBACK_PATH, CallbackRetryPolicy
from gpu_marketplace_simulator.committed_signer import CommittedKeyBundle, CommittedKeyBundleProvider
from gpu_marketplace_simulator.config import Settings
from gpu_marketplace_simulator.disposable_signer_source import load_disposable_signer_source
from gpu_marketplace_simulator.runtime_composition import RuntimeComposition


class SimulatorRuntimeProfileError(ValueError):
    """A redacted runtime profile or provisioned signer bundle failure."""

    def __init__(self) -> None:
        super().__init__("Invalid explicit Simulator TEST_PROFILE or provisioned signer bundle")


@dataclass(frozen=True, slots=True)
class SimulatorRuntimeProfile:
    signer_source_mode: str
    signer_bundle_path: str | None
    signer_source_path: str | None
    worker_identity_manifest_path: str | None
    expected_worker_ids: tuple[UUID, ...] | None
    callback_url: str
    host: str
    port: int
    worker_count: int
    max_in_flight: int
    proof_workers: int
    proof_max_outstanding: int
    dispatch_max_body_bytes: int
    attempt_cache_max_entries: int
    attempt_cache_ttl_seconds: float
    producer_concurrency_limit: int
    admission_executor_workers: int
    admission_max_outstanding: int
    shutdown_drain_timeout_seconds: float
    callback_policy: CallbackRetryPolicy


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values: dict[str, object] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate field")
        values[key] = value
    return values


def _shape(value: object, keys: set[str]) -> Mapping[str, object]:
    if type(value) is not dict or set(value) != keys:
        raise ValueError("shape")
    return value


def _positive_int(value: object) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("integer")
    return value


def _positive_number(value: object) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError("number")
    return float(value)


def _absolute_path(value: object) -> str:
    if type(value) is not str or not (
        value.startswith("/")
        or Path(value).is_absolute()
        or PureWindowsPath(value).is_absolute()
    ):
        raise ValueError("path")
    return value


def _load_perf736_worker_ids(path: str) -> tuple[UUID, ...]:
    """Read only the validated plan's active Worker identity projection."""
    with Path(path).open("rb") as source:
        payload = source.read(16 * 1024 + 1)
    if len(payload) > 16 * 1024:
        raise ValueError("worker identity manifest too large")
    manifest = json.loads(payload, object_pairs_hook=_unique_object)
    manifest = _shape(
        manifest,
        {
            "schema",
            "source_revision",
            "dataset",
            "fixture_epoch_utc",
            "fixture_plan_sha256",
            "worker_ids",
        },
    )
    if (
        manifest["schema"] != "perf736.active-test-workers.v1"
        or manifest["dataset"] != "SCA-1X"
        or type(manifest["source_revision"]) is not str
        or re.fullmatch(r"[0-9a-f]{40}", manifest["source_revision"]) is None
        or type(manifest["fixture_epoch_utc"]) is not str
        or not manifest["fixture_epoch_utc"].endswith("Z")
        or type(manifest["fixture_plan_sha256"]) is not str
        or re.fullmatch(r"[0-9a-f]{64}", manifest["fixture_plan_sha256"]) is None
    ):
        raise ValueError("worker identity manifest metadata")
    raw_worker_ids = manifest["worker_ids"]
    if type(raw_worker_ids) is not list or len(raw_worker_ids) != 147:
        raise ValueError("worker identity count")
    worker_ids: list[UUID] = []
    for raw_worker_id in raw_worker_ids:
        if type(raw_worker_id) is not str:
            raise ValueError("worker identity")
        worker_id = UUID(raw_worker_id)
        if worker_id.version != 4 or str(worker_id) != raw_worker_id:
            raise ValueError("worker identity")
        worker_ids.append(worker_id)
    if len(set(worker_ids)) != 147:
        raise ValueError("duplicate worker identity")
    return tuple(worker_ids)


def load_runtime_profile(path: str | Path) -> SimulatorRuntimeProfile:
    """Read one bounded exact TEST_PROFILE; every bound is required and explicit."""
    try:
        with Path(path).open("rb") as source:
            payload = source.read(64 * 1024 + 1)
        if len(payload) > 64 * 1024:
            raise ValueError("profile too large")
        root = json.loads(payload, object_pairs_hook=_unique_object)
        common_fields = {
            "profile", "callback_url", "host", "port", "execution", "settings", "callback_policy"
        }
        b9_fields = common_fields | {"signer_bundle_path"}
        perf736_fields = common_fields | {
            "signer_source_mode", "signer_source_path", "worker_identity_manifest_path"
        }
        if type(root) is not dict or set(root) not in (b9_fields, perf736_fields):
            raise ValueError("profile shape")
        if root["profile"] != "TEST_PROFILE":
            raise ValueError("profile kind")
        if set(root) == b9_fields:
            signer_source_mode = "B9_SINGLE_KEY"
            bundle_path: str | None = _absolute_path(root["signer_bundle_path"])
            signer_source_path = None
            worker_identity_manifest_path = None
            expected_worker_ids = None
        else:
            if root["signer_source_mode"] != "PERF736_MULTI_KEY":
                raise ValueError("signer source mode")
            signer_source_mode = "PERF736_MULTI_KEY"
            bundle_path = None
            signer_source_path = _absolute_path(root["signer_source_path"])
            worker_identity_manifest_path = _absolute_path(root["worker_identity_manifest_path"])
            expected_worker_ids = _load_perf736_worker_ids(worker_identity_manifest_path)
        callback_url = root["callback_url"]
        host = root["host"]
        if type(host) is not str or not host:
            raise ValueError("host")
        if type(callback_url) is not str:
            raise ValueError("callback URL")
        parsed_url = urlsplit(callback_url)
        if (
            parsed_url.scheme not in {"http", "https"}
            or not parsed_url.hostname
            or parsed_url.username
            or parsed_url.password
            or parsed_url.path != CALLBACK_PATH
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise ValueError("callback URL")

        execution = _shape(root["execution"], {"worker_count", "max_in_flight", "proof_workers", "proof_max_outstanding"})
        settings = _shape(
            root["settings"],
            {
                "dispatch_max_body_bytes", "attempt_cache_max_entries", "attempt_cache_ttl_seconds",
                "producer_concurrency_limit", "admission_executor_workers", "admission_max_outstanding",
                "shutdown_drain_timeout_seconds",
            },
        )
        callback = _shape(
            root["callback_policy"],
            {
                "max_request_bytes", "max_response_bytes", "connect_timeout_seconds",
                "total_timeout_seconds", "backoff_seconds", "auth_retry_seconds", "max_attempts",
            },
        )
        worker_count = _positive_int(execution["worker_count"])
        max_in_flight = _positive_int(execution["max_in_flight"])
        proof_workers = _positive_int(execution["proof_workers"])
        proof_max_outstanding = _positive_int(execution["proof_max_outstanding"])
        if max_in_flight < worker_count or proof_max_outstanding < proof_workers:
            raise ValueError("execution capacity")
        dispatch_max_body_bytes = _positive_int(settings["dispatch_max_body_bytes"])
        cache_entries = _positive_int(settings["attempt_cache_max_entries"])
        cache_ttl = _positive_number(settings["attempt_cache_ttl_seconds"])
        producer_limit = _positive_int(settings["producer_concurrency_limit"])
        admission_workers = _positive_int(settings["admission_executor_workers"])
        admission_limit = _positive_int(settings["admission_max_outstanding"])
        shutdown_timeout = _positive_number(settings["shutdown_drain_timeout_seconds"])
        if admission_limit < admission_workers:
            raise ValueError("admission capacity")
        port = _positive_int(root["port"])
        if port > 65535:
            raise ValueError("port")
        backoff = callback["backoff_seconds"]
        if type(backoff) is not list or not backoff:
            raise ValueError("backoff")
        policy = CallbackRetryPolicy(
            max_request_bytes=_positive_int(callback["max_request_bytes"]),
            max_response_bytes=_positive_int(callback["max_response_bytes"]),
            connect_timeout_seconds=_positive_number(callback["connect_timeout_seconds"]),
            total_timeout_seconds=_positive_number(callback["total_timeout_seconds"]),
            backoff_seconds=tuple(_positive_number(value) for value in backoff),
            auth_retry_seconds=_positive_number(callback["auth_retry_seconds"]),
            max_attempts=_positive_int(callback["max_attempts"]),
        )
        return SimulatorRuntimeProfile(
            signer_source_mode=signer_source_mode,
            signer_bundle_path=bundle_path,
            signer_source_path=signer_source_path,
            worker_identity_manifest_path=worker_identity_manifest_path,
            expected_worker_ids=expected_worker_ids,
            callback_url=callback_url,
            host=host,
            port=port,
            worker_count=worker_count,
            max_in_flight=max_in_flight,
            proof_workers=proof_workers,
            proof_max_outstanding=proof_max_outstanding,
            dispatch_max_body_bytes=dispatch_max_body_bytes,
            attempt_cache_max_entries=cache_entries,
            attempt_cache_ttl_seconds=cache_ttl,
            producer_concurrency_limit=producer_limit,
            admission_executor_workers=admission_workers,
            admission_max_outstanding=admission_limit,
            shutdown_drain_timeout_seconds=shutdown_timeout,
            callback_policy=policy,
        )
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise SimulatorRuntimeProfileError() from None


def _decode_canonical(value: object, expected_bytes: int) -> bytes:
    if type(value) is not str:
        raise ValueError("encoding")
    try:
        decoded = base64.b64decode(value + "=", altchars=b"-_", validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        raise ValueError("encoding") from None
    if len(decoded) != expected_bytes or base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii") != value:
        raise ValueError("encoding")
    return decoded


def load_provisioned_signer_provider(path: str | Path) -> CommittedKeyBundleProvider:
    """Load only a key bundle emitted after the disposable provisioner committed it."""
    try:
        with Path(path).open("rb") as source:
            payload = source.read(16 * 1024 + 1)
        if len(payload) > 16 * 1024:
            raise ValueError("bundle too large")
        value = json.loads(payload, object_pairs_hook=_unique_object)
        value = _shape(value, {"worker_id", "key_id", "public_key_raw", "private_key_seed", "registration_outcome"})
        if value["registration_outcome"] not in {"REGISTERED", "ALREADY_REGISTERED"}:
            raise ValueError("registration not committed")
        worker_id = UUID(value["worker_id"])
        key_id = UUID(value["key_id"])
        if worker_id.version != 4 or key_id.version != 4:
            raise ValueError("identity")
        public_key = _decode_canonical(value["public_key_raw"], 32)
        private_seed = _decode_canonical(value["private_key_seed"], 32)
        derived_public_key = Ed25519PrivateKey.from_private_bytes(private_seed).public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        if derived_public_key != public_key:
            raise ValueError("signer key pair mismatch")
        record = CommittedKeyBundle(worker_id, key_id, public_key, private_seed)

        def admit_public_key(candidate: bytes) -> None:
            if type(candidate) is not bytes or candidate != public_key:
                raise ValueError("provisioned key identity mismatch")

        # The Manager validates this worker/key/fingerprint against its authoritative
        # registry before allocation. The Simulator has no database connection.
        return CommittedKeyBundleProvider((record,), admit_public_key=admit_public_key)
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise SimulatorRuntimeProfileError() from None


def build_runtime(profile: SimulatorRuntimeProfile, *, env: Mapping[str, str] | None = None) -> RuntimeComposition:
    """Build the real Simulator composition only from TEST_PROFILE and mounted credentials."""
    values = os.environ if env is None else env
    dispatch = values.get("SIMULATOR_MANAGER_DISPATCH_TOKEN")
    callback = values.get("SIMULATOR_CALLBACK_TOKEN")
    if not dispatch or not callback or dispatch == callback:
        raise SimulatorRuntimeProfileError()
    if profile.signer_source_mode == "B9_SINGLE_KEY":
        if profile.signer_bundle_path is None:
            raise SimulatorRuntimeProfileError()
        provider = load_provisioned_signer_provider(profile.signer_bundle_path)
    elif profile.signer_source_mode == "PERF736_MULTI_KEY":
        if profile.signer_source_path is None or profile.expected_worker_ids is None:
            raise SimulatorRuntimeProfileError()
        try:
            records = load_disposable_signer_source(
                profile.signer_source_path,
                expected_worker_ids=profile.expected_worker_ids,
            )
            allowed_public_keys = frozenset(record.public_key_raw for record in records)

            def admit_public_key(candidate: bytes) -> None:
                if type(candidate) is not bytes or candidate not in allowed_public_keys:
                    raise ValueError("disposable signer identity mismatch")

            provider = CommittedKeyBundleProvider(
                records,
                admit_public_key=admit_public_key,
                max_records=147,
            )
        except Exception:
            # Parser and provider errors can contain source paths or key details.
            raise SimulatorRuntimeProfileError() from None
    else:
        raise SimulatorRuntimeProfileError()
    settings = Settings(
        host=profile.host,
        port=profile.port,
        manager_dispatch_token=SecretStr(dispatch),
        callback_token=SecretStr(callback),
        callback_url=profile.callback_url,
        dispatch_max_body_bytes=profile.dispatch_max_body_bytes,
        attempt_cache_max_entries=profile.attempt_cache_max_entries,
        attempt_cache_ttl_seconds=profile.attempt_cache_ttl_seconds,
        producer_concurrency_limit=profile.producer_concurrency_limit,
        admission_executor_workers=profile.admission_executor_workers,
        admission_max_outstanding=profile.admission_max_outstanding,
        shutdown_drain_timeout_seconds=profile.shutdown_drain_timeout_seconds,
    )
    return RuntimeComposition(
        settings=settings,
        provider=provider,
        callback_policy=profile.callback_policy,
        worker_count=profile.worker_count,
        max_in_flight=profile.max_in_flight,
        proof_workers=profile.proof_workers,
        proof_max_outstanding=profile.proof_max_outstanding,
    )
