# Phase 3B — PostgreSQL, Dispute Persistence, Retention and Storage

**Version:** v0.1 / 2026-12-01  
**Owner proposed:** TV2  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

## Scope and baseline
Complete existing 18-table schema plan first (Phase 1 ten + Phase 2 six + remaining Phase 3 disputes/retention objects, confirm actual graph at accepted P2 SHA). Do not invent a physical migration or relax role boundaries. Additional blockchain/storage tables are L3, pending explicit count, columns and DDL review. Phase 2 Manager no oracle SELECT (DEC-07/D-14 / DEC-P2-L2-SOURCE-SYNC-01); separate least-privilege adjudicator path only after L2 approval.

## Proposed logical additions (not approved physical tables)
| Entity | Key/invariant |
|---|---|
| Wallet binding/challenge | unique active chain/address and account policy; consumed nonce, version, expiry |
| Job intent/quote | unique opaque escrow id, one job, amount base units integer, immutable quote/payee version |
| Chain operations | unique chain/contract/version/business action; lease/generation, tx attempts, canonical status |
| Chain events/checkpoint | canonical block hash/log identity; atomic projection + cursor |
| Settlement ledger projection | one effective instruction per escrow; minimal non-sensitive financial linkage |
| Storage manifest | opaque object id/owner, purpose, size/hash, lifecycle, reference and delete tombstone |
| Quota/accounting | atomic reservation/commit/release per owner, no negative or overquota |

Amounts use exact integer/NUMERIC bounded to approved uint range; no floats. Enforce owner ACLs, unique constraints and state transitions; stable identifiers, fenced updates and transaction-scoped UoW. No cross-system atomicity promised: durable outbox and reconciliation. Do not add FKs that cause job deletion to erase unresolved obligations; detach/delete detailed links per approved retention. Wallet changes do not retarget existing escrow. Actual grants matrix, lock order, migration parent and recovery tested with real API/Manager/adjudicator/chain identities.

## Existing dispute and retention
TX-OPEN-DISPUTE (TX-FILE-DISPUTE alias only) takes Job lock then trusted DB clock; require owner, eligible accepted receipt, terminal, evidence present, half-open 7d, unique job. Resolve with immutable receipt + preexisting protected reference under reviewed scoped read, compare expected classification and digest; atomic effective reputation delta and dispute RESOLVED plus settlement decision. No edits to V1 receipt. No Client/Worker/Admin/Simulator oracle read; no broad Manager privilege. TX-CLEANUP locks/rechecks, refuses active or OPEN dispute; ordinary detail expires terminal+23d, hourly cleanup target; hold until resolved (no max), WARNING <=1h after detection, CRITICAL at 24h, retry 15min healthy, expired cleanup <=1h after resolution. Preserve lifetime aggregates, do not reconstruct from expired evidence. New chain obligations require explicit minimal retention exception, not indefinite receipt/job retention.

## Object storage
Selected SeaweedFS through private S3-compatible adapter (D07, compatibility gate), separate TEMP_JOB and DURABLE_USER purpose and namespaces. No public bucket, no public IPFS. Temp input/output and manifests follow job retention/hold, staged orphan cleanup, no user-controlled path traversal. Durable objects have explicit quota, owner delete and separate retention policy, never silently copy temporary evidence into durable storage. IF-D08 selects staged upload, immutable verified final object/version and quota reservation; conditional signed short-lived access with server ACL, actual bytes/digest/size validation, backend proxy where immediate authorization is required. Previously issued signed URLs may remain valid until expiry; no claim of instant revocation. Use bounded streaming, reject executable workload claims; simulator artifacts synthetic; do not send oracle to object store accessible to user/worker. No raw secret, JWT or personal data on chain. Object delete saga: mark eligible in DB, revoke access, delete object idempotently, confirm and complete tombstone; pending/failed deletes retried/alerted. OPEN dispute blocks mark/deletion; coordinate all job evidence. Crash between upload/manifest handled by orphan sweeper; no unbounded orphan lifetime.

Backup/restore policy and bucket lifecycle must preserve evidence holds and enforce expiry in backup copies where possible; documented recovery and limitations, D07/D15/D17 decisions pending. Exact quota, max object size, URL TTL, encryption/key mgmt and backup horizon NOT selected. No claim of full chain metadata deletion.

## Work packages
P3B-01 schema/grants + phase2 baseline; P3B-02 disputes and narrow oracle; P3B-03 reputation/retention transactions; P3B-04 wallet/intents/outbox/indexer DB; P3B-05 object manifests/quota; P3B-06 cleanup/restore and role/race tests. ACK TV1/3/4/5 before migration.

## Requirements alignment
TV1 selected RM-D01..07 (all A) on 2026-12-01 at PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`; see [Requirements Matrix](PHASE3_REQUIREMENTS_MATRIX.md) v0.3. These are requirement-level decisions; specialist contracts, exact parameters, stakeholder acceptance, normative synchronization, ACKs, human reviews and separate coding/merge gates remain pending.
Review valid price/version and confirmed Provider eligibility on atomic funded admission, legacy cutover and replay mapping; no fictitious escrow for old Jobs. TEMP_JOB/DURABLE_USER capability and explicit attachment ACL/manifest; opaque artifact only, no change to exact demo-v1 wire. Store separate durable anchor/settlement work and minimum precomputed commitment retry payload under reviewed D15 policy so 23d cleanup does not erase necessary obligations or preserve entire history indefinitely. Faucet claim replay/rate bookkeeping, chain registry projection and role-scoped transaction views need reviewed schema/grants. Exact tables/locks/retention pending.

## Technical alignment
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
D07 requires pinned SeaweedFS compatibility/persistence/restore, private credentials, supported SDK and presigned URL expiry/revocation behavior, ACL, quota, object manifest, deletion/idempotency and OPEN hold checks. No assumption of support and no silent fallback. D14 dedicated adjudicator scoped capability, security-definer candidate only (no PUBLIC execute, safe search_path, constrained grants/eligible dispute); exact SQL and role tests pending. D13 EOA unique active account/chain/address mapping. D12 immutable effective-outcome payout/refund, D15 minimal action records separate from expiring history, D16 canonical finalized projections. File08 must decide quotas, sizes, TTL, retention field inventory/backup, actual migration/locks. Earlier numeric sizing examples not approved.

## Interface alignment — File08 design review pending
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
Design complete Global Lock Order Matrix preserving Phase2 Worker advisory where applicable/Listing-before-Job and outbox-only claim; explicitly serialize wallet/Provider rebind vs admission, intent ADMITTED vs ABORTED_NO_JOB, projection generation invalidation, cutover, dispute vs settlement, storage hold/delete/attach/finalize. Separate fixed DB admission deadline and chain expiry; reconcile ambiguous commit, no blind bound refund or consumed escrow reuse after purge. Atomic event/projection/checkpoint, durable anchor obligation in TX-FINALIZE, immutable settlement decision + outbox, minimum D15 stable mapping/commitment/retry payload through expiry without blanket detail retention. Separate reserve/upload/immutable finalize/delete saga, verify final exact bytes/version and quota, no overwrite through old staging URL, proxy for current authorization. Exact schema, grants, SQL, locks, quota/horizons and SeaweedFS proof pending.
