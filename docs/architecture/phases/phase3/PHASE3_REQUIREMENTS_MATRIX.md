# Phase 3 Requirements and Traceability

**Version:** v0.3 / 2026-12-01  
**Owner:** TV1 + all owners (detailed task assignments pending)  
**Status:** DRAFT / TV1_MATRIX_V0.3_APPROVED / CODE_HOLD / DO_NOT_MERGE  
**Evidence:** design only; all new test and implementation evidence NOT_RUN.  
**Accepted baseline (unchanged):** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).  
**Reviewed proposal:** PR #95 @ `cf804c13277dc843ed6fa0ee5db67559c7e1e221`, 2026-12-01. TV1 explicitly accepted README v0.2 at this HEAD and selected all seven RM options A. No additional requirements stated. This records TV1's decisions, not independent stakeholder/human approval or acceptance of this revised text.

## 1. Source authority and coverage
Original [FR v1.2](../../../functional-requirements.md) (21 FR), [NFR v1.2](../../../non-functional-requirements.md) (33 NFR), [API](../../../design/api-contract.md), [DB](../../../design/database-design.md), [Test Design](../../../design/test-design.md), [ADR-007](../../decisions/ADR-007-load-test-configuration.md), and accepted Phase 2 contracts remain binding until explicit normative synchronization under [CR-P3-BLOCKCHAIN-01](../../../development/change-requests/CR-P3-BLOCKCHAIN-01.md) and README. Keep all 54 baseline IDs and 13 proposed extension IDs: **30 FR + 37 NFR = 67 candidate requirements**, all original P0 and extension P0 for the intended Phase 3 release. No new ID or out-of-scope expansion inferred. Preserve original test oracles, with explicitly reviewed scoped compatibility amendments, not a replacement of detailed source requirements. R01..R14/B01..B07/S01..S02/U01 are candidate acceptance groups; each specialist must map concrete existing/new test IDs and evidence later. No normative source modified here.

## 2. TV1 requirement decisions
| ID | Selected direction | Implementation detail still pending |
|---|---|---|
| RM-D01 | 30 FR / 37 NFR candidate total; detailed subcriteria instead of separate IDs | final SRS wording and exact tests |
| RM-D02 | Preserve 736 VUs and API thresholds; add funded-admission profile, separate chain confirmation measurement | ADR-007 amendment/profile, finality, measurable funding-to-admission/recovery thresholds |
| RM-D03 | Bounded Test Token Faucet for eligible accounts and test-gas preparation | token standard, gas provisioning, eligible roles, limits, abuse controls, RPC/testnet availability |
| RM-D04 | Valid price required for listings accepting new Jobs; exact integer token base-unit quote based on count and duration | denomination, positive amount bounds, overflow/range, price/quote version, legacy backfill and readiness |
| RM-D05 | File management and simulated artifacts; preserve exact demo-v1 dispatch; no executable workloads | allowed object types/size, ownership, quota, permitted export/copy, integrity and lifecycle |
| RM-D06 | Mandatory on-chain Provider reference; reputation authority PostgreSQL; on-chain reputation snapshot optional, not release blocker | provider ID/address/version, registry ABI, readiness/rebind/reorg and legacy migration |
| RM-D07 | Mandatory anchor of eligible accepted verified funded-mode V1 receipts, independent of settlement; both durable and acceptance-tested | commitment encoding, finality, outbox/retry, D15 retention/minimization and alert/recovery policy |

Legacy Jobs retain the CR-D02 exception: no retroactive escrow, charge, mandatory anchor or fabricated chain history. "All receipts" in RM-D07 refers to new release-mode Jobs with accepted verified receipts; this explicit compatibility interpretation prevents contradicting CR-D02. TV1 accepted this v0.3 at fa751de, including the legacy-anchor interpretation; subsequent alignment changes are not independently reviewed.

## 3. Original 21 functional requirements — end-to-end acceptance
| ID | Owner(s) | Required acceptance / Phase 3 delta | Group |
|---|---|---|---|
| FR-WR-01 | TV3/4 | Registered pre-created Worker and correct historical Ed25519 public key/context; secret never exposed. Wallet/registry is separate from signing identity. | R01/R05/B01 |
| FR-WR-02 | TV4 | Own listing, valid model/VRAM/count; invalid input/foreign ownership rejected; new funded-mode acceptance additionally requires valid price and provider readiness. | R01/B02 |
| FR-WR-03 | TV4/2 | Capacity cannot fall below allocated or largest queued request; model/VRAM immutable with nonterminal Jobs; pause blocks new submit/allocation, running finishes, resume FIFO. | R01/R02 |
| FR-WR-04 | TV4 | Catalog/detail actual availability and reputation; paused history retained, only ready ACTIVE listing admits new funded Job. | R01/R09/B01 |
| FR-JL-01 | TV5/2/1 | Valid single-listing count/duration/owner and ACTIVE checks; atomic exactly one QUEUED Job and immutable protected reference; new funded-mode Job requires canonical confirmed bound escrow, legacy preserved. Explicit API/FR delta pending. | R03/B02 |
| FR-JL-02 | TV4/2 | Strict per-listing enqueue_seq FIFO; blocked head not bypassed; allocate multiple in order only if capacity allows. Quote/funding not a queue entry. | R02 |
| FR-JL-03 | TV1/2/4 | Atomic allocation and release; no overallocation; PAUSED blocks admission/new allocation; running continues; chain/storage lag cannot retain terminal GPU. | R02/R04 |
| FR-JL-04 | TV5/2 | Only own QUEUED can cancel; RUNNING conflict; cancel/allocate one winner; funded cancel refund only after committed cancel. | R02/B03/B06 |
| FR-JL-05 | TV1/3/5/2 | Deterministic simulator and verified result or bounded FAILED/SYSTEM_FAULT fallback; only valid RUNNING terminal transition; release and effect at most once. | R04/R05 |
| FR-JL-06 | TV5/2 | Persist trusted submitted/start/finish/terminal times as specified; WORKER_FAULT/JOB_FAULT/SYSTEM_FAULT; separate pending intent/chain stages, no invented Job states. | R04/R09 |
| FR-SR-01 | TV3/5 | Ed25519 private key only Simulator secrets; public key/key_id registry; no requirement for key rotation UI. | R05/R12 |
| FR-SR-02 | TV5/3 | Exact RFC8785 JCS Ed25519 11-field V1 payload unchanged; one-field mutation invalid; no wallet/storage/chain fields silently appended. | R05/B04 |
| FR-SR-03 | TV3/2 | Verify signature, registered key, Job/Worker/Listing/attempt/context/RUNNING, unique acceptance and locked V-OUT recheck; valid signature not compute truth. | R05 |
| FR-SR-04 | TV3/1 | Reject tamper/wrong context/replay; no duplicate effects/invalid penalty; bounded retry then system fault fallback, release once. | R05/R04 |
| FR-DP-01 | TV5/2 | Owner, eligible terminal Job, retained accepted receipt, one dispute, trusted locked DB instant in half-open 7d window; exact cutoff rejected. | R06/B06 |
| FR-DP-02 | TV3/2 | Compare immutable protected reference with signed claim; mismatch UPHELD, match REJECTED; least-privilege adjudicator only. | R06/R12 |
| FR-DP-03 | TV1/2/5 | Persist immutable original receipt and resolution/justification; retry idempotent, OPEN hold, warning <=1h, critical at 24h unresolved, healthy retry 15min, expired cleanup <=1h after resolution. | R06/R08/B06 |
| FR-RP-01 | TV2/4 | Lifetime success/worker-fault counters, one effective contribution, exclude cancel/unfinished/invalid/JOB_FAULT/SYSTEM_FAULT; zero denom N/A; expiry never decrements. | R07 |
| FR-RP-02 | TV2/3 | Upheld correction subtract old/add correct and resolve once atomically; original receipt immutable. | R07/B06 |
| FR-DB-01 | TV4/5/1 | Client own Jobs/results/disputes; Worker own listings/assigned Jobs/reputation; Admin read-only system/queue/results/disputes; added role-scoped wallet/escrow/storage/chain state. | R09/U01 |
| FR-DB-02 | TV4/5 | Refresh/poll authoritative backend state, label stale/pending; no mandatory WebSocket or fake metrics/progress. | R09/U01 |

## 4. Original 33 non-functional requirements — individually traceable
Numeric goals are acceptance targets, not measured results. Preserve exact baseline semantics and source tests; map new coverage without silently changing approved workload.
| ID | Required acceptance | Owner(s) | Group |
|---|---|---|---|
| NFR-P01 | ADR-007 valid 736 active VU profile, per-run throughput/p95/errors/queue/DB evidence | TV1/all | R10 |
| NFR-P02 | server-side successful read p95 <=2s each valid run | TV1/4/5 | R10 |
| NFR-P03 | valid successful admission creates exactly one QUEUED Job, server p95 <=3s; funded profile explicit amendment, no 202 Pending counted | TV1/2/5 | R03/R10/B02 |
| NFR-P04 | external unexpected HTTP 5xx <1% each valid run; separate expected 4xx/transport | TV1/all | R10 |
| NFR-P05 | zero capacity/FIFO/authorization/double-finalization/counter violations, regardless of latency | all | R02/R05/R07/R10/R12 |
| NFR-R01 | committed Jobs, allocations, deadlines/results/disputes survive Manager restart, DB intact | TV1/2/5 | R11 |
| NFR-R02 | runnable work recovery target <=120s after Manager restart with DB connectivity | TV1/2/5 | R11 |
| NFR-R03 | atomic capacity in submit/allocate/cancel/edit races | TV2/4/5 | R02 |
| NFR-R04 | retry terminal receipt, release and reputation effects at most once | TV1/2/3/5 | R04/R05/R07 |
| NFR-R05 | dispute/reputation adjustment once, no negative counters | TV2/3 | R06/R07 |
| NFR-R06 | concurrent pause/resume/cancel/allocate obey state and one-winner rules | TV2/4/5 | R02 |
| NFR-R07 | bounded invalid/missing-receipt retry then FAILED/SYSTEM_FAULT release; no Worker penalty | TV1/3/5 | R04/R05 |
| NFR-R08 | durable execution deadlines and recovery, no RAM-only truth; no Manager oracle read | TV1/2/5 | R11/R12 |
| NFR-S01 | every nonpublic API auth, 401 invalid/missing, 403 wrong role | TV3/all | R09/R12 |
| NFR-S02 | object ownership and read-only Admin; no cross-tenant data | all | R09/R12/S01 |
| NFR-S03 | Ed25519 secrets absent repo/API/frontend/logs; dev secret injection | TV3/5 | R05/R12 |
| NFR-S04 | exact canonical V1, correct registered historical key/context; tamper fails | TV3/5 | R05 |
| NFR-S05 | unique result ID and one accepted final result, replay no duplicate | TV2/3/5 | R05 |
| NFR-S06 | immutable reference created before verification; no Client/Worker/Simulator/Phase2 Manager oracle access | TV2/3/5 | R03/R06/R12 |
| NFR-S07 | audit actor/target/action/time/outcome/correlation with redaction | TV1/2/3 | R12 |
| NFR-D01 | user/Worker/listing/key metadata/lifetime counters survive cleanup | TV2/3 | R08 |
| NFR-D02 | terminal+23d eligibility; active not expired; ordinary cleanup target <=1h | TV1/2 | R08 |
| NFR-D03 | coupled deletion of job detail, receipt/reference/resolved dispute/contribution; no orphan FKs; D15 minimal chain metadata separate | TV2 | R08/S01/B07 |
| NFR-D04 | audit TTL 23d from creation, redacted cleanup metrics | TV1/2 | R08/R12 |
| NFR-D05 | durable lifetime counters, N/A, cleanup no decrement | TV2/4 | R07/R08 |
| NFR-D06 | correct contribution before purge; original receipt immutable; OPEN hold | TV2/3 | R06/R07/R08 |
| NFR-D07 | restart/retry cleanup, no dangling evidence/deleted active identities/negative counters | TV1/2 | R08/R11/S02 |
| NFR-D08 | locked DB half-open 7d, unique eligible dispute, OPEN hold no max, WARNING <=1h after detection, CRITICAL at 24h OPEN, healthy 15min retry, expired purge <=1h after resolution | TV1/2/3/5 | R06/R08 |
| NFR-M01 | preserve original six business module boundaries; scoped normative amendment for additional chain/storage modules in modular monolith, isolate trust | TV1/all | R12/R13 |
| NFR-M02 | automated CI and actual correctness tests (race/restart/sign/replay/dispute/reputation/cleanup and approved new cases) | all | R13 |
| NFR-M03 | fresh documented local setup of accepted processes plus reviewed local test chain/private storage | TV1 | R13/R14 |
| NFR-M04 | external configuration and .env.example; no tracked secrets/user data; pin versions | TV1/3 | R12/R13 |
| NFR-O01 | record received time, owner, triage/priority and first substantive response <=18 elapsed hours, not completion SLA | TV1/all | R13 |

## 5. Nine new functional requirements — P0 candidate acceptance
| ID | Owner(s) | Mandatory subcriteria | Group |
|---|---|---|---|
| P3-F01 Wallet | TV3/2/5 | JWT-authenticated link proof, nonce domain/account/chain/expiry and one-time consumption; wrong signature/chain/owner/replay rejected; no secret requested. EOA-only selected; IF-D09 rebind invalidates unadmitted quotes, admitted escrow unchanged; exact proof and lifecycle pending. | B01/B07 |
| P3-F02 Funded admission and pricing | TV5/1/2/4/3 | Server-derived valid listing price, count and duration; integer base-unit arithmetic, no float/overflow; versioned expiring quote and payer/payee snapshot. Confirm canonical bound escrow then recheck readiness/listing/owner/price and create exactly one QUEUED Job/reference. Insufficient credit, absent confirmation, wrong chain, stale/paused price/listing, duplicate intent, expiry fail closed; funded refusal durable abort/refund. Preserve legacy Jobs and retries, no retrocharge or unfunded new path during/after cutover. | R03/B02 |
| P3-F03 Test token, faucet, escrow | TV3/1/2 | Eligible verified accounts can obtain bounded valueless test credits and prepare allowed test-network gas; deny unauthorized/replay/excess claims, mint and payout roles isolated; no real payment/mainnet/valuable asset. Test gas distinct from credit balance; local/testnet provisioning plan documented and availability verified, no promise of free public gas. Exact amount conserved, mutually exclusive payout/refund at most once, no arbitrary withdrawal; D12 fixed-price payout/refund policy selected; token limits, ABI and governance details pending. | B03/B07 |
| P3-F04 Evidence, history and explorer | TV3/1/5 | Mandatory durable anchor request for each eligible accepted verified funded-mode V1 receipt, stable versioned commitment, no raw evidence/Job UUID/PII; no anchor invalid/unaccepted receipts, legacy exception. Confirmed chain evidence independently verifiable while authorized proof retained; pending/reverted/reorg visible. Role-scoped transactions and sanitized explorer link, actual canonical status; no fake success. Anchor and settlement separately retry/accept, no dependency of one on other's confirmation. | B04/B05/B07/U01 |
| P3-F05 Gateway/recovery | TV1/2/3 | Durable outbox, nonce lease/replay, event/checkpoint/projection atomicity, unknown broadcast, retry/restart, shallow/deep reorg reconciliation, independent action IDs for registry/anchor/settlement. Fail closed on unsafe new funding, preserve running execution, alert on pending financial/evidence operations. | B05/R11 |
| P3-F06 Dispute-aware settlement | TV2/3/5/1 | Authorized narrow oracle, trusted 7d cutoff and unique dispute; settled only after cutoff without OPEN or earlier after unique timely resolved dispute; OPEN always blocks; atomic eligibility/outbox vs filing; no eligible receipt/cancel/no Job refund policy separately reviewed. Settlement uses DB verified effective decision, not anchor confirmation; no duplicate financial transfer or original receipt modification. | R06/R07/B03/B06 |
| P3-F07 Dual storage | TV2/5 | Private TEMP_JOB and DURABLE_USER, owner-authorized upload/download/list/delete/attach, quota reservation, size/type/hash validation, object manifest, staged orphan cleanup, hold/expiry and distinct durable lifecycle. Opaque authorized input attachment is managed metadata only; preserve exact internal simulation_input={workload_profile: demo-v1}, no user code/model/CUDA/container execution or hidden oracle. No artifact authenticity claim beyond actual approved digest binding; separate artifact integrity. | S01/S02/R08/R12 |
| P3-F08 Complete role UI | TV1/4/5/3 | All approved routes usable with real backend data: public landing/network, login, marketplace/provider, Jobs, wallet/faucet, storage, dispute, history/explorer, read-only admin. Responsive, accessible, loading/empty/error/wrong-chain/pending/stale states; separate intent/funding, Job progress, receipt verification, anchor, dispute, settlement, storage; progress only from authoritative projections, no invented execution percent. Use Foxism product identity; review Inferix reference fidelity separately. | R09/U01 |
| P3-F09 Provider registration and reputation | TV4/3/2/1 | Pre-created Worker wallet verified; confirmed canonical on-chain opaque Provider reference required for new funded admission (no public signup); reference/version/payee match, wrong role/chain/stale/reorg fail closed for affected admission, legacy execution unaffected. DB capacity and lifetime reputation authoritative; optional on-chain reputation snapshot not acceptance blocker. Exact registry lifecycle/address rotation D18/IF11 pending. | R01/R07/B01/B05/U01 |

## 6. Four new NFR — P0 candidate acceptance
| ID | Owner(s) | Required acceptance | Group |
|---|---|---|---|
| P3-N01 security/privacy | TV3/2/1 | local/approved testnet allowlist, no real-value asset, separate wallet/Ed25519/relayer/faucet/adjudicator credentials; least privilege; redact secrets, no raw IDs/receipt/oracle/PII on-chain; disclose permanent/linkable metadata. D15 policy exact fields/expiry/backup and minimal durable obligations pending. | B07/R12 |
| P3-N02 isolation/performance | TV1/2/5 | no network I/O inside DB UoW/locks; bounded executor/queue/pool and explicit subsystem readiness; RPC/storage outage not block running finalization/capacity release; preserve 736-VU and read/admission targets, separate funded E2E timings, budgets/limits pending. | B05/S02/R10/R11 |
| P3-N03 financial/evidence correctness | TV3/1/2 | integer conservation, no duplicate admission/payout/refund/anchor; authenticated roles and canonical events, reorg/fenced retries and durable independent anchor/settlement; fail-closed unsafe finance, no retroactive reversal of execution. Never delete pending obligation/retry data blindly or retain all evidence indefinitely; D15 minimum records and recovery policy pending. | B02/B03/B04/B05/B06/R08 |
| P3-N04 release readiness | TV1/all | reproducible fresh local/testnet rehearsal, exact artifact/ABI/schema/config, reviewed backup/restore and migration cutover, safe fail-closed rollback, observability and all approved UI/functional/security/load gates; Phase4 deploy exact RC only. | R13/R14/U01 |

## 7. Benchmark and acceptance profile (RM-D02)
Baseline regression: preserve ADR-007 PERF-736-V1 (552 Client,147 Worker,37 Admin; 120s ramp,600s plateau,1 outstanding HTTP action/VU,5s post-action think time, fixed seed/action mix; three independent restored-fixture runs per SCA-1X/SCA-5X; reference environment and validity guards, >=1000 reads and >=500 accepted submits per run, no cross-run averaging). Execute on accepted baseline or isolated compatible regression fixture/profile; no legacy unfunded-create bypass in Phase 3 release.

Propose separate versioned funded profile PERF-736-P3-FUNDED (name candidate, exact ADR amendment pending): same 736 role split, ramp/plateau/runs, reproducibility and safety targets; preserve comparable read/admission action mix and document additional wallet/funding/chain load. Use a real local test chain and valid funded-intent fixture for measured admission; also run separate actual quote/faucet/funding/binding/confirmation-to-QUEUED end-to-end campaign with controlled replenishment and documented concurrency. No fake confirmed DB flags or skipping chain validation. Report separately:
- successful read API server p95 <=2s and valid confirmed-funding admission server p95 <=3s returning persisted QUEUED (not 202 Pending).
- unexpected external 5xx <1%, zero invariant violations, fixture and generator validity guards; queue age/DB contention, throughput, dropped actions, recovery and backlogs.
- quote/intent response, user signing/gas preparation where applicable, deposit/bind confirmation, confirmed funding-to-QUEUED and total quote/funding-to-QUEUED latency and success/refund rates; local/testnet network and finality conditions recorded. No new numeric chain SLA selected; finite recovery/escalation budgets and E2E target must be reviewed before release acceptance. Public testnet smoke is not comparable 736-VU evidence.
Exact workload mix, accepted admission API and load tool/profile changes require L2/L3 and ADR-007/NFR-P03 sync. R10 must not silently reclassify pending requests as successful or drop difficult actions.

## 8. End-to-end branches and scope exclusions
Worker wallet -> confirmed Provider reference -> priced ready ACTIVE Listing; Client login/wallet -> bounded faucet/test gas -> private input/attachment if desired -> quote -> canonical funded/bound intent -> QUEUED/refund branch -> FIFO execution -> signed receipt/verification -> terminal release -> parallel commitment and dispute-gated settlement -> authoritative status/history and retention. Dispute window starts at terminal, not anchor; no dispute required on every eligible Job. Independent anchor and settlement work items need separate idempotency and durable retry, including settlement-confirmed while anchor pending, and anchor-confirmed while settlement pending/OPEN. If anchor remains pending across 23d expiry, preserve only authorized minimum precomputed commitment/retry and obligation data under D15; no full evidence retention by default and no reconstructing from deleted receipts. D15 must settle exact proof/expiry/obligation design before coding.
Legacy migration must preserve old queued/running/terminal Jobs and disputes within normal retention and never retrocharge; concurrent cutover and retries tested. No actual GPU/code execution, new Job states, wallet-only login, public Worker signup, multi-listing/advanced scheduling, valuable token/real payment/mainnet, or manual dispute arbitration. Optional reputation snapshot not required.

## 9. Findings and remaining decisions
| Finding | v0.3 treatment | Pending proof/design |
|---|---|---|
| RM-P1-01 | 21 FR + 33 NFR individual traceability, 9/4 extensions | exact test IDs and evidence in File14 / normative sync |
| RM-P1-02 | separate funded profile and latency boundaries | ADR-007 amendment, exact workloads and chain targets |
| RM-P1-03 | bounded faucet/test gas under F03 | TV3/1 eligibility, limits, gas source, abuse tests |
| RM-P1-04 | valid integer price, quote/version under F02 | TV4/2/3 bounds and legacy price cutover |
| RM-P1-05 | opaque simulated attachments, demo-v1 unchanged under F07 | TV2/5 artifact schema/integrity/ACL |
| RM-P1-06 | cutover, old retries and no retrocharge under F02 | TV1/2/5 real migration/races |
| RM-P1-07 | mandatory Provider reference under F09 | TV3/4/1 ABI, readiness/version/reorg |
| RM-P2-01 | independent status/progress projections under F08 | TV1/4/5 DTO and UI tests |
| RM-P2-02 | role-scoped history/explorer under F04/F08 | TV1/3/5 route/visibility/retention |
| RM-P2-03 | six original modules preserved; scoped M01 extension | TV1 architecture/ADR review |

TV1 selected seven requirement directions at reviewed HEAD above; Matrix v0.3 accepted at fa751de. Decision Register v0.6 accepted at d53e058; Interface Contracts v0.2 accepted at 319af509e; Phase 3A v0.2 accepted at 5f4ac462; Phase 3B v0.2 accepted at 5661791f; Phase 3C v0.2 accepted at 5f975860; Phase 3D v0.2 accepted at 27d0d218; Phase 3E v0.2 accepted at a9bb4a47; UI Design v0.2 accepted at 4620145c; Task Assignment v0.3 accepted at 37a3af56; revised Acceptance Criteria v0.2 and remaining review pending. Related specialist drafts have alignment notes, not approval. Inter-phase CONFIRMED_IMPACT: Phase1 auth/listings/jobs/API; Phase2 DB/finalization/scheduler/verification/Simulator and test/load contracts; source/each consumer ACK PENDING. Independent stakeholder acceptance, normative synchronization, PUB, human review, CODE_AUTHORIZED, runtime and merge not authorized. Next file: Phase 3 Release Readiness (File15).

## Selected technical constraints (no new requirement IDs)
TV1 accepted Requirements Matrix v0.3 and selected P3-D01..D18 option A, including product display name **Foxism**, on 2026-12-01 at PR #95 @ `fa751de84a965b93e633969e0039fa174b854225`. See Decision Register v0.6. This records selected architecture directions, not acceptance of revised specialist contracts, current diff, independent stakeholder/human review, implementation or merge. Inferix remains a reference only.
D02–04 EVM/Anvil/Sepolia/ERC-20; D06 funded saga; D07 SeaweedFS S3 compatibility gate; D08 salted commitment; D09 Foxism; D10 isolated processes; D12 fixed-price full payout for effective SUCCESS, full refund for faults/cancel/durable abort subject to eligibility; D13 JWT + EOA; D14 scoped adjudicator; D15 minimal metadata; D16 canonical finalized public-testnet policy; D17 quota; D18 four non-upgradeable contracts. Original 30 FR/37 NFR candidate counts unchanged. All evidence NOT_RUN.

## Interface alignment (no additional requirement IDs)
TV1 accepted Decision Register v0.6 and selected IF-D01..09 option A on 2026-12-01 at PR #95 @ `d53e058e33b1a29ad5793ddbab33bcb503fb31fe`. See [Interface Contracts v0.2](PHASE3_INTERFACE_CONTRACTS.md). This is interface-direction approval, not acceptance of revised DTO/ABI/DDL/lock details, current diff, stakeholder or independent human approval, ACK, code or merge.
P3-F01/03 rebind fencing, bounded durable faucet/gas handoff; F02 EIP-712 and versioned funded admission, distinct fixed deadlines, no reuse/bypass; F04/05/06 atomic durable anchor/settlement and canonical projection generation, unknown outcome recovery; F07 staged immutable manifest/quota/conditional presign/proxy; F08/09 independent read models and registry/wallet version readiness. Preserve original 21/33 + 9/4; detailed test mapping and normative sync pending.

## Phase 3A alignment (no additional requirement IDs)
TV1 accepted Interface Contracts v0.2 and selected P3A-D01..08 option A on 2026-12-01 at PR #95 @ `319af509e091e655a1e1dcc4710d65fe5c22fe5d`. See [Phase 3A v0.2](PHASE3A_SYSTEM_INTEGRATION.md). These are topology/architecture and calibration-plan decisions, not acceptance of revised text, final production parameters, independent stakeholder/human approval, cross-owner ACK, code, runtime activation or merge.
F02 durable offline admission, split chain/DB deadlines (30/60min calibration only); F05 canonical finalized/pending separation, independent Sepolia verification and durable signer lanes; F04/06 independent obligation delivery, no broad oracle; F08 truthful health/freshness. N02/N03 bounded process budgets, no external I/O inside UoW, no global Manager chain/storage prerequisite; N04 current CI/CD and #97 design alignment, measured release values and exact RC. 30 FR/37 NFR candidate counts unchanged; preserve 736-VU and API goals.

## Phase 3B alignment (no new requirement IDs)
TV1 accepted Phase 3A v0.2 and selected P3B-D01..10 option A on 2026-12-01 at PR #95 @ `5f4ac462ac81731bfa98a7b6eacedd3317b21a75`. See [Phase 3B v0.2](PHASE3B_DATABASE_STORAGE.md). This approves schema/transaction/storage directions and calibration plan, not final DDL, grants, lock proof, release quotas, retention exception approval by an independent stakeholder, current diff, human review, ACK, code, runtime or merge.
P3-F01/02/03/05/06/09 exact wallet/price/intent/escrow/action/projection/grants and atomic funded cutover; F04 durable independent anchor; F07 global and owner quota, private immutable snapshot and guarded cleanup; N01 D15 minimal obligations and scoped roles; N02/N03 lock proof, real-role and reconciliation; N04 coordinated encrypted backup/restore. Preserve baseline 7d/23d/OPEN hold/lifetime reputation and 30 FR/37 NFR candidate totals. Quota/TTL/RPO/RTO selected calibration only; explicit NFR-D03 external deletion saga and D15/backup policy need normative approval.

## Phase 3C alignment (no new requirement IDs)
TV1 accepted Phase 3B v0.2 and selected P3C-D01..12 option A on 2026-12-01 at PR #95 @ `5661791f518fa48a6e3bd4db4e2aa17754418a1c`. See [Phase 3C v0.2](PHASE3C_SECURITY_BLOCKCHAIN.md). This approves security/ABI design directions and candidate calibration, not final executable ABI, key provisioning, release parameters, stakeholder/human approval, cross-owner ACK, code, deployment or merge.
F01 SIWE direct EOA/rebind; F02 EIP712 provider/deployment terms and canonical fund/bind/admit; F03 FXTC bounded claim/cap, separate gas and conservation; F04 independent salted anchor; F05 role lanes/reorg/old-version obligations; F06 effective-classification settlement with scoped trusted authority; F09 canonical registry version. N01 no valuable payment/mainnet, privacy/role restrictions; N03 exact integer, replay and invariants; N04 pinned toolchain and candidate test profiles. Preserve 30 FR/37 NFR totals, 7d/23d and legacy rules; no release constants or normative sync.

## Phase 3D alignment (no new requirement IDs)
TV1 accepted Phase 3C v0.2 and selected P3D-D01..10 option A on 2026-12-01 at PR #95 @ `5f97586096e3089040d06d631ffd780ec918e28d`. See [Phase 3D v0.2](PHASE3D_MARKETPLACE_RESOURCE.md). This approves marketplace, pricing/version/readiness, FIFO, API and task directions, including calibration candidates, not final DTO/DDL/SQL, executable contracts, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
FR-WR-02/03/04 and P3-F02/F09: ACTIVE/PAUSED plus separate priced canonical Provider gate; exact FXTC price and strict versioning, no legacy conversion. FR-JL-01..04: no GPU reserve before admit, enqueue_seq at DB commit, requested <= total not free, preserve FIFO/allocation and signer gate; no new chain execution dependency. FR-DB/RP and F08/F09: v2 read/optimistic PATCH compatibility, owner SQL/keyset, lifetime DB reputation and sanitized public aggregate; polling candidates. NFR performance: existing PERF-736-V1 unchanged, separately approved funded profile and measured confirmation, no polling added to old mix. Normative delta map/consumer proof pending; 30 FR/37 NFR candidate totals preserved.

## Phase 3E alignment (no new requirement IDs)
TV1 accepted Phase 3D v0.2 and selected P3E-D01..12 option A on 2026-12-01 at PR #95 @ `27d0d218ac30fc056efaa179cd087b2d7fb17c53`. See [Phase 3E v0.2](PHASE3E_JOBS_WORKER.md). This approves Client workflow, execution reuse, durable decisions, storage/report/proof/dispute and API/task directions including calibration candidates, not final DTO/DDL/SQL/encoding/retention/access policy, implementation evidence, stakeholder or independent human approval, cross-owner ACK, code, runtime activation or merge.
FR-JL/P3-F02: three durable Intent decisions, abandon/admit race, QUEUED-only cancel/repeat409, fixed deadline/late funding/unknown commit and legacy fence; no new execution state. FR-SR/P3-F04: reuse exact V1/Phase2, independent anchor and retained owner proof under D15. FR-DP/P3-F06: trusted unique7d, scoped adjudication/early-resolution normative delta, immutable receipt/effective settlement/OPEN hold. P3-F07: one immutable optional input pinned before usable quote, synthetic report separate digest, no storage failure alters terminal or release, explicit permitted durable export only. FR-DB/P3-F08: stage-based v2 role projections, 2s/5s polling calibration, no fake progress. Preserve 30 FR/37 NFR, no normative changes; exact privacy/report/DTO and evidence pending.

## UI Design alignment (no new requirement IDs)
TV1 accepted Phase 3E v0.2 and selected UI-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `a9bb4a47c968555219577268f131a7c465d8d79a`. See [UI Design v0.2](PHASE3_UI_DESIGN.md). This approves visual, UX, frontend architecture and ownership directions, not revised-text acceptance, actual asset/font/dependency licenses, visual reference capture, accessibility conformance, exact API/DTO, release sizing, stakeholder/independent human approval, cross-owner ACK, code, runtime activation or merge.
P3-F08/FR-DB-01/02: dark-first Foxism and English role UI, route inventory, shared primitives and in-memory JWT/backend scope, complete authoritative funding/Job/storage/dispute/settlement/receipt/anchor views. P3-F04/F09/P3-N01: safe approved public directory/aggregates, no raw/foreign or public joins, shared wallet and exact integer amounts, distinct financial/execution readiness. U01-A..J extends existing acceptance evidence (reference capture, original assets, actual browser role E2E, WCAG2.2 AA target and viewport checks), no new IDs; 2s/5s/15s polling incl Admin5s candidate measured separately from unchanged 736-VU baseline. 30 FR/37 NFR preserved, normative sync and exact evidence pending.

## Task Assignment alignment (no new requirement IDs)
TV1 accepted UI Design v0.2 and selected TA-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `4620145cf0df4a4be26e554071499d303f416a38`. See [Task Assignment v0.3](PHASE3_TASK_ASSIGNMENT.md). This approves task/dependency/reviewer-routing/governance directions only, not revised-text acceptance, final specialist contracts, actual stakeholder/human approval, ACK, evidence, merge or code/runtime permission.
86 tasks mapped to existing specialist scopes; per-task requirement/test traceability in future PR, File14 exact acceptance allocation. Test-first and safety proof per slice, real role/chain/storage tests where applicable, A07C consolidated integrated benchmark/recovery after domain evidence. Keep 30 FR/37 NFR, 736-VU baseline and distinct funded profile, no fake 202 success or release authorization. G4 verification/activation separate; no new normative requirements or test results.

## Acceptance Criteria traceability alignment
TV1 accepted Task Assignment v0.3 and selected AC-D01..12 option A on 2026-12-02 (Asia/Bangkok) at PR #95 @ `37a3af5632bb6dd8f35d538e809d6c5c1a02c105`, with additional direction permitting task grouping to optimize time. See [Acceptance Criteria v0.2](PHASE3_ACCEPTANCE_CRITERIA.md). This records TV1 direction and exact previous-text acceptance, not acceptance of revised text, actual test results, specialist/independent/stakeholder approval, ACK, code, runtime, merge or deployment permission.
24 system acceptance groups/30 specialist groups, 67 requirement IDs, 86 logical task IDs/300 task-to-group links, original 225-edge/17-layer graph unchanged. Default one task/branch/PR or separately approved coherent grouping under AC-ADD-01; preserve all member IDs, external dependency order, highest risk/review, tests, owner/ACK, gate/rollback boundaries. Actual delivery PR count not frozen; no group selected or authorized. Structural checks only; all new tests NOT_RUN.
File14 reproduces all 30 FR/37 NFR mappings and 86 task acceptance groups. Preserve source IDs and original 100 API cases, no requirement or oracle removed by grouped delivery. R10 exact ADR007 baseline plus separate approved funded profile candidate, 12 planned runs; exact funded timing/action fixture and normative amendment pending, 202 not success. All source/consumer and independent approval pending.
