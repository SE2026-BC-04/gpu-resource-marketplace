# Foxism UI/UX — Product identity, design system and role workspaces

**Version:** v0.2 / 2026-12-02  
**Package revision:** FPC-D01..06 A remediation (2026-12-02); resulting exact revision pending TV1 re-review. Historical approval labels apply only to pinned texts.
**Owner:** TV1 shared foundation; TV4 marketplace/provider/network; TV5 client/jobs/storage/dispute/history; TV3 wallet/security; TV2 read models and storage contracts.  
**Status:** DRAFT / TV1_UI_V0.2_APPROVED / CODE_HOLD / DO_NOT_MERGE  
**Evidence:** design only; visual capture, browser, accessibility, API integration, build, security and new performance evidence NOT_RUN.  
**Accepted design baseline (unchanged):** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).  
**Reviewed proposal:** PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. TV1 accepted Phase3E v0.2 and selected UI-D01..12 all A on 2026-12-02 (Asia/Bangkok); no additional requirements. TV1 accepted revised v0.2 at PR #95 @ 4620145cf0df4a4be26e554071499d303f416a38 on 2026-12-02; later alignment is not independent approval of changed text. No independent approval inferred.

## 1. Goal, decision ledger and design authority
Deliver a coherent Foxism public website and authenticated application for simulated GPU resource discovery, funded Jobs, verifiable signed evidence, private storage, testnet settlement, Provider operations and read-only Admin diagnostics. Phase3 is feature-complete and release-ready; Phase4 deployment only. Design does not change repository/service/package names, token contract metadata, accepted Phase1/2 business semantics, four-contract architecture or schema count. No real GPU execution, payment, staking, APY, mining, node sale, physical hardware/location claims, affiliation or fabricated revenue.
See [Master](PHASE3_MASTER_ARCHITECTURE.md), [Register](PHASE3_DECISION_REGISTER.md), [Requirements](PHASE3_REQUIREMENTS_MATRIX.md), [Interfaces](PHASE3_INTERFACE_CONTRACTS.md), [Phase3A](PHASE3A_SYSTEM_INTEGRATION.md), [Phase3B](PHASE3B_DATABASE_STORAGE.md), [Phase3C](PHASE3C_SECURITY_BLOCKCHAIN.md), [Phase3D](PHASE3D_MARKETPLACE_RESOURCE.md), [Phase3E](PHASE3E_JOBS_WORKER.md), [Tasks](PHASE3_TASK_ASSIGNMENT.md), [Acceptance](PHASE3_ACCEPTANCE_CRITERIA.md). Preserve exact approved specialist decisions and the existing normative baseline until CR-D04 synchronization. UI does not supply independent authority for business, chain, storage or authorization decisions.

| ID | Selected A | Remaining review |
|---|---|---|
| UI-D01 | Obsidian Orange dark-first for public and app; light mode not mandatory v1 | semantic palette/contrast tests |
| UI-D02 | geometric Fox Core, foxism. wordmark, Compute. Verify. Settle.; Space Grotesk/Inter/JetBrains Mono candidates | original vector, provenance/license, font pin, accessible variants |
| UI-D03 | English UI v1, Vietnamese/bilingual team docs, i18n-ready text | approved copy and terminology |
| UI-D04 | original compute-network hero; technology/how-it-works/dual storage/role sections; real sanitized aggregates; Inferix reference only, capture/ACK before code | actual reference captures or separately approved exception |
| UI-D05 | route-based SPA/role workspaces, shared guards, in-memory JWT and backend RBAC; /intents and Admin subroutes candidates | route freeze, safe redirects, dependency and hosting fallback |
| UI-D06 | backend-filtered cards, strict readiness, guided quote/attachment/funding wizard, no pre-admission reserve, canonical confirmation | DTO/error and browser/financial action proof |
| UI-D07 | shared TV3 adapter, JWT separate from SIWE, exact allowance, distinct FXTC/gas, network/wallet/rebind guard, no seed/private key | connector/ABI/security review |
| UI-D08 | independent authoritative stage panels, retained owner proof, separate report digest, explicit export, QUEUED cancel vs abandon, 2s/5s calibration | proof/export D15 and read contract/size/load |
| UI-D09 | read-only Admin, role-scoped /transactions, public sanitized /explorer directory; no public Job/escrow/anchor joins; Admin5s candidate | exact allowlist, API/diagnostic freshness/privacy and sizing |
| UI-D10 | responsive 1440/768/390 captures, 320 CSS px reflow, WCAG2.2 AA target, 44px primary controls | actual keyboard/contrast/assistive and browser proof |
| UI-D11 | React19/TS/Vite/Vitest/Playwright retained, CSS custom properties/shared primitives, React Router candidate after dependency review; shared typed APIs/session/web3 | dependency/license/version/security/bundle review |
| UI-D12 | TV1/4/5 frontend split, TV3 wallet/security and TV2 data, map to 86 existing candidate tasks, U01-A..J and visual/role E2E gates | File13 owner/dependency and File14 exact evidence |

## 2. Inferix reference, provenance and visual gate
Reference review on 2026-12-01: [Inferix public homepage](https://inferix.io/), [legacy dashboard](https://dash.inferix.io/), [documentation](https://docs.inferix.io/) and [historical renting guide](https://docs.inferix.io/inferix-testnet-2-on-solana-and-iotex-ended/renting-gpu-devices). Retrieved public content and historical descriptions show infrastructure hero/CTA, compute-network motif, technology/use-case sections, network dashboards and renting/provider flow; historical Web3 materials are not a verified current dashboard. Legacy dashboard did not return readable visual UI in review. No direct complete desktop/mobile visual capture or measured font/color/layout comparison. No pixel fidelity, reference license or asset reuse claim. Prior chat wireframes are original schematic concepts, not website screenshots; this document preserves textual layout and tokens, not executable UI or production assets.

| Reference pattern | Foxism application |
|---|---|
| Infrastructure hero and clear CTA | original Fox Core/compute illustration, Launch App and Explore Network |
| Network resource dashboard | DB-derived simulated aggregate, unknown/stale truthful, no geolocation map |
| GPU rental and provider workflow | catalog cards, versioned Listing, immutable quote and explicit funding |
| Wallet/chain history | test-only FXTC/native gas, role-authorized status, approved deployment directory |
| Technology/use-case sections | FIFO, signed evidence, independent escrow/anchor and dual storage |
No Inferix marks, proprietary assets, source code without license, implied partnership, actual GPU/SSH/mining/staking/earnings. Use original geometric art or licensed assets with attribution as required; reference provenance URLs separate from brand.

Before UI code: capture permitted reference desktop/mobile at URL/date/viewport, record relevant visual hierarchy and differences; owner ACK and applicable source/consumer/independent gates. If legacy dashboard remains inaccessible, document attempted URL/date/limitation and obtain explicit TV1 approval of an alternative permitted reference or scoped exception in U01; do not silently waive reference gate. Record source/license for each icon/font/illustration/logo, no copied trademark. Actual asset files, trademark clearance and browser screenshot evidence not supplied here.

## 3. Foxism identity and semantic tokens
Foxism display name; lowercase wordmark **foxism.**; tagline **Compute. Verify. Settle.**; descriptive label GPU resource marketplace; always qualify actual product as simulated GPU academic/test environment. Logo concept Fox Core: angular symmetric fox head, two pointed ears, orange outer silhouette, lighter cream cheek facets and dark eyes/nose. Variants horizontal wordmark, symbol-only favicon, dark/light-background export and monochrome accessible variant. Illustrative concept only; TV1 creates original SVG after gate, checks small-size legibility and asset provenance, no real logo/font asset committed here. Foxism Test Credit (FXTC) remains token candidate from P3C, 18 decimals candidate, no real monetary value. No package/domain/contract rename. English UI v1; Vietnamese or bilingual team docs. Centralize text/formatting for later i18n, English document language, accessible labels and plural/date/number formatting; no mandatory second-language UI.

| Token | Candidate value | Purpose |
|---|---|---|
| --color-canvas | #0B0D12 | app/public backdrop |
| --color-surface | #121720 | cards/sidebar |
| --color-elevated | #1A202B | secondary surfaces |
| --color-brand | #FF8643 | primary accent/CTA |
| --color-text | #F4F6FA | main text |
| --color-text-muted | #A9B2C3 | secondary labels |
| --color-border | #354153 | decorative dividers; stronger functional boundary where needed |
| --color-control-border | #697588 | candidate control boundary |
| --color-success | #4ADEA5 | confirmed positive state |
| --color-pending | #F4C66A | pending/warning |
| --color-error | #FF7C85 | errors |
| --color-info | #82B4FF | info/focus candidate |
Use dark text on orange primary buttons; do not default to white text on orange. Accent does not mean finalized. State labels and icons accompany color; disabled is semantic, not merely low-opacity. Focus/hover/pressed/disabled contrast variants measured before release. Dark-first both public/app; light mode optional later, not a v1 release requirement.
| Typography | Candidate | Size |
|---|---|---|
| Landing hero | Space Grotesk | 64px desktop / 38px mobile |
| Page title | Inter | 32px |
| Section title | Inter | 20–24px |
| Body | Inter | 14–16px |
| Labels | Inter | 12–14px |
| Exact amounts/hash | JetBrains Mono | 13–14px |
Prefer self-hosted licensed pinned font files and system fallbacks; font licenses/versions and actual rendering unverified, review redistribution and bundle. Do not rely on third-party font requests for usability. Responsive font scaling, readable line height and zoom/reflow.
| Layout token | Candidate |
|---|---|
| spacing scale | 4,8,12,16,24,32,48,64px |
| primary control | 44px minimum target design |
| card/dialog radius | 12px/16px |
| sidebar full/collapsed | 240px/72px |
| topbar | 64px |
| public content | max 1280px |
| app padding | 24–32px desktop,16px mobile |
| transition | 150–250ms; reduced motion disables nonessential animation |
Prefer border/surface over heavy shadow, predictable grid and whitespace. All sizes design candidates, no accessibility or runtime conformance claimed.

## 4. Shared components and responsive behavior
TV1 owns reusable tokens, layouts/primitives and semantics; TV4/5 own feature components and business presentation; TV3 shared wallet adapter, TV2 data/ACL. Do not duplicate button/status/input/layout infrastructure or independent wallet/HTTP/session clients.
| Group | Components |
|---|---|
| Navigation | PublicHeader, AppShell, Sidebar, Breadcrumb, MobileDrawer, role-safe navigation |
| Forms | TextField, NumberField, ExactAmountInput, Select, Checkbox, labeled errors |
| Data | DataTable, Pagination, FilterBar, StatCard, DetailList, CapacityBar, ReputationRate, QuotaMeter |
| Feedback | StatusLabel, Alert, EmptyState, Skeleton, ErrorState, stale/unknown indicators |
| Actions | Button, ConfirmDialog, Drawer, Toast, focus management |
| Web3 | ChainIndicator, WalletIndicator, TxHash, FinalityStatus |
| Evidence/domain | JobLifecycle, ReceiptPanel, AnchorPanel, DisputeTimeline, ArtifactList |
Shared design tokens in CSS custom properties, semantic HTML, native controls where possible, accessible icon names and focus. Status reads from typed projections, not color-derived guesses. TV1 defines contracts and component tests in P3A-06A; feature owners consume after accepted shell/primitives, use test-only fixtures clearly isolated from production. No Storybook or new framework required by this selection.

| Viewport | Candidate behavior |
|---|---|
| >=1280px | full sidebar, 3–4 cards when container fits |
| 1024–1279px | collapsed sidebar, 2–3 cards |
| 768–1023px | compact navigation, 2 cards |
| <768px | accessible drawer and optional role-aware bottom navigation, single-column cards |
| 320 CSS px | WCAG reflow proof, no loss of essential content or whole-page horizontal overflow |
Use container width and content fit rather than rigid card count. At small widths data tables become labeled summary cards where appropriate, or accessible local two-dimensional scrolling for genuinely tabular data; preserve all essential values/actions. Dialogs fit viewport, accessible focus and dismissal, no hidden destructive actions. Mobile wallet support only for reviewed connector/browser matrix, no universal compatibility promise.
WCAG 2.2 AA target ([W3C recommendation](https://www.w3.org/TR/WCAG22/)): normal text contrast >=4.5:1, large >=3:1, applicable non-text controls >=3:1; target-size criterion and 44px primary design target distinct; keyboard, focus visibility/not obscured, accessible names/labels, headings/landmarks, status announcements, errors associated with fields, reduced motion, 200% text resize and 320 CSS px reflow. Test screen-reader/keyboard manual and automated scans; automated pass alone not conformance. Actual contrast matrix/viewport captures/assistive tests NOT_RUN.

## 5. Information architecture, routes and authorization
```mermaid
flowchart TD
 P[Public Website] --> H[Home / Docs]
 P --> N[Network / Explorer]
 P --> L[Login]
 L --> R{Authenticated DB role}
 R -->|CLIENT| C[Client Dashboard]
 R -->|WORKER| W[Provider Console]
 R -->|ADMIN| A[Read-only Admin]
 C --> CJ[Marketplace / Intents / Jobs]
 C --> CS[Storage / Disputes / Wallet / History]
 W --> WR[Resources / Registry / Assigned Jobs]
 W --> WT[Wallet / History]
 A --> AM[Monitoring / Jobs / Disputes / Retention / Chain]
```
27 candidate routes (UI routes, not additional API or DB entities). Existing routes/components retained or safely redirected. Scope derived from backend-confirmed role/account, no role selector that grants authority.
| Route | Audience / guard | UI owner |
|---|---|---|
| / | public | TV1 |
| /login | public; redirect signed-in to permitted destination | TV1/3 |
| /docs | public | TV1 |
| /network | public sanitized aggregate | TV4/1 |
| /explorer | public sanitized deployment directory | TV1/3 |
| /marketplace | authenticated catalog; mutation CTA only CLIENT | TV4 |
| /marketplace/:id | authenticated safe detail, quote CTA CLIENT | TV4 |
| /dashboard | CLIENT | TV5 |
| /jobs | CLIENT own | TV5 |
| /jobs/new | CLIENT | TV5/4 |
| /jobs/:id | CLIENT own, WORKER assigned, ADMIN only authorized safe fields; action by owner/role | TV5 |
| /intents | CLIENT own | TV5 |
| /intents/:id | owning CLIENT | TV5 |
| /storage | CLIENT owner | TV5/2 |
| /disputes | CLIENT own | TV5 |
| /provider | WORKER | TV4 |
| /provider/resources | WORKER own | TV4 |
| /provider/workers | WORKER own seeded profile | TV4/3 |
| /provider/jobs | WORKER assigned | TV4/5 |
| /wallet | eligible authenticated CLIENT/WORKER; role-specific actions | TV5/3 |
| /transactions | authorized own/role-safe financial history, CLIENT/WORKER | TV5/4 |
| /admin | ADMIN read-only | TV1 |
| /admin/monitoring | ADMIN read-only | TV1 |
| /admin/jobs | ADMIN read-only allowed projections | TV1/5 |
| /admin/disputes | ADMIN read-only allowed projections | TV1 |
| /admin/retention | ADMIN read-only sanitized holds | TV1/2 |
| /admin/chain | ADMIN read-only sanitized health | TV1/3 |
/intents and admin subroutes may be tabs after coordinated route freeze, no extra endpoint implied. /jobs/new must not resolve as :id. Default landing after login CLIENT /dashboard, WORKER /provider, ADMIN /admin; safe intended internal return route only after role check (no open redirect or private data in URL). Auth required redirects to login; wrong role safe access denied/authorized redirect, no unauthorized fetch. Unknown/foreign/expired detail uniform safe not-found; do not infer ownership from client data. Direct deep links/back/forward and server SPA fallback tested; fallback must not swallow API/health/static errors or expose private data. TV1 coordinate deployment routing in existing config and later approved gate. UI role guards are convenience; backend RBAC/SQL/ACL authoritative for every read and mutation.

### Session and wallet boundaries
Observed source main@8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5 (read-only, distinct from accepted design base): frontend/src/ui/App.tsx renders auth/listing/job surfaces, api/session.ts holds JWT in closure, api/authorizedFetch.ts shared transport; package.json React19/TypeScript/Vite, Vitest/Testing Library/Playwright, no router dependency observed. Preserve volatile JWT session (900s HS256 existing); no JWT in localStorage/sessionStorage/IndexedDB/cookies/URL or persisted credential/remember-me. Reload signed-out; reauthenticate to recover durable own Intent/Job. Retain backend /me verification and stale-401/session-generation guard. Abort old requests/polling on logout, account change/expiry/unmount; clear per-account state/cache, reject late response or wallet callback from older session. Sign-out does not cancel backend work or revoke already-issued JWT outside existing contract. Login name/password only, no public Worker signup/role switch/wallet login bypass. Wallet mismatch/wrong chain blocks affected financial actions, not safe DB reads. Never request or display seed/private key, internal service token or signer secret.

## 6. Wireframe specification — design-only, English product copy
These compact text wireframes preserve the reviewed gallery's information hierarchy for Markdown portability. They are not screenshots, rendered visual QA or final pixel-level assets. Illustrative values only; production screens use backend data, configured network/manifest and actual freshness.
```text
LANDING / PUBLIC
+ Fox Core foxism. | Technology | Network | Docs | Launch App +
| SIMULATED GPU NETWORK          | original compute illustration |
| Compute. Verify. Settle.       | abstract resource nodes       |
| simulated marketplace/testnet | no geographic/live GPU claim  |
| Launch App / Explore network   |                               |
| Provider profiles | Listed capacity | Active jobs | Chain state |
| Technology: orchestration / evidence / escrow                  |
| How it works: select -> fund -> execute -> verify -> settle     |
| Dual storage | For clients | For providers | project caveats    |
+ Foxism | Docs | Network | Academic simulation / test credits   +

LOGIN
+ Foxism + secure workspace + test-only label +
| Login name      [                    ]       |
| Password        [             ] show/hide   |
| Sign in    | error / expired-session message |
| Wallet binding available after authentication |
+ No signup/role chooser/credential persistence +

APP SHELL (authenticated)
+ Foxism sidebar (role links) | Breadcrumb | Chain | Account/logout +
|                            | Page title / description / CTA      |
|                            | State / freshness / source           |
|                            | Cards / tables / details / errors    |
| Academic simulation        | Responsive content / pagination      |
+----------------------------+-------------------------------------+
MARKETPLACE                    CLIENT DASHBOARD
 search / filters / page        pending intents | queued | running
 [GPU model / VRAM / mock]      FXTC and test gas / freshness
 [unallocated / total]          recent jobs [status / action]
 [FXTC/GPU-second / rep.]       quota used / reserved / available
 [Registry + signer states]     open disputes / transaction status
 [View / eligible quote]        New job / Resume intent

FUNDING WIZARD                 JOB DETAIL
 Listing / count / duration    Job status / immutable terms
 optional prepared attachment   execution / GPU release
 immutable quote summary        receipt original / effective outcome
 exact approval / wallet fund   anchor state / dispute window or OPEN
 canonical fund and bind        settlement independent / artifacts
 DB admit or pending/abort       cancel only QUEUED / retained proof
 deadline + abandon              report download / allowed export

PROVIDER                       ADMIN (READ ONLY)
 owned capacity / reputation    queue / sanitized health / holds
 own resources / price/version  API / DB / Manager / Gateway
 registry + separate signer     Admission / Adjudicator / Maintenance
 assigned jobs / payout         storage / canonical lag / backlogs
 create/edit/pause/resume        sanitized verifier diagnostics

WALLET                         STORAGE
 JWT session -> EOA proof       TEMP_JOB | DURABLE_USER
 FXTC balance vs native gas     used + reserved / quota
 bounded claim / eligibility     object rows / immutable version
 configured chain / address     verify / pin / hold / expiry
 exact consent / rebind          upload / download / permitted copy
 wrong-chain / rejection         guarded delete pending/confirmed

DISPUTE                        PRIVATE TRANSACTIONS
 eligible retained own Jobs     faucet / fund / bind / anchor / settle
 reason + trusted cutoff         exact amount / source / freshness
 OPEN / RESOLVED                 submitted vs canonical finalized
 original vs effective outcome  approved explorer link
 OPEN evidence hold / settlement own role-authorized mapping only

PUBLIC NETWORK                 PUBLIC EXPLORER
 aggregate profiles/capacity     approved network + four contracts
 registry-ready / queued/running deployment version + freshness
 simulated / stale / unknown     allowlisted external links
 no actual node locations        no internal Job/escrow/anchor join

MOBILE
+ Menu | foxism. | chain indicator +
| Page heading / state / search     |
| Collapsible filters / one card   |
| Key fields / action / details    |
| Role-safe drawer / optional tabs |
+ No clipped essential content     +
```

## 7. Screen behavior and authoritative data
### 7.1 Public website, docs, network
Public header uses Foxism original branding, technology/network/docs navigation, Launch App to login or current authorized workspace. Hero and original abstract compute-network art, no geographic claims. Technology sections explain DB orchestration, signed evidence/commitments, testnet escrow; how-it-works and dual storage, Client/Provider role guidance, transparency on simulated execution and valueless FXTC; no unverifiable partners, testimonials, hardware, benchmarks, income or investment claims. Public docs guide login, wallet/test gas/credit, funded flow, storage and limitations; no credentials or internal operational secrets. Public aggregate widgets use IF10/TV4/2 sanitized authorized counts and observedAt/freshness; show dash/unknown rather than fixture or fake zero. /network counts seeded Provider profiles, canonical-ready profiles if verified, listed and allocated simulated capacity with same scope, unallocated ACTIVE capacity and current DB jobs if approved. No personal data, raw internal IDs/wallets, granular filters or real node map. Exact public metric allowlist and low-count privacy risk review pending.

### 7.2 Marketplace and Provider
Authenticated catalog backend filters (model, VRAM, free capacity, exact price range, financial readiness, reputation), keyset created_at DESC,id DESC default20/max100, no price/reputation sort first slice. GPU card/detail model/VRAM, simulated badge, ACTIVE/PAUSED, total/allocated/unallocated capacity, configured exact FXTC/GPU-second, reputation N/A or validated ratio, canonical registry readiness and separate Ed25519 signer warning. No “available now” promise from free capacity; strict FIFO. Unpriced/unready ACTIVE visible with reason; only CLIENT can request quote, server rechecks all guards. PAUSED detail not new admission. TV4 uses own Listing form with optimistic v2 expected commercial version, state conflict refresh (not silent overwrite), existing owner/hardware/capacity guards, no DELETE/allocated count write. Provider Console own seeded profile/EOA Registry status, separate signer readiness (no key rotation UI requirement), own assigned jobs, lifetime DB reputation, original payout pending vs finalized/refund. Counts scoped; no earnings promise. Registry onboarding via shared durable request; no public Worker signup or registrar key. TV5 common job details only authorized projection, no Client private artifact/proof access for Worker.

### 7.3 Client dashboard, intent and funding
Own retained Job counts, pending Intents, wallet/credit/test gas, storage used/reserved/quota, eligible/open disputes and authorized history; distinguish lifetime reputation elsewhere from retained activity. Guided wizard:
```mermaid
flowchart LR
 A[Select Listing] --> B[Count and duration]
 B --> C[Optional immutable input]
 C --> D[Review immutable quote]
 D --> E[Separate wallet consent and funding]
 E --> F[Canonical fund/bind pending]
 F --> G{DB admission}
 G -->|Committed| H[QUEUED Job]
 G -->|Abort or unknown| I[Recovery projection]
```
At most one optional attachment per Intent, prepared/pinned before usable quote; exact price/count/duration and immutable versions, no GPU reserve/instant execution. Display exact decimal FXTC and base-unit safe formatting, configured token/chain/escrow manifest, original payer/payee authorized view, independent chain expiry vs fixed DB admission deadline from backend (30/60min calibration only). SIWE proof, ERC20 allowance and escrow fund separate user consents, no unlimited allowance default. Recheck active wallet/chain/quote context before each action; explicit wallet rejection/insufficient test gas/credit/stale version/expired quote, no automatic repeat transaction. Client transaction hash hint not canonical proof. 202 only accepted work; BOUND not Job. Resume durable intent after login, unknown outcome lookup/reconcile using stable request identity, never blindly create new funded request. No hidden retry with new idempotency key. Owner abandon PENDING intent with confirmation, distinct from QUEUED cancel, no instant refund guarantee; late fund/expired-unbound payer reclaim and proven BOUND no-Job refund status independent. Browser closes/logout does not abandon; Admission Worker continues. Do not expose arbitrary contract methods/targets in UI.

### 7.4 Job detail, evidence, dispute and storage
Separate intent/funding/admission, five-state Job execution, receipt acceptance/verification, anchor, dispute, settlement, artifact availability, each authoritative source and freshness. No artificial percent complete from requested duration; elapsed time display only, QUEUED not allocated. Show original immutable signed claim vs corrected effective outcome; invalid raw receipt not terminal. Terminal and release independent of anchor/settlement/storage; anchor finalized not prerequisite for filing/settlement; can have COMPLETED + anchor pending + settlement held + report available or unavailable. Eligible funded accepted receipt only mandatory anchor, legacy not applicable; no fake receipt/report. Owner-authorized retained proof package under D15 exact allowlist/access/TTL (pending), never public raw evidence/salt/oracle or reconstruct purged proof. Commitment publication not proof of real GPU or absolute outcome truth. Approved external explorer URL only. No manual finalization, no cancel RUNNING. Cancel response 200 means committed CANCELLED, repeated 409; read after unknown, refund separate.
Storage tabs TEMP_JOB and DURABLE_USER, backend quota/used/reserved/actual sizes, staging/verify/immutable available, pin/hold/expiry, delete pending until confirmed. No hardcoded release quota/TTL; expose configured limits and error states, one optional immutable attachment, durable-to-temp snapshot, no executable input. Report simulation-only synthetic JSON from permitted accepted evidence, distinct digest (not V1 preimage), immutable original claim, separate effective outcome. Explicit allowed owner export/copy to durable, no automatic raw receipt/oracle/dispute evidence export, D15 report/proof/privacy gate before enable. Short presigned URL only reviewed policy, no instant revocation or byte recall promise, current ACL check. Never arbitrary object key/path/foreign download; quota/storage failure does not change terminal Job or hold GPU.
Dispute own eligible accepted evidence, one filing within trusted half-open 7d window (display clock advisory), reason <=1000 Unicode char candidate from backend contract, no custom verdict/outcome/timestamp, no repeat/reopen. Scoped automatic adjudication OPEN/RESOLVED and decision UPHELD/REJECTED, effective classification determines payout/refund, not verdict alone. OPEN holds required evidence and settlement; terminal+23d normal retention, no hard maximum for OPEN hold. Early-resolution normative delta pending explicit sync. No manual verdict even for ADMIN. Safe loading/expired/unknown display; no protected oracle data.

### 7.5 Wallet, transactions and explorer
Shared TV3 connector/ABI adapter, only configured Anvil local/Sepolia approved test environment; exact chain/contract/deployment validation and canonical source. JWT login first, verified EOA SIWE/ERC191 binding/rebind fresh challenge, no signing arbitrary message/recipient/contract or credential storage. Distinct FXTC balance and native test gas with units, source freshness, no fiat conversion. CLIENT verified eligibility for bounded faucet, pending claim counted and limits from backend; test gas preparation separate. Worker wallet readiness for registry/payee, not automatic CLIENT faucet eligibility. Explicit exact allowance/fund and approved reclaim action if eligible; no automatic network switch or signature, explain request and require wallet approval, handle denied/wrong-network/changed account safely. Candidate connector/mobile capabilities reviewed, no private key input or privileged signer methods.
Private /transactions owner/role-scoped authorized funding/bind/claim/anchor/settlement/refund status and own mapping only under IF10/D15, pending vs submitted/mined/finalized/reverted/stale/quarantined. No fabricated success or wallet balance; no lifetime history after authorized mapping expiry. Public /explorer is sanitized deployment directory of four approved contracts (ComputeToken/GPURegistry/JobEscrow/ResultAnchor) and chain/freshness, allowlisted external explorer links; not a public index of account-specific action mappings. No public Job/escrow/anchor join, no raw receipt/salt/private wallet mapping/PII or arbitrary URL/query proxy. Show known public deployment values only; unknown rather than fake addresses. Public chain data is permanent and linkable outside Foxism; do not promise anonymity. Exact field/access/URL allowlist and privacy/retention pending TV3/2/1 approval.

### 7.6 Read-only Admin and operations
TV1 read-only ADMIN diagnostics from approved IF10 projections: committed queue/capacity counts; API/DB, Manager scheduler/outbox/receipt loop, Chain Gateway canonical freshness/lag/obligation backlog, Admission Worker, scoped Adjudicator, Maintenance, storage and retention holds, sanitized verifier failures. Distinguish heartbeat/readiness/stale/unknown/degraded, per-source timestamps and safe redacted error codes. No “all ready” if missing subsystem observation; no frontend RPC fanout or secret/debug dumps. Admin cannot change Job state, arbitrate, refund/pay, sign, pause contract, change role/key/registry, view protected reference, private files, raw inbox or broad proof package. Source scope/field allowlist and endpoint review required. Refresh button and 5s visible monitoring calibration candidate, no implied new control API.

## 8. Client state, polling and truthful display
| Screen | Calibration candidate |
|---|---|
| Active Intent/funding detail | 2s |
| QUEUED/RUNNING Job detail | 2s |
| Marketplace/detail | 5s |
| Client dashboard/job list | 5s |
| Provider dashboard | 5s |
| Storage/history | manual + 5s when needed |
| Public network | 15s |
| Admin monitoring | 5s (new selected candidate) |
Reuse stop-aware bounded polling hook, nonoverlapping requests, cancel on navigation/unmount/logout/account switch, generation fence, bounded backoff on errors, pause/reduce hidden tab and terminal/unchanged states. No WebSocket/SSE requirement, no per-refresh RPC; TV1 gateway owns canonical projection. Server read scope/no-store for authenticated data; public bounded cache only after privacy/freshness policy, no cross-account caching or storing JWT/private evidence in browser persistence. Safe retry for reads; writes/financial actions only per stable operation identity and approved idempotency/reconciliation. Use exact base-unit integer strings and BigInt (not Number for monetary math), locale formatting without rounding away transaction amount. All candidate polling measured separately and not silently added to ADR-007 736-VU baseline.
| State | Required UX |
|---|---|
| Loading / empty | skeleton or genuine empty, no fabricated numbers |
| Pending / submitted | distinguish observation/accepted work from committed or finalized |
| Stale / unknown | explicit timestamp/unknown, block affected unsafe actions, not fake zero |
| Quarantined / reorg | financial hold/reconcile, retain known Job execution facts |
| Expired / legacy N/A | explain eligible/expired only within authorized mapping, not fake result |
| Offline / timeout | no blind writes, recover existing Intent/action |
| Conflict | refresh/review changed version/state, no silent reprice |
| Unauthorized / forbidden | clear old private session or deny safely according to response |
Use text and icon in addition to color, role-safe errors/request IDs and no raw stack traces. Backend trusted time, not browser countdown, decides financial/dispute/retention eligibility.

## 9. Frontend foundation and proposed structure
Retain React19, TypeScript, Vite, Vitest, Testing Library and Playwright. Route-based SPA; React Router candidate only after compatibility/license/security/version/bundle/deep-link review; no dependency install or package upgrade here. CSS custom properties/shared CSS primitives, not mandatory Tailwind/Redux/Next.js/component framework. Reuse existing session store, authorizedFetch, API clients and feature pages with controlled migration. TV3 shared web3 adapter exact versions and manifests pending. Centralized formatting and polling/validation utilities; separate feature local UI state from authoritative server data; no feature-to-feature circular imports or second session/wallet/store authority.
```text
frontend/
  public/brand/ foxism.svg favicon.svg                  # future original assets
  src/
    main.tsx config.ts styles.css
    app/ router.tsx routeGuards.tsx providers.tsx        # TV1 candidate
    api/ auth.ts session.ts authorizedFetch.ts          # existing
         listings.ts jobs.ts                            # existing, extend safely
         intents.ts provider.ts storage.ts disputes.ts transactions.ts network.ts admin.ts
    ui/
      App.tsx auth/                                     # existing
      design-system/ tokens.css primitives/ feedback/ data/ layouts/
      shell/ landing/ admin/ explorer/                  # TV1 (Explorer TV3 support)
      listings/ marketplace/ provider/ network/        # TV4; listings existing
      dashboard/ jobs/ intents/ storage/ disputes/     # TV5; jobs existing
      wallet/ transactions/                             # TV5, TV3/4 support
    web3/ wallet.ts network.ts typedData.ts abi/         # TV3 candidate
    shared/ format/ polling/ validation/
  e2e/
```
Candidate paths only; do not create duplicate components if accepted existing paths suffice. Test fixtures isolated from production. Route shell -> feature screens -> shared design primitives and typed API ports -> authorizedFetch/SessionStore -> backend authorization; web3 via one shared reviewed adapter. TV1 controls layout/router changes, agreed imports and conflict-minimizing integration. No production files, assets, package/lockfile or runtime modifications here.

## 10. Ownership and task alignment
| Owner | Deliverable |
|---|---|
| TV1 | original brand, design tokens/primitives, public shell/landing/docs, route/session integration, read-only Admin, public Explorer shell, U01 integration |
| TV4 | catalog/detail/filter, Listing form/version, Provider console/assigned views, public Network |
| TV5 | Client dashboard, Intent/funding wizard, Job/evidence/anchor, storage/report, dispute, wallet UI and private history |
| TV3 | shared wallet/ABI/network adapter, auth/SIWE/security, proof/explorer/role privacy review |
| TV2 | role-scoped SQL/read models, query/pagination, storage/manifest/quota/retention, safe projection contracts |
| Existing task | UI deliverable and handoff |
|---|---|
| P3A-06A | original brand asset review, CSS tokens/primitives/component tests |
| P3A-06B | routing/role shell, login integration, landing/docs/public navigation and Explorer shell/directory with TV3 approved manifests/read contract |
| P3A-06C | read-only Admin and diagnostics with IF10/TV2/3 |
| P3D-02C | Marketplace/detail/search/filter |
| P3D-04B | Provider resource forms/version guards |
| P3D-04C | Provider dashboard/readiness/assigned jobs/reputation/history reuse |
| P3D-05B | Public network aggregate with privacy review |
| P3E-02D | Client funding wizard and wallet UI using TV3 adapter |
| P3E-03C | Job lifecycle/evidence/anchor panels and safe proof view |
| P3E-04D | Storage/attachment/report/export screens |
| P3E-05C | Dispute view/form and effective settlement status |
| P3E-06A | Client dashboard, private transactions/history, shared role components |
| P3D-06A / P3E-06B | browser acceptance and integrated Client/Provider E2E, TV1 U01 handoff |
TV3 wallet work uses existing Phase3C wallet/identity tasks (exact consumer mapping File13); no new task or parallel adapter. TV2 accepted IF10/read/store/security contracts support screen data. TV1 06A before 06B and shared feature layouts; 06C uses accepted read API. Isolated UI tests with approved typed fixtures only after explicit slice code gate; actual role E2E after appropriate accepted runtime, no circular requirement for isolated UI. P3A-07B/C integrate build/browser/load/evidence under existing gate. Default one task/branch/PR (or approved coherent group under AC-ADD-01) from accepted main after code authorization, not one branch per member; source/consumer ACK, applicable independent review. Total remains 30 packages/86 candidate task PRs (19+17+16+16+18); File13 reconciles detailed ownership/edges, no branch/code permission. All applicable TV1/4/5 UI ACKs, TV3 wallet/privacy/auth ACK, TV2 read/ACL/storage ACK pending.

## 11. U01 acceptance and evidence
| Subcase | Required proof (all NOT_RUN) |
|---|---|
| U01-A | Foxism logo/brand/palette/type/asset provenance and owner-approved reference comparison; explicit alternative/exception if unavailable |
| U01-B | public and authenticated route inventory, deep-link/redirect/role/backend RBAC, in-memory session/reload/logout/account-switch |
| U01-C | Marketplace -> immutable attachment/quote -> exact wallet consent -> canonical fund/bind -> actual DB admit/abandon recovery; no fake 202 success |
| U01-D | Provider Listing owner/state/version/price/capacity/registry and lifetime reputation, separate signer readiness |
| U01-E | Admin read-only authorized telemetry, per-component readiness/stale/unknown, no private or control actions |
| U01-F | wallet/faucet/credit/native gas separation, SIWE/rebind, wrong-chain/rejected consent, canonical transaction and exact amount |
| U01-G | private TEMP/DURABLE, quota/reservation/immutable upload/copy/delete/hold and isolation, report integrity separate |
| U01-H | unique eligible dispute/cutoff, accepted evidence/proof ACL, independent Anchor/Settlement/artifact states and effective outcome |
| U01-I | browser screenshots 1440/768/390, 320 CSS px reflow, WCAG2.2 AA target, 44px primary control, keyboard/contrast/assistive tests |
| U01-J | loading/empty/error/stale/offline/unknown/quarantine/expired, no fake metrics/progress, no request/session/role leak or unintended write |
Retain original U01 reference/real backend/full role E2E gate; subcases not new requirement IDs. Evidence package: dated permitted reference captures or separately approved scoped substitute/exception, original/licensed asset inventory, pinned font/dependency records, owner ACK, exact source SHA/tree/config/network, actual Foxism screenshots per route/role/viewports, reproducible Vitest/Testing Library and Playwright commands/logs with real accepted backend/runtime and no manual DB edits/fake funding, contrast matrix/automated accessibility scan plus manual keyboard/focus/screen-reader/reflow, negative role/ownership/session/wallet/retention tests, production typecheck/build/no broken links/no unexplained console/runtime errors. Test actual configured values and stale/error paths; no screenshot-only pass. Privacy-safe screenshots/fixtures (no secrets/real user data). Exact browser/wallet matrix, test IDs, source/consumer ACK and independent review File13/14 pending. No external reference screenshot, actual SVG/font, browser rendering, accessibility, dependency audit or runtime test claimed here. Keep PERF-736-V1 and funded profile unchanged; separately measured polling/UI load. No normative doc modification; CONFIRMED_IMPACT FR-DB-01/02, auth, listing/job/API, D15 and proposed P3-F04/F08/NFR role/UX/security; sync through approved CR only.

## 12. Findings ledger
| Finding | v0.2 response | Still required |
|---|---|---|
| UI-P1-01 | distinguish current textual and historical Inferix references, original identity and explicit reference gate | actual permitted captures/ACK or separately approved exception |
| UI-P1-02 | 27 candidate route/role inventory and volatile session/backend enforcement | exact route freeze and browser/RBAC/session proof |
| UI-P1-03 | separate private history and sanitized public directory, no joins or public proof | exact field/access/URL/retention policy and tests |
| UI-P1-04 | guided immutable intent/quote/funding/abandon/canonical and unknown recovery | accepted DTO/action and browser/DB/chain proof |
| UI-P1-05 | scoped read-only Admin and shared wallet adapter/secret policy | telemetry/connector/license/security proof |
| UI-P1-06 | independent lifecycle panels, original/effective and artifact/settlement states | integrated authoritative projection proof |
| UI-P2-01 | Fox Core concept and Obsidian Orange/type/spacing candidates | original assets, font license, actual contrast and owner review |
| UI-P2-02 | reusable components/tokens and owner boundaries | component implementation/testing after gate |
| UI-P2-03 | Markdown schematic landing/login/11 view layouts and mobile | rendered captures and real backend E2E |
| UI-P2-04 | responsive breakpoints/320 reflow/WCAG2.2 AA target | actual viewport/keyboard/assistive/accessibility results |
| UI-P2-05 | existing stack, candidate routing, polling and dependency boundaries | dependency freeze/measurements/tests |
| UI-P2-06 | existing 86 task mapping and U01-A..J | File13/14 detailed task/test evidence and ACK |

All 12 findings addressed in design or assigned explicit open evidence action; none technically closed. TV1 accepted Phase3E v0.2 at a9bb4a47; 12 UI directions selected at that HEAD. UI Design v0.2 accepted by TV1 at 4620145c; Task Assignment v0.3 accepted at 37a3af56; Acceptance Criteria v0.2 and AC-ADD-01 accepted at d55db49d; RR-D01..12 selected; revised Release Readiness v0.2 pending. No normative changes, implementation, production asset creation, package install, tests, rebase, runtime or merge authorization. PUB, CODE_AUTHORIZED, RUNTIME_INTEGRATION, DEPLOYMENT and MERGE HOLD. Next step: TV1 exact-revision re-review of this remediation, then separate publication checklist. No code or merge authorization.

## Task Assignment alignment
TV1 accepted UI Design v0.2 and selected TA-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`. See [Task Assignment v0.3](PHASE3_TASK_ASSIGNMENT.md). This approves task/dependency/reviewer-routing/governance directions only, not revised-text acceptance, final specialist contracts, actual stakeholder/human approval, ACK, evidence, merge or code/runtime permission.
TV1 A06A/B/C shared UI shell, Explorer and Admin; TV3 C03A single shared wallet adapter consumed by TV4/5; TV4 and TV5 feature scopes unchanged. File13 canonical task graph controls hard predecessors, UI routes/DTO/reference and asset gates remain. U01-A..J and actual role E2E after separately authorized composition, no test-only fixture as release proof. No new tasks; exact review/ACK/effort and reference/contrast/dependency evidence pending.

## Acceptance Criteria alignment
TV1 accepted Task Assignment v0.3 and selected AC-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`, with additional direction permitting task grouping to optimize time. See [Acceptance Criteria v0.2](PHASE3_ACCEPTANCE_CRITERIA.md). This records TV1 direction and exact previous-text acceptance, not acceptance of revised text, actual test results, specialist/independent/stakeholder approval, ACK, code, runtime, merge or deployment permission.
24 system acceptance groups/30 specialist groups, 67 requirement IDs, 86 logical task IDs/300 task-to-group links, original 225-edge/17-layer graph unchanged. Default one task/branch/PR or separately approved coherent grouping under AC-ADD-01; preserve all member IDs, external dependency order, highest risk/review, tests, owner/ACK, gate/rollback boundaries. 80 delivery PR is a selected planning reference only; no concrete group authorized and actual delivery count not frozen. Structural checks only; all new tests NOT_RUN.
U01-A..J actual role E2E and backend RBAC, viewport 1440/768/390 and 320 reflow, WCAG2.2 AA target and manual/automated proof, reference capture or separately approved exception, exact assets/licenses/dependencies. 27 candidate routes after freeze, no screenshot-only PASS or fake state. Grouping cannot omit UI role/accessibility or dependency acceptance; all NOT_RUN.

## Release Readiness alignment
TV1 explicitly accepted Acceptance Criteria v0.2 and AC-ADD-01 controlled task grouping and selected RR-D01..12 option A, with no additional requirements, on 2026-12-02 (Asia/Bangkok) at PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`. This records approval of the pinned File14 text and grouping policy, and release-design directions only. Historical record at d55db49d: the revised File15 text and final package had not yet been accepted; see the current FPC ledger in File15.
[Release Readiness v0.2](PHASE3_RELEASE_READINESS.md) defines G-RC1..8/G5 exact accepted RC and G6 target-specific authorization. Phase3 feature-complete and release-ready; Phase4 deploy-only. Preserve 30 FR/37 NFR, 24 system acceptance groups/30 specialist groups, 86 logical task IDs/300 task-to-group links, 30 packages, 225-edge/17-layer DAG, 12 interfaces and 18 architecture decisions. AC-ADD-01 policy accepted; 80-PR scenario selected for planning only, no concrete group authorized. All new tests NOT_RUN. PUB/G3/G4/G5/G6, registry publication, deployment and MERGE HOLD.
U01-A..J actual role journeys, WCAG2.2 AA target, viewport/320 reflow, reference and asset/font/license provenance remain mandatory. Exact Frontend digest promoted without rebuild; public nonsecret runtime API origin (no /api path), full ingress path forwarded and backend RBAC, no frontend secrets. Private object-store browser transfer path reviewed with TV2/5. Admin diagnostics truthful/read-only. Phase4 only deploy exact accepted UI artifact, no redesign.

## Final consistency handoff
D04B/D04C is a planning candidate only. Preserve readiness/ownership/route and dashboard oracles, approved contracts and role E2E. No fabricated readiness/live funded action before recovery and activation gates. Reference capture, asset rights, exact routes/DTOs and acceptance pending. Separate group approval required.

## Current package review status
TV1 explicitly accepted Release Readiness v0.2 at PR #95 @ `90bfee86459ffe28bec76dad821c59800074e448` and selected FPC-D01..06 Option A on 2026-12-02 (Asia/Bangkok), without additional requirements. This authorizes proposal-only remediation and an 80-delivery-PR planning reference, not acceptance of the resulting exact diff, stakeholder acceptance, independent review, actual source/consumer ACK, code, runtime, registry/deployment activation or merge. All 15 original pinned document reviews are recorded; subsequent alignment diff remains subject to TV1 re-review. Current package: DESIGN_REVIEW_ONLY / CODE_HOLD / DO_NOT_MERGE.
Canonical current ledger: [File15](PHASE3_RELEASE_READINESS.md).
