# Phase 3 Requirements and Traceability

**Version:** v0.2 / 2026-12-01 (scope alignment only; full matrix review pending)  
**Owner proposed:** TV1 + all owners  
**Status:** DRAFT / PROPOSED_FOR_OWNER_REVIEW / CODE_HOLD  
**Evidence:** design only; all new tests NOT_RUN.  
**Baseline:** main@ebf5b472e08d8c03705083f97d6c8254d813d95c (tree ef047766a4b103a51f8e2b21cebe7230a87a6659).

Baseline FR v1.2 (21 FR) and NFR v1.2 (33 NFR) remain binding. Existing phase tests must be repeated on integrated RC. No row implies current implementation. Proposed extension IDs are provisional until stakeholder CR acceptance and normative synchronization. TV1 approved scope direction at HEAD 80020aa (CR-D01..04); this alignment does not approve the full requirements matrix. Preserve original IDs and invariants; explicit amendment of FR-JL-01/API behavior and NFR-P03 measurement may be needed for funded asynchronous submission, not a silent change to baseline targets.

## Original functional requirements
| FR | Owner | Completion / acceptance group |
|---|---|---|
| FR-WR-01 | TV3/4 | key registry/readiness, R01 |
| FR-WR-02 | TV4 | listing validation/owner, R01 |
| FR-WR-03 | TV4/2 | capacity/pause race, R02 |
| FR-WR-04 | TV4 | catalog, reputation, R01 |
| FR-JL-01 | TV5/2 | submit and reference, R03 |
| FR-JL-02 | TV4 | strict FIFO, R02 |
| FR-JL-03 | TV1/2/4 | allocate/release/pause, R02 |
| FR-JL-04 | TV5/2 | cancel vs allocate, R02 |
| FR-JL-05 | TV1/3/5 | deterministic verified terminal/fallback, R04 |
| FR-JL-06 | TV5 | timestamps/fault taxonomy, R04 |
| FR-SR-01 | TV3/5 | key custody, R05 |
| FR-SR-02 | TV5/3 | canonical V1 tamper vectors, R05 |
| FR-SR-03 | TV3/2 | verify plus locked context, R05 |
| FR-SR-04 | TV3/1 | replay/invalid/fallback, R05 |
| FR-DP-01 | TV5/2 | eligible filing, cutoff and unique, R06 |
| FR-DP-02 | TV3/2 | protected oracle and decision, R06 |
| FR-DP-03 | TV1/2/5 | immutable evidence, retry and hold, R06/R08 |
| FR-RP-01 | TV2/4 | lifetime aggregate, R07 |
| FR-RP-02 | TV2/3 | idempotent correction, R07 |
| FR-DB-01 | TV4/5/1 | role-specific dashboards, R09 |
| FR-DB-02 | TV4/5 | authoritative refresh/poll, R09 |

## Original NFR coverage (33)
| IDs | Evidence group |
|---|---|
| NFR-P01–P05 (5) | R10: 736 concurrent active VUs, 10min ADR-007; p95 read <=2s, submit <=3s, unexpected 5xx <1%; correctness mandatory |
| NFR-R01–R08 (8) | R02/R04/R05/R06/R11: committed data survives, recovery target 120s, capacity/replay/dispute/pause and durable deadline safety |
| NFR-S01–S07 (7) | R05/R09/R12: auth/ownership, secrets, context, replay, protected oracle, redacted audit |
| NFR-D01–D08 (8) | R06/R07/R08: active identities, 23d, coupled deletion, logs, lifetime counters, corrections, hold, 7d filing |
| NFR-M01–M04, NFR-O01 (5) | R13: modular boundaries, CI, fresh setup, external config, CR first substantive response <=18h |

## Proposed Phase 3 expansion (P0 subject to approval)
| ID | Requirement | Owner / acceptance |
|---|---|---|
| P3-F01 | Authenticated wallet ownership binding; EOA-only v1 | TV3/2 B01 |
| P3-F02 | Mandatory chain-confirmed test-credit funding for new release-mode Jobs, expiring quote and idempotent submission; preserve legacy Jobs without retroactive charges | TV5/1/2 B02 |
| P3-F03 | Solidity escrow/test token, deterministic settlement/refund and conservation | TV3 B03 |
| P3-F04 | Verified evidence commitment, transaction status and verification UI | TV3/1 B04 |
| P3-F05 | Durable chain outbox/indexer, crash/reorg reconciliation | TV1/2 B05 |
| P3-F06 | Dispute-aware escrow and authorized oracle adjudication | TV3/5/2 B06 |
| P3-F07 | Required private temporary Job storage and separate durable Client-owned storage capability; explicit ownership/quota/delete and distinct retention lifecycles | TV2/5 S01 |
| P3-F08 | Inferix-referenced complete responsive role UI, live backend | TV1/4/5 U01 |
| P3-F09 | Provider wallet/registry references and reputation display | TV4/3 B01/U01 |
| P3-N01 | No value, no mainnet, secret separation, immutable metadata disclosure | TV3 B07 |
| P3-N02 | External RPC/storage latency does not block DB locks or scheduler | TV1/2 B05/S02 |
| P3-N03 | Conservation, reorg handling, bounded retries, no double payout | TV3/1 B03/B05 |
| P3-N04 | Reproducible local/testnet release and deployment-only Phase 4 | TV1 R14 |

P3-F07 dual storage capability is required by MA-D4/CR-D01; explicit Client usage may be optional, but the capability is not. Quota, copy/export, delete, backup and exact model remain pending. CR-D03 accepts permanent public-chain metadata in principle; D15 exact minimization and separate financial metadata retention policy still require approval. Any removal of approved scope requires explicit change decision; cannot mark incomplete feature PASS. Every test maps to code SHA, environment, run ID, logs and reviewer.
