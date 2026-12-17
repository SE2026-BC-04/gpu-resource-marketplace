"""The canonical ``BIND`` action of ``JobEscrow.bind(bytes32 escrowId, bytes32 actionId)``.

Pure builders: nothing here enqueues, signs or reads a clock. The digest is the one of C-ABI ``SIGNING.md`` section 8,
as ``JobEscrow.bind`` computes it. The chain id is not hashed; the chain is bound through the random ``deploymentId``.
The obligation of a ``BIND`` is its escrow intent (``obligation_id = intent_id``).
"""

from uuid import UUID

from gpu_marketplace.common.chain_values import DeploymentKey, require, require_bytes

from . import ports as p
from .relay import transaction_hash, validate_action

_BIND_SELECTOR = transaction_hash(b"bind(bytes32,bytes32)")[:4]
_ACTION_DOMAIN = transaction_hash(b"FOXISM:ACTION:V1")


def bind_action_digest(deployment: DeploymentKey, escrow_id: bytes) -> bytes:
    """``keccak256(abi.encode(ACTION_DOMAIN, deploymentId, contract, bind.selector, escrowId))``."""
    require_bytes(escrow_id, 32, "escrow_id", nonzero=True)
    # abi.encode of static types, one 32-byte word each: the address is padded left, the bytes4 right.
    return transaction_hash(
        _ACTION_DOMAIN
        + deployment.deployment_id
        + deployment.contract.rjust(32, b"\0")
        + _BIND_SELECTOR.ljust(32, b"\0")
        + escrow_id
    )


def bind_action(deployment: DeploymentKey, escrow_id: bytes, action_id: bytes, intent_id: UUID) -> p.NewAction:
    """The ``BIND`` of ``escrow_id`` on ``deployment``, owed by the intent ``intent_id``."""
    require_bytes(action_id, 32, "action_id", nonzero=True)
    require(isinstance(intent_id, UUID), "intent_id")
    action = p.NewAction(
        deployment=deployment,
        action_id=action_id,
        kind=p.ActionKind.BIND,
        selector=_BIND_SELECTOR,
        calldata=_BIND_SELECTOR + escrow_id + action_id,
        decision=None,
        expected_digest=bind_action_digest(deployment, escrow_id),
        business_id=escrow_id,
        obligation_id=intent_id,
    )
    validate_action(action)
    return action
