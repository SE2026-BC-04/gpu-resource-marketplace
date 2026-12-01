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
| B06 | settlement vs filing at boundary, upheld correction/refund, rejected payout as policy, open hold, chain outage after resolution; no early/duplicate transfer |
| B07 | chain allowlist/mainnet refusal, secrets separated, audit redaction, no personal/receipt data on-chain, privacy/permanence disclosure |
| S01 | cross-tenant object/URL denial, oversized/traversal, quota races, digest, orphan/failed delete recovery, retention hold, separate durable delete |
| S02 | storage outage/restart, restore and backlog, no scheduler lock or capacity leaks |
| U01 | owner-approved Inferix reference screenshots and responsive role routes; full E2E without manual DB edits, keyboard/contrast/loading/error/empty, no hardcoded metrics |

## Mandatory integration scenario
Worker lists resource -> authenticated Client links wallet -> quote -> test token funding/binding canonical confirmation -> admitted QUEUED -> FIFO allocate -> simulated dispatch -> valid signed receipt -> terminal and GPU release once -> commitment confirmed -> eligible dispute filed and resolved -> effective reputation correct -> authorized settlement/refund once -> visible dashboard and history -> retention/hold lifecycle. Repeat for success, worker fault, job/system fault, cancellation, invalid receipt, duplicate callback, chain unavailable/reorg and restart. No actual GPU claim.

Evidence row per case: ID, requirement, owner, exact SHA/tree, dependency versions/chain ID/contract addresses, test command, fixture, start/end, expected/actual, log/artifact URL, PASS/FAIL/NOT_RUN/BLOCKED, reviewer. Mandatory safety failures block release regardless of test count; NFR numeric targets assessed per approved baseline (no silently changed thresholds).
