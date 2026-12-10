"""Sign a result under the active Worker's pinned signer lease."""
from collections.abc import Callable
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from gpu_marketplace_simulator.active_signer import ActiveSignerProvider
from gpu_marketplace_simulator.signed_v1 import SignedResultV1, SignedResultV1Payload, sign_payload


def sign_active_result(
    provider: ActiveSignerProvider, *, worker_id: UUID,
    make_payload: Callable[[UUID], SignedResultV1Payload],
) -> SignedResultV1:
    with provider.acquire_active(worker_id=worker_id) as bundle:
        if bundle.worker_id != worker_id:
            raise ValueError("active signer worker mismatch")
        payload = make_payload(bundle.key_id)
        if payload.worker_id != str(worker_id) or payload.key_id != str(bundle.key_id):
            raise ValueError("payload identity does not match active signer")

        class BoundAdapter:
            def sign(self, *, worker_id: str, key_id: str, message: bytes) -> bytes:
                if worker_id != str(bundle.worker_id) or key_id != str(bundle.key_id):
                    raise ValueError("signer identity mismatch")
                return bundle.signer.sign(message)

        signed = sign_payload(payload, BoundAdapter())
        Ed25519PublicKey.from_public_bytes(bundle.public_key_raw).verify(
            signed.signature_bytes, signed.signing_message
        )
        return signed
