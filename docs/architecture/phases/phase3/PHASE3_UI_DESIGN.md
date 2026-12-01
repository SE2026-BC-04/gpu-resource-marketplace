# Foxism UI/UX — Inferix reference specification

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV1 shared shell; TV4 marketplace/provider; TV5 client; TV3 wallet  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

## Reference and fidelity
Reference [inferix.io](https://inferix.io/) accessed 2026-12-01: current homepage has a concise infrastructure hero, primary/secondary CTA, compute-fabric motif, numbered technology sections, technology-to-service section, use-case list, technology heritage and footer legacy links. It is not necessarily the old Web3 landing. Legacy network dashboard linked at https://dash.inferix.io/ and visual computing MVP linked on current homepage. Dashboard visual capture and pixel comparison NOT_RUN; no exact colors/fonts/assets measured. Before UI coding capture permitted desktop/mobile references, record date/URL and design tokens, get owner ACK on screen-by-screen target. Closely reproduce layout, visual hierarchy, spacing, responsive behavior and motion where permitted; use Foxism as product display name with original logo, brand, content and licensed/original graphics. Inferix is a design reference, never the product identity. No impersonation, copied proprietary asset or misleading claim of affiliation. No copying source code absent license. 
Proposed direction pending visual audit: technology-oriented high-contrast theme, generous hero whitespace, structured grid, restrained accent, subtle compute-network illustration, consistent rounded controls, dashboard left navigation and data panels. Colors/type to be sampled from approved reference or chosen with contrast review; no claim green/dark mockup is exact Inferix style.

## Information architecture
| Route candidate | Audience | Key acceptance |
|---|---|---|
| / | public | hero, compute concept, technology, use cases, heritage, footer; visible simulation label; Launch App |
| /login | public | baseline login; no wallet bypass |
| /network | public aggregate | actual sanitized counts, simulated network label |
| /marketplace, /marketplace/:id | client | filter GPU/model/VRAM/availability, details, quote CTA |
| /dashboard, /jobs, /jobs/:id, /jobs/new | client | pending intent, quote/wallet, queued/running/terminal, cancel, receipt, result |
| /provider, /provider/resources, /provider/workers | worker | own listings, edit/pause, assigned jobs, simulated worker status, reputation |
| /wallet, /transactions | authenticated eligible | connect/link, test balance, faucet policy, approval/deposit/settlement statuses |
| /storage | client | TEMP vs DURABLE, quota, upload/delete/download |
| /disputes | client | own eligible dispute, deadline and resolution |
| /explorer | public sanitized / authenticated own | approved chain, tx status, commitment, no internal job ID or PII |
| /admin, /admin/monitoring | admin | read-only role data, queue, verifier errors, disputes/retention holds, chain health |
| /docs | public | user guides, simulation and test token caveats |

Route names proposals; preserve existing routes or add approved redirects; public exposure requires RBAC review. No real prices, fake provider metrics or investment language.

## Shared design system deliverables
Tokens (color, typography, spacing, radius, grid, elevation, motion), responsive header, app shell/sidebar, cards, form, table, modal, status chips, pagination, skeleton, error/empty state, wallet network indicator, accessible alerts. Document keyboard/tab order, focus, contrast WCAG AA target, reduced motion; desktop/tablet/mobile reference captures at 1440/768/390 widths proposed. Avoid exact copy of trademarks/copyrighted imagery. Separate live data from Storybook/test fixtures; no production hardcoded metrics. 
Flows: login -> marketplace -> quote -> wallet connect/link -> token approval -> fund/bind pending -> job created -> run -> signed receipt -> dispute/settlement -> history; provider listing edit/pause; admin read-only. Pending/rejected/reorg/outage/wrong network/unlinked wallet/expired quote/insufficient test credit/empty listing/expired data/offline/loading all designed. Display separate Job, funding and settlement statuses; no optimistic claim confirmed until authoritative response.
## Review gate
U01 requires owner comparison against captured references, desktop/mobile screenshots, complete route inventory and role/E2E tests, real backend data, no broken links, no console/runtime errors, accessible interactions. No visual fidelity claimed now. UI owner ACK TV1/TV4/TV5; TV3 auth/wallet security ACK.

## Requirements alignment
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
Wallet/transactions must present eligible bounded test-credit faucet and test gas readiness, with distinct token/gas balances and clear test-only labels. Marketplace exposes valid price and Provider registry readiness; no hardcoded available counts. Job/attachment UI only opaque simulated artifacts, no executable workload. Distinct authoritative intent/funding, execution progress, verification, anchor, dispute and settlement; show anchor pending after payout or vice versa without false errors/success. Role-scoped transaction history and sanitized explorer links, no leaked internal IDs or private data. Exact screens/route names, UI capture and accessibility review pending.

## Branding and technical alignment
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
All user-visible product headers, landing, dashboard, navigation, browser titles, help text and accessible labels use Foxism; no Inferix logos, marks or affiliation claims. Preserve reference URLs/citations only for design provenance. Logo, tagline, typography, colors, illustrations, domain and naming of token are not selected yet; File12 approval required. Design EOA wallet integration, Anvil/Sepolia network status, bounded ERC-20 faucet and distinct test gas, four-contract transactions/history, independent anchor/settlement and private dual storage. No repository/service rename.

## Interface alignment
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
Foxism shows distinct ERC-20/test gas, challenge/rebind, versioned quote and separate chain expiry/DB admission deadline, pending finality (not QUEUED), invalidated quote/refund and late funding discovery, independent anchor and settlement. Role-scoped stale/unknown/reorg/expired projections and explorer; no raw internal IDs/credentials or fake progress. Staged uploads and immutable finalize, quota, access expiry and hold/error. No 202 presented as completed resource. Final UX/route/DTO review pending.

## Phase 3A alignment
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
TV1 shared Foxism design system/shell/landing/read-only Admin; TV4/5 consumer layouts. Admin diagnostic views show process-specific heartbeat/readiness, canonical freshness/lag, pending action/backlog and degraded/unknown states from authorized IF10 read models, not fabricated metrics or user-control plane. Pending chain observer not funding authority. Admission progresses after browser disconnect; show persisted quote/deadline/refund state, do not hardcode candidate 30/60min or suggest guarantee. Actual brand/route/layout/DTO design File12.

## Phase 3B alignment
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
Foxism storage views show backend-provided quota/used/reserved, upload verification, durable-to-temp copy status, holds and delete-pending vs confirmed deletion; no hardcoded candidate limits or instant presigned URL revocation claim. Role-scoped read models distinguish stale/unknown/quarantined/expired and no protected evidence or private signer data; show OPEN hold alert clocks truthfully. Final UI review pending.

## Phase 3C alignment
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
Display Foxism Test Credit (FXTC, 18 decimals candidate) explicitly test-only, native gas separate; display backend-provided claim limits/status rather than hardcoded release values. Explain SIWE challenge vs allowance approval vs fund transaction, exact allowance, no seed/private key, no unlimited allowance default. Versioned Provider/quote readiness, bound not Job, original payer expired-unbound reclaim, independent anchor/settlement and effective classification; no public escrow-anchor mapping/raw evidence or claim of trustless execution. Admin read-only, no service signer controls. Logo/visual brand and final UI File12.

## Phase 3D alignment — File12 visual/route review pending
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
Foxism Marketplace cards/detail, backend filters and keyset, exact FXTC/GPU-second test-only, ACTIVE/PAUSED distinct funded admission and unallocated capacity (no instant run promise), signer readiness warning separate, unpriced/unready reason, stale version refresh. Provider owned resources/create/edit/pause/resume, optimistic edit conflict, own assigned Jobs (/provider/jobs candidate) and payout/refund/registry/lifetime reputation with N/A. /network sanitized simulated aggregate only; no invented real GPU locations/online counts, no wallet/Job/private details. 5s active private/15s public polling calibration, stop/backoff/role switch and no RPC per refresh. V2 DTO shared UoW; wireframes/colors are illustrative, exact route/design tokens/visual reference and privacy/accessibility review pending.
