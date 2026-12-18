"""Production wire transport of DEC-P3-CWALLET-HTTP-01 (#325 comment 7811006055), asserted against literal values.

The expected paths, statuses, codes and DTOs are written out here and not taken from ``wallet_doubles``, so a change to
the transport shows up as a change to this file.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from gpu_marketplace.chain_accounts.ports import BindResult, ChallengePurpose, CurrentBinding, IssuedChallenge
from gpu_marketplace.chain_accounts.siwe_v1 import ProofRefusal, to_eip55
from gpu_marketplace.chain_accounts.wallet_router import Refusal, WalletRequestRefused
from gpu_marketplace.chain_accounts.wallet_service import ProofOutcome
from gpu_marketplace.chain_accounts.wallet_transport import WalletHttpTransport

ADDRESS = bytes(range(1, 21))
CHALLENGE_ID = UUID("6f1d2c3e-4b5a-4c6d-8e7f-1a2b3c4d5e6f")
SIGNATURE = "0x" + "ab" * 64 + "1b"
TRANSPORT = WalletHttpTransport()


def test_paths_statuses_and_unauthenticated_code_are_the_approved_ones() -> None:
    assert TRANSPORT.challenge_path == "/api/v1/wallet/challenges"
    assert TRANSPORT.proof_path == "/api/v1/wallet/bindings"
    assert TRANSPORT.current_path == "/api/v1/wallet/bindings/current"
    assert (TRANSPORT.challenge_status, TRANSPORT.bound_status) == (201, 200)
    assert TRANSPORT.unauthenticated_code == "UNAUTHORIZED"


def test_the_challenge_request_is_exactly_one_eip55_address() -> None:
    assert TRANSPORT.parse_challenge({"address": to_eip55(ADDRESS)}) == ADDRESS


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({}, 422, "VALIDATION_ERROR"),
        ({"address": 5}, 422, "VALIDATION_ERROR"),
        ({"address": to_eip55(ADDRESS).lower()}, 422, "VALIDATION_ERROR"),
        ({"address": "0x" + "00" * 20}, 422, "VALIDATION_ERROR"),
        ({"address": to_eip55(ADDRESS), "purpose": "BIND"}, 400, "UNKNOWN_FIELD"),
        ({"address": to_eip55(ADDRESS), "chain_id": 1}, 400, "UNKNOWN_FIELD"),
    ],
)
def test_a_bad_challenge_request_is_refused_with_the_approved_code(body: dict, status: int, code: str) -> None:
    with pytest.raises(WalletRequestRefused) as caught:
        TRANSPORT.parse_challenge(body)

    assert (caught.value.refusal.status, caught.value.refusal.code) == (status, code)


def test_the_proof_request_keeps_the_signed_bytes_exactly() -> None:
    message = "line one\nline two \n\n  trailing  \u00e9 "
    proof = TRANSPORT.parse_proof({"challenge_id": str(CHALLENGE_ID), "message": message, "signature": SIGNATURE})

    assert proof.challenge_id == CHALLENGE_ID
    assert proof.message == message  # not stripped, not normalized
    assert proof.signature == bytes.fromhex(SIGNATURE[2:])


@pytest.mark.parametrize(
    "changes",
    [
        {"challenge_id": str(CHALLENGE_ID).upper()},
        {"challenge_id": CHALLENGE_ID.hex},
        {"challenge_id": "6f1d2c3e-4b5a-1c6d-8e7f-1a2b3c4d5e6f"},  # not version 4
        {"challenge_id": 7},
        {"message": 7},
        {"signature": SIGNATURE[:-2]},
        {"signature": SIGNATURE + "00"},
        {"signature": SIGNATURE[2:]},
        {"signature": "0X" + SIGNATURE[2:]},
        {"signature": "0x" + "zz" * 65},
    ],
)
def test_a_bad_proof_field_is_a_validation_error(changes: dict) -> None:
    body = {"challenge_id": str(CHALLENGE_ID), "message": "m", "signature": SIGNATURE} | changes

    with pytest.raises(WalletRequestRefused) as caught:
        TRANSPORT.parse_proof(body)

    assert (caught.value.refusal.status, caught.value.refusal.code) == (422, "VALIDATION_ERROR")


@pytest.mark.parametrize("name", ["challenge_id", "message", "signature"])
def test_a_missing_proof_field_is_a_validation_error_and_an_extra_one_is_unknown(name: str) -> None:
    body = {"challenge_id": str(CHALLENGE_ID), "message": "m", "signature": SIGNATURE}
    del body[name]
    with pytest.raises(WalletRequestRefused) as missing:
        TRANSPORT.parse_proof(body)
    with pytest.raises(WalletRequestRefused) as extra:
        TRANSPORT.parse_proof(
            {"challenge_id": str(CHALLENGE_ID), "message": "m", "signature": SIGNATURE, "purpose": "BIND"}
        )

    assert (missing.value.refusal.status, missing.value.refusal.code) == (422, "VALIDATION_ERROR")
    assert (extra.value.refusal.status, extra.value.refusal.code) == (400, "UNKNOWN_FIELD")


def test_the_challenge_response_has_three_fields_and_a_six_digit_expiry() -> None:
    issued = IssuedChallenge(
        CHALLENGE_ID,
        datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=UTC),
        datetime(2026, 1, 2, 3, 9, 5, 123456, tzinfo=UTC),
        "the\nmessage",
    )

    assert TRANSPORT.render_challenge(issued) == {
        "challenge_id": str(CHALLENGE_ID),
        "message": "the\nmessage",
        "expires_at": "2026-01-02T03:09:05.123000Z",  # the signed text states milliseconds
    }


def test_the_bound_response_has_three_fields() -> None:
    outcome = ProofOutcome(BindResult.BOUND, CHALLENGE_ID, 3, ChallengePurpose.REBIND)

    assert TRANSPORT.render_bound(outcome) == {"binding_id": str(CHALLENGE_ID), "version": 3, "purpose": "REBIND"}


def test_the_current_binding_response_has_four_fields_and_an_eip55_address() -> None:
    binding = CurrentBinding(CHALLENGE_ID, ADDRESS, 4)

    assert TRANSPORT.render_current(binding, 31337) == {
        "binding_id": str(CHALLENGE_ID),
        "version": 4,
        "address": to_eip55(ADDRESS),
        "chain_id": 31337,
    }


_EXPIRED = (409, "WALLET_CHALLENGE_EXPIRED")
_STALE = (409, "WALLET_BINDING_STALE")
_INVALID = (422, "WALLET_PROOF_INVALID")


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (BindResult.NOT_FOUND, (404, "WALLET_CHALLENGE_NOT_FOUND")),
        (BindResult.CONSUMED, (409, "WALLET_CHALLENGE_CONSUMED")),
        (BindResult.EXPIRED, _EXPIRED),
        (BindResult.STALE_VERSION, _STALE),
        (BindResult.PURPOSE_MISMATCH, _STALE),
        (BindResult.ADDRESS_IN_USE, (409, "WALLET_ADDRESS_IN_USE")),
        (ProofRefusal.CHALLENGE_EXPIRED, _EXPIRED),
        *[
            (refusal, _INVALID)
            for refusal in (
                ProofRefusal.MESSAGE_MISMATCH,
                ProofRefusal.SIGNATURE_LENGTH,
                ProofRefusal.SIGNATURE_V,
                ProofRefusal.SIGNATURE_SCALAR,
                ProofRefusal.SIGNATURE_HIGH_S,
                ProofRefusal.RECOVERY_FAILED,
                ProofRefusal.SIGNER_MISMATCH,
            )
        ],
    ],
)
def test_every_outcome_has_the_approved_status_and_code(status: BindResult | ProofRefusal, expected: tuple) -> None:
    refusal = TRANSPORT.refuse_outcome(status)

    assert (refusal.status, refusal.code) == expected


def test_every_proof_refusal_is_mapped_and_all_bad_proofs_share_one_public_message() -> None:
    mapped = {
        status: TRANSPORT.refuse_outcome(status)
        for status in (*ProofRefusal, *BindResult)
        if status is not BindResult.BOUND
    }
    invalid = {refusal.message for status, refusal in mapped.items() if refusal.code == "WALLET_PROOF_INVALID"}

    assert all(isinstance(refusal, Refusal) for refusal in mapped.values())
    assert len(invalid) == 1  # the response never tells which check failed
    # a refusal is never a 401, so a client does not read it as an expired session
    assert all(refusal.status != 401 for refusal in mapped.values())


def test_rate_limited_is_429_without_a_retry_hint() -> None:
    refusal = TRANSPORT.refuse_rate_limited()

    assert (refusal.status, refusal.code) == (429, "RATE_LIMITED")
    assert "second" not in refusal.message.lower() and "retry" not in refusal.message.lower()


def test_the_transport_carries_no_deployment_value() -> None:
    # TTL, domain, URI, statement, body limit and limiter numbers are PENDING_PARAMS: none lives in the transport.
    public = {name for name in vars(WalletHttpTransport) if not name.startswith("_")}
    assert not public & {"challenge_ttl", "domain", "uri", "statement", "max_body_bytes", "window", "max_requests"}
