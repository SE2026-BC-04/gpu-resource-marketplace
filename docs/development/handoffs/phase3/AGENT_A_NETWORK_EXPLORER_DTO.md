# Agent A handoff: canonical network explorer read API

Branch: feat/phase3-a-ui-network-explorer. This is a public, read-only API contract for the
network/explorer surface. It performs no browser-side RPC and returns only a supplied public
deployment manifest plus finalized data already present in the canonical read projection.

## Route and DTO

GET /api/v1/network/explorer

The response is NetworkExplorerSnapshot (schema_version 1):
- manifest: PublicNetworkManifest or null
- streams: exactly ComputeToken, GPURegistry, JobEscrow, ResultAnchor in canonical order
- each stream has status pending, finalized, stale, quarantined or unavailable; optional safe reason,
  finalized checkpoint, bounded JobEscrow rows, and keyset continuation cursor.

The public manifest is injected from a real validated deployment manifest. It has no defaults and
must bind chain_id, network and all four contract addresses/deployment IDs. Missing manifest returns
unavailable and does not query the database.

The JobEscrow reader uses the existing API database session, a READ ONLY transaction, fixed 5s lock
and 10s statement bounds, keyset ordering by escrow_id, and a maximum of 50 rows (51-row lookahead).
It emits only public chain facts: escrow IDs, payer/payee addresses, integer base-unit amount as a
decimal string, state and event references. It emits no pending Manager intent or internal database ID.
A quarantined stream exposes only its public checkpoint/status and no projection rows.

A healthy persisted checkpoint is reported stale unless an accepted freshness evidence source is
injected; no production freshness duration is chosen here. The optional freshness predicate is a
test/integration seam and is not configured in production by this change. A positive exact-checkpoint
verification can report finalized. Missing, malformed, or unavailable source data is never fabricated.

## Deliberate dependency boundaries

On base main, only the JobEscrow projection is persisted by ChainIndexStore. GPURegistry provider
rows, ComputeToken mint observations and ResultAnchor observations remain unavailable until their
TV2-owned projection stores, atomic commit/readback contracts and API read grants are merged. This
consumer has no chain_actions access and cannot read or clear Manager pending intents.

There is no deployed manifest source wired into API settings on this base. Until TV1/TV2 provide an
approved manifest source and exact freshness evidence, the endpoint correctly reports unavailable
or stale. Native PostgreSQL read permissions and deployment configuration are not claimed by these
unit/contract tests.

## UI/Admin handoff

Agent E can consume the DTO without chain RPC:
- render manifest/network from manifest;
- render each stream status and safe reason;
- show only escrows when present;
- request the next page with after_escrow_id=next_after_escrow_id;
- never infer missing projections as zero balances or empty successful results.
Agent C can use the same DTO for Admin network/explorer status. Do not represent this handoff as an operational readiness signal.
