"""Value rules shared by the B-FIN-SCHEMA ports (PROPOSED).

Column types of ``TV2_B_FIN_SCHEMA_INTERFACE.md`` section 1. A value outside them is refused here and never truncated.
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_BIGINT = 2**63 - 1
MAX_UINT256 = 2**256 - 1


class ChainValueError(ValueError):
    """A value outside its column type; carries the field name only, never the value."""


class CommitOutcomeUnknown(Exception):
    """Commit could not be confirmed. Never resend and never mint a new identifier: call the port's ``read_*`` method.

    A readback takes the lock the in-doubt transaction would still hold, then reads, so "absent" means rolled back and
    not "not yet visible". Where the key is only a new row, ``enqueue`` or ``apply_finalized`` may be repeated with the
    same identity instead.
    """


def require(condition: object, field: str) -> None:
    if not condition:
        raise ChainValueError(field)


def require_int(value: object, field: str, *, minimum: int = 0, maximum: int = MAX_BIGINT) -> None:
    require(type(value) is int and minimum <= value <= maximum, field)


def require_bytes(value: object, size: int, field: str, *, nonzero: bool = False) -> None:
    require(type(value) is bytes and len(value) == size and (not nonzero or any(value)), field)


@dataclass(frozen=True)
class DeploymentKey:
    """``(chain_id, contract, deployment_id)``: one indexed stream and the target of an action."""

    chain_id: int
    contract: bytes
    deployment_id: bytes

    def __post_init__(self) -> None:
        require_int(self.chain_id, "chain_id")
        require_bytes(self.contract, 20, "contract", nonzero=True)
        require_bytes(self.deployment_id, 32, "deployment_id", nonzero=True)
