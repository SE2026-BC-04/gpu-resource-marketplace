# Per-contract stream identity: interface and TV1 decision (Option A approved)

Status: `APPROVED` as Option A for MVP Phase 3 by TV1 ([#338 comment 7936731772](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/338#issuecomment-7936731772)); Option B is `DEFERRED`. Provider: TV3. Consumers: TV4 (quote mapper), TV2 (G3-2 pins and fences), TV5 (composition).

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

## 3. Decision (TV1, #338 comment 7936731772)

**Option A is approved for MVP Phase 3. Option B is DEFERRED.**

- C-ABI and the manifest schema stay as they are; nothing in this change extends them or adds SQL, ACL or migrations.
- Each `DeploymentKey` is derived from the validated contract record and the trusted manifest pin; chain, address and deployment identity stay separate per stream. An experimental artifact is never runtime authority.
- Permitted relationships: GPURegistry, JobEscrow and ResultAnchor use the current manifest `deploymentId`. ComputeToken may use a prior identity only when its reuse is declared and the prior manifest pin has verified that exact contract. The Registry/Escrow equality guard stays; every pair outside these relationships is refused. The same deployment ID does not mean the same stream.
- MVP limit (clarifying comment 7921849750): reusing a GPURegistry under a deployment ID different from JobEscrow is not supported. Option B (L3 revision, provider-evidence inheritance, C-ABI/schema extension) is not implemented here and no support for that case is claimed.
- The trusted pin comes from a composition root independent of the manifest input. `manifest_streams` is a pure derivation: it does not replace offline validation, live chain verification, freshness, quarantine, finality or authority gates, and the G3-2 dependency map, per-stream freshness, authoritative readback and fail-closed behaviour are unchanged.
- The 21 tests of the earlier base are not acceptance of the integrated HEAD; they were rerun on the integrated candidate (see the handoff).
