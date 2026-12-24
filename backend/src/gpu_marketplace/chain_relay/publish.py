"""The canonical ``PUBLISH`` action of ``ResultAnchor.publish(bytes32 anchorId, bytes32 commitment, uint16 schemeVersion,
bytes32 actionId)``.

Pure builders: nothing here enqueues, signs, reads a clock, draws a value or touches a database. The digest is the one of
C-ABI ``SIGNING.md`` section 8, as ``ResultAnchor.publish`` computes it: the action id is not part of it and the chain id
is not hashed (the chain is bound through the random ``deploymentId``). Only the four call arguments reach the calldata:
the commitment is the one value derived from a result, and no receipt, payload, signature, salt or internal id is in it.
The obligation of a ``PUBLISH`` is the anchor obligation (``obligation_id`` is owned by the caller's store).
"""

from uuid import UUID

from gpu_marketplace.common.chain_values import DeploymentKey, require, require_bytes

from . import ports as p
from .relay import transaction_hash, validate_action

_PUBLISH_SELECTOR = transaction_hash(b"publish(bytes32,bytes32,uint16,bytes32)")[:4]
_ACTION_DOMAIN = transaction_hash(b"FOXISM:ACTION:V1")
# ResultAnchor.supportedSchemeVersion (commitment scheme V1, SIGNING.md section 3); any other value reverts on chain.
_SUPPORTED_SCHEME_VERSION = 1


def _check(deployment: object, anchor_id: object, commitment: object, scheme_version: object) -> None:
    require(type(deployment) is DeploymentKey, "deployment")
    require_bytes(anchor_id, 32, "anchor_id", nonzero=True)
    require_bytes(commitment, 32, "commitment", nonzero=True)
    require(type(scheme_version) is int and scheme_version == _SUPPORTED_SCHEME_VERSION, "scheme_version")  # not bool


def publish_action_digest(deployment: DeploymentKey, anchor_id: bytes, commitment: bytes, scheme_version: int) -> bytes:
    """``keccak256(abi.encode(ACTION_DOMAIN, deploymentId, contract, publish.selector, anchorId, commitment, schemeVersion))``."""
    _check(deployment, anchor_id, commitment, scheme_version)
    # abi.encode of static types, one 32-byte word each: the address and uint16 are padded left, the bytes4 right.
    return transaction_hash(
        _ACTION_DOMAIN
        + deployment.deployment_id
        + deployment.contract.rjust(32, b"\0")
        + _PUBLISH_SELECTOR.ljust(32, b"\0")
        + anchor_id
        + commitment
        + scheme_version.to_bytes(32, "big")
    )


def publish_action(
    deployment: DeploymentKey,
    anchor_id: bytes,
    commitment: bytes,
    scheme_version: int,
    action_id: bytes,
    obligation_id: UUID,
) -> p.NewAction:
    """The ``PUBLISH`` of ``commitment`` under ``anchor_id`` on ``deployment``, owed by ``obligation_id``."""
    _check(deployment, anchor_id, commitment, scheme_version)
    require_bytes(action_id, 32, "action_id", nonzero=True)
    require(type(obligation_id) is UUID, "obligation_id")
    action = p.NewAction(
        deployment=deployment,
        action_id=action_id,
        kind=p.ActionKind.PUBLISH,
        selector=_PUBLISH_SELECTOR,
        calldata=_PUBLISH_SELECTOR + anchor_id + commitment + scheme_version.to_bytes(32, "big") + action_id,
        decision=None,
        expected_digest=publish_action_digest(deployment, anchor_id, commitment, scheme_version),
        business_id=anchor_id,
        obligation_id=obligation_id,
    )
    validate_action(action)
    return action
