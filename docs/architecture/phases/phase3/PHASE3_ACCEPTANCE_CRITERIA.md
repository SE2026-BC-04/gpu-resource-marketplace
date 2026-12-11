# Phase 3 Acceptance and Evidence Matrix

**Version:** v0.2 / 2026-12-02  
**Package revision:** FPC-D01..06 A remediation (2026-12-02); resulting exact revision pending TV1 re-review. Historical approval labels apply only to pinned texts.
**Owner proposed:** TV1 + all owners  
**Status:** DRAFT / TV1_ACCEPTANCE_V0.2_AND_AC_ADD_01_APPROVED_AT_d55db49d / CODE_HOLD / DO_NOT_MERGE  
**Evidence:** design only; structural traceability checked; all new application/acceptance tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

Reviewed proposal: PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`. TV1 accepted Task Assignment v0.3 and selected AC-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`, with additional direction permitting task grouping to optimize time. See [Acceptance Criteria v0.2](PHASE3_ACCEPTANCE_CRITERIA.md). This records TV1 direction and exact previous-text acceptance, not acceptance of revised text, actual test results, specialist/independent/stakeholder approval, ACK, code, runtime, merge or deployment permission.

All cases NOT_RUN. Map to requirements matrix; this is proposed minimum, not replacement for original FR/NFR test design. The detailed v0.2 sections below and original normative sources control exact pass oracles; earlier alignment sections retain historical decisions, not actual test evidence. Use disposable DB/Anvil/object storage, deterministic seed, actual non-superuser roles, exact source/tree and CI run. No simulated PASS labels. 
| Group | Scenario and pass oracle |
|---|---|
| R01 | Worker creates/edits own valid listing; cross-owner forbidden; catalog and key readiness accurate |
| R02 | DB-backed FIFO head blocked, capacity/pause/cancel/allocate races; never overallocated; one winner; release once |
| R03 | validated submission creates one QUEUED Job and protected reference, wrong owner/paused invalid rejected |
| R04 | deterministic happy/failure/fallback, running completes across restart, timestamps/fault categories correct |
| R05 | signed V1 vectors, tamper, wrong key/context/attempt, replay, rotation/fence; no invalid reputation or double effects |
| R06 | dispute at cutoff-1us accepted, at/after reject, duplicate/ownership/eligibility checks; expected mismatch upheld, match rejected; unchanged receipt; retry once |
| R07 | lifetime counters correct, zero denom N/A, corrected effective delta once, retention does not decrement |
| R08 | 23d boundary and active jobs; OPEN hold, missing marker repair, warning <=1h, critical at detected_at+24h while unresolved, 15min retry healthy, expired purge <=1h after resolve |
| R09 | all three roles browser + API ownership, read-only Admin, dashboard polls actual data |
| R10 | 736 active VUs for ADR-007 10min steady state, fixed seeded workload and environment, read p95 <=2s, submit <=3s, unexpected 5xx <1%; record p95/throughput/queue/errors, no invariant breach. Async quote/admission latency reported separately; do not weaken baseline workload |
| R11 | kill Manager/Simulator/indexer with queued/running/pending, DB durable; recover runnable target <=120s, no duplicated allocations/terminal/reputation; chain liveness separately measured |
| R12 | auth 401/403, object ownership, oracle hidden, secret/log scans, RBAC negatives |
| R13 | fresh Compose setup, lint/typecheck/unit/integration/E2E, external configs, CR response evidence <=18h |
| R14 | exact RC image digests/ABI/schema/config, restore rehearsal, clean install/upgrade/rollback, local + approved testnet smoke, release runbook |
| B01 | wallet challenge one use, wrong account/domain/chain/expiry rejected; registry only authorized; rebind doesn't retarget funded escrow |
| B02 | duplicate deposit/intent/retry, expired and paused quote, bind/reclaim race, crash before/after submit; exactly one Job or durable refund, no unfunded job |
| B03 | contract fuzz/invariant: deposit = held + paid + refunded (account for defined state); terminal transfer once, unauthorized mint/settle, replay, reentrancy, wrong amount, expiry, refund policy; no valuable token |
| B04 | only accepted verified receipt anchored, stable versioned commitment vector; tampered salt/digest fails; no raw receipt or internal ID |
| B05 | RPC outage, unknown broadcast, nonce replacement, crash/restart, duplicate logs, shallow/deep reorg; durable reconcile, no duplicate money or job, no DB lock network I/O; stale status honest |
| B06 | settlement vs filing at boundary; UPHELD applies proven correction once, REJECTED retains effective classification, full payout iff effective SUCCESS else full refund when eligible; OPEN hold, chain outage after resolution; invalid raw receipt not immediate terminal/refund, no early/duplicate transfer |
| B07 | chain allowlist/mainnet refusal, secrets separated, audit redaction, no personal/receipt data on-chain, privacy/permanence disclosure |
| S01 | cross-tenant object/URL denial, oversized/traversal, quota races, digest, orphan/failed delete recovery, retention hold, separate durable delete |
| S02 | storage outage/restart, restore and backlog, no scheduler lock or capacity leaks |
| U01 | owner-approved Inferix reference screenshots and responsive role routes; full E2E without manual DB edits, keyboard/contrast/loading/error/empty, no hardcoded metrics |

## Mandatory integration scenario
Worker lists priced resource and establishes canonical Provider readiness -> authenticated Client links wallet -> immutable versioned quote (no GPU reserve) -> test token fund/bind canonical confirmation -> atomic admitted QUEUED and enqueue_seq (or durable no-Job abort/refund branch) -> strict per-Listing FIFO allocate -> simulated dispatch -> accepted verified receipt or approved terminal/fallback path -> terminal and GPU release once. For an eligible accepted funded receipt, independently (A) durable anchor obligation -> commitment publication/confirmation and (B) 7d dispute eligibility window with no mandatory filing, timely unique dispute if filed (OPEN holds; resolve and correct effective classification/reputation) -> authorized settlement once when eligible. Either chain confirmation may precede the other, neither gates terminal/release or filing. Test no-dispute cutoff, early eligible resolved unique dispute, OPEN hold beyond cutoff, anchor-pending while settlement finalized and settlement-pending while anchor finalized. Cancellation/terminal no accepted receipt and no-Job abort follow distinct eligible refund branches without fabricated anchor. Visible independent dashboard/history and retention/hold lifecycle. Repeat success, worker fault, job/system fault, cancellation, invalid raw receipt (not immediate terminal), duplicate callback, chain unavailable/reorg and restart. No actual GPU claim.

Evidence row per case: ID, requirement, owner, exact SHA/tree, dependency versions/chain ID/contract addresses, test command, fixture, start/end, expected/actual, log/artifact URL, PASS/FAIL/NOT_RUN/BLOCKED, reviewer. Mandatory safety failures block release regardless of test count; NFR numeric targets assessed per approved baseline (no silently changed thresholds).

## Requirements alignment — candidate subcases (File 14 full review pending)
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
These subcases expand existing group IDs without new FR/NFR IDs; actual test IDs and results pending.
| Subcase | Requirement / pass oracle |
|---|---|
| R01-price / B02-price | Invalid/missing/stale price rejects new funded admission; exact count*duration*base-unit price and no overflow; prior Jobs intact. |
| B01-registry | Correct verified Worker and confirmed canonical opaque reference required for new admission; stale/reorg/wrong wallet rejected, existing execution unaffected. |
| B02-cutover | Preserve pre-cutover queued/running/terminal/disputes; concurrent cutover and old retries create no new unfunded Job or retrocharge, no fake escrow. |
| B03-faucet | Eligible bounded test-credit claim, unauthorized/replayed/excess claim denied, supply conservation and distinct test-gas readiness on allowed chain; no mainnet. Exact limits pending. |
| B04-independent | Settlement confirmed with anchor pending/reverted, and anchor confirmed with OPEN dispute/settlement pending; retry each action independently; no double transfer/anchor, no effect on original receipt or GPU release. Legacy not retro-anchored. |
| B04-expiry / R08 | Pending anchor across expiry resumes from approved minimal durable commitment/retry data, no full evidence indefinitely retained; D15 exact policy required. |
| S01-attach | Owner-authorized opaque input/attachment and output integrity, deny cross-tenant, oversized/quota/path abuse; no arbitrary execution, exact demo-v1 wire, no false digest coverage. |
| U01-history | Distinct role-correct progress, receipt/anchor/settlement statuses, faucet/gas, quote, transaction history and sanitized explorer, stale/reorg/empty/errors visible. |
| R10-funded | Preserve ADR-007 regression and separate versioned funded workload at 736 role-mixed VUs; 2s reads, 3s successful confirmed-funded admission, <1% unexpected 5xx, zero invariant violations; separate actual chain/quote/funding-to-QUEUED evidence, no 202 counted, no release bypass. Exact profile and chain targets pending. |
Mandatory integrated scenario above is a happy-path illustration, not a required serialization of anchor before dispute/settlement. RM-D07 permits independent anchor and settlement and requires both to be proven; not all eligible Jobs have disputes. Public testnet smoke is not load acceptance. All NOT_RUN.

## Technical selection alignment — candidate proof (NOT_RUN)
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
| Subcase | Required proof |
|---|---|
| B02-finality | canonical successful receipt and finalized Provider/bound escrow on Sepolia; mined-only/wrong-chain/stale or inconsistent finality cannot admit; explicit local confirmation/reorg policy tested separately |
| B03-D12 | all effective outcomes and no-Job abort/cancel refund or payout exactly once; eligible receipt failure waits for dispute eligibility too, OPEN blocks, UPHELD uses effective classification; no fee/pro-rata/slash |
| B03-D18 | four core non-upgradeable contracts, role negative tests, safe exits/pause, no arbitrary withdrawal, versioned redeploy/drain with old obligations; supply/conservation/fuzz |
| B04-D08 | salted domain/chain/contract/version encoding vectors, independent anchor and settlement and D15 expiry behavior |
| B01-D13 / R12-D14 | unique active EOA binding, replay/rebind/old payee snapshot, unchanged JWT/RBAC, real-role scoped adjudicator grant proof; no broad Manager SELECT |
| S01-D07 / S02-D17 | SeaweedFS pinned S3 compatibility gate, owner ACL, presigned TTL behavior, quota, hold/delete, restart/persistence/restore, no public bucket |
| U01-Foxism | approved Foxism brand, all role routes, original/licensed graphics, reference fidelity without Inferix identity/affiliation |
| R14-D03 | Anvil repeatable CI/local load; Sepolia real testnet rehearsal, allowed network/ABI/roles, no mainnet; no silent substitutions |
Exact tests/parameters remain specialist review items; no measured results.

## Interface selection alignment — candidate proof (NOT_RUN)
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
| Subcase | Required proof |
|---|---|
| B01-IF01/11 | atomic challenge consume and binding-version rebind race; old unadmitted quote invalid, admitted payee unchanged; bounded faucet claim/replay and distinct test gas |
| B02-IF02/04 | EIP-712 wrong domain/fields/signature; integer quote and no reserve; timely bind finalized after chain expiry but before DB deadline can admit, exact DB deadline rejects, late funding after abort/rebind reconciled; no unfunded cutover path |
| B02/B05-IF04/05 | unknown commit/broadcast/replacement, stable action, lease takeover, consumed escrow after purge, no double admission/refund; D15 minimum records |
| B05-IF03 | atomic contiguous event/projection/checkpoint, stale generation fence, invalidation/admit race, canonical finality and deep reorg; no external chain atomicity assumption |
| B04-IF06 | accepted terminal+anchor obligation same commit; crash, independent settlement, precompute before expiry and minimum durable retry |
| B06-IF07/08 | same Job-lock trusted clock at cutoff, one OPEN/RESOLVED correction, durable decision/outbox, cancellation/abort/no receipt refund and no double transfer |
| S01/S02-IF09 | actual immutable final content, staging overwrite race, quota reserve/finalize, owner ACL, presigned URL lifetime and proxy authorization, hold/delete/attach race, orphan cleanup/restore |
| R09/U01-IF10 | independent role status/freshness, pending 202 not QUEUED, legacy/expired/reorg, no fake data |
| R11/14-IF12 | bounded isolation/drain, no network under locks, stale lease/restart and running finalization during chain/storage outage |
Exact test IDs/fixtures, SQL lock proofs, versions and results pending; no additional acceptance claim.

## Phase 3A selection alignment — candidate proof (NOT_RUN)
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
| Subcase | Required proof |
|---|---|
| P3A-ACC-01 | exact accepted P2 dependencies/schema/grants and full execution/recovery evidence, not open PR CI |
| P3A-ACC-02 | allowed chain/ABI/identity, bounded RPC, Sepolia independent common finalized verification/disagreement/stall, local reset policy |
| P3A-ACC-03 | one unresolved durable signer lane, signed bytes persisted before broadcast, unknown commit/broadcast/replacement/revert/lease loss, no duplicate effect |
| P3A-ACC-04 | separate pending/finalized views, atomic contiguous event/projection/checkpoint, generation invalidation and reorg quarantine, no terminal rollback |
| P3A-ACC-05 | offline durable admission, distinct deadlines/rebind/refund; process isolation, saturation and heartbeat/stall, bounded drain and abnormal termination; chain/storage outage cannot block Manager recovery/terminal release |
| P3A-ACC-06 | Foxism shell/landing/Admin read-only role/true freshness, no private data |
| P3A-ACC-07 | exact CI/CD and image/ABI manifests, SeaweedFS compatibility, restore/rollback, baseline/funded 736-VU and actual funding-to-QUEUED campaign, Sepolia rehearsal separate |
Calibration (including 30/60min, 30/45s and resource values) requires measured tuning and affected-owner ACK; exact test IDs and release thresholds still pending. Preserve ADR-007 source profile; no fabricated funding/202 count. No test executed.

## Phase 3B selection alignment — candidate proof (NOT_RUN)
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
| Subcase | Required proof |
|---|---|
| P3B-ACC-01 | accepted P2 R1/R2/guards and schema graph, original two tables and 18 candidate new tables reviewed; actual grants/ORM/constraints under isolated PostgreSQL16 roles |
| P3B-ACC-02 | Listing-before-Job trusted time, unique eligible dispute, scoped compare, once-only correction; no broad oracle SELECT |
| P3B-ACC-03 | 23d terminal detail and audit TTL, OPEN hold no max, warning <=1h and critical detected_at+24h, 15min retry and expired cleanup <=1h; independent minimal chain obligations/tombstones |
| P3B-ACC-04 | exact integer and version constraints, atomic rebind/admit/abort/cutover, no consumed escrow reuse, finalized generation/nonce/action/unknown commit races |
| P3B-ACC-05 | pinned SeaweedFS S3 compatibility, staged immutable content and copy/pin, real quota/global guard/ACL, hold/delete and orphan recovery |
| P3B-ACC-06 | additive upgrade/fresh install, no retrocharge/destructive downgrade, coordinated encrypted DB/object backup and restore reconciliation with lost off-chain records, quarantine instead of blind refund, real multi-session lock/role tests and measured sizing |
Candidate quota/TTL and backup RPO/RTO not release defaults; no new FR/NFR or acceptance claim. Exact test IDs/fixtures and D15 policy/ACK pending.

## Phase 3C selection alignment — candidate proof (NOT_RUN)
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
| Subcase | Required proof |
|---|---|
| P3C-ACC-01 | four exact ABI/manifest/type/role versions, deployment identity and allowlisted chain, no mainnet |
| P3C-ACC-02 | FXTC supply/day cap, claim replay/cooldown/epoch/expiry, signed quote field/domain/registry tamper, escrow state/conservation and safe exits |
| P3C-ACC-03 | SIWE ERC191 atomic nonce/rebind, canonical Provider version, exact V1 SHA256+Keccak vectors and independent anchor ID, no raw evidence/public Job-escrow link |
| P3C-ACC-04 | effective-classification correction incl UPHELD with unchanged/success classification, scoped oracle and no premature refund, pause/revoke/quarantine and old-version drain/supply conservation |
| P3C-ACC-05 | pinned unit/fuzz/invariant/static/cross-language/Anvil integration and approved Sepolia RC rehearsal, real DB/Gateway race/role/reorg/unknown-outcome tests |
CI 1024 fuzz, 256x64 invariant; RC 10000 fuzz, 1000x128 invariant calibration; test successful handler transitions, not vacuous all-revert PASS. Exact seeds/test IDs/fixtures/toolchain/release evidence pending.

## Phase 3D selection alignment — candidate proof (NOT_RUN)
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
| Subcase | Required proof |
|---|---|
| P3D-ACC-01 | accepted P2 dependencies, actual FIFO head/one Listing TX, no bypass, pause/cancel/key-rotation/capacity/release and bounded scan progress |
| P3D-ACC-02 | Listing owner/state/body bounds, v2 optimistic commercial/price guard, no-op and allocate/release no bump, v1 compatibility/fence, bounded search/filter/keyset |
| P3D-ACC-03 | exact integer/cap pricing and immutable quote, strict stale version/late fund/reconcile/refund, atomic enqueue only at admit and no capacity reserve |
| P3D-ACC-04 | canonical Provider version/wallet at fund/bind/admit, separate signer gate/warnings, rebind/generation races, admitted execution not chain-gated |
| P3D-ACC-05 | role-scoped assigned Jobs/payout, lifetime reputation correction and N/A, sanitized DB aggregate with stale/unknown, bounded visible-tab polling/no RPC |
| P3D-ACC-06 | browser E2E/accessibility/version conflicts, real DB barrier races and workload/sizing evidence; original PERF-736-V1 retained, funded request-to-QUEUED p95 and separate full path/finality |
The integration path above corrects earlier sequential anchor/dispute wording without changing selected D12/RM-D07. Calibration polling 5s/15s and rotating scan work/pool budgets not release guarantees. Exact IDs/fixtures/ACK pending.

## Phase 3E selection alignment — candidate proof (NOT_RUN)
TV1 accepted Phase 3D v0.2 and selected P3E-D01..12 option A on 2026-12-01 at PR #95 @ `27d0d218ac30fc056efaa179cd087b2d7fb17c53`. See [Phase 3E v0.2](PHASE3E_JOBS_WORKER.md). This approves Client workflow, execution reuse, durable decisions, storage/report/proof/dispute and API/task directions including calibration candidates, not final DTO/DDL/SQL/encoding/retention/access policy, implementation evidence, stakeholder or independent human approval, cross-owner ACK, code, runtime activation or merge.
| Subcase | Required proof |
|---|---|
| P3E-ACC-01 | accepted Phase2 dependencies incl #59/#60/#73 or successors; exact deterministic/V1, cache/handle/callback ownership, actual Backend/Manager/DB, on-time Inbox before fallback after restart |
| P3E-ACC-02 | stable scoped intent replay incl attachment, abandon/admit mutually exclusive, offline worker, fixed deadlines, late signed fund/bind, original payer reclaim, unknown commit/reorg restore, no legacy bypass/duplicate Job/refund |
| P3E-ACC-03 | QUEUED-only cancel/repeat409 and allocate race; exact V1 accepted finalization/release/rep/anchor obligation, owner retained proof and independent confirmation orders |
| P3E-ACC-04 | one optional immutable TEMP_JOB attachment prepared/pinned before usable quote; copy/delete/quota races, report distinct digest and bounded durable recovery without GPU hold/state change, authorized export/hold/expiry/restore |
| P3E-ACC-05 | unique half-open 7d and reason validation, scoped comparison, effective correction once, no forced dispute, OPEN hold at day23, early resolved vs cutoff and independent settlement |
| P3E-ACC-06 | complete role browser E2E, authoritative stage/no fake progress, stale/offline/wrong chain/expired/legacy, storage/proof/history privacy, polling and benchmark handoff |
Extend integrated path with optional prepared immutable input/pin before usable quote, explicit abandon/late-funding branch, independent synthetic report pending/available/unavailable after accepted terminal. Report not V1 digest preimage, no report for unaccepted/cancelled/fallback; report availability never gates terminal/release/dispute/anchor/settlement. Reuse accepted P2 baseline and separate authorized runtime. Existing acceptance groups and 736 profiles unchanged; exact tests/fixtures/ACK pending.

## UI Design selection alignment — U01 subcases (NOT_RUN)
TV1 accepted Phase 3E v0.2 and selected UI-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. See [UI Design v0.2](PHASE3_UI_DESIGN.md). This approves visual, UX, frontend architecture and ownership directions, not revised-text acceptance, actual asset/font/dependency licenses, visual reference capture, accessibility conformance, exact API/DTO, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
| Subcase | Required proof |
|---|---|
| U01-A | owner-approved Foxism brand/tokens/type, original/licensed asset provenance and permitted reference captures; explicit separately approved alternative/exception if unavailable |
| U01-B | candidate route inventory, deep link/role/back/forward, backend RBAC, volatile JWT/reload/logout/account-switch and no private response leak |
| U01-C | actual Marketplace/optional immutable attachment/quote/exact wallet consent/canonical bind/DB admission and abandon recovery |
| U01-D | Provider owner-safe Listing/price/version/capacity/registry/reputation and distinct signer readiness |
| U01-E | read-only Admin truthful per-source diagnostics/holds, stale/unknown and no privileged actions/private evidence |
| U01-F | shared wallet adapter, JWT/SIWE separation, exact approval, FXTC vs gas, bounded faucet, wrong-chain/rebind/rejected action and canonical status |
| U01-G | private temp/durable, quota/reserve/immutable upload/copy/delete/hold and role isolation, synthetic report integrity separate |
| U01-H | eligible dispute/accepted receipt/retained owner proof, original vs effective and independent anchor/settlement/artifact projections |
| U01-I | actual 1440/768/390 viewport captures, 320 CSS px reflow, WCAG2.2 AA target, 44px primary controls, contrast/keyboard/assistive/manual checks |
| U01-J | loading/empty/stale/unknown/offline/expired/reorg/conflict, bounded polling, no fake metrics/progress or session/role leak |
Preserve original U01 owner-approved reference and real backend role E2E requirement, no automatic exception; no new requirement IDs. Actual screenshot and reference capture, asset/font/dependency review, typed API, production build/typecheck, browser tests/console and accessibility evidence pending. No screenshot-only pass or fake DB/chain fixture in production. Exact test IDs File14. Polling calibration independent from unchanged benchmark profile.

## Task Assignment alignment — File14 detailed acceptance review pending
TV1 accepted UI Design v0.2 and selected TA-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`. See [Task Assignment v0.3](PHASE3_TASK_ASSIGNMENT.md). This approves task/dependency/reviewer-routing/governance directions only, not revised-text acceptance, final specialist contracts, actual stakeholder/human approval, ACK, evidence, merge or code/runtime permission.
Keep existing acceptance IDs and U01-A..J; no new tests claimed. Test-first unit/negative/race/security proof in every slice; L1* planned additional independent reviewer for important evidence. A05D separately authorized isolated composition verification; B06B real-role/race, C05C chain security, D06A/B browser/race, D06C perf handoff and E06B Client integrated acceptance after composition, then A07C integrated load/recovery/security/restore, A07D RC candidate and G5 final exact sign-off. G4 activation separately approved only after applicable safety/integration proof; public/release exposure still G5/G6. No full E2E cycle, no fake DB/chain state, no 202 successful admission. File14 will freeze exact test IDs, evidence and domain allocation; all NOT_RUN.

## Canonical v0.2 decisions and scope

| ID | Selected A | Pending proof |
|---|---|---|
| AC-D01 | 24 groups, 30 FR/37 NFR, 86 logical task IDs and 300 task-to-group links, retain original test IDs and add candidate subcases | exact runnable IDs/fixtures and owner review |
| AC-D02 | six test layers, PostgreSQL16 real roles, deterministic both commit orders and committed-state reconciliation, grants/SECURITY DEFINER/unknown commit | actual DB role/lock graph and tests |
| AC-D03 | four contracts, unit/static/golden vectors, CI fuzz1024/invariant256x64, RC fuzz10000/invariant1000x128 calibration and non-vacuous reachability | pinned toolchain/coverage/actual runs |
| AC-D04 | SIWE/rebind/faucet, EIP712, canonical funded fixtures, two clocks, idempotency, abandon/admit/late fund/refund/reclaim/cutover | exact ABI/DTO/SQL/fixture |
| AC-D05 | actual accepted Phase2 closure, exact demo-v1/V1, cache/ownership/deadlines/on-time Inbox and atomic terminal/release/effect/anchor | accepted dependency commits and real regression |
| AC-D06 | independent anchor/settlement, 7d trusted cutoff, effective correction, 23d/OPEN hold and D15 minimum retry/proof/expiry | normative sync, field policy and actual cases |
| AC-D07 | pinned SeaweedFS actual S3 compatibility, private ACL/quota/global guard/immutability/copy/pin/delete/recovery/report/export | actual capability, capacity and retention evidence |
| AC-D08 | U01-A..J, 27 candidate routes after freeze, actual role browser E2E, 1440/768/390 captures, 320 reflow and WCAG2.2 AA, reference gate | reference, assets, browser/assistive/license tests |
| AC-D09 | unchanged PERF-736-V1 plus PERF-736-FUNDED-V1 candidate, 3 runs/scale/profile = 12 planned, 2s/3s/<1%/zero safety, no 202 success, separate actual funding | exact endpoint/timing/fixture/environment and results |
| AC-D10 | deterministic fault catalog, DB-intact recovery <=120s, coordinated encrypted off-host backup 24h/7d/RPO24h/RTO4h calibration, restore quarantine | exact fault barriers, backup/key/manifest/rehearsal |
| AC-D11 | hard-stop invariants, complete mandatory evidence, exact SHA/tree/base/config/fixture/log, non-PASS states HOLD, unresolved flaky safety HOLD | actual test artifacts/security dispositions |
| AC-D12 | per-slice test-first, domain acceptance after A05D verification, A07C consolidated evidence, A07D RC and G-RC1..8/G5 | actual owners/reviews/gates |
Additional direction AC-ADD-01: AC-ADD-01 (TV1 additional direction; controlled task grouping): retain 86 logical task IDs, 30 packages, original 225-edge/17-layer DAG and 300 task-to-acceptance-group links as the traceability baseline. Default one bounded task / one branch / one PR; an explicitly reviewed and separately authorized coherent group of tasks may share one branch/PR from accepted main. This clarifies RD-D04 and TA-D01/D06 without removing task IDs, tests, ownership, or gates. Prefer same owner and closely related scopes; cross-owner grouping only with explicit owner agreement, lead and independent reviewers, and recorded handoffs. No automatic grouping or reduction of task count. Before grouping, document all member IDs, rationale/time saved vs delayed handoffs/review risk, exact external accepted dependencies, internal topological/test-first sequence, paths, requirement/test coverage, maximum review class (risk may raise it), all source/consumer ACKs, rollback/atomicity and per-task evidence. Contract and runtime prerequisites remain separate. Contract the selected group into a delivery node, preserve every external incoming/outgoing edge, reject cycles (including a path via an outside task back into the group), recompute delivery order and wave/effort plan; no implied approval from graph validity. Every external predecessor required for the group must be accepted before the branch; internal implementation order may be proved inside the same PR only if no independently accepted intermediate checkpoint is required. No grouping across a required compatibility, normative, migration acceptance, separately authorized composition/activation, domain E2E or release sign-off boundary merely to save time. Keep TV2 migration lane, WIP one primary implementation PR/person, no stacked/mega branch, no self-review/merge. Each task keeps its own test oracle/status and impact record; aggregate PR inherits the union of mandatory tests and highest applicable review/ACK/gate. If one task is blocked, whole group HOLD or separately replan; never mark all tasks PASS from one green CI. Separate task-group approval before branch/code, explicit merge decision after current exact-head/base reviews and CI. No group approved or created here; actual PR count may be less than 86 only after approved grouping register. Historical one-task rule is default, not a ban on this controlled exception; reconcile active governance/normative policy before implementation.

## Canonical requirement traceability (67 IDs)

Source: [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md). Original 21 FR/33 NFR plus 9 extension FR/4 extension NFR; no new normative IDs. This crosswalk repeats the source mapping for validation, not new semantics. All new evidence NOT_RUN. Requirement coverage is not execution coverage.

| Requirement | Acceptance groups | New evidence |
|---|---|---|
| FR-WR-01 | R01/R05/B01 | NOT_RUN |
| FR-WR-02 | R01/B02 | NOT_RUN |
| FR-WR-03 | R01/R02 | NOT_RUN |
| FR-WR-04 | R01/R09/B01 | NOT_RUN |
| FR-JL-01 | R03/B02 | NOT_RUN |
| FR-JL-02 | R02 | NOT_RUN |
| FR-JL-03 | R02/R04 | NOT_RUN |
| FR-JL-04 | R02/B03/B06 | NOT_RUN |
| FR-JL-05 | R04/R05 | NOT_RUN |
| FR-JL-06 | R04/R09 | NOT_RUN |
| FR-SR-01 | R05/R12 | NOT_RUN |
| FR-SR-02 | R05/B04 | NOT_RUN |
| FR-SR-03 | R05 | NOT_RUN |
| FR-SR-04 | R05/R04 | NOT_RUN |
| FR-DP-01 | R06/B06 | NOT_RUN |
| FR-DP-02 | R06/R12 | NOT_RUN |
| FR-DP-03 | R06/R08/B06 | NOT_RUN |
| FR-RP-01 | R07 | NOT_RUN |
| FR-RP-02 | R07/B06 | NOT_RUN |
| FR-DB-01 | R09/U01 | NOT_RUN |
| FR-DB-02 | R09/U01 | NOT_RUN |
| NFR-P01 | R10 | NOT_RUN |
| NFR-P02 | R10 | NOT_RUN |
| NFR-P03 | R03/R10/B02 | NOT_RUN |
| NFR-P04 | R10 | NOT_RUN |
| NFR-P05 | R02/R05/R07/R10/R12 | NOT_RUN |
| NFR-R01 | R11 | NOT_RUN |
| NFR-R02 | R11 | NOT_RUN |
| NFR-R03 | R02 | NOT_RUN |
| NFR-R04 | R04/R05/R07 | NOT_RUN |
| NFR-R05 | R06/R07 | NOT_RUN |
| NFR-R06 | R02 | NOT_RUN |
| NFR-R07 | R04/R05 | NOT_RUN |
| NFR-R08 | R11/R12 | NOT_RUN |
| NFR-S01 | R09/R12 | NOT_RUN |
| NFR-S02 | R09/R12/S01 | NOT_RUN |
| NFR-S03 | R05/R12 | NOT_RUN |
| NFR-S04 | R05 | NOT_RUN |
| NFR-S05 | R05 | NOT_RUN |
| NFR-S06 | R03/R06/R12 | NOT_RUN |
| NFR-S07 | R12 | NOT_RUN |
| NFR-D01 | R08 | NOT_RUN |
| NFR-D02 | R08 | NOT_RUN |
| NFR-D03 | R08/S01/B07 | NOT_RUN |
| NFR-D04 | R08/R12 | NOT_RUN |
| NFR-D05 | R07/R08 | NOT_RUN |
| NFR-D06 | R06/R07/R08 | NOT_RUN |
| NFR-D07 | R08/R11/S02 | NOT_RUN |
| NFR-D08 | R06/R08 | NOT_RUN |
| NFR-M01 | R12/R13 | NOT_RUN |
| NFR-M02 | R13 | NOT_RUN |
| NFR-M03 | R13/R14 | NOT_RUN |
| NFR-M04 | R12/R13 | NOT_RUN |
| NFR-O01 | R13 | NOT_RUN |
| P3-F01 | B01/B07 | NOT_RUN |
| P3-F02 | R03/B02 | NOT_RUN |
| P3-F03 | B03/B07 | NOT_RUN |
| P3-F04 | B04/B05/B07/U01 | NOT_RUN |
| P3-F05 | B05/R11 | NOT_RUN |
| P3-F06 | R06/R07/B03/B06 | NOT_RUN |
| P3-F07 | S01/S02/R08/R12 | NOT_RUN |
| P3-F08 | R09/U01 | NOT_RUN |
| P3-F09 | R01/R07/B01/B05/U01 | NOT_RUN |
| P3-N01 | B07/R12 | NOT_RUN |
| P3-N02 | B05/S02/R10/R11 | NOT_RUN |
| P3-N03 | B02/B03/B04/B05/B06/R08 | NOT_RUN |
| P3-N04 | R13/R14/U01 | NOT_RUN |

## Canonical task traceability (86 IDs, 300 links)

Source: [Task Assignment](PHASE3_TASK_ASSIGNMENT.md) v0.3. A/B/C/D/E correspond to TV1..5. These are logical ownership and evidence links, not a requirement to run a complete end-to-end campaign before its producing slice. Each task has applicable case IDs and test-first proof; integrated checks execute only at the authorized stage. Grouped delivery must preserve each row, per-task oracle, independent gate and evidence. No actual task grouping approved. Structural check: 86 unique task IDs, 67 requirements, all 24 groups referenced, 300 task-to-group links, no missing/extra/unknown IDs; original graph remains 225 edges/17 layers.

| Task | Acceptance groups | Owner | New evidence |
|---|---|---|---|
| P3A-01A | R11/R13/R14 | TV1 | NOT_RUN |
| P3A-02A | B07/R12/R13 | TV1 | NOT_RUN |
| P3A-02B | B05/R11 | TV1 | NOT_RUN |
| P3A-02C | B03/B07/R13/R14 | TV1 | NOT_RUN |
| P3A-03A | B05/B03 | TV1 | NOT_RUN |
| P3A-03B | B05 | TV1 | NOT_RUN |
| P3A-04A | B01/B02/B05 | TV1 | NOT_RUN |
| P3A-04B | B02/B05/B07 | TV1 | NOT_RUN |
| P3A-05A | R11/S02 | TV1 | NOT_RUN |
| P3A-05B | R03/B02/B05 | TV1 | NOT_RUN |
| P3A-05C | R06/R08/B04/B06/S02 | TV1 | NOT_RUN |
| P3A-05D | R02/R04/R11/B02/B04/B05/B06/S02/R14 | TV1 | NOT_RUN |
| P3A-06A | U01 | TV1 | NOT_RUN |
| P3A-06B | R09/B07/U01 | TV1 | NOT_RUN |
| P3A-06C | R09/R12/U01 | TV1 | NOT_RUN |
| P3A-07A | R11/R12/R13/B05/S02 | TV1 | NOT_RUN |
| P3A-07B | R13/R14 | TV1 | NOT_RUN |
| P3A-07C | R10/R11/R14 | TV1 | NOT_RUN |
| P3A-07D | R14/R13 | TV1 | NOT_RUN |
| P3B-01A | R13/R14 | TV2 | NOT_RUN |
| P3B-01B | R06/R07/R08 | TV2 | NOT_RUN |
| P3B-01C | R06/R12 | TV2 | NOT_RUN |
| P3B-02A | R06/B06 | TV2 | NOT_RUN |
| P3B-03A | R07/B06 | TV2 | NOT_RUN |
| P3B-02B | R06/R07/R12/B06 | TV2 | NOT_RUN |
| P3B-03B | R08/R07 | TV2 | NOT_RUN |
| P3B-04A | B01/B03/B07/R12 | TV2 | NOT_RUN |
| P3B-04B | B01/B02/B05 | TV2 | NOT_RUN |
| P3B-04D | B03/B05 | TV2 | NOT_RUN |
| P3B-05A | S01/S02 | TV2 | NOT_RUN |
| P3B-05B | S01/R12 | TV2 | NOT_RUN |
| P3B-05C | S01/S02/R08 | TV2 | NOT_RUN |
| P3B-04C | R01/R02/R03/B02/S01 | TV2 | NOT_RUN |
| P3B-04E | R04/R05/R06/R07/R08/B02/B04/B06 | TV2 | NOT_RUN |
| P3B-06A | R08/R11/R14/B05/S01/S02 | TV2 | NOT_RUN |
| P3B-06B | R02/R03/R05/R06/R07/R08/R12/B01/B02/B05/B06/S01 | TV2 | NOT_RUN |
| P3C-01A | B01/B02/B03/B04/B07/R12 | TV3 | NOT_RUN |
| P3C-01B | R13/B03 | TV3 | NOT_RUN |
| P3C-02A | B03/B07 | TV3 | NOT_RUN |
| P3C-02B | B01/B03/B05/B07 | TV3 | NOT_RUN |
| P3C-03A | B01/R12/U01 | TV3 | NOT_RUN |
| P3C-03B | B01/B02/B07 | TV3 | NOT_RUN |
| P3C-02C | B02/B03/B07 | TV3 | NOT_RUN |
| P3C-02D | B02/B03 | TV3 | NOT_RUN |
| P3C-03C | R05/B04 | TV3 | NOT_RUN |
| P3C-03D | B04/B07 | TV3 | NOT_RUN |
| P3C-04A | R06/R12/B06 | TV3 | NOT_RUN |
| P3C-04B | B03/B06 | TV3 | NOT_RUN |
| P3C-04C | B03/B05/B07/R12/R14 | TV3 | NOT_RUN |
| P3C-05A | B01/B02/B03/B04/R05 | TV3 | NOT_RUN |
| P3C-05B | B03/B04/B07 | TV3 | NOT_RUN |
| P3C-05C | B01/B02/B03/B04/B05/B06/B07/R12/R14 | TV3 | NOT_RUN |
| P3D-01A | R02/R13 | TV4 | NOT_RUN |
| P3D-01B | R02/R04/R11 | TV4 | NOT_RUN |
| P3D-03A | R01/B02/B03 | TV4 | NOT_RUN |
| P3D-04A | R01/B01/B02/B05 | TV4 | NOT_RUN |
| P3D-05A | R07/R09 | TV4 | NOT_RUN |
| P3D-02A | R01/R09/R12 | TV4 | NOT_RUN |
| P3D-02B | R01/R02/B02 | TV4 | NOT_RUN |
| P3D-03B | R01/R03/B02 | TV4 | NOT_RUN |
| P3D-03C | R03/B02/B03 | TV4 | NOT_RUN |
| P3D-02C | R01/U01 | TV4 | NOT_RUN |
| P3D-04B | R01/U01 | TV4 | NOT_RUN |
| P3D-04C | R07/R09/U01 | TV4 | NOT_RUN |
| P3D-05B | R09/B07/U01 | TV4 | NOT_RUN |
| P3D-06A | R01/R09/R12/U01 | TV4 | NOT_RUN |
| P3D-06B | R02/R03/B01/B02 | TV4 | NOT_RUN |
| P3D-06C | R10/R13 | TV4 | NOT_RUN |
| P3E-01A | R04/R05/R11/R13 | TV5 | NOT_RUN |
| P3E-01B | R02/R04/R05/R11/R12 | TV5 | NOT_RUN |
| P3E-04A | S01/R12 | TV5 | NOT_RUN |
| P3E-04B | S01/B02 | TV5 | NOT_RUN |
| P3E-02A | R03/B01/B02/S01 | TV5 | NOT_RUN |
| P3E-02B | B02/B05/R09 | TV5 | NOT_RUN |
| P3E-02C | R03/B02/B05 | TV5 | NOT_RUN |
| P3E-02D | B01/B02/B03/U01 | TV5 | NOT_RUN |
| P3E-03A | R02/R03/R09/B02/B06 | TV5 | NOT_RUN |
| P3E-03B | R04/R05/B04/R12 | TV5 | NOT_RUN |
| P3E-04C | S01/S02/R04/R08 | TV5 | NOT_RUN |
| P3E-03C | R09/B04/B06/U01 | TV5 | NOT_RUN |
| P3E-04D | S01/S02/U01 | TV5 | NOT_RUN |
| P3E-05A | R06/R12/B06 | TV5 | NOT_RUN |
| P3E-05B | R06/R07/B06/R09 | TV5 | NOT_RUN |
| P3E-05C | R06/B06/U01 | TV5 | NOT_RUN |
| P3E-06A | R09/B04/B07/U01 | TV5 | NOT_RUN |
| P3E-06B | R02/R03/R04/R05/R06/R08/R09/B01/B02/B04/B06/S01/S02/U01 | TV5 | NOT_RUN |

## Test architecture, baseline preservation and case identification

Six layers: unit/static; typed contract/golden vectors; actual integration and deterministic races; fault injection; real system/browser E2E; release acceptance. Pytest, actual PostgreSQL16/Alembic/psycopg, Foundry/Anvil, actual pinned SeaweedFS S3, Vitest/Testing Library, Playwright, Compose and version-pinned k6 on separate generator. Mocks only for isolated logic, never substitute real-role DB/chain/storage or E2E durability proof. Sepolia rehearsal separately authorized; no public load or mainnet.

Preserve [Test Design](../../../design/test-design.md) and its 100 API cases (AUTH14/LIST18/JOB16/RES6/DSP12/REP5/DASH9/INT12/COM8); DB-INV/DBD/DBP/DBTX; COM; ENUM/WIRE; RT/AUTH; DAT; SEC/INT/REL; OBS/TST; mandatory OPS01..07; MODOWN; LDCFG/PER/SCA; STACK. Original exact test IDs and oracles prevail, not rename/recount existing evidence; DAT-EX and optional modifiability/OPS calibration not silently mandatory. New subcase labels below are candidate logical test references; freeze exact runnable IDs/fixtures and aliases in specialist/approved normative test synchronization. Changes to funded mode, scoped adjudication, early settlement, cross-system deletion and test profile require CR-D04 normative delta approval before code. Do not weaken older compatible behavior or run old unfunded writer in release mode. All case groups NOT_RUN for Phase3.

## Core runtime and PostgreSQL detailed acceptance

Use independent actual sessions, deterministic barriers controlling lock/commit both orders, trusted clock and separate observer of committed state, actual SQLSTATE, evidence of lock waits/timeouts and retry/rollback/reconciliation. Reproduce both orders not random sleeps or a merely threaded happy path. READ COMMITTED, Worker advisory first where D18 requires then Listing before Job and approved Phase2 order; new tiers only after TV2 global lock/FK/unique/trigger proof. clock_timestamp after necessary locks; no SKIP LOCKED FIFO head, no RPC/signing/S3 network under domain locks, infra-only outbox claims never reverse lock. 40P01/40001 retry whole UoW with stable identity; ambiguous commit reconcile durable record before retry/refund. Real disposable PostgreSQL16 cluster/unique credentials, separate migration owner, no shared password mutation. Negative/positive role tests run actual login/session_user/current_user, not superuser emulation.

| Candidate case | Scenario | Committed-state oracle |
|---|---|---|
| R01-01 | Listing owner, payload bounds/invalid state, catalog filters/keyset20/max100, v2 optimistic version | actual owner/capacity/pricing/readiness; no foreign write, no false readiness |
| R01-02 | ACTIVE/PAUSED, no DELETE, unpriced/unregistered listing | may list but no funded admission; no default mock-price conversion |
| R02-01 | allocate vs allocate same Listing, blocked head | one head/TX, strict enqueue_seq FIFO, no overallocation |
| R02-02 | cancel vs allocate | CANCELLED no allocation plus eligible refund OR RUNNING one allocation and cancel409; never both |
| R02-03 | pause vs allocate | no new allocation after pause; existing RUNNING/replay safe |
| R02-04 | capacity edit vs submit/allocate | no reduction below allocated or largest queued; no illegal model/VRAM changes |
| R02-05 | key rotation vs allocate | approved Worker advisory and two-active-key quiesce |
| R02-06 | finalize vs allocate/release | capacity conserved, no duplicate release |
| R03-01 | valid legacy fixture/release funded submit | atomic one Job/reference; no forged authority; unique admission |
| B01-01 | consume nonce vs consume | once-only challenge |
| B01-02 | rebind vs admit | no stale binding/version or retarget admitted escrow |
| B03-01 | concurrent faucet | no account/wallet/global cap breach incl pending |
| B02-01 | Intent replay vs replay | same key/fingerprint same logical result, changed fingerprint409 |
| B02-02 | admit vs admit | one committed Job for escrow |
| B02-03 | abandon vs admit | ADMITTED or ABORTED_NO_JOB, mutually exclusive |
| B02-04 | price/listing edit vs quote publication/admit | locked version/terms check, no stale terms, no-op/allocate/release not version bump |
| B02-05 | generation invalidation vs admit | canonical readiness/freshness recheck; unsafe finance fenced |
| B02-06 | legacy writer vs cutover | no new unfunded Job, no retrocharge |
| R05-01 | callback vs duplicate/collision | exact replay and no second effect |
| R05-02 | on-time Inbox vs fallback | committed on-time candidate evaluated first; trusted cutoff |
| R05-03 | finalize vs finalize | terminal/release/rep/anchor once |
| R06-01 | filing vs filing | unique eligible dispute |
| R06-02 | resolve vs resolve | correction exactly once |
| B06-01 | filing vs settlement decision | no premature or OPEN settlement |
| B06-02 | settlement retry/takeover | immutable decision, one logical transfer |
| R08-01 | OPEN hold vs cleanup incl missing marker | no required evidence deletion |
| S01-01 | concurrent quota reservation | owner/global cap conserved |
| S01-02 | attach/pin vs delete | no delete live reference or required hold |
| S01-03 | finalize vs stale upload | immutable actual bytes |
| B05-01 | nonce claim vs lease takeover | stale generation cannot commit/send unauthorized conflicting action |
| B05-02 | event checkpoint vs restart/replay | atomic contiguous journal/projection/cursor; no duplicated effect |

Reconcile capacity 0<=allocated<=total and active allocation sum; temporal FIFO trace (not snapshot alone); legal five Job states and immutable terminal; one accepted result and logical admission per consumed escrow; no admit from ABORTED_NO_JOB; original evidence immutable; lifetime reputation baseline + committed deltas/corrections (retained contributions alone insufficient after purge); immutable settlement decision and anchor obligation; nonnegative used/reserved/accounted physical bytes; no dangling required FK/evidence; no cross-tenant effects. Preserve existing DBTX oracle exactly.

| Role | Positive path | Negative path |
|---|---|---|
| gpm_api_app | authorized quote/challenge/read/commands | no raw oracle SELECT/DDL/privileged finance |
| gpm_manager_app | accepted execution/terminal handoff | no broad oracle or arbitrary transfer |
| gpm_chain_app | bounded projection/journal/action/nonce | no TX-SUBMIT or raw oracle |
| gpm_admission_app | durable scoped admit/abort/reference creation | no broad oracle or signer secrets |
| gpm_adjudicator_app | eligible scoped comparison/resolution | no direct reference table read or arbitrary oracle |
| gpm_maintenance_app | scoped cleanup/anchor/settlement eligibility | no unrestricted delete/read/transfer |
| Simulator | authenticated internal HTTP | no DB credential/path/network |
All runtime roles non-superuser, no CREATEDB/CREATEROLE/REPLICATION/BYPASSRLS, blanket DDL/TRUNCATE/DELETE/REFERENCES/TRIGGER. Verify inherited and PUBLIC/default grants and actual ORM RETURNING/triggers. Scoped SECURITY DEFINER candidate: minimal dedicated NOLOGIN owner, schema-qualified objects, fixed trusted search_path with pg_temp last, same-transaction revoke PUBLIC EXECUTE, designated caller only, bounded result, eligibility/foreign/expired checks and malicious temporary-object/search-path negative tests. Narrow result does not expose oracle. Runtime identity groups may split credential by capability, no broad merged role. All proofs pending B01C/B06B and C04A.

## Contract and financial acceptance

Four non-upgradeable contracts only: ComputeToken initial supply/cap/mint/transfer/allowance/no public burn; GPURegistry registrar/opaque reference/active-version-wallet/revocation; JobEscrow EIP712 domain and exact fund/bind/reclaim/settle/pause state; ResultAnchor authorized immutable opaque anchorId/commitment. Unit, negative, static, cross-language golden vectors and actual Anvil E2E; approved Sepolia rehearsal. Pin Foundry/solc/OZ optimizer/toolchain seeds/profile and retain counterexample/repro logs. CI fuzz 1024, invariant runs256 depth64; RC fuzz10000, invariant runs1000 depth128 calibration (16,384/128,000 nominal steps per campaign, not successful transactions). Record per-handler calls, success transitions and expected/unexpected reverts; demonstrate reachability of FUNDED/BOUND/PAID/REFUNDED and relevant registry/anchor states, no all-revert vacuous PASS. Each contract slice owns safety tests before merge; C05B consolidates, not first safety test.

| Candidate | Required oracle |
|---|---|
| B03-INV-01 | 0 <= totalSupply <= configured cap, authorized mint history reconciles supply |
| B03-INV-02 | unique claim cannot mint twice; unauthorized mint denied |
| B03-INV-03 | day/epoch cap across rollover, cooldown/eligibility/pending backend reserve distinct |
| B03-INV-04 | valid principal deposited = held + paid + refunded; direct unsolicited token transfers accounted separately |
| B03-INV-05 | PAID and REFUNDED mutually exclusive, terminal transfer once |
| B03-INV-06 | amount/recipient derived from immutable escrow, no arbitrary withdrawal |
| B03-INV-07 | legal NONE/FUNDED/BOUND/PAID/REFUNDED transitions, no reopen |
| B03-INV-08 | bind before expiry vs expired-unbound original payer reclaim exclusive |
| B03-INV-09 | pause new fund/bind preserves authorized safe exits |
| B03-INV-10 | unauthorized role/reentrancy/wrong deployment/replay cannot cause side effects |
| B04-INV-01 | same anchor ID cannot overwrite conflicting commitment |
| B07-INV-01 | versioned redeploy/drain old obligations, compatible token reuse, no supply-cap reset |
B01-WAL-01..08: JWT HS256/900s separate from ERC4361/ERC191 EOA proof; challenge bound to account/domain/chain/address/purpose, >=128-bit nonce entropy, atomic one-use, invalid/expired/replayed denied, 5min TTL candidate; active uniqueness account/chain and address/chain, fresh rebind proof and version, no retarget admitted escrow, no login bypass. Faucet candidates FXTC18 decimals/zero initial/1,000,000 cap, 100 per claim, cooldown24h, 100,000/UTC day/chain, max30min expiry within epoch, no public burn. Backend verifies CLIENT eligibility, binding, pending reservation and account/wallet cooldown; chain enforces approved role, immutable claim/amount, unique ID/cap/expiry/epoch. Confirm whether minted before releasing ambiguous reservation; separate native test gas/availability. Exact parameters candidate pending sizing; no actual financial value/mainnet.
EIP712 Python/TS/Solidity golden bytes/digest/sign/recover: mutate domain name/version/chain/verifying contract, deploymentId, escrowId/payer/payee/amount/providerRef/providerVersion/expiry and signature; immutable configured token; no wrong-chain/deployment replay; binding/Listing versions checked offchain as specified, not falsely claim every offchain field signed. Pricing exact integer base units/GPU-second * count * duration, positive, uint256 and token cap; no float, fractional NUMERIC rounding, overflow or automatic mock conversion. Registry verified canonical opaque Provider reference/version/payee at fund/bind and locked DB admit; Ed25519 signer readiness separate allocation gate.

| B02 funded scenario | Pass oracle |
|---|---|
| Quote only / insufficient credits / mined-only / wrong chain | no Job/reserve/enqueue; pending truthful |
| Canonical finalized BOUND | recheck terms, owner/version/attachment/cutover/readiness in atomic DB admit, exactly one QUEUED/reference |
| Browser closes / offline worker | persisted intent continues without reused JWT |
| Replay same/different fingerprint | same logical mapping or conflict; no duplicate escrow/job |
| Stale price/binding/registry/paused listing | fail closed before admission, durable abort/reconcile safe exit |
| Abandon/admit race, late stale signed funding | exclusive ADMITTED/ABORTED_NO_JOB; discover late fund and safe reclaim/refund |
| Unknown commit/ACK/restore | durable reconciliation first, no blind refund/retry |
| Expired-unbound | payer reclaim by exact contract guard, not arbitrary BOUND timeout |
| Bound past admission deadline | durable abort only after proving no Job, authorized refund |
| Consumed escrow after detail purge | minimum anti-replay tombstone survives, no new Job |
| Concurrent funded cutover and old writer | legacy retained/replay only; new unfunded path closed atomically |
Separate chain fund/bind expiry30min and persisted DB admission deadline60min candidates; exact clocks/derivation pending. Test immediately before/equal/after each, timely bind finalized late may admit before DB deadline under all guards; equality rejects. No GPU reserve before committed admission. Unknown outcome not failure proof. No fake funding/202 acceptance as Job.

## Execution, V1, Anchor and dispute acceptance

Reuse accepted Phase2 exact source/tree and actual Backend/Manager/PostgreSQL/Simulator closure incl #54/#55/#57/#58/#59/#60/#73 or accepted successors and #72 verifier/Manager/Scheduler/DB dependencies; open PR CI not closure. Simulator exact internal ten-key dispatch, simulation_input={"workload_profile":"demo-v1"}, no attachment/code/chain/oracle fields, separate MANAGER_DISPATCH_TOKEN and SIMULATOR_CALLBACK_TOKEN. Stable event/attempt/fingerprint, retained conflicting retry409, identical retry dedup; cold cache loss may rerun deterministic with new result ID, no second allocation or claim permanent cache dedup. Simulator callback retry preserves original bytes/result_id. Backend restricted retained-ID duplicate probe compares SHA-256 plus trusted Job/Attempt binding (Phase 2 D-01 Option C); SAME ->202 DUPLICATE, DIFFERENT digest or binding ->409 RESULT_ID_COLLISION, first durable commit ->202 STORED; 202 only Inbox commit. Digest equality is cryptographic equivalence, not mathematical byte equality; no raw-evidence SELECT grant to API. PR #60 FAILED_NO_RECEIPT Option A retains correct local ownership/permit and diagnostic; Manager independent deadline fallback releases DB GPU when eligible. Distinguish Simulator-local permit and DB allocation.
ADR005: scheduler/due scan2s, outbox lease30s, connect2s/total5s, backoff2/4/8/16/30s, probe finish_due+10s, hard finish_due+120s; trusted durable received_at < hard deadline after required locks, equality late. On-time committed Inbox processed before fallback even after restart/deadline; invalid receipt never immediate terminal/penalty. Test R04-EXEC-01..10 SUCCESS/WORKER_FAULT/JOB_FAULT/no-valid-receipt SYSTEM_FAULT, lost dispatch ACK, cold restart, retained conflict, FAILED_NO_RECEIPT, lost callback ACK, restart after deadline. Verify terminal/release/reputation once; recovery<=120s when DB intact distinct from execution grace.
V1 exact 11 fields, RFC8785 JCS canonical UTF8 and prefix GPU-MARKETPLACE:SIGNED-RESULT:V1 followed by LF, Ed25519 64 raw bytes / 86 canonical base64url-no-padding characters. All and only 11 signed fields, no wallet/storage/chain addition. Preserve ADR004 vectors/IDs: field permutations, each field mutation, missing/extra/duplicate keys, malformed UTF8/primitive/encoding, wrong key/historical rotation and context Job/attempt/worker/listing, replay/collision, verify outside lock then V-OUT current locked context check, trusted terminal time independent of claimed finished_at. Invalid/no accepted receipt does not anchor or create Worker penalty. No actual compute-truth claim.

| B04 candidate | Required proof |
|---|---|
| B04-01..03 | accepted eligible funded receipt atomic terminal/release/effect plus durable anchor obligation; no mandatory anchor for invalid/unaccepted/cancel/no receipt/legacy |
| B04-04..06 | exact SHA256 domain/length encoding of V1 signing bytes+raw signature; Keccak256 abi.encode deployment context/salt32; golden vector and mutations, stable independent anchorId/salt/payload retry |
| B04-07..08 | anchor pending/reverted while settlement finalized; anchor finalized while dispute OPEN/settlement pending; no confirmation dependency |
| B04-09..11 | D15 minimal retry after detail expiry, prepared commitment before purge, owner-authorized retained proof only, no raw public evidence/salt/ID link, legacy not retro-anchored |
Report digest over actual separate synthetic JSON bytes; V1 digest covers claimed deterministic output, not input or report; anchor proves commitment not physical compute or absolute outcome truth. Exact D15 fields/access/backup/delete/horizon and proof vectors pending, not indefinite evidence retention.

| R06/R07/B06/R08 scenario | Oracle |
|---|---|
| owner eligible accepted receipt, unique dispute | trusted Listing-before-Job lock time in [terminal,terminal+604800s); cutoff-1us accepted, cutoff/+1us rejected; reason validation max1000 Unicode chars candidate |
| compare matching original claim/digest | REJECTED, unchanged classification |
| mismatch SUCCESS to WORKER_FAULT | UPHELD, decrement success increment worker_fault once |
| mismatch WORKER_FAULT to SUCCESS | UPHELD, reverse once |
| digest mismatch with same SUCCESS | UPHELD may have zero reputation delta; payout based on effective classification |
| mismatch WORKER_FAULT to JOB_FAULT | decrement worker_fault once, no success increment |
| evidence/comparison unavailable | OPEN, no fabricated verdict; retry/alert/hold |
| eligible accepted receipt, no timely dispute | settle at/after 7d only if no OPEN |
| unique timely dispute RESOLVED early | eligible early settlement per approved normative delta; immutable original receipt/time/terminal |
| OPEN at or beyond cutoff | always hold settlement and required evidence |
| cancel committed / no eligible receipt / durable no-Job abort | distinct safe full refund path; no forced 7d or fabricated anchor |
| effective SUCCESS vs faults | full payee payout iff effective SUCCESS, otherwise full payer refund when eligible; no fee/pro-rata/slash |
| chain unsafe/unknown or duplicate worker | quarantine/reconcile, decision+outbox atomic, one transfer; anchor independent |
23*86400s terminal detail, audit creation+23d, active not expired; OPEN required evidence no hard max (missing marker repair, not marker-only eligibility). WARNING <=1h from detected_at; CRITICAL at detected_at+24h unresolved; healthy retry15min; expired cleanup<=1h after resolution, ordinary cleanup target <=1h; lifetime rep never decremented due purge. Use reviewed deterministic boundary fixtures plus actual DB clock authority tests, no production clock override. Scoped adjudicator only, no Admin verdict. Normative delta TX-OPEN-DISPUTE alias, early adjudication/settlement, scoped oracle and cross-store retention synchronization mandatory.

## SeaweedFS and UI acceptance detail

B05A separate actual pinned private S3 compatibility gate: auth/anonymous deny, actual upload/download/range, presign TTL/issuance, multipart complete/abort/orphan, actual bytes/hash not ETag assumption, immutable final key/version not user-writable, exact version deletion not delete marker only, restart persistence, coordinated restore, bounded transfer/resources. Pin release/image/SDK/license; failure HOLD and decision review, no silent fallback. Candidates per Client TEMP512MiB/DURABLE1GiB, max50MiB/file, URL5min/reservation30min/unattached TEMP24h. 552 x1.5GiB =828GiB logical before physical overhead; global guard accounts staging/version/pending delete/copy/output/held evidence/backup, measured capacity not RAM inference.
S01-ACL-01, QUOTA-01/02, UP-01/02, PIN-01/02, COPY-01/02, DEL-01/02/03, EXP-01, OUT-01..04: actual owner ACL, concurrent owner/global reserve, oversized/digest/path abuse, stale URL cannot overwrite, one optional immutable temp attachment prepared/pinned before usable quote and atomic admitted link, authorized durable-to-temp snapshot separately charged, deleting original cannot affect snapshot, OPEN/live pin/hold guards, delete pending until verified physical removal then accounting once, stale writer/multipart/orphan handling, unattached expiry only if no live reservation/pin/hold. Bounded synthetic report only from eligible accepted evidence, separate actual digest, no duplicate manifest/retry, explicit permitted durable export, no automatic raw evidence/oracle copy. No claim of immediate presign revocation/byte recall; approved bounded proxy for strict access-time authorization. S02-01/02 storage outage/restart/restore: no effect on execution terminal/GPU release or finance eligibility; reconcile exact version/bytes/quota/pin/hold and report availability.

U01-A..J retained above. 27 route candidates freeze with owners, real role journeys PUBLIC landing/network/explorer/login; CLIENT wallet/marketplace/attachment/fund/admit/job/evidence/dispute/storage/history; WORKER wallet/registry/listing/assigned jobs/rep/payout; ADMIN read-only monitoring/jobs/dispute/retention/chain. Negative route and backend RBAC/ownership, direct deep links, in-memory JWT reload/logout/late response isolation, exact BigInt amounts, no fake progress/finality, stale/offline/expired/quarantine/empty/error states, no per-refresh RPC. Actual browser screenshots at1440/768/390, reflow320 CSS px, 44px primary controls, WCAG2.2 AA target with measured contrast and manual keyboard/focus/screen-reader plus automated scan, approved browser/wallet matrix and asset/font/dependency provenance; reference permitted Inferix capture/owner ACK or separately approved alternative/exception, no automatic waiver. No screenshot-only PASS, no fixture data in real E2E, no production dependency install here.

## Performance profile and measurement contract

Preserve exact [ADR-007](../../decisions/ADR-007-load-test-configuration.md) PERF-736-V1, PERF-SEED-V1, QA-PER-01/QA-SCA-01, PER/SCA/LDCFG IDs. k6 pinned; separate generator4vCPU/8GiB LAN; SUT8vCPU/16GiB SSD, API2 execution units, Manager1, Simulator1 cap128. Exact 736 active VUs at every plateau tick (552 Client/147 Worker/37 Admin), ramp120s, plateau600s scored only, max one outstanding HTTP action/VU, 5s think after completion, deterministic per-VU streams seed20261017. Client mix40% catalog/30% own Job/15% retained result/15% submit; Worker40% own listing/30% assigned jobs/20% lifetime rep/10% valid price edit on disjoint reserved listing; Admin50% dashboard/30% queue/jobs/20% disputes/rep read-only. No extra UI polling/storage/chain signing added to baseline. Seed counts 1x 200/600/12000/600 vs 5x1000/3000/60000/3000 (workers/listings/terminal/queued), same active principals/hot Listing subset, exact 1x subset in 5x, legal retained evidence, unchanged seed/reset and normalized hashes. Per ADR007 new job count1/2/4 weights80/15/5%, duration2/5/10 weights50/30/20%, deterministic fixture outcome mix80 SUCCESS/10 JOB_FAULT/10 WORKER_FAULT; no new user SLA. 3 independent restored runs per scale, paired indices; 6 baseline runs. Freeze machine/OS/quotas/DB/config/pool/versions/telemetry/endpoint mapping and generator digest. Generator CPU p95_1s<=80% of4vCPU, peak RSS<=85% of8GiB, zero dropped/skipped and unexpected transport failures; expected legal fixtures, no silent skip or wrong endpoint/role. Each valid run >=1000 successful read and >=500 successful submit server-side samples, nearest-rank sorted[ceil(.95*n)-1]; read p95<=2.000s, successful submit<=3.000s, external VU-facing HTTP500..599/all plateau VU-facing responses <.01, zero safety violations. No averaging runs to hide failure or dilution with internal HTTP. Report unexpected4xx/transport/timeout and incomplete work, request IDs/time windows/sample counts, throughput per600s, queue age/depth, locks/pools/CPU/RSS/slow query plans and recovery evidence. Missing validity/evidence => BLOCKED/ERROR; valid SUT failure => FAIL, never discard saturation or low completion as a generator problem. If insufficient successful samples due to SUT, explicitly report SUT failure/incomplete workload and blocked percentile, never release PASS. Safety violation FAIL regardless of profile validity. Scaling ratios latency5x/1x<=1.50 and throughput>=.85 are hypothesis SUPPORTED/REFUTED/UNMEASURED, not extra SLA.

Separate candidate PERF-736-FUNDED-V1: 736 role mix and 3 independent runs per 1x/5x =6 funded +6 baseline =12 planned. Exact funded profile endpoint/action mapping, versioned seed/clock/action readiness and resource allocations for Gateway/Admission/Adjudicator/Maintenance/SeaweedFS/Anvil need owner ACK and approved profile amendment; do not claim old profile equivalence without it. Actual valid local chain funded/bound escrows, canonical projection through Gateway, unique immutable terms/current wallet/registry/Listing versions, sufficient credits/gas/valid expiry/unused intents and coherent DB+chain restored snapshot, no fake DB flags. Because admission is autonomous, fixture preparation must use separately authorized isolated setup/gating that prevents premature admission without bypassing production invariants; exact lawful admission trigger/fixture method freeze before run or BLOCKED. Keep genuine confirmed-funded action start to durable QUEUED commit, including queue wait; freeze correlation and server timing before campaign, no worker-dequeue shortcut, no 202 Pending counted. Also record client-observed completion, pending/incomplete/error/backlog and full actual quote/fund/bind/finality/admission timings separately. Successful-only percentile cannot hide missing or failed operations; preserve validity and safety. Same 2s read/3s committed admission/<1% external5xx/zero safety selected targets per valid run. No public testnet load. Original regression on exact compatible accepted baseline or separately approved isolated pre-cutover test profile; release funded campaign on exact RC candidate, legacy incompatible writers fenced, no production bypass to satisfy benchmark. Actual old baseline rerun and RC compatibility evidence, exact timing and endpoint amendment pending. Separate exploratory UI polling/storage/chain throughput sizing; no new fixed end-to-end finality SLA.

## Fault injection, operations, security and release acceptance

| Candidate | Fault and expected result |
|---|---|
| R11-F01..04 | Manager kill QUEUED/after allocation, Simulator restart RUNNING, lost callback ACK: durable queue/attempt/outbox, deterministic replay and no double effect |
| R11-F05 | API crash after admission commit: recover unique durable mapping |
| B05-F01..03 | before broadcast, sent ACK lost, lease expiry/stale worker: exact signed bytes/hash persisted first, same semantic replacement, nonce/lane/fencing/reconcile |
| B05-F04..07 | duplicate/reordered/truncated events and restart, shallow reorg, finalized inconsistency/deep reorg, stale/disagreeing RPC: atomic contiguous checkpoint, pending retraction, generation quarantine, no terminal rollback |
| S02-F01..03 | storage outage, after upload before manifest, after physical delete before accounting: report availability independent, immutable recovery/orphan and quota once |
| R08-F01 | adjudicator unavailable: OPEN retry/alert, preserve evidence |
| R11-F06..08 | pool/executor/queue saturation, active shutdown, DB unavailable: bounded backpressure/drain, durable unresolved work, fail closed and reconcile |
| R14-F01 | old backup restore: canonical consumed escrow/action/nonce and exact object/hold reconciliation before resume |
Inject deterministic barriers before commit, after commit before ACK, and external effect before local ACK where applicable; reproducible fixture, exact process/config, observe committed invariants and timing, no process-health-only proof. Local Anvil explicit reset/deployment identity; Sepolia primary + independent common finalized height/hash and relevant canonical event/state verification, no silent fallback, pending observer non-authoritative. Bound RPC/queue/pool/drain and freshness/lag calibration pending. Manager runnable first durable recovery action <=120s with DB intact after restart with connectivity; not same as execution grace and not a universal DB-loss/chain reorg RTO. Chain/storage outage never blocks accepted terminal/release. No network under domain DB locks.

Encrypted off-host coordinated DB+object/version manifest backup, 24h cadence/7d rolling retention/RPO<=24h/RTO<=4h calibration (not financial loss guarantee). Verify decrypt/hash/keys/access, actual DB schema/grants and exact bytes/version at consistency point, no two unrelated snapshots assumed atomic. Restore isolated/quarantined, reconcile canonical escrows/consumption/actions/nonces and DB loss/unknown commit, actual storage quota/pin/hold/missing objects, apply approved TTL and D15 privacy, no blind replay or reopen. Measure actual data loss/RPO and recovery/RTO, unresolved required data keeps affected operation HOLD. Seven-day rolling retention alone does not guarantee OPEN-held evidence recovery; reviewed held-evidence backup coverage and exception policy required, no fake resolution or indefinite blanket retention. Fresh install and additive upgrade from exact accepted P2 migration head, real grants, atomic funded cutover, legacy no retrocharge, failed migration stop, compatible app rollback/forward fix, no destructive downgrade with data, chain effects cannot be undone by app rollback; versioned contract drain/reconcile. File15 aligns DEVOPS-05/#97 and exact artifact manifests.

R12/B07: JWT exact accepted HS256/900s claims/Unicode/body limits, API 401/403/safe foreign404, separate internal token auth, parser/path abuse, real SQL roles and oracle isolation, SIWE/replay/wrong-chain/amount consent, contract least privilege/reentrancy/cap/conservation, chain allowlist/local/approved Sepolia only, storage private ACL/immutable bytes, volatile session and no stale cross-account data, sanitized public aggregate/deployment directory no public internal joins, no secret/private key/PII/raw proof in repository/images/logs/fixtures/CI or frontend, pinned dependencies/license/vulnerability scan and SBOM, separate signer lanes/governance and revoke/quarantine/safe exits. Static scans reviewed, no blanket exit-code proof. No unresolved mandatory safety failure may be waived by a known-limitation note: unauthorized/duplicate transfer/mint/admit, unfunded release Job, capacity/FIFO/double release, invalid receipt/effective correction, deletion of required OPEN evidence, oracle/secret/cross-tenant disclosure, mainnet/real-value path, fabricated finality/metrics/evidence or unprovable exact RC. Other security findings triage documented, no unresolved critical/high without explicit disposition under G-RC5 and no mandatory invariant exemption.

## Test ownership, gate and evidence aggregation

Preserve 30 specialist groups (7+6+5+6+6) and 24 system groups as different traceability levels, not 54 independent features. TV1 A05D composition/A07B CI/A07C integrated benchmark/recovery/A07D candidate; TV2 B05A compatibility/B06A restore/B06B real-role/race; TV3 C05A golden/C05B invariants/C05C chain/security; TV4 D06A browser/D06B races/D06C perf handoff; TV5 E01B P2 regression/E06B Client integrated acceptance. All slice owners test-first before applicable merge, no first safety test deferred to final suite. L1* planned second independent reviewer for important evidence, actual diff risk/active policy may raise classification, actual cross-owner ACK and independent human review required. Grouped task delivery retains each test ownership/evidence record and highest review level. No independent review inferred.
G3 task-specific after design/normative/ACK prerequisites, A05D separate G4 verification authorization, then B06B/C05C/D06A/B/E06B actual isolated domain integration and D06C handoff, A07C consolidated evidence, A07D prepares exact RC artifact, G5 final sign-off. Separate G4 activation after applicable integration/safe exits/cutover proof and explicit decision; no release/public exposure before G5/G6, no E2E-before-composition cycle. No gate permission here.
Per-case evidence: case/group and requirement/ADR/IF/task/PR IDs; owner; exact HEAD/tree/base/dependency SHA; environment/toolchain/image/migration head/chain manifest/storage version/config (no secrets); fixture/seed; exact command/time window; expected/actual, raw log/CI/artifact URL; committed invariant reconciliation and actual status, failure/reproduction seed, actions, source/consumer ACK and independent reviewer. Re-review/rerun impacted evidence on changed revision/current base; preserve failed run and regression, no cherry-picked green retry or stale PASS. NOT_RUN (not executed), BLOCKED (missing prerequisite/invalid profile), ERROR (infrastructure/evidence error), FAIL (actual oracle/target violation), PASS (actual valid evidence on exact revision). Only mandatory applicable PASS or explicitly reviewed nonapplicability under existing scope (not waiver of mandatory safety) supports group PASS; any mandatory FAIL/NOT_RUN/BLOCKED/ERROR or unexplained flaky safety keeps HOLD. Structural coverage != product coverage; no arbitrary global line-coverage SLA or counting shared links as tests. Requirement/safety branch coverage and test oracle reviewed. All new cases NOT_RUN.
| Gate | Mandatory evidence | State |
|---|---|---|
| G-RC1 | approved L3 scope, 30/37 and decisions, normative sync/ACK | HOLD |
| G-RC2 | exact accepted P2 closure and real execution | HOLD |
| G-RC3 | all required functional features and U01 | HOLD |
| G-RC4 | DB race/receipt/dispute/retention/financial/reorg correctness | HOLD |
| G-RC5 | security and reviewed dependencies/roles/keys/oracle/privacy | HOLD |
| G-RC6 | valid baseline and funded performance plus recovery | HOLD |
| G-RC7 | backup/restore/retention/observability/shutdown/rollback | HOLD |
| G-RC8 | exact RC images/ABI/schema/config/SBOM/CI/runbooks/owner sign-off | HOLD |
Phase4 deploy exact approved RC only; no features to fix missing Phase3 gates.

## Finding ledger (16)

| Finding | v0.2 design response | Pending closure |
|---|---|---|
| AC-P1-01 | 67 requirement rows, 24 groups, 86 task rows/300 links | exact runnable case mapping and owner ACK |
| AC-P1-02 | both-order barrier race and committed-state oracle matrix | actual SQL locks/races |
| AC-P1-03 | actual role/ACL/SECURITY DEFINER/ORM proof | DDL/grants and real-role tests |
| AC-P1-04 | Foundry profiles/contract invariants and non-vacuous transitions | pinned toolchain and actual campaigns |
| AC-P1-05 | canonical funded state, abandon/late fund/unknown/cutover | ABI/DTO/UoW and real chain tests |
| AC-P1-06 | accepted P2 dependencies, exact V1/cache/deadline/recovery | actual integrated regression |
| AC-P1-07 | independent anchor/settlement, D15 minimal proof/retry | exact policy/vectors/expiry |
| AC-P1-08 | trusted cutoff, effective correction, OPEN hold | normative delta and role/race tests |
| AC-P1-09 | pinned S3 capability, immutable/quota/delete evidence | B05A and actual store proof |
| AC-P1-10 | separate funded 736 profile, 12 planned runs and no 202 counted | exact fixture/timing/profile/host and real results |
| AC-P1-11 | coordinated backup/restore and canonical reconciliation | File15 restore rehearsal/policy |
| AC-P1-12 | hard-stop security and aggregation | actual security/test evidence |
| AC-P2-01 | U01-A..J real role/viewport/reference/accessibility | reference and actual browser proof |
| AC-P2-02 | deterministic crash/reorg/unknown/outage matrix | actual fault harness and evidence |
| AC-P2-03 | exact evidence status schema and flaky HOLD | real results/reviews |
| AC-P2-04 | specialist ownership and G4/G5 sequence, controlled grouping | actual per-task/group plan and approvals |
All 16 findings addressed in design or assigned explicit pending evidence; none technically closed. Structural validation only, no application tests, no mock PASS, no normative changes. TV1 accepted Task Assignment v0.3 @37a3af56, AC-D01..12 selected and controlled grouping requested; Acceptance Criteria v0.2 and AC-ADD-01 accepted at d55db49d; RR-D01..12 selected; revised Release Readiness v0.2 pending. No grouping/branch creation/code/runtime/merge permission. PUB/G3/G4/G5/G6 and MERGE HOLD. Next step: TV1 exact-revision re-review of this remediation, then separate publication checklist. No code or merge authorization.


## Release Readiness alignment
TV1 explicitly accepted Acceptance Criteria v0.2 and AC-ADD-01 controlled task grouping and selected RR-D01..12 option A, with no additional requirements, on 2026-12-02 (Asia/Bangkok) at PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`. This records approval of the pinned File14 text and grouping policy, and release-design directions only. Historical record at d55db49d: the revised File15 text and final package had not yet been accepted; see the current FPC ledger in File15.
[Release Readiness v0.2](PHASE3_RELEASE_READINESS.md) defines G-RC1..8/G5 exact accepted RC and G6 target-specific authorization. Phase3 feature-complete and release-ready; Phase4 deploy-only. Preserve 30 FR/37 NFR, 24 system acceptance groups/30 specialist groups, 86 logical task IDs/300 task-to-group links, 30 packages, 225-edge/17-layer DAG, 12 interfaces and 18 architecture decisions. AC-ADD-01 policy accepted; 80-PR scenario selected for planning only, no concrete group authorized. All new tests NOT_RUN. PUB/G3/G4/G5/G6, registry publication, deployment and MERGE HOLD.
File14 v0.2 and AC-ADD-01 accepted at exact prior HEAD, not acceptance of later diff. G-RC1..8 mandatory evidence and 12 planned benchmark runs unchanged; A07D candidate preparation before G5 final approval. Exact manifest checksum binds evidence and separate protected sign-off; Phase4 target G6 verification, no deployment based only on technical CI or registry publication. Restore drill every RC and material recovery change, 24h/7d/RPO24h/RTO4h calibration, D15 and chain quarantine; actual evidence pending. No new test IDs or claims.

## Final consistency oracles (all NOT_RUN)
- R04/R05/R12: preserve accepted internal dispatch exception: wrong/missing MANAGER_DISPATCH_TOKEN rejected before body read; authorized request exceeding configured streaming limit -> 422 VALIDATION_ERROR (never 413), no accepted Attempt or raw-body echo; assert bounded stream handling and that Manager does not retry unchanged oversized immutable Outbox payload, change payload, create a new allocation/Attempt or extend deadline. Preserve existing failure/recovery classification. Reuse applicable approved API/Simulator/Manager test IDs and pin exact tests in specialist review (NOT_RUN).
- R01/R09/R12: preserve public Login and Listings POST/PATCH 16,384-byte inclusive bound, over-limit declared or actual stream -> 413 PAYLOAD_TOO_LARGE; Login before account read, Listings invalid auth 401 / wrong role 403 before body, no Listing UoW/SQL/mutation on rejection. Logout any nonempty body or nonzero declared Content-Length -> 400 INVALID_JSON before authentication/account read. Reuse applicable existing API-AUTH-03/API-AUTH-12 and API-LIST-07/API-LIST-11 cases; no universal 413 or precedence change. All new evidence NOT_RUN.
- R05: restricted Phase 2 D-01 Option C SHA-256 + trusted binding comparison; SAME ->202 DUPLICATE, DIFFERENT digest/binding ->409 RESULT_ID_COLLISION, first durable ingress ->202 STORED. Assert no broad API raw-evidence SELECT; independently assert Simulator original byte/ID replay. Phase 2 D-16 B cold restart, PR #60 FAILED_NO_RECEIPT A and P3-D16 finality are distinct.
- R01/B01/B02: create valid unpriced/unregistered own Listing; accurate readiness display; reject usable funded quote without price/verified/canonical readiness, reject stale/reorg/fence mismatch; admission requires canonical BOUND and locked guards. D04A isolated policy not actual readiness before A04B and proof.
- R08: durable detected_at alert clock; WARNING <=+1h, CRITICAL at +24h if unresolved, healthy retry <=15min, expired purge <=1h after resolution. Filing time is not detection.
- R13/R14: A07B exact tested operations -> A07C rehearsal/acceptance -> A07D candidate -> G5. G4 verification before domain E2E, separately approve activation after evidence. Post-workflow promotion/retry reuses exact approved RC/target/digests without rebuild; executable/artifact change requires affected rerun.

## Current package review status
TV1 explicitly accepted Release Readiness v0.2 at PR #95 @ `90bfee86459ffe28bec76dad821c59800074e448` and selected FPC-D01..06 Option A on 2026-12-02 (Asia/Bangkok), without additional requirements. This authorizes proposal-only remediation and an 80-delivery-PR planning reference, not acceptance of the resulting exact diff, stakeholder acceptance, independent review, actual source/consumer ACK, code, runtime, registry/deployment activation or merge. All 15 original pinned document reviews are recorded; subsequent alignment diff remains subject to TV1 re-review. Current package: DESIGN_REVIEW_ONLY / CODE_HOLD / DO_NOT_MERGE.
Canonical current ledger: [File15](PHASE3_RELEASE_READINESS.md).

## FPR-D01 acceptance alignment
TV1 explicitly selected FPR-D01..04 Option A at PR #95 @ `ce2d292ce2745e6ad4228d9cf95b060c68fda7ab` on 2026-12-02 (Asia/Bangkok), without additional requirements: preserve endpoint-specific existing contracts; record exact publication provenance and complete inter-phase ACK template/PR description; record the separate main dependency security blocker and proposed remediation scope only; preserve publication governance and the 86-task canonical DAG/80-PR planning reference. This authorizes this bounded docs-only revision and PR description update, not acceptance of the resulting exact diff, independent stakeholder/owner acceptance, human review, actual ACK, code, merge, runtime, registry or deployment activation.
The preceding endpoint subcases extend existing R01/R04/R05/R09/R12 oracles without adding any requirement, acceptance group or task mapping. Existing normative source contracts remain unchanged; actual test case IDs/fixtures and exact evidence are required before affected implementation/release gates.
