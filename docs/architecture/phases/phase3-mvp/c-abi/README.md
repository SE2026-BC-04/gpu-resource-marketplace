# C-ABI (P3C-01A): ABI and security contract

Status: **PROPOSED. Not frozen.** Owner: TV3. Review class: L3 (two independent human reviewers).
Baseline: `main@53eaa54fd16515b221aa7379d172d3bec3feb0b3` (includes #218 and #198; C-ABI remains proposed, not frozen).
Assignment: [#189, TV1 comment](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189#issuecomment-7514587459) (preparation only).
Design decisions: [TV1, DEC-P3-CABI-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7579484558), given on revision `bccd636`. Its verdict is design direction accepted,
revision required before freeze. It is not an ABI freeze, an independent approval or a landing authorization.
Then [TV1, DEC-P3-CABI-02](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7587544882), given on revision `d0df70c`: core design accepted, targeted remediation
required (R198-06 to R198-09). It accepts DEC-02A (a retired quote signer is never granted again on that `JobEscrow`),
DEC-02B (`claimId` is the action ID of `mintClaim`) and DEC-02C (stored action digest with finalized event evidence;
`deploymentId()` on all four contracts, no `deploymentId` event field). It is not an ABI freeze or an L3 approval.
Then [DEC-P3-CABI-03](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7593063902) (D15-01 to D15-05),
[DEC-P3-CABI-04](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7607125649) (R198-01 to R198-09 and D15 accepted at design level, landing
gates pending) and [TV1's landing packet](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189#issuecomment-7609425186), given on revision `7ab0304` (design
accepted, final freeze gates pending). None is a stakeholder approval, a formal human approval or a freeze.

These documents authorize no implementation, deployment, key provisioning or release parameter.
Candidate values are marked `PENDING_PARAMS`. Foundry tests for ComputeToken and GPURegistry passed 61/61 on the isolated #211 current-main trial [run 49016307437](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/49016307437); this does not establish deployed behavior or acceptance of unimplemented JobEscrow and ResultAnchor.

## Sources

- [Phase 3 MVP plan](../README.md), [Definition of Done](../DEFINITION_OF_DONE.md), [TV3 handoff](../handoff/TV3.md).
- Reference only, not merged and not normative: the Phase 3 package of PR #95 at
  [`752aa30`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/tree/752aa307357312ae92324584cfef30d7e3f7c9e0/docs/architecture/phases/phase3)
  (Phase 3C security, Interface Contracts, Decision Register, Acceptance Criteria, Phase 3D pricing).

Where a document here adds something the reference does not contain, it says so.

## Documents

| Document | Content | State |
|---|---|---|
| [UNITS_AND_AMOUNT.md](UNITS_AND_AMOUNT.md) | Base unit, money types, amount constraints, quote fields, amount vectors | PROPOSED, written |
| [CONTRACTS.md](CONTRACTS.md) | Types, functions, events, errors, enums, invariants | PROPOSED, written |
| [SIGNING.md](SIGNING.md) | EIP-712 Quote, SIWE wallet proof, result commitment | PROPOSED, written |
| [ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md) | Roles, misuse limits, pause and drain, deployment order, runbook | PROPOSED, written |
| [abi/](abi/README.md) | ABI JSON, selectors, topics, role IDs, unknown-record reads (compiler output from declaration-only sources) | PROPOSED, written |
| [manifest.schema.json](manifest.schema.json), [MANIFEST_SEMANTICS.md](MANIFEST_SEMANTICS.md) | Deployment manifest structure, semantic rules, the three manifest classes with samples | PROPOSED, written |
| [vectors/quote.json](vectors/quote.json), [vectors/siwe.json](vectors/siwe.json), [vectors/anchor.json](vectors/anchor.json), [vectors/action_digest.json](vectors/action_digest.json) | Quote, wallet proof, anchor commitment and action digest vectors | PROPOSED, written |
| [vectors/README.md](vectors/README.md) | How to regenerate and check the vectors (documentation tools in `vectors/tools/`) | written |
| [FREEZE_RECORD.md](FREEZE_RECORD.md) | File hashes (checked by `vectors/tools/artifact_hashes.py`), scope, open gates | PROPOSED, not frozen |
| [LANDING_HANDOFF.md](LANDING_HANDOFF.md) | Landing order, landing statement, handoff per consumer | prepared, not in effect |

## Acknowledgements

An entry changes only when the named owner records it with an exact revision. An acknowledgement is not asked for again
while the content it names is unchanged.

| Consumer | Needs from C-ABI | Deliveries that use it | ACK | Changed after it |
|---|---|---|---|---|
| TV1 | ABI, events, manifest, `actionId` semantics, role lanes, decisions below | A-RPC | design accepted: DEC-P3-CABI-01 to 04, and on `7ab0304` [comment 7609425186](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189#issuecomment-7609425186). Not a formal human approval | after `7ab0304`: no contract, signing, ABI, schema or vector file |
| TV2 | Column types and bounds, enums, event keys, intent mapping, anchor obligation fields, D15 | B-FIN-SCHEMA, C-COMPARE inputs | [ACK](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7609099316) on `7ab0304`, persistence consumer only. Not an L3 review, not a D15 retention approval, not a freeze. Exact DDL and ACL are in [#215](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/215) | after `7ab0304`: no contract, signing, ABI, schema or vector file |
| TV3 | Source-owner confirmation for ND-01..ND-14 and TV3-owned XPH rows (S01, S12, S14, S17–S19, S27–S28) | C-ABI-derived normative content | [CONFIRMED](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7640403573) on #218 patch `246b5ee0041c3e192b2ef721a6f9766f74c1c82a`; source-owner scope only, not confirmation of other owners' rows, freeze, L3 review or runtime approval | the 34 normative rows and 1/19/14 split remain unchanged; no ABI/signing/manifest/vector bytes changed |
| TV4 | Base unit, amount constraints, vectors, quote fields, provider reference and version | D-PRICE, D-QUOTE; separate S20–S21 D-LIST API impact | [ACK_WITH_ACTIONS](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7585022498) remains scoped to unchanged pricing inputs in `UNITS_AND_AMOUNT.md` at `1e32efd`. S20–S21 D-LIST API impact remains **ACK_PENDING**; requested on exact #218 candidate `cc6a5f85e20ee5d307cd41d2236f14333b5bf4c6` in [comment 7656512549](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7656512549) | no later change to the named pricing input file |
| TV5 | Quote fields, wallet proof, allowance flow, escrow states and errors, deadlines | E-INTENT, E-JOB, E-UI | [ACK_WITH_ACTIONS](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7584048133) on `d0df70c`, scoped to `UNITS_AND_AMOUNT.md` §§5.1-5.2, 6-7 and `SIGNING.md` §§1.1-1.5, 2.1-2.3, 4-5; plus exact-revision S22 XPH [ACK_WITH_ACTIONS](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7629405777) on #218 `0aef20a` / #198 `185630e` (eight-field Quote, durable one-to-one `escrowId`/`intent_id`, finalized `BOUND` before admission, exact allowance then `fund`, legacy Jobs unchanged). The XPH ACK does not define DTOs, error codes or durable B-ADMIT behavior and is not a freeze or runtime approval. | `UNITS_AND_AMOUNT.md` unchanged; in `SIGNING.md` only §3.1 and §7 changed, so the named sections remain unchanged |

After `7ab0304` the only changes under `c-abi/` are this file and three new ones: `FREEZE_RECORD.md`,
`LANDING_HANDOFF.md` and `vectors/tools/artifact_hashes.py`.

A-RPC (TV1) and the reconciliation of [#213](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/213) (Agent B) use the manifest vectors with 87 cases and
`E_FAUCET_ZERO`. The ABI is unchanged and is not rebuilt.

## Decisions and blockers

| ID | Subject | State | What it says, and what is still needed |
|---|---|---|---|
| CABI-B1 | Early D-PRICE preparation | DECIDED; scoped G3 granted (DEC-P3-G3-DPRICE-01, in [DEC-P3-CABI-02](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7587544882)) | Only a pure integer pricing function with isolated vectors and tests, in the three files named there, against `UNITS_AND_AMOUNT.md` at `1e32efd9718a7b8f572241c737e62ee5599d7402`. No quote signing, database schema, live pricing cutover or funding. TV4 re-ACKs on a relevant change. C-ABI stays a landing predecessor of D-PRICE. |
| CABI-B2 | Release parameters | DECIDED (DEC-P3-CABI-01) | FXTC 18 decimals, cap 1,000,000, faucet 100 FXTC per claim and 24 h cooldown are design targets, read from the manifest. Daily cap, quote and admission lifetimes, wallet challenge lifetime, `MAX_QUOTE_TTL` and admin delay stay PENDING_PARAMS. No release value, address or key is approved. Explicit disposable test values are allowed in isolated fixtures only. |
| CABI-B3 | `MAX_QUOTE_TTL` | DECIDED (DEC-P3-CABI-01) | Immutable and positive, checked at `fund` by subtraction. It bounds only the remaining lock time of an unbound deposit ([UNITS_AND_AMOUNT.md](UNITS_AND_AMOUNT.md) section 6). |
| CABI-B4 | Payer authorization | DECIDED (DEC-P3-CABI-01) | Exact allowance, then `fund`, no permit. TV5 ACK required. |
| CABI-B5 | Content on chain; D15 | DECIDED (DEC-P3-CABI-01) for the chain; D15-01 to D15-05 accepted (DEC-P3-CABI-03); retention PENDING_PARAMS | On chain only the necessary public addresses, amounts, opaque random IDs, expiry, role and event fields and commitments. D15-01 to D15-05 are accepted for fields, semantics and direction of access ([DEC-P3-CABI-03](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7593063902), [SIGNING.md](SIGNING.md) section 7). The retention horizon, how long a tombstone is kept and backup coverage are still PENDING_PARAMS. |
| CABI-B6 | Freeze conditions | DECIDED (DEC-P3-CABI-01): all kept | Normative synchronization, applicable G1 to G3 gates, ACK of each affected owner and independent L3 reviews. The freeze is not reached; the state of each gate is in [FREEZE_RECORD.md](FREEZE_RECORD.md) section 3. |
| CABI-B7 | Intent ID in the quote | DECIDED (DEC-P3-CABI-01) | `escrowId` is the only on-chain identifier of the intent; the eight-field `Quote` is unchanged ([SIGNING.md](SIGNING.md) section 1.4). |

The decisions on the questions that [CONTRACTS.md](CONTRACTS.md) section 9 and
[ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md) section 7 had left open are recorded in those sections.

## Review findings of DEC-P3-CABI-01 and DEC-P3-CABI-02

| ID | Finding | State | Where |
|---|---|---|---|
| R198-01 | Manifest schema and semantic validator (blocks freeze) | remediation accepted (DEC-P3-CABI-02) subject to R198-07 and R198-08; the runtime validator (A-RPC) is not written | [MANIFEST_SEMANTICS.md](MANIFEST_SEMANTICS.md), [manifest.schema.json](manifest.schema.json), [vectors/manifest_negative.json](vectors/manifest_negative.json) |
| R198-02 | Binding an action ID to function, target and payload (blocks freeze) | design direction accepted (DEC-P3-CABI-02) | [CONTRACTS.md](CONTRACTS.md) section 10, [SIGNING.md](SIGNING.md) section 8, [vectors/action_digest.json](vectors/action_digest.json) |
| R198-03 | Quote signer rotation and regrant (blocks freeze) | design direction accepted, on-chain guard included (DEC-02A) | [SIGNING.md](SIGNING.md) section 1.5, [CONTRACTS.md](CONTRACTS.md) section 5.5, [ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md) section 5.1 |
| R198-04 | Wallet rebind and anchor binding (blocks the affected contract slice) | design direction accepted (DEC-P3-CABI-02); D15 accepted (DEC-P3-CABI-03), retention PENDING_PARAMS | [SIGNING.md](SIGNING.md) sections 2.3 and 3.1, [vectors/README.md](vectors/README.md) |
| R198-05 | Exact ABI JSON, getters and safe exits (blocks freeze) | remediation accepted (DEC-P3-CABI-02) subject to R198-06; no implementation, so no behaviour is shown | [abi/](abi/README.md), [CONTRACTS.md](CONTRACTS.md) section 11 |
| R198-06 | One canonical ABI hash for declarations and implementations; constructor pinned separately | ADDRESSED, waiting for review; compared on a sample, no implementation of the four contracts exists | [abi/README.md](abi/README.md), [abi/tools/compare/](abi/tools/compare/cases.json) |
| R198-07 | Original provenance of a reused token versus current governance | ADDRESSED, waiting for review; no chain was read | [MANIFEST_SEMANTICS.md](MANIFEST_SEMANTICS.md) section 5 |
| R198-08 | Placeholder, Anvil verification-only and release manifests | ADDRESSED, waiting for review; no Anvil deployment was made or verified | [MANIFEST_SEMANTICS.md](MANIFEST_SEMANTICS.md) section 1 |
| R198-09 | Faucet claim reconciliation | ADDRESSED, waiting for review; behaviour not tested | [ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md) section 6, [CONTRACTS.md](CONTRACTS.md) section 10.3 |
