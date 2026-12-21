# Per-contract stream identity: interface and open decision for TV1

Status: `PROPOSED`. Not approved, not posted. Provider: TV3. Consumers: TV4 (quote mapper), TV2 (G3-2 pins and fences), TV5 (composition).

## 1. What the current manifest contract permits

| Contract | Permitted `deploymentId_` | Enforced by |
|---|---|---|
| GPURegistry, JobEscrow, ResultAnchor | the manifest `deploymentId` | `common/a_rpc_manifest.py` `_check_constructor_identity` |
| ComputeToken, not reused | the manifest `deploymentId` | same |
| ComputeToken, reused | the pinned prior manifest's ID, equal to `previousDeploymentId` | same, plus `_check_reused_token` |

So no validated manifest can give GPURegistry and JobEscrow different identities. The equality guard in `QuoteDeploymentPins` (`escrow_intents/quote_terms_policy.py`) agrees with this contract today.

## 2. Implemented interface (inside the current contract)

```python
# gpu_marketplace.common.manifest_streams
manifest_streams(validation: ManifestValidationResult | None, *, manifest_sha256: str) -> ManifestStreams | None
# ManifestStreams(compute_token, gpu_registry, job_escrow, result_anchor): DeploymentKey
```

`None` means unproven: wrong type, `NEVER_READY`, digest differs from the trusted pin, a missing or malformed identity, a relationship outside section 1, a broken escrow token/registry binding, or a shared contract address.

It does not prove chain state, finality, freshness, quarantine state or authorization. `manifest_sha256` must come from the trusted composition root (`ValidatedDeploymentContext.manifest_sha256`), never from the manifest bytes being checked. It is not yet wired into the running app.

Dependency sets use these keys (DEC-P3-FINALIZED-REORG-G3-DIRECTION-01): funded admission {job_escrow, compute_token, gpu_registry}; BIND, SETTLE and funded readback {job_escrow, compute_token}; MINT_CLAIM {compute_token}; PUBLISH {result_anchor}; provider actions {gpu_registry}. A `result_anchor` fault does not enter the funded sets.

## 3. Decision needed from TV1

Comment 7921849750 asks TV4 for a positive regression with two valid separate GPURegistry and JobEscrow identities. Section 1 cannot express that. Choose one:

- **A (recommended, no contract change).** "Distinct per-contract identity" means the reused ComputeToken case. GPURegistry and JobEscrow keep one identity. TV4 keeps the equality guard, takes both pins from `manifest_streams`, and tests two distinct contract streams under one identity; the wrong or missing identity negatives stay.
- **B (C-ABI change, L3).** Allow a declared reused GPURegistry, pinned to a prior manifest like the token. This needs a new approved schema revision and then: validator and chain verifier rules, `manifest_streams`, the TV4 guard (accept unequal only for that declared pair), TV2 pins and fences, and new vectors. It also needs a decision on what provider evidence carries over to a successor deployment. The quote signing domain stays JobEscrow's.

Under either choice an arbitrary unequal pair stays refused. Until TV1 decides, the mapper stays fail-closed for unequal identities.
