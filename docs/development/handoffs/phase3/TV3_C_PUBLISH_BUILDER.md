# TV3 C-PUBLISH builder: pure `PUBLISH` action (C-ANCHOR, legacy C03C/C03D)

Status: local branch `wip/tv3-w14-publish`, base `898dcf69`. It adds the pure builder of the `PUBLISH` action of
`ResultAnchor`. No schema, grant, migration, signer, production parameter or activation. The frozen C-ABI and the
golden vectors are unchanged.

## Contract

Module `backend/src/gpu_marketplace/chain_relay/publish.py`, modelled on `settle.py` and `bind.py`.

| Name | Signature | Result |
| --- | --- | --- |
| `publish_action_digest` | `(deployment: DeploymentKey, anchor_id: bytes, commitment: bytes, scheme_version: int) -> bytes` | 32-byte digest |
| `publish_action` | `(deployment, anchor_id, commitment, scheme_version, action_id: bytes, obligation_id: UUID) -> NewAction` | kind `PUBLISH`, `decision=None`, `business_id = anchor_id`, passes `validate_action` |

Facts and where they come from:

- Function `publish(bytes32 anchorId, bytes32 commitment, uint16 schemeVersion, bytes32 actionId)`, role
  `ANCHOR_PUBLISHER_ROLE`: `contracts/src/ResultAnchor.sol`; the same signature is in `chain_relay/relay.py:40`
  (`SignerRole.ANCHOR_PUBLISHER`, `ports.py`). Selector `0x29f774be`: vector AD-008.
- Digest `keccak256(abi.encode(ACTION_DOMAIN, deploymentId, address(this), publish.selector, anchorId, commitment,
  schemeVersion))` (`ResultAnchor.sol`, SIGNING.md section 8). The action id is not in the digest; the chain id is not
  hashed, it is bound through `deploymentId`.
- Calldata is `selector | anchorId | commitment | schemeVersion as a 32-byte word | actionId`, 132 bytes. Nothing else.
- The contract reverts on a zero action id, a used action id, a zero anchor id or commitment, a scheme other than 1,
  and an anchor that already holds a record. The builder refuses the zero and bad-scheme input cases
  earlier; a used action id and an existing record depend on chain state and stay with the caller.

Vector: AD-008 (digest `0xe9ae9aae...cdf6e`) in `docs/architecture/phases/phase3-mvp/c-abi/vectors/action_digest.json`
(the Foundry copy under `contracts/test/fixtures/c-abi/` is read by the test and compared with it). Negative cases
AD-N038 (anchorId), AD-N039 (commitment), AD-N041 (deploymentId), AD-N042 (target) give other digests. AD-N040 (scheme 2)
is refused by the builder, as the contract refuses it. AD-N043 changes the selector, which the builder takes from no
caller. The Solidity side is the existing `ResultAnchorVectorsTest` (`contracts/test/ResultAnchor.t.sol`), which runs
AD-008 and the mutations through the real `ResultAnchor.publish`. No new Foundry test was needed.

Errors: every refusal raises `ChainValueError`, naming the field and never a value. Refused: a non-`DeploymentKey`
deployment; `anchor_id`, `commitment` or `action_id` that is not `bytes` of length 32 or is all zero (str, bytearray,
None, int included); a `scheme_version` that is not exactly the int 1 (bool, float, str, 0, 2 included); an
`obligation_id` that is not a `UUID`.

Determinism: no IO, no clock, no randomness. The same inputs give an equal `NewAction` and `call_fingerprint()`; a
different `action_id` gives different calldata and fingerprint with the same digest.

## For the consumers

- TV2 anchor obligation store: keep `anchor_id`, the 32-byte `commitment` (from
  `anchoring/commitment_v1.result_commitment_v1`), the scheme version 1, the `action_id` it assigned and the
  `obligation_id`; call `publish_action` with the pinned `DeploymentKey` of `ResultAnchor`. A retry must pass the same
  values: `ALREADY_RECORDED` needs an equal `call_fingerprint()`. The salt, payload and signature stay in the store and
  never reach this module.
- TV1 A-RUN publisher: enqueue the returned `NewAction`, sign it in the `ANCHOR_PUBLISHER` lane, send and read back.

## Does not do

No obligation persistence, no signer lane or custody, no orchestration, no submission, no database, no commitment
computation (that is `commitment_v1`), no action id generation, no check that the anchor or action id is unused on
chain, no retry.

## Tests

`backend/tests/test_publish_action.py` (58 cases): golden digest AD-008 and negatives, selector, relay `validate_action`,
calldata layout and length, no hidden values, determinism, every malformed input type refused, no value in an error.
Run with `test_settle_action.py`, `test_bind_action.py` and `tests/anchoring` (208 passed); `forge test --match-contract
ResultAnchor` (29 passed). Not run: PostgreSQL tests, any end-to-end PUBLISH.
