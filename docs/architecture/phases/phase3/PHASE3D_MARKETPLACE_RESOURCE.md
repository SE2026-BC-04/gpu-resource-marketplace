# Foxism Phase 3D — Marketplace, Provider and Resource Management

**Version:** v0.2 / 2026-12-01  
**Package revision:** FPC-D01..06 A remediation (2026-12-02); resulting exact revision pending TV1 re-review. Historical approval labels apply only to pinned texts.
**Owner:** TV4 — Marketplace and Resource Management  
**Status:** DRAFT / TV1_P3D_V0.2_APPROVED / CODE_HOLD / DO_NOT_MERGE  
**Evidence:** design only; all new policy/API, real PostgreSQL race, browser, chain integration and performance tests NOT_RUN.  
**Accepted design baseline (unchanged):** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).  
**Reviewed proposal:** PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`, 2026-12-01. TV1 explicitly accepted Phase3C v0.2 and selected P3D-D01..10 all A; no additional requirements. TV1 accepted revised v0.2 at PR #95 @ 27d0d218ac30fc056efaa179cd087b2d7fb17c53 on 2026-12-01; subsequent Phase3E alignment does not independently approve changed text. No independent approval inferred.

## 1. Goal, boundaries and selected directions
Finish catalog, owner-safe Listing management, exact pricing, Provider readiness and complete Provider/Marketplace/Network UI. Retain strict per-Listing FIFO, original state machine and PostgreSQL capacity/reputation authority. TV4 owns Listing policy, quote pricing/eligibility, pure FIFO policy and role views. TV2 owns DB queries, UoW, locks, migrations and correction; TV1 owns Manager, scheduler loop, Gateway/indexer, Admission Worker and shell; TV3 owns identity proof/registry/quote signer/escrow; TV5 owns Client intent/funding, admission application contract and Job detail. Shared typed ports and ACK, no parallel competing implementations. See [Master](PHASE3_MASTER_ARCHITECTURE.md), [Register](PHASE3_DECISION_REGISTER.md), [Interfaces](PHASE3_INTERFACE_CONTRACTS.md), [Phase3A](PHASE3A_SYSTEM_INTEGRATION.md), [Phase3B](PHASE3B_DATABASE_STORAGE.md), [Phase3C](PHASE3C_SECURITY_BLOCKCHAIN.md), [Phase2D](../phase2/Phase_2D_v0.9.md), [API](../../../design/api-contract.md), [Database](../../../design/database-design.md). Worker remains seeded; no public Worker onboarding, GPU discovery, real workload/hardware attestation, real price/payment, auction, multi-worker jobs, auto-matching, backfill or fair-share. No normative changes here.

| ID | Selected A | Remaining review |
|---|---|---|
| P3D-D01 | ACTIVE/PAUSED only; unpriced/unregistered Listing may exist, cannot admit funded Job; no DELETE | exact DTO and guards |
| P3D-D02 | Positive exact integer FXTC base units/GPU-second, checked total <= uint256 and configured token cap; no mock-price conversion/default | price parser/bounds and final token configuration |
| P3D-D03 | Commercial listing_version and price_version; changes invalidate unadmitted quote; allocate/release do not increment; admitted terms immutable | DDL/version increment/lock proof |
| P3D-D04 | Verified EOA and canonical finalized registry financial gate; preserve Ed25519 signer readiness allocation gate with warning | source freshness and projection/role proof |
| P3D-D05 | No quote GPU reserve; enqueue_seq at atomic funded admission; requested <= total capacity, may exceed free; strict per-Listing FIFO | transaction race proof |
| P3D-D06 | Backend filters, keyset created_at DESC,id DESC, default20/max100; no price/reputation sort first slice | query/filter bounds/index/cursor proof |
| P3D-D07 | Configurable 2s scan, bounded rotating Listing cursor, numeric work/pool budget pending; no additional table unless reviewed need | TV1/2/4 progress and measured sizing |
| P3D-D08 | Role-scoped Provider dashboard, lifetime DB reputation, sanitized public aggregate; 5s private/15s public polling calibration; no RPC per refresh | privacy, load and exact refresh policy |
| P3D-D09 | Versioned v2 Listing/quote/readiness API, shared domain UoW with v1, v1 read compatibility, fence incompatible writers at cutover, optimistic guard for v2 PATCH | exact URLs/DTO/precondition/error/version migration |
| P3D-D10 | Six packages, 16 proposed task PRs, test-first/independent reviews/source-consumer ACK | File13 decomposition and gates |

## 2. Observed Phase1/2 baseline and closure gate
Read-only inspection at main@8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5 (tree 5b6b2da9e5eadff54c8402c43293abf5e970e00c), distinct from accepted proposal base. Listings package service/policy/ports/models/schemas/router/cursors/errors and frontend api/listings.ts, ui/listings/* exist. Existing read/mutation routes, RBAC, uniform non-owner 404 and request bounds to retain.
| PR | Observed state on review | Dependency |
|---|---|---|
| #17 @ 2e3a613851fa2c9d78e6ff1ed177a1f4f975477a | MERGED | GPU-004 core and UI |
| #31 @ 48c88b97bc9eff05cec0dd0e54eb123b3d761db6 | MERGED | PostgreSQL Listing persistence |
| #64 @ b54480b90f84978ac530a6b15882d9b6a47e6fd5 | OPEN/Draft | pure FIFO policy |
| #76 @ 52d05effe6ac35860f9c90511bba83e6b770818d | OPEN/Draft, stacked on #64 branch | TX-ALLOCATE policy contract tests |
| #66 @ 8e86dfff55749c9663c8c23c3635bced0b971d99 | OPEN | B-IF-07A discovery/cycle contract |
| #86 @ 035b5f95a78bc5e629bb0f6e9c05047f13e4f677 | OPEN | Supervisor Scheduler wiring |
Observation not accepted runtime closure or CI evidence. Recheck actual accepted successors/merges, TV2 R2 guards/grants and TX-SUBMIT/TX-ALLOCATE/TX-CANCEL/TX-FINALIZE/worker advisory, TV3 G1/two-active-key quiesce, TV5 attempt/outbox/retry/release and TV1 scheduler orchestration. P3D-01A freezes accepted SHA/tree, Alembic head, interfaces, tests and exact source/consumer ACK; no dependency on open PR at integration. Do not infer Phase3 stacking policy from historical #76. P3D-01B verifies baseline integration (real DB), not a second scheduler. Isolated work only under own later approved task gate; no rebase or code permission now.

## 3. Architecture and authority
```mermaid
flowchart TD
  C[Client Marketplace] --> A[Role-safe Listing and read API]
  W[Provider Console] --> A
  A --> P[TV4 pricing and readiness policy]
  A --> DB[(TV2 PostgreSQL and read models)]
  P --> I[TV5 Intent application and TV2 immutable snapshot]
  I --> S[TV3 EIP712 quote signer]
  S --> C
  C --> E[Client wallet fund on JobEscrow]
  E --> G[TV1 Gateway canonical projection]
  R[GPURegistry] --> G
  G --> DB
  DB --> AD[TV1 Admission Worker / TV2 funded TX-SUBMIT]
  AD --> DB
  M[TV1 Scheduler] --> TX[TV2 TX-ALLOCATE]
  TX --> F[TV4 pure FIFO policy]
  TX --> DB
```
Logical calls, not new independent HTTP services. PostgreSQL is authoritative for owner, model/VRAM, capacity, commercial versions, Job state/FIFO, lifetime reputation; configured EVM registry and escrow authoritative for their financial state only, projected by TV1/2. Provider ref identifies Worker profile, not individual physical GPU; one Worker may own multiple simulated Listings. No RPC, wallet signature request, storage transfer or external signing call under domain locks. Use Phase3B reviewed L0-L5 extension and baseline Worker-advisory-first where required, Listing-before-Job, READ COMMITTED and locked recheck. Do not make terminal/release or already-admitted FIFO depend on RPC.

## 4. Marketplace listing/read contract
Authenticated CLIENT/WORKER/ADMIN may browse public-safe metadata, default scope marketplace returns ACTIVE only (including unpriced/unready ACTIVE unless readiness filter applied); direct detail can show PAUSED, not a request to admit. Owner WORKER scope=mine includes ACTIVE/PAUSED; ADMIN scope=all read only. Preserve trusted owner resolution and role checks in SQL; no public raw catalog or private worker/job fields added by network endpoint.
Card/detail: GPU model, VRAM, simulated badge, total/allocated/available GPU counts from authoritative DB snapshot, price configured or not, lifetime reputation N/A or rate/counts, independent Provider and signer readiness/freshness, actionable CTA for eligible Client, explicit reason and recheck. available_gpu_count = total_gpu_count - allocated_gpu_count is unallocated physical-model capacity, not guaranteed immediate start or reservation. PAUSED may have free GPUs and running work. accepting_funded_jobs is a Listing/Provider/system admission-readiness projection, not proof that particular Client, balance, allowance, request, attachment, quote or future admission is valid. No false CTA guarantee or fabricated availability.
| Candidate backend filter | Semantics |
|---|---|
| q or gpu_model | bounded normalized model search (exact case/collation/escaping contract pending) |
| min_vram_gb | positive integer minimum |
| min_available_gpu_count | nonnegative integer unallocated capacity snapshot, not FIFO start guarantee |
| min_price_base_units / max_price_base_units | exact bounded integer strings, ordered range; unpriced excluded when price filter used |
| accepting_funded_jobs | readiness filter on DB/canonical projection, stale/unknown not ready |
| min_success_rate | exact validated ratio candidate, N/A excluded when threshold applied |
Preserve scope/status rules, default limit20/max100/min1 and keyset created_at DESC,id DESC; immutable sort keys, bounded/tamper-evident opaque cursor binds normalized scope, filter, sort, authorized identity where required and version. Reject malformed, duplicate/unknown/unbounded query fields, invalid limit/price/ratio, incompatible scope/status and mismatched cursor using reviewed error envelope. Parameterized SQL, no arbitrary sort/column SQL; indexes/EXPLAIN and 1x/5x evidence with TV2, avoid unbounded scans/N+1 and frontend filtering of all rows. No price/reputation sort in first slice, separate review if later added. Keyset not a cross-request snapshot: mutable filters/eligibility and concurrent inserts can change membership. Do not promise all matches or stable count across pages under updates. Each response has authoritative observedAt/freshness; chain stale yields blocked readiness while DB catalog remains usable if safe.

## 5. Listing lifecycle and version semantics
```mermaid
stateDiagram-v2
 [*] --> ACTIVE: create owned Listing
 ACTIVE --> PAUSED: owner pause
 PAUSED --> ACTIVE: owner resume
```
Two states only; independent price, wallet, registry, chain readiness and signer readiness are attributes/reason codes, not new states. Create from trusted JWT WORKER -> seeded workers.user_id -> owner; allocated=0, default ACTIVE. May create without FXTC price or registry; cannot admit funded Job until ready. No DELETE/ARCHIVED, public Worker signup or API manual allocate/release. Server-owned id/worker_id/allocated_gpu_count/timestamps/versions/status not writable via metadata fields; status only pause/resume. Preserve Phase1 input validation and CR-GPU-004-BODY-01 (16384 raw bytes inclusive, 8 nesting levels, auth and role before body, streaming bound, UTF8/JSON/depth/duplicate checks before UoW). Owner edits use existing TX-PAUSE-EDIT and Listing lock; unknown/nonowned mutation uniform 404. No-op edits preserve no-op semantics. Metadata update all-or-none.
| Operation | Rule |
|---|---|
| model / VRAM actual edit | reject while any QUEUED or RUNNING Job; equal normalized value is no-op |
| increase capacity | positive int32 and DB bounds |
| decrease capacity | >= allocated_gpu_count and >= largest QUEUED request; allocated violation precedence |
| FXTC price set/clear | exact valid positive price or explicit unset (candidate null); unpriced blocks new quote/admit; no change to existing Job/escrow |
| pause | blocks new admissions/allocations after commit; queued stay queued, RUNNING finish/retry/release under P2 |
| resume | restores ACTIVE, scheduler may consider true FIFO head under P2 execution guards; new quote still requires financial readiness |
Legacy Job parameters, allocation and settlement unchanged by later commercial changes. API never writes allocated count; Manager domain transactions only. Existing Listing creation idempotency is not implied (same create body may make another Listing); no new table or API promise without approval.

| Version | Server-owned change rule |
|---|---|
| listing_version (commercial) | bump on actual model/VRAM/total capacity/FXTC price/status change; pause then resume bumps for each actual change; no bump on allocate/release, audit, telemetry, updated_at alone, signer/finality freshness or legacy mock-price-only edit |
| price_version | bump only actual FXTC price change incl set/clear; also commercial version bump in same commit |
| provider_version | GPURegistry versioned wallet/active change; current canonical projection and binding version separately checked |
| wallet_binding_version | increment actual active binding change per IF01/11 |
Use monotonic nonreused positive/bounded integer counters, checked overflow, string DTO representation; exact initial value/backfill/DDL pending TV2. Legacy existing Listings receive deterministic reviewed version initialization, null FXTC price (no inferred price). Commercial/version mutations and state guards atomic in shared UoW for every writer incl legacy-compatible routes; no version reset or ABA on restore, reconcile/fence restored affected data. No-op must not spuriously invalidate quote. TV2 verifies explicit and implicit locks/unique/trigger paths; version not substitute for owner/capacity/state/actual field recheck. V2 PATCH requires optimistic expected commercial version precondition (candidate expected_listing_version or If-Match; exact encoding/status pending); stale mismatches reject entire update even if otherwise valid. Do not accept expected version as replacement version. V1 writers can only remain enabled if upgraded to maintain all invariants through same UoW; otherwise fence/disable at cutover, including stale binaries, not frontend-only. Compatible v1 clients do not acquire new optimistic guarantee unless contract explicitly changed.

## 6. Exact FXTC pricing and Quote
P3C-D01 18-decimal FXTC and 1,000,000 FXTC supply cap are selected candidates, not release parameters. Separate nullable price_per_gpu_second_base_units from legacy mock_price_per_hour numeric(12,2). No conversion, default, real money or price-per-hour billing in funded quote. User display decimal FXTC per GPU-second (up to configured token decimals, 18 candidate), API canonical ASCII nonnegative integer string in base units (positive when configured), bounded length before conversion, reject fractional base units, bool/float/exponent/NaN/Infinity/sign/whitespace or overflow according to frozen parser; TV2 exact finite NUMERIC integer validation before scale coercion, TV3 uint256. Use Python exact ints and TypeScript BigInt/decimal-string conversion, no floating-point/Number for monetary calculation. Positive checked count/duration per existing int32/Listing total constraints; do not silently introduce new max operational duration. Quote total:
```text
amountBaseUnits = unitPriceBaseUnits * gpuCount * durationSeconds
0 < amountBaseUnits <= min(UINT256_MAX, configuredTokenSupplyCapBaseUnits)
```
Check multiplication/range before ABI/DB persistence and verify independently before signing. Cap bound is not assurance of user balance, current minted supply, gas or affordability. 0.01 FXTC/GPU-second * 2 GPUs * 60 seconds = 1.2 FXTC = 1200000000000000000 base units, illustration only. No commercial pricing ranges, default price, dynamic pricing, protocol fee or billing on measured elapsed time selected; final token cap and workload sizing pending. Full immutable fixed amount paid iff eligible effective SUCCESS, otherwise full refund per D12; no partial or fee.

### 6.1 Quote/Intent handoff
IF02 authenticated Client TV5 -> TV4 pure eligibility/pricing -> TV2 immutable Quote/Intent -> TV3 EIP712 sign outside locks -> fenced publish -> Client approve exact allowance and fund -> TV1 canonical deposit -> authorized bind before chain expiry -> finalized BOUND projection -> Admission Worker TV2 funded TX-SUBMIT -> TV5 read. TV4 does not issue independent quote signer, escrow or job create endpoint.
| Snapshot class | Data |
|---|---|
| Request / identity | trusted Client, listingId, gpuCount, durationSeconds, stable requestKey/fingerprint and optional authorized opaque attachment reference |
| Commercial | listing_version, price_version, exact unit/amount, relevant model/VRAM/capacity terms |
| Financial | payer/payee, binding versions, opaque providerRef/providerVersion, escrowId, chain, token/escrow/registry versions, deploymentId |
| Time | immutable chain expiry and fixed DB admissionDeadline, independent clocks (30min/60min candidates) |
| Authenticated terms | exact IF02/P3C EIP712 Quote order escrowId,payer,payee,amount,expiresAt,providerRef,providerVersion,deploymentId; chainId/verifyingContract domain; configured token/registry |
Internal IDs, count/duration, detailed versions/price remain off-chain; no raw internal Job/Listing ID on chain. Validate Listing ACTIVE, owner/role, valid positive price, count <= total capacity (NOT current free), verified payer/payee bindings and canonical Provider readiness. Sign outside locks then fenced check current immutable snapshot/version/eligibility before returning usable quote; same requestKey/fingerprint returns same intent, conflicting payload rejects. No GPU reservation, allocation, enqueue_seq or Job before atomic admission.
```mermaid
flowchart TD
 A[Select Listing and enter count/duration] --> B[Price and eligibility]
 B --> C[Persist immutable quote and intent]
 C --> D[Sign and fenced publish]
 D --> E[Client approve exact allowance and fund]
 E --> F[Canonical deposit then authorized bind]
 F --> G[Finalized BOUND projection]
 G --> H{Locked recheck valid before DB deadline?}
 H -->|Yes| I[Atomic QUEUED Job/reference/consumption and enqueue_seq]
 H -->|Definitive invalid and no Job proven| J[Durable ABORTED_NO_JOB and refund obligation]
 H -->|Transient/unknown| K[Pending reconciliation or quarantine]
```
Strict invalidation before admit on actual commercial/price/Provider/binding version change, including pause/resume; no silent reprice or refreshing old expiry. Allocation/release alone does not invalidate. Existing signed quote may still fund on chain until expiry if on-chain terms valid; observe late funding, no admission by stale version. FUNDED unbound reclaim by original payer at/after expiry; canonical BOUND no-Job refund only after durable definitive abort/proof, never infer no admission from missing row after restore/unknown COMMIT. Reconcile existing intent before new/refund; transient stale/reorg/unknown pending or financial quarantine, no blind abort/refund. Timely bind may finalize after chain expiry, admit only if still before fixed DB deadline under all guards. If admitted, original payer/payee/amount and execution parameters immutable; rebind, price or provider changes do not cancel existing work.

## 7. Provider Registry and independent readiness
Seeded Worker login -> TV3 SIWE/ERC191 verified EOA + TV2 atomic binding -> authorized durable registry request -> TV1 Registrar lane -> GPURegistry register/update/deactivate -> finalized canonical projection -> TV4 readiness read and TV5 admission. Provider ref opaque, active/version/wallet match checked on-chain both fund AND bind per P3C-D03; backend current finalized generation/freshness and wallet/version recheck required at admission. No public Worker registration or direct UI access to privileged registrar. Do not mark "ready" based on transaction hash, mined-only or pending observer on Sepolia; local Anvil uses explicit approved test policy, not public consensus. Projection read data alone not authoritative locked transaction proof. Rebind changes readiness and unadmitted quote; no new payee for admitted escrow, old exits remain available.
| Condition | New funded admission |
|---|---|
| no verified active EOA | block WALLET_NOT_VERIFIED |
| missing or inactive registry | block PROVIDER_NOT_REGISTERED / PROVIDER_NOT_READY candidate |
| transaction pending or stale/wrong chain/reorg | block REGISTRY_PENDING / REGISTRY_STALE / QUARANTINED candidate |
| finalized active canonical ref/version/wallet | eligible subject to other guards |
| unpriced or paused | block PRICE_NOT_CONFIGURED / LISTING_PAUSED |
Distinct Ed25519 Worker key/G1 SignerReadiness and D-18 two-active-key quiesce gate allocation under accepted Phase2 design; do not silently add an Ed25519 readiness requirement to funded quote/admit. Display signer warning / unknown as separate execution readiness, may remain QUEUED until allocatable; eligible Client cancel while QUEUED with correct refund. No fake GPU availability/online status, no chain gate added to already-admitted allocation/retry/terminal/release. Financial quarantine affects new financial actions/admission, not execution invariants. Final reason enum/freshness source/expiry/version and exact DTO pending.

## 8. FIFO Scheduler, capacity and races
Preserve P2D-OPEN-01 one Listing and at most one actual FIFO head per short TX-ALLOCATE, P2D-OPEN-02 PAUSED permits transport replay for already RUNNING attempt, P2D-OPEN-03 configurable initial 2s scan (not SLA; distinct from dispatch/finalization polls). FIFO by immutable enqueue_seq assigned under Listing lock when Job actually admitted as QUEUED. No quote time, blockchain fund time, UUID or client timestamp order. Existing legacy queued Jobs keep their ordering; no global cross-Listing FIFO. Example: quote A before B but B admission commits first -> B earlier in same Listing. Rollback sequence gaps harmless; duplicate submit never new enqueue_seq.
```mermaid
flowchart TD
 A[Locate candidate Listing without locks] --> B[Shared Worker advisory lock where required]
 B --> C[Lock Listing]
 C --> D{ACTIVE and Phase2 signer gate?}
 D -->|No| X[No mutation]
 D -->|Yes| E[Lock actual lowest enqueue_seq QUEUED Job]
 E --> F{Head exists and count <= free?}
 F -->|No| X
 F -->|Yes| G[Increment allocated count and RUNNING]
 G --> H[Allocation + Attempt + durable dispatch outbox]
 H --> I[Atomic commit]
```
No SKIP LOCKED on Listing or head in selected P2D policy, no head bypass/backfill. If head requests 4 and free=2, later job requesting 1 waits; other Listings independent. TV2 selects head under locks and passes immutable scalar snapshot to TV4 pure policy; no Session/SQL/commit owned by policy, no user/browser allocation. TV1 loop uses bounded rotating stable Listing cursor across ticks (wrap/progress across lock timeout/capacity-blocked/removed/new candidates, no hot loop), each short UoW with bounded wait, stop-aware/no overlapping scans. Cursor is progress hint only, recover from DB on restart without duplicate allocation; no new table unless proven necessary and approved. TV1/2/4 agree listing_scan_budget/work/time budget, executor/pool and fairness evidence under accepted load profile; no numeric budget, cross-listing fair-share SLA or 2s Job-start guarantee inferred. Dispatch/finalization cannot be starved by scheduler saturation.
| Required race | Oracle |
|---|---|
| pause/resume vs quote/admit/allocate | shared Listing serialization; strict commercial version; paused no new allocation, admitted queued preserved |
| capacity/model edit vs admit/allocate | locked total/allocated/largest queued and nonterminal guard; no partial changes |
| price edit or no-op vs admit | actual commercial/price bump invalidates, no-op/allocate/release does not |
| rebind/Registry/generation invalidation vs admit | current locked fence, no stale admission or retarget |
| cancel vs allocate | exactly one QUEUED winner |
| key rotation vs allocate | Worker shared/exclusive advisory and G1/two-key quiesce |
| same intent/retry vs admit/abort and v1 writer vs cutover | exactly one durable result, no unfunded new Job |
| RPC/registry/price outage vs existing Job execution | no extra chain dependency on allocation or terminal/release; P2 guards still apply |
Use real PostgreSQL barriers/multi-session harnesses and before/after invariants, not sleep-only mocks. Preserve P2D-TX-*, P2D-SCHED-* and DBTX-02..06 applicable original tests. No remote I/O under DB locks.

## 9. Provider dashboard, Reputation and Public Network
TV4 owns UI/read policy; TV2 read queries, TV1 shell/freshness, TV3 wallet/registration and TV5 assigned job/financial read projection. Server query owner/role scoping; never fetch all data then hide in browser. Worker sees own Listings, assigned Jobs, accepted role-authorized status/evidence, reputation, registry and own authorized payout/transaction projection only. No Client file/private profile, protected oracle, raw Inbox, private keys, manual payout or dispute adjudication. App ADMIN read-only. Display pending, finalized payout and refund separately, no locked escrow amount called earned revenue, no lifetime earnings promise after financial detail expiry. Job state counts are retained current rows (23d terminal detail), not lifetime total. Lifetime reputation = successful_jobs/(successful_jobs+worker_fault_jobs) from worker_reputation_aggregates; preserve fixed four-fraction string ratio contract, null/N/A at zero denominator (never 0% or 100% default). Effective verified SUCCESS and WORKER_FAULT only, exclude JOB_FAULT/SYSTEM_FAULT/CANCELLED/unfinished/invalid or unaccepted receipt. TV2 once-only corrected contribution and aggregate delta in resolution UoW; UPHELD not necessarily negative or refund; unchanged effective classification may have zero delta. Never mutate receipt or reconstruct aggregate from retained detail, never decrement on purge. No mandatory chain reputation anchor.
| Proposed UI route | Data and actions |
|---|---|
| /marketplace, /marketplace/:id | authenticated Client catalog/filter/detail, exact price, readiness/signer warning and quote CTA |
| /provider | own aggregate Listing/Job/capacity/reputation/registry/payout status |
| /provider/resources | own ACTIVE/PAUSED Listings, create/edit/pause/resume, version conflict refresh |
| /provider/workers | seeded own Worker profile, wallet/Registry and signer readiness; no public registration |
| /provider/jobs | candidate separate assigned Jobs route, coordinate File12/TV5 |
| /wallet, /transactions | shared role-scoped token/gas/history UI with TV3/1/5 |
| /network | public sanitized system aggregate only |
Use existing routes or reviewed redirects and Foxism design system; no copied Inferix identity/assets, File12 final route/layout/accessibility review. Responsive card/detail/form/table, loading/empty/error/401/403/stale/wrong-chain/version conflict, keyboard and clear action confirmation; no frontend-only authorization. UI must show simulated GPU/test credit labels, no false "live physical network" or geographic nodes. Price missing/readiness blocked reasons separate from Listing PAUSED.
| Public aggregate metric candidate | Source / meaning |
|---|---|
| Provider profiles | count seeded workers, not physical providers online |
| Registry-ready Providers | count distinct current canonical ready Worker profiles; if freshness unverified show unknown/stale, not fabricated zero/ready |
| Listed GPU capacity | sum total_gpu_count across explicitly labeled Listing scope |
| Allocated GPU capacity | sum allocated_gpu_count for same scope |
| Unallocated ACTIVE capacity | sum total-allocated for ACTIVE only, not guaranteed allocatable or financially ready |
| QUEUED/RUNNING counts | current committed jobs, aggregate only |
| Chain freshness | sanitized verified projection status/observedAt, no private diagnostics |
Public endpoint narrowly allowlisted fields, no wallet/Worker/Client IDs, per-user data, receipts, payout history, locations or private operational details. Aggregate SQL read snapshot and defined count scope (no double-count joins, zero vs unknown), bounded query/response, rate/load safeguards and security review; no public granular filter or arbitrary query. Do not equate simulation profiles with actual live GPUs. Candidate public metrics/privacy policy require stakeholder/TV2/3 review, including low-count inference risk. UI manual refresh + visible-tab 5s marketplace/detail/Provider and 15s network polling calibration; no overlapping requests, cancel on unmount/role switch, bounded backoff and hidden-tab pause/reduce. Chain stale shown truthfully while safe DB data remains readable; no per-refresh RPC, never silently show stale as current or cache another owner's response. Keep authenticated no-store; public bounded cache/freshness policy pending. No WebSocket requirement.

## 10. Versioned API candidates and compatibility
Keep existing /api/v1/gpu-listings, detail/create/PATCH/pause/resume, /api/v1/jobs?scope=assigned, /api/v1/workers/{id}/reputation, /api/v1/dashboard/worker role/ownership/error/body semantics as approved baseline until explicit normative delta. Versioned v2 contract selected, exact routes below proposed for coordinated freeze; no duplicate business implementation, no old create path bypass at funded cutover.
| Method and candidate endpoint | Role / owner |
|---|---|
| GET /api/v2/gpu-listings and /{id} | authenticated scope-safe TV4/2 |
| POST /api/v2/gpu-listings | WORKER TV4/2 |
| PATCH /api/v2/gpu-listings/{id} | owner WORKER, optimistic expected commercial version |
| POST /api/v2/gpu-listings/{id}/pause or /resume | owner WORKER, idempotent target state |
| POST /api/v2/job-intents | CLIENT TV5 application + TV4 price + TV2/3 snapshot/sign |
| GET /api/v2/job-intents/{id} | owner CLIENT TV5 |
| GET /api/v2/provider/registration | own WORKER TV3/4/1 |
| POST /api/v2/provider/registration-requests | WORKER authorized durable request TV3/4/1/2 |
| GET /api/v2/dashboard/worker | own WORKER TV4/2; assigned Jobs reuse versioned role read |
| GET /api/v2/network/overview | public sanitized aggregate TV4/2/1 |
V2 Listing DTO extension candidate (not complete schema; retain existing safe metadata/reputation/timestamps and IF10 source freshness):
```json
{
  "id": "listing-uuid",
  "gpu_model": "NVIDIA A100",
  "vram_gb": 80,
  "total_gpu_count": 8,
  "allocated_gpu_count": 2,
  "available_gpu_count": 6,
  "status": "ACTIVE",
  "listing_version": "12",
  "pricing": {
    "token_symbol": "FXTC",
    "token_decimals": 18,
    "price_per_gpu_second_base_units": "10000000000000000",
    "price_version": "3"
  },
  "funded_admission": {
    "accepting_funded_jobs": true,
    "reason_codes": [],
    "provider_status": "FINALIZED",
    "provider_version": "5"
  }
}
```
Illustrative ready response, not current Listing. Include observedAt/projection generation/freshness and distinct signer readiness (known/unknown/not ready) in frozen DTO; missing price/null and stale reason truthful; FINALIZED alone insufficient. V1 read accepting_jobs preserves old ACTIVE-only meaning and is NOT funded authority; new release UI consumes v2. Shared UoW/version increment for compatible v1 writers, incompatible legacy binaries/creation paths fenced by DB/control version at cutover (Phase3B); no legacy new Job without funding, identical retained retry allowed per IF04. V2 create/PATCH field allowlist, optional price unset, exact integer strings and expected version semantics; status commands not PATCH-writable. TV2/4/5 review version initialization/migration, idempotency, precondition (body vs If-Match), stale client handling and explicit retirement/compatibility of each old writer. Preserve body bounds/role order; exact request and response schema/error tests before normative sync.
| HTTP status | Candidate error or retained meaning |
|---|---|
| 400 | INVALID_FILTER, INVALID_CURSOR, UNKNOWN_FIELD, INVALID_JSON |
| 401 / 403 | invalid authentication / role forbidden |
| 404 | LISTING_NOT_FOUND for nonexistent/nonowned mutation |
| 409 | LISTING_PAUSED, LISTING_HARDWARE_LOCKED, LISTING_CAPACITY_BELOW_ALLOCATED, LISTING_CAPACITY_BELOW_QUEUED_MAX |
| 409 | LISTING_VERSION_CHANGED, PRICE_VERSION_CHANGED, PRICE_NOT_CONFIGURED, PROVIDER_NOT_READY, WALLET_VERSION_CHANGED, IDEMPOTENCY_CONFLICT; exact precondition code pending |
| 413 / 422 | PAYLOAD_TOO_LARGE / VALIDATION_ERROR |
| 503 | DEPENDENCY_UNAVAILABLE when safe requested service cannot be provided; not blanket failure of DB read merely for chain stale |
Use baseline redacted error envelope/request ID, auth/role precedence and typed validation; 202 pending not QUEUED or success, role-scoped query and no false financial outcome. Exact DTO/URL/error/filters require source-consumer ACK and explicit normative API/FR/NFR update later.

## 11. Candidate source layout
```text
backend/src/gpu_marketplace/
  listings/ router.py service.py policy.py ports.py schemas.py models.py cursors.py errors.py  # existing
            pricing.py readiness.py quote_policy.py queries.py  # candidate
  scheduler/ policy.py contracts.py                           # candidate only; reuse accepted #64 location
  provider/ service.py readiness.py schemas.py
  reputation/ network/                                       # read policies, TV2 query ownership
  repositories/                                             # TV2
  manager/                                                  # TV1 loop/executor
  blockchain/ jobs/                                         # TV1/3 and TV5
backend/tests/
frontend/src/
  api/ listings.ts provider.ts network.ts
  ui/listings/                                              # existing
  ui/marketplace/ MarketplacePage.tsx ListingCard.tsx ListingDetailPage.tsx MarketplaceFilters.tsx PriceDisplay.tsx
  ui/provider/ ProviderDashboard.tsx ProviderResources.tsx ProviderReadiness.tsx AssignedJobs.tsx ReputationCard.tsx
  ui/network/ NetworkOverview.tsx
  ui/design-system/                                         # TV1
```
Candidate paths only; no new files created outside design docs. Reuse accepted package/layout and ports, no second pure FIFO policy, separate repository/UoW from domain policy, no extra service/process or schema count implicitly approved.

## 12. Six work packages and 16 bounded task PRs
| Package | Goal | Consumers |
|---|---|---|
| P3D-01 | accepted Phase2 baseline and scheduler race/integration proof | TV1/2/5 |
| P3D-02 | catalog, search/filter, Listing management and Marketplace UI | TV1/2/5 |
| P3D-03 | exact FXTC pricing and quote eligibility/integration | TV2/3/5 |
| P3D-04 | Provider Registry readiness and Provider UI/dashboard | TV1/2/3 |
| P3D-05 | reputation and sanitized public network read model | TV1/2/3 |
| P3D-06 | browser, concurrency and performance handoff | all |

| Task | Proposed branch | Dependencies and bounded result |
|---|---|---|
| P3D-01A | docs/p3d-01a-baseline-evidence | accepted P2 SHA/tree, scheduler/DB/Simulator/role closure; docs only; File13 hard predecessors: none; review L0 |
| P3D-01B | test/p3d-01b-scheduler-policy-integration | 01A, accepted #64/#76 or successors and DB contracts; File13 hard predecessors: D01A; review L1 |
| P3D-03A | feat/p3d-03a-exact-pricing-policy | D12/TV2/3 accepted exact integer contract, isolated pure tests; File13 hard predecessors: C01A; review L1 |
| P3D-04A | feat/p3d-04a-provider-readiness | IF11 and TV1/2/3 accepted projection/identity contract; File13 hard predecessors: A04A, C03A, B04A, C03B; review L2 |
| P3D-05A | feat/p3d-05a-reputation-read-model | TV2 accepted aggregate/correction contract; File13 hard predecessors: B03A; review L1 |
| P3D-02A | feat/p3d-02a-marketplace-catalog | 03A/04A/05A, TV2 bounded queries/cursor; File13 hard predecessors: D03A, D04A, D05A, B04C; review L1 |
| P3D-02B | feat/p3d-02b-versioned-listing-management | 03A, TV2 versioned Listing UoW/migration; File13 hard predecessors: D03A, B04C; review L2 |
| P3D-03B | feat/p3d-03b-quote-eligibility-policy | 03A/04A, TV2 snapshot/version contract; 02B before live integration; File13 hard predecessors: D03A, D04A, B04C; review L2 |
| P3D-03C | feat/p3d-03c-funded-quote-integration | 03B/02B, TV3/5 accepted quote/intent contracts; no live funding activation; File13 hard predecessors: D03B, D02B, C02D, C03A; review L2 |
| P3D-02C | feat/p3d-02c-marketplace-ui | 02A/B, TV1 shell and TV5 quote interface; E2E readiness needs 03C; File13 hard predecessors: D02A, D02B, A06B, D03C; review L1 |
| P3D-04B | feat/p3d-04b-provider-resource-ui | 02B/04A, TV1 shell; File13 hard predecessors: D02B, D04A, A06B; review L1 |
| P3D-04C | feat/p3d-04c-provider-dashboard | 04A/B/05A, IF10 TV2/5 role read models; File13 hard predecessors: D04B, D05A, E03A, A04B; review L1 |
| P3D-05B | feat/p3d-05b-public-network-overview | TV1/2 accepted aggregate read model and privacy review; File13 hard predecessors: A06B, D04A, D05A, B04B; review L2 |
| P3D-06A | test/p3d-06a-browser-acceptance | 02C/04B/C/05B and accepted integrated role flows; File13 hard predecessors: D02C, D04C, D05B, A05D, E02D; review L1 |
| P3D-06B | test/p3d-06b-funded-listing-races | 01B/02B/03C/04A and accepted TV2/1/5 admission/registry/runtime; File13 hard predecessors: D01B, D02B, D03C, D04A, A05D, E02C; review L1* |
| P3D-06C | test/p3d-06c-marketplace-performance-handoff | 06A/B, TV1 approved benchmark profile; File13 hard predecessors: D06A, D06B; review L1 |

Dependency order, not suffix order. Clarification: price/eligibility pure contracts and SQL persistence can test independently using accepted typed ports; TV4 not blocked on TV3 deployment just to test policy, TV2 not blocked on TV4 UI. Do not require final integrated acceptance to build independent ports (avoid circular dependency). No live funded quote/admit/registry activation until related complete escrow exits, versioned DB writer/cutover and TV1 runtime gates. Role and unit/negative/race tests test-first per slice, 06A/B/C consolidated proof not first tests. Default one task/branch/PR (or approved coherent group under AC-ADD-01) from accepted main after explicit gate, independent review and all affected source/consumer ACK; File13 finalizes task plan. No branch created or code authorized here.

## 13. Acceptance, benchmark and cross-owner ACK
| Acceptance | Required proof (all NOT_RUN) |
|---|---|
| P3D-ACC-01 | P2 baseline real DB FIFO head/order, no head bypass, pause/cancel/allocate/key-rotation races, atomic capacity and release, bounded fair scan; R02/R11 |
| P3D-ACC-02 | owner-safe Listing create/edit/pause/resume, preserved body bounds/guards, v2 optimistic guard and v1 compatibility/fencing, actual/no-op version tests, bounded filter/keyset and 1x/5x query proof; R01/R12 |
| P3D-ACC-03 | exact base-unit parsing and cap/overflow, immutable EIP712 snapshot, strict invalidation incl pause/resume, allocation no version bump, admit/abort/refund/finality/unknown outcome and no pre-admission reservation, FIFO enqueue at commit; R03/B02/B03 |
| P3D-ACC-04 | canonical Provider at fund/bind/admit, wallet/rebind/version/role/generation race, distinct Ed25519 readiness and no new chain execution gate; B01/B05/R09 |
| P3D-ACC-05 | lifetime counters/N/A/effective correction after purge, owner-scoped assigned/payout and sanitized public aggregate, freshness/zero-vs-unknown, polling bounded/no RPC per refresh; R07/R09/U01 |
| P3D-ACC-06 | complete role browser E2E incl stale/version/error and responsive accessibility, barrier real PostgreSQL integration, workload/sizing handoff and exact CI evidence; R10/R12/R14/U01 |
Preserve PERF-736-V1 ADR-007 baseline (552 Client/147 Worker/37 Admin, 1x/5x, 3 runs/profile/scale, p95 read <=2s, valid submit <=3s, unexpected 5xx <1%, zero invariant violations). Reserved Worker legacy price-edit Listing subset disjoint from Client submit pool; new funded admission profile requires explicit reviewed fixture/price-edit mix and funding capacity, not silently modify baseline or add UI polling to its VU workload. Funded profile measures p95 <=3s valid canonical funded request to persisted QUEUED, not 202; measure actual end-to-end quote/fund/bind/finality/admission separately, no extra SLA implied. Browser polling calibration measured independently/under approved load plan. Exact SHA/tree/Alembic head, roles/ABI/fixture/config/filter/SQL plan, tests/barriers/commands/logs/observed results and independent reviewer evidence required.
TV1 ACK scheduler progress/work budget, canonical registry projection, IF10/12 freshness, network/load/shell; TV2 ACK Listing/version/exact price/lock/FIFO/queries/cursor/reputation/atomic cutover; TV3 ACK EIP712 terms/registry binding/role/security and public privacy; TV5 ACK quote/intent/admission ordering, assigned Jobs/financial read status, cancellation and refund. TV4 source IF02 pricing and eligibility/pure FIFO; consumer IF01/03/04/08/09/10/11/12; actual per-interface source and each consumer ACK with reviewed SHA/version and affected normative IDs pending. CONFIRMED_IMPACT Phase1 Listing/Job/API/FR-WR-02/04, FR-JL-01, Phase2 scheduler/DB/Manager, FR-DB and NFR performance/security/retention; normative sync after all design review, no changes now. Stakeholder acceptance and independent L2/L3 review not inferred.

## 14. Findings ledger
| Finding | v0.2 response | Still required |
|---|---|---|
| D-P1-01 | observed Phase2 PR/source ledger and baseline closure | actual accepted dependencies/real runtime tests |
| D-P1-02 | ACTIVE/PAUSED separate funded readiness/free capacity | DTO/guards/readiness proof |
| D-P1-03 | commercial and price version/no-op rules; v2 optimistic guard | exact migration/DDL/lock/ABA proof |
| D-P1-04 | positive exact integer FXTC price and cap checks | typed parser/bounds/ABI tests |
| D-P1-05 | Provider wallet/canonical version matrix and separate signer gate | registry/rebind/generation proofs |
| D-P1-06 | immutable enqueue_seq at DB admission, true FIFO and bounded scan | real TX/scan/race evidence |
| D-P1-07 | v2 contract, shared UoW, v1 reads and fenced incompatible writers | exact endpoint/precondition/cutover proof |
| D-P2-01 | backend filters/keyset/cursor scope and mutable membership limits | query/index/scale tests |
| D-P2-02 | Provider/assigned Jobs/payout/lifetime read models | role/privacy/retention/UI tests |
| D-P2-03 | sanitized public aggregate and polling calibration | exact allowlist, capacity and load proof |
| D-P2-04 | paths, 6 packages/16 tasks and acceptance matrix | File13 assignment, ACK and tests |
| D-P2-05 | integrated acceptance branches anchor and settlement independently; no mandatory dispute | independent confirmation-order, no-dispute/OPEN/resolved scenarios |

All 12 findings addressed at design level, not technically closed. TV1 accepted Phase3C v0.2 at 5f975860; 10 Phase3D directions selected at that HEAD. Phase3D v0.2 accepted by TV1 at 27d0d218; revised Phase3E v0.2 pending. No normative docs modified, no rebase, no stakeholder or independent approval/ACK inferred, no tests or implementation. PUB, CODE_AUTHORIZED, RUNTIME_INTEGRATION, DEPLOYMENT and MERGE HOLD. Next file: Phase3 UI Design (File12).

## Phase 3E alignment
TV1 accepted Phase 3D v0.2 and selected P3E-D01..12 option A on 2026-12-01 at PR #95 @ `27d0d218ac30fc056efaa179cd087b2d7fb17c53`. See [Phase 3E v0.2](PHASE3E_JOBS_WORKER.md). This approves Client workflow, execution reuse, durable decisions, storage/report/proof/dispute and API/task directions including calibration candidates, not final DTO/DDL/SQL/encoding/retention/access policy, implementation evidence, stakeholder or independent human approval, cross-owner ACK, code, runtime activation or merge.
TV4 price/Listing/Provider readiness feeds TV5 stable Intent/quote, optional immutable TEMP_JOB pin prepared before usable signature, three durable decisions incl authenticated abandon serialized with admission. Late signed fund monitored; no GPU reserve before commit, strict commercial/version invalidation, enqueue_seq only on admitted Job; QUEUED cancel remains 409 on repeat. Existing execution and FIFO unaffected by funding/anchor/report/settlement failures. TV4 consumes role-scoped assigned Job/payout and independent status projections, not Client private artifact/proof. Exact v2 DTO/role/ACK and polling sizing pending.

## UI Design alignment
TV1 accepted Phase 3E v0.2 and selected UI-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. See [UI Design v0.2](PHASE3_UI_DESIGN.md). This approves visual, UX, frontend architecture and ownership directions, not revised-text acceptance, actual asset/font/dependency licenses, visual reference capture, accessibility conformance, exact API/DTO, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
TV4 consumes TV1 dark-first shared primitives/role shell, owns backend-filtered GPU cards/detail, unallocated capacity not immediate run, exact FXTC, ACTIVE/PAUSED vs canonical financial readiness and separate signer warning, optimistic Listing forms and Provider console/assigned views/reputation. Public /network sanitized aggregate only, no geographic or actual GPU claims; history role components shared with TV5. 5s catalog/provider/15s network calibration, no RPC per refresh. P3D-02C/04B/04C/05B/06A existing tasks, route/DTO/visual/owner ACK and actual tests pending.

## Task Assignment alignment — canonical task ordering
TV1 accepted UI Design v0.2 and selected TA-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`. See [Task Assignment v0.3](PHASE3_TASK_ASSIGNMENT.md). This approves task/dependency/reviewer-routing/governance directions only, not revised-text acceptance, final specialist contracts, actual stakeholder/human approval, ACK, evidence, merge or code/runtime permission.
[File13 §5](PHASE3_TASK_ASSIGNMENT.md) is the selected 86-node/225-edge graph; task rows above record the same short-ID predecessors and provisional review class, while original contract and runtime conditions remain applicable. A/B/C/D/E map to P3A/P3B/P3C/P3D/P3E. No implicit reverse hard dependency from full integration; any discovered incompatible prerequisite requires recorded graph revision. D03A pure pricing before B04C; D02B versioned management and D03B eligibility consume accepted B04C, D03C pricing/eligibility port before E02A Intent orchestration. D04A uses A04A/C03A/B04A/C03B, no financial activation before reorg/freshness gates. TV4 UI consumes A06B and shared C03A adapter, E03A role-safe job views for D04C, no duplicate wallet/signer/SQL. D06A/B integrated after A05D, D06C handoff A07C; no duplicate release benchmark. Default one task/branch/PR (or approved coherent group under AC-ADD-01) from accepted main, one primary active implementation PR per owner; no code, branch or merge authorization. Specialist and actual evidence review pending.

## Acceptance Criteria alignment
TV1 accepted Task Assignment v0.3 and selected AC-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`, with additional direction permitting task grouping to optimize time. See [Acceptance Criteria v0.2](PHASE3_ACCEPTANCE_CRITERIA.md). This records TV1 direction and exact previous-text acceptance, not acceptance of revised text, actual test results, specialist/independent/stakeholder approval, ACK, code, runtime, merge or deployment permission.
24 system acceptance groups/30 specialist groups, 67 requirement IDs, 86 logical task IDs/300 task-to-group links, original 225-edge/17-layer graph unchanged. Default one task/branch/PR or separately approved coherent grouping under AC-ADD-01; preserve all member IDs, external dependency order, highest risk/review, tests, owner/ACK, gate/rollback boundaries. 80 delivery PR is a selected planning reference only; no concrete group authorized and actual delivery count not frozen. Structural checks only; all new tests NOT_RUN.
TV4 R01/R02/R07/R09/B01/B02/U01: Listing/version/pricing/FIFO/registry and deterministic both-order races, role browser and perf handoff, actual seeded workload; no fake readiness or reserved GPU preadmit. D04B+C grouping candidate only after external prerequisites; no ownership changes.
See File14 canonical per-task acceptance crosswalk; no mandatory case removed by delivery grouping. Specialist test IDs/fixtures/ACK and evidence pending.

## Release Readiness alignment
TV1 explicitly accepted Acceptance Criteria v0.2 and AC-ADD-01 controlled task grouping and selected RR-D01..12 option A, with no additional requirements, on 2026-12-02 (Asia/Bangkok) at PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`. This records approval of the pinned File14 text and grouping policy, and release-design directions only. Historical record at d55db49d: the revised File15 text and final package had not yet been accepted; see the current FPC ledger in File15.
[Release Readiness v0.2](PHASE3_RELEASE_READINESS.md) defines G-RC1..8/G5 exact accepted RC and G6 target-specific authorization. Phase3 feature-complete and release-ready; Phase4 deploy-only. Preserve 30 FR/37 NFR, 24 system acceptance groups/30 specialist groups, 86 logical task IDs/300 task-to-group links, 30 packages, 225-edge/17-layer DAG, 12 interfaces and 18 architecture decisions. AC-ADD-01 policy accepted; 80-PR scenario selected for planning only, no concrete group authorized. All new tests NOT_RUN. PUB/G3/G4/G5/G6, registry publication, deployment and MERGE HOLD.
TV4 Marketplace/Provider readiness/price/FIFO exact release acceptance, no fake data or stale registry. HTTPS shared runtime origin and role UI, v1 read compatibility/atomic incompatible writer fence; no old unfunded mode rollback. D06A/B/C role browser/races/perf handoff and actual seeded 736 profiles, approved final sizing and RC evidence. No new features in Phase4.
Prior review/next-file statements in historical ledgers describe their original revisions; latest ledger governs current gates. Specialist contracts, review/ACK and actual evidence pending.

## FPC-P1-04/05/10 — readiness and locking
D04A is isolated Provider read-model/readiness policy using A04A and accepted generation/freshness contracts; actual usable funded readiness remains disabled until A04B canonical reorg recovery, fencing and applicable evidence. Preserve canonical hard edges. If specialists prove A04B implementation required for isolated D04A, separately approve a graph revision (tested extra edge: 226 edges/18 layers). Listing creation/display independent of pricing/Registry readiness; usable quote requires commercial/verified/canonical eligibility; admission requires canonical BOUND and locked guards; allocation retains FIFO/capacity/Ed25519 signer gate. Current Database Design permits Listing SKIP LOCKED for distributing claims; selected strict FIFO policy excludes Listing/head SKIP LOCKED on those paths. Scoped normative delta, not already-amended source; TV2/TV4 exact SQL review before G3, preserve permitted Outbox claims.

## Current package review status
TV1 explicitly accepted Release Readiness v0.2 at PR #95 @ `90bfee86459ffe28bec76dad821c59800074e448` and selected FPC-D01..06 Option A on 2026-12-02 (Asia/Bangkok), without additional requirements. This authorizes proposal-only remediation and an 80-delivery-PR planning reference, not acceptance of the resulting exact diff, stakeholder acceptance, independent review, actual source/consumer ACK, code, runtime, registry/deployment activation or merge. All 15 original pinned document reviews are recorded; subsequent alignment diff remains subject to TV1 re-review. Current package: DESIGN_REVIEW_ONLY / CODE_HOLD / DO_NOT_MERGE.
Canonical current ledger: [File15](PHASE3_RELEASE_READINESS.md).
