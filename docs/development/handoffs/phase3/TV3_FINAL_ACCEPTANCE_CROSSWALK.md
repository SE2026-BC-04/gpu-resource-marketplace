# TV3 final acceptance crosswalk (C-TOKEN, C-WALLET, C-FAUCET, C-ESCROW, C-ANCHOR, C-COMPARE, C-PREFLIGHT, C-ACC)

Agent-assisted TV3 note, not a human review. Documentation and evidence consolidation only (Delivery C-ACC, legacy C05C,
with the crosswalk parts of C01B/C02A/C03B, C03A, C02B, C02C/C02D/C04B/C04C, C03C/C03D, C04A, C05A/C05B). It changes no
source, test, migration, ABI, grant, signer, parameter or activation. No test suite, scanner, database, Foundry or Anvil
was run for this document. Nothing here is an acceptance, a landing approval or a G3/G4 decision.

**Revision W23 (2026-12-19).** Updated from base `898dcf69` to the aggregate head `ed92cb4b` (git log `898dcf69..HEAD`,
the reports W14..W22, and issue comments read with `gh`, read-only). New: section 1.0 (delta register), section 1.9 (TV1
decisions received), updated rows in 1.2, 1.3, 1.5, 1.6, 1.7, and updated risk, landing order and D1..D9 (4.1..4.3). The
original review note (section 3) and dependency/secret disposition (section 2) are unchanged except where marked.

**Revision W36 (2026-12-20).** Updated from `ed92cb4b` to the aggregate head `7cc0ce84` (tree `5ee70e16`). New: section 1.10
(register W24..W35, one row per item with deliverable, evidence, status, remaining owner and governing TV1 decision id),
four rows in section 1.9 (TV1 decisions received since W23), and corrections of every row that the new work made stale
(finish caller, BIGINT defect, RESERVED discovery, static analysis, integrated evidence, D2, D4, D6, D9). Nothing here is
an acceptance. Facts come from the head report (issue comment `7885935485` on #338), the reports W27..W35, the TV1
comments `7881129337`, `7883820803`, `7872290616`, `7870903100`, and the files on this tree. Test results are quoted from
those reports and labelled; nothing was re-run for this revision except a link check of this file.

## 0. Basis and how to read this

- W36 base: `7cc0ce84` (head of the aggregate PR #338, `feat/tv3-phase3-final`, Draft, tree `5ee70e16`), branch
  `wip/tv3-w36-crosswalk`. The W23 base was `ed92cb4b` (branch `wip/tv3-w23-docs`); the first revision was written on
  `898dcf69`. The counts "29 files" and "Nothing of it is on `origin/main`" below describe the W23 base; the statement
  that nothing of #338 is on `origin/main` still holds (latest main is still `6f16290d`).
- W23 base text, kept: base `ed92cb4b` (head of the aggregate PR #338, `feat/tv3-phase3-final`, Draft); the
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
  - CI-338c (W36): run `50612590892` (Compose CI/CD, pull_request) on the #338 head `7cc0ce84`, read with `gh run view`
    and `gh pr checks 338` on 2026-12-20: 14 jobs success, 5 skipped, 0 failed (`Backend and PostgreSQL tests (1..4)`,
    `Contracts Foundry and disposable Anvil verification`, `Frontend tests...`, `Simulator regression`, `Five-service
    Compose smoke and image build`, `SeaweedFS S3 compatibility (real backend)`, `Required technical quality gate` among
    them). The head report calls it Fast CI. It is job-level only (per-test results not read) and is **not claimed as Full
    CI** for `7cc0ce84`.
  - CI-FULL: run `50606627853` (Compose CI/CD, pull_request) on `0047836b`, conclusion success (read with `gh run view`).
    `0047836b` has the same tree (`5ee70e16`) as `7cc0ce84`, which only adds the ordinary merge of the narrow branch
    `f3e00485`. The Full CI success belongs to `0047836b`; it was not re-run on `7cc0ce84`.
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
| Faucet Anvil round trip (C-FAUCET, `0633a95b`) | `backend/tests/faucet/test_faucet_anvil_native.py` | file skipped in CI (the Anvil variable is not set); CI status `NOT_RUN` | with Anvil 1.10.1 and PostgreSQL 16: file 9 PASS and 1 strict XFAIL; `tests/faucet` 216 PASS, 1 XFAIL; without the environment 10 SKIPPED | W36: superseded in part by section 1.10 (A-IDX, real Indexer, sweep). Still open here: Manager composition and loop, pinned 100e18 amount on #338 (NOT_RUN), finality depth (Anvil latest stands for finalized), Sepolia. The "Indexer rows written by the test owner" in this file were replaced by real Indexer rows in `test_relay_indexer_anvil_native.py` (section 1.10) |
| Finish caller proposal (C-FAUCET, `a8fde7bb`) | `docs/development/handoffs/phase3/TV3_C_FAUCET_FINISH_CALLER.md` | not a test | not a test | W36: TV1 approved option A, G1 gas and a runtime role-check design in DEC-P3-CFAUCET-FINISH-CALLER-01 (`7870903100`); the sweep, read port and role check now exist as code on #338 (section 1.10). The document itself still reads "PROPOSED, NO CODE" and was not edited here. Numeric schedule, lifetime, fees and balance stay PENDING_PARAMS |
| **Defect: BIGINT `mint_amount`** (owner TV2, not fixed) | `backend/src/gpu_marketplace/repositories/faucet.py:160` (`PostgresFaucetStore.__init__`) bounds `mint_amount` by `MAX_BIGINT` (about 9.22e18) while the pinned claim amount is 100e18 (the column and `FaucetLimits` allow uint256), so no store can be built for the pinned deployment | n/a | the Anvil test scales both faucet amounts by 1/100 (same 1:5 ratio); the pinned case is a strict XFAIL that fails loudly once the bound is fixed | W36: a uint256 `mint_amount` bound exists in #337 (`f9e8e96b`, TV2), not in #338; see section 1.10 row PIN-100. In this tree `repositories/faucet.py` is unchanged and the strict XFAIL `test_0` is still present |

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
| Static analysis of the contracts | `contracts/tools/static-analysis/` (Slither 0.11.6 lock of 48 packages, config, wrapper, 42 wrapper tests, empty `dispositions.json`); `TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md` (section 6 added); packets `TV3_C05B_FINDING_96BC6818_PACKET.md`, `TV3_C05B_OZ_FINDINGS_PACKET.md`; not in `.github/workflows/` yet (TV5) | D9 approved (DEC-P3-CACC-STATIC-01), gate confirmed by DEC-P3-TV3-CACC-MANIFEST-02 section 3; real pinned run done (Windows), gate FAIL: 11 unresolved High/Medium, no waiver, no baseline; Linux run NOT_RUN. Detail in section 1.10 (rows SA-259, SA-OZ, SA-GATE) | BLOCKED (static analysis). Author native only: wrapper `node --test` 42 PASS (W40; was 35 at W35) |
| Detector count check in the Slither wrapper (W40) | `contracts/tools/static-analysis/run_slither.mjs` and `contracts/tools/static-analysis/run_slither.test.mjs` (42 tests) | the detectors that ran must equal the shipped detectors plus the pinned hidden `backdoor` detector (101 + 1 = 102); any mismatch is a GateError | BLOCKED (static analysis): real Slither is still NOT_RUN in this environment and the 11 High/Medium findings stay BLOCKED; the detector name set is proved only offline in section 6.1 of `TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md`. Author native only: `node --test run_slither.test.mjs` 42 PASS (the row above now also says 42; it said 35 at W35) |
| Deployment manifest produced from the pinned bytecode | disposable, synthetic producer and validator on #338 (`contracts/tools/produce_disposable_manifest.mjs`, `backend/src/gpu_marketplace/common/a_rpc_disposable_manifest.py`, `TV3_D2_DISPOSABLE_MANIFEST.md`), see section 1.10 row D2-MANIFEST. No `contracts/script/`. The final actual manifest does not exist | PENDING_OWNER (TV1 approval of the final actual manifest) | NOT_RUN for any final manifest; the synthetic one: author native 16 PASS on a real Anvil |
| Authoritative registration and recovery at runtime | none composed | remaining (TV1 A-COMP) | NOT_RUN |

### 1.2 C-WALLET (C03A), L2

| Acceptance requirement | Evidence | Status | Test status |
|---|---|---|---|
| Shared EOA challenge, link, rebind proof (EIP-4361-style V1, recovery) | `backend/src/gpu_marketplace/chain_accounts/siwe_v1.py`, `backend/src/gpu_marketplace/chain_accounts/recovery_adapter.py`, `backend/tests/chain_accounts/test_siwe_v1.py`, `docs/architecture/phases/phase3-mvp/c-abi/vectors/siwe.json` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| Single use, domain, chain, account, expiry; atomic consume, version, replay, ownership | `backend/src/gpu_marketplace/chain_accounts/wallet_service.py`, `backend/tests/chain_accounts/test_wallet_service.py`, `backend/tests/test_wallet_service_postgres.py`, `backend/tests/test_wallet_store_postgres.py`, `backend/migrations/versions/0021_wallet_binding_schema.py` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| HTTP transport and router, limiter | `backend/src/gpu_marketplace/chain_accounts/wallet_router.py`, `wallet_transport.py`, `wallet_limiter.py` (same directory), `backend/tests/chain_accounts/test_wallet_router.py`, `test_wallet_transport.py`, `test_wallet_limiter.py`, `backend/tests/test_wallet_router_postgres.py` | LANDED, not mounted (TV1 A-COMP) | PASS (job, CI-MAIN; per-test not read) |
| Frontend adapter (injected EIP-1193 provider) | `frontend/src/api/wallet.ts`, `frontend/src/api/wallet.test.ts`, `docs/development/handoffs/phase3/TV3_C_WALLET_ADAPTER.md` (`window.ethereum` stays in the UI; EIP-6963 left to E02D) | implemented-on-#338 | PASS (CI-338b job `Frontend tests...`, per-test not read; author native: `wallet.test.ts` 30/30, `npm test` 319/319, typecheck and build). Browser run with a test wallet: NOT_RUN. Test bodies are built from the DTO types and the `siwe_v1` layout, not captured from a live server. |
| Wallet identity against registry payee | W45 (merged, C-WALLET): `backend/tests/test_wallet_identity_payee.py`. No pure payee-versus-binding check exists in `backend/src`. The only live check is the SQL CURRENT_READ in `backend/src/gpu_marketplace/repositories/provider_registrations.py` (`p.wallet = :payee`, binding ACTIVE, `b.user_id = w.user_id`, `b.address = p.wallet`, version match; fail closed on a zero payee or bad bound), covered by `backend/tests/test_provider_registrations_postgres.py`. Proposed home of the missing check: `chain_accounts/payee_identity.py::payee_matches_wallet`, not implemented, a proposal only (owner decides home and signature). Owner: TV3 C-WALLET with provider registration | remaining (GAP) | `test_wallet_identity_payee.py`: 5 passed, 7 xfailed (strict), 0 failed (author environment, `pytest -q`). NOT_RUN: the PostgreSQL CURRENT_READ cases (no cluster started for W45), full suite |
| Domain, URI, statement, body limit, limiter numbers | PENDING_PARAMS | remaining (D5) | NOT_RUN |

### 1.3 C-FAUCET (C02B), L3

| Acceptance requirement | Evidence | Status | Test status |
|---|---|---|---|
| Eligibility, cooldown, cap, replay | `backend/src/gpu_marketplace/faucet/eligibility.py`, `backend/src/gpu_marketplace/faucet/service.py`, `backend/tests/faucet/test_eligibility.py`, `backend/tests/faucet/test_service.py` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| Action persistence (reserve and enqueue atomic) | `backend/src/gpu_marketplace/repositories/faucet.py`, `backend/migrations/versions/0030_c_faucet_store.py`, `backend/tests/test_faucet_store_postgres.py`, `backend/tests/test_faucet_store_migration_postgres.py`, `backend/tests/test_faucet_service_store_native_postgres.py` | LANDED (TV2 store) | PASS (job, CI-MAIN; per-test not read) |
| Claim finish over `FaucetStore.finish_claim` | `backend/src/gpu_marketplace/faucet/finish.py`, `backend/tests/faucet/test_finish.py` | LANDED | PASS (job, CI-MAIN; per-test not read) |
| Only FAUCET_MINTER mints (contract level) | `contracts/test/PreflightCrossContract.t.sol` | LANDED | PASS (job, CI-MAIN) |
| Which Manager process calls `finish`, retry schedule for `STILL_OPEN` | TV1 selected option A (bounded tail step of the RELAYER cycle after the one `Relay.resume`) in DEC-P3-CFAUCET-FINISH-CALLER-01 (`7870903100`). Code on #338: `backend/src/gpu_marketplace/faucet/finish_sweep.py` (`FinishSweeper.run_cycle`), `faucet/discovery.py` (read port), `backend/tests/faucet/test_finish_sweep.py`; proposal text `TV3_C_FAUCET_FINISH_CALLER.md` | implemented-on-#338, not composed into the Manager (TV5); numbers PENDING_PARAMS | Author native (W27): 46 sweep and 32 role tests PASS, `tests/faucet` 285 passed, 10 skipped. CI-338c job level only. Manager loop, real latency, real adapter in this tree: NOT_RUN. Section 1.10 rows SWEEP, ROLE-CHECK |
| Anvil mint round trip (reserve, relay, `mintClaim`, finish) | `backend/tests/faucet/test_faucet_anvil_native.py` (replay, cooldown race, cap race, FAUCET_MINTER-only, lost send answer, unsent attempt, lost finish commit, `STILL_OPEN`); FS-15/16 in `docs/architecture/phases/phase3-mvp/handoff/TV3.md` were NOT_RUN before this file | implemented-on-#338 | CI: NOT_RUN (the file skips without `GPU_MARKETPLACE_ANVIL_BINARY`, which the workflow does not set). Author native (W21): 9 PASS and 1 strict XFAIL with Anvil 1.10.1 and PostgreSQL 16, amounts scaled by 1/100. The real-Indexer close path is covered separately in `test_relay_indexer_anvil_native.py` (section 1.10, row A-IDX, 10 PASS). Not covered: Manager composition and loop, pinned 100e18 on #338, finality, Sepolia. |
| Pinned claim amount (100e18) accepted by `PostgresFaucetStore`, and the 100e18 round trip | on #338 the bound is unchanged (`backend/src/gpu_marketplace/repositories/faucet.py`) and the strict XFAIL `test_0` is still in `backend/tests/faucet/test_faucet_anvil_native.py`. The fix (uint256 bound) is TV2's, in #337 (`f9e8e96b`), not in #338. The 8-case 100e18 round trip exists only on the local unpushed branch `trial/tv3-faucet-100e18` (section 1.10 row PIN-100) | remaining (TV2 fix on #337; the evidence is not in #338) | NOT_RUN for #338 |
| `RESERVED` claim list for the finish sweep | read port contract `backend/src/gpu_marketplace/faucet/discovery.py` and `backend/tests/faucet/test_discovery_port.py` on #338 (narrow branch `feat/tv3-faucet-discovery-port`, `bc465e40`, an ancestor of `7cc0ce84`); the TV2 adapter (`PostgresReservedClaimDiscovery`, `read_reserved_page`) is on #337, not in this tree | port implemented-on-#338; adapter remaining (TV2, #337) | Port tests: author native in W27 (part of `tests/faucet` 285 passed). Adapter on the real schema: NOT_RUN for #338 |
| Separate gas path | TV1 selected G1 in `7870903100`: operator pre-funded FAUCET_MINTER lane, read-only balance and readiness alarm, manual refill runbook; TV5 owns deployment and operations preparation with TV3; TV1 approves actual funding separately. No automatic top-up. No code for the balance alarm in this tree | PENDING_OWNER (TV5 composition, TV1 funding approval) | NOT_RUN |
| HTTP route for a claim; runtime role isolation of the FAUCET_MINTER key | route: none. Runtime role check (read-only, against the pinned manifest): `backend/src/gpu_marketplace/faucet/role_check.py`, `backend/tests/faucet/test_role_check.py` on #338, design approved in `7870903100` | route remaining; role check implemented-on-#338, not composed (TV5) | Route NOT_RUN. Role check: author native 32 PASS (W27); real chain role reads NOT_RUN |
| Daily cap, lifetime, sweep schedule, fee and balance numbers | PENDING_PARAMS; `7870903100` approves only the fast, slow and stuck schedule shape and says the Anvil fixture 100e18/500e18 is not evidence of an approved live deployment | remaining (D5, D6) | NOT_RUN |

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
| "Late abort" | the contract has no abort function; a no-Job abort would be `settle` with REFUND. The two refund exits that exist are exercised on a real stack in `backend/tests/test_escrow_conservation_native.py` (SETTLE REFUND of a BOUND escrow, and `reclaimExpired` of an expired unbound deposit; case a and b), which says nothing about the wording | remaining (D8; wording unconfirmed) | NOT_RUN for the wording; the two exits: author native PASS (see the conservation row) |
| Payer-side `fund` calldata and quote-to-EIP-712 consumer for the wallet | `backend/src/gpu_marketplace/chain_relay/fund.py` (pure, no IO: `fund_calldata(Quote, signature)` with the frozen selector `0xe89bc995`, strict validation of the eight fields and of the 65-byte canonical signature shape; `quote_typed_data` for `eth_signTypedData_v4`; `quote_digest`, `quote_struct_hash`, `quote_domain_separator`; it never signs), `backend/tests/test_fund_calldata.py` (golden against quote vectors Q-001..Q-022 from `contracts/test/fixtures/c-abi/quote.json`: hashes, digest, typed data, calldata bytes, per-field negatives), `backend/tests/test_fund_anvil_native.py` (the builder calldata against the real `JobEscrow`: accepted; wrong signature, expired quote, TTL too long, signer without the role, retired signer, every changed field, wrong sender, wrong deployment, unknown provider and pause refused with the exact custom errors, balances and `totalHeld` unchanged after each) | implemented on the local branch `wip/tv3-w39-fund` (not pushed; no caller in the API or the web client) | author environment: `test_fund_calldata.py` 113 PASS (no env needed); `test_fund_anvil_native.py` 16 PASS native with Anvil 1.10.1 (skips without `GPU_MARKETPLACE_ANVIL_BINARY`, so a CI job without it reports NOT_RUN). The quote signature is made by a random in-memory TEST key that holds `QUOTE_SIGNER_ROLE`; the typed data was not signed by a real wallet or by `eth-account`/`ethers` (NOT_RUN); the payer-facing display (amount, payee, expiry) and the route that hands the typed data out are not built; `fund.py` does not compare `Quote.deployment_id` with the deployment key: the contract answers `WrongDeployment`, so the caller must check before showing the quote to the payer; conservation stays partial (no real writer yet) and late abort D8 stays open |
| Conservation across fund, bind, settle on real PostgreSQL plus Anvil | partial and disclosed: `backend/tests/test_escrow_conservation_native.py` (new) runs `fund` (the payer key sends the `fund.py` calldata) then BIND then SETTLE PAY and SETTLE REFUND, a fund that expires and `reclaimExpired`, and pause (a new `fund` and a new BIND are refused; SETTLE and `reclaimExpired` stay open) through the real Relay and the real Indexer. It asserts deposited = paid + refunded + held with paid, refunded and held read from the Indexer projection (`chain_escrows`), `totalHeld` and the escrow token balance at every step, the funding, binding and terminal event identities, and that nothing is minted or burned. Setup that weakens the evidence: the BIND and SETTLE `chain_actions` rows are inserted by the DB owner and `trg_chain_actions_settle_backstop` is switched off for the one SETTLE insert (no real B-ADMIT or B-SETTLE writer); `fund` is sent by the test, not by a wallet or API quote path; the quote signer is a TEST key; `reclaimExpired`, pause and resume are raw calldata; time is moved with `evm_increaseTime`. Not a conservation proof across the API, the Manager and a real writer. Earlier partial run: `backend/tests/test_relay_indexer_anvil_native.py` (section 1.10 row RELAY-IDX) | remaining (no real writer) | author native on the local branch: 3 PASS with PostgreSQL 16 and Anvil 1.10.1; CI skips it (no disposable cluster), so NOT_RUN there |
| Governance, pause authority, quote signer custody, rotation | PENDING / undecided | remaining (D1, D3) | NOT_RUN |
| Static analysis | see `TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md`, `TV3_C05B_FINDING_96BC6818_PACKET.md` (the `JobEscrow.sol:259` finding) and section 1.10 rows SA-259, SA-OZ, SA-GATE; 11 unresolved High/Medium | D9 approved; run done (Windows), gate FAIL; Linux run NOT_RUN | BLOCKED |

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
| Publish and readback on Anvil; no raw receipt or internal id in calldata or events | PUBLISH through the real Relay and Indexer in `backend/tests/test_relay_indexer_anvil_native.py` (case c: rows, digests and escrow states from the real Indexer, chain state agrees); the PUBLISH row is inserted by the DB owner because no granted writer exists (section 1.10 row RELAY-IDX) | implemented-on-#338 (test only) | author native PASS (W30, part of 10 PASS after W34); CI skips it (no disposable cluster). The "no raw receipt or internal id" check: NOT_RUN as a separate assertion |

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
| SETTLE and PUBLISH builder output through Relay, Indexer and a chain | `backend/tests/test_relay_indexer_anvil_native.py` (W30; section 1.10 row RELAY-IDX), with the disclosures there (DB-owner inserted rows, settle backstop trigger off for one insert) | implemented-on-#338 (test only) | author native PASS (10 PASS, 0 XFAIL after W34); CI NOT_RUN for this file |
| Quote from price, snapshot and API quote signer (D-QUOTE) | none | remaining (TV4, D1) | NOT_RUN |
| Finality, reorg, unknown outcome, readback; drain steps 1, 3, 6, 7 | partial, W43 (merged, C-ACC C05C): `backend/tests/test_relay_indexer_reorg_native.py` r1..r4 on the real Relay, Indexer, PostgreSQL 16 and Anvil 1.10.1, reusing the harness and setup disclosures of `test_relay_indexer_anvil_native.py`. Observed: a reorg above the finality depth is invisible to the Indexer and the Relay re-sends the same stored signed transaction (r1, r4); an orphaned indexed block makes the next run raise FINALIZED_REORG and quarantine the stream, later runs raise STREAM_QUARANTINED, orphaned rows are not deleted, the Relay sends nothing and the action stays PENDING (r2); a send that never reached the node resumes with the stored transaction (r3). Drain steps 1, 3, 6, 7 (operations): no evidence. Open question: should an approved operator path reset a quarantined stream? After quarantine `chain_escrows` stays PAID while the chain says BOUND (characterised in r7, not repaired, not decided) | remaining (partial) | r1..r4 PASS, author environment only (7 of 7 tests in the file passed in the run). Not run in CI: the file skips without the PostgreSQL and Anvil variables (7 skipped). Weakening disclosures: reorg is one Anvil node rewinding itself (`evm_revert`, new empty blocks), not a two-node fork; reverted transactions are dropped, not re-mined; the finality view is the test's head-2 read; the DB owner inserts BIND/SETTLE rows with the settle backstop trigger off for that insert; `FINALITY_DEPTH=2` is a test value. NOT_RUN: multi-node fork, conservation through `fund.py`, reset of a quarantined stream (no reset API in `src`), drain steps 1, 3, 6, 7 |
| Static analysis; fuzz calibration ownership | static analysis: see evidence note and section 1.10 (SA-259, SA-OZ, SA-GATE), 11 unresolved High/Medium; fuzz 512 and invariant 256x64 minimums unchanged (the new test files use 512 fuzz runs) | D9 tool approved (DEC-P3-CACC-STATIC-01); calibration stays with TV3 (C05B) per that decision | BLOCKED (static analysis) |

`C05B_TEST_MAP.md` on #338 (commit `a611188e`) removes the calldata row from NOT_RUN and adds the command and counts;
its other rows stay NOT_RUN (static analysis, Anvil, relay, indexer, wallet identity, D-QUOTE, custody, drain steps 1, 3,
6 and 7). Its "Signed-transaction negatives N-01..N-23 ... against a validator" row was not changed by that commit and
is still out of date (the validator test exists on main); this documentation-only change does not edit that file.

### 1.8 C-ACC (C05C), L1*

| Acceptance requirement | Evidence | Status | Test status |
|---|---|---|---|
| Integrated API, Manager, relay, Anvil, indexer with real roles | partial, TV3: `backend/tests/test_relay_indexer_anvil_native.py` (real Relay, real validator and manifest binding, real Indexer, PostgreSQL 16, Anvil; section 1.10 row RELAY-IDX), with test-played finalized observation and test-inserted BIND/SETTLE/PUBLISH rows. Pieces owned by others: `backend/tests/test_b_acc_native_acceptance_postgres.py` (TV2 B-ACC), `contracts/tools/verify_a02a_anvil.mjs` (TV1 A-RPC). No composed SUT (API plus Manager plus relay plus indexer) | remaining | NOT_RUN (integrated SUT). Partial run: author native only |
| Signer, capability, ACL isolation across processes | none for TV3 | remaining | NOT_RUN |
| Delta since `898dcf69`, register W24..W35 and TV1 decisions received | sections 1.0, 1.9 and 1.10 of this document | documentation | not a test |
| Dependency, license, secret disposition | section 6 of `docs/development/handoffs/phase3/TV3_C_ACC_DEPENDENCY_LICENSE_SECRET.md` (section 2 of this document keeps the earlier lockfile-only view) | PARTIAL | not a test; NOT_RUN: git history scan, image layer scan, pip-audit |
| Relay validation security disposition | section 3 of this document, status paragraph 3.4 (W44 re-read: 0 P1 new, 3 P2, 4 P3; earlier findings mostly STILL OPEN) | partial (agent-assisted); human review OPEN | not a test |
| Conservation, reorg, replay on actual stack | partial, W43 (merged, C-ACC C05C): `backend/tests/test_relay_indexer_reorg_native.py` r5..r7. r5: 3 restarts plus a tail reorg leave `chain_events` unchanged, primary key (chain_id, tx_hash, log_index) checked in `pg_constraint`. r6, r7: payer + payee + held equals `totalSupply` at every step, with fund, bind, settle. r7 also characterises that the `chain_escrows` projection stays PAID after quarantine while the chain says BOUND (operator repair not tested) | remaining (partial) | r5..r7 PASS, author environment only, single-node snapshot/revert; funding is raw calldata, not `fund.py`; not run in CI (skips without the PostgreSQL and Anvil variables); a signed-receipt or dispute path and the Manager are not involved. NOT_RUN: multi-node fork, conservation through `fund.py`, reset of a quarantined stream |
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

Decisions received after W23 (all by TV1, all scoped; none authorizes a migration, a login, a production parameter, an
activation, a merge or a delivery acceptance, and `#338` stays Draft):

| Decision (comment) | Thread | What it settles for TV3 | What stays open |
|---|---|---|---|
| DEC-P3-CFAUCET-FINISH-CALLER-01 (`7870903100`) | #338 | Finish caller option A (bounded tail step after the one `Relay.resume`, no new group, signer or service); event trigger plus durable recovery sweep; TV3 owns the sweep contract and logic, TV5 composition, TV2 persistence and discovery; G1 gas path (operator pre-funded lane, read-only readiness alarm, manual refill); read-only runtime role-check design; bounded fast, slow and stuck schedule shape only; do not reduce the 100e18 amount; replace the strict XFAIL with a real pinned round trip; Indexer rows written by the test owner are not real Indexer evidence. | All numeric schedule, lifetime, fee, gas, balance and margin values PENDING_PARAMS; funding, grants, signer provisioning, activation, Ready and merge on HOLD |
| DEC-P3-CACC-STATIC-01 (`7872290616`) | #338 | Slither 0.11.6 and ruleset CACC-SLITHER-V1 (all detectors, no allowlist, no blanket exclusion) as the official C05B/C05C Solidity gate; zero unresolved High or Medium regardless of confidence; incompatibility, missing report or skip is NOT_RUN/ERROR/BLOCKED; fuzz 512 and invariant 256x64 stay | Static analysis stays NOT_RUN or BLOCKED until a real run and independent assessment exist; no acceptance; TV5 integrates one CI step |
| DEC-P3-TV3-CACC-MANIFEST-02 (`7881129337`) | #338 | (1) `JobEscrow.sol:259` finding `96bc6818`: option A, candidate false positive, not an approved waiver, TV3 supplies the regression, TV5 reviews independently, TV2 may give a second reading, then TV1 confirms; no source rewrite or suppression. (2) OpenZeppelin: per-finding dispositions, no blanket exclusion, no path filter, no downgrade; reviewer confirmation and TV1 approval before any disposition is recorded. (3) CACC-SLITHER-V1 confirmed as the official gate (not the red result): reconcile 101 vs 102 detectors, verify the lock and platform markers, wrapper negative tests, Linux run, one CI step by TV5. (4) D2: TV3 is technical producer and validator of a disposable Anvil manifest, TV5 composes, TV1 approves the final actual manifest and separately any Sepolia rehearsal, custody or activation; synthetic manifests are never promoted. | Individual finding approvals and the actual manifest acceptance pending evidence; no merge, activation, live-chain deployment, new ACL or delivery acceptance |
| DEC-P3-AIDX-FAUCET-IDENTITY-01 (`7883820803`) | #338 | TV1 delegated to TV3 the narrow A-IDX decoder fix: populate `FinalizedEvent.action_id` from `claim_id` and `action_digest` from the decoded digest for the validated faucet payload; no ABI, migration, ACL, persistence workaround or 0022 guard relaxation; RED then GREEN decoder tests; native Indexer plus Relay plus ClaimFinisher plus sweeper integration; the two strict XFAILs become ordinary passing tests; assess existing NULL rows and report a scoped repair proposal if replay cannot reconcile them; pinned 100e18 reported separately until native evidence exists | Decoder fix authorized, root cause supported, not accepted; TV5 verifies caller and compose integration, TV2 confirms guards and persistence unchanged; no merge, activation, live transaction or migration |

Earlier decisions the above rest on, listed only so they are not lost: DEC-P3-FINAL-DEPENDENCIES-01 (`7864150831`),
`7866247415` (0031 design confirmed, SQL/ACL G3 HOLD), DEC-P3-CCOMPARE-READER-01 (`7866577102`),
DEC-P3-BDIS-0031-DESIGN-01 (`7867026526`) and DEC-P3-TV2-FINAL-G3-02 (`7867353195`). Note: the "D1, D2, D3" inside
`7867026526` are the 0031 design decisions (downgrade, independent identities, restore runbook), **not** the D1..D3 of
section 4.3.

### 1.10 Register W24..W35 (since `ed92cb4b`), base `7cc0ce84`

Every item exists only on #338 (or, where stated, only on a local unpushed branch); none is on `origin/main`. Status
values in this table: **IMPLEMENTED** (the file exists on the #338 tree), **BLOCKED** (a gate is red or an input is
missing), **PENDING_OWNER** (the next step is another person's decision or work), **NOT_RUN** (no run exists for #338).
"Author native" means the TV3 author ran it on a disposable PostgreSQL 16 cluster and Anvil 1.10.1 and no second reviewer
re-ran it; CI never runs the native files (no disposable cluster, no Anvil variable), so their CI status is `NOT_RUN`.
Test counts are copied from the reports W27..W35 and the head report `7885935485`; I re-ran none of them.

| Row | Acceptance item | Deliverable path | Evidence (as reported) | Status | Owner of the remaining step | Governing TV1 decision |
|---|---|---|---|---|---|---|
| A-IDX | `FaucetClaimMinted` identity: the Indexer decoder carries `action_id = claim_id` and `action_digest = digest`, so the 0022 close guard can close the `MINT_CLAIM` action | `backend/src/gpu_marketplace/chain_index/domain_events.py` (one mapping line for `_FaucetPayload`), `backend/tests/test_chain_index_domain_events.py` (+5 tests), `backend/tests/test_chain_index_batch.py` (golden changed on purpose), `backend/tests/test_relay_indexer_anvil_native.py`. Narrow branch `feat/tv3-aidx-faucet-decoder` `f3e00485` (tree `4eff0025`, on main `6f16290d`), merged into the aggregate as `7cc0ce84`; earlier equivalent commit `8cdfd1c8` (W34, merged as `0047836b`). No ABI, migration, ACL or guard change | RED then GREEN decoder (W34): 2 new tests failed before, `test_chain_index_domain_events.py` 28 passed after; negatives keep their codes. Author native: `test_relay_indexer_anvil_native.py` 10 passed, 0 failed, 0 XFAIL (`test_a1`, `test_a2` are ordinary passing tests, `a3` to `a6` added: replay, wrong digest and id, below depth, indexed but unclosed). `a2` uses the real Indexer, Relay, `ClaimFinisher` and `FinishSweeper.run_cycle`: pair persisted, action SUCCEEDED v2, claim MINTED v2 once. Without the cluster variables: chain_index tests 144 passed, 65 skipped (W34); head report re-run of the chain_index modules, manifest and builder tests 117 passed, 10 skipped. Amounts are pinned/100; the 100e18 case is not claimed. Fast CI job level on `7cc0ce84`: success (section 0, CI-338c) | IMPLEMENTED; not accepted | TV5: real caller and compose integration on the exact revision, ACK. TV2: confirm persistence and guards unchanged. TV1 and TV2: **existing NULL rows risk** - `chain_events` is append-only (0020: no UPDATE or DELETE grant, history at or below the checkpoint takes no new event), so a `FaucetClaimMinted` row already persisted with NULL `action_id` and `action_digest` cannot be corrected by replay and no rebuild path was found; if any exists outside a disposable database a scoped repair proposal is needed (none exists, none claimed). 0020 deployment is stated as not authorized, so likely no such rows | DEC-P3-AIDX-FAUCET-IDENTITY-01 (`7883820803`) |
| RELAY-IDX | Relay plus real Indexer integrated evidence: BIND, SETTLE PAY and REFUND, PUBLISH, MINT_CLAIM, tamper, wrong lane, replay, lost send answer | `backend/tests/test_relay_indexer_anvil_native.py` (one file, no `src`, migration or workflow change) | W30: wired with no source edit: `PostgresRelayStore`, `PostgresChainActionStore`, `Relay` with a test-only in-memory lane key per role, the real validator and 5-role manifest binding, `JsonRpcReadClient`, `PostgresChainIndexStore`, `BoundedEscrowIndexer` (3 streams), alembic head. At W30: 4 PASS and 2 strict XFAIL (A-IDX defect), 30 s. Now 10 PASS, 0 XFAIL (row A-IDX). PASS: (b) BIND then SETTLE PAY and REFUND, (c) PUBLISH (rows, digests and escrow states from the real Indexer, chain agrees), (d) tampered digest (`ChainValueError`), wrong lane and altered calldata (`VALIDATION_REFUSED`, no attempt, no send, no nonce used), replayed action id (contract `ActionIdUsed`), lost send answer (`SEND_UNKNOWN`, restarted relay `RECORDED` without a resend, then `CLOSED`), only lane keys sign. Without the environment: all skipped with one shared NOT_RUN reason | IMPLEMENTED (test only); evidence weakened by the disclosures below | TV5 composes the real caller; TV1/TV2: B-ADMIT and B-SETTLE writers and the real settle freshness bound and BIND digest derivation, before a real SETTLE enqueue can be integrated | DEC-P3-CFAUCET-FINISH-CALLER-01 (`7870903100`, "test-owner-written Indexer rows are not real Indexer evidence"), DEC-P3-AIDX-FAUCET-IDENTITY-01 |
| RELAY-IDX-D | Setup disclosures of RELAY-IDX (they weaken the evidence; do not drop them) | same file | (1) The BIND, SETTLE and PUBLISH action rows are inserted by the DB owner: no granted writer exists, and PUBLISH has none. (2) The SETTLE insert needs the settle backstop trigger `trg_chain_actions_settle_backstop` (0027) switched off for that one insert in the disposable database, because it fails closed on PENDING_PARAMS (freshness bound, BIND digest derivation) and a full job and intent fixture. (3) The finalized observation, the `ValidationContext` and the setup calls are test-played. (4) Payer credit in cases (b) and (d) is one raw `mintClaim`. (5) Depth 2, lease, RPC bounds and the pinned/100 amounts are test values. Not covered: GPURegistry stream and provider actions, replacement and fee bump, reorg, real B-ADMIT and B-SETTLE writers | disclosure | TV1/TV2 for writers and parameters | `7870903100` |
| SA-259 | `JobEscrow.sol:259` finding `96bc6818` (Slither `unused-return`, `ECDSA.tryRecover` third return `errArg` dropped; `err` and the role are checked) | `docs/development/handoffs/phase3/TV3_C05B_FINDING_96BC6818_PACKET.md`, `contracts/test/JobEscrowQuoteSignature.t.sol`; `contracts/src` untouched (scanned tree `c0132ac0`, unchanged since) | W31, author native: new file 19/19 PASS (4 fuzz at 512 runs), full `forge test` 219/219 in 26 suites, 0 failed, 0 skipped, `forge fmt --check` and `forge build` PASS. Each refusal asserts the exact `InvalidQuoteSignature` error, no log and an unchanged state snapshot. **Mutation finding:** dropping the `err != NoError` term does not fail the first 18 tests because `address(0)` holds no role; a test that grants the role to `address(0)` through governance kills that mutant, so the `err` check is load-bearing only in that misgrant case and the false-positive argument is conditional. The packet states a **candidate false positive, NOT an approved waiver**; no suppression, no source rewrite | BLOCKED (finding unresolved; counts in the 11) | TV5: independent review and re-run of the new test and the full suite on the exact candidate; TV2 optional second reading; then TV1 confirms or rejects the narrow disposition | DEC-P3-TV3-CACC-MANIFEST-02 section 1 (option A); DEC-P3-CACC-STATIC-01 |
| SA-OZ | The 10 OpenZeppelin 5.6.1 `Math.sol` findings (1 High `incorrect-exp` in `mulDiv`, 8 `divide-before-multiply` in `mulDiv`, 1 in `invMod`) | `docs/development/handoffs/phase3/TV3_C05B_OZ_FINDINGS_PACKET.md`, `contracts/test/OzMathMulDivDifferential.t.sol`, `contracts/tools/static-analysis/dispositions.json` (**empty**) | W32: all 10 vendor ids listed individually (detector class, impact and confidence, `Math.sol` lines, groups A, B, C). Lock integrity matches the registry tarball and `Math.sol` is byte-identical to the installed file. **Reachability** (AST call graph over all 35 compiled sources): no first-party use of `Math`; nothing outside `Math.sol` calls `mulDiv`, `invMod`, `mul512`, `mulShr`, `modExp` or `invModPrime`; only `min`, `log10`, `log256`, `clz`, `saturatingAdd` are used; so the 10 are not reachable from first-party code. This is evidence, not a waiver. **Differential test:** 18/18 PASS at 512 fuzz runs each against an independent 512-bit reference (author native). **Comparison with the upstream git tag `v5.6.1`: NOT_RUN.** Gate result unchanged: 83 findings, exit 1, 11 unresolved, **BLOCKED**; no baseline, no path filter | BLOCKED | TV5 (optional TV2): confirm each of the 10 rows, decide whether the reviewer does the `v5.6.1` tag comparison; then TV1 approval before any `dispositions.json` entry | DEC-P3-TV3-CACC-MANIFEST-02 section 2; DEC-P3-CACC-STATIC-01 |
| SA-GATE | Gate reconciliation of CACC-SLITHER-V1 | `docs/development/handoffs/phase3/TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md` (section 6), `contracts/tools/static-analysis/` (`run_slither.mjs`, `run_slither.test.mjs`, `requirements.lock`, `slither.config.json`, `reports/cacc-slither-v1.json`) | W32: **101 listed versus 102 run** is the hidden example detector `backdoor` (explicit skip in `--list-detectors-json`; ran minus listed is `{backdoor}`, listed minus ran is empty, none skipped). **Lock: 48 packages, 1850 hashes**, all hashed, regeneration identical bar the header, 3 marker packages (`cytoolz`, `toolz`, `pywin32`); the older "50" was a miscount (48 locked, 48 installed on Windows, 47 expected on Linux). **Wrapper: `node --test` 35/35 PASS** (13 old, 22 new), author native. Rerun of the real gate reproduces the committed report byte for byte. **Linux run: NOT_RUN** (no host); the exact CI step and expected evidence are in evidence section 6.4. Open: tighten the wrapper to `ran == shipped + {backdoor}` instead of `ran >= shipped` (proposed, not changed). Full `forge` suite for this commit NOT_RUN | BLOCKED (gate red; Linux run NOT_RUN) | TV5: add one focused CI step in the contracts job (Python 3.13, `uv pip install --require-hashes --no-deps -r requirements.lock`, `node tools/static-analysis/run_slither.mjs`), no `continue-on-error`; TV1: coordinate shared workflow policy; rerun on the final candidate and exact RC | DEC-P3-CACC-STATIC-01; DEC-P3-TV3-CACC-MANIFEST-02 section 3 |
| D2-MANIFEST | Disposable Anvil deployment manifest, producer and validator | `contracts/tools/produce_disposable_manifest.mjs`, `backend/src/gpu_marketplace/common/a_rpc_disposable_manifest.py`, `backend/tests/test_a_rpc_disposable_manifest.py`, `docs/development/handoffs/phase3/TV3_D2_DISPOSABLE_MANIFEST.md` | W33, author native: 16 PASS on a real Anvil 1.10.1 (produce, validate OK, each drift fails closed; 17 typed failure codes, `release_ready` always false); 173 PASS together with `test_a_rpc_manifest` and `test_a_rpc_chain_verifier`; without `anvil` on PATH 16 skipped with one shared NOT_RUN reason. Full backend suite and Linux run: NOT_RUN. **Synthetic, disposable, chain 31337, Anvil's own unlocked test accounts, no key written; it is NOT the final actual manifest and must not be promoted.** The deployment id is new on every reset or redeploy (so no sample is committed). Wiring of relay, indexer and wallet to the manifest is not claimed | IMPLEMENTED (producer and validator); the final actual manifest does not exist | TV1 approves the final actual manifest, the route and the id derivation and separately any Sepolia rehearsal, custody or activation; TV5 composes relay, indexer, wallet challenge and quote domain from the one validated manifest and passes `forge_out_dir` where the compiled-hash check is required | DEC-P3-TV3-CACC-MANIFEST-02 section 4 |
| PIN-100 | Pinned 100e18 faucet round trip (store bound, cap 500e18, concurrent claims, restart, `STILL_OPEN`, stuck fairness, lost send answer) | `backend/tests/test_faucet_pinned_anvil_native.py` and edits to `backend/tests/faucet/test_faucet_anvil_native.py` exist **only** on the local unpushed branch `trial/tv3-faucet-100e18` (HEAD `db74f578`, tree `48e0fb0e`, on `de9802a5` = aggregate `7cc0ce84` plus #337 `f9e8e96b`). Neither is in this tree | W35, author native, on that trial branch only: all 8 cases PASS (1 one 100e18 claim and Indexer pair, 2 five claims = 500e18 and sixth `CAP_REACHED`, 3a and 3b concurrency, 4 replay, 5a and 5b restart and lost commit, 6 `STILL_OPEN` bounded, 7 stuck claims do not starve newer ones, 8 lost send answer); new file 10 passed; with the Anvil and relay-indexer files 20 passed. W35 finding: the old strict XFAIL never reached the BIGINT bound, it failed on a `TypeError` (`PostgresUnitOfWork` missing `lock_timeout_ms` and `statement_timeout_ms`), fixed in the trial `test_0`. Not covered: cooldown expiry after 86400 s. **For #338: NOT_RUN** (it depends on #337: `PostgresReservedClaimDiscovery`, `read_reserved_page`, the uint256 `mint_amount` bound). In this tree the strict XFAIL `test_0` is still present and the 100e18 case is **not claimed** | NOT_RUN for #338 | TV2: #337 (the head has moved since `f9e8e96b`); TV3: bring the evidence into the candidate after #337 lands and re-run on the final head | `7870903100` section 4 (do not reduce the amount; replace the strict XFAIL); `7881129337` (TV2 asked to ACK the pinned 100e18 store fix) |
| DISC-PORT | RESERVED-claim discovery port, `bc465e40` an ancestor of `7cc0ce84` (checked with `git merge-base --is-ancestor`), and the TV2 adapter on #337 | `backend/src/gpu_marketplace/faucet/discovery.py`, `backend/tests/faucet/test_discovery_port.py` (narrow branch `feat/tv3-faucet-discovery-port`). Adapter: `PostgresReservedClaimDiscovery` in `backend/src/gpu_marketplace/repositories/faucet_discovery.py`, **on #337, not in this tree** | Port contract (W27): `list_reserved(deployment, after, limit)` returns a page of `(claim_id, version, expires_at)` with a key cursor that survives rows vanishing between pages, no lock after return. Port tests are part of `tests/faucet` 285 passed, 10 skipped (W27, author native); no separate count is claimed. The adapter on the real schema and the Manager login: NOT_RUN for #338. The test-played SQL in the A-IDX native test is not the adapter | IMPLEMENTED (port); PENDING_OWNER (adapter) | TV2: confirm the persistence contract and that the 0022 guard is unchanged by the A-IDX mapping; adapter lands through #337 | `7870903100` section 1 (TV2 owns persistence and discovery) |
| SWEEP | Finish caller option A: `FinishSweeper.run_cycle` after `Relay.resume`, bounded asks, page reads, elapsed time and consecutive failures; stuck alarm | `backend/src/gpu_marketplace/faucet/finish_sweep.py`, `backend/tests/faucet/test_finish_sweep.py`, proposal `docs/development/handoffs/phase3/TV3_C_FAUCET_FINISH_CALLER.md` (still headed "PROPOSED", not edited here) | W27, author native, red first: 46 sweep tests PASS; `tests/faucet` 285 passed, 10 skipped. No defaults, only ceilings; bad config raises `SweepConfigRefusal`; elapsed time is checked between steps only and a blocked finish or page read is not interrupted (no hard interruption claimed, as `7870903100` requires); `STALE_VERSION` is treated as `STILL_OPEN`; the stuck alarm dedupe is per process with no durable state. NOT_RUN in W27: the 10 Anvil and PostgreSQL faucet tests, the Manager loop, real latency and finality. The real sweeper was later run natively in A-IDX `a2` and in the PIN-100 trial | IMPLEMENTED (not composed) | TV5: call `run_cycle()` after `Relay.resume` in its own `try`, optional `hint_closed`; all schedule, budget and margin numbers PENDING_PARAMS (TV1 after measurements) | `7870903100` |
| ROLE-CHECK | Read-only runtime role check of the FAUCET_MINTER signer against the pinned manifest | `backend/src/gpu_marketplace/faucet/role_check.py`, `backend/tests/faucet/test_role_check.py` | W27, author native: 32 PASS; any pending admin transfer counts as drift (fail closed). Real chain role reads and an adapter that maps role names to ids: NOT_RUN | IMPLEMENTED (not composed) | TV5: run `check_faucet_signer_roles` at start and per interval and block the lane on any non-None result; no automatic grant or repair | `7870903100` section 2 |
| CI-338c | Aggregate CI on the final head | run `50612590892` on `7cc0ce84` (job level), run `50606627853` on `0047836b` (same tree, success) | 14 jobs success, 5 skipped, 0 failed (section 0). Per-test results not read. The native files above are skipped in CI. **Not claimed:** Full CI for `7cc0ce84`; delivery acceptance | job-level PASS; Full CI is on `0047836b` only | TV1: final Full CI on the completed candidate | `7872290616` ("Fast CI is not Full CI"), `7883820803` |

Not covered by any row above (all NOT_RUN, unchanged): a composed system under test, Sepolia, TLS and private-network
proof for the reader, R291-03 on real PostgreSQL, real Indexer measurements, real-schema and real-role proof for the
readiness read, wallet identity against the registry payee, and any production parameter. No row above is an
acceptance, a waiver or a landing approval.

## 2. C-ACC dependency, license and secret disposition

Sources: local files only (`contracts/package-lock.json`, `frontend/package-lock.json`, `backend/uv.lock`,
`backend/pyproject.toml`, `simulator/uv.lock`, `.github/workflows/ci-cd.yml`). No network call, no install, no scanner.

### 2.1 Inventory

| Lockfile | Format | Packages | Direct dependencies (locked version) |
|---|---|---|---|
| `contracts/package-lock.json` | npm lockfileVersion 3 | 2 | `@openzeppelin/contracts` 5.6.1 (runtime, Solidity source), `@noble/hashes` 2.5.0 (dev, used by `contracts/tools/check_digests.mjs` tooling) |
| `frontend/package-lock.json` | npm lockfileVersion 3 | 147 | `react` 19.3.1, `react-dom` 19.3.1, `vite` 8.3.7, `@vitejs/plugin-react` 6.1.2, dev: `@types/node` 24.19.2, `@playwright/test` 1.64.1, `@testing-library/react` 16.3.3, `@testing-library/jest-dom` 6.9.1, `@types/react` 19.3.0, `@types/react-dom` 19.3.0, `jsdom` 27.4.0, `typescript` 5.9.3, `vitest` 5.0.5 |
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

The license table that stood here is replaced by section 6 of
`docs/development/handoffs/phase3/TV3_C_ACC_DEPENDENCY_LICENSE_SECRET.md`. Status: PARTIAL. That note read licenses
from lock-exact metadata; the earlier lockfile-only text is no longer repeated here. Correction: `@types/node` 24.19.2 is
a devDependency (`frontend/package.json`), not a runtime dependency. Still NOT_RUN: git history scan, image layer scan,
pip-audit.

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
| G-DEP-3 | Contract static analysis approved (D9, Slither 0.11.6; gate confirmed in DEC-P3-TV3-CACC-MANIFEST-02) but 11 High/Medium findings are unresolved; packets exist (section 1.10, SA-259 and SA-OZ) and `dispositions.json` is empty | TV5 (independent review), TV1 (disposition) | independent confirmation of each of the 11 rows, then TV1 approval; Linux run; CI step by TV5 |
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

### 3.4 Status after the W44 re-read (read-only, base `14c76625`)

Agent-assisted, not a human review. The full W44 report is not in the repository; this paragraph is the only copy here.
W44 read `chain_relay/{transaction_validation,relay,signing,bind,settle,publish,runtime}.py` at `14c76625`;
`transaction_validation.py` (`9cde7e8f`, 535 lines) and `test_relay_manifest_binding.py` were unchanged, so no earlier
finding could be fixed by those files. Status of the earlier findings as W44 states it: R-1 STILL OPEN; R-2 STILL OPEN
(23 of 313 mutations run); R-3 STILL OPEN, CHANGED (no producer of `RelayManifestBinding`, `AttemptFeeAuthority` or
`VerifiedActionObligation` exists in `backend/src`, so the A-COMP `hasRole` readback cannot be confirmed from this tree);
R-4 STILL OPEN; R-5 STILL OPEN (fee cases NOT_RUN, PENDING_PARAMS); R-6 STILL OPEN (out of scope, A-RPC); R-7 STILL
OPEN (defensive only); R-8 STILL OPEN (P11, P14, P15 have no named test); R-10 STILL OPEN (note); R-11 FIXED as a NOTE
(W23, C-PREFLIGHT; not re-run by W44); R-12 CHANGED (now reviewed, see N-A..N-C). New findings: 0 P1, 3 P2 (N-A:
`relay.py:260-278` catches only `CommitOutcomeUnknown` and `RelayTransactionValidationError`; N-B: `relay.py:608-625`
`_broadcast` compares only the signed bytes after `authorize_send`; N-C: `transaction_validation.py:448-454`,
`relay.py:565-566` a deterministic fee mismatch re-signs on every retry) and 4 P3 (N-D SETTLE decision range in
`validate_action`; N-E zero max fee accepted; N-F replacement may change the gas limit; N-G `bind_action` and
`publish_action` do not check the `DeploymentKey` type). No P1 was found. W44 ran read-only `pytest tests/test_a_relay.py
tests/test_a_relay_runtime.py tests/test_relay_manifest_binding.py tests/test_signed_tx_vectors_consistency.py
tests/test_chain_ports.py`: 528 passed, 0 failed (PASS). PostgreSQL, Anvil and the native Relay tests: NOT_RUN; ruff:
NOT_RUN (no file touched). Questions: TV1/TV2, where is the BIND/SETTLE/PUBLISH obligation match enforced (R-1) and where
are the manifest binding and the `hasRole` readback built (R-3); owner, fee ceilings and the replacement bump (R-4, R-5,
N-E, N-F), still PENDING_PARAMS. This is not independent human review and is not an approval.

## 4. Risk, rollback and proposed landing order

### 4.1 Risks by delivery

| Delivery | Main risk | Rollback |
|---|---|---|
| C-TOKEN, C-ANCHOR (contracts) | static analysis BLOCKED (11 unresolved High/Medium, none waived, Linux run NOT_RUN); deployment manifest and custody missing; contracts are frozen-ABI so any change is a new deployment | contracts are unwired; reverting a docs or test commit has no runtime effect; a bad deployment is handled by a new `deploymentId` (ROLES_DEPLOYMENT section 3), not by editing |
| C-WALLET | the adapter exists only on #338 and has no UI caller; router unmounted; per-process limiter; no browser run | nothing is active; reverting the adapter files has no runtime effect |
| C-FAUCET | the sweep and role check exist but are not composed into the Manager (TV5), the gas path is a runbook only, daily cap and schedule PENDING_PARAMS; the 100e18 evidence is not in #338 and depends on #337; already persisted `FaucetClaimMinted` rows with NULL identity columns, if any exist outside a disposable database, cannot be repaired by replay (append-only `chain_events`), so a scoped repair proposal (TV1, TV2) would be needed; the Anvil test in this tree runs on scaled amounts and is skipped in CI | store and service are inert; the Anvil test and the proposal document are additive (revert the two commits); migration `0030` follows the TV2 migration rules (not changed here) |
| C-ESCROW | SETTLE builder not on main; late-abort wording unconfirmed; conservation unproven on a real stack | `settle.py` is a pure module with no caller on main; reverting its merge has no data effect |
| C-COMPARE | no protected source; resolver stays fail-closed (`CAPABILITY_UNAVAILABLE`); TV2 `0031` and G3 pending; the reader service has no caller, no listener and no Compose unit; every numeric parameter is PENDING_PARAMS | keep the default provider; do not apply any reader role; `protected_reader.py`, `protected_reader_deadline.py` and `reader_*.py` are unwired; reverting the merge commits removes them with no data effect |
| C-PREFLIGHT | validator coverage 23 of 313 (R-2); the #294 calldata test uses a copy of the vector that can drift; SETTLE and PUBLISH not run through Relay and a chain | test-only additions; reverting loses evidence, not behavior |
| C-ACC | integrated suite cannot exist before A-COMP, B-SETTLE, E-INTENT, E-JOB; licenses and scans OPEN; the manifest is synthetic; the relay plus Indexer evidence rests on DB-owner inserted rows and a disabled settle backstop trigger for one insert | documentation and test-only additions; the one-line decoder change reverts with the merge commit of `feat/tv3-aidx-faucet-decoder` (the two native tests would then fail again) |

Cross-cutting: this document makes no claim of acceptance. Any L3 acceptance still needs the two-reviewer path in
`docs/development/team-contribution-rules.md`, and a new commit renews confirmations.

### 4.2 Proposed landing order (TV3 view, for TV1 to confirm)

1. #338 dependency content in this order: `chain_relay/settle.py` plus tests plus its handoff (consumers TV2 B-SETTLE, TV5
   E-JOB/E-INTENT, TV1 A-RUN ordinary-merge the same commits), then `repositories/protected_reader.py` and its test only after TV2's `0031` G3 decision (it has no consumer until then).
2. PUBLISH builder with golden vectors (C-ANCHOR), same pattern as `bind.py` and `settle.py` (implemented on #338).
3. C-PREFLIGHT: the #294 calldata test is on #338; still to do: full `forge test` on the exact final head, validator coverage per R-2, settle and publish through Relay and a chain, the stale validator row of `C05B_TEST_MAP.md`.
4. C-WALLET frontend adapter (injected EIP-1193 provider) for TV5 E-UI (implemented on #338).
5. C-FAUCET: the Anvil round trip, the sweep, the role check and the A-IDX decoder fix are on #338 (scaled amounts there); the pinned amount needs #337 (TV2 bound fix and adapter), then the 100e18 trial evidence has to be brought into the candidate; the sweep composition is TV5's. The reader service and client (C-COMPARE) land only after TV2's `0031` and TV5's composition are accepted, together with the pair-contract reader.
6. Static-analysis dispositions: independent review (TV5) of `96bc6818` and the 10 OpenZeppelin rows, then TV1; Linux run and CI step; the final actual manifest for TV1 approval.
6a. This crosswalk and its dispositions to TV1 for the C-TOKEN, C-ANCHOR, C-ESCROW acceptance check.
7. C-ACC integrated suite last, after A-COMP, B-SETTLE, E-INTENT, E-JOB land (TV5 is final system integration lead per DEC-P3-FINAL-INTEGRATION-01).

### 4.3 Open decisions D1..D9 (copied from the TV3 final audit, section 3, with status)

Status basis (W36 addendum): the TV1 comments `7870903100`, `7872290616`, `7881129337` and `7883820803` changed D2, D4, D6
and D9 as shown in the rows below; D1, D3, D5 (numbers) and D8 still have no TV1 answer. The W23 paragraph that follows is
kept as written and is superseded where a row below says so.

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
| D2 | Chain identity | Which `chain_id`, `deploymentId`, contract addresses and block-explorer manifest are the single source for the Anvil profile, and who produces the deployment manifest that the relay, the wallet challenge `chain_id` and the quote domain all read? May the wallet challenge be bound to the same manifest value, with no separate configuration? | PARTLY ANSWERED (W36): DEC-P3-TV3-CACC-MANIFEST-02 section 4 assigns TV3 as producer and validator of a disposable Anvil manifest, TV5 composes the relay, indexer, wallet challenge and quote domain from the single validated manifest, TV1 approves the final actual manifest. The synthetic manifest exists (section 1.10 D2-MANIFEST); the final actual manifest and the Sepolia and custody decisions are open |
| D3 | Role separation | Confirm in `ROLES_DEPLOYMENT.md` terms: separate keys and separate relay lanes for the six service roles, and DEFAULT_ADMIN and PAUSER held by a different holder than any service key. Who holds the `JobEscrow` admin and pauser, and may the faucet signer be the same machine as the settlement signer? | OPEN (no TV1 answer; the binding already refuses a shared holder or lane per role; custody and admin holders undecided) |
| D4 | Fee and gas | Which account funds gas for the relay and for each lane on Anvil/Sepolia, what is the gas-price and gas-limit policy and the replacement-fee bump, and who owns the separate faucet gas path declared outside C-FAUCET (decision D2 in `handoff/TV3.md`)? | PARTLY ANSWERED (W36): DEC-P3-CFAUCET-FINISH-CALLER-01 selects G1 (operator pre-funded FAUCET_MINTER lane, read-only readiness alarm, manual refill) and confirms TV5 for gas and composition; actual funding, the replacement-fee bump and all gas numbers stay PENDING_PARAMS, TV1 approves funding separately |
| D5 | Freshness parameters | Values or owners for: chain-time freshness bound for `chain_time` in the faucet, quote TTL and registry pin freshness, finality depth for BIND/SETTLE/PUBLISH, and wallet challenge lifetime, body limit and rate-limit numbers (all PP). | OPEN (PENDING_PARAMS). Partial: the design shape of the registry evidence-age bound is approved (DEC-P3-DCATALOG-FRESHNESS-01), no number; the other items have no answer |
| D6 | Faucet finish caller | Which Manager process calls `ClaimFinisher.finish`, and what is the retry schedule for a `STILL_OPEN` claim? Daily cap and claim lifetime values? | ANSWERED IN PART (W36): option A selected by DEC-P3-CFAUCET-FINISH-CALLER-01 (`7870903100`); retry schedule, daily cap and claim lifetime values PENDING_PARAMS |
| D7 | C-COMPARE authority | Is a dedicated protected-reader database identity with column SELECT only on `simulation_references`, `signed_results`, `disputes`, plus a database-maintained `evidence_version`, accepted as the capability (TV2 proposal 7811377723)? If not, is resolution to stay deferred for the MVP release? | ANSWERED IN PART by TV1: design selected (option A, narrow Manager `SELECT(job_id, evidence_version)`, isolated NOLOGIN reader group); DEC-P3-CCOMPARE-READER-G3-02 (7868290745) accepts the column list and the pair `EvidenceVersion`, approves two scoped inert grants (CONNECT on the database, USAGE on schema `public`) for `gpm_evidence_reader`, and selects IPC option B with an isolated process (TV5 composes). Still open: executable 0031 SQL/ACL (TV2 packet, G3 HOLD), any login or membership, the real pair recheck and R291-03, parameters, activation |
| D8 | Late abort | Is a no-Job abort that ends in `settle` with the REFUND decision the intended meaning of "late abort" in C-ESCROW, with no separate contract function? | OPEN (no TV1 answer) |
| D9 | Static analysis | Which static-analysis tool and version, if any, is approved for C-PREFLIGHT, and is the fuzz calibration part of C05B or A07B? | ANSWERED by DEC-P3-CACC-STATIC-01 (7872290616): Slither 0.11.6, ruleset CACC-SLITHER-V1, confirmed again in DEC-P3-TV3-CACC-MANIFEST-02 section 3. TV3 run: gate FAIL (BLOCKED, 11 unresolved High/Medium), see `TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md` and section 1.10; fuzz calibration ownership stays with TV3 (C05B) per the decision |

New questions raised by this document (not part of D1..D9): R-1 (where the BIND/SETTLE/PUBLISH obligation match is
enforced), R-3 (who verifies on-chain role holding before a manifest binding exists), G-LIC-1..3 and G-DEP-1 (license and
dependency dispositions).

## 5. What was not done

- No test, build, audit, scanner, Foundry or Anvil command was run for this document or for its W23 revision. All "PASS"
  entries are either CI job conclusions read from GitHub for the runs named in section 0, or results labelled "author
  native" copied from the W14..W22 reports.
- Per-test results, JUnit artifacts and CI log text were not read.
- No source, test, migration, vector, ABI, workflow or lock file was changed.
- W36 revision: no test, build, audit, scanner, Foundry, Anvil or PostgreSQL command was run. Every result in section
  1.10 is quoted from the head report `7885935485` or from the reports W27..W35 and labelled author native, or is a CI job
  conclusion read with `gh` (runs `50612590892` and `50606627853`). The one command run for this revision is a link and
  path check of this file. I did not re-read per-test CI results, JUnit artifacts or CI logs; I did not run the 100e18
  trial branch, which is local to the author and not part of #338; I could not verify the upstream `v5.6.1` tag
  comparison (NOT_RUN in the packet) or any Linux Slither run (none exists).
- The W23 revision checked file paths with `git ls-files` and issue comments with `gh api` (read-only); it did not read
  per-test CI results, JUnit artifacts or CI logs, and did not re-run any author-native result.
