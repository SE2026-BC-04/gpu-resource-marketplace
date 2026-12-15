"""Proposed TV4 quote-request fingerprint v1; freeze before funded activation.

This binds the server-owned intent request, source attachment identity and all
immutable quote terms except the fingerprint itself. It does not sign a quote
or establish that the supplied facts came from trusted providers.
"""

from hashlib import sha256
import re
from uuid import UUID

from .ports import NewIntent, QuoteTerms


DOMAIN = b"GPU-MARKETPLACE:QUOTE-REQUEST:V1\n"
_SHA256_HEX = re.compile(r"[0-9a-f]{64}\Z")


def _uint(value: int, width: int) -> bytes:
    if type(value) is not int or not 0 <= value < 1 << (8 * width):
        raise ValueError("fingerprint integer out of range")
    return value.to_bytes(width, "big")


def _text(value: str) -> bytes:
    if type(value) is not str:
        raise TypeError("fingerprint text must be a string")
    data = value.encode("utf-8", errors="strict")
    return _uint(len(data), 4) + data


def _optional_uuid(value: UUID | None) -> bytes:
    if value is None:
        return b"\x00"
    if not isinstance(value, UUID):
        raise TypeError("fingerprint object ID must be a UUID")
    return b"\x01" + value.bytes


def encode_quote_request(*, intent_id: UUID, request: NewIntent, terms: QuoteTerms) -> bytes:
    """Return exact bytes for SHA-256. Field order is normative for this proposal.

    Fixed integers: 4-byte request dimensions, 8-byte versions/chain/expiry,
    32-byte price/amount, all unsigned big-endian. Text is exact UTF-8 with a
    4-byte byte-length; no normalization. Nullable fields use 00 or 01.
    """
    if not isinstance(intent_id, UUID) or not isinstance(request, NewIntent) or not isinstance(terms, QuoteTerms):
        raise TypeError("fingerprint requires typed server-owned facts")
    parts = [
        DOMAIN,
        intent_id.bytes,
        request.client_id.bytes,
        _text(request.request_key),
        request.listing_id.bytes,
        _uint(request.requested_gpu_count, 4),
        _uint(request.duration_seconds, 4),
        _optional_uuid(request.attachment_object_id),
        _uint(terms.price_per_gpu_second_base_units, 32),
        _uint(terms.price_version, 8),
        _uint(terms.listing_version, 8),
        _uint(terms.deployment.chain_id, 8),
        terms.deployment.contract,
        terms.deployment.deployment_id,
        terms.escrow_id,
        terms.payer,
        terms.payee,
        _uint(terms.amount, 32),
        _uint(terms.expires_at, 8),
        terms.provider_ref,
        _uint(terms.provider_version, 8),
        terms.payer_binding_id.bytes,
        _uint(terms.payer_binding_version, 8),
    ]
    ref = terms.attachment
    if (request.attachment_object_id is None) != (ref is None):
        raise ValueError("source and pinned attachment must both be present or absent")
    if ref is None:
        parts.append(b"\x00")
    else:
        if _SHA256_HEX.fullmatch(ref.sha256) is None or type(ref.size_bytes) is not int or ref.size_bytes <= 0:
            raise ValueError("invalid pinned attachment identity")
        parts.extend((b"\x01", ref.object_id.bytes, _text(ref.content_version), bytes.fromhex(ref.sha256), _uint(ref.size_bytes, 8)))
    return b"".join(parts)


def quote_request_sha256(*, intent_id: UUID, request: NewIntent, terms: QuoteTerms) -> bytes:
    return sha256(encode_quote_request(intent_id=intent_id, request=request, terms=terms)).digest()
