"""G1's typed boundary for an active Worker-to-signer key bundle.

This module defines no key store, private-key loader, provisioner, default signer,
or runtime wiring. A provider must acquire the Worker/key/signer tuple atomically
and keep the returned lease active through signing. Key-writer serialization and
the D-03 provisioning identity remain owned by their existing lifecycle paths.
The provider may expose only a committed, registered key bundle that has passed
the existing key-admission checks; this boundary does not replace provisioning
or key-material validation.

During rotation or restart, a provider must quiesce the affected Worker: refuse
new leases, drain leases already issued, then publish a fresh immutable bundle
with a new ``key_id``. It must never replace private material under an existing
``key_id``. A definitive absence maps to 404; unreadable, unavailable, mismatched,
or quiescing state maps to 503. No production timeout or concurrency budget is
selected here.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from typing import ContextManager, Protocol
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from gpu_marketplace_simulator.signer_proof import signer_proof_message


class ActiveSignerUnavailableCode(StrEnum):
    """Redacted internal reason why no ready signer proof can be produced."""

    PROVIDER_UNAVAILABLE = "provider_unavailable"
    KEY_BUNDLE_UNREADABLE = "key_bundle_unreadable"
    IDENTITY_MISMATCH = "identity_mismatch"
    QUIESCING = "quiescing"
    SIGNER_FAILURE = "signer_failure"
    SIGNATURE_MISMATCH = "signature_mismatch"


class WorkerKeyBundleNotFound(Exception):
    """A definitive lookup result: this Worker has no registered key bundle (HTTP 404)."""

    http_status = 404


class ActiveSignerUnavailable(Exception):
    """Fail-closed provider/signer state (HTTP 503), with no secret detail."""

    http_status = 503

    def __init__(self, code: ActiveSignerUnavailableCode) -> None:
        if not isinstance(code, ActiveSignerUnavailableCode):
            raise TypeError("code must be an ActiveSignerUnavailableCode")
        self.code = code
        super().__init__(code.value)


class BoundEd25519Signer(Protocol):
    """One signer bound to one immutable public-key identity.

    Unlike the older Signed Result V1 port, this method accepts no Worker or
    ``key_id`` arguments; callers cannot ask a signer to select an identity at
    the moment of signing.
    """

    @property
    def public_key_raw(self) -> bytes:
        """Return this signer's exact 32-byte Ed25519 public key."""

    def sign(self, message: bytes) -> bytes:
        """Return exactly 64 raw Ed25519 signature bytes for ``message``."""


@dataclass(frozen=True, slots=True)
class ActiveSignerBundle:
    """One immutable, atomic binding of Worker, registered key and signer.

    ``signer_identity`` is the lowercase SHA-256 hex fingerprint of
    ``public_key_raw``. It is the cryptographic identity consumed by the
    Manager readiness contract, not the D-03 provisioning service identity.
    """

    worker_id: UUID
    key_id: UUID
    public_key_raw: bytes
    signer: BoundEd25519Signer

    def __post_init__(self) -> None:
        if (
            type(self.worker_id) is not UUID
            or self.worker_id.version != 4
            or type(self.key_id) is not UUID
            or self.key_id.version != 4
        ):
            raise ActiveSignerUnavailable(ActiveSignerUnavailableCode.IDENTITY_MISMATCH)
        if type(self.public_key_raw) is not bytes or len(self.public_key_raw) != 32:
            raise ActiveSignerUnavailable(ActiveSignerUnavailableCode.KEY_BUNDLE_UNREADABLE)
        try:
            signer_public_key = self.signer.public_key_raw
        except Exception:
            raise ActiveSignerUnavailable(
                ActiveSignerUnavailableCode.KEY_BUNDLE_UNREADABLE
            ) from None
        if type(signer_public_key) is not bytes or signer_public_key != self.public_key_raw:
            raise ActiveSignerUnavailable(ActiveSignerUnavailableCode.IDENTITY_MISMATCH)
        try:
            Ed25519PublicKey.from_public_bytes(self.public_key_raw)
        except (TypeError, ValueError):
            raise ActiveSignerUnavailable(
                ActiveSignerUnavailableCode.KEY_BUNDLE_UNREADABLE
            ) from None

    @property
    def public_key_fingerprint(self) -> str:
        """Lowercase SHA-256 hex of the exact raw Ed25519 public key."""
        return sha256(self.public_key_raw).hexdigest()

    @property
    def signer_identity(self) -> str:
        """Stable cryptographic signer identity, equal to the key fingerprint."""
        return self.public_key_fingerprint


class ActiveSignerProvider(Protocol):
    """Atomic active-bundle resolver used by the Simulator HTTP consumer.

    The context manager is a lease: it must pin the returned bundle and keep
    rotation from retiring/replacing it until the consumer exits the context.
    Quiescing blocks new leases and drains existing ones before key replacement.
    """

    def acquire_active(self, *, worker_id: UUID) -> ContextManager[ActiveSignerBundle]:
        """Acquire one ready bundle or raise a typed 404/503 provider fault."""


@dataclass(frozen=True, slots=True)
class ActiveSignerProof:
    """G1 result bound to the exact key identity that produced the signature."""

    worker_id: UUID
    key_id: UUID
    signer_identity: str
    signature_raw: bytes


def sign_active_signer_proof(
    provider: ActiveSignerProvider,
    *,
    worker_id: UUID,
    nonce_raw: bytes,
) -> ActiveSignerProof:
    """Acquire and sign under one active-bundle lease.

    The provider lease remains held until signing and signature verification
    finish, so a rotation cannot retire or replace the selected identity in the
    middle of this operation. The signature is checked against that same
    immutable public key before it is returned.
    """
    if type(worker_id) is not UUID or worker_id.version != 4:
        raise ActiveSignerUnavailable(ActiveSignerUnavailableCode.IDENTITY_MISMATCH)
    if type(nonce_raw) is not bytes or len(nonce_raw) != 32:
        raise ValueError("nonce_raw must be exactly 32 bytes")

    try:
        with provider.acquire_active(worker_id=worker_id) as bundle:
            return _sign_bundle(bundle, worker_id=worker_id, nonce_raw=nonce_raw)
    except (WorkerKeyBundleNotFound, ActiveSignerUnavailable):
        raise
    except Exception:
        raise ActiveSignerUnavailable(
            ActiveSignerUnavailableCode.PROVIDER_UNAVAILABLE
        ) from None


def _sign_bundle(
    bundle: ActiveSignerBundle,
    *,
    worker_id: UUID,
    nonce_raw: bytes,
) -> ActiveSignerProof:
    if type(bundle) is not ActiveSignerBundle or bundle.worker_id != worker_id:
        raise ActiveSignerUnavailable(ActiveSignerUnavailableCode.IDENTITY_MISMATCH)
    message = signer_proof_message(str(worker_id), str(bundle.key_id), nonce_raw)
    try:
        signature = bundle.signer.sign(message)
    except Exception:
        raise ActiveSignerUnavailable(ActiveSignerUnavailableCode.SIGNER_FAILURE) from None
    if type(signature) is not bytes or len(signature) != 64:
        raise ActiveSignerUnavailable(ActiveSignerUnavailableCode.SIGNER_FAILURE)
    try:
        Ed25519PublicKey.from_public_bytes(bundle.public_key_raw).verify(signature, message)
    except (InvalidSignature, TypeError, ValueError):
        raise ActiveSignerUnavailable(ActiveSignerUnavailableCode.SIGNATURE_MISMATCH) from None

    return ActiveSignerProof(
        worker_id=bundle.worker_id,
        key_id=bundle.key_id,
        signer_identity=bundle.signer_identity,
        signature_raw=signature,
    )
