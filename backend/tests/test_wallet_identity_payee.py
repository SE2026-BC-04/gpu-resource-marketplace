"""C-WALLET: wallet identity against the registry payee (crosswalk row 1.2, C05B_TEST_MAP line 69).

Contract in plain words. The quoted payee (20 raw bytes, never zero) must equal, byte for byte, the address of the
ACTIVE wallet binding of the Worker's own user on the quote's chain, and that binding must be the one the provider
registration points at (binding id and version). Text is compared only after the exact EIP-55 parse, so a lowercase or
mixed-case spelling is never a second spelling of the same identity. Every doubt (no binding, revoked binding, another
user, zero or different address, bad spelling) answers "not the payee" and the caller refuses: fail closed.

What exists: the exact-spelling parse and the zero refusal (``siwe_v1``), the non-zero payee (``Quote``) and the SQL
fence ``CURRENT_READ`` in ``repositories/provider_registrations.py``, which needs PostgreSQL
(``test_provider_registrations_postgres.py``). What does not exist: a pure function that compares a payee with a
``CurrentBinding``. The cases that need it are strict xfail; nothing is implemented here.
"""

from __future__ import annotations

import importlib
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.chain_accounts.siwe_v1 import parse_eip55, to_eip55
from gpu_marketplace.chain_relay.fund import Quote

CHECKSUM = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"  # EIP-55 reference vector
OTHER = "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359"  # EIP-55 reference vector
ZERO = "0x" + "00" * 20
PAYEE = parse_eip55(CHECKSUM)


def _mixed_spoof(text: str) -> str:
    """Flip the case of the first letter in the hex part: the same 20 bytes, a wrong checksum."""
    body = text[2:]
    index = next(i for i, c in enumerate(body) if c.isalpha())
    flipped = body[index].lower() if body[index].isupper() else body[index].upper()
    return "0x" + body[:index] + flipped + body[index + 1 :]


# ---- seams that exist (PASS) -------------------------------------------------------------------------------------


def test_checksum_spelling_round_trips_to_the_same_twenty_bytes():
    assert parse_eip55(CHECKSUM) == bytes.fromhex(CHECKSUM[2:]) == bytes.fromhex(CHECKSUM[2:].lower())
    assert to_eip55(PAYEE) == CHECKSUM


def test_lowercase_spelling_is_refused_by_the_exact_parse():
    with pytest.raises(ValueError):
        parse_eip55(CHECKSUM.lower())


def test_mixed_case_spoof_is_refused_by_the_exact_parse():
    spoof = _mixed_spoof(CHECKSUM)
    assert spoof != CHECKSUM and spoof.lower() == CHECKSUM.lower()
    with pytest.raises(ValueError):
        parse_eip55(spoof)


def test_zero_address_is_refused_by_the_parse_and_by_the_quote():
    with pytest.raises(ValueError):
        parse_eip55(ZERO)
    with pytest.raises(ValueError):
        Quote(b"\x01" * 32, b"\x02" * 20, bytes(20), 1, 1, b"\x03" * 32, 1, b"\x04" * 32)


def test_different_address_has_different_bytes():
    assert parse_eip55(OTHER) != PAYEE


# ---- the missing pure comparison (strict xfail) ------------------------------------------------------------------

_MISSING = pytest.mark.xfail(
    strict=True,
    raises=(ImportError, AttributeError),
    reason="GAP C-WALLET: no pure payee-vs-binding check exists; owner TV3 (C-WALLET with provider registration), "
    "proposed home backend/src/gpu_marketplace/chain_accounts/payee_identity.py::payee_matches_wallet(binding, payee)",
)


def _check():
    module = importlib.import_module("gpu_marketplace.chain_accounts.payee_identity")
    return module.payee_matches_wallet


def _binding(address: bytes = PAYEE) -> CurrentBinding:
    return CurrentBinding(binding_id=UUID(int=1), address=address, version=1)


@_MISSING
def test_checksum_and_lowercase_payee_are_the_same_identity():
    check = _check()
    assert check(_binding(), bytes.fromhex(CHECKSUM[2:].lower())) is True
    assert check(_binding(), PAYEE) is True


@_MISSING
def test_different_payee_is_refused():
    assert _check()(_binding(), parse_eip55(OTHER)) is False


@_MISSING
def test_zero_payee_is_refused_even_against_a_zero_binding():
    check = _check()
    assert check(_binding(), bytes(20)) is False
    assert check(_binding(bytes(20)), bytes(20)) is False


@_MISSING
def test_unlinked_wallet_is_refused():
    assert _check()(None, PAYEE) is False


@_MISSING
def test_revoked_wallet_is_refused():
    """The store port returns only the ACTIVE binding, so a revoked one reaches the check as ``None``."""
    assert _check()(None, PAYEE) is False


@_MISSING
def test_wallet_of_another_user_is_refused():
    check = _check()
    assert check(_binding(), PAYEE, worker_user_id=uuid4(), binding_user_id=uuid4()) is False


@_MISSING
def test_mixed_case_spoof_text_is_refused():
    assert _check()(_binding(), _mixed_spoof(CHECKSUM)) is False
