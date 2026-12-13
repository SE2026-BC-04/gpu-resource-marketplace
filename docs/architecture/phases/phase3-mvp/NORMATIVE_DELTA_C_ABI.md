# Phase 3 normative delta: C-ABI (CABI-B6)

Status: **TV1_AUTHORITY_APPROVED. Landed on main by #218; effectiveness remains conditional on section 9.** Owner: TV3. Review class: L3. Date: 2026-12-11. Governance decision: [DEC-P3-GOVERNANCE-AUTHORITY-01][TV1-GOVERNANCE], comment 7624933167.
Post-merge source check: current `main` is `53eaa54fd16515b221aa7379d172d3bec3feb0b3` (tree `04ebb6aa7d7b3ae117906f20f13351a67971c74e`). #218 overlay source HEAD `cc6a5f85e20ee5d307cd41d2236f14333b5bf4c6` (tree `5ffdd78a41384b3cf71899cf40d7646ace14184e`) landed at `679681ad7711e5de429c7dcb9c8d8220a1cf4ed7` before #198 source HEAD `fda5047c311d6fe30d6fd130f45959d771e5baa4` landed at main `53eaa54...`. The C-ABI file set and interface artifacts remain unchanged from the accepted source. Assignment: [TV1, #189 comment 7609425186][TV1-189], section 1.

This file is one central **normative overlay** for Phase 3, with a one-line pointer from each affected design document.
It records which documents the C-ABI decisions touch and when each one has to be synchronized. It is not a second
contract: it defines no function, field, type or value. The proposed interface is [`c-abi/`][c-abi] in #198, and the
[Phase 3 MVP plan](README.md) wins over it where they differ. **The overlay is not in effect before this file is on
`main`.** Until it is, every approved requirement, ADR and design applies as written, to every phase. Nothing here
authorizes code, a migration, a database grant, a deployment or a parameter value.

TV1 approved the overlay direction and the split by closing time in [DEC-P3-NORMATIVE-OVERLAY-01][TV1-OVERLAY].

## 0. Approval state

- CR-P3-BLOCKCHAIN-01 v0.2 remains a reference at unmerged [#95](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/95), text at `e1b7fa5`; it is not copied or merged here. Its historical `STAKEHOLDER_PENDING` label predates the authority decision below.
- **Project-owner decision: recorded.** [DEC-P3-GOVERNANCE-AUTHORITY-01][TV1-GOVERNANCE] approves Route B/test-chain scope, S12 stack, revised CR-D04 synchronization and the 1/19/14 classification within TV1's delegated Project Owner and Team Lead authority.
- Separate external stakeholder approval is not required within that authority. The decision does not replace independent technical reviews, affected-owner confirmations, CI, or runtime activation authorization.
- This is not an ABI freeze or landing authorization. No implementation, DDL, grants, keys, production parameter values, deployment or activation are authorized.
- The tables in sections 1 and 2 remain intact and `PROPOSED`; the authority decision itself synchronizes no affected document.

### 0.1 The overlay

**When it takes effect.** When this file is on `main` through the gates of section 9. The TV1 approval it needs is
recorded (section 5). The project-owner decision is recorded in section 5. Technical reviews, affected-owner confirmations and CI remain open in section 9.

**What it does then, in this order of precedence:**

1. **Phase 1 and Phase 2:** the approved baseline applies unchanged. The overlay never applies to it, legacy Jobs
   included.
2. **Phase 3, inside the approved change scope:** where an approved document excludes or contradicts something that
   scope allows, as listed in section 2, the overlay prevails on that point only.
3. **Phase 3, everything else:** the approved documents apply as written.
4. **Interface detail:** only the MVP plan and `c-abi/` hold it, the plan first. If this file differs from them or from a
   recorded decision, this file is wrong and is corrected.

**What it does not do.** It does not fill a MISSING row. A specification that does not affect the ABI is written into
its own document by the delivery that implements it (section 2.1), under change control, in the same pull request or
a linked prerequisite one; that delivery does not land without it. Once a document is synchronized, it states the rule
itself and the overlay no longer matters for that point. The overlay changes no invariant of section 4, closes no
parameter of section 3 and authorizes no implementation.

## 1. C-ABI decisions with an effect outside `c-abi/`

[DEC-P3-CABI-04][D04] accepts R198-01 to R198-09 and D15-01 to D15-05 at design level, with landing gates pending.

| ID | Decision | Where decided | Content |
|---|---|---|---|
| ND-01 | `escrowId` is the only on-chain intent ID | [DEC-01][D01] (CABI-B7) | A random non-zero `escrowId` is the sole on-chain identifier of an intent, mapped one-to-one and durably to the off-chain intent; no internal ID goes on chain ([SIGNING §1.4][SIGNING]). |
| ND-02 | Eight-field `Quote` | [DEC-01][D01] (CABI-B7) | The EIP-712 `Quote` is `escrowId`, `payer`, `payee`, `amount`, `expiresAt`, `providerRef`, `providerVersion`, `deploymentId`; an issued quote is never repriced ([UNITS §5.1][UNITS]). |
| ND-03 | Exact allowance, then `fund` | [DEC-01][D01] (CABI-B4) | The payer approves the exact amount and then calls `fund`; no EIP-2612 permit ([UNITS §7][UNITS]). |
| ND-04 | Money units | [DEC-01][D01] (CABI-B2), [DEC-02][D02] (D-PRICE scope) | Amounts are integer base units, canonical decimal strings in JSON, with 18 token decimals as a design target read from the manifest; the legacy `mock_price_per_hour` is not converted ([UNITS §2-4][UNITS]). |
| ND-05 | `MAX_QUOTE_TTL` | [DEC-01][D01] (CABI-B3) | An immutable positive bound checked only at `fund`; it limits the remaining lock time of an unbound deposit, not quote age or a `BOUND` escrow ([UNITS §6][UNITS]). |
| ND-06 | Action binding and deployment identity | [DEC-01][D01] (R198-02), [DEC-02][D02] (DEC-02B, DEC-02C) | Each relayed action stores an `actionDigest` bound to function, target, arguments and the immutable `deploymentId`, and is reconciled only with matching finalized event evidence ([CONTRACTS §10][CONTRACTS], [SIGNING §8][SIGNING]). |
| ND-07 | `NOT_APPLICABLE` outcome | [DEC-03][D03] (D15-02) | An action whose precondition can never hold again closes off chain as `NOT_APPLICABLE`, which is neither done nor a business success ([CONTRACTS §10.3][CONTRACTS]). |
| ND-08 | Action and attempt records, nonce lane | [DEC-03][D03] (D15-01) | One immutable action per intended effect with durable attempts persisted before send, and one unresolved nonce lane per chain and signer account; no RPC under a domain lock ([SIGNING §7][SIGNING]). |
| ND-09 | Replay tombstone | [DEC-03][D03] (D15-03) | After reconciliation and permitted deletion only a minimal identifier set remains, unique across restores and deployments; how long it is kept is not decided ([SIGNING §7][SIGNING]). |
| ND-10 | Salt behind its own database role | [DEC-03][D03] (D15-04) | Only the anchoring path reads the anchor `salt`, enforced by a dedicated database role or capability; no grant is given by the decision ([SIGNING §7][SIGNING]). |
| ND-11 | Faucet and registry reconciliation | [DEC-02][D02] (R198-09), [DEC-03][D03] (D15-05) | A faucet claim is reconciled by `actionDigestOf(claimId)` plus the finalized event, a reservation is not released by expiry alone, and registry actions follow the same rules ([ROLES §6][ROLES]). |
| ND-12 | Three manifest classes | [DEC-02][D02] (R198-07, R198-08), [DEC-04][D04] | A deployment manifest is `placeholder-fixture`, `anvil-verification` or `release`; a placeholder is never ready and mainnet is refused ([MANIFEST §1][MANIFEST]). |
| ND-13 | Retired quote signer | [DEC-02][D02] (DEC-02A) | An address that loses `QUOTE_SIGNER_ROLE` is never granted it again on that `JobEscrow`, and retired signers are never reused across deployments ([CONTRACTS §5.5][CONTRACTS]). |
| ND-14 | Wallet proof and rebind | [DEC-01][D01] (R198-04), accepted in [DEC-02][D02] | A rebind needs the account JWT, a fresh proof from the new wallet and an atomic binding-version check, with no old-wallet proof; admitted escrows keep their snapshot ([SIGNING §2][SIGNING]). |

## 2. Synchronization table

Finding: **CONFLICT** means the current text says something the delta contradicts. **MISSING** means the text does not
cover it. **N/A** means no change is needed, with the reason. Owners are proposed from the Phase 1 module ownership and
the MVP plan; an owner confirms by ACK. Test IDs are design IDs or test files that exist on `main`; they are the
existing oracles to preserve or revise. **No test was run for this delta. Every Phase 3 behavior in this table is
`NOT_RUN`.** Groups B01-B07 and R01-R14 come from the unmerged reference and are cited as **reference, not normative,
`NOT_RUN`**.

| # | Document and section | Says now | Finding | Phase 3 delta | Decision | Owner | Test ID | Status |
|---|---|---|---|---|---|---|---|---|
| S01 | [requirements.md](../../../requirements.md) §2.2, §4 BR-15, §5.4 UC-C03, §9 | Blockchain, smart contracts, valuable tokens and real payment are out of scope; a valid submit creates a `QUEUED` Job. | CONFLICT: test-chain contracts and funded admission are not allowed or traced. | Test credits and escrow on a test chain, wallet link, faucet; new Jobs need funded admission (ND-01 to ND-05, ND-14). Still no mainnet and no real value. | [CR][CR], [DEC-01][D01] | Stakeholder, TV1 | New requirement tests `NOT_RUN`; reference B01, B02, B03 `NOT_RUN` | PROPOSED |
| S02 | [functional-requirements.md](../../../functional-requirements.md) header, §2 FR-WR-02, FR-JL-01, §6 | No money or valuable token; a listing may show a simulated price; a valid Job is stored `QUEUED`; blockchain is excluded. | CONFLICT: exclusion and unfunded admission; no wallet, quote, funding or anchor requirement. | Amend FR-JL-01 for funded admission and add requirements for ND-01 to ND-04, ND-11, ND-14. New IDs need the change request. | [CR][CR], [DEC-01][D01] | Stakeholder, TV1; TV4 and TV5 consumers | Preserve `API-JOB-01..16`, `API-LIST-06..08`; delta `NOT_RUN`; reference B01, B02 `NOT_RUN` | PROPOSED |
| S03 | [non-functional-requirements.md](../../../non-functional-requirements.md) header, §2 NFR-P03, §4, §9 | No valuable tokens or payments; submit p95 <= 3 s returns a `QUEUED` Job; blockchain and token settlement are out of scope. | CONFLICT: exclusion; no key-separation, finality or reconciliation requirement. | Scope the exclusion to real value and mainnet; cover key roles, finalized reconciliation, salt access and chain latency reported separately (ND-06 to ND-13). | [CR][CR], [DEC-02][D02], [DEC-03][D03] | Stakeholder, TV1; TV3 security | Preserve `PER-01..06`, `SEC-01..09`; delta `NOT_RUN`; reference B05, B07, R12 `NOT_RUN` | PROPOSED |
| S04 | [project-vision-and-scope.md](../../../project-vision-and-scope.md) §3, §6, §7 BR-08 | No real payment or valuable token; blockchain, smart contracts and crypto rewards are out of scope; prices are illustrative. | CONFLICT: the exclusion covers the Phase 3 scope. | Replace the exclusion only for a test chain with valueless credits (ND-04). | [CR][CR] | Stakeholder, TV1 | N/A: scope statement, no oracle | PROPOSED |
| S05 | [ADR-001](../../decisions/ADR-001-modular-monolith.md) §2 item 7, §4 | The system stays a simulation; this decision introduces no financial settlement or blockchain; three processes. | CONFLICT: blockchain and escrow settlement are excluded from the recorded boundary. | Contracts and a relayer, indexer and anchor path with separate signer keys; the plan reuses existing processes with isolated boundaries (ND-08, ND-10). New or amended ADR. | [DEC-01][D01], [DEC-03][D03] | TV1 | Preserve `MODOWN-01..08`; delta `NOT_RUN`; reference B05 `NOT_RUN` | PROPOSED |
| S06 | [ADR-002](../../decisions/ADR-002-postgresql-access-boundaries.md) §2, §4 | API and Manager access PostgreSQL with distinct write ownership; the Simulator has no access. | MISSING: no capability for chain records or for the anchor salt. | A least-privilege role for anchoring; the result writer inserts the salt without reading it (ND-08, ND-10). The Simulator rule is unchanged. | [DEC-03][D03] | TV2; TV3 security | Preserve `backend/tests/test_phase2_role_grants_postgres.py`, `test_grants.py`; salt negative tests `NOT_RUN` | PROPOSED |
| S07 | [ADR-003](../../decisions/ADR-003-internal-communication.md) | Outbox/Inbox and authenticated internal HTTP between Manager, Simulator and API. | N/A: C-ABI does not change Manager-Simulator transport; chain actions are separate records (ND-08). | None. | [DEC-03][D03] | TV1 | N/A: `COM-01..08` unchanged | PROPOSED |
| S08 | [ADR-004](../../decisions/ADR-004-signed-result.md) §3 | Signed Result V1: 11 fields, RFC 8785, Ed25519, immutable signed bytes. | N/A: unchanged. The anchor commits to the exact accepted bytes ([SIGNING §3][SIGNING]). | None. | [DEC-01][D01] (R198-04) | TV3 | `WIRE-01..07`, `backend/tests/test_signed_v1_wire.py` unchanged; anchor vectors `NOT_RUN` | PROPOSED |
| S09 | [ADR-005](../../decisions/ADR-005-retry-timeout-internal-auth.md) | Dispatch retry, leases, deadlines and two service Bearer tokens. | N/A: relayer attempts and nonce lanes do not change dispatch retry or service tokens. | None. | [DEC-03][D03] | TV1 | N/A: `RT-01..14`, `AUTH-01..04` unchanged | PROPOSED |
| S10 | [ADR-006](../../decisions/ADR-006-dispute-retention.md) Decision, addenda | 23-day detail retention, OPEN-Dispute hold, settlement fence hold, Worker security hold, all independent. | MISSING: nothing on action records, signed transaction bytes, salt or tombstones. The existing rules do not conflict and stay. | Minimal tombstone and deletion after reconciliation; no new hold and no extension (ND-09). Horizon is PENDING_PARAMS. | [DEC-03][D03] | TV2; TV3 security | Preserve `DAT-06..08`, `backend/tests/test_job_purge_postgres.py`, `test_purge_hold_order_postgres.py`; delta `NOT_RUN`; reference B07 `NOT_RUN` | PROPOSED |
| S11 | [ADR-007](../../decisions/ADR-007-load-test-configuration.md) | The 736-VU benchmark profile. | N/A: C-ABI adds no workload; the funded campaign is a separate item of the plan (§7). | None. | [Plan](README.md) §7 | TV1 | N/A: `LDCFG-01..09` unchanged | PROPOSED |
| S12 | [ADR-008](../../decisions/ADR-008-technology-stack.md) §1, §3 | Do not add real billing or blockchain; the stack has no contract toolchain; five long-lived services. | CONFLICT: blockchain is excluded and Solidity, OpenZeppelin, Foundry and Anvil are absent. | Add the contract toolchain of the plan §1; Foundry runs in the existing CI pipeline. New or amended ADR (ND-06, ND-12). | [DEC-01][D01], [DEC-04][D04] | TV1; TV3 | Preserve `STACK-01..10`; contract checks `NOT_RUN` | PROPOSED |
| S13 | [DEC-P2-L2-SOURCE-SYNC-01](../../decisions/DEC-P2-L2-SOURCE-SYNC-01.md) | Phase 2 source reconciliation; the Manager has no oracle `SELECT`. | N/A: C-ABI grants no oracle or evidence access. | None. | [DEC-03][D03] | TV1, TV2 | N/A | PROPOSED |
| S14 | [Phase 2A](../phase2/Phase_2A_v0.9.md) P2A-DEC-04 | An optional EVM anchor integration may come in Phase 4. | CONFLICT: the plan puts anchoring in Phase 3 and makes Phase 4 deploy-only. | Supersede only the timing; the data-minimization and post-commit rules there stay. | [CR][CR], [Plan](README.md) §1 | TV1 | N/A: timing decision, no oracle | PROPOSED |
| S15 | [system-architecture.md](../../system-architecture.md) §1.1, §2.2 AD-13, §5.2, §12 | No valuable tokens, payment or blockchain (AD-13, critical constraint); write ownership has no chain records. | CONFLICT: AD-13 excludes the Phase 3 chain. | Hybrid authority: PostgreSQL for execution, finalized chain for escrow, registry and anchor; new trust roles and wallet link (ND-01, ND-06, ND-08, ND-14). | [CR][CR], [DEC-01][D01], [DEC-03][D03] | TV1 | Preserve `INT-01..08`, `REL-01..07`; delta `NOT_RUN`; reference B02, B05 `NOT_RUN` | PROPOSED |
| S16 | [quality-attributes.md](../../quality-attributes.md) QA-PER-01, QA-DAT-01, QA-OPS-01 | Workers edit a simulated price in load tests; smoke runs need no external settlement service and make no payment call (`OPS-03-CPU-ONLY`). | MISSING: no scenario for chain unavailability, reorganization or reconciliation. | New scenarios; a local test chain must not turn `OPS-03` into a real payment dependency (ND-07, ND-08). | [DEC-03][D03], [Plan](README.md) §7 | TV1; each module owner | Preserve `OPS-01..07`, `DAT-01..17`; new scenarios `NOT_RUN`; reference B05, R11 `NOT_RUN` | PROPOSED |
| S17 | [api-contract.md](../../../design/api-contract.md) §1.3 | Non-goals: no real payments, no new database tables. | CONFLICT: Phase 3 needs new persistence; test credits need a stated place. | Point to the Phase 3 decision; keep real payments excluded (ND-08). | [CR][CR], [DEC-03][D03] | TV1; TV5, TV2 | N/A: scope statement | PROPOSED |
| S18 | api-contract.md §2 | API surfaces: auth, listings, jobs, results, disputes, dashboards, internal dispatch and callback. | MISSING: no wallet, quote, funding intent, faucet or chain-status surface. | Add surfaces; routes, DTOs and error codes are open and not defined by C-ABI (ND-01, ND-02, ND-14). | [DEC-01][D01] | TV3 wallet and faucet, TV4 quote, TV5 intent | Preserve `API-COM-01..08`; new API tests `NOT_RUN` | PROPOSED |
| S19 | api-contract.md §4 | HS256 JWT, 900 s, preseeded single-role accounts. | MISSING: no wallet proof or rebind. The JWT rules do not change. | A wallet link added to a JWT account, not a login; binding version checked atomically (ND-14). | [DEC-01][D01], [DEC-02][D02] | TV3 | Preserve `API-AUTH-01..14`, `backend/tests/test_identity_auth_router.py`; wallet proof tests `NOT_RUN`; reference B01 `NOT_RUN` | PROPOSED |
| S20 | api-contract.md §7.3 | Listing DTO has `mock_price_per_hour`, a two-decimal string with no real payment. | MISSING: no base-unit price or price version. | Base-unit decimal strings next to the mock field, which is not converted (ND-04). | [DEC-01][D01], [DEC-02][D02] | TV4 | Preserve `API-LIST-01..05`, `backend/tests/listings/test_http_contract.py`; amount vectors `NOT_RUN` | PROPOSED |
| S21 | api-contract.md §7.6 | Create accepts four fields and rejects unknown ones. | MISSING: no way to set a base-unit price. | A versioned write field; compatibility is TV4's to design (ND-04). | [DEC-01][D01] | TV4 | Preserve `API-LIST-06..08`; delta `NOT_RUN` | PROPOSED |
| S22 | api-contract.md §8 | `POST /api/v1/jobs` takes exactly three fields and creates a `QUEUED` Job, with no payment. | CONFLICT: new Jobs need finalized `BOUND` escrow and no unfunded path (plan §2). | Quote, fund and bind before admission; legacy Jobs unchanged (ND-01 to ND-03, ND-05, ND-07). | [CR][CR], [DEC-01][D01], [DEC-03][D03] | TV5; TV4, TV2 | Preserve `API-JOB-01..16`, `backend/tests/test_jobs_submit_service.py`; funded admission `NOT_RUN`; reference B02, R03 `NOT_RUN` | PROPOSED |
| S23 | [database-design.md](../../../design/database-design.md) §2 | Exactly 18 approved tables. | CONFLICT: intent mapping, actions, attempts, anchor obligations and salt need new persistence. | New entities by TV2 through one migration lane; exact DDL is not set here (ND-01, ND-08 to ND-10). | [DEC-01][D01], [DEC-03][D03] | TV2 | Preserve `DBP-01..12`, `backend/tests/test_schema_metadata.py`; new schema tests `NOT_RUN` | PROPOSED |
| S24 | database-design.md §9.2 | Column specifications of the 18 tables; listing price is `numeric(12,2)` display data; Jobs have no funding link. | MISSING: no exact integer amount, wallet binding or funding discriminator. | Exact integer amounts with a check before any rounding column; wallet binding version; legacy rows classified without invented chain data (ND-04, ND-14). | [DEC-01][D01], [DEC-02][D02] | TV2; TV3, TV4, TV5 | Preserve `backend/tests/test_schema_constraints.py`; delta `NOT_RUN` | PROPOSED |
| S25 | database-design.md §11.1 | Lock order and transactions "using the approved 18 tables without adding tables". | CONFLICT: new tables and a nonce lane; `TX-SUBMIT` is the only admission path. | Lane and action transactions, persist before send, unknown COMMIT read back, no RPC under domain locks (ND-07, ND-08). Existing order unchanged. | [DEC-03][D03] | TV2; TV1 | Preserve `DBTX-01..18`, `backend/tests/test_listing_submit_concurrency_postgres.py`; new races `NOT_RUN`; reference B05 `NOT_RUN` | PROPOSED |
| S26 | [module-design.md](../../../design/module-design.md) §2, §3, §5, §7 | Three processes, six business modules, 18 tables; §7 says finance is not in the MVP. | CONFLICT: wallet, pricing, funding, relayer, indexer and anchor have no owner or port, and finance is excluded. | Add modules and ports with one policy owner each; Signed Result and scheduling ownership unchanged (ND-04, ND-06, ND-08, ND-10). | [DEC-01][D01], [DEC-03][D03] | TV1; each module owner | Preserve `MODOWN-01..08`; new boundary checks `NOT_RUN` | PROPOSED |
| S27 | [test-design.md](../../../design/test-design.md) §2, §5, §6, §7 | 21 FR, 18 tables, 100 API cases; the happy path has no funding step. | MISSING: no test ID for any C-ABI behavior. | Add IDs and oracles after the requirements change; until then reference groups only (ND-01 to ND-14). | [CR][CR], [DEC-04][D04] | TV1; TV3 for contract and vector tests | Existing IDs unchanged; B01-B07, R01-R14 reference, not normative, `NOT_RUN` | PROPOSED |
| S28 | [AGENTS.md](../../../../AGENTS.md) Scope, Code execution rules | Simulation-only MVP; a 19th table, new service or framework needs explicit permission; approved stack only. | MISSING: no rule for contract code, wallet keys or chain reconciliation. | Add the Phase 3 rules after approval. The permission gates stay (ND-08, ND-10, ND-13). | [CR][CR] | Project owner, TV1 | N/A: contributor rules | PROPOSED |
| S29 | [change-control.md](../../../development/change-control.md) §1, §4 | L3 needs a stakeholder decision; §4 lists protected invariants, including simulation-only scope and the ADR-008 stack. | N/A: this is the gate that applies to this delta. Whether §4 is reworded after approval is the owner's decision. | None here. | [CR][CR] | Project owner, TV1 | N/A: process document | PROPOSED |
| S30 | [Phase 3 MVP plan](README.md) §2, §4 | Opaque intent ID, integer base-unit price, FXTC targets, durable relayer, D15 decision still required. | N/A: no conflict found; `escrowId` is the intent ID (ND-01) and retention under D15 is still open. | None. The plan keeps precedence over `c-abi/`. | [DEC-01][D01], [DEC-03][D03] | TV1 | N/A: planning document | PROPOSED |
| S31 | [DEFINITION_OF_DONE.md](DEFINITION_OF_DONE.md), [handoff/TV3.md](handoff/TV3.md) | Delivery checklist and TV3 assignment, including wallet, faucet, escrow and anchor. | N/A: already consistent with the delta at checklist level. | None. | [DEC-04][D04] | TV1 | N/A: checklist | PROPOSED |
| S32 | [CONTRIBUTING.md](../../../../CONTRIBUTING.md), [team-contribution-rules.md](../../../development/team-contribution-rules.md), [interphase-change-control.md](../../../development/interphase-change-control.md) | Branch, review and cross-phase acknowledgement rules. | N/A: process only; section 7 below follows them. | None. | [TV1 #189][TV1-189] | TV1 | N/A: process documents | PROPOSED |
| S33 | [fr-nfr-consistency-and-architecture-readiness.md](../../../fr-nfr-consistency-and-architecture-readiness.md) | Readiness analysis of the FR and NFR v1.2 baseline, dated 2026-10-18. | N/A: dated analysis; revisit only if the requirements change. | None. | [CR][CR] | TV1 | N/A: analysis record | PROPOSED |
| S34 | [docs/devops/](../../../devops/COMPOSE_CI_CD_DESIGN.md) | Compose, CI and delivery design for the existing services. | N/A: this interface delta deploys nothing; chain operations belong to later deliveries of the plan (A-RPC, A-OPS, A-COMP). | None. | [Plan](README.md) §4 | TV1 | N/A: no deployment | PROPOSED |

Count: 34 rows; 13 CONFLICT, 10 MISSING, 11 N/A.

### 2.1 When each row has to be closed

- **BEFORE_FREEZE:** affects the ABI, or the overlay cannot cover it even once approved.
- **BEFORE_DELIVERY:** closed by the named implementation delivery before it lands.
- **BEFORE_RELEASE:** closed before release (A-RC). A row with no change is listed here and needs no edit; it is only
  part of the release consistency check.

A CONFLICT or MISSING finding is therefore not by itself a blocker of the C-ABI freeze.

| # | Class | Closes with | Reason |
|---|---|---|---|
| S01 | BEFORE_DELIVERY | C-TOKEN (TV3); text by TV1 and the stakeholder | The overlay lifts the exclusion for the approved scope; the requirement text is needed once chain code lands. Judgement call. |
| S02 | BEFORE_DELIVERY | B-ADMIT (TV2); text by TV1 | `FR-JL-01` changes only when funded admission is implemented; no ABI effect. |
| S03 | BEFORE_RELEASE | A-ACC, A-RC (TV1) | Quality targets are checked at acceptance; no ABI effect. Judgement call. |
| S04 | BEFORE_RELEASE | A-RC (TV1) | Scope narrative; the overlay covers the exclusion and no delivery builds from it. |
| S05 | BEFORE_DELIVERY | A-RELAY (TV1) | First delivery that adds a chain-facing runtime path; no ABI effect. |
| S06 | BEFORE_DELIVERY | B-FIN-SCHEMA (TV2) | The anchoring role is database design; the ABI never carries the salt. |
| S07 | BEFORE_RELEASE | none (no change) | Transport unchanged. |
| S08 | BEFORE_RELEASE | none (no change) | Signed bytes unchanged, so nothing in the ABI depends on an edit. |
| S09 | BEFORE_RELEASE | none (no change) | Retry and service tokens unchanged. |
| S10 | BEFORE_DELIVERY | B-FIN-SCHEMA (TV2) | Records with salt and signed bytes first exist there; retention is not in the ABI. |
| S11 | BEFORE_RELEASE | none (no change) | Benchmark profile unchanged. |
| S12 | BEFORE_FREEZE | TV1 (Project Owner and Team Lead) | DEC-P3-GOVERNANCE-AUTHORITY-01 explicitly approves the contract stack specified in the Phase 3 MVP plan within TV1's delegated authority; separate external stakeholder approval is not required. |
| S13 | BEFORE_RELEASE | none (no change) | No oracle or evidence access is granted. |
| S14 | BEFORE_DELIVERY | C-ANCHOR (TV3) | First Phase 3 anchoring code; the timing change is inside the approved scope. |
| S15 | BEFORE_DELIVERY | A-COMP (TV1) | Architecture text for the composed system; the overlay covers AD-13 until then. Judgement call. |
| S16 | BEFORE_RELEASE | A-ACC (TV1) | Scenarios are acceptance evidence; no ABI effect. |
| S17 | BEFORE_DELIVERY | C-WALLET (TV3) | First delivery that adds a Phase 3 API surface. |
| S18 | BEFORE_DELIVERY | C-WALLET (TV3), then C-FAUCET, D-QUOTE, E-INTENT for their own surfaces | Routes and DTOs are not part of the ABI. |
| S19 | BEFORE_DELIVERY | C-WALLET (TV3) | The signed wallet proof is fixed in `c-abi/`; the HTTP contract is the delivery's. |
| S20 | BEFORE_DELIVERY | D-LIST (TV4) | Listing price DTO; the ABI carries only the final amount. |
| S21 | BEFORE_DELIVERY | D-LIST (TV4) | Listing write field; no ABI effect. |
| S22 | BEFORE_DELIVERY | E-INTENT (TV5), with B-ADMIT (TV2) | Admission API; the escrow calls it relies on are already in `c-abi/`. |
| S23 | BEFORE_DELIVERY | B-FIN-SCHEMA (TV2) | New tables are decided and reviewed with the schema. |
| S24 | BEFORE_DELIVERY | B-FIN-SCHEMA (TV2) | Column types follow the ABI types, not the reverse. |
| S25 | BEFORE_DELIVERY | B-FIN-SCHEMA (TV2) | Lock and transaction recipes; no ABI effect. |
| S26 | BEFORE_DELIVERY | A-COMP (TV1) | Module ownership is needed when the parts are composed. Judgement call. |
| S27 | BEFORE_DELIVERY | C-TOKEN (TV3), then each delivery for its own IDs | Test IDs and oracles land with the code they test. |
| S28 | BEFORE_DELIVERY | C-TOKEN (TV3); text by TV1 | Contributor rules are needed once contract code lands. Judgement call. |
| S29 | BEFORE_RELEASE | none (no change) | The gate applies as written. |
| S30 | BEFORE_RELEASE | none (no change) | No conflict with `c-abi/` found. |
| S31 | BEFORE_RELEASE | none (no change) | Checklist already consistent. |
| S32 | BEFORE_RELEASE | none (no change) | Process documents. |
| S33 | BEFORE_RELEASE | none (no change) | Dated analysis. |
| S34 | BEFORE_RELEASE | none (no change) | Nothing is deployed by this delta. |

Count: **BEFORE_FREEZE 1** (S12), **BEFORE_DELIVERY 19**, **BEFORE_RELEASE 14** (3 with a finding, 11 with no
change).

To close S12 before the freeze, TV1's Project Owner/Team Lead decision in [DEC-P3-GOVERNANCE-AUTHORITY-01][TV1-GOVERNANCE]
approves the contract stack of the [plan](README.md) §1 (EVM, Solidity, OpenZeppelin, Foundry, Anvil and Sepolia)
within delegated authority; separate external stakeholder approval is not required. The text of ADR-008 itself can
then follow with C-TOKEN.

## 3. PENDING_PARAMS still open

This delta closes none of them. A candidate or fixture value is not an approved value.

| Open parameter | Note |
|---|---|
| Faucet daily cap | candidate only |
| Faucet claim lifetime | candidate only |
| `MAX_QUOTE_TTL` | must be positive; no value |
| Quote lifetime and admission lifetime | candidates only |
| Wallet challenge lifetime | candidate only |
| Admin delay | no value |
| Retention horizon, tombstone lifetime, backup coverage for unresolved obligations | needs stakeholder and normative approval |
| Price | no release price is set |
| Token name, token address, chain ID and `deploymentId` of a release | no release manifest exists |

FXTC supply cap 1,000,000, faucet amount 100 FXTC per claim and the 24 h cooldown are **design targets only**
([DEC-01][D01]), and so are the 18 token decimals.

An open parameter does not block the C-ABI freeze where it does not affect the interface. Release validation stays
fail-closed: a manifest offered for release is refused while any of its values is `PENDING_PARAMS`
([MANIFEST §1 and §3][MANIFEST]). Retention is not a manifest value: an affected function is not activated until it is
decided ([SIGNING §7][SIGNING]). [TV1 #189][TV1-189] states that #198 does not wait for retention parameter decisions
outside its design scope. TV3 recommended that none of the parameters above be required before the freeze
([#198 comment][TV3-Q]). TV1 decided that `PENDING_PARAMS` outside the interface do not block the C-ABI freeze and
that the fail-closed release and activation gates remain ([DEC-P3-NORMATIVE-OVERLAY-01][TV1-OVERLAY]).

## 4. Preserved invariants

- **Signed Result V1.** The 11 fields, version prefix, RFC 8785 JCS, Ed25519, immutable accepted bytes and retained
  verification key of ADR-004 do not change. An anchor records a commitment; it is not a verification.
- **Phase 2 safety.** FIFO and Listing-before-Job lock order, exactly-once terminal effects, V-OUT and the locked
  recheck, the settlement fence, the Worker security hold, no oracle `SELECT` for the Manager and the D05 hold stay as
  they are. Verifier unavailability is not a durable rejection.
- **Retention.** The 23-day Job detail rule, the separate audit TTL and the 7-day dispute filing window stay. The holds
  of ADR-006 (OPEN Dispute, unfinished settlement fence, held Worker) stay independent of each other. An action record
  or tombstone creates no new hold and no extension, and is no reason to keep or delete receipt evidence early.
- **Legacy Phase 1 and Phase 2 Jobs.** They are preserved under their own rules: no retroactive charge, escrow,
  settlement or mandatory anchor, and no invented chain evidence. No new unfunded path is opened for Phase 3 admission.

## 5. Project-owner decision on CR-P3-BLOCKCHAIN-01 v0.2

TV1's Project Owner and Team Lead authority decision is recorded at [DEC-P3-GOVERNANCE-AUTHORITY-01, #218 comment 7624933167][TV1-GOVERNANCE]. Within the delegated project scope, TV1 approves Route B, the S12 contract stack, the revised CR-D04 synchronization approach and the 1 BEFORE_FREEZE / 19 BEFORE_DELIVERY / 14 BEFORE_RELEASE classification.

Non-ABI detail remains owned by its delivery and must be synchronized in that delivery or a linked prerequisite before landing. The decision grants no blanket permission for new scope, DDL, grants, keys, deployment, production parameters or activation. #95 remains reference-only; no separate external stakeholder approval or CR-only PR is required within TV1's authority. This is not a C-ABI freeze or formal technical review.

### 5.1 Governance and approval boundary

CR-P3-BLOCKCHAIN-01 v0.2 contains a historical `STAKEHOLDER_PENDING` label because it predates the governance decision. TV1's [comment 7624933167][TV1-GOVERNANCE] establishes delegated Project Owner and Team Lead authority and resolves the separate external approval requirement for this scope.

That decision satisfies the project-owner scope decision gate only. Independent technical reviews, affected-owner confirmations, latest-main exact CI, C-ABI freeze and activation gates remain separate.

## 6. C-ABI freeze gate

These are **not** conditions of the C-ABI freeze:

- the A-RPC runtime manifest validator;
- the exact DDL and access rules of [#215](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/215);
- the contract implementation in [#211](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/211).

Recorded basis: TV1 states it in [DEC-P3-NORMATIVE-OVERLAY-01][TV1-OVERLAY]. Earlier, [DEC-02][D02] required no
Solidity, real RPC deployment validation or Foundry behavior test before a documentation-interface freeze, and
[TV1 #189][TV1-189] stated that #198 does not wait for the full #215 implementation or the #211 contract behavior.

**Needed before the freeze, from this record:**

| # | Condition | State |
|---|---|---|
| 1 | Project-owner approval of scope, stack and synchronization | Satisfied under TV1's delegated authority ([comment][TV1-GOVERNANCE]); no separate external approval is required. |
| 2 | Row S12, closed by that approval | Closed by TV1 ([comment][TV1-OVERLAY]). |
| 3 | This file on `main`, before #198 or together with it, which puts the overlay into effect | **Satisfied as a landing-order condition:** this file landed in #218 at `679681ad7711e5de429c7dcb9c8d8220a1cf4ed7`, before #198 at `53eaa54fd16515b221aa7379d172d3bec3feb0b3`. This does not by itself satisfy section 9 review/owner gates or freeze C-ABI. |

No other row of section 2 is a freeze condition. This section removes no other gate. A-RPC, #215 and #211 each keep
its own authorization, review and tests, and the freeze keeps the conditions of CABI-B6: normative synchronization
(met for the freeze by the three items above), applicable G1 to G3 gates, the ACK of each affected owner and independent
L3 reviews. An acknowledgement of unchanged content is not asked for again ([TV1][TV1-OVERLAY]: existing exact-content
ACKs remain valid where unchanged).

## 7. Inter-phase impact record

### Inter-Phase Impact Review — XPH-P3C-001

- Source phase / owner: Phase 3, C-ABI (P3C-01A) / TV3 (`giakhanh-hub`).
- Changed file(s), base SHA → target SHA: this file and a one-line pointer in ADR-001, ADR-002, ADR-006, ADR-008,
  system-architecture, quality-attributes, api-contract, database-design, module-design and test-design; base
  `b862f52be4cd0d1e9465f4dd6a267391226d0a10` → the head of the pull request that adds this file. Interface source:
  #198 at `40a29ab035540895744dc290b046c4c03d19b602`.
- Changed contract/assumption (before → after): before, simulation only, no blockchain or token, 18 tables, and a valid
  submit creates a `QUEUED` Job. Proposed after, the decisions ND-01 to ND-14 on a test chain with valueless credits.
  No binding text changes yet.
- Classification: **CONFIRMED_IMPACT** for database, API and ADR (S05, S06, S10, S12, S17 to S25).
  **POTENTIAL_IMPACT** for everything else with a CONFLICT or MISSING finding (requirements, vision, architecture,
  quality scenarios, module design, test design, Phase 2A timing, contributor rules).
- Affected phase(s), owner(s): GPU-001 foundation, shared architecture and CI / TV1 (`thangSy221105`); GPU-002
  database and Phase 2 persistence / TV2 (`TranVu2005`); GPU-003 identity, wallet link / TV3 (source);
  GPU-004 listings and pricing / TV4 (`VietNguyen865`); GPU-005 jobs and admission / TV5 (`NguyenDucThang-tb`).
- Impact: schema (new persistence and roles), API (new surfaces and changed admission), permissions (anchoring role),
  UI (wallet and funding), test (new oracles), migration (additive, legacy preserved), CI (contract toolchain).
- Required updates / responsible person / deadline: rows S01 to S34 with a CONFLICT or MISSING finding / the owner in
  that row / no date set; at the time section 2.1 gives.
- Verification: no product test run; Phase 3 oracles `NOT_RUN`.
- Source owner acknowledgement: TV3 (`giakhanh-hub`) owns and authored the source; a separate source-owner confirmation on this XPH record is not recorded and remains outstanding.
- Consumer owner acknowledgement(s):
  - TV1 (`thangSy221105`): coordination direction and Project Owner authority decision recorded in [comment 7613090846][TV1-OVERLAY] and [comment 7624933167][TV1-GOVERNANCE].
  - TV2 (`TranVu2005`): **confirmed** the database/persistence impact in [#218 comment 7626478537][TV2-XPH] for S06, S10, S23–S25 and the admission-persistence portion of S22. The earlier [#198 ACK][TV2-ACK] remains valid for its named C-ABI inputs. TV2 notes that legacy Job/funding-discriminator classification in S24 is B-ADMIT, not B-FIN-SCHEMA. Reuse this confirmation only while those rows remain unchanged.
  - TV3 (`giakhanh-hub`): source-owner confirmation at [#218 comment 7640403573](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7640403573), reviewed on patch `246b5ee0041c3e192b2ef721a6f9766f74c1c82a`. Scope: ND-01..ND-14 and TV3-owned rows S01, S12, S14, S17–S19, S27–S28 only; it confirms neither other owners' rows nor freeze, review or runtime approval.
  - TV4 (`VietNguyen865`): no XPH impact confirmation is recorded. [ACK_WITH_ACTIONS at #198 comment 7585022498][TV4-ACK] remains valid for unchanged `UNITS_AND_AMOUNT.md` pricing inputs; separate confirmation remains needed for the D-LIST API fields in S20–S21.
  - TV5 (`NguyenDucThang-tb`): [ACK_WITH_ACTIONS on the exact #218/#198 revisions](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7629405777) confirms the S22 funded-admission consumer semantics: the eight-field Quote, one-to-one `escrowId`/`intent_id` mapping, finalized `BOUND` before admission, exact allowance then `fund`, and unchanged legacy Jobs. It does not define HTTP DTOs, error codes or durable B-ADMIT behavior, and it is not freeze, implementation, storage or runtime approval. The earlier [ACK_WITH_ACTIONS at #198 comment 7584048133][TV5-ACK] remains valid for its narrower named sections.
- Leader coordination: TV1 (`thangSy221105`), recorded in [comment 7613090846][TV1-OVERLAY] and governed by [comment 7624933167][TV1-GOVERNANCE].
  - Gate status: **AWAITING_TV4_S20_S21_CONFIRMATION**. TV2 persistence, TV3 source-owner and TV5 S22 confirmations are recorded for their exact scopes above; the remaining affected-owner confirmation is TV4's D-LIST API impact in S20–S21. Silence is not consent.
- Linked change-control record (L2/L3): [CR-P3-BLOCKCHAIN-01 v0.2][CR], reference-only in unmerged #95. Route B and delegated scope approved by TV1 ([comment][TV1-GOVERNANCE]); a separate external stakeholder approval is not required.
 
Acknowledgements given on #198 cover the content of #198 that they name. They are not copied here as an
acknowledgement of this record.

## 8. Closing the synchronization

Closing the whole synchronization is separate from the freeze. It is closed when every CONFLICT and MISSING row is
resolved in its own document by its owner, at the time section 2.1 gives, with the change-control review of that pull
request.

Order: **satisfied**. This record landed through #218 merge `679681ad7711e5de429c7dcb9c8d8220a1cf4ed7` before #198 merge `53eaa54fd16515b221aa7379d172d3bec3feb0b3`. Landing does not freeze C-ABI or close the whole synchronization; every remaining CONFLICT/MISSING row still requires resolution by its owner.

## 9. Policy snapshot for #218/#198 landing (read 2026-12-11)

Read on 2026-12-11 at `main@b862f52be4cd0d1e9465f4dd6a267391226d0a10`. This records existing review policy; it changes none of it.

| Requirement | Source |
|---|---|
| L3: two independent human reviewers, each a GitHub `Approve` or an `Approved for merge` comment on the latest diff; the author neither reviews nor merges | [team-contribution-rules.md](../../../development/team-contribution-rules.md) line 38; [change-control.md](../../../development/change-control.md) lines 15 and 19; [CONTRIBUTING.md](../../../../CONTRIBUTING.md) line 14; [AGENTS.md](../../../../AGENTS.md) line 53 |
| A new commit invalidates earlier acceptance | team-contribution-rules.md line 38; change-control.md line 19 |
| L3: an explicit stakeholder or owner change decision, and updated SRS, ADR and acceptance plan, before any implementation | change-control.md line 15 and section 3 |
| TV1 Project Owner decision for the delegated scope | Recorded in [DEC-P3-GOVERNANCE-AUTHORITY-01][TV1-GOVERNANCE]; separate external approval not required |
| No merge with a missing confirmation, an unresolved blocking thread, a contradiction of an accepted design without its approved decision, or a relevant P0 test failed or not run without an accepted blocker | team-contribution-rules.md section 6, "Do not merge if any applies" |
| A changed API, database or ADR contract has synchronized documentation in the same pull request or a linked prerequisite one | team-contribution-rules.md line 124 |
| `CONFIRMED_IMPACT`: confirmation from the source owner and from each affected consumer owner before merge; silence is not consent | [interphase-change-control.md](../../../development/interphase-change-control.md) lines 15, 18 and 42 |
| Required status check `Required technical quality gate` (branch need not be up to date); required approving reviews 0; no code owner or last-push approval; enforced for administrators; no force push; no rulesets | GitHub branch protection of `main`, read through the API |

**TV1 direction on review policy at the time of this snapshot** ([DEC-P3-NORMATIVE-OVERLAY-01][TV1-OVERLAY]):

- The direction was to remove routine separate human-review rounds and repeated ACKs only after a separate policy pull request was approved and landed. At the 2026-12-11 snapshot, #220 had not yet landed. Substantive technical review, exact or compatible CI, risk-based confirmation by affected owners, change-control authority, no self-merge by authors and all enforced branch protection remained.
- At that snapshot, the existing two independent human L3 reviewers applied to #218; neither could be its author.
- The status check `Required technical quality gate` is what GitHub itself enforces. Reviews and acknowledgements are team policy.

For Phase 2, `DEC-PHASE2-REVIEW-POLICY-02` removed an extra routine L2 review
([Phase 2 acceptance](../../../development/handoffs/phase2/PHASE2_FINAL_ACCEPTANCE.md)); the [plan](README.md) §6 said
its applicability to Phase 3 was still to be confirmed at the time of this snapshot.

### 9.1 Post-merge reconciliation (verified 2026-12-13)

- #220 subsequently merged as main commit `77375ff27a23c8b206b2d91692ef34d3a546d535`. The later [DEC-P3-PARALLEL-EXECUTION-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189#issuecomment-7657516984) says #220 applies only under section 11.1 when its conditions are met; it is not a retroactive cure for a review gate and is not blanket review authorization. No central transition decision naming #218/#198 as covered by the changed policy is recorded here. Therefore this file does not mark their L3 review gate waived or satisfied by the #220 merge alone.
- GitHub review submissions are empty on #198 and #218, and their PR discussion streams contain no `Approved for merge` comment. No independent L3 approval evidence is claimed.
- #218 merged before #198 as recorded above. Exact-main Full CI [run 49008220014](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/49008220014) passed on main `53eaa54fd16515b221aa7379d172d3bec3feb0b3`; the canonical artifact hash check reported `files=36 recorded=36 different=0`.
- TV2 persistence, TV3 source-owner and TV5 S22 scopes are recorded in section 7. TV4 S20–S21 D-LIST API confirmation remains ACK_PENDING.
- The overlay is on main and the landing-order condition is met. Neither fact closes every row of the whole synchronization, satisfies every section 9 gate, nor freezes C-ABI.


[TV1-189]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189#issuecomment-7609425186
[TV1-PARALLEL]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189#issuecomment-7657516984
[D01]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7579484558
[D02]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7587544882
[D03]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7593063902
[D04]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7607125649
[TV3-Q]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7612631265
[TV1-OVERLAY]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7613090846
[TV1-GOVERNANCE]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7624933167
[TV2-ACK]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7609099316
[TV2-XPH]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/218#issuecomment-7626478537
[TV4-ACK]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7585022498
[TV5-ACK]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7584048133
[CR-752]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/752aa307357312ae92324584cfef30d7e3f7c9e0/docs/development/change-requests/CR-P3-BLOCKCHAIN-01.md
[CR]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/e1b7fa5a7f85af28206119c5a7f3e97be3fc9ac6/docs/development/change-requests/CR-P3-BLOCKCHAIN-01.md
[c-abi]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/tree/40a29ab035540895744dc290b046c4c03d19b602/docs/architecture/phases/phase3-mvp/c-abi
[CONTRACTS]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/40a29ab035540895744dc290b046c4c03d19b602/docs/architecture/phases/phase3-mvp/c-abi/CONTRACTS.md
[SIGNING]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/40a29ab035540895744dc290b046c4c03d19b602/docs/architecture/phases/phase3-mvp/c-abi/SIGNING.md
[ROLES]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/40a29ab035540895744dc290b046c4c03d19b602/docs/architecture/phases/phase3-mvp/c-abi/ROLES_DEPLOYMENT.md
[UNITS]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/40a29ab035540895744dc290b046c4c03d19b602/docs/architecture/phases/phase3-mvp/c-abi/UNITS_AND_AMOUNT.md
[MANIFEST]: https://github.com/SE2026-BC-04/gpu-resource-marketplace/blob/40a29ab035540895744dc290b046c4c03d19b602/docs/architecture/phases/phase3-mvp/c-abi/MANIFEST_SEMANTICS.md
