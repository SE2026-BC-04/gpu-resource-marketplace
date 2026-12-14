"""``AddressRecovery`` on libsecp256k1, through coincurve. The only module that imports it."""

from __future__ import annotations

from coincurve import PublicKey

from gpu_marketplace.chain_accounts.siwe_v1 import keccak256


class CoincurveAddressRecovery:
    def recover_address(self, digest: bytes, signature: bytes) -> bytes:
        """``signature`` is ``r || s || v``; its form is checked by ``verify_wallet_proof`` first."""
        if len(signature) != 65 or signature[64] not in (27, 28):
            raise ValueError("signature must be r, s and v of 27 or 28")
        # The library takes a recovery ID of 0 or 1. hasher=None: the digest is used as it is.
        public_key = PublicKey.from_signature_and_message(
            signature[:64] + bytes([signature[64] - 27]), digest, hasher=None
        )
        return keccak256(public_key.format(compressed=False)[1:])[12:]
