# Phase 3 Acceptance and Evidence Matrix

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV1 + all owners  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

All cases NOT_RUN. Map to requirements matrix; this is proposed minimum, not replacement for original FR/NFR test design. Use disposable DB/Anvil/object storage, deterministic seed, actual non-superuser roles, exact source/tree and CI run. No simulated PASS labels. 
| Group | Scenario and pass oracle |
|---|---|
| R01 | Worker creates/edits own valid listing; cross-owner forbidden; catalog and key readiness accurate |
| R02 | DB-backed FIFO head blocked, capacity/pause/cancel/allocate races; never overallocated; one winner; release once |
| R03 | validated submission creates one QUEUED Job and protected reference, wrong owner/paused invalid rejected |
| R04 | deterministic happy/failure/fallback, running completes across restart, timestamps/fault categories correct |
| R05 | signed V1 vectors, tamper, wrong key/context/attempt, replay, rotation/fence; no invalid reputation or double effects |
| R06 | dispute at cutoff-1us accepted, at/after reject, duplicate/ownership/eligibility checks; expected mismatch upheld, match rejected; unchanged receipt; retry once |
| R07 | lifetime counters correct, zero denom N/A, corrected effective delta once, retention does not decrement |
| R08 | 23d boundary and active jobs; OPEN hold, missing marker repair, warning <=1h, critical at 24h, 15min retry healthy, expired purge <=1h after resolve |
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
