"""Runtime role-check contract for the FAUCET_MINTER signer, against a fake read-only chain (a test double).

Nothing here reads a real chain. It shows the decision rules: every mismatch and every unreadable answer fails closed.
"""

from __future__ import annotations

import pytest

from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.faucet.role_check import (
    REQUIRED_OTHER_ROLES,
    RoleCheckFailure,
    RoleExpectation,
    check_faucet_signer_roles,
)

CHAIN = 31337
TOKEN, ESCROW, REGISTRY = b"\xa1" * 20, b"\xa2" * 20, b"\xa3" * 20
FAUCET, REGISTRAR, BINDER, SETTLER, GOVERNANCE, PUBLISHER = (bytes([n]) * 20 for n in (0xB1, 0xB2, 0xB3, 0xB4, 0xB5, 0xB6))
MINTER_ROLE = "FAUCET_MINTER_ROLE"
ADMIN_ROLE = "DEFAULT_ADMIN_ROLE"


def others(**replace: tuple[bytes, str]) -> dict[str, tuple[bytes, str]]:
    """The complete canonical set of other lane roles; ``replace`` changes one entry."""
    values = {
        "REGISTRAR": (REGISTRAR, "lane-reg"),
        "BINDER": (BINDER, "lane-bind"),
        "SETTLEMENT": (SETTLER, "lane-set"),
        "ANCHOR_PUBLISHER": (PUBLISHER, "lane-anchor"),
    }
    values.update(replace)
    return values


def expectation(**override: object) -> RoleExpectation:
    values: dict[str, object] = {
        "chain_id": CHAIN,
        "token": TOKEN,
        "contracts": (TOKEN, ESCROW, REGISTRY),
        "faucet_signer": FAUCET,
        "faucet_lane": "lane-faucet",
        "other_signers": others(),
        "governance": GOVERNANCE,
        "incompatible_roles": ((ESCROW, "SETTLEMENT_ROLE"), (REGISTRY, "REGISTRAR_ROLE"), (TOKEN, "BINDER_ROLE")),
    }
    values.update(override)
    return RoleExpectation(**values)  # type: ignore[arg-type]


class FakeChain:
    """Read-only. ``roles`` is a set of (contract, role, account); admins map contract to its current admin."""

    def __init__(self) -> None:
        self.chain_id_value = CHAIN
        self.roles = {(TOKEN, MINTER_ROLE, FAUCET)} | {(c, ADMIN_ROLE, GOVERNANCE) for c in (TOKEN, ESCROW, REGISTRY)}
        self.admin = {c: GOVERNANCE for c in (TOKEN, ESCROW, REGISTRY)}
        self.pending: dict[bytes, bytes | None] = {}
        self.fail_on: str | None = None
        self.calls: list[str] = []
        self.minter_reads: set[bytes] = set()

    def chain_id(self) -> int:
        self.calls.append("chain_id")
        if self.fail_on == "chain_id":
            raise TimeoutError("rpc detail")
        return self.chain_id_value

    def has_role(self, contract: bytes, role: str, account: bytes) -> bool:
        self.calls.append("has_role")
        if role == MINTER_ROLE:
            self.minter_reads.add(account)
        if self.fail_on == "has_role":
            raise TimeoutError("rpc detail")
        return (contract, role, account) in self.roles

    def default_admin(self, contract: bytes) -> bytes:
        self.calls.append("default_admin")
        if self.fail_on == "default_admin":
            raise TimeoutError("rpc detail")
        return self.admin[contract]

    def pending_default_admin(self, contract: bytes) -> bytes | None:
        self.calls.append("pending_default_admin")
        if self.fail_on == "pending":
            raise TimeoutError("rpc detail")
        return self.pending.get(contract)


def test_a_clean_deployment_passes_and_only_reads() -> None:
    chain = FakeChain()
    assert check_faucet_signer_roles(expectation(), chain) is None
    assert set(chain.calls) <= {"chain_id", "has_role", "default_admin", "pending_default_admin"}


def test_wrong_chain_fails() -> None:
    chain = FakeChain()
    chain.chain_id_value = 1
    assert check_faucet_signer_roles(expectation(), chain) is RoleCheckFailure.CHAIN_MISMATCH


def test_signer_without_the_minter_role_fails() -> None:
    chain = FakeChain()
    chain.roles.discard((TOKEN, MINTER_ROLE, FAUCET))
    assert check_faucet_signer_roles(expectation(), chain) is RoleCheckFailure.MINTER_ROLE_MISSING


@pytest.mark.parametrize("contract", [TOKEN, ESCROW, REGISTRY])
def test_signer_holding_admin_anywhere_fails(contract: bytes) -> None:
    chain = FakeChain()
    chain.roles.add((contract, ADMIN_ROLE, FAUCET))
    assert check_faucet_signer_roles(expectation(), chain) is RoleCheckFailure.SIGNER_IS_ADMIN


def test_signer_as_current_admin_fails() -> None:
    chain = FakeChain()
    chain.admin[ESCROW] = FAUCET
    assert check_faucet_signer_roles(expectation(), chain) is RoleCheckFailure.SIGNER_IS_ADMIN


def test_signer_as_pending_admin_fails() -> None:
    chain = FakeChain()
    chain.pending[REGISTRY] = FAUCET
    assert check_faucet_signer_roles(expectation(), chain) is RoleCheckFailure.SIGNER_IS_ADMIN


def test_admin_drift_from_governance_fails() -> None:
    chain = FakeChain()
    chain.admin[TOKEN] = b"\xee" * 20
    assert check_faucet_signer_roles(expectation(), chain) is RoleCheckFailure.ADMIN_DRIFT


def test_pending_admin_transfer_to_someone_else_fails() -> None:
    chain = FakeChain()
    chain.pending[TOKEN] = b"\xee" * 20
    assert check_faucet_signer_roles(expectation(), chain) is RoleCheckFailure.ADMIN_DRIFT


def test_incompatible_privilege_fails() -> None:
    chain = FakeChain()
    chain.roles.add((ESCROW, "SETTLEMENT_ROLE", FAUCET))
    assert check_faucet_signer_roles(expectation(), chain) is RoleCheckFailure.INCOMPATIBLE_PRIVILEGE


def test_another_service_holding_the_minter_role_fails() -> None:
    chain = FakeChain()
    chain.roles.add((TOKEN, MINTER_ROLE, BINDER))
    assert check_faucet_signer_roles(expectation(), chain) is RoleCheckFailure.MINTER_NOT_EXCLUSIVE


@pytest.mark.parametrize(
    "override",
    [
        {"faucet_signer": REGISTRAR},  # shares a holder with another service
        {"faucet_lane": "lane-reg"},  # shares a lane
        {"faucet_signer": GOVERNANCE},
        {"faucet_signer": TOKEN},  # a contract cannot be the signer
        {"other_signers": others(REGISTRAR=(BINDER, "lane-reg"))},  # two services, one holder
        {"other_signers": others(REGISTRAR=(REGISTRAR, "lane-bind"))},  # two services, one lane
        {"other_signers": others(ANCHOR_PUBLISHER=(PUBLISHER, "lane-set"))},  # the fourth role shares a lane too
        {"other_signers": others(ANCHOR_PUBLISHER=(SETTLER, "lane-anchor"))},  # and a holder
    ],
)
def test_holder_or_lane_collisions_fail_before_any_read(override: dict[str, object]) -> None:
    chain = FakeChain()
    assert check_faucet_signer_roles(expectation(**override), chain) is RoleCheckFailure.NOT_DISTINCT
    assert chain.calls == []


@pytest.mark.parametrize("read", ["chain_id", "has_role", "default_admin", "pending"])
def test_an_unreadable_chain_fails_closed_without_detail(read: str) -> None:
    chain = FakeChain()
    chain.fail_on = read
    failure = check_faucet_signer_roles(expectation(), chain)
    assert failure is RoleCheckFailure.UNREADABLE
    assert "rpc" not in repr(failure)


def test_a_non_boolean_answer_is_unreadable() -> None:
    chain = FakeChain()
    chain.has_role = lambda contract, role, account: "yes"  # type: ignore[method-assign]
    assert check_faucet_signer_roles(expectation(), chain) is RoleCheckFailure.UNREADABLE


def test_a_reader_without_the_methods_fails_closed() -> None:
    assert check_faucet_signer_roles(expectation(), object()) is RoleCheckFailure.UNREADABLE  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "override",
    [
        {"chain_id": -1},
        {"token": b"\x00" * 20},
        {"token": b"\x01" * 19},
        {"contracts": ()},
        {"contracts": (ESCROW,)},  # the token must be one of them
        {"faucet_signer": b"\x00" * 20},
        {"faucet_lane": ""},
        {"incompatible_roles": ()},
    ],
)
def test_a_malformed_expectation_is_refused_at_construction(override: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        expectation(**override)


def test_the_required_role_set_is_the_relay_lane_roles_other_than_the_faucet() -> None:
    assert REQUIRED_OTHER_ROLES == {role.value for role in p.SignerRole} - {p.SignerRole.FAUCET_MINTER.value}


def test_the_complete_valid_role_set_is_accepted_and_every_role_is_read() -> None:
    chain = FakeChain()
    assert check_faucet_signer_roles(expectation(other_signers=others()), chain) is None
    assert chain.minter_reads == {FAUCET, REGISTRAR, BINDER, SETTLER, PUBLISHER}


@pytest.mark.parametrize(
    "other_signers",
    [
        {},  # empty
        {"REGISTRAR": (REGISTRAR, "lane-reg")},  # one of four
        {role: value for role, value in others().items() if role != "ANCHOR_PUBLISHER"},  # the publisher left out
        {role: value for role, value in others().items() if role != "SETTLEMENT"},  # the settlement role left out
    ],
)
def test_an_empty_or_incomplete_role_set_is_refused_at_construction(other_signers: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        expectation(other_signers=other_signers)


def test_an_unknown_or_extra_role_is_refused_at_construction() -> None:
    with pytest.raises(ValueError):
        expectation(other_signers={**others(), "QUOTE_SIGNER": (b"\xb7" * 20, "lane-quote")})
    with pytest.raises(ValueError):
        expectation(other_signers={**{k: v for k, v in others().items() if k != "BINDER"}, "BINDR": (BINDER, "lane-bind")})


def test_a_role_that_holds_the_minter_role_is_found_for_each_of_the_four_roles() -> None:
    for holder in (REGISTRAR, BINDER, SETTLER, PUBLISHER):
        chain = FakeChain()
        chain.roles.add((TOKEN, MINTER_ROLE, holder))
        assert check_faucet_signer_roles(expectation(), chain) is RoleCheckFailure.MINTER_NOT_EXCLUSIVE
