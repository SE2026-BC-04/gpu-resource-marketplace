# A02A scoped G3 receipt

Status: scoped A02A implementation authorized; A-RPC landing gates remain open.

## Source and decisions consumed

- Original implementation base: `main` at `70b409e0f8fb9b6ec509e899080b04285d8ecc75`, tree `e63fb9cfeb16a2330870325b3aa34df80e4b0f7d`.
- Latest-main reconciliation: ordinary merge commit `f9f74d9c7c4a03d144f7f6bbf70f3b95abc9862e`, tree `4e336429593c1a2fa41d68a1e2b8d89bf8700e23`; parents are the prior A02A head `78feb8ee4216690ff101054af7adafe6e78cc794` (tree `5438efdf17ddf944abf6445fbbc6df8bc4ea80a1`) and `main` `53eaa54fd16515b221aa7379d172d3bec3feb0b3` (tree `04ebb6aa7d7b3ae117906f20f13351a67971c74e`).
- Landed C-ABI input: PR #198 source HEAD `fda5047c311d6fe30d6fd130f45959d771e5baa4`, tree `285488e7c712bbaac05e85cffe7288e479d5499e`, included in main `53eaa54`. The C-ABI remains **PROPOSED_NOT_FROZEN**; A02A consumes it as a proposed interface input only.
- The 18 consumed reference and bundled artifact blobs (schema, four ABI JSON files, ABI signatures, compiler pin, semantic/vector references) match the exact landed `main` revision 18/18. The copied 87-case manifest vector remains pinned by its Git blob. No ABI, selector, topic, signing wire, or manifest schema artifact changed.
- TV1 decisions: DEC-P3-CABI-02 and scoped A02A preparation authorization; C-TOKEN authorization at comment `7592967150`; DEC-P3-CABI-03 at comment `7593063902`. DEC-P3-CABI-03 changes persistence/action semantics, not the A02A manifest or ABI artifacts. C-TOKEN remains an A-RPC landing predecessor and its implementation remains TV3-owned.
- AD-001 is corrected in latest #198: `expiresAt = 1893499200`, the middle of epoch 21915, with digest `0xe2df3b448a2d4ec4726afe46fe433f0303f66ba8e06d2d9286ddc0f72a4ec322` (action-vector blob `6070837de4a1d02e3e9f157d4cd4e69f0204ff8c`). A02A does not consume that action vector; its corrected provenance is recorded without changing the action-digest rule.

## Owner, scope and intended paths

- Owner: TV1 / Agent B. Slice: A02A manifest loading, immutable typed validation output and exact C-ABI ABI metadata comparison only.
- Intended application path: `backend/src/gpu_marketplace/common/a_rpc_manifest.py`.
- Exact interface snapshots and their provenance: `backend/src/gpu_marketplace/common/cabi_manifest/`.
- Application regressions and copied, hash-pinned vector inputs: `backend/tests/test_a_rpc_manifest.py` and `backend/tests/fixtures/a02a/`.
- This receipt is part of the same A02A implementation PR. No other module, contract implementation, runtime composition, transport or persistence path is in scope.

## Acceptance and verification scope

- Acceptance trace: Phase 3 A02A → B07/R12/R13; C01A is the normative design predecessor. The A02A checks are offline manifest/ABI configuration validation.
- Focused tests: all 87 manifest vector cases from the pinned C-ABI revision; all six ABI comparison cases adapted to the application's callable-ABI verifier; malformed/duplicate-key JSON, missing provenance, wrong hashes, untrusted prior-manifest input, unsupported/mismatched chain/environment, class/purpose/readiness boundaries, PENDING_PARAMS, exact integer/canonical decimal money, and immutable/deep-freeze behavior.
- Synthetic observation cases remain explicitly synthetic. No test or result here represents a real RPC read or chain verification.
- Future A02C integration evidence must deploy the exact reviewed four contracts to a fresh disposable Anvil chain and compare chain ID, code hashes, immutable getters, roles and governance at a finalized block. No such deployment is part of this slice.

## Retained gates and exclusions

- A-RPC landing still requires both C-ABI and C-TOKEN. This preparation does not freeze C-ABI, satisfy consumer/L3 approvals, or authorize readiness, deployment, release, funded use or runtime activation.
- A02B transport/RPC client and A02C real Anvil verification remain out of scope. No relayer, signer, indexer, persistence, migration, Solidity, Foundry workflow, production key, release parameter, or Manager/Phase 2 wiring is added.
- Proposed compiler/OpenZeppelin pins are validated as the exact consumed C-ABI proposal and are not represented as final approved production pins.

## C-ABI artifact provenance

The following Git blob IDs identify the packaged artifacts and updated reference pins at landed C-ABI source HEAD `fda5047c311d6fe30d6fd130f45959d771e5baa4`; all 18 referenced and bundled blobs match current main:

| Input | Git blob |
|---|---|
| `manifest.schema.json` | `b53dd531220422d8bf4e964fdb40182f7fd45c49` |
| `MANIFEST_SEMANTICS.md` | `5c5651d4b90f6a31aa435b3c3ef4ece1e3643432` |
| `abi/pin.json` | `b4be72b3e33954ef34fc6c2ea979704cab6d770c` |
| `abi/signatures.json` | `7058f9ebacdcfe739f86e73cf05c95fd3b3593c8` |
| `abi/ComputeToken.abi.json` | `a48bd5e738b032ce76a789143478cb3bb5fae61c` |
| `abi/GPURegistry.abi.json` | `71d2b5750b3fc91fea6b86c4f71302bab3e80889` |
| `abi/JobEscrow.abi.json` | `8f4661255d3263cc9b643390ac848a9e5ef2a3c0` |
| `abi/ResultAnchor.abi.json` | `98a1e102320eaa1d414ed83abdddd8a2ddf0d39e` |
| `vectors/manifest_negative.json` | `6cb87abf4e3c802bc663a0d57b28ee082f43e5fc` |
| `vectors/README.md` | `43fa6a55509454e3bbd3ef56a76cf4647f340fb0` |
| `vectors/tools/validate_manifest.py` | `123db8e9a3ca249d8c138e7066ce1a5f709a77c3` |
| `vectors/manifest_fixture_anvil.json` | `efa39ed7d1af37870fca120b19ad06b82f574f7a` |
| `vectors/manifest_synthetic_anvil_verification.json` | `c134cac50778bd86b792a9396c96effb3912e145` |
