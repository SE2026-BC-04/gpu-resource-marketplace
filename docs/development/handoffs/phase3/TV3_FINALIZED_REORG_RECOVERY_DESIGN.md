# TV3 design: finalized-reorg recovery, stale PAID projection, orphaned fund

agent-assisted, not a human review.

Status: architecture and earlier T1/T2 evidence are documented; no recovery mutation is authorized. The TV1 direction
`DEC-P3-FINALIZED-REORG-G3-DIRECTION-01` authorizes only the named code-only slices described in section 0 below,
conditional on approved contracts and existing privileges. This document changes no migration, grant, ACL, manifest,
parameter or activation. Existing detection T1/T2 has author evidence below.
Delivery C-ACC (legacy C05C). Original base a49fad0b; updated 2026-12-21 against local
83af87ba56b7585cc9d5da356a3f1e2ce03c0307 / tree 66b24f899a286980d8c7ca1087e98fd0600db97d.
Authority source paths below are unchanged versus live #338 bcfeb3b8ed646fa16a2e0a24db8008e328f4e809 /
tree 1cf871f7728f0cb6234d05958385cf38d06b34ad. Corrections read:
[TV3 7917270526](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/338#issuecomment-7917270526),
[TV5 7917596786](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/338#issuecomment-7917596786).

## 0. Decision overlay and implementation boundary (2026-12-22)

The supplied TV1 direction authorizes TV3 to implement code-only R-A2 gates 2–4, a read-only R-B reconciler/report,
and scoped dependency guards where approved contracts and existing privileges suffice. This supersedes the earlier
blanket “proposal only” wording in §6 for those explicitly named code slices. It does not authorize all of G3, a
schema/ACL change, recovery apply, epoch persistence, reset/unquarantine, action reopening, refund/reversal, T10
successor apply, or production activation. TV2 owns SQL/ACL G3-1/G3-2, resolver P2 and shared fence/lock ordering;
TV5 owns runtime composition, stream startup, drain and in-flight send reconciliation. TV1 retains design and
acceptance decisions.

The permission is conditional on real canonical contracts and existing approved database privileges. The current
source inspected on the local #338 candidate does not provide a complete affected-inventory reader or a typed
canonical-finality proof port for an R-B report. Relay `authorize_send` queries quarantine only for the action's own
`(chain_id, target_contract, deployment_id)`; settlement checks only the intent's stored stream. Neither path receives
a validated per-contract dependency set from the manifest, and no reviewed multi-stream fence/lock contract or proof
that existing roles may read all required checkpoints is present here. A Python-only helper cannot close those DB races
or replace G3-2. Therefore R-B implementation and multi-stream NV14 guards are **authorized in principle but blocked at
the exact source/privilege seam** until TV2 supplies the read/pin/lock contract and TV5 supplies validated stream
identities. Do not fabricate a deployment pin or infer a shared `deployment_id`.

R-A2 code that only expresses established pure predicates may proceed once it consumes actual validated
`DeploymentKey` values; no new persistence or business mutation is allowed. R-B evidence still requires a complete
affected inventory, canonical finalized proof tied to exact stream/generation/manifest, MATCH/MISMATCH/UNKNOWN,
sticky quarantine/fail-closed unknown, canonical deterministic report bytes and hashes, and conservation at one
verified block. Native T3–T5 are NOT_RUN until those contracts are available. T6–T9 needing transactional dependency
fences are BLOCKED/NOT_RUN; T7 additionally waits for TV2 G3-2. Existing T1/T2 evidence is reused with its single-node
limitations and is not reclassified as production reorg proof.

No recovery or dependency implementation is accepted by this addendum. It records the authorization boundary and
the exact missing contract for subsequent review.
Owner decision: DEC-P3-TV3-CUSTODY-SBOM-READER-04, section "FINALIZED_REORG / orphaned fund"
(PR 338, comment 7915193004). TV3 leads this design; TV2 owns DB transactional invariants; TV5 owns runtime drain/ops.

Convention: `[INFERENCE]` marks a statement that was not proven by running code or by a cited line. `[OPEN]` marks a
question that needs a named owner. `[G3]` marks a change that needs a migration or an ACL and therefore a G3 request.
No finality threshold, schema, ACL, parameter or manifest value is invented here; every such value stays
PENDING_PARAMS or an `[OPEN]` question.

## 1. Observed current behaviour (rechecked on the revision above)

Paths are under `backend/` unless stated.

### 1.1 Detection and sticky quarantine

- O1. A stored quarantine is sticky in the Indexer: `src/gpu_marketplace/chain_index/indexer.py:284-285` raises
  `STREAM_QUARANTINED` before any RPC progress; the same check follows each applied batch at `:353-354`, and a readback
  after an unknown commit at `:263-265` and `:278-279`.
- O2. A finalized reorg is detected by hash continuity only: the stored checkpoint block hash is compared with the
  canonical block of the same number (`indexer.py:286-288`); the last block of every RPC batch is rechecked before the
  database transaction (`:307-309`); the checkpoint after `apply_finalized` is rechecked (`:366-369`); the deployment
  block is rechecked before initialization (`:234-235`). Each mismatch calls `_quarantine(..., "FINALIZED_REORG")`.
  Detection does not need any particular event: a block with no log at all still moves the checkpoint hash.
- O3. `_quarantine` (`indexer.py:464-488`) writes through the store and always ends by raising
  `ChainIndexFault(reason)`. The store write is `PostgresChainIndexStore.quarantine`
  (`src/gpu_marketplace/repositories/chain_index.py:411-427`): first reason stays, `generation + 1`.
- O4. Quarantine is final in the schema. `migrations/versions/0020_chain_index_schema.py:8` ("a quarantine is final");
  the checkpoint guard (`:326-339`) refuses any UPDATE whose OLD row has `quarantine_reason` set; no role has DELETE
  (header `:21`); `chain_blocks` and `chain_events` take no new row at or below a checkpoint or after a quarantine
  (`:248` `_FROZEN_HISTORY`); `fn_chain_escrows_guard` (`:342-360`) refuses every INSERT/UPDATE of `chain_escrows` of a
  quarantined stream and allows only forward state steps (1 to 2 or 4, 2 to 3 or 4) otherwise. Therefore, today, there
  is no in-place un-quarantine, no rewind and no way to move a `PAID` projection back to `BOUND` without a schema
  change. `[INFERENCE]` on the last clause: derived from the guard text, not exercised by a test in this task.
- O5. The Indexer decodes `EscrowFunded`. `event_topics_from_cabi` maps `EscrowFunded` to kind `Funded`
  (`indexer.py:145-151`) and `_decode` projects it (`:601-604`, state 1 in `chain_escrows`). So the statement that the
  Indexer "projects Bound/Paid/Refunded, not Funded" (`tests/test_fund_reorg_conservation_native.py:173`, W47 report)
  does not match the source.
- O6. Correction: W47 f3's contrary observation was a sequential harness artifact. In
  `tests/test_orphaned_fund_stream_native.py`, T1/T2 show that JobEscrow run ALONE detects an orphaned finalized fund
  checkpoint and quarantines FINALIZED_REORG, as does ComputeToken independently. Either order works when the harness
  catches each fault. Source 5604af4f; W60_t1.md and W60T1_run.log record 6 author-native PASS on PG16.15 + Anvil1.10.1;
  not independently rerun here, not native CI. The later unconfigured run skipped all 6. Single-node snapshot/revert,
  no transaction re-inclusion or production consensus proof. A stream not yet run retains its healthy checkpoint.
- O7. W43 r2/r7 (`tests/test_relay_indexer_reorg_native.py:168`, `:388-415`): after an orphaned indexed settle block the
  stream is quarantined, the orphaned rows are kept, `authorize_send` refuses, the action stays PENDING, and the DB
  projection stays `PAID` while the chain says `BOUND` (assertion at `:408-410`). W43 characterised this as "not
  endorsed". The W43/W47 evidence is one Anvil node rewinding itself (disclosed in both reports).

### 1.2 Who stops when a stream is quarantined

- O8. Relay: `authorize_send` (`src/gpu_marketplace/repositories/chain_relay.py:642-690`) refuses on lane quarantine
  (`:652`), action quarantine (`:661`) and `STREAM_QUARANTINED` (`:662-669`). The stream tested is exactly the action's
  own `(chain_id, target_contract, deployment_id)`. A SETTLE or BIND action targets JobEscrow, so a quarantine of the
  ComputeToken stream alone does not stop it `[INFERENCE]` from the `WHERE` of `:663-667`.
- O9. Close: `close_action` refuses on a quarantined checkpoint and answers `INDEXER_BEHIND` when the checkpoint is below
  the proof block (`chain_relay.py:442-477`); the DB guard of `chain_actions` (`0022_chain_relay_schema.py:296-316`)
  refuses a close unless a non-quarantined checkpoint at or above the close block exists.
- O10. Admission: `fn_admit_intent` (`src/gpu_marketplace/common/admission_capability.py:198`, installed by
  `0026_b_admit_admission.py`) reads the pinned JobEscrow stream (`fn_job_escrow_pin`, `:70-80`), returns
  `TRUSTED_STATE_FAILURE` when that checkpoint is quarantined (`:359-363`) and requires `chain_escrows.state = 2` with a
  binding event (`:364-375`). It looks at no other stream for the fund path `[INFERENCE]` from the quoted region.
  The pin function body is installed by the deployment from the validated manifest; no row means not pinned and
  admission refuses (`:68-69`).
- O11. Settlement decision: `src/gpu_marketplace/repositories/settlement.py:95-104` and `:333-345` return
  `EVIDENCE_UNAVAILABLE` for a missing, quarantined or not fresh checkpoint, `NOT_FUNDED` for `state = 1`, and
  `CONFLICT` for any state other than `BOUND` with a binding event.
- O12. Explorer readback: `src/gpu_marketplace/repositories/network_explorer.py:127-150` reports the stream as
  `QUARANTINED / CHECKPOINT_QUARANTINED` instead of the escrow rows (read to `:150` only).
- O13. Duplicate-action keys that matter for recovery: `uq_chain_actions_action (chain_id, target_contract,
  deployment_id, action_id)` (`0022_chain_relay_schema.py:148`) and `uq_chain_actions_obligation (kind, obligation_id)`
  without deployment (`:165`).

### 1.3 What is not observed

- No code path writes to a quarantined stream, rebuilds a stream, or records an operator decision. `[INFERENCE]` from
  a search of `src/` for `quarantine` (only the files cited above write or read it) and the 0020 header.
- Production multi-stream startup has not been observed. TV5's exact #336
  d6d5f6b7952f3b4a14ded4dff3b066af26bae4ac review confirms one configured stream per runner only.

### 1.4 Reader and authority inventory

Search executed on the source revision above: `rg -n -i chain_escrows backend/src backend/migrations/versions --glob '*.py'`,
then repository-wide `chain_escrows|ChainEscrow|ChainEscrows` excluding tests, dependencies and docs. All direct row reads,
ORM and generated SQL hits are accounted for below; no additional view/function reader was found. This is a textual
source inventory, not native quarantine test evidence. Paths are relative to backend/.

| Authority path / file:line | Checkpoint/quarantine gate | Failure mode / remaining gap |
|---|---|---|
| Projection writes `src/gpu_marketplace/repositories/chain_index.py:231-255` | Batch stream fence; 0020 projection trigger | UPDATE reads prior state; trigger refuses quarantine/illegal state. PAID cannot roll back to BOUND; rebuild is G3-blocked. |
| Projection guard `migrations/versions/0020_chain_index_schema.py:342-365` | Checkpoint quarantine refuses INSERT/UPDATE; forward edges only | Same-stream gate only, no recovery exception. |
| Admission `src/gpu_marketplace/common/admission_capability.py:359-375` (installed by 0026) | Pinned JobEscrow checkpoint absent/quarantined -> TRUSTED_STATE_FAILURE; stream fences :258-274; BOUND terms and BIND proof | Separately checks pinned GPURegistry :330-355. Does not check ComputeToken. G3-2 adds dependency pin/check while preserving registry checks. |
| Deferred `fn_escrow_intents_admitted_consistency`, `common/admission_capability.py:121-153` | Trigger itself reads BOUND terms without checkpoint check | Normal fn_admit_intent supplies the fence/gate; not independently quarantine-safe. G3-2 must add a backstop or prove all privileged mutation paths share the gate. |
| Funded Job consistency `common/admission_capability.py:156-177` | Indirect ADMITTED intent check | Transitive admission authority, no direct chain_escrows read or independent chain freshness proof. |
| Settlement `repositories/settlement.py:95-104,333-345` | Shared stream fence; absent/quarantined/not fresh -> EVIDENCE_UNAVAILABLE; FUNDED -> NOT_FUNDED, other non-BOUND -> CONFLICT | Target JobEscrow only. R-C3 must check dependencies under the canonical lock order. |
| SETTLE DB backstop `migrations/versions/0027_settlement_obligation.py:139-207` | Pre-held fences, positive finite age bound, joined checkpoint/block, quarantine NULL, BOUND terms, canonical BIND | Re-judges evidence independently but only target stream. Include in G3-2; Python-only changes leave this backstop incomplete. |
| Relay close `repositories/chain_relay.py:442-477`; SQL close guard `0022_chain_relay_schema.py:296-316` | Target stream lock/checkpoint/proof; absent/behind -> INDEXER_BEHIND, quarantine -> REFUSED; SQL guard checks checkpoint | Indirect event/action authority; no direct escrow SELECT. Need dependency checks at close too. Successor checkpoint cannot close an old quarantined action. |
| Relay send `repositories/chain_relay.py:642-688` | Lane/action quarantine plus existing target checkpoint quarantine -> STREAM_QUARANTINED | Query looks only for quarantined rows: missing checkpoint does not trigger this refusal. ComputeToken-only quarantine is not consulted for BIND/SETTLE. Proposed dependency gate must refuse missing/unknown and coordinate stream fence/drain; DB check cannot retract an external send already in flight. |
| Explorer `repositories/network_explorer.py:90-96,113-176` | Read-only REPEATABLE READ snapshot; absent checkpoint -> PENDING; quarantined -> QUARANTINED with no escrow page | Same-stream snapshot gate only. Define dependency-loss status; historical diagnostics must not become business authority. Concurrent quarantine cannot revoke an already captured snapshot. |
| ORM/export `domain/chain_index.py:158-177`, `domain/__init__.py:7,38`; port `chain_index/ports.py:107` | Definitions only | No additional ORM authority reader found. Future consumers need inventory coverage. |
| Catalog/grants `0020_chain_index_schema.py:52-84`, `0022_chain_relay_schema.py:93,516`, `common/admission_capability.py:569` | Metadata only | SELECT permission is not a checkpoint gate; not business row reads. |

No direct quote-side chain_escrows reader was found. TV1 must decide whether any pre-fund quote phase needs a gate;
do not invent dependencies for an unrelated phase. Per-path native quarantine tests remain NOT_RUN in this design task.

## 2. Requirements

### R-A. Controlled operator recovery of a quarantined stream (decision item 1)

- R-A1. A quarantined stream stays quarantined and fail-closed until a recovery completes. No automatic retry, no
  automatic un-quarantine, no generic wipe or reset, no "reset" verb that accepts only a stream key.
- R-A2. A recovery is one named, reviewed operation with these ordered gates; a failure at any gate leaves the
  quarantine untouched:
  1. Freeze: confirm the quarantine reason and generation of every stream of the manifest; stop and drain the lanes of
     the affected actions (TV5, `[OPEN]` mechanism).
  2. Canonical proof: for the affected block range, obtain the canonical block hashes at a finalized height (the
     finality rule is the deployment's PENDING_PARAMS value, not a number chosen here), the manifest
     (chain id, contract addresses, deployment id) and the first block whose stored hash differs from canonical.
  3. Inventory (read-only): every stored block, event, escrow row, action, attempt, intent, job and obligation that
     depends on the affected range or stream, with the dependency map of section 2 R-C3.
  4. Reconcile: classify each affected escrow and action as MATCH, MISMATCH (DB value and chain value), or UNKNOWN.
  5. Authorization: a request that names the inventory hash, the canonical proof hash, the classification summary and
     the exact step to take; approved by a reviewer other than the requester (D3 item 3: operator/reviewer split).
  6. Apply: only the approved step, idempotent, with a durable audit record written in the same transaction as the
     effect. Replay of the same request is a no-op that returns the same result.
  7. Verify: conservation and no-duplicate-effect checks (R-A5), then explicit reviewed activation.
- R-A3. The report of gates 2 to 4 is a canonical, hash-addressed document built only from the database and from RPC
  reads; it never carries a key, token or oracle record. Two runs over the same chain state give the same bytes.
- R-A4. Recovery never deletes or edits `chain_blocks`, `chain_events`, `chain_escrows`, `chain_actions`,
  `chain_tx_attempts` or any signed evidence of the quarantined stream. Those rows are the immutable evidence.
- R-A5. Conservation and no-duplicate-effect proof before activation: on chain `payer + payee + held == totalSupply`
  at the verifying block; in the database no obligation has two live actions (`uq_chain_actions_obligation`), no action
  has two accepted attempts, and every PENDING action of the affected streams is either re-proven against canonical
  state or explicitly superseded by the approved request.
- R-A6. In-place repair is blocked by O4. A successor projection/recovery epoch is PROPOSED, not executable on the
  current schema. The earlier claim that the event PK makes successor replay a no-op was wrong: the global PK blocks
  storing the same event under another stream. Section 3.2 gives the constraints. Preserve the original stream/proof;
  TV2/TV1 must decide event provenance, successor identity and obligation disposition before implementation. Neither
  arbitrary deployment_id replacement nor ON CONFLICT DO NOTHING is a recovery plan. `[G3]`.
- R-A7. Existing PENDING or closed actions of the quarantined stream keep their obligation slot
  (`uq_chain_actions_obligation`), so a successor stream cannot silently create a second SETTLE for the same
  obligation (good, O13). The same property means such an action cannot be closed or superseded while the old
  checkpoint is quarantined (O9), so the recovery needs an explicit, audited path to settle that action's fate.
  That path is a DB write on a guarded table and is `[G3]`.

### R-B. `chain_escrows` projection stays PAID while the chain says BOUND (decision item 2)

- R-B1. A `chain_escrows` row of a quarantined stream is never business authority. Every reader must refuse or degrade
  when its stream checkpoint is quarantined. Existing proven readers: `fn_admit_intent` (O10), settlement decision
  (O11), `close_action` (O9), explorer (O12). Requirement: inventory every other reader (`rg chain_escrows`,
  including SQL functions and triggers such as `fn_escrow_intents_admitted_consistency`,
  `admission_capability.py:121-153`, which reads `state = 2` without a checkpoint check but runs inside the admit
  function that checks it `[INFERENCE]`), and add a test per reader that a quarantined stream is refused. Any reader
  found without a gate is a defect to raise, not to patch here.
- R-B2. Mismatch detection is not done by the Indexer (it detects the block fault, O2). A read-only reconciler
  (code only) reads, for each escrow of a quarantined stream, the chain state at a finalized height through the
  existing `getEscrow(bytes32)` view (`contracts/src/JobEscrow.sol:232`) and classifies:
  MATCH, MISMATCH (DB state, chain state), UNKNOWN (RPC error, height not final, unexpected shape). The reconciler has
  no write capability to `chain_escrows`, `chain_actions` or any business table.
- R-B3. UNKNOWN blocks. A MISMATCH or UNKNOWN escrow keeps every dependent admission, BIND, settle and readback closed.
  No fabricated "fresh" result is returned to a client or to the Manager.
- R-B4. No automatic reversal, payment or refund. There is no code path from the reconciler or from the recovery gates
  to `chain_actions` INSERT, to the relay, or to any signer. A new action after recovery follows the normal builders and
  the normal gates.
- R-B5. Evidence preservation: the stale `PAID` row, its events and its blocks stay; the reconciler output is an
  addition, never a replacement. `[OPEN]` where the classification is stored durably (see R-A2 gate 6 and the TV2
  question about the audit location).
- R-B6. Tests of mismatch, unknown and replay: section 5, T3 to T5.

### R-C. Orphaned finalized fund fails closed for the JobEscrow authority, not only ComputeToken (decision item 3)

- R-C1. Detection needs no new code. T1/T2 author-native evidence (O6) shows that JobEscrow and ComputeToken each
  detect the orphaned finalized fund block independently through checkpoint hash continuity. EscrowFunded is decoded
  and projected already (O5). Six native author PASS are single-node rewind evidence; production reorg remains NOT_RUN.
- R-C2. Independent scheduling must prevent one stream fault from suppressing the others. TV5 7917596786 confirms
  create_postgres_escrow_indexer_runner binds one indexer_config.stream/store/indexer to one INDEXER runner on exact
  #336 d6d5f6b7. There is no verified multi-stream fanout/startup. One configured stream per runner is source-confirmed;
  an independently running production runner for every manifest stream remains NOT_VERIFIED. T2 tests harness isolation,
  not deployment topology. TV5 must provide startup inventory and fault/restart evidence before this requirement closes.
- R-C3. Manifest-scoped dependency gate. Because a stream that is quarantined late (or not yet run) leaves its own
  checkpoint healthy, fund-derived authority must also check the streams it depends on. Proposed dependency map,
  `[OPEN]` for TV1/TV2 approval, not decided here:
  - admission, BIND, SETTLE and escrow readback depend on {JobEscrow, ComputeToken} pinned by the validated manifest;
  - MINT_CLAIM (faucet) depends on {ComputeToken};
  - anchor actions depend on {ResultAnchor}; provider registration on {GPURegistry}.
  Stream sets come from validated per-contract manifest pins, never a guessed shared deployment_id. The token can refer
  to a prior manifest; resolve each actual stream identity, deduplicate and deterministically order its fences. Preserve
  admission's existing GPURegistry dependency as well. These are proposed maps, not approval or changed production code.
  Unrelated streams do not gate each other: a quarantined ResultAnchor stream must not stop BIND.
- R-C4. Code-only part: (a) `authorize_send` and `close_action` consult the dependency set of the action kind instead
  of the single target stream (`repositories/chain_relay.py:660-669`, `:442-477`); (b) the settlement decision consults
  the same set (`repositories/settlement.py:333`); (c) the Manager precheck of admission may read the set, but it is
  advisory, because the invariant owner is the DB function.
- R-C5. `[G3]` part: `fn_admit_intent` and the pin function carry the authoritative admission gate (O10). Making the
  DB function check the second stream needs changed functions and an additional pin; the deferred consistency trigger and 0027 SETTLE backstop also need
  explicit disposition (section 1.4). This is a migration and an ACL
  review for the pin owner path. This cannot be done by code in `src/` alone.
- R-C6. Required proofs (native, section 5): no new fund-derived admission or BIND, no unsafe settlement, no duplicate
  action, correct conservation, unrelated streams keep working, above-finality reorg behaviour of W43 r1/r4/r6 is
  unchanged.

## 3. Smallest change, files, and what needs G3

| Req | Smallest change | Files it would touch | Code only | Needs migration/ACL (G3) |
|---|---|---|---|---|
| R-A2 gates 2-4 | read-only inventory + canonical-proof + reconcile report module and CLI | new `src/gpu_marketplace/chain_index/recovery_report.py`; new tests | yes | no |
| R-A2 gates 5-6, R-A6, R-A7 | authorization record, durable audit, successor stream or epoch, supersede-action path | schema and guard functions (TV2), repository method (TV2/TV3) | no | YES (G3-1) |
| R-B1 | per-reader quarantine refusal tests; fix any reader found open | `tests/` only first; `src/` per defect | yes | SQL guard changes require G3-2; current gaps listed in 1.4 |
| R-B2-B5 | read-only reconciler over `getEscrow` | same module as R-A2; no repository write | yes | no (audit storage of the result: G3-1) |
| R-C1 | no change; prove with T1 | existing T1/T2 author-native evidence; no additional run needed here | yes | no |
| R-C2 | production startup inventory and isolation proof (one configured stream per runner exists) | TV5 composition/startup | not TV3 | separate runtime approval; no assumed migration |
| R-C4 | dependency-set gate in relay and settlement | `repositories/chain_relay.py`, `repositories/settlement.py`, a small dependency-map value from the validated manifest | yes | no, provided the stream set is read with existing SELECT rights `[INFERENCE]`: Manager and relay read `indexer_checkpoints` today (`0020` RUNTIME_GRANTS `:81-85`, `0022` grants `:82`) |
| R-C5 | dependency checks in admission, deferred consistency/0027 backstops and manifest pins | `common/admission_capability.py`, a TV2-owned new revision after the then-current accepted head (coordinate candidate `0031`) | no | YES (G3-2) |

### 3.1 Exact G3 request text (drafts for the lead; nothing is submitted)

G3-1, recovery and audit path:

> G3 request (TV3 with TV2). Scope: a controlled operator recovery path for a quarantined chain-index stream, as
> required by DEC-P3-TV3-CUSTODY-SBOM-READER-04. Needed because migration 0020 makes a quarantine final (checkpoint
> guard refuses any UPDATE of a quarantined row, no DELETE grant) and the chain_escrows guard refuses writes for a
> quarantined stream, so neither an in-place repair nor a closure of a PENDING action of that stream is possible.
> Requested delta, to be designed by TV2 and not fixed by TV3: (1) a durable, append-only, hash-addressed record of the
> recovery request, the operator and a distinct reviewer, the inventory hash, the canonical-proof hash and the
> outcome; (2) a rule for the successor stream identity or epoch, with the old stream kept immutable; (3) a guarded,
> idempotent path to settle the fate of PENDING and closed actions of the old stream without a duplicate obligation
> (uq_chain_actions_obligation stays); (4) the privilege model: no new runtime role with generic UPDATE/DELETE, EXECUTE
> only for a named operator-owned definer, no grant to API, Manager or Simulator. Stated non-goals: no automatic
> unquarantine, no generic wipe, no change of finality parameters, no key or manifest change, no activation. Questions
> for the table-count rule of AGENTS.md: whether the audit record is a new table or an existing audit surface; TV3 does
> not decide it. Include the event-identity/FK blockers in section 3.2. Evidence: this design, T1-T10 plan and O4 citations.

G3-2, manifest-scoped fund gate in the admission function:

> G3 request (TV3 with TV2). Scope: fn_admit_intent (revision 0026) currently refuses on the quarantine of the single
> JobEscrow stream returned by fn_job_escrow_pin. Request: extend the same function so that a funded admission also
> refuses when any other stream of the same validated manifest named in the approved dependency map (ComputeToken is
> the proposed minimum) is missing or quarantined, using a second manifest pin installed by the deployment in the same
> way as fn_job_escrow_pin (inert when unpinned); TV2 must specify owner EXECUTE privileges and confirm the minimum ACL
> delta. Include the deferred consistency trigger, 0027 SETTLE backstop and SQL close authority identified in 1.4/3.2.
> No new runtime role, no change of stream scheduling or threshold is proposed. Coordinate a new revision after the
> then-current accepted head, including candidate 0031 compatibility. Evidence: tests T6-T8 and O10; TV1 approves the map.

### 3.2 Feasibility check and refined G3 draft (not submitted)

- **Successor identity:** 0020 keys checkpoints/blocks/projections by (chain_id, contract, deployment_id), but checkpoint
  identity and old quarantine cannot change (:326-339). Manifest validation checks constructor deploymentId_ against
  the pinned manifest (`common/a_rpc_manifest.py:573-598`); a DB-only invented deployment_id must not masquerade as a
  redeployment or change quote/action domains. A separate recovery epoch or equivalent projection identity is a TV2/TV1
  design decision, not code-only work.
- **Event uniqueness:** `0020_chain_index_schema.py:143-147` has global PK (chain_id,tx_hash,log_index), a stream UNIQUE
  key and stream/block FK. Initialization changes also use the global event key (:224). Replaying an unchanged event
  into a successor collides with retained evidence; skipping that INSERT leaves successor-stream FK/projection proof
  unsatisfied. A transaction re-included on a replacement chain may keep its tx/log identity while its block changes.
  TV2 must model immutable observations/inclusions and canonical projection references explicitly. Existing schema does
  not prove this is possible; do not relax uniqueness or discard old evidence here.
- **Obligation uniqueness:** 0022 :148 action uniqueness is deployment-scoped, but :165-166 obligation uniqueness is
  (kind,obligation_id) for BIND/SETTLE/PUBLISH with NO state predicate. Closed actions also retain the slot. New deployment
  identity cannot free it. Existing close guards require a healthy old target checkpoint; action identity/terminal guards
  preclude generic retarget/reopen. Decide audited disposition linked to the original obligation, keeping exactly one
  effective effect. No second obligation ID, blanket waiver or deletion to work around the index.
- **Replay/idempotency:** current healthy-stream batch replay reconciliation is not successor recovery evidence.
  Require the recovery request ID + immutable manifest/proof/inventory hashes + expected generations to identify one
  plan; repeated identical request returns the recorded outcome, conflicting plan or changed canonical proof refuses.
  A crash at any step must reconcile committed effects before any retry. UNKNOWN never becomes implicit success.
- **Transaction boundary:** collect RPC proof without business locks, then lock/revalidate the approved generation,
  manifest and dependency set, apply only a reviewed G3 step and audit it atomically. TV2 owns order of stream fences,
  Worker/intent/Listing/Job/action/lane locks; no new reverse edge. TV5 must prove quiesce/drain and handling of in-flight
  unknown sends. Restart must remain quarantined until explicit reviewed activation after conservation/idempotency proof.
- **Conservation evidence:** the existing payer+payee+held == totalSupply oracle is valid for the closed test fixture.
  For a production inventory include all affected balances and outstanding obligations; do not extrapolate a three-party
  equality to a token deployment with other holders or donations. Use one verified block and preserve every input hash.

Candidate choices for TV1/TV2 (none approved):

| Shape | Benefit | Cost / decision needed |
|---|---|---|
| Separate recovery epoch under the real deployment identity | Keeps on-chain manifest identity truthful and old stream immutable | Requires G3 schema/FK/uniqueness redesign and an explicit canonical-inclusion relation for colliding events |
| New physical deployment and new manifest | Existing deployment-key separation can be reused | Changes on-chain identity and signing/action domains; does not release the global event or obligation keys; TV1 must approve an actual redeployment and disposition |
| Read-only reconciliation with quarantine retained | Preserves evidence and prevents duplicate effects while decisions are pending | Restores no business authority; needs operator path and later G3 for any apply/activation |

The last choice is the only one possible without a schema/ACL change; it is diagnostic, not recovery. TV1 must choose
whether any recovery is authorized, its epoch/identity and approval model; TV2 must provide exact G3-1 SQL, collision
and obligation handling; TV5 must show drain and manifest startup evidence. Code-only dependency checks cannot replace
the G3-2 DB admission and SQL backstops.

**G3-1 refined request:** decide recovery epoch/identity without spoofing on-chain deployment; event inclusion/projection
provenance that retains colliding original observations; durable append-only request/proof/inventory/decision/outcome
records and distinct operator/reviewer; guarded disposition of old pending/closed obligations without duplicate effects;
minimal EXECUTE capability, no generic UPDATE/DELETE and no new runtime grants. TV2 supplies schema, compatibility,
rollback and audit surface/table-count analysis. TV1 decides L2/L3/table-count impact. No approval is inferred.

**G3-2 refined request:** authoritative manifest dependency pins and deterministic fencing in fn_admit_intent; explicit
coverage of deferred admitted consistency and 0027 SETTLE backstop plus SQL close authority; missing/stale/quarantined/
unknown dependency refuses. Preserve existing registry gate. TV2 decides minimum function/grant delta; TV1 approves
per-operation map; TV5 supplies validated pins, startup/drain and private runtime evidence. Python relay/settlement and
read-only reconciler/report work can be code-only only if existing privileges suffice and contracts are approved.
All mutation, unquarantine, wipe, retry automation and activation remain outside this document's authorization.

## 4. Behaviour that must not change

- Above-finality reorg: the Indexer does not see it; the relay re-sends the same stored signed transaction (W43 r1, r4,
  r6). No gate of this design may turn that case into a quarantine.
- Existing guards of O4, O8, O9, O10, O11 keep their results; the new gates only add refusals.
- ADR-004, ADR-005 and the C-ABI are untouched; no signer, key or custody change; all finality and freshness values
  stay PENDING_PARAMS.

## 5. Native PostgreSQL + Anvil test plan

All tests run against a real PostgreSQL 16 disposable cluster and Anvil, with the same harness and the same
disclosures as W43/W47. T1/T2 exist with attributed author-native evidence (O6); T3-T10 remain NOT_RUN.

| ID | Req | What it does | Expected |
|---|---|---|---|
| T1 | R-C1 | orphan a fund block after all streams have indexed it; run the JobEscrow stream ALONE (each stream in its own try) | each of ComputeToken and JobEscrow quarantines `FINALIZED_REORG` by itself; JobEscrow does so without relying on any ComputeToken fault; if not, that is a defect finding |
| T2 | R-C2 | T1 variant: run order reversed, and a fault in one stream does not stop the next stream's run | both streams quarantined regardless of order |
| T3 | R-B2 | W43 r7 setup (PAID projection, chain BOUND); run the reconciler | one MISMATCH (DB PAID, chain BOUND); `chain_escrows`, `chain_actions` and `chain_events` row counts and bytes unchanged; nothing sent |
| T4 | R-B3 | reconciler with the RPC returning an error or a non-final height | UNKNOWN; dependents stay closed; no fabricated result |
| T5 | R-B5 | run the reconciler twice, and after a restart of the process | byte-identical report; no new row anywhere |
| T6 | R-C3/C4 | quarantine only ComputeToken, JobEscrow healthy, a BIND/SETTLE action PENDING | `authorize_send` refuses (new gate); settle decision `EVIDENCE_UNAVAILABLE`; no send |
| T7 | R-C5 | same state, call `fn_admit_intent` for a new intent | refuses `TRUSTED_STATE_FAILURE` (after G3-2); before G3-2 this test documents the gap and is expected to show the admit succeeding `[INFERENCE]` |
| T8 | R-C6 | quarantine ResultAnchor only | BIND, settle and MINT_CLAIM paths are not refused by it (isolation) |
| T9 | R-A5 | conservation and duplicate-effect checks across T1, T6 and a replay of the fund calldata | `payer + payee + held == totalSupply` at each step; `EscrowAlreadyUsed` on replay (as W47 f4); no second action for one obligation |
| T10 | R-A6/A7 | (after G3-1) rebuild into a successor stream from the deploy block, run twice | second run a no-op; old stream rows byte-identical; reviewer-less request refused; request replay returns the same result |

### 5.1 What single-node and multi-node evidence each prove (honest statement)

- Single node (as W43/W47): `evm_snapshot`/`evm_revert` plus new empty blocks. It proves that the Indexer sees a
  different hash for an indexed height, that quarantine and every gate react, that conservation holds on the chain's
  own rules, and that the above-finality case is invisible. It does NOT prove: re-mining of the reverted transactions
  (reverted transactions are dropped, not re-included), competing blocks with the same parent and different content, a
  real fork choice, or network behaviour.
- Two-node variant `[INFERENCE]`, feasibility not verified: two Anvil instances start from the same dumped state
  (`anvil_dumpState`/`anvil_loadState`), mine different content, and the test switches the RPC URL the Indexer reads. It
  would additionally prove that the Indexer and relay handle a replacement chain that re-includes the same or different
  transactions at the same heights. It still proves nothing about real consensus, peer gossip, finality gadgets or
  deep-reorg probability on a public network; those stay NOT_RUN and out of scope.
- Neither variant supports a claim about the production finality depth, which is PENDING_PARAMS.

## 6. Order of work

1. T1/T2 author evidence settles O6 and R-C1: no detection code change. Do not rerun valid evidence needlessly.
2. R-B1 reader inventory and tests (T3-T5 reconciler read-only module, code only). Raise any open reader as a defect.
3. TV1 approval of the dependency map (R-C3), TV2/TV5 answers below.
4. R-C4 code gate in relay and settlement with T6, T8, T9. Code only; behaviour above finality unchanged.
5. G3-2 (admission function) then T7.
6. G3-1 (recovery path) then the apply gates and T10. No live recovery before TV5 drain is designed and rehearsed on a
   disposable chain.

Steps 1-4 are proposals within their scoped approval, not implementation permission from this file. Steps 5-6 and all successor mutation are blocked on G3; SQL backstops in 1.4 also belong in G3-2.

## 7. Open questions

### 7.1 For TV2 (database transactional invariants)

1. Decide an epoch/projection identity compatible with immutable on-chain deployment identity, global event PK/stream FKs and initialization keys (3.2). How are duplicate event identities retained across replacement-chain inclusions?
2. Where is the durable audit of a recovery stored: an existing audit surface or a new table, given the AGENTS.md
   table-count rule? Who owns the append-only guard?
3. How is a PENDING or closed action of a quarantined stream disposed without a duplicate obligation
   (`uq_chain_actions_obligation`) and without weakening the `chain_actions` close guard (`0022:296-316`)?
4. Confirm authoritative dependency checks in admission, deferred consistency and 0027 SETTLE backstop (G3-2); should the additional pin follow the
   `fn_job_escrow_pin` pattern (`admission_capability.py:70`)?
5. Is every reader of `chain_escrows` (SQL functions, triggers, views) already behind a checkpoint check? Provide the
   list that the inventory (R-B1) must match.
6. Is there any reader of `chain_events`/`chain_blocks` of a quarantined stream that must be blocked as well?
7. `trg_chain_actions_settle_backstop` (0027) is disabled by the test rig for one insert; does the backstop need to know
   about the dependency set?
8. Isolation level and lock order for the reconcile-then-apply step: which advisory lock (`chain_index:` key used at
   `0020:238-242` and `chain_relay.py:~456`) must the apply path take before the lane and action locks?

### 7.2 For TV5 (runtime drain and operations)

1. Source answer received: one configured stream per runner (7917596786). Supply actual startup inventory for every manifest stream, fault isolation/restart/drain evidence; production multi-stream startup remains NOT_VERIFIED (R-C2).
2. Drain: how are the relay lanes of affected actions stopped without a duplicate send (D3 item 8 lane quiesce) while a
   stream is quarantined, and who may release the drain?
3. Which operator identity runs the recovery CLI, with which database role, and how is the reviewer separation enforced
   outside the database (D3 item 3)?
4. Alert and runbook: how is a quarantine surfaced (`STREAM_QUARANTINED`, explorer status) to the operator, and with
   which timeline? No threshold is proposed here.
5. Where is the validated manifest read from at runtime so that the dependency set (R-C3) comes from it?
6. Is a disposable two-Anvil rehearsal acceptable as evidence for a recovery drill?

### 7.3 For TV1

1. Approve or amend the dependency map of R-C3.
2. Confirm that a rebuild into a successor stream is an acceptable recovery shape (R-A6), or choose another.
3. Acknowledge corrected R-C1 author evidence and decide the feasibility/G3 boundaries in 3.2; no additional detection implementation is requested.

## 8. What this file does not claim

The proposed R-A/R-B/R-C3 recovery and dependency mutations are not implemented. T1/T2 have 6 attributed author-native
PASS (O6); other design tests T3-T10 are NOT_RUN. W43/W47/W60 are single-node evidence only, not production reorg proof.
Production multi-stream startup remains NOT_VERIFIED despite one-stream-per-runner source support. No G3 request is
submitted; sections 3.1/3.2 are drafts. No finality/freshness/custody values were selected, no source/migration/ACL changed,
and no recovery mutation, unquarantine, wipe, automatic retry or activation was performed.
