"""TV3-P2C-14: key lifecycle security checks that the pure verifier can answer alone.

No database, HTTP, Simulator or clock. The registry is a dict, so nothing here is
evidence for the DB part of P2C-KEY-*, for rotation/allocation races, for a cold
Simulator restart or for G1 admission: those are NOT_RUN. Cases already pinned in
test_signed_v1_verifier.py are not repeated.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

import pytest

from gpu_marketplace.result_verification import verifier_v1
from gpu_marketplace.result_verification.verifier_v1 import (
    RejectedV1Receipt,
    RejectionCodeV1,
    SignedV1VerificationFault,
    TrustedKeyError,
    VerifiedV1Receipt,
    verify_signed_result_v1,
)
from key_fixtures_v1 import (
    FIELD_PRIME,
    G1_MUST_REFUSE_KEYS,
    LIMITS,
    OFF_CURVE_KEY,
    SMALL_ORDER_OR_NONCANONICAL_KEYS,
    VERIFIER_REFUSED_KEYS,
    Y_NOT_BELOW_PRIME_KEY,
    binding_for,
    lookup_then_verify,
    new_signer,
    payload_for,
    signed_envelope,
)

WORKER_A = UUID("44444444-4444-4444-8444-444444444444")
WORKER_B = UUID("bbbbbbbb-4444-4444-8444-444444444444")
K1_ID = UUID("66666666-6666-4666-8666-666666666666")
K2_ID = UUID("cccccccc-6666-4666-8666-666666666666")
RETIRED_AT = datetime(2026, 11, 1, tzinfo=timezone.utc)
RETIREMENT = pytest.mark.parametrize("retired_at", [None, RETIRED_AT], ids=["active", "retired"])


@pytest.fixture
def k1():
    return new_signer(K1_ID, WORKER_A)


@pytest.fixture
def k2():
    return new_signer(K2_ID, WORKER_A)


def verify(raw, key):
    return verify_signed_result_v1(raw, binding=binding_for(raw), key=key, **LIMITS)


def assert_verified_by(result, key_id) -> None:
    assert type(result) is VerifiedV1Receipt
    assert result.key_id == key_id


def assert_rejected(result, code) -> None:
    assert type(result) is RejectedV1Receipt
    assert result.rejection_code is code


# --- planned rotation K1 -> K2 on one Worker ----------------------------------------


@pytest.mark.parametrize(
    "k1_retired_at,k2_registered",
    [(None, False), (None, True), (RETIRED_AT, True)],
    ids=["before-rotation", "two-active-keys-quiesce", "k1-retired"],
)
def test_a_k1_receipt_verifies_from_k1_in_every_rotation_step(k1, k2, k1_retired_at, k2_registered) -> None:
    registry = {K1_ID: k1.row(retired_at=k1_retired_at)}
    if k2_registered:
        registry[K2_ID] = k2.row()
    assert_verified_by(lookup_then_verify(signed_envelope(k1), registry), K1_ID)


def test_a_k2_receipt_verifies_from_k2_after_k1_is_retired(k1, k2) -> None:
    registry = {K1_ID: k1.row(retired_at=RETIRED_AT), K2_ID: k2.row()}
    assert_verified_by(lookup_then_verify(signed_envelope(k2), registry), K2_ID)


def test_a_k2_receipt_before_k2_is_registered_is_unknown_key(k1, k2) -> None:
    result = lookup_then_verify(signed_envelope(k2), {K1_ID: k1.row()})
    assert_rejected(result, RejectionCodeV1.UNKNOWN_KEY)


@RETIREMENT
def test_a_k1_receipt_given_the_k2_row_is_a_trusted_key_fault_not_a_verdict(k1, k2, retired_at) -> None:
    # A row whose key_id is not the signed one is the adapter's error: none of
    # UNKNOWN_KEY / KEY_WORKER_MISMATCH / INVALID_SIGNATURE may be recorded for it.
    with pytest.raises(TrustedKeyError) as caught:
        verify(signed_envelope(k1), k2.row(retired_at=retired_at))
    assert caught.value.reason == "KEY_ROW_NOT_THE_SIGNED_KEY_ID"


def test_the_wrong_key_id_check_comes_before_the_worker_check(k1) -> None:
    other = new_signer(K2_ID, WORKER_B)
    with pytest.raises(TrustedKeyError) as caught:
        verify(signed_envelope(k1), other.row())
    assert caught.value.reason == "KEY_ROW_NOT_THE_SIGNED_KEY_ID"


@RETIREMENT
def test_k2_material_stored_under_k1_id_is_invalid_signature(k1, k2, retired_at) -> None:
    row = k1.row(public_key_raw=k2.public_key_raw, retired_at=retired_at)
    assert_rejected(verify(signed_envelope(k1), row), RejectionCodeV1.INVALID_SIGNATURE)


def test_a_k2_private_key_cannot_sign_in_the_name_of_k1(k1, k2) -> None:
    raw = signed_envelope(k2, payload_for(k1))
    registry = {K1_ID: k1.row(retired_at=RETIRED_AT), K2_ID: k2.row()}
    assert_rejected(lookup_then_verify(raw, registry), RejectionCodeV1.INVALID_SIGNATURE)


# --- another Worker's key, and no key at all ----------------------------------------


@RETIREMENT
def test_another_workers_key_registered_under_the_claimed_key_id_is_key_worker_mismatch(k1, retired_at) -> None:
    impostor = new_signer(K1_ID, WORKER_B)
    # Worker B signs a receipt claiming Worker A, under a key_id the registry maps to B.
    raw = signed_envelope(impostor, payload_for(k1))
    result = lookup_then_verify(raw, {K1_ID: impostor.row(retired_at=retired_at)})
    assert_rejected(result, RejectionCodeV1.KEY_WORKER_MISMATCH)


def test_a_definitively_absent_key_is_a_returned_rejection_not_a_raised_fault(k1) -> None:
    result = lookup_then_verify(signed_envelope(k1), {})
    assert_rejected(result, RejectionCodeV1.UNKNOWN_KEY)
    assert not isinstance(result, BaseException)


# --- a key that is unusable after rotation ------------------------------------------


@RETIREMENT
@pytest.mark.parametrize("name", list(VERIFIER_REFUSED_KEYS))
def test_a_corrupted_k1_row_after_rotation_is_a_trusted_key_error(k1, k2, name, retired_at) -> None:
    registry = {
        K1_ID: k1.row(public_key_raw=VERIFIER_REFUSED_KEYS[name], retired_at=retired_at),
        K2_ID: k2.row(),
    }
    with pytest.raises(TrustedKeyError):
        lookup_then_verify(signed_envelope(k1), registry)
    # The fault is that row's only: the other key of the same Worker still verifies.
    assert_verified_by(lookup_then_verify(signed_envelope(k2), registry), K2_ID)


# --- lookup then verify does not depend on retired_at -------------------------------


def _observed(raw, key):
    try:
        result = verify(raw, key)
    except SignedV1VerificationFault as fault:
        return type(fault).__name__, fault.reason
    if type(result) is RejectedV1Receipt:
        return "rejected", result.rejection_code
    return "verified", result


def _cases():
    k1, k2 = new_signer(K1_ID, WORKER_A), new_signer(K2_ID, WORKER_A)
    raw = signed_envelope(k1)
    yield "verified", raw, k1, {}, "verified"
    yield "wrong-key-id", raw, k2, {}, "TrustedKeyError"
    yield "wrong-worker", raw, k1, {"worker_id": WORKER_B}, "rejected"
    yield "wrong-material", raw, k1, {"public_key_raw": k2.public_key_raw}, "rejected"
    yield "short-material", raw, k1, {"public_key_raw": bytes(31)}, "TrustedKeyError"
    yield "small-order", raw, k1, {"public_key_raw": SMALL_ORDER_OR_NONCANONICAL_KEYS["identity"]}, "TrustedKeyError"
    yield "off-curve", raw, k1, {"public_key_raw": OFF_CURVE_KEY}, "rejected"


CASES = list(_cases())


@pytest.mark.parametrize("label,raw,signer,over,kind", CASES, ids=[case[0] for case in CASES])
def test_retired_at_never_changes_the_answer(label, raw, signer, over, kind) -> None:
    active = _observed(raw, signer.row(**over))
    retired = _observed(raw, signer.row(retired_at=RETIRED_AT, **over))
    assert active[0] == kind
    assert retired == active


@RETIREMENT
def test_the_lookup_uses_the_signed_key_id_and_asks_once(k1, k2, retired_at) -> None:
    asked = []

    class Registry(dict):
        def get(self, key_id, default=None):
            asked.append(key_id)
            return super().get(key_id, default)

    registry = Registry({K1_ID: k1.row(retired_at=retired_at), K2_ID: k2.row()})
    assert_verified_by(lookup_then_verify(signed_envelope(k1), registry), K1_ID)
    assert asked == [K1_ID]


# --- the shared encoding table ------------------------------------------------------


def test_the_shared_table_matches_the_verifier_blocklist() -> None:
    assert len(SMALL_ORDER_OR_NONCANONICAL_KEYS) == 10
    assert set(SMALL_ORDER_OR_NONCANONICAL_KEYS.values()) == verifier_v1._UNSAFE_PUBLIC_KEY_ENCODINGS
    assert len(G1_MUST_REFUSE_KEYS) == 12
    assert len(set(G1_MUST_REFUSE_KEYS.values())) == 12
    assert all(len(value) == 32 for value in G1_MUST_REFUSE_KEYS.values())


def test_the_y_not_below_prime_example_is_what_it_says() -> None:
    assert int.from_bytes(Y_NOT_BELOW_PRIME_KEY, "little") & ((1 << 255) - 1) >= FIELD_PRIME
    assert Y_NOT_BELOW_PRIME_KEY not in SMALL_ORDER_OR_NONCANONICAL_KEYS.values()


def test_the_off_curve_example_has_no_x_coordinate() -> None:
    # Test-only Euler criterion: x^2 = (y^2 - 1) / (d*y^2 + 1) must be a non-residue.
    p = FIELD_PRIME
    d = -121665 * pow(121666, -1, p) % p
    y = int.from_bytes(OFF_CURVE_KEY, "little")
    assert y < p
    x_squared = (y * y - 1) * pow(d * y * y + 1, -1, p) % p
    assert pow(x_squared, (p - 1) // 2, p) == p - 1


def test_known_limitation_the_verifier_refuses_every_table_entry_except_off_curve(k1) -> None:
    raw = signed_envelope(k1)
    not_refused = []
    for name, public_key_raw in G1_MUST_REFUSE_KEYS.items():
        try:
            result = verify(raw, k1.row(public_key_raw=public_key_raw))
        except TrustedKeyError:
            continue
        assert_rejected(result, RejectionCodeV1.INVALID_SIGNATURE)
        not_refused.append(name)
    assert not_refused == ["off-curve"]
