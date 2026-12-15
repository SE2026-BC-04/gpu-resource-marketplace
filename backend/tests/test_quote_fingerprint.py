from dataclasses import replace
from hashlib import sha256
from uuid import UUID

import pytest

from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.escrow_intents.ports import NewIntent, QuoteTerms
from gpu_marketplace.escrow_intents.quote_fingerprint import DOMAIN, encode_quote_request, quote_request_sha256
from gpu_marketplace.storage.ports import AttachmentRef


INTENT_ID = UUID("11111111-1111-4111-8111-111111111111")
SOURCE_ID = UUID("22222222-2222-4222-8222-222222222222")
PIN_ID = UUID("33333333-3333-4333-8333-333333333333")
VECTOR_HEX = (
    "4750552d4d41524b4554504c4143453a51554f54452d524551554553543a56310a"
    "1111111111114111811111111111111144444444444444448444444444444444"
    "00000009726571756573742d3155555555555545558555555555555555"
    "000000020000003c0122222222222242228222222222222222"
    "0000000000000000000000000000000000000000000000000000000000000007"
    "000000000000000300000000000000040000000000007a69"
    "1111111111111111111111111111111111111111"
    "2222222222222222222222222222222222222222222222222222222222222222"
    "3333333333333333333333333333333333333333333333333333333333333333"
    "4444444444444444444444444444444444444444"
    "5555555555555555555555555555555555555555"
    "0000000000000000000000000000000000000000000000000000000000000348"
    "000000006b49d200"
    "6666666666666666666666666666666666666666666666666666666666666666"
    "0000000000000005"
    "66666666666646668666666666666666"
    "0000000000000006"
    "0133333333333343338333333333333333"
    "00000004762dc3a9"
    "abababababababababababababababababababababababababababababababab"
    "000000000000007b"
)


def facts():
    request = NewIntent(
        client_id=UUID("44444444-4444-4444-8444-444444444444"),
        request_key="request-1",
        listing_id=UUID("55555555-5555-4555-8555-555555555555"),
        requested_gpu_count=2,
        duration_seconds=60,
        attachment_object_id=SOURCE_ID,
    )
    terms = QuoteTerms(
        request_sha256=b"\0" * 32,  # excluded from its own fingerprint
        price_per_gpu_second_base_units=7,
        price_version=3,
        listing_version=4,
        deployment=DeploymentKey(31337, b"\x11" * 20, b"\x22" * 32),
        escrow_id=b"\x33" * 32,
        payer=b"\x44" * 20,
        payee=b"\x55" * 20,
        amount=840,
        expires_at=1_800_000_000,
        provider_ref=b"\x66" * 32,
        provider_version=5,
        payer_binding_id=UUID("66666666-6666-4666-8666-666666666666"),
        payer_binding_version=6,
        attachment=AttachmentRef(PIN_ID, "v-é", "ab" * 32, 123),
    )
    return request, terms


def test_fixed_vector_and_exact_encoding():
    request, terms = facts()
    encoded = encode_quote_request(intent_id=INTENT_ID, request=request, terms=terms)
    assert encoded.startswith(DOMAIN + INTENT_ID.bytes + request.client_id.bytes)
    assert b"\x00\x00\x00\x04v-\xc3\xa9" in encoded
    assert encoded.count(SOURCE_ID.bytes) == 1
    assert encoded.count(PIN_ID.bytes) == 1
    assert encoded.hex() == VECTOR_HEX
    assert quote_request_sha256(intent_id=INTENT_ID, request=request, terms=terms) == sha256(encoded).digest()
    assert quote_request_sha256(intent_id=INTENT_ID, request=request, terms=terms).hex() == "4ca8bf47e5954884ccb78432cb96363e030d669caf4348f7da81fd0362977be3"


@pytest.mark.parametrize("change", [
    lambda r, t: (replace(r, attachment_object_id=PIN_ID), t),
    lambda r, t: (r, replace(t, escrow_id=b"\x34" * 32)),
    lambda r, t: (r, replace(t, listing_version=5)),
    lambda r, t: (r, replace(t, payer_binding_version=7)),
    lambda r, t: (r, replace(t, attachment=replace(t.attachment, content_version="v-e\u0301"))),
])
def test_immutable_identity_changes_fingerprint(change):
    request, terms = facts()
    changed_request, changed_terms = change(request, terms)
    assert quote_request_sha256(intent_id=INTENT_ID, request=request, terms=terms) != quote_request_sha256(
        intent_id=INTENT_ID, request=changed_request, terms=changed_terms
    )


def test_fingerprint_field_is_not_recursive_and_null_attachment_is_distinct():
    request, terms = facts()
    baseline = quote_request_sha256(intent_id=INTENT_ID, request=request, terms=terms)
    assert baseline == quote_request_sha256(intent_id=INTENT_ID, request=request, terms=replace(terms, request_sha256=b"\xff" * 32))
    assert baseline != quote_request_sha256(
        intent_id=INTENT_ID,
        request=replace(request, attachment_object_id=None),
        terms=replace(terms, attachment=None),
    )


def test_rejects_unpaired_or_malformed_attachment_identity():
    request, terms = facts()
    with pytest.raises(ValueError):
        encode_quote_request(intent_id=INTENT_ID, request=request, terms=replace(terms, attachment=None))
    with pytest.raises(ValueError):
        encode_quote_request(intent_id=INTENT_ID, request=request, terms=replace(terms, attachment=replace(terms.attachment, sha256="AB" * 32)))
