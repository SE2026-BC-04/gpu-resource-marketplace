"""Runtime role check for the FAUCET_MINTER signer (PROPOSED; DEC-P3-CFAUCET-FINISH-CALLER-01, section 2).

A pure decision over a read-only chain port, against expectations the caller derives from the pinned, validated
deployment manifest and chain identity. Every mismatch and every unreadable answer is a failure, so the caller blocks the
lane (fail closed). Nothing here repairs, grants, signs or holds signer material; the port has no write method.
The caller owns the cadence (at relay start, then once per bounded interval) and the alarm.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from gpu_marketplace.common.chain_values import require, require_bytes, require_int

MINTER_ROLE = "FAUCET_MINTER_ROLE"
ADMIN_ROLE = "DEFAULT_ADMIN_ROLE"

# The other lane-holding service roles of the pinned deployment (c-abi ROLES_DEPLOYMENT.md; the relay binding holds one
# holder and one lane for every SignerRole, FAUCET_MINTER being the faucet's own). QUOTE_SIGNER and PAUSER hold no lane.
REQUIRED_OTHER_ROLES = frozenset({"REGISTRAR", "BINDER", "SETTLEMENT", "ANCHOR_PUBLISHER"})


class RoleCheckFailure(StrEnum):
    NOT_DISTINCT = "NOT_DISTINCT"  # decided from the expectation alone, before any read
    UNREADABLE = "UNREADABLE"
    CHAIN_MISMATCH = "CHAIN_MISMATCH"
    MINTER_ROLE_MISSING = "MINTER_ROLE_MISSING"
    MINTER_NOT_EXCLUSIVE = "MINTER_NOT_EXCLUSIVE"
    SIGNER_IS_ADMIN = "SIGNER_IS_ADMIN"  # holds the admin role, is the current admin or the pending admin
    ADMIN_DRIFT = "ADMIN_DRIFT"  # the current or pending admin is not what the manifest pins
    INCOMPATIBLE_PRIVILEGE = "INCOMPATIBLE_PRIVILEGE"


class RoleChainReader(Protocol):
    """Read-only (``eth_call`` and ``eth_chainId``). Roles are named; the adapter maps a name to its identifier."""

    def chain_id(self) -> int: ...

    def has_role(self, contract: bytes, role: str, account: bytes) -> bool: ...

    def default_admin(self, contract: bytes) -> bytes: ...

    def pending_default_admin(self, contract: bytes) -> bytes | None: ...


@dataclass(frozen=True)
class RoleExpectation:
    """What the pinned manifest says. ``other_signers`` maps each other service role to ``(holder, lane)`` and must name
    exactly ``REQUIRED_OTHER_ROLES``: an empty or incomplete mapping is refused here, so the distinctness and exclusivity
    checks can never pass over a role that was left out;
    ``incompatible_roles`` lists ``(contract, role)`` pairs the faucet signer must never hold (never empty)."""

    chain_id: int
    token: bytes
    contracts: tuple[bytes, ...]
    faucet_signer: bytes
    faucet_lane: str
    other_signers: Mapping[str, tuple[bytes, str]]
    governance: bytes
    incompatible_roles: tuple[tuple[bytes, str], ...]

    def __post_init__(self) -> None:
        require_int(self.chain_id, "chain_id")
        require_bytes(self.token, 20, "token", nonzero=True)
        require(type(self.contracts) is tuple and bool(self.contracts), "contracts")
        for contract in self.contracts:
            require_bytes(contract, 20, "contracts", nonzero=True)
        require(self.token in self.contracts, "token")
        require_bytes(self.faucet_signer, 20, "faucet_signer", nonzero=True)
        require(type(self.faucet_lane) is str and bool(self.faucet_lane), "faucet_lane")
        require(isinstance(self.other_signers, Mapping), "other_signers")
        require(set(self.other_signers) == REQUIRED_OTHER_ROLES, "other_signers")
        for holder, lane in self.other_signers.values():
            require_bytes(holder, 20, "other_signers", nonzero=True)
            require(type(lane) is str and bool(lane), "other_signers")
        require_bytes(self.governance, 20, "governance", nonzero=True)
        require(type(self.incompatible_roles) is tuple and bool(self.incompatible_roles), "incompatible_roles")
        for contract, role in self.incompatible_roles:
            require(contract in self.contracts and type(role) is str and bool(role), "incompatible_roles")


def _distinct(expected: RoleExpectation) -> bool:
    holders = [holder for holder, _ in expected.other_signers.values()]
    lanes = [lane for _, lane in expected.other_signers.values()]
    everyone = [expected.faucet_signer, *holders]
    forbidden = {expected.governance, *expected.contracts}
    return (
        len(set(everyone)) == len(everyone)
        and len({expected.faucet_lane, *lanes}) == len(lanes) + 1
        and not forbidden.intersection(everyone)
    )


class _Unreadable(Exception):
    pass


def _boolean(value: object) -> bool:
    if type(value) is not bool:
        raise _Unreadable
    return value


def _address(value: object, *, allow_none: bool = False) -> bytes | None:
    if value is None and allow_none:
        return None
    if type(value) is not bytes or len(value) != 20:
        raise _Unreadable
    return value


def check_faucet_signer_roles(expected: RoleExpectation, chain: RoleChainReader) -> RoleCheckFailure | None:
    """``None`` when every check passes, else the first failure. Never raises for a chain problem."""
    if not _distinct(expected):
        return RoleCheckFailure.NOT_DISTINCT
    try:
        return _check(expected, chain)
    except Exception:  # noqa: BLE001 - no RPC detail leaves the check; unreadable is a failure
        return RoleCheckFailure.UNREADABLE


def _check(expected: RoleExpectation, chain: RoleChainReader) -> RoleCheckFailure | None:
    signer = expected.faucet_signer
    if chain.chain_id() != expected.chain_id:
        return RoleCheckFailure.CHAIN_MISMATCH
    if not _boolean(chain.has_role(expected.token, MINTER_ROLE, signer)):
        return RoleCheckFailure.MINTER_ROLE_MISSING
    for holder, _lane in expected.other_signers.values():
        if _boolean(chain.has_role(expected.token, MINTER_ROLE, holder)):
            return RoleCheckFailure.MINTER_NOT_EXCLUSIVE
    for contract in expected.contracts:
        admin = _address(chain.default_admin(contract))
        pending = _address(chain.pending_default_admin(contract), allow_none=True)
        if _boolean(chain.has_role(contract, ADMIN_ROLE, signer)) or signer in (admin, pending):
            return RoleCheckFailure.SIGNER_IS_ADMIN
        if admin != expected.governance or pending is not None:
            return RoleCheckFailure.ADMIN_DRIFT
    for contract, role in expected.incompatible_roles:
        if _boolean(chain.has_role(contract, role, signer)):
            return RoleCheckFailure.INCOMPATIBLE_PRIVILEGE
    return None
