# TV3 final acceptance crosswalk (C-TOKEN, C-WALLET, C-FAUCET, C-ESCROW, C-ANCHOR, C-COMPARE, C-PREFLIGHT, C-ACC)

Agent-assisted TV3 note, not a human review. Documentation and evidence consolidation only (Delivery C-ACC, legacy C05C,
with the crosswalk parts of C01B/C02A/C03B, C03A, C02B, C02C/C02D/C04B/C04C, C03C/C03D, C04A, C05A/C05B). It changes no
source, test, migration, ABI, grant, signer, parameter or activation. No test suite, scanner, database, Foundry or Anvil
was run for this document. Nothing here is an acceptance, a landing approval or a G3/G4 decision.

**Revision W23 (2026-12-19).** Updated from base `898dcf69` to the aggregate head `ed92cb4b` (git log `898dcf69..HEAD`,
the reports W14..W22, and issue comments read with `gh`, read-only). New: section 1.0 (delta register), section 1.9 (TV1
decisions received), updated rows in 1.2, 1.3, 1.5, 1.6, 1.7, and updated risk, landing order and D1..D9 (4.1..4.3). The
original review note (section 3) and dependency/secret disposition (section 2) are unchanged except where marked.

## 0. Basis and how to read this

- Base `ed92cb4b` (head of the aggregate PR #338, `feat/tv3-phase3-final`, Draft) on branch `wip/tv3-w23-docs`; the
  first revision of this document was written on `898dcf69`. `origin/main` as known locally is `6f16290d`
  (unchanged since the first revision). The base differs from `origin/main` by 29 files, all part of #338 (builders
  `chain_relay/settle.py` and `publish.py`, the protected reader provider, deadline wrapper, configuration, wire,
  service and client, the faucet Anvil test, the PREFLIGHT Foundry test and fixture, the wallet adapter and its test,
  and the handoff documents). Nothing of it is on `origin/main`.
- Every path in the tables was checked with `git ls-files` on this tree. Paths marked `#338` exist here but not on
  `origin/main`.
- Status values. **LANDED**: the file is on `origin/main`. **implemented-on-#338**: the file exists only on the #338
  branch. **remaining**: no file found, or the file is a fake/in-memory stand-in, or the item is `NOT_RUN`.
- Test status is **PASS only where a recorded CI result exists that I read** with `gh` (read-only). Otherwise `NOT_RUN`.
  Recorded results used:
  - CI-MAIN: workflow `Compose CI/CD`, run `50354971542`, push to `main`, commit `6f16290d`, conclusion success. Jobs
    read: `Backend and PostgreSQL tests (1..4)`, `Contracts Foundry and disposable Anvil verification`,
    `Frontend tests, typecheck, and production build`, `Validate source, locks, and Compose`,
    `Required technical quality gate`, all success.
  - CI-338: run `50469498304` on the #338 head `898dcf69` (first revision's base). Same jobs, all pass, as listed by
    `gh pr checks 338`. Kept for the SETTLE rows only.
  - CI-338b: run `50503188997` (Compose CI/CD) on the current #338 head `ed92cb4b`. Read with `gh pr checks 338` on
    2026-12-19: `Backend and PostgreSQL tests (1..4)`, `Contracts Foundry and disposable Anvil verification`,
    `Frontend tests, typecheck, and production build`, `Simulator regression`, `Five-service Compose smoke and image
    build`, `SeaweedFS S3 compatibility (real backend)`, `Required technical quality gate`: all pass. This is the
    reported Fast CI (14 success, 5 skipped by design); it is not Full CI and not delivery acceptance.
  - **Author native** (labelled as such everywhere below): a result the TV3 author recorded in the W14..W22 reports
    on a disposable PostgreSQL 16 cluster with a test-only schema and roles, a disposable Anvil 1.10.1, or a local
    frontend run. It was not re-run by a second reviewer and is not CI.
  - What "PASS" means here: the CI **job** that executes the file succeeded. `backend-postgres` runs
    `pytest backend/tests tests -rs` in four shards. I did not read per-test results, JUnit artifacts (retention 7
    days) or skip lists, so a test skipped inside a passing job is not excluded. Per-test PASS is therefore `NOT_RUN`
    unless stated.
  - No result is claimed for any other commit. A CI job PASS does not show that an environment-gated test ran: the
    faucet Anvil test skips unless `GPU_MARKETPLACE_ANVIL_BINARY` is set, and `.github/workflows/ci-cd.yml` never sets
    it (0 matches), so that file is skipped in CI-338b and its CI status is `NOT_RUN`.

## 1. Crosswalk per delivery

### 1.0 Delta register since `898dcf69`

Every item exists only on #338 (`implemented-on-#338`), none on `origin/main`. **CI-338b** is the job-level conclusion
of run `50503188997` (per-test results not read); **author native** is described in section 0.

| Item (delivery, commit) | Evidence path | CI-338b | Author native | Remaining |
|---|---|---|---|---|
| PUBLISH action builder (C-ANCHOR, `c295cda5`, `d821215b`) | `backend/src/gpu_marketplace/chain_relay/publish.py`, `backend/tests/test_publish_action.py`, `docs/development/handoffs/phase3/TV3_C_PUBLISH_BUILDER.md`; vector AD-008 (selector `0x29f774be`) | job PASS | `test_publish_action.py` 58 PASS; with settle, bind and `tests/anchoring` 208 PASS; `forge test --match-contract ResultAnchor` 29 PASS | Anchor obligation persistence (TV2), commitment inputs at publish time, signer lane (D1, D3); AD-008 vector metadata still says "PROPOSED, not frozen" (TV1 to confirm) |
| PREFLIGHT calldata tests (C-PREFLIGHT, `a611188e`) | `contracts/test/PreflightSignedTxCalldata.t.sol`, `contracts/test/fixtures/signed-tx/positive_cases.json` (byte copy of the #294 vector), `C05B_TEST_MAP.md` | `Contracts Foundry...` job PASS | forge 1.10.1: 25 suites, 200 passed, 0 failed, 0 skipped (the new suite 10 passed); `check_abi`, `check_digests` ok | The fixture copy can drift from the `docs/` vector (not checked automatically); validator coverage R-2; static analysis; Anvil, relay, indexer |
| Wallet adapter (C-WALLET, `2169b525`) | `frontend/src/api/wallet.ts`, `frontend/src/api/wallet.test.ts`, `docs/development/handoffs/phase3/TV3_C_WALLET_ADAPTER.md` | `Frontend tests...` job PASS | `wallet.test.ts` 30/30, `npm test` 319/319, typecheck and build PASS; red-first not strictly followed (reported) | Browser run with a test wallet NOT_RUN; route mounting and activation (TV1); E02D wiring (TV5) |
| Reader pair version (C-COMPARE, `dde79dee`, `e968942f`) | `backend/src/gpu_marketplace/disputes/resolution_ports.py`, `backend/src/gpu_marketplace/repositories/protected_reader.py`, `backend/tests/disputes/test_protected_reader_postgres.py`, `test_protected_verdict.py` | job PASS; whether native cases ran against the CI disposable cluster not read | `tests/disputes` 187 PASS and `test_dispute_resolution_postgres.py` 85 PASS (W19, test-only schema); statements schema-qualified `public.` and the pair is the production contract (W22) | Real `signed_results.evidence_version` column and reader grants (TV2 `0031`), R291-03 |
| Reader service and Manager client, hard deadline (C-COMPARE, `26f64196`, `637a608d`, `70054ab0`) | `backend/src/gpu_marketplace/disputes/reader_config.py`, `reader_wire.py`, `reader_service.py`, `reader_client.py`, `backend/src/gpu_marketplace/repositories/protected_reader_deadline.py`, `backend/tests/disputes/test_reader_service.py`, `test_protected_reader_deadline.py`, `test_protected_reader_service_postgres.py`, `TV3_C_COMPARE_READER_CONTRACT.md` (section 12) | job PASS (same caveat) | `tests/disputes` 429 PASS (reader pg 65, native end-to-end 18, deadline 8, service, wire and client unit 210); mutation check: a no-op cancel makes both cancellation tests fail | TLS, private network and published-port isolation (in-process ASGI only), real 0031 schema and ACL, latency, N and saturation numbers, Compose and secret provisioning (TV5), activation |
| Reader parameters, deadline correction (this revision) | `docs/development/handoffs/phase3/TV3_C_COMPARE_READER_PARAMS.md` | not a test | not a test | Two connection acquisitions per verdict are now in the formula; all numbers PENDING_PARAMS; TV1 sets them after the measurements named in that document |
| Faucet Anvil round trip (C-FAUCET, `0633a95b`) | `backend/tests/faucet/test_faucet_anvil_native.py` | file skipped in CI (the Anvil variable is not set); CI status `NOT_RUN` | with Anvil 1.10.1 and PostgreSQL 16: file 9 PASS and 1 strict XFAIL; `tests/faucet` 216 PASS, 1 XFAIL; without the environment 10 SKIPPED | Manager composition and loop, Indexer (rows written by the test owner), pinned 100e18 amount, finality depth (Anvil latest stands for finalized), Sepolia |
| Finish caller proposal (C-FAUCET, `a8fde7bb`) | `docs/development/handoffs/phase3/TV3_C_FAUCET_FINISH_CALLER.md` | not a test | not a test | PROPOSED only, no code: TV1 decision on option A or B, schedule values, gas path owner, role checks, cap and lifetime source (D4, D6); TV2 read port for `RESERVED` claims |
| **Defect: BIGINT `mint_amount`** (owner TV2, not fixed) | `backend/src/gpu_marketplace/repositories/faucet.py:160` (`PostgresFaucetStore.__init__`) bounds `mint_amount` by `MAX_BIGINT` (about 9.22e18) while the pinned claim amount is 100e18 (the column and `FaucetLimits` allow uint256), so no store can be built for the pinned deployment | n/a | the Anvil test scales both faucet amounts by 1/100 (same 1:5 ratio); the pinned case is a strict XFAIL that fails loudly once the bound is fixed | One-line bound fix, TV2, with its own review, before any pinned-amount activation |

### 1.1 C-TOKEN (C01B, C02A, C03B), L3

| Acceptance requirement | Evidence (path / job) | Status | Test status |
|---|---|---|---|
| Pinned Foundry, solc, OpenZeppelin, local manifest | `contracts/foundry.toml` (solc 0.8.34, cancun), `contracts/foundry-toolchain.txt`, `contracts/package-lock.json` (`@openzeppelin/contracts` 5.6.1), CI step "Install the pinned Foundry release" in `.github/workflows/ci-cd.yml` | LANDED | PASS (CI-MAIN `Contracts Foundry...`, includes the archive SHA-256 check) |
| ComputeToken FXTC cap, roles, conservation (INV-01, INV-02) | `contracts/src/ComputeToken.sol`, `contracts/test/ComputeToken.t.sol`, `contracts/test/ComputeToken.invariant.t.sol` | LANDED | PASS (job `forge test`, CI-MAIN) |
| GPURegistry canonical provider identity and events | `contracts/src/GPURegistry.sol`, `contracts/test/GPURegistry.t.sol`, `contracts/test/GPURegistry.invariant.t.sol` | LANDED | PASS (job, CI-MAIN) |
| Frozen ABI, constructors and digest vectors match the frozen C-ABI | `contracts/tools/check_abi.mjs`, `contracts/tools/check_digests.mjs`, `contracts/test/fixtures/c-abi/*.json`, `contracts/test/ActionDigestVectors.t.sol`, `contracts/test/ActionDigestMutations.t.sol` | LANDED | PASS (CI steps "Check compiled ABI..." and "Recompute every action digest vector...", CI-MAIN) |
| Disposable Anvil check of the four contracts | `contracts/tools/verify_a02a_anvil.mjs`, `contracts/tools/verify_a02a_anvil.test.mjs`, `contracts/tools/owned_anvil.mjs` | LANDED | PASS (job, CI-MAIN). This is TV1 A-RPC evidence, not a TV3 deployment manifest. |
| Provider registration action builder REGISTER/UPDATE/DEACTIVATE/REACTIVATE and vectors | `backend/src/gpu_marketplace/providers/action.py`, `backend/tests/providers/test_provider_action.py`, `backend/tests/providers/test_provider_vectors.py`, `backend/tests/providers/vectors/provider_actions.json` | LANDED | PASS (job `backend-postgres`, CI-MAIN; per-test not read) |
| Provider service and TV2 store, read, quarantine | `backend/src/gpu_marketplace/providers/service.py`, `backend/migrations/versions/0025_provider_registrations.py`, `backend/migrations/versions/0029_provider_quarantine_guard.py`, `backend/tests/test_provider_service_store_native_postgres.py`, `backend/tests/test_provider_registrations_postgres.py`, `backend/tests/test_provider_quarantine_postgres.py` | LANDED, inert (not composed into the Manager entrypoint per TV1) | PASS (job, CI-MAIN; per-test not read) |
| Negative roles across the four contracts (INV-10) | `contracts/test/PreflightCrossContract.t.sol` | LANDED | PASS (job, CI-MAIN) |
| Static analysis of the contracts | `contracts/tools/static-analysis/` (Slither 0.11.6 lock, config, wrapper, 13 gate tests); `TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md`; not in `.github/workflows/` yet (TV5) | D9 approved (DEC-P3-CACC-STATIC-01); real pinned run done, gate FAIL: 11 unresolved High/Medium | ERROR/BLOCKED |
| Deployment manifest produced from the pinned bytecode | no `contracts/script/`; input TV1 must supply (D2) | remaining | NOT_RUN |
| Authoritative registration and recovery at runtime | none composed | remaining (TV1 A-COMP) | NOT_RUN |

### 1.2 C-WALLET (C03A), L2

| Acceptance requirement | Evidence | Status | Test status |
|---|---|---|---|
| Shared EOA challenge, link, rebind proof (EIP-4361-style V1, recovery) | `backend/src/gpu_marketplace/chain_accounts/siwe_v1.py`, `backend/src/gpu_marketplace/chain_accounts/recovery_adapter.py`, `backend/tests/chain_accounts/test_siwe_v1.py`, `docs/architecture/phases/phase3-mvp/c-abi/vectors/siwe.json` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| Single use, domain, chain, account, expiry; atomic consume, version, replay, ownership | `backend/src/gpu_marketplace/chain_accounts/wallet_service.py`, `backend/tests/chain_accounts/test_wallet_service.py`, `backend/tests/test_wallet_service_postgres.py`, `backend/tests/test_wallet_store_postgres.py`, `backend/migrations/versions/0021_wallet_binding_schema.py` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| HTTP transport and router, limiter | `backend/src/gpu_marketplace/chain_accounts/wallet_router.py`, `wallet_transport.py`, `wallet_limiter.py` (same directory), `backend/tests/chain_accounts/test_wallet_router.py`, `test_wallet_transport.py`, `test_wallet_limiter.py`, `backend/tests/test_wallet_router_postgres.py` | LANDED, not mounted (TV1 A-COMP) | PASS (job, CI-MAIN; per-test not read) |
| Frontend adapter (injected EIP-1193 provider) | `frontend/src/api/wallet.ts`, `frontend/src/api/wallet.test.ts`, `docs/development/handoffs/phase3/TV3_C_WALLET_ADAPTER.md` (`window.ethereum` stays in the UI; EIP-6963 left to E02D) | implemented-on-#338 | PASS (CI-338b job `Frontend tests...`, per-test not read; author native: `wallet.test.ts` 30/30, `npm test` 319/319, typecheck and build). Browser run with a test wallet: NOT_RUN. Test bodies are built from the DTO types and the `siwe_v1` layout, not captured from a live server. |
| Wallet identity against registry payee | none (C05B_TEST_MAP NOT_RUN) | remaining | NOT_RUN |
| Domain, URI, statement, body limit, limiter numbers | PENDING_PARAMS | remaining (D5) | NOT_RUN |

### 1.3 C-FAUCET (C02B), L3

| Acceptance requirement | Evidence | Status | Test status |
|---|---|---|---|
| Eligibility, cooldown, cap, replay | `backend/src/gpu_marketplace/faucet/eligibility.py`, `backend/src/gpu_marketplace/faucet/service.py`, `backend/tests/faucet/test_eligibility.py`, `backend/tests/faucet/test_service.py` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| Action persistence (reserve and enqueue atomic) | `backend/src/gpu_marketplace/repositories/faucet.py`, `backend/migrations/versions/0030_c_faucet_store.py`, `backend/tests/test_faucet_store_postgres.py`, `backend/tests/test_faucet_store_migration_postgres.py`, `backend/tests/test_faucet_service_store_native_postgres.py` | LANDED (TV2 store) | PASS (job, CI-MAIN; per-test not read) |
| Claim finish over `FaucetStore.finish_claim` | `backend/src/gpu_marketplace/faucet/finish.py`, `backend/tests/faucet/test_finish.py` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| Only FAUCET_MINTER mints (contract level) | `contracts/test/PreflightCrossContract.t.sol` | LANDED | PASS (job, CI-MAIN) |
| Which Manager process calls `finish`, retry schedule for `STILL_OPEN` | proposal only: `docs/development/handoffs/phase3/TV3_C_FAUCET_FINISH_CALLER.md` (option A, tail of the RELAYER cycle, proposed; option B, a new group; all numbers PENDING_PARAMS; no code). TV1 has not chosen. | remaining (D6; proposal on #338) | NOT_RUN |
| Anvil mint round trip (reserve, relay, `mintClaim`, finish) | `backend/tests/faucet/test_faucet_anvil_native.py` (replay, cooldown race, cap race, FAUCET_MINTER-only, lost send answer, unsent attempt, lost finish commit, `STILL_OPEN`); FS-15/16 in `docs/architecture/phases/phase3-mvp/handoff/TV3.md` were NOT_RUN before this file | implemented-on-#338 | CI: NOT_RUN (the file skips without `GPU_MARKETPLACE_ANVIL_BINARY`, which the workflow does not set). Author native: 9 PASS and 1 strict XFAIL with Anvil 1.10.1 and PostgreSQL 16, amounts scaled by 1/100. Not covered: Manager composition and loop, Indexer, pinned 100e18, finality, Sepolia. |
| Pinned claim amount (100e18) accepted by `PostgresFaucetStore` | `backend/src/gpu_marketplace/repositories/faucet.py:160` bounds `mint_amount` by BIGINT; strict XFAIL `test_0` in the Anvil test | remaining (defect, owner TV2, not fixed) | NOT_RUN (the XFAIL is the recorded failure, author native) |
| `RESERVED` claim list for the finish sweep | `FaucetStore` has no such read port (`TV3_C_FAUCET_FINISH_CALLER.md` section 3.1) | remaining (TV2 port decision) | NOT_RUN |
| Separate gas path | declared outside C-FAUCET (decision D2 of DEC-P3-CFAUCET-SERVICE-01 in `handoff/TV3.md`); no owner; no code; the finish-caller proposal (section 9) asks TV1 to name an owner | remaining (D4) | NOT_RUN |
| HTTP route for a claim; runtime role isolation of the FAUCET_MINTER key | none | remaining | NOT_RUN |
| Daily cap, lifetime | PENDING_PARAMS | remaining (D5, D6) | NOT_RUN |

### 1.4 C-ESCROW (C02C, C02D, C04B, C04C), L3

| Acceptance requirement | Evidence | Status | Test status |
|---|---|---|---|
| EIP-712 fund, bind, reclaim, settle, pause | `contracts/src/JobEscrow.sol`, `contracts/test/JobEscrow.t.sol`, `contracts/test/JobEscrowVectors.t.sol` (quote cases Q-001..Q-022) | LANDED | PASS (job, CI-MAIN) |
| Payout/refund conservation, one terminal state (INV-03..INV-08) | `contracts/test/JobEscrow.invariant.t.sol` | LANDED | PASS (job, CI-MAIN) |
| Safe exits, no arbitrary withdrawal, drain order on chain | `contracts/test/JobEscrowDrain.t.sol`, `contracts/test/PreflightCrossContract.t.sol` | LANDED | PASS (job, CI-MAIN) |
| BIND action builder and digest | `backend/src/gpu_marketplace/chain_relay/bind.py`, `backend/tests/test_bind_action.py` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| SETTLE action builder (PAY, REFUND), `SettleActionFactory` | `backend/src/gpu_marketplace/chain_relay/settle.py`, `backend/tests/test_settle_action.py`, `docs/development/handoffs/phase3/TV3_C_SETTLE_BUILDER.md` | implemented-on-#338 | PASS at job level for CI-338 (`Backend and PostgreSQL tests (1..4)` on `898dcf69`); the shard that ran the file and its test count were not read. TV1 recorded no landing approval (DEC-P3-FINAL-DEPENDENCIES-01 section 4). |
| Settlement policy, port, TV2 adapter, obligation | `backend/src/gpu_marketplace/settlement/policy.py`, `backend/src/gpu_marketplace/settlement/ports.py`, `backend/src/gpu_marketplace/repositories/settlement.py`, `backend/migrations/versions/0027_settlement_obligation.py`, `backend/tests/settlement/test_settlement_policy.py`, `backend/tests/test_settlement_store_postgres.py` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| Admission and quote consumers | `backend/src/gpu_marketplace/escrow_intents/admission.py`, `quote_consumer.py`, `quote_signing.py` (same directory), `backend/tests/escrow_intents/test_quote_consumer.py`, `backend/tests/escrow_intents/test_admission_consumer.py` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| "Late abort" | the contract has no abort function; a no-Job abort would be `settle` with REFUND | remaining (D8; wording unconfirmed) | NOT_RUN |
| Payer-side `fund` calldata and quote-to-EIP-712 consumer for the wallet | none outside tests | remaining | NOT_RUN |
| Conservation across fund, bind, settle on real PostgreSQL plus Anvil | none | remaining | NOT_RUN |
| Governance, pause authority, quote signer custody, rotation | PENDING / undecided | remaining (D1, D3) | NOT_RUN |
| Static analysis | see `TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md`; 11 unresolved High/Medium | D9 approved; run done, gate FAIL | ERROR/BLOCKED |

### 1.5 C-ANCHOR (C03C, C03D), L3

| Acceptance requirement | Evidence | Status | Test status |
|---|---|---|---|
| Exact V1 commitment and golden encoding | `backend/src/gpu_marketplace/anchoring/commitment_v1.py`, `backend/tests/anchoring/test_commitment_v1.py`, `docs/architecture/phases/phase3-mvp/c-abi/vectors/anchor.json` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| ResultAnchor immutable binding, duplicate handling (INV-09) | `contracts/src/ResultAnchor.sol`, `contracts/test/ResultAnchor.t.sol`, `contracts/test/ResultAnchor.invariant.t.sol` | LANDED | PASS (job, CI-MAIN) |
| Separate action kind and role | `ActionKind.PUBLISH`, `ANCHOR_PUBLISHER` in `backend/src/gpu_marketplace/chain_relay/ports.py` and `relay.py`; anchoring independent of settlement in `contracts/test/PreflightCrossContract.t.sol` | LANDED | PASS (job, CI-MAIN) |
| Anchor obligation decision (pure) | `settlement/policy.py` (`anchor_obligation_required`) | LANDED | PASS (job, CI-MAIN; per-test not read) |
| `PUBLISH` action builder and digest vectors | `backend/src/gpu_marketplace/chain_relay/publish.py` (`publish_action_digest`, `publish_action`), `backend/tests/test_publish_action.py`, `docs/development/handoffs/phase3/TV3_C_PUBLISH_BUILDER.md`; vector AD-008 and negatives AD-N038..N043 run through the real `ResultAnchor` in `ResultAnchorVectorsTest` | implemented-on-#338 | PASS (CI-338b jobs `Backend and PostgreSQL tests (1..4)` and `Contracts Foundry...`, per-test not read; author native: 58 PASS, 208 PASS with settle, bind and `tests/anchoring`, `forge test --match-contract ResultAnchor` 29 PASS). AD-008 metadata still reads "PROPOSED, not frozen": TV1 to confirm. |
| Anchor obligation persistence separate from settlement | none; `backend/migrations/versions/0027_settlement_obligation.py` has no anchor reference (audit reading) | remaining (TV2) | NOT_RUN |
| Source of commitment inputs at publish time; separate signer or lane | none; custody pending | remaining (D1, D3) | NOT_RUN |
| Publish and readback on Anvil; no raw receipt or internal id in calldata or events | none | remaining | NOT_RUN |

### 1.6 C-COMPARE (C04A), L2

| Acceptance requirement | Evidence | Status | Test status |
|---|---|---|---|
| Narrow comparison rule `c04a-1`, ports, fail-closed default provider | `backend/src/gpu_marketplace/disputes/comparison.py`, `comparison_ports.py`, `resolution_ports.py`, `verdict_provider.py` (same directory), `backend/tests/disputes/test_comparison.py`, `test_protected_verdict.py`, `test_verdict_provider.py` | LANDED (in-memory inputs only) | PASS (job, CI-MAIN; per-test not read) |
| Handoff and authority seam | `docs/development/handoffs/phase3/TV3_C_COMPARE_SEAM.md` | LANDED | not a test |
| Protected reader provider with isolation tests, pair evidence version, schema-qualified statements | `backend/src/gpu_marketplace/repositories/protected_reader.py` (`ACQUISITIONS_PER_VERDICT = 2`), `backend/src/gpu_marketplace/disputes/resolution_ports.py`, `backend/tests/disputes/test_protected_reader_postgres.py` | implemented-on-#338 | PASS at job level for CI-338b; whether the native cases ran against a real protected-reader role was not read, and the test-only schema is not the real one. Author native: `tests/disputes` 429 PASS on the test-only schema and roles. The pair is the production contract (DEC-P3-CCOMPARE-READER-G3-02); a single version is compatibility and test-only. Remaining: no `evidence_version` column or reader role in `backend/migrations`; SQL/ACL stays G3 HOLD except the two scoped grants of section 1.9. |
| Isolated Protected Evidence Reader service, Manager client, typed budget, hard deadline with cancellation | `backend/src/gpu_marketplace/disputes/reader_service.py`, `reader_client.py`, `reader_wire.py`, `reader_config.py`, `backend/src/gpu_marketplace/repositories/protected_reader_deadline.py`, tests `test_reader_service.py`, `test_protected_reader_deadline.py`, `test_protected_reader_service_postgres.py`, contract `TV3_C_COMPARE_READER_CONTRACT.md` section 12 | implemented-on-#338 (no caller, no listener, no Compose unit) | PASS at job level for CI-338b; author native as above (mutation check included). NOT_RUN: TLS, private network and published-port isolation, real 0031, latency, N and saturation numbers, Compose and secrets (TV5), activation. All numbers are PENDING_PARAMS; the deadline formula is corrected in `TV3_C_COMPARE_READER_PARAMS.md` section 1.1 (two connection acquisitions per verdict). |
| Real protected source, reader role, `evidence_version`, resolver lock-time recheck | TV2 migration `0031` proposal not on main or here | remaining (TV2, G3) | NOT_RUN |
| Original receipt immutable (`signed_results` BEFORE UPDATE guard) | design selected by TV1 (Q3), no DDL | remaining (TV2, G3) | NOT_RUN |
| R291-03 against real PostgreSQL, ACL negative (Manager and API cannot read reference or seed), resolve vs evidence-change race | none | remaining | NOT_RUN |

### 1.7 C-PREFLIGHT (C05A, C05B), L1*

| Acceptance requirement | Evidence | Status | Test status |
|---|---|---|---|
| Signed-transaction vectors (8 kinds, N-01..N-23, 313 negative cases) | `docs/architecture/phases/phase3-mvp/c-preflight/signed-tx-vectors/positive_cases.json`, `negative_cases.json`, `action_map.json`, `README.md` | LANDED | not a test |
| Vector consistency against ABI and `ActionKind` | `backend/tests/test_signed_tx_vectors_consistency.py` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| Vectors against the manifest-bound validator | `backend/tests/test_relay_manifest_binding.py` (see section 3: one representative case per N, not all 313) | LANDED | PASS (job, CI-MAIN; per-test not read) |
| Cross-contract negative roles, pause scope, exits, redeploy isolation | `contracts/test/PreflightCrossContract.t.sol`, `contracts/test/JobEscrowDrain.t.sol`, map in `docs/architecture/phases/phase3-mvp/c-preflight/C05B_TEST_MAP.md` | LANDED | PASS (job, CI-MAIN) |
| Golden vectors for BIND | `backend/tests/test_bind_action.py` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| Golden vectors for SETTLE | `backend/tests/test_settle_action.py` | implemented-on-#338 | job-level PASS for CI-338 and CI-338b |
| Calldata of the #294 positive cases executed on the contracts | `contracts/test/PreflightSignedTxCalldata.t.sol` runs PV-001..PV-009 on the real contracts (digest equals stored, state effect, SETTLE PAY and REFUND, negative roles, replay); the vector is a byte copy under `contracts/test/fixtures/signed-tx/` because `fs_permissions` allows `./test/fixtures` only | implemented-on-#338 | PASS (CI-338b job `Contracts Foundry...`; author native: forge 1.10.1, 25 suites, 200 passed, new suite 10 passed). The copy is not checked against the `docs/` vector automatically. |
| PUBLISH digest vectors | AD-008 through `ResultAnchorVectorsTest` and `publish.py` tests (section 1.5) | implemented-on-#338 | PASS as in section 1.5 |
| SETTLE and PUBLISH builder output through Relay, Indexer and a chain | none | remaining | NOT_RUN |
| Quote from price, snapshot and API quote signer (D-QUOTE) | none | remaining (TV4, D1) | NOT_RUN |
| Finality, reorg, unknown outcome, readback; drain steps 1, 3, 6, 7 | none (relay, indexer, operations) | remaining | NOT_RUN |
| Static analysis; fuzz calibration ownership | static analysis: see evidence note, 11 unresolved High/Medium; fuzz 512 and invariant 256x64 minimums unchanged | D9 tool approved; calibration ownership still open | ERROR/BLOCKED (static analysis) |

`C05B_TEST_MAP.md` on #338 (commit `a611188e`) removes the calldata row from NOT_RUN and adds the command and counts;
its other rows stay NOT_RUN (static analysis, Anvil, relay, indexer, wallet identity, D-QUOTE, custody, drain steps 1, 3,
6 and 7). Its "Signed-transaction negatives N-01..N-23 ... against a validator" row was not changed by that commit and
is still out of date (the validator test exists on main); this documentation-only change does not edit that file.

### 1.8 C-ACC (C05C), L1*

| Acceptance requirement | Evidence | Status | Test status |
|---|---|---|---|
| Integrated API, Manager, relay, Anvil, indexer with real roles | pieces only, none owned by TV3: `backend/tests/test_b_acc_native_acceptance_postgres.py` (TV2 B-ACC, native PostgreSQL), `contracts/tools/verify_a02a_anvil.mjs` (TV1 A-RPC, disposable Anvil) | remaining | NOT_RUN |
| Signer, capability, ACL isolation across processes | none for TV3 | remaining | NOT_RUN |
| Delta since `898dcf69` and TV1 decisions received | sections 1.0 and 1.9 of this document | documentation | not a test |
| Dependency, license, secret disposition | section 2 of this document | partial; gaps OPEN | not a test |
| Relay validation security disposition | section 3 of this document | partial (agent-assisted); human review OPEN | not a test |
| Conservation, reorg, replay on actual stack | none | remaining | NOT_RUN |
| Approved Sepolia evidence | none; needs separate approved scope | remaining | NOT_RUN |

### 1.9 TV1 decisions received (read from GitHub comments, read-only)

All by TV1 (`thangSy221105`). Each is a scoped design or ownership disposition: **none authorizes a migration, a login, a
production parameter, an activation, a merge or a delivery acceptance.**

| Decision (comment) | Thread | What it settles for TV3 | What stays open |
|---|---|---|---|
| DEC-P3-CCOMPARE-READER-G3-02 (`7868290745`) | #189 | Accepts the explicit reader column list and the two-UUID `EvidenceVersion` (reference, receipt); a single version is compatibility and test-only. Scoped G3 for two inert grants only (CONNECT on the application database and USAGE on schema `public` for `gpm_evidence_reader`), owner TV2. Schema-qualified queries and a login `search_path` of `pg_catalog`. Dedicated isolated process and private Compose unit (TV5 composes); IPC **option B**, authenticated internal HTTP on a private network, no published port, direction-specific secret, TLS where a trust boundary is crossed. Approves the subject-bound verdict response. Requires the deadline to be recalculated (two acquisitions), a real hard deadline and bounded cleanup, states that a concurrency cap is not a rate limit, requires ADR-005 to be reconciled explicitly, measurement on the real 0031 schema and private IPC, and the DB budget coordinated with TV2 and TV5. | All numbers PENDING_PARAMS; no login, membership, credential or live grant; real pair recheck and R291-03; no merge, G4 or acceptance. The deadline correction is made in `TV3_C_COMPARE_READER_PARAMS.md` (this revision). |
| DEC-P3-DCATALOG-FRESHNESS-01 (`7868708595`) | PR #330 | Approves the freshness design shape: one registry-stream evidence-age bound shared by catalog, quote and admission, from `indexer_stream_verifications.verified_at` written and compared on the primary DB clock (`verified_at <= now`, age strictly below the bound; at the bound, future time, missing config, mismatch, quarantine, stale evidence or unavailable capability gives UNKNOWN); TV3 owns the measurement and proposal. | Numeric bound, k and DB allowance PENDING_PARAMS; the cycle formula is not yet a proven worst case (bounded operation counts, retries, lock and pool waits, cancellation needed); runtime stays UNKNOWN until approved. The W20 proposal draft is outside the repository and not posted. |
| DEC-P3-TV3-FINAL-REVIEW-01 (`7868725647`) | PR #338 | Reviewer ownership: TV1 final architecture, security, landing and acceptance; TV2 reader and pair contract, 0031 and ACLs, R291-03; TV4 catalog readiness and freshness; TV5 SETTLE, PUBLISH, wallet, faucet, reader IPC and composition. Lists the TV3 remaining scope (faucet caller and gas path with the Anvil round trip, anchor obligation persistence, reader and IPC, C-ACC integrated tests, freshness contribution, static-analysis and security gates, remaining crosswalk items). #338 stays Draft. | Reviewer assignments are not approvals; formal review requests wait for TV3's report and TV1's readiness. For an unapproved tool or parameter TV3 must report the exact missing gate. |
| DEC-P3-CATALOG-READINESS-01 (`7866576505`) | PR #330 | TV3 owns the freshness proposal; no registration row is NOT_READY unless authoritative absence is established against the manifest-pinned registry on a fresh non-quarantined projection, otherwise UNKNOWN; unreadable quarantine is UNKNOWN; no additional API grant; a set-based projection with no N+1 and no stream locks. | Production parameter values, new ACL, activation and D-CATALOG acceptance. |

Earlier decisions the above rest on, listed only so they are not lost: DEC-P3-FINAL-DEPENDENCIES-01 (`7864150831`),
`7866247415` (0031 design confirmed, SQL/ACL G3 HOLD), DEC-P3-CCOMPARE-READER-01 (`7866577102`),
DEC-P3-BDIS-0031-DESIGN-01 (`7867026526`) and DEC-P3-TV2-FINAL-G3-02 (`7867353195`). Note: the "D1, D2, D3" inside
`7867026526` are the 0031 design decisions (downgrade, independent identities, restore runbook), **not** the D1..D3 of
section 4.3.

## 2. C-ACC dependency, license and secret disposition

Sources: local files only (`contracts/package-lock.json`, `frontend/package-lock.json`, `backend/uv.lock`,
`backend/pyproject.toml`, `simulator/uv.lock`, `.github/workflows/ci-cd.yml`). No network call, no install, no scanner.

### 2.1 Inventory

| Lockfile | Format | Packages | Direct dependencies (locked version) |
|---|---|---|---|
| `contracts/package-lock.json` | npm lockfileVersion 3 | 2 | `@openzeppelin/contracts` 5.6.1 (runtime, Solidity source), `@noble/hashes` 2.5.0 (dev, used by `contracts/tools/check_digests.mjs` tooling) |
| `frontend/package-lock.json` | npm lockfileVersion 3 | 147 | `react` 19.3.1, `react-dom` 19.3.1, `vite` 8.3.7, `@vitejs/plugin-react` 6.1.2, `@types/node` 24.19.2 (listed as a dependency, not dev); dev: `@playwright/test` 1.64.1, `@testing-library/react` 16.3.3, `@testing-library/jest-dom` 6.9.1, `@types/react` 19.3.0, `@types/react-dom` 19.3.0, `jsdom` 27.4.0, `typescript` 5.9.3, `vitest` 5.0.5 |
| `backend/uv.lock` | uv lock version 1, `requires-python ==3.12.*` | 52 (incl. the editable project) | from `backend/pyproject.toml`: alembic 1.20.0, boto3 1.44.21, botocore 1.44.21, coincurve 21.0.0, cryptography 50.0.2, fastapi 0.156.4, httpx 0.28.1, jsonschema 4.26.0, psycopg 3.3.6 (+ psycopg-binary), pycryptodome 3.24.1, pydantic-settings 2.16.1, rfc8785 0.1.4, sqlalchemy 2.1.5, uvicorn 0.54.0; dev group: httpx, pytest 9.1.1, pyyaml 6.0.3 |
| `simulator/uv.lock` | uv lock version 1 | 30 | no database or chain library; cryptography 50.0.2, fastapi 0.156.4, httpx 0.28.1, pydantic-settings 2.16.1, rfc8785 0.1.4, uvicorn 0.54.0 |

Lock hygiene read from the files: every npm entry has an `integrity` value, none resolves outside
`registry.npmjs.org`, and the only npm install script is `fsevents` (macOS-only optional package, frontend). Every
registry package in both uv locks has sdist or wheel hashes; the only non-registry source is the editable project
itself. `pycryptodome` and `coincurve` are the signing-relevant Python libraries (ADR-004 / relay validation).

Outside the lock: CI step "Run the explicitly offline Relay signer regression" runs
`uv run --project backend --locked --group dev --with eth-account==0.14.0 pytest backend/tests/relay_signing_offline.py`.
`eth-account` and its dependency closure are installed ad hoc, version-pinned but not hash-locked and not in
`backend/uv.lock`, and are not covered by `uv audit`.

### 2.2 What CI audits (job and step, from `.github/workflows/ci-cd.yml`)

| Scope | Command in CI | Job | Recorded result |
|---|---|---|---|
| `backend/uv.lock` and `simulator/uv.lock` | `uv audit --project backend`, `uv audit --project simulator` (with `UV_PREVIEW=1`) | `validate` | job success in CI-MAIN and CI-338 |
| `frontend/package-lock.json` | `npm audit --package-lock-only` | `frontend` | job success in CI-MAIN and CI-338 |
| `contracts/package-lock.json` | `npm audit --package-lock-only` | `contracts-foundry` | job success in CI-MAIN and CI-338 |
| lock freshness | `uv lock --check` (backend, simulator), `uv sync --locked`, `npm ci` | `validate`, `frontend`, `contracts-foundry` | success |
| Foundry binary | archive SHA-256 and commit pin check | `contracts-foundry` | success |
| Workflow structure and pins | `tools.cd.workflow_policy`, actionlint 1.7.12 with SHA-256 check | `validate` | success |

Not covered by any audit step: `eth-account` (ad hoc `--with`), Docker base images and OS packages in the image build
(no image scanner step; the workflow has provenance records but no vulnerability scan), the Foundry toolchain itself
beyond its checksum, the Solidity compiler binary, GitHub Actions beyond SHA pinning, and any advisory filtered by
default (`npm audit` exit code only; the advisory text was not read). The CI audit output for the recorded runs was not
read, only the job conclusion. The audit tools' databases change over time, so a green job on `6f16290d` is not a
statement about today's advisories.

### 2.3 Licenses of direct dependencies from lockfile metadata

npm lockfiles carry a `license` field; uv locks do not.

| Package | License (from lockfile) | Note |
|---|---|---|
| `@openzeppelin/contracts` 5.6.1 | MIT | Solidity sources compiled into the deployed contracts |
| `@noble/hashes` 2.5.0 | MIT | dev tooling |
| `react`, `react-dom`, `vite`, `@vitejs/plugin-react`, `@types/node` | MIT | |
| `@testing-library/react`, `@testing-library/jest-dom`, `@types/react`, `@types/react-dom`, `jsdom`, `vitest` | MIT | dev |
| `@playwright/test` 1.64.1, `typescript` 5.9.3 | Apache-2.0 | dev |

Transitive frontend licenses (147 packages): MIT 116, Apache-2.0 8, MPL-2.0 12, BSD-2-Clause 2, BSD-3-Clause 2, ISC 2,
MIT-0 2, 0BSD 1, CC0-1.0 1, BlueOak-1.0.0 1; none unlicensed. The 12 MPL-2.0 entries are `lightningcss` and its 11
platform binaries, a build-time dependency of `vite` (weak, file-level copyleft). Apache-2.0 `detect-libc` and the
BSD-3-Clause `source-map-js` also sit in the production build chain. Contracts: both packages MIT.

**Python licenses: not derivable from the lockfiles.** `backend/uv.lock` and `simulator/uv.lock` have no license field,
and there is no local virtual environment here to read package metadata from. I did not state any Python license from
memory. The direct runtime libraries whose license should be confirmed are the ones above, in particular
`psycopg-binary`, `pycryptodome`, `coincurve` and `cryptography`, which bundle native code.

### 2.4 Secret-scan disposition (limited to what exists in the repo)

| Item | What exists | Disposition |
|---|---|---|
| Dedicated secret scanner (gitleaks, trufflehog, GitHub secret scanning step) | none in `.github/workflows/*.yml` | OPEN, no scanner installed or run here |
| Secret generation in CI | `openssl rand -hex 32` for JWT, cursor and database credentials with `::add-mask::`; test DB identity per run | present |
| Report sanitising | CI step "Sanitize backend test report before artifact upload" replaces values of env vars whose names contain PASSWORD, SECRET, TOKEN, DATABASE_URL or PRIVATE_KEY | present |
| Settings diagnostics | `backend/tests/test_secret_diagnostics.py` (refused secrets and DSN credentials stay out of Settings diagnostics) | present; job-level PASS only |
| Local env template | `.env.example` has empty secret values; `.env` is git-ignored (`git check-ignore` matched `.gitignore:2`) | present |
| Ad hoc check by me | `git grep` for PEM private-key headers and `PRIVATE_KEY = 0x<64 hex>` over tracked non-lock files: no match | a single pattern search, not a scan; does not cover history, other key shapes or test keys written differently |
| Signing keys and service roles in tests | tests use synthetic keys; production custody undecided (D1) | OPEN, owner TV1 |
| Git history scan, image layer scan, `.github` secret-scanning/push-protection settings | not inspected (GitHub settings are not in the repo) | OPEN, owner TV1 (repository admin) |

### 2.5 Gaps (all OPEN)

| ID | Gap | Owner | Needed to close |
|---|---|---|---|
| G-LIC-1 | Python dependency licenses unknown from lockfiles | TV1 (tool choice), TV3 (disposition) | a metadata read from an installed environment or an approved license tool; approval of an allowed-license list |
| G-LIC-2 | MPL-2.0 `lightningcss` in the frontend build chain: no recorded disposition | TV1 | owner decision that unmodified build-time use is acceptable |
| G-LIC-3 | `contracts/package.json` declares `"license": "UNLICENSED"` for `gpu-marketplace-contracts`; I found no repository-level license decision | TV1 | owner decision |
| G-DEP-1 | `eth-account` runs outside the lock and outside `uv audit` | TV1 (CI owner) | add to a lock group or accept in writing |
| G-DEP-2 | No container image or OS-package vulnerability scan | TV1 | approved tool and scope |
| G-DEP-3 | Contract static analysis approved (D9, Slither 0.11.6) but 11 High/Medium findings are unresolved | TV1 | disposition of each finding after independent review; CI integration by TV5 |
| G-SEC-1 | No secret scanner and no history scan | TV1 | approved tool; owner of repository settings |
| G-SEC-2 | Production key custody, rotation, role separation undecided (D1, D3) | TV1 | decisions D1, D3 |
| G-ACC-1 | CI advisory output was not read; only job conclusions | TV3 | read the job logs of the exact final candidate |

## 3. TV3 review note: Relay transaction validation, current revision

Agent-assisted, not a human review. Scope read: `backend/src/gpu_marketplace/chain_relay/transaction_validation.py`
(535 lines, last changed by commit `9cde7e8f`), `validate_action` in `backend/src/gpu_marketplace/chain_relay/relay.py`,
`backend/tests/test_relay_manifest_binding.py` (608 lines), `backend/tests/test_signed_tx_vectors_consistency.py`, and the
#294 vectors (`positive_cases.json`: 9 positive and 1 replacement base; `negative_cases.json`: N-01..N-23, 313
mutation cases, 306 READY and 7 NOT_RUN for PENDING_PARAMS). I did not execute the validator or its tests, and did not
edit either. The validator is pure: no RPC, signer, store or send path.

### 3.1 Properties enforced (by reading the code)

| # | Property | Where | Tested by |
|---|---|---|---|
| P1 | Type-2 only; the payload is one canonical RLP list of exactly 12 items, re-encodes to the same bytes, no trailing bytes, no leading-zero integers, minimal length prefixes | `_decode_type2`, `_rlp_decode` | N-01, N-02 (one case each) |
| P2 | Signature canonical: parity 0 or 1, 1 <= r < n, 1 <= s <= n/2 (low-s), public key recovered over the keccak signing hash | `_sender` | N-03 (one case: parity 2) |
| P3 | Recovered sender equals the lane signer, the lane equals the manifest lane of the action's role, and the lane signer equals the role holder | `validate_signed_attempt` | N-04, N-05 |
| P4 | Role to contract mapping fixed (`_ROLE_CONTRACT`, `_ACTION_CONTRACT`); the binding refuses a role mapped to another contract | `RelayManifestBinding.__post_init__` | N-06 (binding construction only) |
| P5 | Binding shape: positive chain id, non-zero 32-byte deployment id, four distinct non-zero contract addresses, one distinct non-zero holder and one distinct lane per role, lane chain and signer equal to the holder | `RelayManifestBinding.__post_init__` | `test_manifest_binding_rejects_duplicate_signer_and_lane`, `test_manifest_binding_rejects_shared_lane_and_holder_lane_mismatch` |
| P6 | Action deployment key (chain, deployment id, contract) equals the manifest values for the kind; `to` equals that contract; transaction chain id equals the manifest chain | `validate_signed_attempt` | N-07, N-09, N-10, N-11 |
| P7 | Calldata is exactly the stored action calldata; `validate_action` re-derives selector, length, zero padding, business id, action id, SETTLE decision byte and the `FOXISM:ACTION:V1` expected digest | `validate_action`, `tx.data != action.calldata` | N-12..N-17 |
| P8 | `value == 0`; access list empty | `tx.value != 0`, `_require_empty_access_list` | N-18, N-19 |
| P9 | Gas limit, max fee and priority fee equal the per-attempt fee authority; priority <= max fee | `tx.gas`, `tx.fee`, `tx.priority` comparison and `AttemptFeeAuthority` | N-20 (one case: gas 0) |
| P10 | Stored `tx_hash` equals keccak of the raw bytes; stored nonce equals the transaction nonce; fee authority matches action ref, nonce and `replaces` | `tx.tx_hash != attempt.tx_hash`, nonce check | N-08, N-21 |
| P11 | A persisted attempt must be `UNRESOLVED` | `attempt.not_unresolved` | none found |
| P12 | Replacement: same action, same nonce, same target, same calldata, same value, same sender, previous attempt `UNRESOLVED`, previous bytes re-validated (hash, chain, access list, fee authority), and both max fee and priority fee strictly greater | replacement block | N-22 (one case), `test_replacement_refuses_predecessor_with_nonempty_access_list`, `test_approved_replacement_vector_validates_only_with_matching_unresolved_attempt` |
| P13 | Provider and faucet kinds need an authoritative obligation readback (`VerifiedActionObligation`) that equals the action on seven fields; for provider update/deactivate/reactivate the calldata version equals the verified expected version; a REGISTER expects version 0 | `action.obligation_proof`, `action.expected_version` | N-23, `test_provider_readback_requires_normalized_verified_identity` |
| P14 | Any unexpected exception becomes `RelayTransactionValidationError("validation.failed")` (fail closed) | outer `except` | none found |
| P15 | `obligation_id` of the action is non-zero | `action.obligation` | none found |

### 3.2 Not enforced, or not tested

Findings are by reading. Severity is my suggestion for the owner; I did not reproduce any of them.

| ID | Sev | Finding | Why it matters | Smallest safe next step |
|---|---|---|---|---|
| R-1 | P1 | The obligation proof is required only for MINT_CLAIM and the four provider kinds. For BIND, SETTLE and PUBLISH the `obligation` argument is never read; the only check is `action.obligation_id.int != 0`. The code does not compare the stored BIND/SETTLE/PUBLISH action with any independent readback. | N-23 ("valid transaction under another action ID, kind or obligation") cannot be fully enforced by this function for the escrow and anchor kinds; the guarantee rests on whatever the caller passes as `action` | TV1 to state where the escrow and anchor obligation match is enforced (the settle store or the relay), or extend the proof to those kinds. Do not change this validator without TV1 and TV2. |
| R-2 | P1 | Only the first case of each N category is executed. `_first_negative_by_check` keeps the first of 313 cases, so 23 of 313 mutations run through the validator. Examples not exercised: NV-03-002 (parity 255), NV-03-003 (high s), NV-03-004/005 (s or r zero), most kinds under each N (the first case uses one base), NV-23 variants on BIND, SETTLE, PUBLISH, and the replacement cases NV-22-001..007 beyond the first | A mutation that the validator would accept in another kind is not detected | add a parameterized run of all READY cases (306), keeping the 7 NOT_RUN cases marked. Test-only change, TV3/TV1 owner. |
| R-3 | P1 | N-06 is tested only at `RelayManifestBinding` construction (role mapped to the wrong contract). Whether the lane signer actually holds the role on chain (NV-06 "holder has the role on ResultAnchor only", "manifest entry missing") is not checked by the validator, which trusts `binding.role_holders` | A wrong or stale manifest passes if it is self-consistent. The data comes from A-COMP "verified chain readiness", which is not part of this file | Confirm A-COMP verifies `hasRole` on chain before building the binding, and cite the test. Until then N-06 is partly NOT_RUN. |
| R-4 | P1 | No upper bound on gas limit, max fee or priority fee. The validator accepts whatever `AttemptFeeAuthority` says. | A bad fee authority (TV2 readback) could approve an unbounded fee from a funded lane. Bounds are PENDING_PARAMS | Owner decision on fee ceilings (D4/D5); add a ceiling parameter only after approval. |
| R-5 | P2 | The 7 fee-related negative cases (NV-20-001..005, NV-22-005, NV-22-006) are NOT_RUN in the vectors. In the code test, N-20 only exercises gas 0 against a differing fee authority; max-fee and priority mismatches and "priority above max fee" are not run as transaction cases. Replacement requires strictly greater fees but there is no minimum bump | Replacement-underpriced behavior on a real node is untested | after D4, run the 7 cases with approved numbers; document the node's minimum bump separately |
| R-6 | P2 | The validator trusts the caller-supplied `lane` and `binding` (P3, P6). It does not know the deployed bytecode or code hash at `to`. | Pointing the manifest at a wrong contract address is caught only by manifest validation (A-RPC), not here | cite the A-RPC check that binds addresses to the pinned bytecode (`contracts/tools/verify_a02a_anvil.mjs`) |
| R-7 | P2 | `chain_id` upper bounds, nonce upper bound and gas limit upper bound are not range-checked beyond "positive int" and RLP integer shape; RLP integers of any width are accepted by `_int` | Defensive only; a node would reject them. I did not check that. | optional |
| R-8 | P2 | P11 (non-`UNRESOLVED` stored attempt), P14 (generic exception wrapping) and P15 have no dedicated test found in the file. | | add tests |
| R-10 | P2 | The test module imports private names (`_ACTION_CONTRACT`, `_ROLE_CONTRACT`, `_keccak`, `_rlp_decode`, `_rlp_encode`) | A rename of private helpers breaks the test; not a safety defect | none |
| R-11 | NOTE (updated W23) | At the first revision the #294 positive calldata had never been executed on the contracts. On #338 `PreflightSignedTxCalldata.t.sol` now runs it (author native 200 forge tests passed; CI-338b job PASS); the fixture is a copy of the `docs/` vector, not an `fs_permissions` change | The binding between vectors and the compiled contracts rests on digest and ABI checks only | C-PREFLIGHT commit group |
| R-12 | NOTE | No replay-protection beyond nonce and `UNRESOLVED` state is in this module by design; send ordering, `authorize_send` comparison, and persisted-bytes equality belong to `relay.py` and are outside this note | | out of scope here |

### 3.3 Disposition

- By reading, P1..P10 and P12..P13 correspond to the 12 checks of the #294 mapping. I did not identify a vector case
  that the code would accept, but I executed nothing, and the existing test executes only 23 of 313 cases (R-2), so
  this is not evidence.
- Items needing an affected-owner decision before this can be called a security disposition: R-1 (TV1, TV2), R-3
  (TV1 A-COMP), R-4 and R-5 (TV1 parameters). Any later change to the validator renews this note.
- This note is agent-assisted. It is not independent human review and is not an approval.

## 4. Risk, rollback and proposed landing order

### 4.1 Risks by delivery

| Delivery | Main risk | Rollback |
|---|---|---|
| C-TOKEN, C-ANCHOR (contracts) | no static analysis; deployment manifest and custody missing; contracts are frozen-ABI so any change is a new deployment | contracts are unwired; reverting a docs or test commit has no runtime effect; a bad deployment is handled by a new `deploymentId` (ROLES_DEPLOYMENT section 3), not by editing |
| C-WALLET | the adapter exists only on #338 and has no UI caller; router unmounted; per-process limiter; no browser run | nothing is active; reverting the adapter files has no runtime effect |
| C-FAUCET | no finish caller, no gas path, daily cap PENDING_PARAMS; the BIGINT `mint_amount` bound blocks the pinned amount (TV2); the Anvil test runs on scaled amounts and is skipped in CI | store and service are inert; the Anvil test and the proposal document are additive (revert the two commits); migration `0030` follows the TV2 migration rules (not changed here) |
| C-ESCROW | SETTLE builder not on main; late-abort wording unconfirmed; conservation unproven on a real stack | `settle.py` is a pure module with no caller on main; reverting its merge has no data effect |
| C-COMPARE | no protected source; resolver stays fail-closed (`CAPABILITY_UNAVAILABLE`); TV2 `0031` and G3 pending; the reader service has no caller, no listener and no Compose unit; every numeric parameter is PENDING_PARAMS | keep the default provider; do not apply any reader role; `protected_reader.py`, `protected_reader_deadline.py` and `reader_*.py` are unwired; reverting the merge commits removes them with no data effect |
| C-PREFLIGHT | validator coverage 23 of 313 (R-2); the #294 calldata test uses a copy of the vector that can drift; SETTLE and PUBLISH not run through Relay and a chain | test-only additions; reverting loses evidence, not behavior |
| C-ACC | integrated suite cannot exist before A-COMP, B-SETTLE, E-INTENT, E-JOB; licenses and scans OPEN | documentation only |

Cross-cutting: this document makes no claim of acceptance. Any L3 acceptance still needs the two-reviewer path in
`docs/development/team-contribution-rules.md`, and a new commit renews confirmations.

### 4.2 Proposed landing order (TV3 view, for TV1 to confirm)

1. #338 dependency content in this order: `chain_relay/settle.py` plus tests plus its handoff (consumers TV2 B-SETTLE, TV5
   E-JOB/E-INTENT, TV1 A-RUN ordinary-merge the same commits), then `repositories/protected_reader.py` and its test only after TV2's `0031` G3 decision (it has no consumer until then).
2. PUBLISH builder with golden vectors (C-ANCHOR), same pattern as `bind.py` and `settle.py` (implemented on #338).
3. C-PREFLIGHT: the #294 calldata test is on #338; still to do: full `forge test` on the exact final head, validator coverage per R-2, settle and publish through Relay and a chain, the stale validator row of `C05B_TEST_MAP.md`.
4. C-WALLET frontend adapter (injected EIP-1193 provider) for TV5 E-UI (implemented on #338).
5. C-FAUCET: the Anvil round trip is on #338 (scaled amounts); the pinned amount needs the TV2 bound fix and the finish caller needs the D6 decision. The reader service and client (C-COMPARE) land only after TV2's `0031` and TV5's composition are accepted, together with the pair-contract reader.
6. This crosswalk and its dispositions to TV1 for the C-TOKEN, C-ANCHOR, C-ESCROW acceptance check.
7. C-ACC integrated suite last, after A-COMP, B-SETTLE, E-INTENT, E-JOB land (TV5 is final system integration lead per DEC-P3-FINAL-INTEGRATION-01).

### 4.3 Open decisions D1..D9 (copied from the TV3 final audit, section 3, with status)

Status basis (W23): comments read with `gh api` (read-only): issue #189 (290 comments, last 2026-12-19 15:45 UTC), PR
#330 (13, last 14:22 UTC) and PR #338 (6, last 16:45 UTC). **Of D1..D9 TV1 has answered one, D7, and only in part**
(design selected, two scoped grants approved, IPC option B approved; executable SQL/ACL, logins and activation still
HOLD). D1-D6, D8 and D9 have no TV1 answer. TV1 did assign the C-FAUCET caller and gas-path work and the static-analysis
and security gates to TV3 (7868725647) and told TV3 to report the exact missing gate for any unapproved tool or
parameter; that is not a decision on D4, D6 or D9. D5 is touched only by DEC-P3-DCATALOG-FRESHNESS-01 (design shape of the
registry evidence-age bound, no number). Basis of the first revision: #189 up to 11:41 UTC, with 7864150831 selecting the
D7 design and 7866247415 keeping SQL/ACL on G3 HOLD.

| ID | Topic | Exact question (audit text) | Status |
|---|---|---|---|
| D1 | Custody and rotation | Who holds, and under which custody (HSM, file, secret store), each of: quote signer, FAUCET_MINTER, REGISTRAR, BINDER, SETTLEMENT and ANCHOR_PUBLISHER keys? What is the rotation interval and the procedure when the quote signer rotates while quotes are unexpired (the contract keeps retired signers retired)? Is any role allowed to share a key or lane with another? | OPEN (no TV1 answer) |
| D2 | Chain identity | Which `chain_id`, `deploymentId`, contract addresses and block-explorer manifest are the single source for the Anvil profile, and who produces the deployment manifest that the relay, the wallet challenge `chain_id` and the quote domain all read? May the wallet challenge be bound to the same manifest value, with no separate configuration? | OPEN (no TV1 answer) |
| D3 | Role separation | Confirm in `ROLES_DEPLOYMENT.md` terms: separate keys and separate relay lanes for the six service roles, and DEFAULT_ADMIN and PAUSER held by a different holder than any service key. Who holds the `JobEscrow` admin and pauser, and may the faucet signer be the same machine as the settlement signer? | OPEN (no TV1 answer; the binding already refuses a shared holder or lane per role; custody and admin holders undecided) |
| D4 | Fee and gas | Which account funds gas for the relay and for each lane on Anvil/Sepolia, what is the gas-price and gas-limit policy and the replacement-fee bump, and who owns the separate faucet gas path declared outside C-FAUCET (decision D2 in `handoff/TV3.md`)? | OPEN (no TV1 answer; `TV3_C_FAUCET_FINISH_CALLER.md` section 9 asks for an owner) |
| D5 | Freshness parameters | Values or owners for: chain-time freshness bound for `chain_time` in the faucet, quote TTL and registry pin freshness, finality depth for BIND/SETTLE/PUBLISH, and wallet challenge lifetime, body limit and rate-limit numbers (all PP). | OPEN (PENDING_PARAMS). Partial: the design shape of the registry evidence-age bound is approved (DEC-P3-DCATALOG-FRESHNESS-01), no number; the other items have no answer |
| D6 | Faucet finish caller | Which Manager process calls `ClaimFinisher.finish`, and what is the retry schedule for a `STILL_OPEN` claim? Daily cap and claim lifetime values? | OPEN (no TV1 answer; proposal in `TV3_C_FAUCET_FINISH_CALLER.md`, option A proposed, all numbers PENDING_PARAMS) |
| D7 | C-COMPARE authority | Is a dedicated protected-reader database identity with column SELECT only on `simulation_references`, `signed_results`, `disputes`, plus a database-maintained `evidence_version`, accepted as the capability (TV2 proposal 7811377723)? If not, is resolution to stay deferred for the MVP release? | ANSWERED IN PART by TV1: design selected (option A, narrow Manager `SELECT(job_id, evidence_version)`, isolated NOLOGIN reader group); DEC-P3-CCOMPARE-READER-G3-02 (7868290745) accepts the column list and the pair `EvidenceVersion`, approves two scoped inert grants (CONNECT on the database, USAGE on schema `public`) for `gpm_evidence_reader`, and selects IPC option B with an isolated process (TV5 composes). Still open: executable 0031 SQL/ACL (TV2 packet, G3 HOLD), any login or membership, the real pair recheck and R291-03, parameters, activation |
| D8 | Late abort | Is a no-Job abort that ends in `settle` with the REFUND decision the intended meaning of "late abort" in C-ESCROW, with no separate contract function? | OPEN (no TV1 answer) |
| D9 | Static analysis | Which static-analysis tool and version, if any, is approved for C-PREFLIGHT, and is the fuzz calibration part of C05B or A07B? | ANSWERED by DEC-P3-CACC-STATIC-01 (7872290616): Slither 0.11.6, ruleset CACC-SLITHER-V1. TV3 run: gate FAIL, see `TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md`; fuzz calibration ownership stays with TV3 (C05B) per the decision |

New questions raised by this document (not part of D1..D9): R-1 (where the BIND/SETTLE/PUBLISH obligation match is
enforced), R-3 (who verifies on-chain role holding before a manifest binding exists), G-LIC-1..3 and G-DEP-1 (license and
dependency dispositions).

## 5. What was not done

- No test, build, audit, scanner, Foundry or Anvil command was run for this document or for its W23 revision. All "PASS"
  entries are either CI job conclusions read from GitHub for the runs named in section 0, or results labelled "author
  native" copied from the W14..W22 reports.
- Per-test results, JUnit artifacts and CI log text were not read.
- No source, test, migration, vector, ABI, workflow or lock file was changed.
- The W23 revision checked file paths with `git ls-files` and issue comments with `gh api` (read-only); it did not read
  per-test CI results, JUnit artifacts or CI logs, and did not re-run any author-native result.
