# TV2 Gate B fence ledger: v0.3 MVP scope delta

**Status:** `MVP_DESIGN_DIRECTION_ACCEPTED` (`DEC-P2B-GATE-B-MVP-ACCEPT-04`, PR #139 comment 7368885983, reviewed at `6483166`); conditions and the implementation plan are in sections 10 and 11. Design only; no code, migration, grant, role or numeric value. All tests `NOT_RUN`. Gate B open; `GA-6`, runtime and activation on hold.
**Basis:** `DEC-P2B-GATE-B-MVP-SCOPE-03` (PR #139 comment 7368449030), applied to [v0.2](TV2_GATE_B_FENCE_LEDGER_DESIGN.md) at `cf98ccc251efd6680a226babca5f763a3c1071c2`; `main` `6077fbac86e19caf81095d05e5923b28aad0e454`.
**Precedence:** where this delta and v0.2 differ, this delta wins. Anything not named here stands as in v0.2. Safety rules `F1..F8` are unchanged.

## 1. KEEP / SIMPLIFY / DEFER

| v0.2 | Verdict | v0.3 |
|---|---|---|
| §3 S2 slot, Job-level fence, 18 tables | KEEP | fewer columns, §2 |
| §4, §5.1-5.3 identity rules and states | SIMPLIFY | `CLOSED` state and owner acknowledgement replace quarantine, compatibility history checks and `UNKNOWN_OBSOLETE`, §3 |
| §5.4 positive rollback proof | KEEP | unchanged |
| §5.5 reconciliation | SIMPLIFY | §3.3 |
| §6 restart, ownership, liveness; §8 lock order | KEEP | the quarantine row of §8 is removed; acknowledgement locks Listing, Job, attempt |
| §7 crash windows | KEEP | `W12` removed; `W13` added, §3.4 |
| §7.1 restore and failover | SIMPLIFY | short manual runbook only; automated lineage check DEFER |
| §9 guards | SIMPLIFY | state predicates only, no `xmin` mechanism, §4 |
| §10, §11 privileges and recovery | SIMPLIFY | two functions, §5 |
| §12 retention and housekeeping | KEEP | held states restated in §6 |
| §13 migration, readiness, startup, #123 reports, compatibility | KEEP | restore check is operator configuration |
| §14 `GBL-01..36` | SIMPLIFY | ten groups, §7 |
| §14.1 measurements and new index | DEFER | no index unless an acceptance measurement requires it; liveness stays under `P2B-DRT-45`, `-48`; held GPU count is reported by the startup read |
| re-drive budget, `ROLLBACK_BUDGET` | DEFER | no automatic re-drive in the MVP |
| audit export, SLA and alerting platform, recovery UI, approval service, automated restore recovery | DEFER | not designed; no silent evidence loss meanwhile |

## 2. Minimal fields

On `execution_attempts`, prefix `settlement_`:

`state` (`IDLE`, `OPEN`, `CLOSED`, `UNRESOLVED`), `version`, `operation_id`, `kind`, `inbox_id`, `result_id`, `rejection_code`, `opened_at`, `owner_instance`, `unresolved_reason`, `closed_as` (`COMMITTED`, `NO_EFFECT`, `ROLLED_BACK`, `LIFTED`), `closed_xid`, `recovery_log`.

Dropped from v0.2: `unresolved_at`, `reported_operation_id`, `sqlstate` (the returned outcome keeps it), `LIFT_RELEASED` / `LIFT_SETTLED` (the log records the decision).

`unresolved_reason`: `COMMIT_UNKNOWN`, `VERDICT_CHANGED` (the `kind` tells `FINALIZE` from `REJECT`), `ROLLBACK_UNPROVEN`, `CONTRADICTION`.

## 3. State transitions

### 3.1 Edges

| From | To | Who and when |
|---|---|---|
| `IDLE` | `OPEN` | Manager, `T1`: Job `RUNNING`, coherent graph. **`T1` opens only from `IDLE`** |
| `OPEN` | `CLOSED` `COMMITTED` or `NO_EFFECT` | owner, in `T2` |
| `OPEN` | `CLOSED` `ROLLED_BACK` | owner, positive proof only (v0.2 §5.4) |
| `CLOSED` | `IDLE` | owner only, **acknowledgement**: a separate transaction after it positively knows that exact `T2` closure; under the locks it rechecks the identity, `version` and the effect predicates of `closed_as` |
| `OPEN`, `CLOSED` | `UNRESOLVED` | Manager, tightening only |
| `OPEN`, `CLOSED`, `UNRESOLVED` | `IDLE` `LIFTED` | recovery, §5 |

Every edge is a compare-and-set on `(operation_id, version, state)` and adds 1 to `version`. No edge is driven by time or restart. The Manager has none out of `UNRESOLVED`.

### 3.2 Why the overwritten-identity gap closes

The slot's `operation_id` changes only after its owner acknowledged it, or after recovery established that the owner ceased. So a live owner with an unanswered `COMMIT` always finds its own identity in the slot, and no history, quarantine or inference is needed. This replaces v0.2 §18 item 1 and narrows `Q7`: the tightening edge starts from `CLOSED`, and the graph validation moves to the acknowledgement, which tightens to `CONTRADICTION` when the closure and the graph disagree.

`FINALIZE` and `FALLBACK` effects leave the Job terminal, where no `T1` is possible, so their `CLOSED` slot **needs no acknowledgement**: a `CLOSED` `COMMITTED` slot of those kinds with a consistent terminal graph counts as finished for housekeeping and purge. Cost: two commits for a terminal settlement, three where the Job stays `RUNNING`.

### 3.3 Unknown answers, owner only

| Lost `COMMIT` of | Locked read shows | Action |
|---|---|---|
| `T1` | `OPEN`, identical expectation | continue to `T2` |
| `T1` | anything else | current absence only; abandon the id; never send its `T2` |
| `T2` | `CLOSED` with this id | the closure is durable: check effect predicates, then acknowledge (or finish, if terminal) |
| `T2` | `OPEN` | not proof of rollback: tighten `COMMIT_UNKNOWN`. A fresh verdict that differs tightens `VERDICT_CHANGED`: no rejection, fallback or new intent |
| acknowledgement | `CLOSED` with this id | repeat the same compare-and-set; it has no business effect |
| acknowledgement | `IDLE`, or a later id | acknowledged, only for that exact issued acknowledgement and after checking that no recovery record covers the id |
| any | `UNRESOLVED`, or a recovery record for this id | write nothing |
| any | read fault | `DependencyUnavailable`; write nothing |

### 3.4 New crash window

| # | Failure point | After restart |
|---|---|---|
| W13 | owner dies after a closure that leaves the Job `RUNNING` and before the acknowledgement | foreign `CLOSED`: held, manual recovery |

This is the availability price of preventing overwrite: a Job that only answered `NotYetDue` or `ContinueCandidateScan` can need recovery. The unlocked pre-hint keeps `T1` rare for such answers. Unrelated Jobs progress.

## 4. Guards

- Slot guard: only the edges of §3.1 per caller class; identity immutable outside `T1`; non-settlement columns unchangeable; `recovery_log` append-only and closed to the Manager.
- Effect to closure, deferred, v0.2 §9 table: each effect needs a slot closed `COMMITTED` by the current transaction (`closed_xid`) with the exact binding.
- Closure to effect, deferred: `COMMITTED` requires the effect set of its kind and identity to **exist** at `COMMIT`.
- No `xmin` proof is needed (closes v0.2 §18 item 3): at `T1` the effects of the operation are absent, and no transaction can write them without closing a slot `COMMITTED` itself. So effects present when `OPEN` becomes `CLOSED` were written by that transaction. A `NO_EFFECT` or `ROLLED_BACK` closure in a transaction that writes an effect fails the first guard. This induction relies on the guards having been enabled since the migration, which §13 of v0.2 checks.
- Housekeeping writes require a terminal consistent graph and a slot that is `IDLE` or a finished terminal `CLOSED` (§3.2).
- Trusted-code residual of v0.2 §9 stands, and adds: the database cannot tell which process sends an acknowledgement.

## 5. Recovery: two functions and a written procedure

Replaces v0.2 §11.1 and the `approve` / `revoke` / `lift` / `keep` set. No approval table, service or UI.

- `settlement_approve(job, operation_id, version, decision, evidence_sha256, operator_ref, evidence_ref, request_id)`: approver group. Appends one record. `decision` is `RELEASE`, `CONFIRM_SETTLED` or `KEEP`; `KEEP` is the review record and withdraws any earlier approval.
- `settlement_apply(job, operation_id, version, decision, evidence_sha256, request_id)`: executor group. Requires the **last** log record to be a matching approval, then rechecks the graph under the locks, appends the apply record and sets `IDLE` `LIFTED`.

| Invariant | How it is preserved |
|---|---|
| distinct authenticated authorization | both actors are `session_user` of personal logins; separate groups, no login in both; apply refuses the approver's own login and a login no longer in the approver group |
| exact binding | operation, `version`, decision and evidence digest must all equal the approval |
| replay resistance | apply bumps `version`, so the approval is dead; a repeated `request_id` with identical content returns the earlier record, with different content is refused |
| revocation | a later `KEEP` record, or removing group membership or `LOGIN` |
| audit | append-only records with both actors, database time, prior state and reason, graph result, references and digest |
| least privilege | `SECURITY DEFINER`, dedicated `NOLOGIN` owner, fixed `search_path`, schema-qualified, no `PUBLIC` execute, no direct table DML for recovery logins, never a runtime or owner credential |
| bounded audit | maximum entries and reference length are `PENDING_PARAMS`; a full or unbounded log refuses every append, the fence stays held, and the case is escalated; nothing is truncated |

**No raw-evidence access** (closes v0.2 §18 item 2): `ck_result_inbox_sha256_matches` already binds hash to bytes and the Inbox guard makes them immutable. The functions read the reconciliation columns only.

**Decisions.** `RELEASE`: coherent `RUNNING` graph, this operation's effects absent. `CONFIRM_SETTLED`: exactly this operation's effect set present and consistent (`REJECT`: the exact row rejected with the exact code). Anything else, including `G-INVALID`: `KEEP`.

**Procedure** (offline, reviewed): prove the owner process and its backends ended; collect the evidence of v0.2 §11.3, for `FINALIZE` and `REJECT` with a fresh verifier assessment and, if the verdict changed, its cause; store it outside the database and hash it; the approver reviews the evidence and approves; the executor applies; check one ordinary cycle. Uncertain: `KEEP`. TV1 remains accountable and appoints the independent approver before activation; until then no lift is possible.

**Restore or failover:** keep settlement, housekeeping and cleanup disabled in configuration; record what was restored and which commits may be missing; run the graph preflight and resolve every held slot and doubtful Job; a second person confirms; only then re-enable. No protection against lost committed transactions is claimed.

## 6. Retention

The 23-day rule and the OPEN-Dispute hold are unchanged. The only addition: a terminal Job whose slot is `OPEN`, `UNRESOLVED`, or `CLOSED` other than a finished terminal `CLOSED` (§3.2) is not purged and raises an alert until recovery. This needs the ADR-006 amendment of v0.2 §15.

## 7. Essential acceptance tests (all `NOT_RUN`)

| Group | Failure oracle | v0.2 cases | Existing ids |
|---|---|---|---|
| `GBA-1` roles and guards | any unlisted edge, forged or mismatched closure, effect without closure, old binary, hostile `search_path` or direct DML succeeds | `GBL-01, 14, 22..25, 31` | `P2B-DRT-55`, `QA-SEC-01` |
| `GBA-2` intent and atomic closure | effect without durable intent, effect and closure split, unknown `T1` sends `T2`, a no-effect path changes a business row | `GBL-02..04, 15, 18` | `P2B-DRT-44`, `-50`, `QA-INT-01` |
| `GBA-3` identity and concurrency | two openers, late backend writes, `T1` overwrites an unacknowledged closure, reused id accepted, contradiction acknowledged, deadlock in conforming paths | `GBL-05, 09, 17, 26, 28`; replaces `27` | `P2B-DRT-53`, `-57` |
| `GBA-4` held stays held | restart, clock, retry or missing budget releases or re-drives; fallback on a held Job | `GBL-06..08, 10, 11` | `P2B-DRT-21`, `-54`, `-57` |
| `GBA-5` crash and unknown `COMMIT` | any of `W0..W11`, `W13` ends in a second or contradictory effect, acknowledgement faults included | `GBL-13, 29` | `P2B-DRT-37`, `-44` |
| `GBA-6` liveness | a held Job stops an unrelated one | `GBL-16` | `P2B-DRT-45`, `-48`, `-53`, `QA-REL-01` |
| `GBA-7` recovery authorization | self-approval, wrong binding, replay, withdrawn or revoked approval, full log, wrong graph or `G-INVALID` accepted; business row written | `GBL-12, 30, 32, 33` | `QA-SEC-01` |
| `GBA-8` retention and housekeeping | held evidence purged or housekept, finished terminal Job held, purge race | `GBL-20` (purge), `34` | `DBP-09-RETENTION-GUARD`, `DBTX-16`, `-17`, `QA-DAT-01` |
| `GBA-9` startup, readiness, migration, restore | settlement runs with a broken check, unprovable history, or without re-enablement; downgrade erases held state | `GBL-19, 20` (migration), `24, 36` | `P2B-MIG-05` |
| `GBA-10` ownership and leakage | a ledger result releases an unresolved reservation, missing report, secret or bytes in output | `GBL-21, 35` | `DEC-P2A-DB-OWNERSHIP-01` |

`GBL-27` tested the removed quarantine; its safety case is now the overwrite oracle of `GBA-3`.

## 8. Blocking decisions (answered, section 10)

| # | Decision for TV1 | TV2 proposal |
|---|---|---|
| `B1` | Accept `CLOSED` plus acknowledgement in place of quarantine, including manual recovery for `W13` and the narrowed `Q7` edge | accept |
| `B2` | Accept the two-function recovery of §5 with two groups and a `NOLOGIN` owner (the owner needs one-column `UPDATE` on Listing and Job to lock them) | accept |
| `B3` | Values for the audit bounds; lift stays disabled without them | TV1 sets |

v0.2 §18: item 1 replaced by §3.2; items 2 and 3 closed by §5 and §4; item 4 deferred with the manual runbook; item 5 (named approver) is an activation precondition, not a design blocker.

## 9. Effect on open work packages

No new task, PR, table or contract family. #128 / #137: attempt-row lock, `T1` / `T2` / acknowledgement, `NoEffectClosed`, housekeeping check; the types `UnknownObsolete` and quarantine are not added, an `Acknowledged` outcome is. #127: guard pins and shapes for the new guards, recovery-role privilege checks. #135 and #136: unchanged. Nothing is changed in those PRs by this document.

## 10. Accepted conditions and GA-6 reconciliation

From `DEC-P2B-GATE-B-MVP-ACCEPT-04` and `DEC-P2B-GA6-SEAM-ACCEPT-03` (PR #140 comment 7368891546; GA-6 design reviewed at `78e9aa8`).

- `B1` accepted, with the acknowledgement conditions of section 3. Operation ids are never reused. Process identity is **not** enforced by the shared database login.
- `B2` accepted. Each column privilege of the function owner is justified by a native test. `KEEP` never lifts; only `RELEASE` and `CONFIRM_SETTLED` resume processing.
- `B3`: no guessed production limit. Explicit positive entry, byte and reference bounds are validated before lift is enabled; missing or full bounds fail closed. It is an activation parameter.
- Guards are proven in both directions, including `NO_EFFECT`, `ROLLED_BACK` and the exact rejection identity.
- One order everywhere: attempt before allocation. No port locks them the other way.
- GA-6 amends v0.2 section 8 ("No advisory or Outbox lock") for `REJECT` only: `Worker advisory (where required) -> key_id advisory (try, shared) -> Listing -> Job -> attempt -> allocation -> Inbox -> contribution -> aggregate`. When the try fails, the same `T2` continues in that order and commits only the `NO_EFFECT` closure (`KEY_BUSY`); `KEY_FACTS_CHANGED` likewise. An unknown outcome stays fenced. A terminal Job takes no rejection. No parser, cryptography or network under locks; the locked raw bytes are compared with the assessed bytes. Registry writer coverage starts as a writer contract (option A, TV3 policy, TV2 persistence); `UNKNOWN_KEY` and, until their evidence exists, present-key codes stay non-durable.

## 11. Smallest implementation plan

**Authorization:** `DEC-P2B-GATE-B-MVP-CODE-AUTH-05` (PR #139 comment 7371536282) accepts the sync at `a285970` and authorizes steps 1 to 3 test-first, on native PostgreSQL development and test databases, with `GBA` evidence. Step 4 may only be prepared and tested on disposable databases; its roles, grants, named actors, audit bounds and lift enablement are separate gates. Step 5 belongs to TV1 (#111). **When it applies:** the attempt-before-allocation lock order and the mandatory durable intent take effect when the fence migration is in place. Existing isolated adapters without a fence stay unwired and on `HOLD`.

Landed since the pins: #126 (its `B-IF-06` erratum and settlement outcome contract are unchanged by this design) and #141 (`assess_rejection_v1` over the trusted read port, which accepts the cleanup report sink; step 2 and #140 reuse it rather than a second assessment).

Existing packages only. The isolated slices (#135, #127, #128, #136, #137) can land on their own gates **without** waiting for this plan; they stay unwired.

| Step | Package | Content | Needs | Tests |
|---|---|---|---|---|
| `1` | TV2 migration with `P2B-MIG-05` | one revision after the accepted head: fence columns and checks, slot guard, deferred guards, Job delete guard, Manager column `UPDATE`; rollout probe pins and shapes in the same change | landing order #135, #127, #128 (preparation may run in parallel); development and test databases only (`CODE-AUTH-05`) | `GBA-1`, `-9` |
| `2` | `P2B-14` | shared types in `finalization_contract.py`; `T1` / `T2` / acknowledgement helper; `finalize_one`; housekeeping check; #123 report forwarding | step 1 | `GBA-2`, `-3`, `-5`, `-10` |
| `3` | `P2B-15` | `deadline_fallback` and `reconcile_settlement` on the same helper; startup read | step 2 | `GBA-4`, `-5`, `-6`, `-8` |
| `4` | TV2 migration, recovery | recovery groups, owner, two functions, bounds validation (disabled without bounds), short runbook | step 1; its own grant and role authorization | `GBA-1`, `-7` |
| `5` | TV1 orchestration and activation | wiring, configured parameters, named approver, restore rule | steps 1 to 4 and activation gates | `P2B-DRT-45`, `-48` |

`reject_candidate` uses the step 2 helper only after the GA-6 holds are lifted, in `P2B-14` (#140). Guarded purge does not exist yet; its fence check belongs to the package that builds it, and the delete guard of step 1 refuses a held Job meanwhile. Until step 4, a held fence simply stays held, which is safe and blocks activation.
