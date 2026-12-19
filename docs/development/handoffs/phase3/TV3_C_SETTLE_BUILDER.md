# TV3 C-SETTLE builder: pure `SETTLE` action

Status: dependency branch `feat/tv3-settle-builder`, local only. Base: `origin/main` `6f16290d`. It adds the concrete
`SettleActionFactory` of `settlement/ports.py` (`SettleActionFactory`, Q6 of the B-SETTLE preparation). No schema,
grant, migration, signer, production parameter or activation. The frozen C-ABI and the golden vectors are unchanged.

## Contract

Module `backend/src/gpu_marketplace/chain_relay/settle.py`, modelled on `bind.py`.

| Name | Signature | Result |
| --- | --- | --- |
| `settle_action_digest` | `(deployment: DeploymentKey, escrow_id: bytes, decision: Decision) -> bytes` | 32-byte digest |
| `settle_action` | `(deployment, escrow_id, decision, action_id: bytes, obligation_id: UUID) -> NewAction` | kind `SETTLE`, `decision` is a plain `int` 1 or 2, `business_id = escrow_id`, passes `validate_action` |
| `SettleBuilder.build` | `(*, escrow: EscrowRef, decision, action_id, obligation_id) -> NewAction` | the deployment is `escrow.deployment` |

Facts and where they come from:

- Function `settle(bytes32 escrowId, uint8 decision, bytes32 actionId)`: `contracts/src/JobEscrow.sol:194`; the same
  signature is in `chain_relay/relay.py:39`. Selector `0x30488661`: vector AD-007 in
  `docs/architecture/phases/phase3-mvp/c-abi/vectors/action_digest.json`.
- Decision 1 PAY pays the stored payee, 2 REFUND refunds the stored payer: `JobEscrow.sol:59-60`, `:202`, `:207-208`.
  Any other value reverts `InvalidDecision` (`JobEscrow.sol:102`); the builder refuses it earlier.
- Digest `keccak256(abi.encode(ACTION_DOMAIN, deploymentId, address(this), settle.selector, escrowId, decision))`:
  `JobEscrow.sol:204-205`; `ACTION_DOMAIN = keccak256("FOXISM:ACTION:V1")`: `contracts/src/ActionDigest.sol:6`. The
  action id is not in the digest. The chain id is not hashed; it is bound through `deploymentId`.
- Calldata is `selector | escrowId | decision as a 32-byte word | actionId`, 100 bytes. The relay check is
  `relay.py:46-69`.
- `Decision` is `settlement/policy.py:36-40` (PAY = 1, REFUND = 2); the policy returns only these two (`:199`,
  `:205-206`).

Errors: every refusal raises `ChainValueError` (`common/chain_values.py`), naming the field and never a value. Refused:
a non-`DeploymentKey` deployment, `escrow_id` or `action_id` that is not `bytes` of length 32 or is all zero (str,
bytearray, None included), a `decision` that is not exactly a `Decision` member (plain int, bool, float, str, 0 and 3
included), an `obligation_id` that is not a `UUID`, an `escrow` that is not an `EscrowRef`.

Determinism: no IO, no clock, no randomness. The same inputs give an equal `NewAction`; a different `action_id` gives
different calldata and a different `call_fingerprint()` with the same digest.

## Vectors and tests

`backend/tests/test_settle_action.py` reads the Foundry copy of `action_digest.json`: AD-007 (PAY) and AD-N033,
AD-N034 (REFUND), AD-N035, AD-N036. AD-N037 changes the selector, which the builder takes from no caller. The Foundry
test `contracts/test/JobEscrowVectors.t.sol:162` and `:169` runs AD-007 and the negative cases through the real
`JobEscrow.settle`.

## Consumers

- TV2 B-SETTLE adapter (`repositories/settlement.py`): passes `SettleBuilder()` as its `SettleActionFactory`.
- TV5 E-JOB / E-INTENT: reach it only through the store; they do not build actions.
- TV1 A-RUN: the relay enqueues, signs and sends the action; `ALREADY_RECORDED` still needs an equal `call_fingerprint`.

## Does not do

No signing, no submission, no database, no decision logic (`policy.decide_settlement` decides), no action id
generation, no retry. It does not check the escrow state on chain.

## NOT_RUN

- `forge test` for `JobEscrowVectors.t.sol`: not run in this worktree (`contracts/node_modules` is absent). The
  vectors are unchanged, so the Solidity side is the existing coverage.
- PostgreSQL tests (skipped without a disposable cluster).
- Wiring into the TV2 adapter and any end-to-end SETTLE.
