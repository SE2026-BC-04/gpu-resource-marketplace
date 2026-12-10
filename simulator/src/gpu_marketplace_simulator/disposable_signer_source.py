"""Strict, bounded parser for the disposable PERF-736 signer source.

This module parses only a provisioner-owned artifact emitted after key
registration has committed. It performs no registry lookup, provider admission,
runtime wiring, or key provisioning. The Manager remains authoritative for
Worker/key registration before allocation.
"""
from __future__ import annotations

import base64
import binascii
from collections.abc import Collection
import json
from pathlib import Path
from typing import Final
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gpu_marketplace_simulator.committed_signer import CommittedKeyBundle
from gpu_marketplace_simulator.strict_json import (
    reject_duplicate_json_keys,
    reject_non_json_constant,
)


MAX_DISPOSABLE_SIGNER_SOURCE_BYTES: Final = 128 * 1024
MAX_DISPOSABLE_SIGNER_RECORDS: Final = 147
_ENVELOPE_FIELDS: Final = frozenset({"schema_version", "bundles"})
_RECORD_FIELDS: Final = frozenset(
    {
        "worker_id",
        "key_id",
        "public_key_raw",
        "private_key_seed",
        "registration_outcome",
    }
)
_REGISTRATION_OUTCOMES: Final = frozenset({"REGISTERED", "ALREADY_REGISTERED"})
_ERROR_MESSAGE: Final = "Invalid disposable signer source"


class DisposableSignerSourceError(ValueError):
    """Redacted error for every invalid or unavailable disposable source."""

    def __init__(self) -> None:
        super().__init__(_ERROR_MESSAGE)


def _invalid() -> DisposableSignerSourceError:
    return DisposableSignerSourceError()


def _expected_worker_set(value: Collection[UUID]) -> frozenset[UUID]:
    # Only ordinary, sized containers are accepted so validation itself cannot
    # consume an unbounded or stateful caller-provided iterable.
    if type(value) not in (set, frozenset, tuple, list):
        raise _invalid()
    if not 1 <= len(value) <= MAX_DISPOSABLE_SIGNER_RECORDS:
        raise _invalid()
    identities = tuple(value)
    if (
        any(type(worker_id) is not UUID or worker_id.version != 4 for worker_id in identities)
        or len(set(identities)) != len(identities)
    ):
        raise _invalid()
    return frozenset(identities)


def _uuid4(value: object) -> UUID:
    if type(value) is not str:
        raise _invalid()
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError):
        raise _invalid() from None
    if parsed.version != 4:
        raise _invalid()
    return parsed


def _decode_canonical_key(value: object) -> bytes:
    if type(value) is not str:
        raise _invalid()
    try:
        encoded = value.encode("ascii")
        # The existing one-record provisioned-bundle format is unpadded,
        # canonical base64url. Round-trip validation also rejects non-zero
        # unused trailing bits that permissive decoders otherwise accept.
        if not encoded or any(
            byte not in b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
            for byte in encoded
        ):
            raise _invalid()
        padded = encoded + b"=" * (-len(encoded) % 4)
        decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError, TypeError):
        raise _invalid() from None
    if len(decoded) != 32 or base64.urlsafe_b64encode(decoded).rstrip(b"=") != encoded:
        raise _invalid()
    return decoded


def _parse_bundle(value: object) -> CommittedKeyBundle:
    if type(value) is not dict or set(value) != _RECORD_FIELDS:
        raise _invalid()
    worker_id = _uuid4(value["worker_id"])
    key_id = _uuid4(value["key_id"])
    public_key = _decode_canonical_key(value["public_key_raw"])
    private_seed = _decode_canonical_key(value["private_key_seed"])
    outcome = value["registration_outcome"]
    if type(outcome) is not str or outcome not in _REGISTRATION_OUTCOMES:
        raise _invalid()

    try:
        derived_public = Ed25519PrivateKey.from_private_bytes(private_seed).public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
    except (TypeError, ValueError):
        raise _invalid() from None
    if derived_public != public_key:
        raise _invalid()
    return CommittedKeyBundle(
        worker_id=worker_id,
        key_id=key_id,
        public_key_raw=public_key,
        private_key_raw=private_seed,
    )


def parse_disposable_signer_source(
    payload: bytes, *, expected_worker_ids: Collection[UUID]
) -> tuple[CommittedKeyBundle, ...]:
    """Parse an exact bounded envelope and return all validated records atomically.

    ``expected_worker_ids`` is the caller's fixture-plan identity set. Every
    record must match it exactly. The returned tuple contains the existing
    immutable ``CommittedKeyBundle`` type; no provider is constructed here.
    """
    if type(payload) is not bytes or len(payload) > MAX_DISPOSABLE_SIGNER_SOURCE_BYTES:
        raise _invalid()

    try:
        expected = _expected_worker_set(expected_worker_ids)
        document = json.loads(
            payload.decode("utf-8", errors="strict"),
            object_pairs_hook=reject_duplicate_json_keys,
            parse_constant=reject_non_json_constant,
        )
        if type(document) is not dict or set(document) != _ENVELOPE_FIELDS:
            raise _invalid()
        schema_version = document["schema_version"]
        records = document["bundles"]
        if type(schema_version) is not int or schema_version != 1:
            raise _invalid()
        if (
            type(records) is not list
            or not 1 <= len(records) <= MAX_DISPOSABLE_SIGNER_RECORDS
            or len(records) != len(expected)
        ):
            raise _invalid()

        parsed = tuple(_parse_bundle(record) for record in records)
        worker_ids = tuple(record.worker_id for record in parsed)
        key_ids = tuple(record.key_id for record in parsed)
        public_keys = tuple(record.public_key_raw for record in parsed)
        if (
            len(set(worker_ids)) != len(worker_ids)
            or frozenset(worker_ids) != expected
            or len(set(key_ids)) != len(key_ids)
            or len(set(public_keys)) != len(public_keys)
        ):
            raise _invalid()
        return parsed
    except DisposableSignerSourceError:
        raise
    except Exception:
        # Do not attach decoder, filesystem, key or payload details to the public
        # error chain. Callers may log only this fixed exception message.
        raise _invalid() from None


def load_disposable_signer_source(
    path: str | Path, *, expected_worker_ids: Collection[UUID]
) -> tuple[CommittedKeyBundle, ...]:
    """Read at most 128 KiB + 1 bytes and parse a disposable source file."""
    try:
        with Path(path).open("rb") as source_file:
            payload = source_file.read(MAX_DISPOSABLE_SIGNER_SOURCE_BYTES + 1)
        return parse_disposable_signer_source(
            payload, expected_worker_ids=expected_worker_ids
        )
    except DisposableSignerSourceError:
        raise
    except Exception:
        # Paths and underlying I/O details are not part of the public error.
        raise _invalid() from None
