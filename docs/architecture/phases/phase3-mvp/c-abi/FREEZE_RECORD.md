# C-ABI freeze record

Status: **PROPOSED. NOT FROZEN.** Owner: TV3. Review class: L3. Date: 2026-12-13.

This record names the exact files, the scope they would be frozen for and the state of each gate. It approves
nothing. It was asked for in [TV1, #189 comment 7609425186][TV1-189], section 1. Handoff text:
[LANDING_HANDOFF.md](LANDING_HANDOFF.md).

## 1. Who changes the status

1. Only TV1 moves the status, and only when every gate of section 3 has a link.
2. At that moment `artifact_hashes.py --check` (section 5) must report `different=0` on the head being frozen.
3. TV1 records the transition in a comment on [#198](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198)
   that names the exact head. No file has to be edited for that; an edit would make a new head, and reviews are renewed
   on a new head.
4. If any listed file changes before then, the table is regenerated with `--write` and the affected reviews and
   acknowledgements are renewed.

## 2. Scope

**Submitted for freeze: the interface design.** TV1 accepted it at design level
([DEC-P3-CABI-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7579484558),
[02](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7587544882),
[03](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7593063902),
[04](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7607125649),
[comment 7609425186][TV1-189] and [Project Owner authority decision, #218 comment 7624933167][TV1-GOVERNANCE]).
That authority decision approves project scope but is not formal technical review, C-ABI freeze or activation.

- Units and amount rules ([UNITS_AND_AMOUNT.md](UNITS_AND_AMOUNT.md)).
- Contract interface: functions, events, errors, enums, invariants, action binding, reads and exits
  ([CONTRACTS.md](CONTRACTS.md)) and the [ABI artifact](abi/README.md).
- Signed formats: Quote, wallet proof, result commitment, action digest, and the D15 fields, semantics and direction of
  access ([SIGNING.md](SIGNING.md)), with their vectors.
- Roles and deployment rules ([ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md)).
- Deployment manifest schema, semantic rules and vectors ([MANIFEST_SEMANTICS.md](MANIFEST_SEMANTICS.md)).

**Outside this scope.** Nothing below is accepted, frozen or authorized through this record:

- contract implementation and contract behaviour;
- the runtime manifest validator (A-RPC);
- retention parameters and every other `PENDING_PARAMS` value;
- deployment, addresses, keys, governance accounts and activation;
- database DDL, ports, roles and grants (#215 and later deliveries).

## 3. Gates

State on 2026-12-13.

| # | Gate | Who grants it | State |
|---|---|---|---|
| G-1 | Project-owner decision on the delegated CR-P3-BLOCKCHAIN-01 v0.2 scope | TV1 as Project Owner and Team Lead | **satisfied** by [DEC-P3-GOVERNANCE-AUTHORITY-01, #218 comment 7624933167][TV1-GOVERNANCE]. No separate external stakeholder approval is required within that authority |
| G-2 | Normative synchronization: #218 lands before #198 or together with it | independent reviewers and the merger of #218 | **satisfied (landing order)**: [#218](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218) source `cc6a5f85e20ee5d307cd41d2236f14333b5bf4c6` was merged at `679681ad7711e5de429c7dcb9c8d8220a1cf4ed7` before [#198](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198) source `fda5047c311d6fe30d6fd130f45959d771e5baa4` was merged at `53eaa54fd16515b221aa7379d172d3bec3feb0b3`. This satisfies the stated order only; full CONFLICT/MISSING-row synchronization remains open under [the overlay](../NORMATIVE_DELTA_C_ABI.md#8-closing-the-synchronization), and owner ACKs are tracked at G-6 |
| G-3 | CI on the exact final head, with latest `main` integrated | GitHub Actions | **satisfied** on exact `main` `ed48b129a33c4ca632df453e2c730fcd2844cb38` (tree `92e37b4468751670d295afc0becfde9811467bb3`): Full CI [run 49070880876][CI-ED48] passed, 14 jobs successful and 5 skipped; `artifact_hashes.py --check`, rerun on that tree, reports `files=36 recorded=36 different=0`. Earlier point: exact `main` `53eaa54fd16515b221aa7379d172d3bec3feb0b3` (tree `04ebb6aa7d7b3ae117906f20f13351a67971c74e`): Full CI [run 49008220014](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/49008220014) passed; Backend/PostgreSQL 7,204 passed, 2 skipped, 63 xfailed, zero failures/errors. The canonical artifact check on this tree reported `files=36 recorded=36 different=0`. Earlier #218 timeout runs are not counted as PASS |
| G-4 | Branch protection of `main` (read through the [GitHub API](https://api.github.com/repos/SE2026-BC-04/gpu-resource-marketplace/branches/main/protection), repository access required) | GitHub | the status check `Required technical quality gate` is required. Required approving reviews: 0. The branch need not be up to date. Enforced for administrators; force pushes are not allowed |
| G-5 | Two independent eligible human L3 reviews of the final diff | two humans, neither the author. Required by [AGENTS.md](../../../../../AGENTS.md) ("Code Review Rules"), [CONTRIBUTING.md](../../../../../CONTRIBUTING.md) and [comment 7609425186][TV1-189]; branch protection does not enforce it | **accepted** by TV1 in [DEC-P3-CABI-FREEZE-G5-G6-01][TV1-G5G6], under section 11 of the [team contribution rules](../../../../development/team-contribution-rules.md#11-phase-3-review-policy) as applied to #198 and its freeze closeout by [DEC-P3-REVIEW-POLICY-TRANSITION-01][TV1-TRANSITION]. It is a TV1 decision relying on agent-assisted technical evidence and prior recorded decisions, not two independent human approvals and not a new independent test execution. A newly discovered material conflict remains blocking. Evidence listed in the [proposal][G5-PROPOSAL]: TV1 technical review and remediation acceptance ([DEC-P3-CABI-01][CABI-01], [02][CABI-02], [03][CABI-03], [04][CABI-04] at head `1d7626a`); [TV2 consumer ACK][TV2-CABI] at `7ab0304`; [TV5][TV5-CABI] and [TV4][TV4-CABI] ACK_WITH_ACTIONS at `d0df70c` for their scopes, not requested again; the `c-abi/` deltas [7ab0304 to fda5047][DELTA-1] and [fda5047 to ed48b12][DELTA-2]; the hash, vector and manifest checks of the [freeze request][REQUEST], which are not an independent review; [main CI run 49070880876][CI-ED48] |
| G-6 | Acknowledgement of each affected owner | each owner | **accepted** by TV1 in [DEC-P3-CABI-FREEZE-G5-G6-01][TV1-G5G6]; no open ACK. Recorded, each for its own scope: TV2 persistence [confirmation](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7626478537); TV3 source-owner [confirmation](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7640403573) for ND-01..ND-14 and TV3-owned rows; TV5 S22 [confirmation](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7629405777); TV4 S20–S21 D-LIST API [confirmation](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7666956123) at #218 head `cc6a5f8`, an impact confirmation only. The exact D-LIST DTO, its implementation and the `BEFORE_DELIVERY` synchronization remain delivery gates. Unchanged-content ACKs are not requested again |
| G-7 | Applicable G1 to G3 gates (CABI-B6, [DEC-P3-CABI-01][CABI-01]) | TV1 | **satisfied as the G1–G3 prerequisite set**: G-1 through G-3 are met. This does not authorize a freeze; TV1 has not changed the interface status |

The separate external-approval question is resolved by TV1's delegated authority decision. G-1 to G-7 are recorded above. The C-ABI remains PROPOSED because TV1's explicit `FROZEN` transition is still open; a merge, a CI run or an accepted gate alone does not freeze it. The exact candidate is `origin/main` after this record update lands: the main CI run on that head confirms G-3 for it, and TV1 runs `artifact_hashes.py --check` on that head.

## 4. What does not block the freeze

TV1 wrote, in [comment 7609425186][TV1-189]: "#198 does NOT wait for full #215 implementation, #211 contract behavior,
PERF-736, A02B/A02C or retention parameter decisions outside this design scope. Any necessary unresolved contract
conflict must be named, not concealed."

| Item | Basis |
|---|---|
| Implementation of #215, with its exact DDL and ACL | the sentence above covers the implementation; TV3 reads the DDL and ACL design as part of #215 |
| #211 (C-TOKEN) implementation and behaviour | the sentence above |
| Retention parameters | the sentence above |
| Other `PENDING_PARAMS` that change no interface (daily cap, lifetimes, `MAX_QUOTE_TTL`, admin delay, price, release identity) | TV1, [#218 comment 7613090846][TV1-OVERLAY], on TV3's [question][PACKET]: "PENDING_PARAMS outside the interface do not block C-ABI freeze; fail-closed release/activation gates remain." Confirmed in [DEC-P3-CABI-FREEZE-G5-G6-01][TV1-G5G6]: "Fail-closed release/activation requirements remain." Release validation stays fail-closed (`E_PENDING_PARAMS`), and no production value is set |
| The A-RPC runtime validator | TV1, [#218 comment 7613090846][TV1-OVERLAY], and [DEC-P3-CABI-FREEZE-G5-G6-01][TV1-G5G6]: "PENDING_PARAMS, A-RPC runtime validator, #215 exact DDL/ACL and #211 behavior are not interface-freeze prerequisites." It consumes this interface |

## 5. Files

Every file under `c-abi/` except this record. Reproduce from the repository root:

```sh
python docs/architecture/phases/phase3-mvp/c-abi/vectors/tools/artifact_hashes.py --check   # must report different=0
```

`--write` regenerates the table. The SHA-256 of each `abi/<Contract>.abi.json` is also that contract's `abiSha256`.

<!-- artifacts:begin -->
| File | SHA-256 | Bytes |
|---|---|---|
| `CONTRACTS.md` | `374e6ce35736e9865d1e1005da0c623eb16a48e6d394d65febf92bd78ed25c4f` | 31002 |
| `LANDING_HANDOFF.md` | `0345b4bfc317dd2480707c28709bf369bbf26a41adde6dea33d72b5ce274ae34` | 10608 |
| `MANIFEST_SEMANTICS.md` | `5c3667f6ed6a34fcd1e66c5e1a33e9bf88322738f3a1018803d05119548f91e1` | 16322 |
| `README.md` | `39046c21eae4b4f2704dd304de3ae467935167e9ad796628f6c4ea8408f0a083` | 13073 |
| `ROLES_DEPLOYMENT.md` | `e53c25eaf5015f1ecc38feac79b5edd202611f44a19e262a95f3151f677d6863` | 21791 |
| `SIGNING.md` | `4de06fd8bed51c34f7ee791b782c27380598a23ca31d48b4667487c97f570765` | 25792 |
| `UNITS_AND_AMOUNT.md` | `9873c8e7b8d0d6c536a84ae541e0777564e615587ce4a379c369b7b7abc07a81` | 11246 |
| `abi/ComputeToken.abi.json` | `ab6af90f7170a2fe26a966f828351ff7d5c5d6ac95e058ce62518e80caad79c1` | 9099 |
| `abi/GPURegistry.abi.json` | `6fd013c232a0aeb37ebb3deaaff93e68c63b6d6e319d72a163c9f88047c7d64d` | 7649 |
| `abi/JobEscrow.abi.json` | `3dd77bd5b1f3d65c11f0f8a641ea2d453d12540b6d3a9eff809f714654902660` | 10876 |
| `abi/README.md` | `0344768cedaee76a5faa9b0ad129bbcf751f619bfb7303e52aeb16b94acb2546` | 7500 |
| `abi/ResultAnchor.abi.json` | `e7489cf5f43360fef153e07c0191d026d4a4d1980c1be401a4a802a0da59f76b` | 5994 |
| `abi/declarations/ComputeToken.sol` | `949c5005a92f1f70d733f239af33c022cf0f0207019008927862ededb9c58e03` | 1983 |
| `abi/declarations/GPURegistry.sol` | `01120e2286a0a1675d8aaa5252c27a7dce85ee47a7d1aa057529a211fc361d8a` | 2280 |
| `abi/declarations/JobEscrow.sol` | `9e61bc89c6374f4a7251ffd790ec30ecf0ab27a42a7f8ee97ba04ae065f69476` | 4446 |
| `abi/declarations/ResultAnchor.sol` | `5bb5fc7c12b885d15d531a0a5a96c11531e40bad482d88cb4571d274a7c94954` | 1550 |
| `abi/pin.json` | `d7df10decf3990e6d22501a8db22671b31fb0b04f667fb6e45e007b8327d6b6d` | 722 |
| `abi/signatures.json` | `e0aa57d91576dccef67af226541e40019e074cf68c644a7f39199524231e23de` | 69733 |
| `abi/tools/build_abi.mjs` | `9bba5eb3c4f968856548b7e416c1625beb89fdae889017c5c283c25f6748d8a0` | 10609 |
| `abi/tools/compare/Declaration.sol` | `744bed51f7354fd59b58f098fd7f8704d6bf95eaa22765403e222ac0d435fbba` | 557 |
| `abi/tools/compare/Implementation.sol` | `e680d1d74ff1d038ae7aa7893081715a2296779f6aa973c595a4f3e55228b62f` | 865 |
| `abi/tools/compare/cases.json` | `876a6d84027e33e0d229743210e0085f7beaed0d591513cae0abbcecfa9ea94f` | 2124 |
| `manifest.schema.json` | `f195aceba34724c2fc85baf81b92f01ba5f9111511e7216bc9ac9a0558bd9b80` | 22702 |
| `vectors/README.md` | `de96f418c25a631866f207814724221f1875e947b5664836d803e888f167de0d` | 3620 |
| `vectors/action_digest.json` | `6dc510ab99e876db6e2d4d09e3254a727eac8680913c69f92c835084737bd7fc` | 71361 |
| `vectors/anchor.json` | `04d22ba12edfb0a3418725de839f85b2bbbd9a40b6c2d661e68c5b574c9195f8` | 72599 |
| `vectors/manifest_fixture_anvil.json` | `938ba48be058bfa2179a677e3a263fe12409426ac9b6f750ba445b2a20e615c1` | 10490 |
| `vectors/manifest_negative.json` | `85b3766916cf0934339f2c9fe52044ca18605620cc9bcb3a7d4924ac8f3bdd41` | 47873 |
| `vectors/manifest_release_template.json` | `51c3c8225a1209d2591b278ce8a0dfbd944eac909b156dc42c78714e3ec885a7` | 9413 |
| `vectors/manifest_synthetic_anvil_verification.json` | `40bc93c0c236b6e179f18f2151a0e6f6c4ed83e7270e487bfdf0f25525263663` | 10481 |
| `vectors/quote.json` | `8c2b8cc641c49674117cebc8b09a7b6eb46188bbec7088383d120a63cedf61cd` | 39163 |
| `vectors/siwe.json` | `461a308eb4a38c1750a76e4fef1e7ac8d4b05038e40337e014699b5e4c1ea9c7` | 38349 |
| `vectors/tools/artifact_hashes.py` | `e5cf5088687489b8b01e73dcb860f967df6a6aea5638ee61ca067202a5830662` | 2571 |
| `vectors/tools/generate_vectors.py` | `d310de5d6082277038117d31ae1c5380183ecda404cab180a765d4dafcd096e6` | 34605 |
| `vectors/tools/validate_manifest.py` | `c70f3c224f6f784ac42f6463f09d57a7855874a59d0f40621fa2d8ec5455f437` | 20793 |
| `vectors/tools/verify_vectors.mjs` | `8e9b74b6ab93607d6bde735390fa84f224a646d544b3f7aacc774620c88ded66` | 16429 |
<!-- artifacts:end -->

[TV1-189]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189#issuecomment-7609425186
[TV1-GOVERNANCE]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7624933167
[PACKET]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7612631265
[CR]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/e1b7fa5a7f85af28206119c5a7f3e97be3fc9ac6/docs/development/change-requests/CR-P3-BLOCKCHAIN-01.md
[TV1-OVERLAY]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7613090846
[CABI-01]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7579484558
[CABI-02]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7587544882
[CABI-03]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7593063902
[CABI-04]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7607125649
[TV2-CABI]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7609099316
[TV5-CABI]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7584048133
[TV4-CABI]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7585022498
[REQUEST]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7666951610
[TV1-G5G6]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7667278199
[TV1-TRANSITION]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189#issuecomment-7667273350
[G5-PROPOSAL]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7667093905
[CI-ED48]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/49070880876
[DELTA-1]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/compare/7ab0304f6a5220ae604b264def977690a6985d7b...fda5047c311d6fe30d6fd130f45959d771e5baa4
[DELTA-2]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/compare/fda5047c311d6fe30d6fd130f45959d771e5baa4...ed48b129a33c4ca632df453e2c730fcd2844cb38
