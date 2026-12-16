# Agent A — A-IDX finalized domain-event decoder

## Scope and status

This slice adds a pure decoder for finalized GPURegistry provider events, ComputeToken FaucetClaimMinted events, and ResultAnchor events. It reuses the existing `DeploymentKey`, `FinalizedEvent`, C-ABI artifact loader, and canonical event key `(chain_id, tx_hash, log_index)`.

The decoder has no database or RPC capability. It accepts a caller-provided deployment stream, chain-id observation, checkpoint generation, and contiguous block-hash map. That map must contain finalized blocks only. A log above the finalized boundary, from another contract address, removed by the RPC provider, malformed, duplicated in a batch, or attached to a different block hash is rejected before any observation tuple is returned. The block-hash mismatch is typed as `FINALIZED_REORG`; the existing indexer owner must route that fault through the canonical generation-fenced quarantine path.

## Emitted observations

- GPURegistry: REGISTER / UPDATE / DEACTIVATE / REACTIVATE with provider_ref, chain version, optional wallet, action_id, action_digest, deployment, generation, and exact event identity.
- ComputeToken: claim id, recipient, amount, digest, deployment, generation, and event identity.
- ResultAnchor: anchor id, commitment, scheme version, action id/digest, deployment, generation, and event identity.

Pending heights have no decoder or projection DTO. A pending observation cannot be mistaken for finalized state. Replaying the same finalized log produces the same immutable observation and canonical key; duplicate keys inside one returned batch are refused. The decoder does not reconcile actions without an event, read `chain_actions`, clear Manager pending state, write projections, or authorize external calls.

## Required persistence handoff

Current main's `ChainIndexStore` still accepts escrow-only projection changes. Its existing batch contract atomically writes events, projections and checkpoint, checks generation, and requires exact readback on unknown COMMIT. This decoder must not be wired as a separate post-commit projection write: the eventual TV2-owned provider/faucet/anchor transaction contract must include its accepted projection changes in the same transaction as canonical event/checkpoint advancement, or expose an explicitly accepted equivalent atomic contract.

- **Provider registration:** #295 is still Draft/unmerged. TV2's reply at https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/295#issuecomment-7761464484 rejects the earlier `FinalizedProjection` row/binding fields and defines the intended event-keyed adapter input: stream/deployment, provider_ref, kind/topic, action_id, action_digest, version, tx_hash, log_index and block. The adapter resolves the pending row under its own stream fence; it reads wallet/binding from the row and verifies the exact pending action. A third-party finalized event with no matching pending row is a normal no-op. Indexer must not read `chain_actions` or clear Manager state. TV2 confirms event/projection/checkpoint atomicity still needs the BP-07 typed port amendment; exact unknown-COMMIT readback remains adapter-owned and must precede any retry. TV2 owns adapter, schema, ACL and transaction.
- **Faucet mint:** #293 is still Draft/unmerged and does not add a landed canonical ChainIndexStore projection port. Persisting mint observations waits for its accepted consumer contract.
- **ResultAnchor:** no landed projection persistence contract is present on this base. Persisting observations waits for the TV2-owned port/adapter contract.

These are persistence dependencies, not reasons to fabricate a store or expand database grants.

## Verification boundary

New unit tests use the hash-verified bundled C-ABI artifacts and exercise selector inventory, event decoding, canonical identity, duplicates/replay, wrong deployment, malformed and partial batches, finalized/pending separation, reorg classification, generation fencing, and deployment block zero. These tests do not establish native PostgreSQL atomicity or unknown-COMMIT behavior for domain projections. Those require the exact TV2 adapter contract and native PostgreSQL tests.

