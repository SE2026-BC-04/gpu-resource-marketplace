"""Typed C-ABI EIP-712 Quote signing, without caller-selected messages or digests.

The key is injected by the API composition root. This module does not publish a
quote: the committed snapshot and the store's fenced publication remain required.
"""

from __future__ import annotations

from Crypto.Hash import keccak
from coincurve import PrivateKey

from gpu_marketplace.common.chain_values import DeploymentKey, MAX_UINT256, require_bytes

from .ports import QuoteTerms


_DOMAIN_TYPE = bytes.fromhex("8b73c3c69bb8fe3d512ecc4cf759cc79239f7b179b0ffacaa9a75d522b39400f")
_QUOTE_TYPE = bytes.fromhex("241b0d7102c2c91a1a4371d419320863f254fe4a3ad9745598bf98c0be7a52c8")


def _hash(data: bytes) -> bytes:
    return keccak.new(digest_bits=256, data=data).digest()


def _word(value: int, maximum: int) -> bytes:
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError("invalid Quote integer")
    return value.to_bytes(32, "big")


def quote_digest(terms: QuoteTerms) -> bytes:
    """Hash exactly the eight on-chain Quote fields and its pinned deployment."""
    if not isinstance(terms, QuoteTerms):
        raise TypeError("QuoteTerms required")
    deployment = terms.deployment
    domain = _hash(
        _DOMAIN_TYPE
        + _hash(b"Foxism Job Escrow")
        + _hash(b"1")
        + _word(deployment.chain_id, MAX_UINT256)
        + b"\x00" * 12 + deployment.contract
    )
    struct = _hash(
        _QUOTE_TYPE
        + terms.escrow_id
        + b"\x00" * 12 + terms.payer
        + b"\x00" * 12 + terms.payee
        + _word(terms.amount, MAX_UINT256)
        + _word(terms.expires_at, 2**64 - 1)
        + terms.provider_ref
        + _word(terms.provider_version, 2**64 - 1)
        + deployment.deployment_id
    )
    return _hash(b"\x19\x01" + domain + struct)


class QuoteSigner:
    """Keep a dedicated secp256k1 key in memory; sign typed quotes only."""

    def __init__(self, *, private_key: bytes, deployment: DeploymentKey) -> None:
        require_bytes(private_key, 32, "quote_signer_key", nonzero=True)
        if not isinstance(deployment, DeploymentKey):
            raise TypeError("DeploymentKey required")
        self._key = PrivateKey(private_key)
        self._deployment = deployment

    def __repr__(self) -> str:
        return "QuoteSigner(<redacted>)"

    def sign(self, terms: QuoteTerms) -> bytes:
        if not isinstance(terms, QuoteTerms) or terms.deployment != self._deployment:
            raise ValueError("quote deployment mismatch")
        recoverable = self._key.sign_recoverable(quote_digest(terms), hasher=None)
        if recoverable[64] not in (0, 1):
            raise ValueError("unsupported recovery id")
        return recoverable[:64] + bytes((recoverable[64] + 27,))
