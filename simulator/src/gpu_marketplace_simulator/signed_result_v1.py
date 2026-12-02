"""Bind immutable Signed Result V1 receipt identity without verifying signatures."""
from uuid import UUID

from gpu_marketplace_simulator.signed_v1 import EnvelopeValidationError, envelope_from_json


class InvalidSignedResultV1(ValueError):
    """Malformed or identity-mismatched Signed Result V1 envelope."""


def validate_receipt_binding_v1(
    raw_envelope: bytes,
    *,
    outer_result_id: UUID,
    expected_attempt_id: UUID,
    expected_job_id: UUID,
    expected_worker_id: UUID,
    expected_listing_id: UUID,
) -> None:
    """Validate canonical structure and five identities, preserving original bytes."""
    expected = {
        "result_id": outer_result_id,
        "attempt_id": expected_attempt_id,
        "job_id": expected_job_id,
        "worker_id": expected_worker_id,
        "listing_id": expected_listing_id,
    }
    for field, value in expected.items():
        if type(value) is not UUID or value.version != 4:
            raise InvalidSignedResultV1(f"expected {field} must be UUIDv4")
    try:
        payload = envelope_from_json(raw_envelope).envelope.payload
    except EnvelopeValidationError as error:
        raise InvalidSignedResultV1(str(error)) from error
    for field, value in expected.items():
        if getattr(payload, field) != str(value):
            raise InvalidSignedResultV1(f"payload {field} differs from expected identity")
