# Draft reply to TV4 comment 7927483229 (not posted)

@VietNguyen865, thanks for the scoped review.

**Manifest contract.** `gpu_marketplace.common.manifest_streams.manifest_streams(validation, manifest_sha256=...)` returns the four `DeploymentKey` values of one validated, pinned manifest, or `None`. Intended consumption:

```python
streams = manifest_streams(context.validation, manifest_sha256=context.manifest_sha256)
if streams is None:
    ...  # fail closed
pins = QuoteDeploymentPins(registry=streams.gpu_registry, escrow=streams.job_escrow)
```

**Please keep the equality guard for now.** The approved manifest validator requires GPURegistry and JobEscrow to carry the same `deploymentId`; only a reused ComputeToken may differ. A positive case with unequal Registry and Escrow identities needs a TV1 decision (`TV3_STREAM_IDENTITY_PROPOSAL.md`, options A and B). The quote signing domain remains JobEscrow's.

**Tests.** `backend/tests/test_manifest_streams.py`: 21 passed (fresh deployment, reused token, undeclared distinct identities, inexact reuse relationship, missing or inconsistent identity, pin and provenance refusals). Ruff: not run (not installed in the locked dev group). No native, PostgreSQL or mounted-flow run for this change.

**Limits.** No chain readback, freshness, quarantine or authorization. Not wired into the app. Wallet: the pure payee helper is still not authority; this change adds no database read.

**Remaining.** TV1: option A or B. TV2: G3-2 packet (admission, deferred consistency, 0027 backstop, 0022 close guard, pins and ACL) and authoritative recheck before publish and release. TV5: composition of the pinned context, per-stream startup, fault isolation and drain. TV4: mapper wiring and regressions.
