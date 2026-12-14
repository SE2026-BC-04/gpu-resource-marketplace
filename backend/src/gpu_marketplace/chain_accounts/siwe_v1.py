"""Wallet proof, version 1: ERC-4361 text signed with ERC-191 (C-ABI SIGNING.md sections 1.2 and 2).

Pure functions of their arguments: nothing is read, stored, drawn or logged here. A passing proof is
not a login and grants nothing. The caller authenticates the account, loads its challenge with
``WalletStore.load_challenge`` and calls ``verify_wallet_proof`` outside any transaction.
``consume_and_bind`` still decides expiry with the database clock, unused state and binding version.
No error of this module carries the message or the signature.
"""

from __future__ import annotations

import re
from contextlib import suppress
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from Crypto.Hash import keccak

from gpu_marketplace.chain_accounts.ports import ChallengePurpose, MessageRenderer, StoredChallenge
from gpu_marketplace.common.chain_values import require, require_bytes, require_int

SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
# PROPOSED server text: the wording of vectors/siwe.json.
STATEMENT_V1 = (
    "Link this wallet to your Foxism account. Purpose: {purpose}. This signature does not approve any payment."
)

_SIGNATURE_BYTES = 65
_VISIBLE_ASCII = re.compile(r"[!-~]+")
_NONCE = re.compile(r"[A-Za-z0-9]{22,}")  # 22 is the fewest characters that can hold 128 bits
_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")


class ProofRefusal(StrEnum):
    """Labels of vectors/siwe.json, plus the two recovery and scalar cases. Not API errors."""

    MESSAGE_MISMATCH = "MESSAGE_MISMATCH"
    CHALLENGE_EXPIRED = "CHALLENGE_EXPIRED"
    SIGNATURE_LENGTH = "SIGNATURE_LENGTH"
    SIGNATURE_V = "SIGNATURE_V"
    SIGNATURE_SCALAR = "SIGNATURE_SCALAR"
    SIGNATURE_HIGH_S = "SIGNATURE_HIGH_S"
    RECOVERY_FAILED = "RECOVERY_FAILED"
    SIGNER_MISMATCH = "SIGNER_MISMATCH"


class WalletProofError(ValueError):
    def __init__(self, refusal: ProofRefusal) -> None:
        super().__init__(f"wallet proof refused: {refusal.value}")
        self.refusal = refusal


class AddressRecovery(Protocol):
    def recover_address(self, digest: bytes, signature: bytes) -> bytes:
        """The 20-byte signer of a 32-byte ``digest``, which is not hashed again.

        ``signature`` is ``r || s || v`` with ``v`` 27 or 28. Raises if nothing can be recovered.
        """
        ...


def keccak256(raw: bytes) -> bytes:
    # Keccak-256, not NIST SHA3-256 (hashlib.sha3_256).
    return keccak.new(digest_bits=256, data=raw).digest()


def to_eip55(address: bytes) -> str:
    require_bytes(address, 20, "address")
    lower = address.hex()
    checksum = keccak256(lower.encode("ascii")).hex()
    return "0x" + "".join(c.upper() if int(h, 16) >= 8 else c for c, h in zip(lower, checksum, strict=False))


def parse_eip55(text: str) -> bytes:
    """Only the exact EIP-55 spelling of a non-zero address is accepted."""
    if type(text) is str and _ADDRESS.fullmatch(text):
        address = bytes.fromhex(text[2:])
        if any(address) and to_eip55(address) == text:
            return address
    raise ValueError("address must be a non-zero EIP-55 address")


def _require_aware(value: object, name: str) -> None:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _to_milliseconds(value: datetime) -> datetime:
    """UTC, truncated to the precision that the message states."""
    value = value.astimezone(UTC)
    return value.replace(microsecond=value.microsecond // 1000 * 1000)


def _instant(value: datetime, name: str) -> str:
    _require_aware(value, name)
    return _to_milliseconds(value).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def siwe_message(
    *,
    domain: str,
    uri: str,
    address: bytes,
    chain_id: int,
    purpose: ChallengePurpose,
    nonce: str,
    issued_at: datetime,
    expires_at: datetime,
    request_id: str,
) -> str:
    """The exact text to sign. ``domain`` and ``uri`` come from trusted configuration, never from a request."""
    for name, value in (("domain", domain), ("uri", uri), ("request_id", request_id)):
        require(type(value) is str and _VISIBLE_ASCII.fullmatch(value), name)
    require_bytes(address, 20, "address", nonzero=True)
    require_int(chain_id, "chain_id", minimum=1)
    require(isinstance(purpose, ChallengePurpose), "purpose")
    require(type(nonce) is str and _NONCE.fullmatch(nonce), "nonce")
    return "\n".join(
        (
            f"{domain} wants you to sign in with your Ethereum account:",
            to_eip55(address),
            "",
            STATEMENT_V1.format(purpose=purpose.value),
            "",
            f"URI: {uri}",
            "Version: 1",
            f"Chain ID: {chain_id}",
            f"Nonce: {nonce}",
            f"Issued At: {_instant(issued_at, 'issued_at')}",
            f"Expiration Time: {_instant(expires_at, 'expires_at')}",
            f"Request ID: {request_id}",
        )
    )


def challenge_renderer(
    *, domain: str, uri: str, address: bytes, chain_id: int, purpose: ChallengePurpose, nonce: str
) -> MessageRenderer:
    """The ``NewChallenge.render`` of B04A. The store supplies the challenge ID and both instants."""

    def render(challenge_id: UUID, issued_at: datetime, expires_at: datetime) -> str:
        return siwe_message(
            domain=domain,
            uri=uri,
            address=address,
            chain_id=chain_id,
            purpose=purpose,
            nonce=nonce,
            issued_at=issued_at,
            expires_at=expires_at,
            request_id=str(challenge_id),
        )

    return render


def erc191_digest(message: str) -> bytes:
    """``personal_sign`` digest. The length is that of the UTF-8 bytes."""
    raw = message.encode("utf-8")
    return keccak256(b"\x19Ethereum Signed Message:\n" + str(len(raw)).encode("ascii") + raw)


def _require_signature_form(signature: bytes) -> None:
    if type(signature) is not bytes or len(signature) != _SIGNATURE_BYTES:
        raise WalletProofError(ProofRefusal.SIGNATURE_LENGTH)
    if signature[64] not in (27, 28):
        raise WalletProofError(ProofRefusal.SIGNATURE_V)
    r = int.from_bytes(signature[:32], "big")
    s = int.from_bytes(signature[32:64], "big")
    if not (0 < r < SECP256K1_N and 0 < s < SECP256K1_N):
        raise WalletProofError(ProofRefusal.SIGNATURE_SCALAR)
    if s > SECP256K1_N // 2:
        raise WalletProofError(ProofRefusal.SIGNATURE_HIGH_S)


def verify_wallet_proof(
    *,
    challenge: StoredChallenge,
    message: str,
    signature: bytes,
    now: datetime,
    recovery: AddressRecovery,
) -> None:
    """Return only if ``signature`` is a proof of the challenged wallet over the stored text; else raise.

    ``challenge`` must be the one loaded for the authenticated account. ``now`` is the caller's trusted clock.
    """
    _require_aware(now, "now")
    stored = challenge.challenge
    # For strings, equality is equality of their UTF-8 bytes.
    if type(message) is not str or message != stored.message:
        raise WalletProofError(ProofRefusal.MESSAGE_MISMATCH)
    # The signed text states milliseconds, so a finer stored instant does not extend it.
    if now >= _to_milliseconds(stored.expires_at):
        raise WalletProofError(ProofRefusal.CHALLENGE_EXPIRED)
    _require_signature_form(signature)

    digest = erc191_digest(stored.message)
    address = None
    # Refused below, outside this block, so no library error is kept as context.
    with suppress(Exception):
        address = recovery.recover_address(digest, signature)
    if type(address) is not bytes or len(address) != 20 or not any(address):
        raise WalletProofError(ProofRefusal.RECOVERY_FAILED)
    if address != challenge.address:
        raise WalletProofError(ProofRefusal.SIGNER_MISMATCH)
