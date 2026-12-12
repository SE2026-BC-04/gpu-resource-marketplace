# C-ABI landing handoff

Status: **POST-MERGE EVIDENCE. Interface remains PROPOSED / NOT FROZEN.** Owner: TV3. Updated: 2026-12-13.

This handoff replaces the pre-landing placeholders below. It records landed revisions and evidence only; it is not an approval, freeze, implementation authorization or runtime acceptance. The gates remain in [FREEZE_RECORD.md](FREEZE_RECORD.md).

## 1. Actual landing order

- #218 normative overlay source HEAD `cc6a5f85e20ee5d307cd41d2236f14333b5bf4c6` (tree `5ffdd78a41384b3cf71899cf40d7646ace14184e`) landed first as main commit `679681ad7711e5de429c7dcb9c8d8220a1cf4ed7`.
- #198 C-ABI source HEAD `fda5047c311d6fe30d6fd130f45959d771e5baa4` (tree `285488e7c712bbaac05e85cffe7288e479d5499e`) landed afterward as main commit `53eaa54fd16515b221aa7379d172d3bec3feb0b3`.
- Verified current `main`: `53eaa54fd16515b221aa7379d172d3bec3feb0b3`, tree `04ebb6aa7d7b3ae117906f20f13351a67971c74e`. The required landing order is met. #211 is eligible to follow #198, but remains a separate open PR with its own review and branch-specific gates.

## 2. Post-merge verification and open gates

- Exact-main Full CI [run 49008220014](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/49008220014) passed its required technical jobs, including four Backend/PostgreSQL shards, S3 compatibility, Simulator, frontend, PowerShell, Compose smoke/image build and tested-image verification. Backend/PostgreSQL: 7,204 passed, 2 skipped, 63 xfailed, zero failures/errors.
- The canonical `artifact_hashes.py --check` on that exact main tree reported `files=36 recorded=36 different=0`. #213’s 18 consumed C-ABI artifact pins also remain 18/18 equal to main; ABI, signing, manifest and vector bytes are unchanged.
- TV2's persistence confirmation and TV5's S22 XPH confirmation remain valid for their recorded scopes. TV3's source-owner confirmation for ND-01..ND-14 and TV3-owned XPH rows is recorded at [#218 comment 7640403573](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7640403573). TV4 S20–S21 D-LIST API confirmation remains ACK_PENDING; the exact-candidate request is [#218 comment 7656512549](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7656512549).
- No formal GitHub review submissions or eligible “Approved for merge” comments are recorded on #198/#218. The applicable independent L3 review gate is not represented as satisfied here.
- #220 is merged on main, but DEC-P3-PARALLEL-EXECUTION-01 says not to infer policy applicability or retroactive review-gate relief from the merge alone. No central transition decision naming #198/#218 as covered by the changed review policy is recorded. The baseline review gate remains unresolved for this freeze packet.
- C-ABI remains PROPOSED / NOT FROZEN. No deployment, chain readiness, production parameter or runtime activation is claimed.

## 3. Handoffs

Hashes are SHA-256 of the committed bytes. Paths are relative to `c-abi/`.

### 3.1 TV1: A-RPC, and A-RELAY and A-IDX

| Artifact | SHA-256 |
|---|---|
| `manifest.schema.json` | `f195aceba34724c2fc85baf81b92f01ba5f9111511e7216bc9ac9a0558bd9b80` |
| `MANIFEST_SEMANTICS.md` | `5c3667f6ed6a34fcd1e66c5e1a33e9bf88322738f3a1018803d05119548f91e1` |
| `vectors/manifest_negative.json` (87 cases: 79 negative, 8 positive) | `85b3766916cf0934339f2c9fe52044ca18605620cc9bcb3a7d4924ac8f3bdd41` |
| `vectors/manifest_fixture_anvil.json` (class `placeholder-fixture`) | `938ba48be058bfa2179a677e3a263fe12409426ac9b6f750ba445b2a20e615c1` |
| `vectors/manifest_synthetic_anvil_verification.json` (class `anvil-verification`, synthetic values) | `40bc93c0c236b6e179f18f2151a0e6f6c4ed83e7270e487bfdf0f25525263663` |
| `vectors/manifest_release_template.json` (class `release`, `PENDING_PARAMS`) | `51c3c8225a1209d2591b278ce8a0dfbd944eac909b156dc42c78714e3ec885a7` |
| `vectors/tools/validate_manifest.py` (reference, not runtime code) | `c70f3c224f6f784ac42f6463f09d57a7855874a59d0f40621fa2d8ec5455f437` |
| `vectors/action_digest.json` | `6dc510ab99e876db6e2d4d09e3254a727eac8680913c69f92c835084737bd7fc` |
| `abi/signatures.json` | `e0aa57d91576dccef67af226541e40019e074cf68c644a7f39199524231e23de` |
| `abi/pin.json` | `d7df10decf3990e6d22501a8db22671b31fb0b04f667fb6e45e007b8327d6b6d` |
| `abi/ComputeToken.abi.json` | `ab6af90f7170a2fe26a966f828351ff7d5c5d6ac95e058ce62518e80caad79c1` |
| `abi/GPURegistry.abi.json` | `6fd013c232a0aeb37ebb3deaaff93e68c63b6d6e319d72a163c9f88047c7d64d` |
| `abi/JobEscrow.abi.json` | `3dd77bd5b1f3d65c11f0f8a641ea2d453d12540b6d3a9eff809f714654902660` |
| `abi/ResultAnchor.abi.json` | `e7489cf5f43360fef153e07c0191d026d4a4d1980c1be401a4a802a0da59f76b` |

- The A-RPC consumer checks, and the reconciliation of
  [#213](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/213) (Agent B), use the **87-case** manifest
  vectors, with `E_FAUCET_ZERO` and the faucet order `claimAmount <= dailyCap <= cap`. The ABI is unchanged: nothing is
  rebuilt or redesigned.
- A manifest has one of three classes ([MANIFEST_SEMANTICS.md](MANIFEST_SEMANTICS.md) section 1): a
  `placeholder-fixture` is never ready, an `anvil-verification` manifest is never release-ready, and a `release`
  manifest with any `PENDING_PARAMS` is refused.
- A-RELAY and A-IDX read [CONTRACTS.md](CONTRACTS.md) section 10 and [SIGNING.md](SIGNING.md) sections 7 and 8.
- `NOT_RUN`: the runtime validator, every chain check against a real RPC, any Anvil deployment, relayer and indexer
  behaviour.

### 3.2 TV2: B-FIN (#215)

| Artifact | SHA-256 |
|---|---|
| `SIGNING.md` (section 7: D15; section 8: action digest) | `4de06fd8bed51c34f7ee791b782c27380598a23ca31d48b4667487c97f570765` |
| `CONTRACTS.md` (section 5: escrow states and events; section 10.3: reconciliation, `NOT_APPLICABLE`) | `374e6ce35736e9865d1e1005da0c623eb16a48e6d394d65febf92bd78ed25c4f` |
| `UNITS_AND_AMOUNT.md` (amount types and bounds) | `9873c8e7b8d0d6c536a84ae541e0777564e615587ce4a379c369b7b7abc07a81` |
| `ROLES_DEPLOYMENT.md` (section 6: faucet and registry actions) | `e53c25eaf5015f1ecc38feac79b5edd202611f44a19e262a95f3151f677d6863` |
| `vectors/action_digest.json` | `6dc510ab99e876db6e2d4d09e3254a727eac8680913c69f92c835084737bd7fc` |
| `vectors/anchor.json` | `04d22ba12edfb0a3418725de839f85b2bbbd9a40b6c2d661e68c5b574c9195f8` |

- Consumer ACK: [comment 7609099316](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7609099316).
  Exact DDL, constraints, ports and ACL belong to #215 and its own gates, TV3's security acknowledgement included.
- `NOT_RUN`: every native DDL, constraint, port and role test, and the salt access negative tests.
- Open: retention horizon, tombstone lifetime and backup coverage.

### 3.3 TV4: D-PRICE (and later D-QUOTE)

| Artifact | SHA-256 |
|---|---|
| `UNITS_AND_AMOUNT.md` (git blob `7506a5a6fddb093ce0b3c31670babe3edad0a79b`, as at `1e32efd`) | `9873c8e7b8d0d6c536a84ae541e0777564e615587ce4a379c369b7b7abc07a81` |

- Scoped authorization: DEC-P3-G3-DPRICE-01, in
  [DEC-P3-CABI-02](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7587544882): a pure
  pricing function only. C-ABI is a landing predecessor of D-PRICE.
- `NOT_RUN`: amount vectors V1 to V8 (not rerun for this revision; the file is unchanged), any D-PRICE or D-QUOTE code.
- Open: price, quote lifetime, admission lifetime, `MAX_QUOTE_TTL`.

### 3.4 TV5: E-INTENT, funding, Quote and wallet

| Artifact | SHA-256 |
|---|---|
| `UNITS_AND_AMOUNT.md` (sections 5.1 to 5.2, 6 to 7: Quote fields, expiry, allowance then `fund`) | `9873c8e7b8d0d6c536a84ae541e0777564e615587ce4a379c369b7b7abc07a81` |
| `SIGNING.md` (sections 1.1 to 1.5, 2.1 to 2.3, 4 to 5: Quote, wallet proof, old quotes, two clocks) | `4de06fd8bed51c34f7ee791b782c27380598a23ca31d48b4667487c97f570765` |
| `vectors/quote.json` (22 signature, 5 stateful) | `8c2b8cc641c49674117cebc8b09a7b6eb46188bbec7088383d120a63cedf61cd` |
| `vectors/siwe.json` (13 signature, 6 stateful) | `461a308eb4a38c1750a76e4fef1e7ac8d4b05038e40337e014699b5e4c1ea9c7` |
| `abi/JobEscrow.abi.json` | `3dd77bd5b1f3d65c11f0f8a641ea2d453d12540b6d3a9eff809f714654902660` |
| `abi/ComputeToken.abi.json` | `ab6af90f7170a2fe26a966f828351ff7d5c5d6ac95e058ce62518e80caad79c1` |

- TV5's exact-revision S22 XPH `ACK_WITH_ACTIONS` is recorded at [#218 comment 7629405777](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7629405777), reviewing #218 HEAD `0aef20ae48f97d0f13b367cae6192b05772aa202` and #198 HEAD `185630eede4796376eb45f24b59763aba7c533c5`. It confirms the eight-field Quote, durable one-to-one `escrowId`/`intent_id`, finalized `BOUND` before admission, exact allowance then `fund`, and unchanged legacy Jobs. It does not define HTTP DTOs, error codes or durable B-ADMIT behavior, and is not freeze, implementation, storage or runtime approval.
- The sections named in TV5's earlier #198 acknowledgement remain unchanged since that acknowledgement.
- `NOT_RUN`: the stateful cases, contract behaviour, any wallet, intent or funding code.
- Open: DTO casing, transport shape and error codes; wallet challenge, quote and admission lifetimes.

### 3.5 C-TOKEN (#211)

| Artifact | SHA-256 |
|---|---|
| `abi/ComputeToken.abi.json` (`abiSha256`) | `ab6af90f7170a2fe26a966f828351ff7d5c5d6ac95e058ce62518e80caad79c1` |
| `abi/GPURegistry.abi.json` (`abiSha256`) | `6fd013c232a0aeb37ebb3deaaff93e68c63b6d6e319d72a163c9f88047c7d64d` |
| `abi/signatures.json` | `e0aa57d91576dccef67af226541e40019e074cf68c644a7f39199524231e23de` |
| `abi/pin.json` (solc 0.8.34, OpenZeppelin 5.6.1) | `d7df10decf3990e6d22501a8db22671b31fb0b04f667fb6e45e007b8327d6b6d` |
| `vectors/action_digest.json` | `6dc510ab99e876db6e2d4d09e3254a727eac8680913c69f92c835084737bd7fc` |

- #211 pins Foundry v1.10.1 in its own `contracts/` directory; C-ABI pins no Foundry version.
- The constructor of a build is compared with `abi/signatures.json` separately from `abiSha256`.
- `claimAmount <= dailyCap <= cap` is not enforced on chain; the manifest and pre-deployment checks are mandatory.
- `NOT_RUN` here: every contract test. The evidence of #211 is its own and accepts no ABI.

## 4. Open parameters (`PENDING_PARAMS`)

None is decided by landing: faucet daily cap and claim lifetime; `MAX_QUOTE_TTL`; quote, admission and wallet challenge
lifetimes; admin delay; retention horizon, tombstone lifetime and backup coverage; price; token name, token address,
chain ID and `deploymentId` of a release. The 1,000,000 FXTC cap, 100 FXTC per claim, 24 h cooldown and 18 decimals are
design targets only.
