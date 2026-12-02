# Foxism Phase 3B — PostgreSQL, Disputes, Financial Persistence and Dual Storage

**Version:** v0.2 / 2026-12-01  
**Package revision:** FPC-D01..06 A remediation (2026-12-02); resulting exact revision pending TV1 re-review. Historical approval labels apply only to pinned texts.
**Owner:** TV2 — database and storage, coordinated by TV1  
**Status:** DRAFT / TV1_P3B_V0.2_APPROVED / CODE_HOLD / DO_NOT_MERGE  
**Evidence:** design only; no DDL applied; all new role, migration, PostgreSQL race, SeaweedFS compatibility, backup/restore and load tests NOT_RUN.  
**Accepted design baseline (unchanged):** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).  
**Reviewed proposal:** PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`, 2026-12-01. TV1 explicitly accepted Phase 3A v0.2 at this HEAD and selected P3B-D01..10 all A; no additional requirements. TV1 accepted revised v0.2 at PR #95 @ 5661791f518fa48a6e3bd4db4e2aa17754418a1c on 2026-12-01; subsequent Phase3C alignment does not approve changed text or independent review.

## 1. Scope and decisions
See [Master](PHASE3_MASTER_ARCHITECTURE.md), [Decisions](PHASE3_DECISION_REGISTER.md), [Interface Contracts](PHASE3_INTERFACE_CONTRACTS.md), [Phase3A](PHASE3A_SYSTEM_INTEGRATION.md), [CR](../../../development/change-requests/CR-P3-BLOCKCHAIN-01.md), [Database Design](../../../design/database-design.md), [Phase2B](../phase2/Phase_2B_v1.3.md) and [oracle restriction](../../decisions/DEC-P2-L2-SOURCE-SYNC-01.md). Preserve the accepted 18-table original design and Phase1/2 contracts until explicit normative sync. TV2 owns persistence, SQL, UoW and grants; TV3 owns ABI/cryptographic/adjudication policy, TV4 price/FIFO/readiness, TV5 Job and artifacts policy, TV1 orchestration. No change to V1, demo-v1, execution deadlines, original 7d/23d or lifetime reputation.

| ID | Selected A | Effect and remaining detail |
|---|---|---|
| P3B-D01 | Complete 18 original tables + 18 proposed additions = 36 candidate business tables | TV2 physical DDL/constraints/indexes and cross-owner review before freeze |
| P3B-D02 | Exact NUMERIC integer token units, opaque IDs and versions, separate new price | No implicit conversion of mock_price_per_hour; bounds and typed ABI pending |
| P3B-D03 | READ COMMITTED, preserve Phase2 lock order and extend in reviewed tiers | Complete global matrix and real PostgreSQL races mandatory |
| P3B-D04 | Four new runtime identity groups and scoped capabilities; prefer verified SECURITY DEFINER | No broad oracle SELECT, exact grants/functions and actual-role proof pending |
| P3B-D05 | Minimal pending obligations and anti-replay tombstones; prepare commitment while evidence retained | Completed financial detail TTL 23d candidate; exact fields/horizon/privacy exception require review |
| P3B-D06 | Private SeaweedFS S3 adapter, quota reserve, immutable finalize, durable-to-temp copy/snapshot, guarded delete saga | Compatibility gate; no silent engine substitution |
| P3B-D07 | 1 GiB durable, 512 MiB temp, 50 MiB/file, URL 5min, reserve 30min, unattached temp 24h calibration; global guard | Actual disk/CPU/IO/backup sizing, counts and release values pending |
| P3B-D08 | Encrypted off-host coordinated DB+object backup; 24h cadence/7d retention/RPO 24h/RTO 4h candidates; restore reconciliation | Rehearsal and CD/retention alignment; no financial recovery guarantee |
| P3B-D09 | Expand -> Verify -> Cutover; additive/no retrocharge/no destructive downgrade; atomic funded-mode guard | Exact migration graph, deployment compatibility and separate activation gate |
| P3B-D10 | Six packages, 17 proposed task PRs, test-first and ACK | Final decomposition File13; no tasks authorized |

## 2. Observed baseline and dependency gate
Source inspection at main@8bb64a23a8cbc5a9dd26d3d4c75d9c28a7e64db5 (tree 5b6b2da9e5eadff54c8402c43293abf5e970e00c) shows linear migration files 0001_phase1b_baseline -> 0002_phase1b_grants -> 0003_phase1b_jobs_guard_update -> 0004_phase1b_jobs_guard_delete -> 0005_listing_d7 -> 0006_phase2b_schema. This is source observation, not a live DB inspection, applied Alembic head or accepted Phase2 closure. 0006 is R1 schema-only for six tables, explicitly no runtime grants or R2 guards. Phase2 R2, real-role ACL/ORM, accepted transaction ports, FIFO/V-OUT/Simulator integration and dependencies in Phase3A remain gates. Do not infer privileges from table existence or assign 0007 in advance. Freeze accepted P2 SHA/tree, graph, actual alembic_version and head, constraints, ACL/default ACL, roles and E2E evidence per P3B-01A before dependent code.

| Original table | Rollout | Relationship / invariant |
|---|---|---|
| users | P1 | seeded identity; one account |
| roles | P1 | static CLIENT/WORKER/ADMIN |
| user_roles | P1 | one role per user |
| workers | P1 | one Worker profile per eligible user |
| worker_public_keys | P1 | historical Ed25519 keys; preserve D-18 two-active-key quiesce |
| gpu_listings | P1 | Worker owns; capacity bounds and ACTIVE/PAUSED |
| jobs | P1 | Client/Listing/Worker snapshot; immutable terminal |
| simulation_references | P1 | one protected immutable reference per Job |
| worker_reputation_aggregates | P1 | lifetime counts, not deleted with Job |
| audit_events | P1 | redacted operational audit, independent 23d |
| execution_attempts | P2 R1 | stable logical attempt per Job |
| allocations | P2 R1 | one allocation, once-only release |
| execution_outbox | P2 R1 | durable dispatch, separate from chain |
| result_inbox | P2 R1 | raw envelope, trusted binding, unbound rejected possible |
| signed_results | P2 R1 | immutable accepted V1 receipt, <=1/Job |
| job_reputation_contributions | P2 R1 | one effective contribution and at most one correction |
| disputes | P3 original | unique Job, eligible receipt, OPEN -> RESOLVED |
| retention_exceptions | P3 original | OPEN evidence hold and alert clocks |

16 tables in migration source, two original tables still to add. 18 original approved designs + 18 proposed additions below = 36 business tables, excluding Alembic bookkeeping; not approved executable physical schema. Complete original two tables and missing composite FK from contribution to dispute before accepting the original 18-table baseline. No unnecessary new physical tables assumed; if a specialist proof requires a different count, return for explicit review.

## 3. Proposed expanded catalog (18 additions)
All fields/constraints below are logical design candidates. TV2 must freeze full DDL, key/FK/unique/check/index/trigger inventory and migration compatibility with TV1/3/4/5.

| No. | Candidate table | Core data / constraints and lifecycle |
|---:|---|---|
| 19 | wallet_bindings | user, chainId, canonical address, version, verified_at, active/revoked; unique active account/chain and active address/chain; stable version fencing on rebind |
| 20 | wallet_challenges | opaque challenge, user/chain/address/domain/purpose, nonce digest, expiry/consumed_at; one consume, bounded expiry |
| 21 | provider_registrations | Worker, opaque reference, registry contract/version, wallet binding snapshot/version, canonical generation/readiness; unique scoped registration identity, DB remains capacity/reputation authority |
| 22 | faucet_claims | stable claim key, owner and eligible wallet version, exact amount, request fingerprint, reserved cap and action; atomic account/wallet/global cap/cooldown (including pending claims), no duplicate mint |
| 23 | admission_control | durable cutover mode/version and decision clock; atomic fence for ALL Job-create paths, legacy retry only for existing retained resource |
| 24 | job_intents | unique scoped request key/fingerprint, opaque escrow/quote ID, immutable signed terms and price/listing/registry/payer/payee binding versions, count/duration, chain expiry and fixed DB deadline, outcome and detachable Job mapping |
| 25 | chain_escrows | chain instance/contract/version/opaque escrow ID unique, exact payer/payee/amount, canonical deposit/bind projection and generation, durable ADMITTED or ABORTED_NO_JOB/consumption marker, terminal financial state; independent of Job purge |
| 26 | chain_checkpoints | chain instance/stream cursor, generation, observed/finalized block/hash, freshness/health; one authoritative finalized cursor per reviewed stream; pending cursor nonauthoritative |
| 27 | chain_blocks | chain instance, block number/hash/parent, canonical/finality context, including empty blocks; bounded history and common-ancestor/reconciliation policy |
| 28 | chain_events | chain/contract/version/blockHash/txHash/logIndex, decoded minimum event fields and observation kind; unique event identity and semantic action link; no raw internal IDs/PII on chain |
| 29 | chain_actions | stable scoped action ID/kind, immutable payload/fingerprint, due/lease owner/version/generation, delivery status; distinct anchor/settlement; independent execution_outbox |
| 30 | chain_signer_lanes | chain instance/signer, durable nonce reservation, one unresolved transaction, fencing/version; exclusive authorized account writer |
| 31 | chain_tx_attempts | action/lane, nonce, protected exact signed bytes/hash before broadcast, replacements and canonical outcome; multiple attempts per action, no private key |
| 32 | settlement_decisions | one immutable effective PAYOUT/REFUND instruction per escrow, amount/recipient/outcome/version and action link; no dependence on anchor confirmation |
| 33 | anchor_obligations | one eligible accepted funded receipt obligation, opaque anchor ID, fixed salt/commitment context and durable preparation/action identity; retained independently of Job when necessary |
| 34 | storage_quotas | owner/purpose and global capacity accounting scope, limit/used/reserved bytes, version; no overquota/negative counters; explicit global and owner lock strategy |
| 35 | storage_objects | owner/purpose, opaque object and reservation ID, staging/final key and immutable version/content digest/actual size, expiry/lifecycle and cleanup tombstone; reservation integrated here |
| 36 | job_artifacts | scoped Job/Object input/output link, role, immutable association and lifecycle; TEMP_JOB copy/snapshot pin and hold coordination |

Chain identity includes reviewed chain instance/deployment identity (especially Anvil reset); contract address/version and opaque IDs distinguish old versions. No token wallet private key, raw oracle, or JWT stored in chain tables. Signed transaction bytes are sensitive, restricted/encrypted per reviewed policy. Pending observations cannot grant admission. Global capacity and faucet cap must have real atomic serialization (candidate shared scope/guard row or reviewed advisory mechanism, no assumed 37th table); TV2/3/1 must prove count, contention and capability boundaries.

### 3.1 Types, price and changes to existing tables
UUID for internal IDs; random 32-byte opaque chain references (candidate encoding File09); canonical 20-byte EVM address or validated normalized hex; checked length for hashes and signatures; TIMESTAMPTZ(6) trusted DB timestamps, separate chain block clock; bounded BIGINT bytes/versions; exact finite NUMERIC integer token amounts, nonnegative with uint256 bounds and positive quote amounts. NUMERIC(78,0) alone may round fractional inputs: reject noninteger/nonfinite before coercion or use unconstrained NUMERIC with exact CHECK and bounded input parser; JSON decimal strings, no float/JS Number, checked multiplication/count/duration. Exact precision and range proof with TV3/4 before DDL.

Add separate priced Listing amount in base units per GPU-second and price/listing version; preserve mock_price_per_hour as legacy display metadata, no guessed conversion or default valid price. Add reviewed legacy/funded discriminator and unique admission linkage to jobs; historical jobs no retrocharge/no fictitious escrow/retro-anchor. Add original composite FK (job_id,corrected_by_dispute_id) to disputes after target exists, validate existing data. Retain terminal immutability and original state vocabulary. Define FK direction so deleting detail cannot cascade to unresolved obligations, replay guard, lifetime aggregate or protected key. Use restrictive links or explicitly detached nullable references only under approved purge; no false success from absent detail. Table/column naming, DDL, migration parent, index and role changes pending.

### 3.2 Logical ERDs (not executable FK declarations)
```mermaid
erDiagram
 USERS ||--|| USER_ROLES : assigned
 ROLES ||--o{ USER_ROLES : defines
 USERS ||--o| WORKERS : profile
 WORKERS ||--o{ WORKER_PUBLIC_KEYS : has
 WORKERS ||--o{ GPU_LISTINGS : owns
 USERS ||--o{ JOBS : submits
 GPU_LISTINGS ||--o{ JOBS : receives
 JOBS ||--|| SIMULATION_REFERENCES : protects
 JOBS ||--o| EXECUTION_ATTEMPTS : executes
 JOBS ||--o| ALLOCATIONS : reserves
 EXECUTION_ATTEMPTS ||--o{ EXECUTION_OUTBOX : dispatches
 JOBS o|--o{ RESULT_INBOX : receives
 JOBS ||--o| SIGNED_RESULTS : accepts
 JOBS ||--o| DISPUTES : challenges
 JOBS ||--o| JOB_REPUTATION_CONTRIBUTIONS : contributes
 WORKERS ||--|| WORKER_REPUTATION_AGGREGATES : accumulates
 DISPUTES ||--o| RETENTION_EXCEPTIONS : holds
```
audit_events independent lifecycle; unbound rejected inbox rows allowed.
```mermaid
erDiagram
 USERS ||--o{ WALLET_BINDINGS : binds
 USERS ||--o{ WALLET_CHALLENGES : verifies
 USERS ||--o{ FAUCET_CLAIMS : claims
 WORKERS ||--o{ PROVIDER_REGISTRATIONS : registers
 USERS ||--o{ JOB_INTENTS : requests
 GPU_LISTINGS ||--o{ JOB_INTENTS : quotes
 CHAIN_ESCROWS ||--o| JOB_INTENTS : references
 JOB_INTENTS o|--o| JOBS : admits
 CHAIN_ESCROWS ||--o| SETTLEMENT_DECISIONS : decides
 CHAIN_ESCROWS ||--o| ANCHOR_OBLIGATIONS : anchors
 SETTLEMENT_DECISIONS o|--o| CHAIN_ACTIONS : delivers
 ANCHOR_OBLIGATIONS o|--o| CHAIN_ACTIONS : delivers
 CHAIN_ACTIONS ||--o{ CHAIN_TX_ATTEMPTS : retries
 CHAIN_SIGNER_LANES ||--o{ CHAIN_TX_ATTEMPTS : serializes
 CHAIN_CHECKPOINTS ||--o{ CHAIN_BLOCKS : observes
 CHAIN_BLOCKS ||--o{ CHAIN_EVENTS : contains
```
Admission_control gates both create paths. Chain actions also serve bind/registry/mint/reclaim reconciliation. Relationships express live business links, not retention-cascading FKs; detach after approved expiry without losing consumption markers.
```mermaid
erDiagram
 USERS ||--o{ STORAGE_QUOTAS : receives
 USERS ||--o{ STORAGE_OBJECTS : owns
 STORAGE_QUOTAS ||--o{ STORAGE_OBJECTS : accounts
 JOBS ||--o{ JOB_ARTIFACTS : includes
 STORAGE_OBJECTS ||--o{ JOB_ARTIFACTS : referenced
```
Global storage scope is not a user. Object bytes remain in SeaweedFS, not large BYTEA in PostgreSQL. Pending pre-admission attachment reservations are owned/scoped by intent; exact link/cleanup proof File11.

## 4. Lock order, UoW and transaction design
READ COMMITTED; short transaction-scoped UoW owns commit; repositories do not commit, no shared concurrent Session. Fresh locked recheck and clock_timestamp after required locks. Preserve Database Design section 11: shared Worker advisory first when required (exclusive rotation), Listing ascending -> Job -> Attempt/Allocation -> Inbox (received_at,id) / Dispute -> Contribution -> Aggregate -> Retention Exception. Unlocked immutable locator reads permitted; all eligibility rechecked under locks. Do not use Job-only locking for dispute/settlement/cleanup if Listing-before-Job required. Never SKIP LOCKED FIFO head. Existing infrastructure-only execution_outbox claim/ACK discipline unchanged.

| Candidate tier | Locks and constraints |
|---|---|
| L0 | admission_control cutover and chain-generation/readiness fences; shared admission fence vs exclusive invalidation/cutover; avoid whole-chain write serialization for every Job |
| L1 | account/active wallet/Provider identity/version guards in stable sorted order; serialize rebind vs quote/admit |
| L2 | original Worker advisory (first where normative required), Listing, Job, evidence, reputation, retention order above |
| L3 | Escrow -> Intent -> Settlement/Anchor obligation; stable PK order, immutable markers |
| L4 | global capacity -> owner/purpose quota -> object manifest -> artifact link; stable PK order, only needed locks |
| L5 | durable action insertion/handoff; no outbox-row claim/ACK followed by domain lock |

Tier diagram is approved direction, not complete executable order: Worker advisory-first exceptions remain binding; if a mixed operation requires it, acquire it before any conflicting row lock per normative design. TV2 must prove global acyclic lock graph including existing operations, implicit FK key-share locks, unique indexes, triggers, constraint validation, missing-row creation and role-emitted ORM SQL. Do not introduce reverse edges from a rebind/Indexer/nonce/cleanup task into earlier domain tiers. Prefer version invalidation over synchronous mass updates. Existing terminal execution must not acquire L0/L1 chain dependencies just to release GPU. If L3/L4/FK/implicit conflicts prevent safe ordering, HOLD and return for review. No exact SQL authorization here.

| Logical operation | Atomic commit / required ordering |
|---|---|
| TX-WALLET-BIND/REBIND | consume challenge and update unique active binding/version, fence old quote via version; no chain RPC or mass Job locks |
| TX-FAUCET-CLAIM | serialize global/account/wallet cap and claim fingerprint, reserve pending amount, durable mint action |
| TX-QUOTE | validated account/Provider/Listing and immutable quote/escrow identity, distinct 30/60min candidate deadlines; sign EIP-712 outside locks then fenced publish |
| TX-CHAIN-PROJECTION | validated contiguous events/projection/checkpoint, generation fence; pending observer separate; no domain Job locks after infrastructure locks |
| TX-SUBMIT funded variant | control/generation/identity fence + Listing + Escrow/Intent + required attachment/quota checks; create one QUEUED Job + reference + admitted mapping in one commit; not pre-reserve GPU |
| TX-ABORT-INTENT | mutually exclusive durable no-Job marker and refund/reconcile obligation; do not assume absent Job means not admitted |
| TX-ALLOCATE | keep Worker advisory/Listing/FIFO Job + allocation/attempt/dispatch outbox atomic |
| TX-CANCEL | Listing -> Job, QUEUED winner; funded refund eligibility durable obligation, no GPU release for unallocated Job |
| TX-FINALIZE / DEADLINE-FALLBACK | original locked recheck/V-OUT/terminal/release/reputation; eligible accepted receipt plus durable anchor obligation in same commit; no chain/storage network |
| TX-OPEN-DISPUTE | Listing -> Job, DB clock after lock, unique OPEN and eligible retained verified evidence |
| TX-RESOLVE-DISPUTE | Listing -> Job -> Dispute -> Contribution -> Aggregate -> Exception when needed; scoped comparison, resolution and single net correction |
| TX-SETTLEMENT-DECISION | same Listing/Job serialization with dispute; effective outcome and immutable decision/outbox; no anchor prerequisite |
| TX-STORAGE-RESERVE | global+owner quota check/reservation, staging object identity/expiry in same commit |
| TX-STORAGE-FINALIZE | locked reservation/version, verified exact immutable final content, consume reservation and account used once |
| TX-STORAGE-DELETE | relevant Listing/Job/Dispute eligibility and quota/object locks in approved order, durable mark then external delete then fenced confirmation/accounting |
| TX-OUTBOX-CLAIM/ACK | chain action-only lease/version CAS; nonce reservation and signed attempt persistence separate reviewed infrastructure UoWs |
| TX-AUDIT-PURGE / unbound inbox purge | original independent TTL rules; no deletion of domain evidence outside guarded path |

For already-admitted retry, read durable result under authorization or start new UoW using accepted lock order; never hold Escrow/Intent then lock Job backward. Admission/abort serialization uses stable identity and version, rechecks current account/role, wallet/Provider, price/listing/readiness, canonical generation/freshness, cutover and DB deadline. Timely bind may finalize after chain expiry, but only admit before fixed DB deadline with all checks. Rebind/abort does not revoke EIP-712 on chain instantly; discover late funding and safely reclaim expired-unbound or refund canonical bound proven no-Job. Unknown commit reconciled before any refund/retry; no blind bound timeout.

One unresolved signer transaction per chain/signer; protected exact signed bytes/hash persisted before broadcast, nonce ownership/fencing, stable business action ID across retries/replacement. Chain event/projection/checkpoint atomic and finalized/pending separation; DB fence serializes detected invalidation, not external chain finality. Maintain deep-reorg financial quarantine and no terminal rollback. On 40P01/40001 known rollback retry entire UoW with same IDs and bounded budget; unique conflicts check fingerprint/identity, not blind insert. Timeout/connection loss/cancel during commit may be unknown, reconcile durable outcome. No network under domain locks, no cross-system atomicity.

### 4.1 Mandatory lock/race proof
TV2 builds per-operation matrix listing explicit/implicit locks, isolation, owner, CAS/uniqueness, ordering/timeout/retry and unknown-outcome handling, source/consumer ACK. Test with controlled barriers/multi-session PostgreSQL, not timing sleeps alone: wallet/Provider rebind vs admit; cutover vs legacy/funded submit; generation invalidation vs admit; admit vs abort and stale signed quote funding; pause/edit vs admit; cancel vs allocate; receipt vs fallback; open dispute vs settlement cutoff; resolve vs purge/second correction; object attach/copy/finalize vs delete/hold/quota; staging overwrite and orphan sweep; duplicate mint/cap; lease takeover vs stale writer, nonce replacement and unknown commit. Existing Phase2 races remain mandatory.

## 5. Real-role capability model
Existing logins gpm_api_app/gpm_manager_app inherit gpm_api_rw/gpm_manager_rw; do not conflate application ADMIN with database owner. Simulator has no DB credential/path/network. Migration owner separate; no runtime SUPERUSER/CREATEDB/CREATEROLE/REPLICATION/BYPASSRLS, DDL/TRUNCATE/blanket DELETE/REFERENCES/TRIGGER, or broad sensitive SELECT. Revoke unauthorized PUBLIC/default ACL and review inherited grants. No shared credentials merely because same backend image.

| Candidate runtime identity | Allowed scoped work | Exclusions |
|---|---|---|
| gpm_api_app | existing authenticated API commands, authorized quote/challenge/read models, legacy retry policy | no raw protected oracle SELECT, no funding bypass or signer |
| gpm_manager_app | existing execution transactions, eligible accepted evidence/anchor-obligation handoff | no protected reference SELECT, chain RPC/signing dependency or broad new financial authority |
| gpm_chain_app | chain journal/projection/action/nonce/reconcile under bounded capabilities | no TX-SUBMIT, raw oracle/receipt-wide SELECT or arbitrary payment |
| gpm_admission_app | durable authorized intent + scoped funded submit/abort/reference creation | no reused JWT, relayer key or general oracle SELECT |
| gpm_adjudicator_app | scoped eligible dispute compare and resolve/correction | no direct full oracle table SELECT or arbitrary settlement signing |
| gpm_maintenance_app | scoped settlement eligibility, accepted-evidence anchor prep, retention/storage cleanup | no oracle, signer, unrestricted reads/deletes or cross-tenant access |

Four new groups of runtime identities selected, not necessarily exactly four credential strings; split maintenance into narrowly scoped operation-specific credentials/pools where needed. Do not grant combined unrestricted privileges. Preferred SECURITY DEFINER capability only after review: dedicated NOLOGIN owner with minimal privileges, schema-qualified objects and fixed trusted search_path (pg_temp last where applicable), revoke PUBLIC EXECUTE in same transaction as function creation, grant EXECUTE only designated role, validate eligibility/locked current identity/authorization internally, bounded result and no arbitrary SQL/dynamic caller-controlled path. Review trust assumption that trusted service can choose eligible work; do not claim column grants create row isolation. Adjudicator returns only necessary comparison/result; original protected reference not exposed to Client/Worker/Admin/Simulator/Manager/Gateway/Maintenance. Actual grants, function owner and ORM RETURNING/trigger behavior tested using real session_user/current_user and positive/negative SQLSTATE. No new grants until reviewed R2/Phase3 migrations and explicit gate.

P3A calibration: Gateway 4 active/8 pending/4 connections; Admission 2/4/2; Adjudicator 2/2/2; Maintenance 2/4/2; total 10 active/18 pending/10 connections at one replica each. Split credential pools within these budgets, no unchecked overflow; include API/Manager/all replicas/migration/monitoring/reserve and SQL/RPC timeout proof. Counts do not establish 736-VU capacity. Real role/DDL tests in disposable PostgreSQL16 cluster, never shared persistent database or rotating shared passwords without safe restoration.

## 6. Dispute, reputation and retention
TX-OPEN-DISPUTE uses baseline name (TX-FILE-DISPUTE alias only), Listing then Job, trusted DB clock after locks, owner/terminal/accepted retained receipt, unique dispute; terminal_at <= decision_at < terminal_at+604800s. Scoped automatic comparison immutable signed evidence vs protected reference; UPHELD mismatch, REJECTED match, no fabricated resolution. TX-RESOLVE-DISPUTE commits effective contribution correction/version and lifetime aggregate delta once; never modify V1 receipt. UPHELD alone does not determine refund, use effective classification. Eligible accepted receipt waits cutoff with no OPEN or unique timely resolved dispute; OPEN blocks at any age. Settlement eligibility and decision/outbox independent of anchor; cancel/no receipt/durable abort separate refund policy.

Ordinary detailed Job history terminal+23*24h, active Job not expired, accepted receipt/reference/resolved dispute/contribution and dependent artifacts subject to coordinated purge; audit TTL 23d from created_at; preserve key metadata while retained evidence references it; lifetime aggregate unaffected. At expiry OPEN dispute holds evidence until RESOLVED, no hard maximum; missing exception marker repaired, WARNING within 1h of exception detection, CRITICAL at detected_at+24h if still OPEN, durable adjudication retry every 15min healthy (disputes.next_retry_at sole due clock), purge expired eligible detail within 1h after resolution under healthy conditions. Do not start CRITICAL clock at filing; preserve original NFR-D08. No artificial resolution to delete data.

### 6.1 D15 field/lifecycle inventory (candidate, stakeholder review required)
| Record class | Keep and remove |
|---|---|
| Detailed Job and evidence | original 23d/OPEN-hold rules; no indefinite extension due to chain outage |
| Pending financial action/escrow | minimal scoped opaque ID, chain instance/contract/version, immutable amount/payer/payee and decision, action fingerprint, generation, nonce/tx recovery/lease info until obligations resolved; authorized only |
| Anchor preparation/retry | accepted terminal commit durable obligation, fixed salt/encoding context and minimal commitment/action; prepare local hash while evidence retained, prefer same-commit preparation when feasible; if delayed, prove durable completion before purge; no raw receipt/oracle kept forever |
| Completed chain detail | 23d from confirmed reconciled completion calibration candidate, subject to no unresolved dependency/reorg; prune signed tx bytes, events/history/linkage only under reviewed safe horizon |
| Anti-replay tombstone | opaque consumed escrow/action identity, contract version and terminal/admission marker needed to prevent re-admission or duplicate action; retain while old version/quote/escrow can still be reused or replay/recovery possible; exact minimization and retirement proof required |
| Wallet challenge / intent / faucet | expire consumed/abandoned records per reviewed proof of replay, late funding, cap and unresolved obligation; do not remove identity required for outstanding quote/refund |
| Public chain metadata | may persist/link wallets, amounts, times and opaque IDs; no claim of erasure/anonymity; no raw receipt, Job ID or PII |

No blanket indefinite financial detail; 23d completed detail TTL does NOT permit deleting outstanding obligations or minimal anti-replay markers. Define field-level ACL, salt/linkage/confirmation horizon, checkpoint/block compaction and old deployment retirement, and prove no reuse after detail purge/restoration. If commitment preparation misses retention deadline, alert/hold affected release and follow reviewed recovery policy; never fabricate commitment or silently extend full detailed retention. Exact D15 privacy exception, retention schedule, backup expiry and proof availability require stakeholder/TV2/3/1 review and normative sync before code. On-chain record alone is not proof of retained receipt content or execution correctness.

## 7. SeaweedFS private S3 and storage saga
Selected via D07 compatibility gate, no public bucket/IPFS, no automatic engine substitution. Pin version/image/license/SDK after evidence: private credentials and namespace isolation, actual PUT/GET/HEAD/copy/delete/version/conditional behavior, digest of actual bytes (do not assume ETag is SHA256), supported presigned method/expiry/headers, bounded transfer and oversized body handling, immutable final object/version, staging overwrite race, exact version deletion and old versions/orphans, restart persistence and coordinated restore. If selected S3 feature unsupported, use reviewed adapter alternative (e.g. backend streaming/unique immutable final key) or return D07, not silently relax constraints. No need to build distributed cluster for MVP.

| Purpose | Owner / lifecycle |
|---|---|
| TEMP_JOB | private Client/Job artifacts; terminal+23d or OPEN hold, live intent/Job pin, bounded unattached/staging expiry; input/output synthetic metadata only |
| DURABLE_USER | private Client managed files, quota, explicit owner delete; no automatic transfer of protected evidence |

Lifecycle candidate RESERVED -> STAGING -> VERIFYING -> AVAILABLE (immutable identity) -> DELETE_PENDING -> DELETED. Errors remain durable retriable, no false deletion. Reserve global+owner quota before write. Use server-selected unique staging key and scoped upload token/URL; enforce byte limits with supported S3 policy or bounded backend streaming. Verify actual final bytes/size/digest and immutable content version, not mutable staging key still writable by prior URL. Copy to protected final key or verified immutable object version; finalize locks reservation/version, ownership and accounting, consume reservation once. Crash between upload/copy/manifest must reconcile exact object and version; cleanup tracks partial objects and old versions. No external transfer inside DB UoW. Private short-lived presigned URL is a capability until expiry; cannot guarantee instant revocation or recall bytes; when immediate authorization needed, backend bounded streaming/proxy with per-access ACL. Do not issue new URLs for deleted/restricted objects.

DURABLE_USER -> TEMP_JOB attachment: explicit authorized snapshot/copy before funded admission where required, separately counted temporary quota and global physical reservation, immutable destination verified and pinned by live intent/Job. Owner deletion of durable original cannot delete the job snapshot. Source read/copy vs deletion serialized via durable pin/reservation or reviewed state machine, do not hold DB locks across copy. Abort/orphan cleanup releases temporary copy only when no live intent/Job/hold. User copy to durable is explicit and authorized, never protected evidence auto-copy. Simulator remains exactly demo-v1; no file execution, no claim receipt digest covers attachment automatically. Synthetic output bounded and retriable; storage outage does not block terminal GPU release; expose pending/failed artifact without inventing output.

Deletion: under approved domain and storage lock order recheck terminal/expiry/hold and live references; mark eligible, stop new access, persist minimal exact-version delete obligation before detaching/purging Job detail; external idempotent delete then verify/confirm exact version(s) gone and finalize accounting once. OPEN dispute prevents irreversible deletion, even if hold marker missing. Serialize attachment, pin and delete eligibility; no new hold/attach can reference already-marked unsafe object. Existing presigned capabilities and backup copies limitations disclosed. Physical delete failure remains pending with bounded retry/alert, not reported erased; account actual retained bytes until verified deletion. Original PostgreSQL detail purge and external artifact deletion are coordinated saga, not atomic cross-system deletion; explicit normative NFR-D03 delta required. Separate operational audit/unbound inbox retention unchanged.

### 7.1 Selected calibration and global capacity
| Candidate | Value |
|---|---:|
| DURABLE_USER quota per Client | 1 GiB (1073741824 bytes) |
| TEMP_JOB quota per Client | 512 MiB (536870912 bytes) |
| Max file | 50 MiB (52428800 bytes) |
| Presigned URL TTL | 5 min |
| Upload reservation TTL | 30 min |
| Unattached temporary object TTL | 24h |

used + reserved + requested <= limit checked atomically with bounded positive integer bytes; account failed/expired reservation and deletion exactly once. Unattached TTL only when no active intent/job/hold/copy or in-flight authorized reservation; cleanup must verify pin/expiry and actual physical bytes, not just elapsed time. Global capacity guard must account staging, immutable copy/old versions, delete-pending/orphans, synthetic outputs, concurrent uploads and operational headroom, separately from logical user quota. Avoid unbounded zero-size object count and per-user transfer count; exact file count, transfer limit, global byte cap and reserve thresholds pending sizing. For 552 benchmark Client VUs using both full quotas, 828 GiB logical capacity (before overhead/backups), not existing server capacity. Preserve held evidence and running Job release during exhaustion; reject new affected writes/admission safely, never delete OPEN evidence to make room. Verify real concurrent quota/physical cap reservations, reconciled counters, bounded orphan lifetime. All numbers calibration candidates, not release guarantees.

## 8. Migration, cutover and restore
Expand -> Verify -> Cutover. Do not freeze revision names or parent until accepted P2 graph and actual target head/roles checked. Expand original two tables and FK, additive reviewed new schema/capabilities by bounded tasks; explicit schema-only/grant/guard stages as appropriate. Verify single head, upgrade from accepted P2 and fresh install, schema/constraints/ACL/trigger/default ACL, real emitted SQL, tests under isolated DB, version compatibility and backups. Backfill only evidence-based legacy discriminator, no invented token price/funding/escrow/anchor. No destructive downgrade of populated financial/evidence tables. Rollback application only to schema-compatible artifact and safe funded-mode guard; forward repair or approved restore, never undo finalized chain history.

Atomic cutover: durable admission_control fence checked by EVERY creation path including old endpoints/processes, not frontend or an in-memory config. DB-level guard/capability must block old/unaware writers (review exact grants/trigger/function, compatible version drain), distinguish identical retained retry returning existing Job vs creating new Job, serialize cutover vs old/funded submit under reviewed lock order. All new release-mode Jobs funded, no admin/service bypass. Legacy queued/running/completed unaffected, no retrocharge. Enable only after dependency/ACK/independent approvals, reconciliation, exact RC and separate runtime gate; schema expand itself never activates financial operations.

### 8.1 Backup and restore calibration (D08)
Encrypted off-host DB + object backup, 24h cadence, rolling 7d retention, RPO <=24h / RTO <=4h candidates for rehearsal, not financial recovery guarantee or SLA. Align existing DEVOPS-05/#97 with Phase3 expanded storage, exact manifests, coordinated consistency boundary (quiesce writes or reviewed snapshot/version manifest with journal), verify backup integrity, protected key custody and restoration access. Do not assume two independently timed snapshots consistent. Preserve required OPEN evidence and restore TTL handling; backup can contain expired detail until approved expiry, not promise instant erasure. No sensitive plaintext in artifact/logs. Exact storage sizing, backup volume, key mgmt and RPO/RTO evidence File15.

Restore isolated first; disable new admission, signer send, automatic refund and destructive cleanup until validated. Verify schema/roles, chain instance/ABI manifest, actual object versions and evidence holds, current canonical events/state, pending obligations/old versions, signer nonce/attempt hashes and consumed escrow markers; rebuild projections with generation fencing. A restore can lose committed off-chain admission/terminal/dispute/decision not recoverable from chain. Missing rows are NOT proof of no Job, no payment or no dispute. RPO candidate does not authorize duplicate/contradictory effects. Quarantine all potentially affected escrows/lanes/objects and protect potentially held evidence; only resume those with durable proof and reviewed operator reconciliation; unresolved uncertainty keeps affected runtime HOLD (may require broad shutdown if scope unknown). Do not reissue a different nonce/action or delete based on stale backup. Demonstrate restart with intact DB separately from disaster restore; no unconditional recovery claim under DB loss.

## 9. Six packages and 17 bounded task PRs
| Package | Objective | Consumers |
|---|---|---|
| P3B-01 | Accepted baseline, original disputes/retention schema, grants/guards | all |
| P3B-02 | Dispute filing and scoped adjudication | TV3/5/1 |
| P3B-03 | Reputation correction and retention | TV1/3/4/5 |
| P3B-04 | Wallet/Provider/intent/escrow, chain persistence, admission and independent settlement/anchor | TV1/3/4/5 |
| P3B-05 | SeaweedFS compatibility, quota/manifests and artifact lifecycle | TV1/5 |
| P3B-06 | Integrated cleanup/restore and real-role/race acceptance | all |

| Task | Proposed branch | Dependencies and bounded result |
|---|---|---|
| P3B-01A | docs/p3b-01-baseline-evidence | accepted P2 graph, role and execution evidence; docs only; File13 hard predecessors: none; review L0 |
| P3B-01B | feat/p3b-01b-dispute-schema | 01A; original two tables + reviewed correction FK; File13 hard predecessors: B01A; review L2 |
| P3B-01C | feat/p3b-01c-dispute-grants-guards | 01B + TV3 ACL; real-role protection; File13 hard predecessors: B01B; review L2 |
| P3B-02A | feat/p3b-02a-open-dispute-tx | 01C + TV5 policy; unique trusted-time filing; File13 hard predecessors: B01C; review L2 |
| P3B-03A | feat/p3b-03a-reputation-correction | 01C + TV3/4/5; atomic correction component, isolated before resolve activation; File13 hard predecessors: B01C; review L2 |
| P3B-02B | feat/p3b-02b-scoped-adjudication | 02A/03A + TV3 compare capability; resolution UoW; File13 hard predecessors: B02A, B03A, C04A; review L2 |
| P3B-03B | feat/p3b-03b-retention-policy | 02B/03A; original hold/purge and lifetime counts; expanded cleanup activation later; File13 hard predecessors: B02B, B03A; review L2 |
| P3B-04A | feat/p3b-04a-wallet-provider-db | IF01/11 + TV3; binding/challenge/registry/faucet schema and versioned persistence; faucet delivery waits 04D; File13 hard predecessors: B01A, C01A; review L3 |
| P3B-04B | feat/p3b-04b-chain-projection-schema | 04A + TV1/3; chain instance/checkpoint/blocks/events/escrow projection and generation; File13 hard predecessors: B04A, C01A; review L3 |
| P3B-04D | feat/p3b-04d-action-nonce-persistence | 04B + IF05; chain_actions/lanes/attempts, signed-before-send persistence, gated consumers; File13 hard predecessors: B04B; review L3 |
| P3B-05A | test/p3b-05a-seaweedfs-compatibility | D07 and separately authorized test-only gate; pinned actual S3 evidence; File13 hard predecessors: none; review L1* |
| P3B-05B | feat/p3b-05b-storage-quota-manifest | 05A; global/owner reserve and immutable manifest; File13 hard predecessors: B05A; review L3 |
| P3B-05C | feat/p3b-05c-artifact-lifecycle | 05B + IF09/TV5; copy/pin/association/delete port; File13 hard predecessors: B05B; review L2 |
| P3B-04C | feat/p3b-04c-funded-admission-tx | 04A/B/D,05C + TV1/4/5; admission_control/job_intents/price/version mapping and atomic funded/abort/cutover contract; isolated, no activation; File13 hard predecessors: B04A, B04B, B04D, B05C, D03A; review L3 |
| P3B-04E | feat/p3b-04e-settlement-anchor-db | 02B/03A/04C/D; obligations/decisions and atomic terminal/refund handoffs; File13 hard predecessors: B02B, B03A, B04C, B04D, C03C; review L3 |
| P3B-06A | feat/p3b-06a-cleanup-restore | 03B/04E/05C; cross-system guarded purge, tombstones and restore reconciliation; File13 hard predecessors: B03B, B04E, B05C; review L2 |
| P3B-06B | test/p3b-06b-db-role-race-acceptance | all accepted slices and TV1/3/4/5 test contracts; integrated real-role/race proof; File13 hard predecessors: A05D, B06A, C04C, D03C, E02C, E03A, E04C; review L1* |

Order is dependency-based, not suffix alphabetical. Clarifying safety sequencing: 04A persistence may be schema/port only until 04D durable mint/action handoff; 03B cannot activate expanded purge before 04E/06A protect obligations; 04C funded create and cutover stay disabled until 04E and integrated gates. 05A may run independent of P2 once its own scope/approval is available. Avoid circular TV1/TV2 dependency: TV2 port tests use accepted typed contracts and real disposable PostgreSQL with independent harnesses; full runtime integration/load evidence later after TV1/3/4/5 composition. Each PR test-first, default one task/branch/PR (or approved coherent group under AC-ADD-01) from verified accepted main after explicit gate, source/consumer ACK and required independent reviews; File13 finalizes. No branches/tasks/code authorized here.

## 10. Acceptance and cross-owner ACK
All NOT_RUN, exact fixture, test ID, reviewed SHA/tree, migration head, SQL/role/SQLSTATE, versions and CI links required.
| Acceptance | Evidence required |
|---|---|
| P3B-ACC-01 | accepted original schema + 18 candidate additions with DDL/count/graph review, migration compatibility, real role ACL and no broad oracle SELECT; R01/R10/R12 |
| P3B-ACC-02 | Listing-before-Job trusted clock, half-open 7d, scoped comparison, immutable receipt and atomic once-only correction; R06/R07/B06 |
| P3B-ACC-03 | exact 23d/OPEN hold, detection-based alert clocks and retry, independent audit/lifetime counts, minimal obligations/tombstone and purge proof; R07/R08/B04/B06 |
| P3B-ACC-04 | integer validation, rebind/admit/abort/cutover, canonical projection/nonce/lease/action and unknown commit; EIP-712/registry/faucet exact typed handoffs; B01/B02/B03/B05 |
| P3B-ACC-05 | pinned actual SeaweedFS compatibility, immutable final bytes, staging/copy/delete/hold race, quota/global cap/ACL, restart and orphan cleanup; S01/S02 |
| P3B-ACC-06 | additive upgrade/fresh/legacy no retrocharge, no destructive downgrade, backup/restore reconciliation including lost off-chain record and no blind refund, real PostgreSQL multi-session races and load-capacity evidence; R10/R11/R12/R14/B05/S02 |

TV1 ACK: nonce/action/checkpoint/fencing/leases, bounded UoW and storage/restore integration; TV3 ACK: exact ABI/amount/EOA/faucet/commitment/signer/scoped adjudication and grants; TV4 ACK: price/version/readiness, Listing/FIFO/aggregate locks; TV5 ACK: funded submit/cancel/finalize/open dispute, attachment/manifest and retention. Record per interface source/each consumer actual names, reviewed SHA/version, affected normative IDs and evidence/action. All PENDING; CONFIRMED_IMPACT to Phase1/2 DB/API/Manager/Simulator and DevOps; L3 stakeholder acceptance, normative sync and independent L2/L3 reviews remain separate.

## 11. Findings ledger
| Finding | v0.2 response | Still required |
|---|---|---|
| B-P1-01 | original 18 + 18 new catalog, types and logical ERDs | physical DDL/FK/index/constraints and count review |
| B-P1-02 | observed R1-only and accepted P2 dependency closure | R2 grants/guards, actual migrations and execution evidence |
| B-P1-03 | baseline lock discipline, proposed L0-L5, UoW and race matrix | complete implicit/explicit lock proof and PostgreSQL tests |
| B-P1-04 | four identity groups, scoped SECURITY DEFINER candidate and exclusions | exact owner/function/grants and real-role proof |
| B-P1-05 | D15 field classes, pending obligation/tombstone independent of purge | exact field inventory/horizon and stakeholder exception |
| B-P1-06 | durable signed attempt/nonce/action and atomic finalized projection | actual ABI/schema/reorg/unknown recovery proof |
| B-P1-07 | pinned SeaweedFS compatibility and fail-closed gate | actual SDK/version/license/transfer/restore tests |
| B-P1-08 | quota/global guard, immutable copy, hold/delete saga | physical cap/lock/state/transfer proof |
| B-P1-09 | additive cutover and guarded restore, missing record not proof | migration/DB guard/restore evidence and RC gate |
| B-P2-01 | quota/TTL/backup calibration and capacity illustration | measured sizing and release parameters |
| B-P2-02 | Listing-before-Job and detection-based warning/critical clock | normative-aligned transaction tests |
| B-P2-03 | six packages/17 tasks and six acceptance groups | final assignment/test IDs and actual evidence |

All 12 findings addressed at design level, not technically closed. TV1 accepted Phase3A v0.2 at 5f4ac462; 10 Phase3B directions selected at that HEAD. Phase3B v0.2 accepted by TV1 at 5661791f; revised Phase3C v0.2 pending. No normative docs modified, no rebase, no stakeholder approval or ACK inferred, no implementation or execution. PUB, CODE_AUTHORIZED, RUNTIME_INTEGRATION, DEPLOYMENT and MERGE HOLD. Next file: Phase3D Marketplace & Resource.

## Phase 3C alignment
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
TV2 exact uint256 NUMERIC bounds, FXTC 18-decimal and supply/faucet candidate values, account/wallet/global reservations incl pending and epoch/expiry reconciliation; enforce per-chain cap across token reuse, do not infer account cooldown from contract. Persist typed quote providerRef/providerVersion/deploymentId and immutable token/registry manifest; canonical fund/bind version then locked admission recheck. SIWE exact server challenge + >=128-bit nonce, 5min candidate. Independent random anchorId not escrowId; persist stable salt/commitment/action before evidence purge, no public mapping, exact D15 allowlist/TTL pending. Immutable decision uses effective classification (UPHELD alone not refund), raw invalid receipt does not cause terminal. Preserve 36-table candidate count; any additional physical cap/claim/role schema needs review. Final DDL/SQL/ACL not approved.

## Phase 3D alignment
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
TV2 supplies exact nullable FXTC base-unit price (no mock conversion), commercial listing_version and price_version, increment atomically only actual applicable changes; pause/resume changes invalidate old quote, allocate/release/no-op/legacy mock-only edits do not bump. Legacy version init/restore ABA and v2 optimistic expected version proof; all compatible v1 writers use same UoW, incompatible old writers fenced. Existing Listing-before-Job and Worker advisory-first preserve total/allocated/largest queued and hardware guards; count <= total for admission, enqueue_seq assigned under Listing lock only at commit. No extra table approved beyond 36 candidate, rotating cursor progress hint. Role-safe SQL/filter/keyset indexes, owner read model and public aggregate count/freshness/zero-vs-unknown, no public private data. Exact DDL/SQL/lock graph/role and query proof pending.

## Phase 3E alignment
TV1 accepted Phase 3D v0.2 and selected P3E-D01..12 option A on 2026-12-01 at PR #95 @ `27d0d218ac30fc056efaa179cd087b2d7fb17c53`. See [Phase 3E v0.2](PHASE3E_JOBS_WORKER.md). This approves Client workflow, execution reuse, durable decisions, storage/report/proof/dispute and API/task directions including calibration candidates, not final DTO/DDL/SQL/encoding/retention/access policy, implementation evidence, stakeholder or independent human approval, cross-owner ACK, code, runtime activation or merge.
TV2 job_intents logical PENDING/ADMITTED/ABORTED_NO_JOB with stable key/fingerprint (incl immutable attachment), serialized owner abandon/admit/signature publication; canonical late fund/reclaim/refund and unknown commit, durable anti-reuse after purge. At most one optional TEMP_JOB immutable manifest/pin before usable quote; durable-to-temp copy reservation, stable retry no duplicate quota, pin transfer in funded TX-SUBMIT or guarded cleanup after durable abort. QUEUED TX-CANCEL shared repeat409, atomic refund obligation or durable decision work. Accepted terminal atomic anchor and durable report preparation context, no S3/remote I/O or quota gate on GPU release; report distinct integrity and retry/expiry without resurrecting purged detail. Explicit permitted input/report export only, no protected evidence auto-copy, D15 exact field/redaction/access/TTL pending; owner proof package only retained authorized evidence. Keep 36-table candidate; exact report work/pin/UoW via existing ports or reviewed schema change, no implied extra table. Scoped dispute and trusted cutoff/OPEN hold/early resolution normative delta pending, real-role lock/restore tests required.

## UI Design alignment
TV1 accepted Phase 3E v0.2 and selected UI-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. See [UI Design v0.2](PHASE3_UI_DESIGN.md). This approves visual, UX, frontend architecture and ownership directions, not revised-text acceptance, actual asset/font/dependency licenses, visual reference capture, accessibility conformance, exact API/DTO, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
TV2 supplies role-scoped bounded SQL/pagination/read model and source freshness for approved candidate UI routes (not new backend endpoints by route count). Storage UI shows actual configured quota/used/reserved/immutable version/pin/hold/delete confirmation, separate report digest and approved export; no frontend authority, private proof/report D15 policy before access. Public aggregate/Explorer allowlist, no personal mapping joins; Admin read-only sanitized data/hold diagnostics, no raw oracle/private files. Unknown vs zero and retained vs lifetime counts distinguished; exact DTO/ACL/query/retention/privacy/ACK pending, no schema additions.

## Task Assignment alignment — canonical task ordering
TV1 accepted UI Design v0.2 and selected TA-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`. See [Task Assignment v0.3](PHASE3_TASK_ASSIGNMENT.md). This approves task/dependency/reviewer-routing/governance directions only, not revised-text acceptance, final specialist contracts, actual stakeholder/human approval, ACK, evidence, merge or code/runtime permission.
[File13 §5](PHASE3_TASK_ASSIGNMENT.md) is the selected 86-node/225-edge graph; task rows above record the same short-ID predecessors and provisional review class, while original contract and runtime conditions remain applicable. A/B/C/D/E map to P3A/P3B/P3C/P3D/P3E. No implicit reverse hard dependency from full integration; any discovered incompatible prerequisite requires recorded graph revision. TV2 one serialized migration lane even where DAG-independent; reconcile current Alembic parent and accepted P2 schema, no competing heads. B04C consumes D03A pure pricing and B04A/B/D/05C, D02B uses B04C persistence not reverse. C04A after B01C then B02B resolution; B04E durable terminal/refund/settlement/anchor/report descriptor, E03B/04C consumes. TV2 owns role SQL/read ports B03A/B04A/B/C/E/B05B/C/B06A; no second transaction/store engine. B06A guarded cleanup/restore before A05C; B06B real-role integration after separately authorized A05D. Default one task/branch/PR (or approved coherent group under AC-ADD-01) from accepted main, one primary active implementation PR per owner; no code, branch or merge authorization. Specialist and actual evidence review pending.

## Acceptance Criteria alignment
TV1 accepted Task Assignment v0.3 and selected AC-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`, with additional direction permitting task grouping to optimize time. See [Acceptance Criteria v0.2](PHASE3_ACCEPTANCE_CRITERIA.md). This records TV1 direction and exact previous-text acceptance, not acceptance of revised text, actual test results, specialist/independent/stakeholder approval, ACK, code, runtime, merge or deployment permission.
24 system acceptance groups/30 specialist groups, 67 requirement IDs, 86 logical task IDs/300 task-to-group links, original 225-edge/17-layer graph unchanged. Default one task/branch/PR or separately approved coherent grouping under AC-ADD-01; preserve all member IDs, external dependency order, highest risk/review, tests, owner/ACK, gate/rollback boundaries. 80 delivery PR is a selected planning reference only; no concrete group authorized and actual delivery count not frozen. Structural checks only; all new tests NOT_RUN.
TV2 R02/R06/R07/R08/R12/B01/B02/B05/B06/S01/S02: actual PostgreSQL16 roles/ACL/SECURITY DEFINER, both commit orders and global lock graph incl implicit FK/unique/trigger, unknown commit, lifetime deltas, hold/delete, storage compatibility as separate gate, coordinated restore/quarantine. Single migration lane survives grouping; no group bypass of accepted migration/compatibility checkpoints.
See File14 canonical per-task acceptance crosswalk; no mandatory case removed by delivery grouping. Specialist test IDs/fixtures/ACK and evidence pending.

## Release Readiness alignment
TV1 explicitly accepted Acceptance Criteria v0.2 and AC-ADD-01 controlled task grouping and selected RR-D01..12 option A, with no additional requirements, on 2026-12-02 (Asia/Bangkok) at PR #95 @ `d55db49d7f3ed1c920fdf20ac4dd73c4c4c5af8d`. This records approval of the pinned File14 text and grouping policy, and release-design directions only. Historical record at d55db49d: the revised File15 text and final package had not yet been accepted; see the current FPC ledger in File15.
[Release Readiness v0.2](PHASE3_RELEASE_READINESS.md) defines G-RC1..8/G5 exact accepted RC and G6 target-specific authorization. Phase3 feature-complete and release-ready; Phase4 deploy-only. Preserve 30 FR/37 NFR, 24 system acceptance groups/30 specialist groups, 86 logical task IDs/300 task-to-group links, 30 packages, 225-edge/17-layer DAG, 12 interfaces and 18 architecture decisions. AC-ADD-01 policy accepted; 80-PR scenario selected for planning only, no concrete group authorized. All new tests NOT_RUN. PUB/G3/G4/G5/G6, registry publication, deployment and MERGE HOLD.
TV2 B05A mandatory independent storage compatibility even if grouping, TV2 one migration lane; actual 36-table candidate not finalized. One-shot owner migration with preflight/backup/real-role/compatibility, expand/verify/atomic funded cutover, no destructive downgrade/volume deletion or legacy bypass. Exact DB+object coordinated encrypted off-host backups 24h cadence/7d/RPO24h/RTO4h candidates, actual restore each RC and relevant recovery change, D15 held-evidence and canonical action/nonce/consumed escrow quarantine. Host lock and separate restore authority, no loss guarantee.
Prior review/next-file statements in historical ledgers describe their original revisions; latest ledger governs current gates. Specialist contracts, review/ACK and actual evidence pending.

## FPC-P1-02/05/06 — exact DB oracles
Phase 2 D-01 Option C retained-ID duplicate probe compares SHA-256 plus trusted Job/Attempt binding; preserve immutable raw evidence, no API raw-evidence SELECT for deduplication. Reconcile current Listing SKIP LOCKED allowance in Database Design with strict FIFO Listing/head locks before affected G3; no bypass, preserve independent Outbox claim allowance. TV2/TV4 complete real SQL lock graph including implicit FK/constraint/index locks and exact grants. Retention exception clock durable detected_at: WARNING by +1h; CRITICAL at +24h if unresolved, healthy retry <=15min, expired cleanup <=1h after resolution. Not dispute filing time. D15 exact fields/backup/purge/minimum anchor preparation/scoped oracle remain specialist approval obligations.

## Current package review status
TV1 explicitly accepted Release Readiness v0.2 at PR #95 @ `90bfee86459ffe28bec76dad821c59800074e448` and selected FPC-D01..06 Option A on 2026-12-02 (Asia/Bangkok), without additional requirements. This authorizes proposal-only remediation and an 80-delivery-PR planning reference, not acceptance of the resulting exact diff, stakeholder acceptance, independent review, actual source/consumer ACK, code, runtime, registry/deployment activation or merge. All 15 original pinned document reviews are recorded; subsequent alignment diff remains subject to TV1 re-review. Current package: DESIGN_REVIEW_ONLY / CODE_HOLD / DO_NOT_MERGE.
Canonical current ledger: [File15](PHASE3_RELEASE_READINESS.md).
