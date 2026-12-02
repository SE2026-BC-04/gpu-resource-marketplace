# Foxism Phase 3E — Client Jobs, Simulation, Evidence and Storage

**Version:** v0.2 / 2026-12-01  
**Package revision:** FPC-D01..06 A remediation (2026-12-02); resulting exact revision pending TV1 re-review. Historical approval labels apply only to pinned texts.
**Owner:** TV5 — Jobs & Worker Simulator  
**Status:** DRAFT / TV1_P3E_V0.2_APPROVED / CODE_HOLD / DO_NOT_MERGE  
**Evidence:** design only; all new API, contract, PostgreSQL race, storage, browser, chain and integrated benchmark tests NOT_RUN.  
**Accepted design baseline (unchanged):** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).  
**Reviewed proposal:** PR #95 @ `27d0d218ac30fc056efaa179cd087b2d7fb17c53`, 2026-12-01. TV1 explicitly accepted Phase3D v0.2 and selected P3E-D01..12 all A; no additional requirements. TV1 accepted revised v0.2 at PR #95 @ a9bb4a47c968555219577268f131a7c465d8d79a on 2026-12-02; subsequent UI alignment does not independently approve changed text. No independent approval inferred.

## 1. Goal, authority and decision ledger
Complete Client journey: choose a simulated GPU Listing, optionally prepare a private input artifact, link wallet and obtain immutable funded quote, escrow fund/bind, exactly one committed Job or durable no-Job decision, FIFO execution, verified evidence, independent ResultAnchor/settlement, scoped dispute, private report and dual storage, truthful history and role-scoped UI. Preserve Phase1/2 Jobs, cancellation, Simulator wire, V1 signed receipt, retry/deadline, reputation and retention. No actual GPU rental/workload, execution of attachments, real payment, chain-controlled capacity, storage access in Simulator, new execution state machine, manual finalization/arbitration or expanded oracle access.
TV5 owns Job application workflow, intent/quote/attachment handoffs, execution integration policy, Client/read UI and Simulator-local implementation under separate gates. TV1 owns Admission Worker, Manager loops, Gateway, Adjudicator/Maintenance orchestration and shell; TV2 SQL/UoW, grants, locks, artifact lifecycle, settlement/retention; TV3 wallet/crypto/ABI/authorized comparison; TV4 commercial policy/FIFO. Reuse shared ports; never create second transaction engine, signer, scheduler, storage repository or chain client.
See [Master](PHASE3_MASTER_ARCHITECTURE.md), [Register](PHASE3_DECISION_REGISTER.md), [Interfaces](PHASE3_INTERFACE_CONTRACTS.md), [Phase3A](PHASE3A_SYSTEM_INTEGRATION.md), [Phase3B](PHASE3B_DATABASE_STORAGE.md), [Phase3C](PHASE3C_SECURITY_BLOCKCHAIN.md), [Phase3D](PHASE3D_MARKETPLACE_RESOURCE.md), [Phase2E](../phase2/Phase_2E_v1.8.md), [API](../../../design/api-contract.md), [DB](../../../design/database-design.md), [ADR-004](../../decisions/ADR-004-signed-result.md), [ADR-005](../../decisions/ADR-005-retry-timeout-internal-auth.md), [ADR-006](../../decisions/ADR-006-dispute-retention.md), [Phase2 L2 sync](../../decisions/DEC-P2-L2-SOURCE-SYNC-01.md). Existing normative sources remain unchanged until approved CR-D04 synchronization.

| ID | Selected A | Remaining review |
|---|---|---|
| P3E-D01 | Reuse accepted #54/#55/#57/#58/#59/#60/#73 or successors; real Backend/Manager/PostgreSQL closure before funded runtime, no Simulator redesign | exact accepted dependency tree, ACK and evidence |
| P3E-D02 | PENDING/ADMITTED/ABORTED_NO_JOB durable logical decisions; funding/progress separate projections; stable request key and payload fingerprint | physical schema/atomicity/replay retention |
| P3E-D03 | authenticated abandon before admission, serialize with admit; late funding and safe reclaim/refund; not Job cancel | exact command/idempotency and race proof |
| P3E-D04 | keep TX-CANCEL QUEUED-only and repeated cancel 409; versioned async admission; 202 not QUEUED; reconcile unknown commit | atomic refund handoff and API proof |
| P3E-D05 | at most one optional immutable TEMP_JOB attachment per Intent; prepare/pin before usable quote, durable-to-temp snapshot, exact demo-v1 | lifecycle/ownership/quota and pin proof |
| P3E-D06 | bounded synthetic JSON report from accepted evidence/permitted metadata, separate integrity digest; durable post-terminal preparation, no GPU hold or Job change on storage failure | exact report allowlist/size/retry/obligation design |
| P3E-D07 | explicit owner-authorized input and permitted synthetic report copy; no auto-copy raw receipt/oracle/dispute evidence; quota/hold/delete guards | export classification/D15 privacy |
| P3E-D08 | atomic mandatory anchor obligation IF06; owner-authorized retained proof package, independent anchorId, no public salt/raw evidence | exact proof DTO/access/TTL and commitment vectors |
| P3E-D09 | unique 7d filing, reason max1000 characters candidate, scoped automatic adjudication/effective classification/OPEN hold; early resolution and TX name normative delta | trusted-time/role/decision/race and normative sync |
| P3E-D10 | authoritative stage-based progress; 2s active Intent/Job detail, 5s dashboard/list calibration, no fake execution percent/WebSocket | measured refresh/load and DTOs |
| P3E-D11 | versioned Intent/Job/Dispute/Storage/History contracts, shared UoW, role-scoped SQL, v1 compatibility/cutover fence, no expired/foreign existence leaks | exact routes, DTOs and compatibility/error tests |
| P3E-D12 | six packages, 18 proposed task PRs in dependency order; test-first, source/consumer ACK; integrated acceptance after runtime gate | File13 assignment and gate proof |

## 2. Accepted execution dependency closure
Observed read-only main@8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5 (tree 5b6b2da9e5eadff54c8402c43293abf5e970e00c), distinct from accepted design base; status rechecked 2026-12-01. Existing backend jobs/{router,service,submit,cancel,ports,projections,reference}.py, frontend ui/jobs/JobsPage.tsx and SessionJobsPage.tsx; Simulator deterministic/signed_v1/attempt_cache/dispatch modules.
| PR | Observed state / HEAD | Scope |
|---|---|---|
| #32/#33/#34/#40 | MERGED | Jobs frontend, QUEUED cancel and PostgreSQL harness/adapter |
| #50 | MERGED | Phase2E design, not runtime closure |
| #54 | MERGED @ 4f5515396d0350c333b385d45fb22adae24fe566 | deterministic demo-v1-public1 |
| #55 | MERGED @ d4a734e191f4bc629c8dac23520bc90a6557b143 | JCS/Ed25519 V1 |
| #57 | MERGED @ f918e1902dc3043dfb43d9c25979066257df9607 | bounded concurrent Attempt cache |
| #58 | MERGED @ 03ed13fd6b0afba4dc87b24a1e8e113aeeb9a445 | internal dispatch |
| #59 | OPEN/Draft @ 065518fcd023677bd556369a02aa7e06d3eae459 | callback transport, not live mounting |
| #60 | OPEN/Draft @ 6eb520d8dd2b9a3d9fb5b9bf8246f7919d42ada4 | dispatch/cache; base still feat/p2e-07-dispatch |
| #73 | OPEN/Draft @ cbe12f1ab441d9c8240bc7eb2d604e543e14a5c7 | Stage A test-only composition, stacked on #60 |
| #72 | OPEN/Draft @ fb58642c9db16b0498956f808effb371e96d3459 | TV3 independent V1 verifier dependency |
P3E-01A rechecks accepted successors/merge tree and source versions, resolves #60/#73 dependency compatibility after #58 merge, reconciles canonical parser, registration-handle ownership, callback ownership and cancellation lifecycle. Existing stacked branches are historical, not permission to stack Phase3 tasks. Record exact CI/head/tree, real PostgreSQL grants/lock/ingress/finalize and Manager/Simulator full-path test evidence; source/consumer ACK and independent reviews. PR #73 test-only evidence or earlier-head CI is NOT proof of production startup, real callback/Backend/Manager/PostgreSQL or new Phase3 runtime. Preserve simulator-local boundaries and approved Stage A gate; no new activation, no reinterpretation of CI-only as code grant. Full accepted Phase2 closure required before funded runtime, isolated Phase3 task tests only after their own gate.

## 3. Architecture, independent decisions and time authorities
```mermaid
flowchart TD
 C[Authenticated Client and optional attachment] --> Q[Immutable Quote and Intent]
 Q --> S[TV3 signed EIP712 terms]
 S --> F[Client approve and fund]
 F --> B[TV1 canonical fund and bind]
 B --> A{Atomic DB admission}
 A -->|Admit| J[QUEUED]
 A -->|Definitive no Job| X[ABORTED_NO_JOB and safe refund recovery]
 A -->|Unknown or transient| R[Pending reconciliation]
 J -->|Cancel wins| K[CANCELLED and refund handoff]
 J -->|Allocate wins| M[RUNNING and frozen dispatch]
 M --> W[Simulator signed V1 callback]
 W --> V[Verified context or deadline fallback]
 V --> T[Atomic terminal and GPU release]
 T --> H[Eligible Anchor obligation]
 T --> D[Dispute and settlement eligibility]
 T --> O[Eligible synthetic report preparation]
```
Logical call flow; not extra HTTP processes. Financial authority is configured chain and canonical projection, admission/execution/capacity/effective outcome are committed DB authority. JWT authentication/ownership for Client requests; trusted DB time after required locks for admission, ingress, terminal, dispute and retention; chain block.timestamp for fund/bind/reclaim. Browser time/countdown display only. No RPC, storage transfer or remote signing under domain locks. Preserve Phase3B reviewed Global Lock Order (operation-specific Worker advisory before Listing where required, Listing before Job; new intent/storage/financial edges reviewed by TV2), READ COMMITTED/UoW, no independent repository commits or shared Session. Unknown commit reconcile durable IDs before retry; deep reorg quarantines affected financial actions, never rolls back Job terminal/release.

## 4. Quote, Intent, funded admission and abandon
IF01/02/04/09/11: TV5 authenticated Client validates listingId, positive integer gpu_count/duration_seconds (existing int32 bounds, count <= total capacity not free), optional owner-authorized attachment; TV4 exact price/eligibility, TV2 immutable snapshot and identity, TV3 typed quote signing outside locks with fenced usable publish. Request candidate:
```json
{"listing_id":"listing-uuid","gpu_count":2,"duration_seconds":60,"attachment_object_id":null}
```
At most one optional immutable TEMP_JOB attachment (Section 8). Idempotency-Key scoped to authenticated Client and operation; existing proposed printable ASCII 8..128 header bounds to review for v2. Normalize request including attachment content identity/version (server-resolved, not caller proof) and stable request fingerprint; one logical Intent/quote/escrow, same key/same request returns existing retained authorized projection, changed payload 409. Reconcile unknown outcome before retry. Identical retry must not prepare/copy extra objects or reserve extra quota, issue another quote/escrow or assign new deadline. Durable minimal admission/abort and non-reuse markers survive Job detail purge per D15 exact approved horizon. If authorized identity mapping is expired, do not fabricate Job/history or create again from consumed escrow. Never accept caller-supplied payer/payee, price/amount, funded flag, chain verification, oracle or state fields.

Snapshot includes listing/price versions, exact positive integer FXTC base units price*count*duration within configured cap and uint256, owner/Provider ref/version, both wallet binding versions, immutable terms, chain/escrow/token/registry/deployment versions and escrowId, chain expiry and fixed DB deadline. EIP712 schema from Phase3C unchanged. No GPU reserve, Job or enqueue_seq before admission. Chain expiry 30min and fixed DB deadline 60min from intent issuance candidates; no resetting on retry/quote sign or finality; exact clock derivation/release values pending. Usable quote only after attachment ready/pinned and sign CAS recheck, before deadline. Client signs exact necessary token approval and fund itself, test gas separate. UI can supply transaction hash as observation hint only, never authority. TV1 verifies finalized deposit, authorized bind before chain expiry, finalized BOUND against manifest/generation and freshness (explicit Anvil test policy vs Sepolia finalized). No new bind action intentionally issued for already abandoned/aborted intent, subject to in-flight transaction race; revoke off-chain usability and track chain through expiry/reconciliation, no instant revocation claim.

| Durable logical Intent state | Meaning |
|---|---|
| PENDING | no committed admit/abort decision yet |
| ADMITTED | unique consumed funded escrow and durable admitted marker/Job mapping; persists as decision even if retained Job purged |
| ABORTED_NO_JOB | durable mutually exclusive no-Job decision; not proof of refund or of no deposit |
Only PENDING -> ADMITTED or ABORTED_NO_JOB, never reopen or reuse escrow. Awaiting signature/fund/bind/finality, stale, quarantine, refund pending/finalized are independent derived projections, not additional Job states. Physical column/enum and exact reason/status set pending TV2/5. Admission Worker processes durable authorized intents even if Client offline/JWT expired; recheck current account/role/binding/ownership from DB, never store/replay expired JWT.

Funded TX-SUBMIT locked recheck: current release cutover, unique pending intent, finalized canonical BOUND/projection generation/freshness, exact escrow terms/consumption, Listing ACTIVE and current commercial/price/total capacity, current verified Client/Provider wallet and canonical Provider version, immutable attachment owner/version/pin (if supplied), trusted DB time strictly before persisted admission deadline. No new Ed25519 financial admission gate; Phase2 allocation gate separate. Commit one QUEUED Job, protected simulation reference, enqueue_seq under Listing lock, escrow consumption/admission mapping and attachment association/pin transfer together; or durable ABORTED_NO_JOB and applicable refund/reconciliation obligation. Retry ADMITTED returns existing decision, never second Job. Late finalization of timely bind can admit only before fixed DB deadline and all checks still valid. Actual commercial/price/binding/Provider change invalidates old quote (allocation/release/no-op not version bumps). Transient unavailability may remain PENDING until deadline; definitive invalidity/deadline permits durable abort after resolving unknown outcome. Do not auto-reprice or extend expiry.

Authenticated abandon command (candidate POST /api/v2/job-intents/{id}/abandon), owner CLIENT only, reason server-derived and optional command identity scoped; serialize with admission and signature publication through same intent fence/UoW. PENDING with no admission proven -> ABORTED_NO_JOB + durable finance reconciliation and attachment cleanup eligibility handoff; ADMITTED -> conflict/read authorized Job, use normal Job cancel if QUEUED; already ABORTED -> return same decision (candidate idempotent read response, not second effect). Unknown commit or unresolved admission is reconciled, never optimistic abort success. Late signed funding and in-flight bind monitored; no blind refund, no Job from aborted intent. Browser logout/closing tab alone is not abandon. Exact authorization, body/status/command replay semantics and lock graph pending.

## 5. Execution, escrow, cancel and refund
```mermaid
stateDiagram-v2
 [*] --> QUEUED
 QUEUED --> RUNNING: atomic allocation
 QUEUED --> CANCELLED: owner cancel wins
 RUNNING --> COMPLETED: accepted SUCCESS
 RUNNING --> FAILED: accepted failure or authorized fallback
```
Keep these five jobs.status states. Pending Intent is not a Job. No new FUNDING/REFUNDING/ANCHORING/DISPUTED/UPLOADING state. QUEUED has no GPU allocation; RUNNING holds allocation; terminal release once. Original receipt and terminal Job status/timestamps unchanged by dispute; show effective outcome separately. Escrow NONE -> FUNDED -> BOUND -> PAID or REFUNDED; FUNDED -> REFUNDED only via expired-unbound reclaim, no automatic BOUND timeout exit; preserve Phase3C exact role/state/amount/recipient guards. BOUND not ADMITTED. Legacy jobs no retrocharge/fake escrow/mandatory anchor.

| Condition | Authorized financial policy |
|---|---|
| No fund and proven abort | no token transfer; reconcile through signed-quote/late-funding horizon |
| FUNDED unbound | original payer reclaim at/after chain expiry under contract, no bind after expiry |
| BOUND and proven durable no-Job abort | authorized full refund via immutable decision and outbox |
| QUEUED cancel commits | CANCELLED + durable eligible refund handoff |
| RUNNING | no user cancel or user-triggered refund |
| Terminal without eligible accepted receipt | eligible full refund via authorized terminal/fallback decision |
| Eligible accepted verified receipt (SUCCESS or failure) | effective SUCCESS full payout; effective fault full refund only after D12 eligibility |
| OPEN dispute / unsafe finance / reorg / ambiguous outcome | hold affected transfer and reconcile, not terminal/release |
Fixed original payer/payee/amount, no arbitrary recipient, partial/prorata, fee or retrocharge. Exact durable handoff for cancel: same TX-CANCEL records refund obligation or durable decision work (then serialized TX-SETTLEMENT-DECISION creates immutable decision+outbox atomically), no losable gap and no network I/O. Preserve v1 owner-only, no-body cancel and same v2 business semantics: Listing-before-Job lock, check current QUEUED/owner, one winner vs allocation, no receipt/allocation/reputation from cancel; return 200 committed CANCELLED not refund confirmation. Repeat CANCELLED/RUNNING/COMPLETED/FAILED -> 409 JOB_NOT_CANCELLABLE and zero new mutations, UI read after unknown response. No refund just because timeout, missing restored Job row, raw rejected receipt or client-provided transaction flag. Resolve unknown commit and reorg via durable identity/canonical proof before deciding; after ADMITTED no no-Job refund even after purge. Recovery can continue offline; unbound original payer wallet reclaim is user action, not a promise of operator-controlled transfer.

## 6. Simulator, dispatch, callback, finalization and deadlines
Keep exact demo-v1 input and algorithm demo-v1-public1, SHA-256/JCS public deterministic derivation, nine-field synthetic output, buckets 80/10/10 (SUCCESS/WORKER_FAULT/JOB_FAULT), work_units 0..999999, normative vectors V1-V4. No real GPU, code execution or new workload profile. Publicly reproducible reference is not secret anti-cheat, actual compute proof or fraud detection. TX-SUBMIT persists protected reference; no Simulator DB/storage credential, wallet secret, chain signer or oracle access.
POST /internal/v1/executions exact 10 keys: outbox_event_id,job_id,attempt_id,worker_id,listing_id,gpu_count,duration_seconds,simulation_input,finish_due_at,hard_deadline_at; simulation_input exactly {"workload_profile":"demo-v1"}. No extra attachment/escrow/price/wallet/seed/oracle or user-provided workload field. Auth uses MANAGER_DISPATCH_TOKEN, not JWT or callback token. Preserve accepted dispatch validation/body/auth/error and bounded admission; MANAGER_DISPATCH_TOKEN authentication precedes body read; exceeding the configured streaming body limit -> 422 VALIDATION_ERROR (not public-endpoint 413), before admission, no body echo. Manager must not retry the same immutable oversized Outbox payload unchanged after this 422, nor alter that payload or allocate another Attempt; retain accepted recovery/deadline policy. HTTP202 means accepted Attempt, not execution success. See File06 §6 and the approved API Contract §13.1 exception. Phase 2 D-16 Option B (DEC-P2-L2-SOURCE-SYNC-01 / Phase_2E_v1.8) retained-cache identical fingerprint dedup, altered same ID ->409 EXECUTION_CONFLICT while retained; after cache loss/cold restart deterministic rerun possible, no persistent Simulator store or claim of historical conflict detection. Manager sends only frozen ten-key Outbox payload, stable logical attempt/event/deadline, no second allocation/attempt. PR #60 FAILED_NO_RECEIPT handling Option A (separate from Phase 2 D-16) case retains IN_FLIGHT/owned capacity and emits invariant diagnostic; do not falsely complete or release permit on uncertain producer ownership. Preserve registration-handle/permit/callback ownership, bounded drain and fencing from accepted successors; no new execution recovery policy authorized. Distinguish local producer capacity from PostgreSQL GPU allocation (deadline fallback unaffected).

| ADR-005 boundary | Value |
|---|---|
| finish_due_at | trusted started_at + requested duration_seconds |
| first missing receipt probe | finish_due_at + 10s |
| hard_deadline_at | finish_due_at + 120s |
| callback retry | same receipt bytes/ID, backoff 2/4/8/16/30... bounded by deadline hint |
| on-time Inbox candidate | DB received_at < hard_deadline_at after Job lock |
No retry extends trusted deadline; at equality late. PAUSED stops new allocation, not approved same RUNNING attempt repair. Manager prioritizes committed unprocessed on-time Inbox evidence before fallback, including restart after deadline. No valid candidate after processing -> FAILED/SYSTEM_FAULT once, release and no Worker penalty. Rejected/malformed/late raw receipt alone not terminal/refund.

POST /internal/v1/results/callback uses separate SIMULATOR_CALLBACK_TOKEN; strict original raw V1 envelope, Phase 2 D-01 Option C retains immutable raw bytes and SHA-256; restricted duplicate probe for retained ID compares SHA-256 plus trusted Job/Attempt binding; SAME ->202 DUPLICATE, DIFFERENT digest/binding ->409 RESULT_ID_COLLISION; first durable commit ->202 STORED. Digest equality is cryptographic equivalence, not mathematical byte equality; no API raw-evidence SELECT. A 202 only confirms Inbox commit, not verified/finalized. Regenerated receipt after cache loss may have new UUIDv4 result_id; retry of one receipt must retain exact raw bytes/ID. Signature Ed25519 canonical RFC8785 JCS and ADR-004 prefix, raw 64 bytes canonical base64url-no-padding, strict V1 11 signed fields: schema_version,result_id,job_id,attempt_id,worker_id,listing_id,outcome,failure_reason,result_digest,finished_at,key_id. SUCCESS/null or FAILED/WORKER_FAULT or FAILED/JOB_FAULT; SYSTEM_FAULT Manager-owned only. No new storage/chain fields or parser fork. G1 key proof, approved Worker key rotation and two-active-key quiesce unchanged. TV3 pure typed V-OUT verify outside locks; TV1 Manager orchestration; TV2 TX-FINALIZE locked recheck current RUNNING/Attempt/Worker/Listing/key/evidence/time and uniqueness. TV5 policy/handoff only, callback never directly finalizes.

| Verified/terminal condition | Job | Lifetime reputation | Mandatory funded anchor |
|---|---|---|---|
| accepted SUCCESS | COMPLETED | successful +1 | yes |
| accepted WORKER_FAULT | FAILED | worker_fault +1 | yes |
| accepted JOB_FAULT | FAILED | neither | yes |
| rejected raw candidate | no terminal from candidate | neither | no |
| authorized deadline fallback | FAILED/SYSTEM_FAULT | neither | no |
| QUEUED cancel | CANCELLED | neither | no |
TX-FINALIZE commits accepted immutable receipt, terminal, GPU release and applicable reputation contribution/aggregate once, plus required durable anchor obligation for eligible funded accepted evidence and durable synthetic report preparation descriptor as applicable. Report obligation must be lightweight/local, no synchronous report creation/quota reservation or remote I/O prerequisite; TV2 to prove exact atomic durable work/materialization using reviewed schema/ports without lost task (alternative existing durable terminal scan only if equivalent proof and approval). Chain/storage availability or quota failure must not cause rejection of otherwise valid terminal business effects, hold GPU or convert success to failure; ordinary DB rollback/reconciliation still applies. No silent drop of anchor obligation. Storage and chain retries isolated from Manager progress.

## 7. Result Anchor, proof, dispute and settlement
### 7.1 Independent commitment and retained proof
Use IF06/Phase3C exact V1 evidence and selected SHA-256 domain/length-encoded signing bytes + raw signature, Keccak-256 abi.encode scheme/chain/contract/deployment/independent random anchorId and 32-byte CSPRNG salt. TV3 defines frozen constants/vectors, TV2 persists stable anchor obligation/preparation context with terminal; TV1/authorized capability prepares fixed commitment while evidence retained, never generates new salt/ID on retry or waits for settlement. Gateway publishes via ANCHOR_PUBLISHER_ROLE, finalized canonical projection. Do not expose raw Job/escrow linkage, raw receipt or salt on chain or public API; no mandatory legacy backfill. D15 minimal outstanding retry material survives detail expiry, no indefinite raw evidence retention.

Owner-authorized proof package candidate for owning Client of retained eligible evidence: exact accepted V1 signed evidence/signing-byte reconstruction data, verification key/context allowed under ADR-004, commitment scheme/domain/chain/anchor contract/deployment/opaque anchorId, salt, commitment and canonical proof status/safe explorer link. Exact allowlist, serialization, size, access audit/recheck and proof TTL must be approved by TV2/3 and stakeholder D15 before activation. Worker/Admin keep existing role-safe receipt views; do not automatically grant proof-package export to other roles or new broad oracle access. No protected reference, JWT, private key or other Client data. Owner auth rechecked at fetch, no public link, no proof package rebuilt after required evidence/salt is purged. A downloaded proof may persist outside system control; disclose this and chain permanence, no promise anonymity or recall. Confirmation proves commitment publication, not actual GPU use or outcome truth; independent pending/finalized/quarantined/not-applicable evidence states. Anchor and settlement never require one another's confirmation.

### 7.2 Dispute
Use TX-OPEN-DISPUTE (DB name); existing API label TX-DISPUTE-FILE and prior IF alias TX-FILE-DISPUTE refer to same operation, no second transaction. CLIENT owner only, terminal COMPLETED/FAILED with accepted eligible verified receipt and retained required evidence, unique disputes.job_id, no cancel/unaccepted/system fallback. Reason body candidate {"reason":"..."} trim, nonempty, max1000 Unicode characters; exact codepoint/byte/parser bounds pending, no caller-selected filed_at/result_id/decision/outcome/oracle. Listing-before-Job locks then trusted DB decision_at in [terminal_at,terminal_at+604800s), equality rejected even if HTTP arrived earlier. Commit OPEN once, repeated filing conflict, no reopen. User may view persisted state/decision, not manual adjudicate. UI timer advisory only. Filing does not require anchor confirmation or storage report availability; required DB evidence determines eligibility.

Scoped automatic Adjudicator compares immutable accepted claim with protected reference through TV2/3 reviewed narrow capability, no broad Manager/Finalizer/API/Simulator/Admin oracle SELECT. Match -> REJECTED; proven mismatch -> UPHELD, missing evidence/outage -> remain OPEN and retry, no fabricated result. TX-RESOLVE-DISPUTE rechecks state/context and commits resolution, immutable receipt preservation and exactly one effective classification/contribution net delta. Digest-only mismatch may leave counters unchanged. D12 settlement uses corrected/current effective outcome, not UPHELD/REJECTED label; no OPEN transfer; at/after 7d cutoff with no OPEN OR earlier after unique timely dispute RESOLVED. Serialize with filing and trusted time; immutable settlement decision + outbox atomic; separate durable eligibility handoff permitted only with reviewed no-loss proof. No chain/storage I/O under DB locks. Job status/receipt remain original, no reopen/reallocation.

CONFIRMED_IMPACT: current FR-DP-03/API design language includes adjudication after filing window and Manager reference read; selected Phase3 early-resolution/early-settlement option, scoped adjudication and TX naming require explicit normative sync after full review. Do not silently change those source docs now or implement early adjudication before the gate.
| Retention/hold rule | Value |
|---|---|
| Dispute filing | half-open 7 days / 604800 seconds |
| Normal Job detail and TEMP_JOB retention | terminal+23d, active jobs retained |
| OPEN at expiry | durable evidence hold/exception marker, no hard maximum until RESOLVED |
| Warning / escalation | WARNING <=1h of detection, CRITICAL at 24h detection if still OPEN |
| Healthy adjudication retry | 15min |
| Already-expired detail cleanup after resolution | <=1h under approved healthy cleanup policy |
Keep required signed evidence/key/reference/dispute/attribution and required artifact holds; no arbitrary proof expansion or auto-export. Audit retention +23d from creation, lifetime reputation survives cleanup, D15 minimal pending finance/anchor/non-reuse separate. No purge of required evidence to make quota room, no refund merely because detail expired. Exact public metadata/access/backup/restore policy pending independent stakeholder review.

## 8. Dual private storage, one attachment and report
Reuse IF09/TV2 storage ports and pinned SeaweedFS S3 compatibility gate. Private buckets, backend-controlled keys/ACL, no Simulator access. Candidate calibration: DURABLE_USER 1GiB per Client; TEMP_JOB 512MiB; max file 50MiB; URL TTL 5min; reservation TTL 30min; unattached TEMP TTL 24h; global physical capacity/transfer/file count and actual values require sizing. Separate used/reserved/quota and global reservation; no quota bypass by copying or pending delete. UI reads actual backend configuration.
```mermaid
flowchart TD
 F[Local file or authorized durable file] --> R[Reserve quota and staging or copy]
 R --> V[Verify actual bytes size and digest]
 V --> M[Immutable TEMP_JOB manifest]
 M --> P[Durable intent/preparation pin]
 P --> Q[Usable signed quote]
 Q --> A[Atomic funded Job association]
 A --> H[Job retention or evidence hold]
```
At most one optional input attachment per Intent. Validate owner/purpose/immutable content version and permitted bounded file/type metadata, no user-selected S3 key/path/arbitrary URL. Local reserve/upload/staging -> verify actual bytes and immutable finalize; DURABLE_USER -> explicit separately charged TEMP_JOB snapshot/copy with source pin while copy in flight. No byte mutation after finalize, no overwrite via still-valid upload URL. Prepare immutable manifest and pin to stable Intent/preparation identity before usable signed quote; atomic quote snapshot/association/fence ensures cleanup cannot delete between steps. Stable retry reuses same object/copy/reservation, changed attachment changes logical request fingerprint; no attachment replacement after quote without new intent. Exact physical schema/preparation ordering/lock and pin expiry rules pending TV2, no additional table implicitly approved. Transfer pin to Job on atomic admission; after durable abort and proven no Job, release pin and clean temporary snapshot only when no other live intent/job/copy/hold and legal eligibility. Do not delay financial decision waiting for S3 delete. Owner deleting durable original cannot affect immutable job snapshot. No arbitrary code, model/container execution or attachment content read by Simulator; exact demo-v1 unchanged.

### 8.1 Synthetic result report
Selected A: one bounded synthetic JSON report candidate per accepted eligible Job/receipt, generated by authorized application/Maintenance path from permitted retained accepted evidence and safe metadata, not a raw 9-field output preimage. Label simulation-only and distinguish original signed claim from effective dispute outcome. Candidate minimal fields: report_schema_version, simulation label, approved opaque/report-local identifier if needed, requested GPU count/duration, original claimed outcome/failure_reason and clearly labeled signed result digest reference only if export-allowlisted. Exact fields/serialization/maximum report byte size, sensitive identifiers and public-linkability review pending; no full raw signed envelope/signature/key/salt/oracle/expected outcome/PII in ordinary report. Do not claim V1 result_digest covers report bytes or input attachment. Compute a separate manifest digest over actual finalized report bytes, verify actual size/content, store immutable version under TEMP_JOB and owner ACL. If later dispute changes effective classification, keep report immutable and original claim clearly labeled; UI shows current effective status separately, no rewrite of signed evidence or report pretending it contains final decision. No report generated from rejected receipt, CANCELLED or system fallback without accepted evidence. Legacy report eligibility optional only if retained authorized accepted evidence; no fabricated historical report or mandatory backfill.

Durable post-terminal preparation identity binds accepted receipt/Job and report schema/version, deterministic or explicitly persisted immutable permitted snapshot/fingerprint, bounded retries and once-only object/manifest creation, reconcile crash after upload before finalize. No separate table count assumption; TV2/1 review existing manifest/outbox/preparation descriptor and scheduling/expiry. Terminal does not wait for artifact availability; reserve quota and external I/O outside domain locks, failure states OUTPUT_PENDING/RETRY_PENDING/AVAILABLE/UNAVAILABLE (logical projection), actual quota/permanent/retention boundary reason, not Job states. No unbounded retry beyond eligible evidence/retention or indefinite preservation of full raw data for report. If preparation fails or evidence no longer available, mark truthful unavailable and preserve independent anchor/dispute obligations. Guard against late report creation after retention/delete/hold transition; no orphan leak or resurrect purged detail. Required dispute evidence independent of convenience report; do not create fake report as substitute.

### 8.2 Export, access and deletion
Explicit owner-authorized copy of Client-owned input and permitted synthetic report to DURABLE_USER, separate quota, immutable destination, atomic authorization/version/pin, source retention and hold not relaxed. Report export allowlist must exclude protected oracle/raw receipt/dispute evidence, sensitive internal linkability/identifiers and any retention-controlled data not approved for durable persistence; no auto-copy protected evidence, no use of export to evade retention. Exact report export redaction/eligibility D15/TV2/3 approval before enabling; retained authorized receipt/proof downloads separate from durable copy. External downloaded bytes cannot be recalled. Private signed URL short TTL only if validated compatibility and ACL permit; old URL may remain valid until expiry, use bounded backend proxy if current authorization required. No public bucket/path or cross-tenant URL. Owner delete for eligible durable or unattached temp only; attached live Job/Intent/hold protected. Mark delete pending and restrict new access, external delete exact immutable version, confirm then complete/accounting once; pending/unknown not deleted. Restore reconcile missing objects, manifests/quota/pins and financial mapping; no claim purged object proves no admission. Storage outage does not stop GPU release or valid DB dispute if required evidence available.

## 9. Client dashboard, authoritative projections and history
TV5 consumes IF10; SQL owner/role scope before data returned. Client only own intents/jobs/storage/disputes/authorized wallet and history; Worker assigned Job/read-safe evidence and own payout as permitted, no Client private files; Admin read-only sanitized operational views, no manual state/financial/dispute controls. Keep retained current Job counts, not lifetime totals; separate FXTC token balance and native test gas, explicit canonical freshness, test-only. Do not invent real-time availability, execution percentage or transaction success.
| Proposed route | UI scope |
|---|---|
| /dashboard | own retained Job counts, pending intents, wallet/faucet/gas and quota, open disputes |
| /jobs, /jobs/new, /jobs/:id | role-safe list/detail, Marketplace selection, optional attachment, quote/funding, QUEUED-only cancel |
| /wallet, /transactions | authorized wallet/claim/gas, exact approval/fund, independent chain and finance history |
| /storage | TEMP/DURABLE quota/reservation, upload/copy/list/download/delete states |
| /disputes | own eligible filing, OPEN/RESOLVED, deadline, effective outcome |
File12 final routes/visuals/branding; no copied Inferix identity/assets. Job detail separate intent/funding, execution, verification, anchor, dispute, settlement, artifact availability and source observedAt/version/finality/freshness. Stages derived from durable/canonical data; wallet submitted/pending is not confirmed, 202 is not QUEUED/verified. Elapsed time from trusted started_at display only, not % complete. Unknown/stale/quarantine/not-applicable (legacy)/expired vs known zero, explicit error/loading/empty/wrong chain/offline, no hidden stale account data. No public proof or raw internal ID in explorer links; allowlist explorer by configured network. For own retained mapping show authorized history; after purge show limited D15-approved tombstone/history only, no promise lifetime detail or expose existence of foreign resource. Legacy no fabricated escrow/anchor.
Polling calibration 2s visible active Intent/funding or QUEUED/RUNNING Job detail, 5s dashboard/job list and when needed authorized history/storage (manual refresh also); stop/reduce hidden tab, unmount/logout/account switch, no overlapping requests, bounded backoff, abort/cancel stale response, no RPC per refresh or WebSocket/SSE requirement. Avoid excessive polling terminal/unchanged states; exact intervals/limits measured, no modification to ADR-007 baseline workload. UI labels reflect persisted action/deadline/status, not hardcoded candidate quotas/TTLs or fabricated progress.

## 10. Versioned API and compatibility
Preserve existing v1 /api/v1/jobs submit/read/cancel, /signed-result, /dispute and /api/v1/dashboard/client contracts where compatible (design status is not proof all routes mounted). After funded cutover fence ALL new unfunded create paths including stale binaries; retained identical legacy retry only, no retrocharge; same domain UoW for v1/v2, not parallel state engines.
| Candidate method/route | Scope |
|---|---|
| POST /api/v2/job-intents | CLIENT, persist immutable logical intent and prepare/sign quote |
| GET /api/v2/job-intents and /{id} | owning CLIENT, stable replay and independent projection |
| POST /api/v2/job-intents/{id}/abandon | owning CLIENT, serialized no-Job decision/reconciliation |
| GET /api/v2/jobs and /{id} | role-scoped list/detail |
| POST /api/v2/jobs/{id}/cancel | owning CLIENT, shared TX-CANCEL |
| GET /api/v2/jobs/{id}/signed-result | authorized accepted evidence only |
| GET /api/v2/jobs/{id}/anchor | role-safe status, owner retained proof package under reviewed access (exact proof retrieval subroute pending) |
| POST /api/v2/jobs/{id}/dispute | owning CLIENT, unique filing |
| GET /api/v2/jobs/{id}/dispute | authorized read |
| GET /api/v2/jobs/{id}/artifacts | owner-authorized manifests, no arbitrary object paths |
| GET /api/v2/dashboard/client | CLIENT |
| GET /api/v2/transactions | role-scoped canonical/pending history, no cross-account leak |
| GET /api/v2/storage/objects and /quota | CLIENT owner |
| POST /api/v2/storage/uploads | reserve unique staging transfer |
| POST /api/v2/storage/uploads/{id}/finalize | owner, immutable verified manifest |
| POST /api/v2/storage/objects/{id}/download or /copy | owner-authorized capability/copy |
| DELETE /api/v2/storage/objects/{id} | owner, legal eligibility and durable delete saga |
Candidate paths and names, not frozen API. Reuse wallet/faucet/provider IF01/11 and TV4 versioned routes. No POST /jobs direct new release-mode path independent of funded TX-SUBMIT; admission worker durable operation, no caller-supplied funded flags. Stable request/intent/action IDs and exact amount strings, bounded validation, safe error envelope and X-Request-ID; existing Job list keyset submitted_at DESC,id DESC default20/max100 scoped cursor, other list keysets/pagination/filter/index bounds pending. No body/SQL/query of protected data exposed. Role ownership in SQL, auth/role before expensive body/upload, unknown fields rejected; exact body/response size, parser constraints and DTO/error mapping review.
201 means corresponding resource committed (Intent creation may have quote signing pending, not Job created; dispute OPEN created, not resolved), 200 confirmed read/replay or committed cancel/abandon per contract, 202 durable accepted async work not successful Job admission/refund/delete/verification; 400 malformed/extra/filter/cursor, 401/403 auth/role, uniform 404 missing/nonowned/expired detail without unauthorized existence disclosure, 409 state/idempotency/version/conflict (repeat cancel 409), 413 body size, 422 validation, 429 rate limit, 503 unavailable safe operation. Exact status/error codes for quota/proof/abandon/storage and version compatibility pending. Do not fail entire DB read due only to chain/storage staleness if safe data still available. No 410 revealing foreign/expired existence. Internal dispatch/callback wire unchanged. API contract/normative edits only after approved change control.

## 11. Candidate source layout
```text
backend/src/gpu_marketplace/
  jobs/ router.py service.py submit.py cancel.py ports.py projections.py reference.py  # existing
        intents.py funded_submit.py admission_policy.py refund_handoff.py artifacts.py evidence.py  # candidate
  disputes/ router.py service.py projections.py  # TV5 application/read, TV2 UoW, TV3 comparison
  storage/                                     # TV2
  result_verification/                         # TV3
  blockchain/                                  # TV1/3
  repositories/ manager/                       # TV2 / TV1
simulator/src/gpu_marketplace_simulator/
  deterministic.py signed_v1.py attempt_cache.py dispatch.py  # existing
  callback_client.py                            # #59 dependency; reuse accepted #73 composition
frontend/src/
  api/ jobs.ts intents.ts disputes.ts storage.ts
  ui/jobs/ JobsPage.tsx SessionJobsPage.tsx      # existing
           NewJobPage.tsx FundingPage.tsx JobDetailPage.tsx JobLifecycle.tsx
  ui/storage/ ui/disputes/ ui/dashboard/ClientDashboard.tsx ui/transactions/
backend/tests/
```
Candidate paths only; exact accepted tree/package names and shared ports before task. No production source files added, new process/table/endpoint or coding authorization implied.

## 12. Six work packages and 18 bounded task PRs
| Package | Goal | Dependencies |
|---|---|---|
| P3E-01 | accepted Phase2 execution closure/regression | TV1/2/3/4 and Simulator |
| P3E-02 | Quote/Funding/Intent, abandon and admission | IF01/02/04/09/11, TV1/2/3/4 |
| P3E-03 | Job reads/cancel/refund, accepted evidence/anchor | IF04/06/08/10, TV1/2/3 |
| P3E-04 | private dual storage, immutable attachment and report | IF09 TV2, Maintenance |
| P3E-05 | dispute filing/status and settlement read flow | IF07/08 TV1/2/3 |
| P3E-06 | Client dashboard/history, browser and full acceptance | all |
| Task | Proposed branch | Dependency and bounded result |
|---|---|---|
| P3E-01A | docs/p3e-01a-baseline-evidence | accepted P2 SHA/tree/interface/role/CI evidence; File13 hard predecessors: none; review L0 |
| P3E-01B | test/p3e-01b-execution-regression | 01A, accepted #59/#60/#73 or successors, real Backend/Manager/PostgreSQL/TV3/4; File13 hard predecessors: E01A; review L1* |
| P3E-04A | feat/p3e-04a-storage-client-ports | P3B-05A/B, IF09; consume TV2 storage; File13 hard predecessors: B05B; review L1 |
| P3E-04B | feat/p3e-04b-immutable-job-attachment | 04A, P3B-05C; copy/pin/prep; isolated contract; File13 hard predecessors: E04A, B05C; review L2 |
| P3E-02A | feat/p3e-02a-quote-intent-api | TV4 pricing/version, TV2/3 accepted snapshot/sign/attachment ports; isolated before live integration; File13 hard predecessors: D03C, B04C, C03A, E04B; review L2 |
| P3E-02B | feat/p3e-02b-funding-projections | 02A, TV1 canonical projection/IF03/04; File13 hard predecessors: E02A, A04B; review L2 |
| P3E-02C | feat/p3e-02c-funded-admission-handoff | 02A/B,04B,P3B-04C, abandon/abort/cutover race and no live activation; File13 hard predecessors: E02A, E02B, E04B, B04C; review L2 |
| P3E-02D | feat/p3e-02d-client-funding-ui | 02A/B/C, TV3 wallet, TV1 shell; File13 hard predecessors: E02C, C03A, A06B; review L2 |
| P3E-03A | feat/p3e-03a-job-read-cancel-refund | 02C, TV2 cancel/refund and P3B-04E obligations; File13 hard predecessors: E02C, B04E; review L2 |
| P3E-03B | feat/p3e-03b-accepted-evidence-handoff | 01B,P3B-04E, accepted V1/TV3 commitment, owner proof contract; File13 hard predecessors: E01B, B04E, C03C; review L2 |
| P3E-04C | feat/p3e-04c-synthetic-result-artifact | 03B,04A/B; approved report policy and durable work port; File13 hard predecessors: E03B, E04B; review L2 |
| P3E-03C | feat/p3e-03c-job-lifecycle-ui | 03A/B,IF10 TV1/2; report projection from 04C for complete UI; File13 hard predecessors: E03A, E03B, E04C, A06B; review L1 |
| P3E-04D | feat/p3e-04d-client-storage-ui | 04A/B/C, TV1 shell, approved export; File13 hard predecessors: E04C, A06B; review L1 |
| P3E-05A | feat/p3e-05a-dispute-filing-api | P3B-02A, IF07; owner filing; File13 hard predecessors: B02A; review L2 |
| P3E-05B | feat/p3e-05b-dispute-settlement-projections | 05A,P3B-02B/04E,TV3/1 authorized resolution/settlement; File13 hard predecessors: E05A, B02B, B04E, C04B, A04B; review L2 |
| P3E-05C | feat/p3e-05c-dispute-ui | 05A/B,03C; File13 hard predecessors: E05B, E03C; review L1 |
| P3E-06A | feat/p3e-06a-client-dashboard-history | accepted role read models,02D/03C/04D/05C,TV1 shell; File13 hard predecessors: E02D, E03C, E04D, E05C, A06B; review L1 |
| P3E-06B | test/p3e-06b-integrated-client-acceptance | all slices, P3A-05D approved runtime and complete safe exits; handoff TV1 07C benchmark; File13 hard predecessors: E06A, A05D; review L1* |
Dependency order, not suffix order. TV2/3/4 may develop and test approved typed contracts independently of TV5 UI, TV5 may use accepted ports in isolated tests after task code authorization; do not create cycle requiring P3A-05D/full integrated acceptance for isolated slices. P3A-05D consumes accepted composition-ready slice evidence; P3E-06B runs after separately authorized runtime composition, not prerequisite of all isolated ports. No live funded admission until Phase2 closure, complete cancel/refund/settlement/anchor and financial recovery, storage/attachment and writer cutover gates. Test-first and negative/race tests in each slice, no deferral of safety tests to 06B. Default one task/branch/PR (or approved coherent group under AC-ADD-01) from accepted main, independent reviews and source/consumer ACK; File13 finalizes assignment, no branch or code permission here. Totals candidate TV1 19 + TV2 17 + TV3 16 + TV4 16 + TV5 18 = 86 tasks; 7+6+5+6+6=30 packages. Not created/authorized PRs.

## 13. Acceptance and cross-owner ACK
| Acceptance | Required proof (all NOT_RUN) |
|---|---|
| P3E-ACC-01 | accepted Phase2 closure, demo-v1 fixtures, dispatch/cache/callback duplicate/restart/ownership/permit, V-OUT/deadline/release and real DB regression; R02/R04/R05/R11 |
| P3E-ACC-02 | stable intent key/fingerprint, exact price/version/funding and canonical admission, offline continuation, abandon/admit/late fund/bind/reclaim/unknown commit, legacy cutover no duplicate Job/refund; R03/B02/B03/B05 |
| P3E-ACC-03 | five-state Job, cancel/allocate single winner, exact V1 acceptance+release+rep+anchor obligation, retained proof role/expiry and independent anchor/settlement confirmation; R04/R05/B04/B05/B06 |
| P3E-ACC-04 | private S3 compatibility, one optional immutable attachment and pin/copy/quota/owner/delete races, no execution, report digest separate, crash/retry/quota/retention no GPU hold or fake report, permitted export/hold/restore; S01/S02/R08 |
| P3E-ACC-05 | unique trusted 7d cutoff, scoped roles, OPEN hold and retry/alert, immutable receipt and effective correction once; early resolved vs cutoff settlement with independent anchor; R06/R07/R08/B06 |
| P3E-ACC-06 | role browser complete funding/admit/run/cancel/dispute/receipt/anchor/storage/history, stale/wrong chain/offline/unknown/expired, access/keyboard/error/refresh, legacy and integrated benchmark evidence; R09/R10/R12/R14/U01 |
Test actual PostgreSQL barriers and least-privilege roles (not mocks only), actual SeaweedFS storage when compatible, Anvil E2E and separately authorized Sepolia rehearsal. Include half-open DB and chain time boundaries, on-time candidate before deadline fallback after restart, no anchor for raw invalid/cancel/no accepted receipt, no mandatory dispute filing, independent anchor and settlement confirmation orders, output pending/unavailable while Job terminal. Restore missing admission row -> reconcile/quarantine not blind refund; OPEN hold at day23, no auto-copy protected evidence. Exact SHA/tree/manifest/DDL/roles, reproducible commands/logs, independent reviewers and source/consumer ACK needed.
Keep PERF-736-V1 ADR-007 baseline unchanged (552 Client/147 Worker/37 Admin, 1x/5x and 3 runs per profile/scale). Separate approved 736 funded workload with canonical funded fixture, p95 reads <=2s and successful confirmed-funded request-to-persisted QUEUED <=3s, unexpected 5xx <1%, zero safety violations; 202 not success, no fake DB funding, separate actual end-to-end chain/funding-to-QUEUED measurement. UI polling 2s/5s and storage workload need measured sizing, not added silently to old mix. No benchmark/run/CI performed here.
TV1 ACK IF02/04/05/06/07/08/09/10/12 durable intent/admission/offline, runtime/anchor/settlement/artifact scheduling and integration; TV2 ACK exact locks/schema/identity/role/cutover and attachment/retention/obligations/refund/compare UoW; TV3 ACK SIWE/EIP712, V1/verifier, proof privacy/commitment, scoped adjudication and role/ABI; TV4 ACK price/readiness/versions/FIFO and role projections. TV5 source IF02/06/07 and consumer IF01/03/04/08/09/10/11/12; each actual source/consumer records exact SHA/version, impact and evidence per change-control. No ACK inferred. CONFIRMED_IMPACT Phase1/2 FR-JL-01..06, FR-SR, FR-DP, FR-DB, API §§8/10/12/13, DB/ADR/retention/test and load contracts; preserve normative until explicit synchronization. Early adjudication, scoped reference access, TX alias, funded legacy fencing, new storage/proof/report/API/privacy and D15 exceptions require review. No stakeholder or independent human approval.

## 14. Findings ledger
| Finding | v0.2 response | Still required |
|---|---|---|
| E-P1-01 | exact observed dependency ledger and P2 closure gate, reuse not redesign | accepted dependency/real runtime and exact CI evidence |
| E-P1-02 | three durable Intent decisions separate from chain/Job projections | physical DTO/DDL and atomic proof |
| E-P1-03 | stable replay/fingerprint and serialized abandon | unknown commit and concurrent command tests |
| E-P1-04 | separate deadlines, late funding, durable no-Job and canonical safe refund branches | time/restore/reorg and financial race proof |
| E-P1-05 | one optional immutable attachment, pre-usable-quote pin and durable snapshot | TV2 schema/transfer/cleanup/quota/role proof |
| E-P1-06 | bounded immutable report with distinct integrity digest and durable post-terminal recovery | exact report field/size/retry and no-loss work design |
| E-P1-07 | atomic independent Anchor obligation and owner-authorized retained proof | commitment vectors/field allowlist/D15 access/TTL and recovery |
| E-P1-08 | scoped unique filing/resolution, effective settlement, normative delta and hold | normative sync/DB time/role/eligibility/race proof |
| E-P2-01 | candidate versioned shared-UoW API and error semantics | frozen DTO/status/routes and compatibility tests |
| E-P2-02 | role-safe Client UI/history, stage progress and polling calibration | actual browser/privacy/load evidence |
| E-P2-03 | explicit permitted durable export only, protected evidence not copied, hold/revoke/delete | export classification/allowlist/backup/retention approval |
| E-P2-04 | candidate paths, six packages/18 tasks and acceptance | File13/ACK and tests |
All 12 findings addressed at design level, not technically closed. TV1 accepted Phase3D v0.2 at 27d0d218; 12 Phase3E directions selected at that HEAD. Phase3E v0.2 accepted by TV1 at a9bb4a47; revised UI Design v0.2 pending. No normative docs, code, migration, tests, rebase or deployment. PUB, CODE_AUTHORIZED, RUNTIME_INTEGRATION, DEPLOYMENT and MERGE HOLD. Next file: Phase3 Task Assignment (File13).

## UI Design alignment
TV1 accepted Phase 3E v0.2 and selected UI-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. See [UI Design v0.2](PHASE3_UI_DESIGN.md). This approves visual, UX, frontend architecture and ownership directions, not revised-text acceptance, actual asset/font/dependency licenses, visual reference capture, accessibility conformance, exact API/DTO, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
TV5 uses TV1 shared dark-first primitives and role routes; English Client dashboard, /intents, /jobs and detail, guided one optional immutable attachment/quote/funding, distinct abandon/cancel/refund, stage-based receipt/anchor/dispute/settlement/report, storage and permitted owner proof/export (D15 pending). Wallet UI uses TV3 single shared adapter, /transactions role-scoped; no private data in public Explorer, no fake progress/202 success. Preserve in-memory session/relogin and 2s/5s polling calibration, keyboard/responsive evidence. P3E-02D/03C/04D/05C/06A/B mapping unchanged; exact DTO/route/ACK and implementation evidence pending.

## Task Assignment alignment — canonical task ordering
TV1 accepted UI Design v0.2 and selected TA-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`. See [Task Assignment v0.3](PHASE3_TASK_ASSIGNMENT.md). This approves task/dependency/reviewer-routing/governance directions only, not revised-text acceptance, final specialist contracts, actual stakeholder/human approval, ACK, evidence, merge or code/runtime permission.
[File13 §5](PHASE3_TASK_ASSIGNMENT.md) is the selected 86-node/225-edge graph; task rows above record the same short-ID predecessors and provisional review class, while original contract and runtime conditions remain applicable. A/B/C/D/E map to P3A/P3B/P3C/P3D/P3E. No implicit reverse hard dependency from full integration; any discovered incompatible prerequisite requires recorded graph revision. E02A consumes D03C/B04C/C03A/E04B; E02B canonical projection after A04B; E02C isolated funded handoff before A05B, no full runtime prerequisite. E03A/E03B consume B04E and accepted Phase2 dependencies; E04C report after E03B/E04B with TV2 manifest/obligation and TV1 maintenance; E05B read projection not a second resolver. E02D consumes TV3 C03A shared wallet adapter; E06B actual acceptance after authorized A05D. TV5 reuse Simulator/V1 and no storage/oracle access, exact source/consumer ACK pending. Default one task/branch/PR (or approved coherent group under AC-ADD-01) from accepted main, one primary active implementation PR per owner; no code, branch or merge authorization. Specialist and actual evidence review pending.

## Acceptance Criteria alignment
TV1 accepted Task Assignment v0.3 and selected AC-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`, with additional direction permitting task grouping to optimize time. See [Acceptance Criteria v0.2](PHASE3_ACCEPTANCE_CRITERIA.md). This records TV1 direction and exact previous-text acceptance, not acceptance of revised text, actual test results, specialist/independent/stakeholder approval, ACK, code, runtime, merge or deployment permission.
24 system acceptance groups/30 specialist groups, 67 requirement IDs, 86 logical task IDs/300 task-to-group links, original 225-edge/17-layer graph unchanged. Default one task/branch/PR or separately approved coherent grouping under AC-ADD-01; preserve all member IDs, external dependency order, highest risk/review, tests, owner/ACK, gate/rollback boundaries. 80 delivery PR is a selected planning reference only; no concrete group authorized and actual delivery count not frozen. Structural checks only; all new tests NOT_RUN.
TV5 R03/R04/R05/R06/R08/B02/B04/B06/S01/S02/U01: actual accepted P2 execution/V1, stable funded Intent/admit/abandon/deadlines and recovery, separate receipt/anchor/settlement/report, private artifact and dispute hold, Client real E2E. E04A+B grouping candidate only after external prerequisites; no code or grouping authorization.
See File14 canonical per-task acceptance crosswalk; no mandatory case removed by delivery grouping. Specialist test IDs/fixtures/ACK and evidence pending.

## Release Readiness alignment
TV1 explicitly accepted Acceptance Criteria v0.2 and AC-ADD-01 controlled task grouping and selected RR-D01..12 option A, with no additional requirements, on 2026-12-02 (Asia/Bangkok) at PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`. This records approval of the pinned File14 text and grouping policy, and release-design directions only. Historical record at d55db49d: the revised File15 text and final package had not yet been accepted; see the current FPC ledger in File15.
[Release Readiness v0.2](PHASE3_RELEASE_READINESS.md) defines G-RC1..8/G5 exact accepted RC and G6 target-specific authorization. Phase3 feature-complete and release-ready; Phase4 deploy-only. Preserve 30 FR/37 NFR, 24 system acceptance groups/30 specialist groups, 86 logical task IDs/300 task-to-group links, 30 packages, 225-edge/17-layer DAG, 12 interfaces and 18 architecture decisions. AC-ADD-01 policy accepted; 80-PR scenario selected for planning only, no concrete group authorized. All new tests NOT_RUN. PUB/G3/G4/G5/G6, registry publication, deployment and MERGE HOLD.
TV5 accepted Phase2 execution, actual funded workflow/V1/evidence/anchor/dispute/storage and Client E2E before RC; independent terminal/release during chain/storage outage, exact safe exits and D15 proof/hold. Scoped browser transfer/immutable/report/export and coordinated restore, no blind replay after DB loss. Actual target validation after G5; Phase4 deploy-only, no runtime or code permission.
Prior review/next-file statements in historical ledgers describe their original revisions; latest ledger governs current gates. Specialist contracts, review/ACK and actual evidence pending.

## Current package review status
TV1 explicitly accepted Release Readiness v0.2 at PR #95 @ `90bfee86459ffe28bec76dad821c59800074e448` and selected FPC-D01..06 Option A on 2026-12-02 (Asia/Bangkok), without additional requirements. This authorizes proposal-only remediation and an 80-delivery-PR planning reference, not acceptance of the resulting exact diff, stakeholder acceptance, independent review, actual source/consumer ACK, code, runtime, registry/deployment activation or merge. All 15 original pinned document reviews are recorded; subsequent alignment diff remains subject to TV1 re-review. Current package: DESIGN_REVIEW_ONLY / CODE_HOLD / DO_NOT_MERGE.
Canonical current ledger: [File15](PHASE3_RELEASE_READINESS.md).

## FPR-D01 preservation note
The dispatch oversized-stream 422 exception is an accepted Phase 2 rule (TV1 PR #58, 2026-11-27), not a proposed Phase 3 change. No internal endpoint or retry behavior is newly authorized. File14 records candidate regression evidence; all new tests NOT_RUN.
