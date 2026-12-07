from uuid import UUID

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gpu_marketplace_simulator.active_result_signing import sign_active_result
from gpu_marketplace_simulator.committed_signer import CommittedKeyBundle, CommittedKeyBundleProvider
from gpu_marketplace_simulator.signed_v1 import SignedResultV1Payload


def test_result_is_bound_to_active_worker_key():
    worker = UUID('11111111-1111-4111-8111-111111111111')
    key = UUID('22222222-2222-4222-8222-222222222222')
    private = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    provider = CommittedKeyBundleProvider([CommittedKeyBundle(worker, key, public, bytes(range(32)))], admit_public_key=lambda _: None)
    def payload(key_id):
        return SignedResultV1Payload(schema_version='1', result_id='33333333-3333-4333-8333-333333333333', job_id='44444444-4444-4444-8444-444444444444', attempt_id='55555555-5555-4555-8555-555555555555', worker_id=str(worker), listing_id='66666666-6666-4666-8666-666666666666', outcome='SUCCESS', failure_reason=None, result_digest='sha256:' + 'a' * 64, finished_at='2026-01-01T00:00:00.000000Z', key_id=str(key_id))
    signed = sign_active_result(provider, worker_id=worker, make_payload=payload)
    assert signed.payload.key_id == str(key)
    private.public_key().verify(signed.signature_bytes, signed.signing_message)

    def wrong_identity(key_id):
        return payload(key_id).model_copy(update={"worker_id": "77777777-7777-4777-8777-777777777777"})

    with pytest.raises(ValueError, match="payload identity"):
        sign_active_result(provider, worker_id=worker, make_payload=wrong_identity)

    def wrong_key(key_id):
        return payload(key_id).model_copy(update={"key_id": "88888888-8888-4888-8888-888888888888"})

    with pytest.raises(ValueError, match="payload identity"):
        sign_active_result(provider, worker_id=worker, make_payload=wrong_key)

    def quiesce_during_signing(key_id):
        assert provider.quiesce(worker_id=worker, drain_timeout=0) is False
        return payload(key_id)

    try:
        sign_active_result(provider, worker_id=worker, make_payload=quiesce_during_signing)
        assert provider.quiesce(worker_id=worker, drain_timeout=0) is True
    finally:
        provider.resume(worker_id=worker)

