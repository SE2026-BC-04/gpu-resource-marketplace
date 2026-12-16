# Agent A — A-IDX finalized domain-event decoder

## Scope and status

This slice adds a pure decoder for finalized GPURegistry provider events, ComputeToken FaucetClaimMinted events, and ResultAnchor events. It reuses the existing `DeploymentKey`, `FinalizedEvent`, C-ABI artifact loader, and canonical event key `(chain_id, tx_hash, log_index)`.

The decoder has no database or RPC capability. It accepts a caller-provided deployment stream, chain-id observation, checkpoint generation, and contiguous block-hash map. That map must contain finalized blocks only. A log above the finalized boundary, from another contract address, removed by the RPC provider, malformed, duplicated in a batch, or attached to a different block hash is rejected before any observation tuple is returned. The block-hash mismatch is typed as `FINALIZED_REORG`; the existing indexer owner must route that fault through the canonical generation-fenced quarantine path.

## Emitted observations

- GPURegistry: REGISTER / UPDATE / DEACTIVATE / REACTIVATE with provider_ref, chain version, optional wallet, action_id, action_digest, deployment, generation, and exact event identity.
- ComputeToken: claim id, recipient, amount, digest, deployment, generation, and event identity.
- ResultAnchor: anchor id, commitment, scheme version, action id/digest, deployment, generation, and event identity.

Pending heights have no decoder or projection DTO. A pending observation cannot be mistaken for finalized state. Replaying the same finalized log produces the same immutable observation and canonical key; duplicate keys inside one returned batch are refused. The decoder does not reconcile actions without an event, read `chain_actions`, clear Manager pending state, write projections, or authorize external calls.

## Runner integration and persistence handoff

The existing `BoundedEscrowIndexer` can now be configured for one explicit `DomainContract` using the hash-verified C-ABI selector inventory. For ComputeToken/Faucet and ResultAnchor, it passes only bounded finalized logs through the accepted domain decoder and stores the resulting immutable `FinalizedEvent` facts in the existing canonical ChainIndexStore batch. This is event persistence, not a new domain read model; no wallet/binding, faucet balance, anchor lookup API, or alternate store is invented.

For GPURegistry, construction fails closed unless a provider-recovery port exposes the existing #295 signatures:

- `observe(stream, *, block_number: int, block_hash: bytes, generation: int) -> None`
- `reconcile_pending(stream) -> int`

After it has verified the checkpoint hash and generation, the runner awaits these as separate persistence operations, in that order. It does so on successful cycles with no new events and after exact unknown-COMMIT readback; it never invokes reconciliation before the canonical event/checkpoint batch is read back. Reconciliation faults propagate and cannot be reported as a successful cycle or converted to chain quarantine. There is no direct `apply_finalized` call, `chain_actions` read, blind retry, or database owner held over RPC. A Manager integration must route each method through one fresh bounded INDEXER operation and operation-bound cleanup report.

This implements TV1's interim recovery direction at #295 comment 7763906295. The latest observed provider candidate is HEAD `803785bbed6d332848838afc4f9208ec1e65002f` (PR #295, still Draft/unmerged; exact-head Compose run `49765879076` was pending at review). The provider implementation blob is unchanged from the prior verified signature read and still does not establish authenticated Indexer execution. Its pending-event reconciliation repairs the split-commit liveness window by resolving exact persisted event/action identity under the stream fence. **BP-07 remains a separate TV2-owned atomic transaction dependency**: chain events, checkpoint/verified observation and Provider projection must ultimately commit together, with exact whole-operation unknown-COMMIT reconciliation and UNRESOLVED quarantine under the accepted contract in comment 7764810031. This consumer change does not claim BP-07 or native projection acceptance.

- **Faucet/ComputeToken:** decoded canonical events are persisted, but no landed TV2 canonical faucet projection/read contract is used here.
- **ResultAnchor:** decoded canonical events are persisted, but no landed TV2 projection/read contract is used here.

No schema, grant, Manager pending-clear, or persistence API is added.

## Verification boundary

The existing decoder tests exercise selector inventory, canonical identity, duplicate/replay, wrong deployment, malformed and partial batches, finalized/pending separation, reorg classification, generation fencing, and deployment block zero. New indexer regressions cover runner-to-store domain event decoding for GPURegistry/Faucet/ResultAnchor, the deployment block, exact provider action identity, no-event restart recovery, async observer ordering, invalid recovery results, exact unknown-COMMIT readback without resubmission, and failure propagation.

Local execution is currently blocked by Windows process creation (`CreateProcessWithLogonW failed: 1920`). The prior Compose run on the pre-integration decoder tree was raw SUCCESS, but exceeded the repository's 20-minute acceptance cap; it does not verify this change. Fresh exact-head CI is therefore still required. No new native PostgreSQL test is claimed. TV2 owns BP-07's atomic provider transaction tests; TV2/Agent C own authenticated provider execution and Manager resource-owner wiring. The existing #278 native Manager-owned lifecycle evidence remains separate and is not replaced by these unit regressions.

