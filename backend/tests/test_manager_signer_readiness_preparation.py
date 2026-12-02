from datetime import datetime, timezone

from fixtures.manager_signer_readiness import make_test_only_signer_readiness_shape


def test_g1_fixture_is_shape_only_and_cannot_claim_readiness() -> None:
    fixture = make_test_only_signer_readiness_shape(
        proof_expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc)
    )

    assert fixture.test_marker == "TEST_ONLY_NOT_PROOF"
    assert fixture.public_key_fingerprint == "0" * 64
    assert not hasattr(fixture, "ready")
    assert not hasattr(fixture, "signature")
    assert not hasattr(fixture, "private_key")
