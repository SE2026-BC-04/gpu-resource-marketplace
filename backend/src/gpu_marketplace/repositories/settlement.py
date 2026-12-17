"""B-SETTLE persistence: the ``SettlementStore`` port over ``chain_actions`` and the committed domain rows (PROPOSED).

The canonical identity is the funded ``escrow_intents.intent_id``. One ``decide`` call is one ``READ COMMITTED`` unit of
work; no RPC, signing, send or nested unit of work runs inside it.

Lock order (``DEC-P3-BSETTLE-HANDOFF-03``), where applicable: Worker fence (shared, ``lock_worker_shared``) -> canonical
intent obligation (advisory ``settle:{intent_id}``; the Manager has no ``UPDATE`` on ``escrow_intents``, so no row lock) ->
Listing ``FOR UPDATE`` -> stream (shared, the Indexer's key) -> Job ``FOR UPDATE``. The Worker hold is read in a LATER
statement than the fence. The no-Job path takes intent -> stream and never a Worker, Listing or Job lock. Every fact is
read after the last lock wait, and the clock is sampled after it.

Identity: the first committed action under the obligation lock is canonical. A later decider with another proposed id
gets that identity back (``ALREADY_DECIDED``). The stored decision is recovered from ``call_fingerprint`` by rebuilding
the action for both decisions; no column that the Manager cannot read is needed. A stored action is replayed even when a
Worker hold or a missing checkpoint would now defer a NEW decision: replay is separate from current send eligibility.
Only a true contradiction (another deployment or escrow, a decision that the facts do not allow, an identity that neither
decision reproduces) is ``CONFLICT``.

Evidence for a new decision: an existing, non-quarantined checkpoint of the stored stream whose block is present and no
older than ``max_checkpoint_age`` by the database clock; a finalized ``BOUND`` escrow of the stored deployment whose
terms equal the stored quote and which has binding provenance. Absence or staleness is ``EVIDENCE_UNAVAILABLE`` (retryable,
nothing written); a contradiction is ``CONFLICT``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy import text

from gpu_marketplace.chain_relay.ports import ActionKind, EnqueueResult, NewAction
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.repositories.chain_relay import enqueue_action
from gpu_marketplace.repositories.unit_of_work import (
    Abandoned,
    Committed,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)
from gpu_marketplace.repositories.worker_fence import lock_worker_shared, worker_is_held
from gpu_marketplace.settlement.policy import (
    Category,
    Decided,
    Decision,
    DisputeState,
    JobEnd,
    SettlementFacts,
    SettlementInputError,
    decide_settlement,
)
from gpu_marketplace.settlement.ports import (
    DiscoveryCursor,
    EscrowRef,
    ObligationKind,
    SettleActionFactory,
    SettleOutcome,
    SettleResult,
    SettlementStoreUnavailable,
    StoredSettlement,
    UndecidedObligation,
)

T = TypeVar("T")


def _lock(tx: Transaction, name: str, *, shared: bool = False) -> None:
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    tx.execute(text(f"SELECT {function}(hashtextextended(:name, 0))"), {"name": name})


def _lock_obligation(tx: Transaction, intent_id: UUID) -> None:
    _lock(tx, f"settle:{intent_id}")


def _lock_stream(tx: Transaction, stream: DeploymentKey) -> None:
    # The Indexer's own key (repositories/chain_index.py), shared: it waits for a writer or a quarantine in progress.
    name = f"chain_index:{stream.chain_id}:{stream.contract.hex()}:{stream.deployment_id.hex()}"
    _lock(tx, name, shared=True)


_INTENT = text(
    "SELECT intent_id, state, job_id, decided_at, quote_committed_at, chain_id, contract, deployment_id, escrow_id, payer, payee,"
    " amount, expires_at FROM escrow_intents WHERE intent_id = :intent"
)
_STORED = text(
    "SELECT id, chain_id, target_contract, deployment_id, action_id, kind, expected_digest, obligation_id,"
    " call_fingerprint FROM chain_actions WHERE kind = 'SETTLE' AND obligation_id = :intent"
)
_EVIDENCE = text(
    "SELECT c.quarantine_reason, b.block_timestamp, clock_timestamp() - to_timestamp(b.block_timestamp) <= :age AS fresh"
    " FROM indexer_checkpoints c LEFT JOIN chain_blocks b ON b.chain_id = c.chain_id AND b.contract = c.contract"
    " AND b.deployment_id = c.deployment_id AND b.block_number = c.block_number AND b.block_hash = c.block_hash"
    " WHERE c.chain_id = :chain AND c.contract = :contract AND c.deployment_id = :deployment"
)
_ESCROW = text(
    "SELECT state, payer, payee, amount, expires_at, binding_tx_hash, binding_log_index FROM chain_escrows"
    " WHERE chain_id = :chain AND contract = :contract AND deployment_id = :deployment AND escrow_id = :escrow"
)
# The finalized BIND: the canonical action of this intent. Only columns of the Manager read set plus the two event
# reference columns of DEC-P3-BSETTLE-CLOSEOUT-06; no ``chain_events`` access.
_BIND = text(
    "SELECT state, expected_digest, event_tx_hash, event_log_index FROM chain_actions WHERE kind = 'BIND'"
    " AND obligation_id = :intent AND chain_id = :chain AND target_contract = :contract AND deployment_id = :deployment"
)


def _stream(row: Any) -> DeploymentKey:
    """The stream of an intent row (``contract``) or of a stored ``chain_actions`` row (``target_contract``)."""
    contract = row.contract if hasattr(row, "contract") else row.target_contract
    return DeploymentKey(row.chain_id, bytes(contract), bytes(row.deployment_id))


def _bytes(value: Any) -> bytes:
    return bytes(value)


class PostgresSettlementStore:
    def __init__(
        self,
        unit_of_work: PostgresUnitOfWork,
        *,
        factory: SettleActionFactory,
        max_checkpoint_age: timedelta,
        bind_digest: Callable[[DeploymentKey, bytes], bytes],
    ) -> None:
        if not isinstance(max_checkpoint_age, timedelta) or max_checkpoint_age <= timedelta(0):
            raise ValueError("max_checkpoint_age")  # PENDING_PARAMS: the value is a deployment decision, never a default
        self._unit = unit_of_work
        self._factory = factory
        self._age = max_checkpoint_age
        # The BIND action digest, derived from the stored deployment and escrow by the frozen builder (TV3). It is never
        # read from a caller or from a row: the stored digest is compared with it.
        self._bind_digest = bind_digest

    # --- unit of work ------------------------------------------------------------------

    def _read(self, body: Callable[[Transaction], T]) -> T:
        try:
            return self._unit.read(body)
        except DependencyUnavailable:
            raise SettlementStoreUnavailable from None

    def _write(self, body: Callable[[Transaction], T]) -> T:
        try:
            result = self._unit.write(body)
        except DependencyUnavailable:
            raise SettlementStoreUnavailable from None
        if isinstance(result, Committed | Abandoned):
            return result.value
        if isinstance(result, CommitUnknown):
            raise CommitOutcomeUnknown
        raise SettlementStoreUnavailable

    # --- the stored action -------------------------------------------------------------

    def _stored(self, tx: Transaction, intent_id: UUID, intent: Any) -> tuple[StoredSettlement | None, bool]:
        """``(stored, contradictory)``. ``contradictory`` is an identity that this obligation cannot own."""
        row = tx.execute(_STORED, {"intent": intent_id}).first()
        if row is None:
            return None, False
        if intent.escrow_id is None or _stream(row) != DeploymentKey(
            intent.chain_id, bytes(intent.contract), bytes(intent.deployment_id)
        ):
            return None, True
        escrow = EscrowRef(_stream(row), bytes(intent.escrow_id))
        for decision in Decision:
            try:
                wanted = self._factory.build(
                    escrow=escrow, decision=decision, action_id=_bytes(row.action_id), obligation_id=intent_id
                )
            except Exception:  # a builder fault is not a verdict about the stored row
                raise SettlementStoreUnavailable from None
            if (
                wanted.kind is ActionKind.SETTLE
                and wanted.expected_digest == _bytes(row.expected_digest)
                and wanted.call_fingerprint() == _bytes(row.call_fingerprint)
            ):
                return StoredSettlement(intent_id, row.id, _bytes(row.action_id), decision), False
        return None, True

    def read_settlement(self, *, intent_id: UUID) -> StoredSettlement | None:
        def body(tx: Transaction) -> StoredSettlement | None:
            _lock_obligation(tx, intent_id)  # the lock the in-doubt transaction holds, so absent means rolled back
            intent = tx.execute(_INTENT, {"intent": intent_id}).first()
            if intent is None:
                return None
            stored, contradictory = self._stored(tx, intent_id, intent)
            if contradictory:
                raise SettlementStoreUnavailable
            return stored

        return self._read(body)

    # --- discovery ---------------------------------------------------------------------

    def find_undecided(self, *, limit: int, after: DiscoveryCursor | None = None) -> tuple[UndecidedObligation, ...]:
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit")

        def body(tx: Transaction) -> tuple[UndecidedObligation, ...]:
            rows = tx.execute(
                text(
                    "SELECT i.intent_id, i.state, i.decided_at FROM escrow_intents i"
                    " WHERE i.state IN ('ADMITTED', 'ABORTED_NO_JOB') AND i.quote_committed_at IS NOT NULL"
                    " AND (CAST(:after_at AS timestamptz) IS NULL OR (i.decided_at, i.intent_id)"
                    " > (CAST(:after_at AS timestamptz), CAST(:after_id AS uuid)))"
                    " AND NOT EXISTS (SELECT 1 FROM chain_actions a WHERE a.kind = 'SETTLE'"
                    " AND a.obligation_id = i.intent_id) ORDER BY i.decided_at, i.intent_id LIMIT :limit"
                ),
                {
                    "after_at": None if after is None else after.decided_at,
                    "after_id": None if after is None else after.intent_id,
                    "limit": limit,
                },
            ).all()
            return tuple(
                UndecidedObligation(
                    row.intent_id,
                    ObligationKind.ADMITTED_JOB if row.state == "ADMITTED" else ObligationKind.NO_JOB_ABORT,
                    row.decided_at,
                )
                for row in rows
            )

        return self._read(body)

    # --- decision ----------------------------------------------------------------------

    def decide(self, *, intent_id: UUID, proposed_action_id: bytes) -> SettleResult:
        return self._write(lambda tx: self._decide(tx, intent_id, proposed_action_id))

    def _decide(self, tx: Transaction, intent_id: UUID, proposed_action_id: bytes) -> SettleResult:
        intent = tx.execute(_INTENT, {"intent": intent_id}).first()  # plain read: a decided intent never changes
        if intent is None:
            return SettleResult(SettleOutcome.NOT_FOUND)
        if intent.state == "PENDING":
            return SettleResult(SettleOutcome.NOT_TERMINAL)
        if intent.quote_committed_at is None or intent.escrow_id is None:
            return SettleResult(SettleOutcome.NOT_FUNDED)
        admitted = intent.state == "ADMITTED"
        stream = _stream(intent)

        worker_id = listing_id = None
        if admitted:
            job = tx.execute(
                text("SELECT worker_id, listing_id FROM jobs WHERE id = :job"), {"job": intent.job_id}
            ).first()
            if job is None:  # a missing Job row is never proof of anything
                return SettleResult(SettleOutcome.EVIDENCE_UNAVAILABLE)
            worker_id, listing_id = job.worker_id, job.listing_id
            lock_worker_shared(tx, worker_id)  # tier 1
        _lock_obligation(tx, intent_id)  # tier 2: the canonical intent
        if admitted:
            listing = tx.execute(
                text("SELECT worker_id FROM gpu_listings WHERE id = :listing FOR UPDATE"), {"listing": listing_id}
            ).first()  # tier 3
            if listing is None or listing.worker_id != worker_id:
                raise SettlementStoreUnavailable
        _lock_stream(tx, stream)  # tier 4
        job_row = None
        if admitted:
            job_row = tx.execute(
                text(
                    "SELECT worker_id, status, failure_reason, terminal_at FROM jobs WHERE id = :job FOR UPDATE"
                ),
                {"job": intent.job_id},
            ).first()  # tier 5
            if job_row is None or job_row.worker_id != worker_id:
                raise SettlementStoreUnavailable

        stored, contradictory = self._stored(tx, intent_id, intent)
        if contradictory:
            return SettleResult(SettleOutcome.CONFLICT)

        if admitted and job_row.terminal_at is None:
            return SettleResult(SettleOutcome.NOT_TERMINAL) if stored is None else self._replay(stored)
        verdict_or_outcome = self._verdict(tx, intent, stream, job_row, worker_id, admitted, stored is None)
        if isinstance(verdict_or_outcome, SettleResult):
            return self._replay(stored) if stored is not None and verdict_or_outcome.outcome in _DEFERRED else (
                verdict_or_outcome
            )
        verdict = verdict_or_outcome
        if stored is not None:
            if isinstance(verdict, Decided) and verdict.decision is not stored.decision:
                return SettleResult(SettleOutcome.CONFLICT, stored)
            return self._replay(stored)
        if not isinstance(verdict, Decided):
            return SettleResult(SettleOutcome.HELD, hold=verdict.reason)
        action = self._factory.build(
            escrow=EscrowRef(stream, bytes(intent.escrow_id)),
            decision=verdict.decision,
            action_id=proposed_action_id,
            obligation_id=intent_id,
        )
        if enqueue_action(tx, action) is not EnqueueResult.CREATED:
            return SettleResult(SettleOutcome.CONFLICT)  # an action id owned by another obligation
        created, _ = self._stored(tx, intent_id, intent)
        if created is None or created.decision is not verdict.decision:
            raise SettlementStoreUnavailable
        return SettleResult(SettleOutcome.ENQUEUED, created)

    @staticmethod
    def _replay(stored: StoredSettlement) -> SettleResult:
        return SettleResult(SettleOutcome.ALREADY_DECIDED, stored)

    def _verdict(self, tx, intent, stream, job_row, worker_id, admitted, need_evidence):  # noqa: ANN001, ANN202, PLR0913
        """The pure verdict, or a ``SettleResult`` when evidence is missing, stale or contradicted."""
        now = None
        worker_held = False
        if admitted and job_row.terminal_at is not None and job_row.failure_reason != "SYSTEM_FAULT" \
                and job_row.status != "CANCELLED":
            worker_held = worker_is_held(tx, worker_id)  # a LATER statement than the shared fence
        if need_evidence:
            refusal = self._evidence(tx, intent, stream)
            if refusal is not None:
                return refusal
        now = tx.execute(text("SELECT clock_timestamp()")).scalar_one()  # after the last lock wait
        try:
            return decide_settlement(self._facts(tx, intent, job_row, admitted, worker_held, now))
        except _Incomplete:
            return SettleResult(SettleOutcome.EVIDENCE_UNAVAILABLE)
        except SettlementInputError:
            return SettleResult(SettleOutcome.CONFLICT)

    def _evidence(self, tx: Transaction, intent: Any, stream: DeploymentKey) -> SettleResult | None:
        key = {"chain": stream.chain_id, "contract": stream.contract, "deployment": stream.deployment_id}
        checkpoint = tx.execute(_EVIDENCE, key | {"age": self._age}).first()
        if checkpoint is None or checkpoint.quarantine_reason is not None or checkpoint.fresh is not True:
            return SettleResult(SettleOutcome.EVIDENCE_UNAVAILABLE)
        escrow = tx.execute(_ESCROW, key | {"escrow": bytes(intent.escrow_id)}).first()
        if escrow is None:
            return SettleResult(SettleOutcome.EVIDENCE_UNAVAILABLE)
        if escrow.state == 1:
            return SettleResult(SettleOutcome.NOT_FUNDED)
        if escrow.state != 2 or escrow.binding_tx_hash is None:
            return SettleResult(SettleOutcome.CONFLICT)  # PAID or REFUNDED without our action: a contradiction
        if (bytes(escrow.payer), bytes(escrow.payee), escrow.amount, escrow.expires_at) != (
            bytes(intent.payer), bytes(intent.payee), intent.amount, intent.expires_at,
        ):
            return SettleResult(SettleOutcome.CONFLICT)
        bind = tx.execute(
            _BIND, key | {"intent": intent.intent_id}
        ).first()
        if bind is None or bind.state == "PENDING":
            return SettleResult(SettleOutcome.EVIDENCE_UNAVAILABLE)  # the BIND is not finalized (yet)
        if bind.state != "SUCCEEDED" or bind.event_tx_hash is None:
            return SettleResult(SettleOutcome.CONFLICT)
        try:
            wanted = self._bind_digest(stream, bytes(intent.escrow_id))
        except Exception:  # a builder fault is not a verdict about the evidence
            raise SettlementStoreUnavailable from None
        if _bytes(bind.expected_digest) != wanted or (
            _bytes(bind.event_tx_hash), bind.event_log_index
        ) != (_bytes(escrow.binding_tx_hash), escrow.binding_log_index):
            return SettleResult(SettleOutcome.CONFLICT)  # another escrow's BIND, or an unrelated binding event
        return None

    def _facts(self, tx, intent, job_row, admitted, worker_held, now):  # noqa: ANN001, ANN202, PLR0913
        if not admitted:
            return SettlementFacts(JobEnd.NO_JOB_ABORT, None, None, DisputeState.NONE, None, now)
        if job_row.status == "CANCELLED":
            end = JobEnd.CANCELLED
        elif job_row.status == "COMPLETED":
            end = JobEnd.COMPLETED
        elif job_row.status == "FAILED":
            end = {
                "WORKER_FAULT": JobEnd.FAILED_WORKER_FAULT,
                "JOB_FAULT": JobEnd.FAILED_JOB_FAULT,
                "SYSTEM_FAULT": JobEnd.FAILED_SYSTEM_FAULT,
            }[job_row.failure_reason]
        else:
            raise SettlementInputError("end")
        if end in (JobEnd.CANCELLED, JobEnd.FAILED_SYSTEM_FAULT):
            return SettlementFacts(end, None, None, DisputeState.NONE, job_row.terminal_at, now)
        contribution = tx.execute(
            text(
                "SELECT initial_category, effective_category, correction_version, corrected_by_dispute_id"
                " FROM job_reputation_contributions WHERE job_id = :job"
            ),
            {"job": intent.job_id},
        ).first()
        if contribution is None:
            raise _Incomplete
        dispute = tx.execute(
            text("SELECT id, status, decision FROM disputes WHERE job_id = :job"), {"job": intent.job_id}
        ).first()
        if dispute is None:
            state, dispute_id = DisputeState.NONE, None
        elif dispute.status == "OPEN":
            state, dispute_id = DisputeState.OPEN, dispute.id
        else:
            state, dispute_id = DisputeState(dispute.decision), dispute.id
        return SettlementFacts(
            end,
            Category(contribution.initial_category),
            Category(contribution.effective_category),
            state,
            job_row.terminal_at,
            now,
            dispute_id=dispute_id,
            correction_version=contribution.correction_version,
            corrected_by_dispute_id=contribution.corrected_by_dispute_id,
            worker_held=worker_held,
        )


class _Incomplete(Exception):
    """A required row is missing for an end that must have it."""


# A stored action is replayed when only NEW-decision eligibility is missing.
_DEFERRED = {SettleOutcome.EVIDENCE_UNAVAILABLE, SettleOutcome.NOT_FUNDED}
