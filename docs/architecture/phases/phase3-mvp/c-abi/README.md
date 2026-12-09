# C-ABI (P3C-01A): ABI and security contract

Status: **PROPOSED. Not frozen.** Owner: TV3. Review class: L3 (two independent human reviewers).
Baseline: `main@a2bf38ce2b7efc56d5bab4f6d927af2b9f3069cc`.
Assignment: [#189, TV1 comment](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189#issuecomment-7514587459) (preparation only).

These documents authorize no implementation, deployment, key provisioning or release parameter.
Candidate values are marked `PENDING_PARAMS`. No test of any contract behavior has been run.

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
| [manifest.schema.json](manifest.schema.json) | Deployment manifest schema (example in ROLES_DEPLOYMENT.md section 8) | PROPOSED, written |
| [vectors/anchor.json](vectors/anchor.json), [vectors/siwe.json](vectors/siwe.json) | Anchor commitment and wallet proof vectors | PROPOSED, written |
| `vectors/quote.json` | Quote vectors | not written |

## Acknowledgements

No acknowledgement has been given. An entry changes only when the named owner records it with an exact revision.

| Consumer | Needs from C-ABI | Deliveries that use it | ACK |
|---|---|---|---|
| TV1 | ABI, events, manifest, `actionId` semantics, role lanes, open decisions below | A-RPC | PENDING |
| TV2 | Column types and bounds, enums, event keys, anchor obligation fields | B-FIN-SCHEMA, C-COMPARE inputs | PENDING |
| TV4 | Base unit, amount constraints, vectors, quote fields, provider reference and version | D-PRICE, D-QUOTE | PENDING |
| TV5 | Quote fields, wallet proof, escrow states and errors, deadlines | E-INTENT, E-JOB, E-UI | PENDING |

## Blockers

| ID | Blocker | Needs |
|---|---|---|
| CABI-B1 | The MVP plan lists C-ABI as a hard predecessor of D-PRICE with no conditional preparation edge. These documents do not unlock D-PRICE code. | TV1 decision, TV4 ACK |
| CABI-B2 | Release parameters are not confirmed: token decimals, supply cap, faucet limits, quote and admission lifetimes, chain, addresses, `deploymentId`. | TV1 and affected owners |
| CABI-B3 | `MAX_QUOTE_TTL` is a TV3 proposal that is not in the reference. | TV1 decision |
| CABI-B4 | Payer authorization is assumed from the reference: approve the exact amount, then `fund`, no EIP-2612 permit. | TV1 confirmation, TV5 input |
| CABI-B5 | D15 (minimum retained fields, access and horizon) is not decided. | TV1, TV2, TV3 |
| CABI-B6 | Freeze needs the applicable G1 to G3 gates, normative synchronization (CR-D04 in the reference), consumer ACKs and two independent reviews. | all |
| CABI-B7 | The MVP plan names an opaque intent ID in the EIP-712 quote; the reference `Quote` has only `escrowId`. See [SIGNING.md](SIGNING.md) section 1.4. | TV1 decision |
