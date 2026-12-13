"""SIWE and ERC-191 wallet proof against the C-ABI vectors (SIGNING.md sections 1.2 and 2, vectors/siwe.json).

The vector file is read in place, never copied. Its keys are public Anvil test keys; test data only.
T-004..T-006 need the B04A challenge table and are NOT_RUN here.
"""

import json
import traceback
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest

from gpu_marketplace.chain_accounts.ports import (
    ChallengePurpose,
    IssuedChallenge,
    NewChallenge,
    StoredChallenge,
)
from gpu_marketplace.chain_accounts.recovery_adapter import CoincurveAddressRecovery
from gpu_marketplace.chain_accounts.siwe_v1 import (
    SECP256K1_N,
    ProofRefusal,
    WalletProofError,
    challenge_renderer,
    erc191_digest,
    parse_eip55,
    siwe_message,
    to_eip55,
    verify_wallet_proof,
)

REPOSITORY = Path(__file__).resolve().parents[3]
VECTORS = REPOSITORY / "docs/architecture/phases/phase3-mvp/c-abi/vectors/siwe.json"
DOCUMENT = json.loads(VECTORS.read_text(encoding="utf-8"))
CASES = {case["id"]: case for case in DOCUMENT["cases"]}
STATEFUL = {case["id"]: case for case in DOCUMENT["stateful"]}
RECOVERY = CoincurveAddressRecovery()


def _bytes(text: str) -> bytes:
    return bytes.fromhex(text.removeprefix("0x"))


def _instant(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _stored(case: dict) -> StoredChallenge:
    stored = case["storedChallenge"]
    fields = stored["fields"]
    return StoredChallenge(
        challenge=IssuedChallenge(
            challenge_id=UUID(int=1),
            issued_at=_instant(fields["issuedAt"]),
            expires_at=_instant(fields["expirationTime"]),
            message=stored["text"],
        ),
        user_id=UUID(int=2),
        chain_id=fields["chainId"],
        address=_bytes(fields["address"]),
        domain=fields["domain"],
        purpose=ChallengePurpose(stored["purpose"]),
        binding_version=0,
        consumed_at=None,
    )


VALID = CASES["S-001"]
STORED = _stored(VALID)
MESSAGE = VALID["submittedText"]
SIGNATURE = _bytes(VALID["signature"])
NOW = STORED.challenge.issued_at + timedelta(seconds=1)


class _Recovery:
    """Returns a fixed address, or raises, and records what it was given."""

    def __init__(self, result: object = STORED.address) -> None:
        self.result = result
        self.calls: list[tuple[bytes, bytes]] = []

    def recover_address(self, digest: bytes, signature: bytes) -> bytes:
        self.calls.append((digest, signature))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def _verify(**changes: object) -> None:
    arguments = {
        "challenge": STORED,
        "message": MESSAGE,
        "signature": SIGNATURE,
        "now": NOW,
        "recovery": RECOVERY,
    }
    verify_wallet_proof(**(arguments | changes))


def _refused(**changes: object) -> WalletProofError:
    with pytest.raises(WalletProofError) as caught:
        _verify(**changes)
    return caught.value


def _signature(r: int, s: int, v: int = 27) -> bytes:
    return r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([v])


def test_every_vector_case_is_covered() -> None:
    assert set(CASES) == {f"S-{number:03d}" for number in range(1, 14)}
    assert set(STATEFUL) == {f"T-{number:03d}" for number in range(1, 7)}
    assert len(CASES) == DOCUMENT["meta"]["caseCount"]["signature"]


@pytest.mark.parametrize("case_id", sorted(CASES))
def test_vector_case(case_id: str) -> None:
    case = CASES[case_id]
    changes = {
        "challenge": _stored(case),
        "message": case["submittedText"],
        "signature": _bytes(case["signature"]),
    }
    expected = case["expect"]
    if expected["stateless"] == "accept":
        _verify(**changes)
    else:
        assert _refused(**changes).refusal == ProofRefusal(expected["reason"])


@pytest.mark.parametrize("case_id", sorted(CASES))
def test_vector_digests_and_recovered_address(case_id: str) -> None:
    case = CASES[case_id]
    assert erc191_digest(case["submittedText"]) == _bytes(case["digest"])
    assert erc191_digest(case["signedText"]) == _bytes(case["signedDigest"])
    if case["recoveredAddress"] is not None:
        recovered = RECOVERY.recover_address(_bytes(case["digest"]), _bytes(case["signature"]))
        assert to_eip55(recovered) == case["recoveredAddress"]


@pytest.mark.parametrize("case_id", sorted(CASES))
def test_rendered_message_is_the_vector_text(case_id: str) -> None:
    stored = CASES[case_id]["storedChallenge"]
    fields = stored["fields"]
    text = siwe_message(
        domain=fields["domain"],
        uri=fields["uri"],
        address=_bytes(fields["address"]),
        chain_id=fields["chainId"],
        purpose=ChallengePurpose(stored["purpose"]),
        nonce=fields["nonce"],
        issued_at=_instant(fields["issuedAt"]),
        expires_at=_instant(fields["expirationTime"]),
        request_id=fields["requestId"],
    )
    assert text == stored["text"]


@pytest.mark.parametrize("case_id", ["T-001", "T-002", "T-003"])
def test_vector_expiry_boundary(case_id: str) -> None:
    case = STATEFUL[case_id]
    now = datetime.fromtimestamp(case["now"], UTC)
    assert int(STORED.challenge.expires_at.timestamp()) == case["expirationTimeUnix"]
    if case["result"] == "accept":
        _verify(now=now)
    else:
        assert _refused(now=now).refusal == ProofRefusal(case["reason"])


def test_the_signed_millisecond_text_bounds_a_finer_stored_expiry() -> None:
    expires_at = STORED.challenge.expires_at
    stored = replace(STORED, challenge=replace(STORED.challenge, expires_at=expires_at + timedelta(microseconds=999)))
    _verify(challenge=stored, now=expires_at - timedelta(microseconds=1))
    assert _refused(challenge=stored, now=expires_at).refusal == ProofRefusal.CHALLENGE_EXPIRED


def test_a_naive_clock_is_not_accepted() -> None:
    with pytest.raises(ValueError, match="^now must be timezone-aware$"):
        _verify(now=NOW.replace(tzinfo=None))


def _renderer(**changes: object):
    fields = VALID["storedChallenge"]["fields"]
    arguments = {
        "domain": fields["domain"],
        "uri": fields["uri"],
        "address": _bytes(fields["address"]),
        "chain_id": fields["chainId"],
        "purpose": ChallengePurpose.BIND,
        "nonce": fields["nonce"],
    }
    return challenge_renderer(**(arguments | changes))


def test_renderer_is_the_b04a_message_renderer() -> None:
    challenge = NewChallenge(
        user_id=UUID(int=2),
        chain_id=STORED.chain_id,
        address=STORED.address,
        domain=STORED.domain,
        purpose=ChallengePurpose.BIND,
        binding_version=0,
        nonce_digest=b"\x01" * 32,
        render=_renderer(),
        ttl=timedelta(minutes=5),
    )
    issued = datetime(2030, 1, 1, 7, 0, 0, 123999, tzinfo=timezone(timedelta(hours=7)))
    text = challenge.render(UUID(int=3), issued, issued + challenge.ttl)
    assert "\nIssued At: 2030-01-01T00:00:00.123Z\n" in text
    assert "\nExpiration Time: 2030-01-01T00:05:00.123Z\n" in text
    assert text.endswith(f"\nRequest ID: {UUID(int=3)}")


@pytest.mark.parametrize(
    "changes",
    [
        {"domain": "app.example.test\nevil"},
        {"domain": ""},
        {"uri": "https://app.example.test/wallet\nNonce: x"},
        {"uri": "https://app.example.test/a b"},
        {"address": bytes(20)},
        {"address": b"\x01" * 19},
        {"chain_id": 0},
        {"chain_id": True},
        {"purpose": "BIND"},
        {"nonce": "a" * 21},
        {"nonce": "0123456789abcdef-123456789abcdef"},
    ],
)
def test_renderer_refuses_unusable_input(changes: dict) -> None:
    with pytest.raises(ValueError):
        _renderer(**changes)(UUID(int=3), NOW, NOW + timedelta(minutes=5))


def test_eip55_round_trip_and_wrong_checksum() -> None:
    text = VALID["storedChallenge"]["fields"]["address"]
    assert to_eip55(parse_eip55(text)) == text
    wrong = text.replace("C", "c", 1)
    assert wrong != text
    for value in (wrong, text.lower(), text[2:], text + "0", "0x" + "0" * 40, "0x" + "g" * 40, None):
        with pytest.raises(ValueError, match="^address must be a non-zero EIP-55 address$"):
            parse_eip55(value)


@pytest.mark.parametrize("position", [0, len(MESSAGE) // 2, len(MESSAGE) - 1])
def test_one_changed_byte_is_refused(position: int) -> None:
    changed = MESSAGE[:position] + chr(ord(MESSAGE[position]) ^ 1) + MESSAGE[position + 1 :]
    assert _refused(message=changed).refusal == ProofRefusal.MESSAGE_MISMATCH


@pytest.mark.parametrize(
    "message",
    [MESSAGE + "\n", MESSAGE[:-1], MESSAGE.replace("\n", "\r\n"), MESSAGE.encode(), None, "\ud800"],
)
def test_other_messages_are_refused(message: object) -> None:
    assert _refused(message=message).refusal == ProofRefusal.MESSAGE_MISMATCH


def test_wrong_checksum_in_the_submitted_message_is_refused() -> None:
    address = VALID["storedChallenge"]["fields"]["address"]
    message = MESSAGE.replace(address, address.lower())
    assert _refused(message=message).refusal == ProofRefusal.MESSAGE_MISMATCH


@pytest.mark.parametrize(
    ("signature", "refusal"),
    [
        (b"", ProofRefusal.SIGNATURE_LENGTH),
        (SIGNATURE[:64], ProofRefusal.SIGNATURE_LENGTH),
        (SIGNATURE + b"\x00", ProofRefusal.SIGNATURE_LENGTH),
        (bytearray(SIGNATURE), ProofRefusal.SIGNATURE_LENGTH),
        ("0x" + SIGNATURE.hex(), ProofRefusal.SIGNATURE_LENGTH),
        *((SIGNATURE[:64] + bytes([v]), ProofRefusal.SIGNATURE_V) for v in (0, 1, 26, 29, 255)),
        (_signature(0, 1), ProofRefusal.SIGNATURE_SCALAR),
        (_signature(SECP256K1_N, 1), ProofRefusal.SIGNATURE_SCALAR),
        (_signature(2**256 - 1, 1), ProofRefusal.SIGNATURE_SCALAR),
        (_signature(1, 0), ProofRefusal.SIGNATURE_SCALAR),
        (_signature(1, SECP256K1_N), ProofRefusal.SIGNATURE_SCALAR),
        (_signature(1, SECP256K1_N // 2 + 1), ProofRefusal.SIGNATURE_HIGH_S),
        (_signature(1, SECP256K1_N - 1), ProofRefusal.SIGNATURE_HIGH_S),
    ],
)
def test_signature_form(signature: object, refusal: ProofRefusal) -> None:
    recovery = _Recovery()
    assert _refused(signature=signature, recovery=recovery).refusal == refusal
    assert recovery.calls == []


@pytest.mark.parametrize("v", [27, 28])
def test_largest_allowed_scalars_reach_recovery_unhashed(v: int) -> None:
    recovery = _Recovery()
    signature = _signature(SECP256K1_N - 1, SECP256K1_N // 2, v)
    _verify(signature=signature, recovery=recovery)
    assert recovery.calls == [(erc191_digest(MESSAGE), signature)]


@pytest.mark.parametrize(
    "result",
    [bytes(20), b"\x01" * 19, None, ValueError("library text"), RuntimeError("library text")],
)
def test_unusable_recovery_is_refused(result: object) -> None:
    error = _refused(recovery=_Recovery(result))
    assert error.refusal == ProofRefusal.RECOVERY_FAILED
    assert error.__context__ is None and error.__cause__ is None
    assert "library text" not in "".join(traceback.format_exception(error))


def test_zero_address_is_refused_even_if_the_challenge_holds_it() -> None:
    error = _refused(challenge=replace(STORED, address=bytes(20)), recovery=_Recovery(bytes(20)))
    assert error.refusal == ProofRefusal.RECOVERY_FAILED


def test_real_library_failure_is_refused() -> None:
    # r = 5 is not the x coordinate of any curve point, so libsecp256k1 itself refuses it.
    error = _refused(signature=_signature(5, 1))
    assert error.refusal == ProofRefusal.RECOVERY_FAILED
    assert error.__context__ is None


@pytest.mark.parametrize("v", [0, 1, 26, 29, 30])
def test_adapter_converts_only_27_and_28(v: int) -> None:
    with pytest.raises(ValueError):
        RECOVERY.recover_address(erc191_digest(MESSAGE), SIGNATURE[:64] + bytes([v]))


@pytest.mark.parametrize("refusal", list(ProofRefusal))
def test_errors_carry_fixed_text(refusal: ProofRefusal) -> None:
    error = WalletProofError(refusal)
    assert str(error) == f"wallet proof refused: {refusal.value}"
    assert error.args == (str(error),)


def test_errors_never_show_message_or_signature() -> None:
    error = _refused(message=MESSAGE + "x")
    text = repr(error) + str(error)
    assert "example.test" not in text
    assert SIGNATURE.hex() not in text and "0123456789abcdef" not in text
    assert error.__context__ is None
