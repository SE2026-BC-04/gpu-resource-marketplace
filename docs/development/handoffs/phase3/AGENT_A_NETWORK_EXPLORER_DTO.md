# Agent A handoff: canonical network explorer read API

Branch: `feat/phase3-a-ui-network-explorer`. This is a public, read-only API contract for the
network/explorer surface. It performs no browser-side RPC and returns only a supplied public
manifest projection plus data already present in canonical read projections.

## Route and DTO

`GET /api/v1/network/explorer`

The response is `NetworkExplorerSnapshot` (schema version 1):

- `manifest`: `PublicNetworkManifest` or null.
- `streams`: ComputeToken, GPURegistry, JobEscrow, ResultAnchor in canonical order.
- Each stream has status pending, finalized, stale, quarantined, or unavailable; optional safe
  reason, finalized checkpoint, bounded JobEscrow rows, and keyset continuation cursor.

`PublicNetworkManifest.from_validated_cabi(document)` projects public identity from the current
C-ABI manifest shape after the caller's C-ABI schema and semantic validation. It preserves the
top-level deployment ID, manifest revision/class/environment/chain ID, contract addresses and
versions, and each contract's original `provenance.constructorArgs.deploymentId_`. For a reused
ComputeToken, its stream identity remains the ID from its pinned `priorManifest`; it is never
replaced with the newer top-level deployment ID. This DTO mapper is not a replacement manifest
validator and is not wired to production API configuration.

The JobEscrow reader keys its canonical checkpoint and rows by chain ID, contract address, and
JobEscrow's derived stream deployment ID. It uses the existing API database session, a READ ONLY
transaction, fixed 5s lock and 10s statement bounds, keyset ordering by escrow ID, and a maximum
of 50 rows (51-row lookahead). It emits only public chain facts: escrow IDs, payer/payee addresses,
integer base-unit amount as a decimal string, state, and event references. It emits no pending
Manager intent or internal database ID. A quarantined stream exposes its public checkpoint/status
and no projection rows.

A healthy persisted checkpoint is reported stale unless an accepted freshness evidence source is
injected; no production freshness duration is chosen here. A positive exact-checkpoint verification
can report finalized. Missing, malformed, or unavailable source data is never fabricated.

## Deliberate dependency boundaries

On base main, only the JobEscrow projection is persisted by ChainIndexStore. GPURegistry provider
rows, ComputeToken mint observations and ResultAnchor observations remain unavailable until their
TV2-owned projection stores, atomic commit/readback contracts, and API read grants are merged. This
consumer has no `chain_actions` access and cannot read or clear Manager pending intents.

There is no deployed manifest source wired into API settings on this base. Until an approved
manifest source and exact freshness evidence are provided, the endpoint correctly reports
unavailable or stale. Native PostgreSQL read permissions and deployment configuration are not
claimed by these unit/contract tests.

## UI/Admin handoff

Agent E can consume the DTO without chain RPC:

- Render manifest/network identity from the projected manifest.
- Render each stream status and safe reason.
- Show only escrows when present.
- Request the next page with `after_escrow_id=next_after_escrow_id`.
- Never infer missing projections as zero balances or empty successful results.

Agent C can use the same DTO for Admin network/explorer status. Do not represent this handoff as an
operational readiness signal.
