# Handoff to TV4 and TV5 for comment 7927483229 (TV1 decision: Option A, comment 7936731772)

@VietNguyen865, thanks for the scoped review.

**Manifest contract.** `gpu_marketplace.common.manifest_streams.manifest_streams(validation, manifest_sha256=...)` returns the four `DeploymentKey` values of one validated, pinned manifest, or `None`. Intended consumption:

```python
streams = manifest_streams(context.validation, manifest_sha256=context.manifest_sha256)
if streams is None:
    ...  # fail closed
pins = QuoteDeploymentPins(registry=streams.gpu_registry, escrow=streams.job_escrow)
```

**Keep the equality guard.** TV1 approved Option A for MVP Phase 3: GPURegistry and JobEscrow keep one identity, only a declared and prior-pin-verified reused ComputeToken may differ, and every other unequal pair is refused. Option B (a separately reused GPURegistry) is deferred and unsupported. A positive case with two distinct per-contract identities is therefore the reused-ComputeToken case, with the wrong and missing identity negatives kept (`TV3_STREAM_IDENTITY_PROPOSAL.md` section 3). The quote signing domain remains JobEscrow's. The trusted `manifest_sha256` must come from a composition root independent of the manifest input.

**Tests.** `backend/tests/test_manifest_streams.py`: 21 passed (fresh deployment, reused token, undeclared distinct identities, inexact reuse relationship, missing or inconsistent identity, pin and provenance refusals). Ruff: not run (not installed in the locked dev group). No native, PostgreSQL or mounted-flow run for this change.

**Limits.** No chain readback, freshness, quarantine or authorization. Not wired into the app. Wallet: the pure payee helper is still not authority; this change adds no database read.

**Remaining.** TV2: G3-2 packet (admission, deferred consistency, 0027 backstop, 0022 close guard, pins and ACL) and authoritative recheck before publish and release. TV5: composition of the pinned context, per-stream startup, fault isolation and drain. TV4: mapper wiring and regressions.
