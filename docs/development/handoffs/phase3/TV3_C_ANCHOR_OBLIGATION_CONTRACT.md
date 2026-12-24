# TV3 C-ANCHOR obligation contract (C03C/C03D)

Agent-assisted TV3 note, not a human review. Status: local branch `wip/tv3-w25-anchor`, base `ed92cb4b`. PROPOSED.
It adds a pure port, a test-only fake and a reusable contract suite. No migration, grant, SQL, signer, production
parameter or activation. The frozen C-ABI, `commitment_v1.py`, `publish.py` and `ResultAnchor.sol` are unchanged.

## What exists

- `backend/src/gpu_marketplace/anchoring/ports.py` (pure, no IO):
  - `AnchorObligation(deployment, anchor_id, commitment, scheme_version, action_id, obligation_id, status)`, strict types,
    errors name the field only. Status `RESERVED` moves once to `PUBLISHED`, `FAILED` or `DUPLICATE`; the same move
    again is a no-op, a different one raises `AnchorStateConflict`.
  - `AnchorStore` Protocol: `reserve`, `read`, `mark_published`, `mark_failed`, `mark_duplicate`. Typed `ReserveOutcome`:
    `RESERVED`, `ALREADY_RESERVED`, `DUPLICATE_ANCHOR`, `CONFLICT`. Raises `CommitOutcomeUnknown` /
    `AnchorStoreUnavailable`.
  - `build_publish_action(obligation)`: pure function of the stored row, calls `chain_relay/publish.publish_action`.
    It never recomputes the commitment and never draws an action id.
  - `AnchorPublisher(store)`: stateless service (`reserve`, `prepare`, `record_published/failed/duplicate`) with typed
    `PublishOutcome` (`NOT_REQUIRED`, `RESERVED`, `PREPARED`, `ALREADY_PUBLISHED`, `DUPLICATE_ANCHOR`, `FAILED`,
    `NOT_FOUND`, `CONFLICT`, `COMMIT_UNKNOWN`). Whether an obligation exists at all is
    `settlement.policy.anchor_obligation_required`, reused, not copied.
- `backend/tests/anchoring/fake_anchor_store.py`: deterministic in-memory FAKE, tests only.
- `backend/tests/anchoring/test_anchor_obligation_contract.py`: `AnchorStoreContract`, the suite every store must pass.
  A store joins by subclassing it and overriding the `factory` fixture. The factory returns an object with the
  `AnchorStore` methods plus `restart()` (new process, same durable rows) and `lose_next_commit(after=bool)` (fault
  injection for an unknown COMMIT). Covered: replay identical, duplicate anchor idempotent, crash between reserve and
  publish, unknown COMMIT before and after the write, terminal moves, no payload/signature/salt/Job id in any stored,
  published or repr value, strict types, no value in an error.

## Request to TV2 (PROPOSED; TV2 decides DDL and G3)

One table, separate from the SETTLE obligation (`0027` has no anchor reference), not a 19th-table decision by TV3:

| Column | Type | Note |
| --- | --- | --- |
| `obligation_id` | uuid PK | the PUBLISH `obligation_id` |
| `chain_id`, `contract`, `deployment_id` | as in `DeploymentKey` | the pinned `ResultAnchor` |
| `anchor_id` | bytea(32), nonzero, UNIQUE | |
| `commitment` | bytea(32), nonzero | written once, immutable |
| `scheme_version` | smallint, CHECK = 1 | |
| `action_id` | bytea(32), nonzero, UNIQUE per deployment | assigned at reserve, never redrawn |
| `status` | enum RESERVED/PUBLISHED/FAILED/DUPLICATE | CHECK-guarded one-way transition |

Needs: a trigger or CHECK that makes every value column immutable after insert; reserve in one transaction with a
canonical lock on the obligation; readback under that lock after `CommitOutcomeUnknown`. Salt, payload and signature stay
in the evidence store and have no column here. Role split (request): the Manager inserts and reads; the publisher lane
may only `mark_*` its own status column and read; the API and the Simulator have no grant. Real PostgreSQL race tests
(two reservers, same anchor id, same action id) are TV2's and are NOT_RUN here.

## For TV5 (E-JOB)

Provide, at the terminal transition, the two facts of the policy: funded and accepted verified V1 receipt, plus the
retained signed payload, signature and the stored salt and anchor id from which the commitment is computed ONCE with
`commitment_v1.result_commitment_v1` before `reserve`. Cancelled, legacy, unfunded and SYSTEM_FAULT give no obligation.

## For TV1

Orchestration lane: `prepare` -> enqueue the returned `NewAction` -> sign in the `ANCHOR_PUBLISHER` lane -> send ->
readback -> `record_published`, or `record_duplicate` when the chain reports an existing anchor, or `record_failed`.
Decision D1 (custody, rotation, whether the key or lane may be shared) is still open and is not assumed here.

## Not done

No table, migration, grant or adapter; no PostgreSQL test; no signer, lane or custody; no orchestration, submission or
retry schedule; no Anvil publish/readback; no on-chain check that an anchor or action id is unused; no E-JOB consumer or
evidence source; no production parameters. The tests were written after the port was drafted, not strictly red first.
