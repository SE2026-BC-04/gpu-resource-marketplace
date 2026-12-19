"""The canonical ``SETTLE`` action of ``JobEscrow.settle(bytes32 escrowId, uint8 decision, bytes32 actionId)``.

Pure builders: nothing here enqueues, signs, reads a clock or touches a database. The digest is the one of C-ABI
``SIGNING.md`` section 8, as ``JobEscrow.settle`` computes it: the action id is not part of it. Decision 1 pays the
stored payee and decision 2 refunds the stored payer (``JobEscrow.sol`` ``DECISION_PAY`` / ``DECISION_REFUND``).
The obligation of a ``SETTLE`` is its escrow intent (``obligation_id = intent_id``).
"""

from uuid import UUID

from gpu_marketplace.common.chain_values import DeploymentKey, require, require_bytes
from gpu_marketplace.settlement.policy import Decision
from gpu_marketplace.settlement.ports import EscrowRef

from . import ports as p
from .relay import transaction_hash, validate_action

_SETTLE_SELECTOR = transaction_hash(b"settle(bytes32,uint8,bytes32)")[:4]
_ACTION_DOMAIN = transaction_hash(b"FOXISM:ACTION:V1")


def _check(deployment: object, escrow_id: object, decision: object) -> None:
    require(type(deployment) is DeploymentKey, "deployment")
    require_bytes(escrow_id, 32, "escrow_id", nonzero=True)
    require(type(decision) is Decision, "decision")  # not a plain int, bool or float


def settle_action_digest(deployment: DeploymentKey, escrow_id: bytes, decision: Decision) -> bytes:
    """``keccak256(abi.encode(ACTION_DOMAIN, deploymentId, contract, settle.selector, escrowId, decision))``."""
    _check(deployment, escrow_id, decision)
    # abi.encode of static types, one 32-byte word each: the address and uint8 are padded left, the bytes4 right.
    return transaction_hash(
        _ACTION_DOMAIN
        + deployment.deployment_id
        + deployment.contract.rjust(32, b"\0")
        + _SETTLE_SELECTOR.ljust(32, b"\0")
        + escrow_id
        + int(decision).to_bytes(32, "big")
    )


def settle_action(
    deployment: DeploymentKey, escrow_id: bytes, decision: Decision, action_id: bytes, obligation_id: UUID
) -> p.NewAction:
    """The ``SETTLE`` of ``escrow_id`` on ``deployment`` with ``decision``, owed by the intent ``obligation_id``."""
    _check(deployment, escrow_id, decision)
    require_bytes(action_id, 32, "action_id", nonzero=True)
    require(type(obligation_id) is UUID, "obligation_id")
    action = p.NewAction(
        deployment=deployment,
        action_id=action_id,
        kind=p.ActionKind.SETTLE,
        selector=_SETTLE_SELECTOR,
        calldata=_SETTLE_SELECTOR + escrow_id + int(decision).to_bytes(32, "big") + action_id,
        decision=int(decision),
        expected_digest=settle_action_digest(deployment, escrow_id, decision),
        business_id=escrow_id,
        obligation_id=obligation_id,
    )
    validate_action(action)
    return action


class SettleBuilder:
    """The ``SettleActionFactory`` of ``settlement.ports``: the deployment is the one of the stored escrow."""

    def build(self, *, escrow: EscrowRef, decision: Decision, action_id: bytes, obligation_id: UUID) -> p.NewAction:
        require(type(escrow) is EscrowRef, "escrow")
        return settle_action(escrow.deployment, escrow.escrow_id, decision, action_id, obligation_id)
