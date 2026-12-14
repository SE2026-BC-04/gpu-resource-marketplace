"""B04B persistence: the ``ChainIndexStore`` port over ``0020_chain_index_schema``.

Every call is one ``READ COMMITTED`` unit of work as ``gpm_indexer_app``, and no RPC runs inside it.

* One advisory lock per deployment key, taken before anything is read or written, so a readback after an unknown
  COMMIT waits for the in-doubt transaction and "absent" means rolled back. The guards of ``0020`` take the same lock.
* A COMMIT whose answer is lost is :class:`CommitOutcomeUnknown`; it is never retried here. A proven rollback or a
  failed statement is :class:`ChainIndexUnavailable` and nothing is durable: the caller's next cycle starts over.
* A batch that contradicts stored facts or the escrow life cycle is ``CONFLICT`` and writes nothing.
* A stream without a checkpoint cannot be quarantined: there is no row for it.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, TypeVar

from sqlalchemy import text

from gpu_marketplace.chain_index.ports import (
    ApplyResult,
    BatchReadback,
    Bound,
    Checkpoint,
    EscrowChange,
    FinalizedBlock,
    FinalizedEvent,
    Funded,
    InitializationProof,
    InitializationReadback,
    Paid,
    QuarantineResult,
    Refunded,
    StartResult,
    check_batch_shape,
    check_initialization_shape,
    expected_initialization_proof,
    initial_escrow_projections,
)
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey, require
from gpu_marketplace.repositories.unit_of_work import (
    Abandon,
    Abandoned,
    Committed,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)

T = TypeVar("T")

_UNIQUE_VIOLATION = "23505"
_REASON = re.compile(r"[A-Z][A-Z0-9_]{0,63}")

_WHERE = "chain_id = :chain_id AND contract = :contract AND deployment_id = :deployment_id"
_KEY = "chain_id, contract, deployment_id"
_KEY_VALUES = ":chain_id, :contract, :deployment_id"

# state number, and the states it may be reached from.
_TRANSITIONS: dict[type, tuple[int, tuple[int, ...], str]] = {
    Bound: (2, (1,), "binding"),
    Paid: (3, (2,), "terminal"),
    Refunded: (4, (1, 2), "terminal"),
}
_CHANGE_NAMES: dict[type, str] = {Funded: "FUNDED", Bound: "BOUND", Paid: "PAID", Refunded: "REFUNDED"}


class ChainIndexUnavailable(Exception):
    """The database did not complete the call and nothing is durable."""


class _Refused(Exception):
    """A change the stored escrow does not allow. Raised inside a body, which is then rolled back."""


def _key(stream: DeploymentKey) -> dict[str, Any]:
    return {"chain_id": stream.chain_id, "contract": stream.contract, "deployment_id": stream.deployment_id}


def _lock(tx: Transaction, stream: DeploymentKey) -> None:
    name = f"chain_index:{stream.chain_id}:{stream.contract.hex()}:{stream.deployment_id.hex()}"
    tx.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": name})


# --- reads ----------------------------------------------------------------------------


def _checkpoint(tx: Transaction, stream: DeploymentKey, *, for_update: bool = False) -> Any:
    return tx.execute(
        text(
            "SELECT deploy_block_number, block_number, block_hash, generation, quarantine_reason"
            f" FROM indexer_checkpoints WHERE {_WHERE}" + (" FOR UPDATE" if for_update else "")
        ),
        _key(stream),
    ).first()


def _as_checkpoint(stream: DeploymentKey, row: Any) -> Checkpoint | None:
    if row is None:
        return None
    return Checkpoint(stream, row.block_number, bytes(row.block_hash), row.generation, row.quarantine_reason)


def _blocks(tx: Transaction, stream: DeploymentKey, first: int, last: int) -> tuple[FinalizedBlock, ...]:
    rows = tx.execute(
        text(
            "SELECT block_number, block_hash, parent_hash, block_timestamp FROM chain_blocks"
            f" WHERE {_WHERE} AND block_number BETWEEN :first AND :last ORDER BY block_number"
        ),
        _key(stream) | {"first": first, "last": last},
    )
    return tuple(
        FinalizedBlock(r.block_number, bytes(r.block_hash), bytes(r.parent_hash), r.block_timestamp) for r in rows
    )


def _events(tx: Transaction, stream: DeploymentKey, first: int, last: int) -> tuple[FinalizedEvent, ...]:
    rows = tx.execute(
        text(
            "SELECT tx_hash, log_index, block_number, block_hash, topics, data, action_id, action_digest"
            f" FROM chain_events WHERE {_WHERE} AND block_number BETWEEN :first AND :last"
            " ORDER BY block_number, log_index"
        ),
        _key(stream) | {"first": first, "last": last},
    )
    return tuple(
        FinalizedEvent(
            bytes(r.tx_hash),
            r.log_index,
            r.block_number,
            bytes(r.block_hash),
            tuple(bytes(topic) for topic in r.topics),
            bytes(r.data),
            None if r.action_id is None else bytes(r.action_id),
            None if r.action_digest is None else bytes(r.action_digest),
        )
        for r in rows
    )


def _initialization(tx: Transaction, stream: DeploymentKey, deploy_block: int) -> InitializationProof | None:
    """The deployment-time facts, read only from rows that are never rewritten."""
    blocks = _blocks(tx, stream, deploy_block, deploy_block)
    if not blocks:
        return None
    rows = tx.execute(
        text(
            "SELECT tx_hash, log_index, escrow_id, change, payer, payee, amount, expires_at"
            f" FROM indexer_initialization_changes WHERE {_WHERE} ORDER BY log_index"
        ),
        _key(stream),
    )
    changes = tuple(_as_change(row) for row in rows)
    return InitializationProof(
        stream,
        blocks[0],
        _events(tx, stream, deploy_block, deploy_block),
        changes,
        initial_escrow_projections(changes),
    )


def _as_change(row: Any) -> EscrowChange:
    if row.change == "FUNDED":
        fact: Any = Funded(bytes(row.payer), bytes(row.payee), int(row.amount), row.expires_at)
    else:
        fact = {"BOUND": Bound, "PAID": Paid, "REFUNDED": Refunded}[row.change]()
    return EscrowChange(bytes(row.escrow_id), bytes(row.tx_hash), row.log_index, fact)


# --- writes ---------------------------------------------------------------------------


def _insert_block(tx: Transaction, stream: DeploymentKey, block: FinalizedBlock) -> None:
    tx.execute(
        text(
            f"INSERT INTO chain_blocks ({_KEY}, block_number, block_hash, parent_hash, block_timestamp)"
            f" VALUES ({_KEY_VALUES}, :number, :hash, :parent, :timestamp)"
        ),
        _key(stream)
        | {"number": block.number, "hash": block.block_hash, "parent": block.parent_hash, "timestamp": block.timestamp},
    )


def _insert_event(tx: Transaction, stream: DeploymentKey, event: FinalizedEvent) -> None:
    tx.execute(
        text(
            f"INSERT INTO chain_events ({_KEY}, tx_hash, log_index, block_number, block_hash, topics, data,"
            f" action_id, action_digest) VALUES ({_KEY_VALUES}, :tx, :log, :number, :hash, :topics, :data,"
            " :action, :digest)"
        ),
        _key(stream)
        | {
            "tx": event.tx_hash,
            "log": event.log_index,
            "number": event.block_number,
            "hash": event.block_hash,
            "topics": list(event.topics),
            "data": event.data,
            "action": event.action_id,
            "digest": event.action_digest,
        },
    )


def _insert_initialization_change(tx: Transaction, stream: DeploymentKey, change: EscrowChange) -> None:
    fact = change.change
    funded = fact if isinstance(fact, Funded) else None
    tx.execute(
        text(
            f"INSERT INTO indexer_initialization_changes ({_KEY}, tx_hash, log_index, escrow_id, change, payer,"
            f" payee, amount, expires_at) VALUES ({_KEY_VALUES}, :tx, :log, :escrow, :change, :payer, :payee,"
            " CAST(:amount AS numeric), :expires)"
        ),
        _key(stream)
        | {
            "tx": change.tx_hash,
            "log": change.log_index,
            "escrow": change.escrow_id,
            "change": _CHANGE_NAMES[type(fact)],
            "payer": funded.payer if funded else None,
            "payee": funded.payee if funded else None,
            "amount": str(funded.amount) if funded else None,
            "expires": funded.expires_at if funded else None,
        },
    )


def _apply_change(tx: Transaction, stream: DeploymentKey, change: EscrowChange) -> None:
    fact = change.change
    values = _key(stream) | {"escrow": change.escrow_id, "tx": change.tx_hash, "log": change.log_index}
    if isinstance(fact, Funded):
        tx.execute(
            text(
                f"INSERT INTO chain_escrows ({_KEY}, escrow_id, payer, payee, amount, expires_at, state,"
                f" funding_tx_hash, funding_log_index) VALUES ({_KEY_VALUES}, :escrow, :payer, :payee,"
                " CAST(:amount AS numeric), :expires, 1, :tx, :log)"
            ),
            values | {"payer": fact.payer, "payee": fact.payee, "amount": str(fact.amount), "expires": fact.expires_at},
        )
        return
    state, allowed, column = _TRANSITIONS[type(fact)]
    moved = tx.execute(
        text(
            f"UPDATE chain_escrows SET state = :state, {column}_tx_hash = :tx, {column}_log_index = :log,"
            f" version = version + 1 WHERE {_WHERE} AND escrow_id = :escrow AND state = ANY(:allowed)"
            " RETURNING escrow_id"
        ),
        values | {"state": state, "allowed": list(allowed)},
    ).first()
    if moved is None:
        raise _Refused


class PostgresChainIndexStore:
    def __init__(self, unit_of_work: PostgresUnitOfWork) -> None:
        self._unit = unit_of_work

    # --- units of work --------------------------------------------------------------

    def _read(self, stream: DeploymentKey, body: Callable[[Transaction], T]) -> T:
        def locked(tx: Transaction) -> T:
            _lock(tx, stream)
            return body(tx)

        try:
            return self._unit.read(locked)
        except DependencyUnavailable:
            raise ChainIndexUnavailable from None

    def _write(
        self, stream: DeploymentKey, body: Callable[[Transaction], T | Abandon[T]], *, conflict: T | None = None
    ) -> T:
        """``conflict`` is returned when stored facts contradict the call; the transaction is rolled back."""

        def locked(tx: Transaction) -> T | Abandon[T]:
            _lock(tx, stream)
            return body(tx)

        try:
            result = self._unit.write(locked)
        except _Refused:
            if conflict is None:
                raise ChainIndexUnavailable from None
            return conflict
        except DependencyUnavailable as error:
            if conflict is not None and error.sqlstate == _UNIQUE_VIOLATION:
                return conflict
            raise ChainIndexUnavailable from None
        if isinstance(result, Committed | Abandoned):
            return result.value
        if isinstance(result, CommitUnknown):
            raise CommitOutcomeUnknown
        raise ChainIndexUnavailable

    # --- port -----------------------------------------------------------------------

    def read_checkpoint(self, stream: DeploymentKey) -> Checkpoint | None:
        return self._read(stream, lambda tx: _as_checkpoint(stream, _checkpoint(tx, stream)))

    def read_initialization(
        self, stream: DeploymentKey, deploy_block: int, escrow_ids: tuple[bytes, ...]
    ) -> InitializationReadback:
        def body(tx: Transaction) -> InitializationReadback:
            row = _checkpoint(tx, stream)
            if row is None or row.deploy_block_number != deploy_block:
                return InitializationReadback(_as_checkpoint(stream, row), None)
            proof = _initialization(tx, stream, deploy_block)
            if proof is not None:
                wanted = set(escrow_ids)
                proof = InitializationProof(
                    proof.stream,
                    proof.block,
                    proof.events,
                    proof.projection_changes,
                    tuple(p for p in proof.escrow_projections if p.escrow_id in wanted),
                )
            return InitializationReadback(_as_checkpoint(stream, row), proof)

        return self._read(stream, body)

    def start_stream(
        self,
        stream: DeploymentKey,
        block: FinalizedBlock,
        events: tuple[FinalizedEvent, ...],
        projection_changes: tuple[EscrowChange, ...],
    ) -> StartResult:
        check_initialization_shape(block, events, projection_changes)

        def body(tx: Transaction) -> StartResult:
            row = _checkpoint(tx, stream)
            if row is not None:
                recorded = row.deploy_block_number == block.number and _initialization(
                    tx, stream, block.number
                ) == expected_initialization_proof(stream, block, events, projection_changes)
                return StartResult.ALREADY_RECORDED if recorded else StartResult.CONFLICT
            _insert_block(tx, stream, block)
            for event in events:
                _insert_event(tx, stream, event)
            for change in projection_changes:
                _insert_initialization_change(tx, stream, change)
            tx.execute(
                text(
                    f"INSERT INTO indexer_checkpoints ({_KEY}, deploy_block_number, block_number, block_hash)"
                    f" VALUES ({_KEY_VALUES}, :number, :number, :hash)"
                ),
                _key(stream) | {"number": block.number, "hash": block.block_hash},
            )
            for change in projection_changes:
                _apply_change(tx, stream, change)
            return StartResult.CREATED

        return self._write(stream, body, conflict=StartResult.CONFLICT)

    def apply_finalized(
        self,
        stream: DeploymentKey,
        expected_generation: int,
        expected_block: int,
        blocks: tuple[FinalizedBlock, ...],
        events: tuple[FinalizedEvent, ...],
        projection_changes: tuple[EscrowChange, ...],
    ) -> ApplyResult:
        check_batch_shape(expected_block, blocks, events)
        # One event proves one change, and changes follow the logs. The life cycle is judged against the stored rows.
        positions = {(event.tx_hash, event.log_index): (event.block_number, event.log_index) for event in events}
        keys = [(change.tx_hash, change.log_index) for change in projection_changes]
        require(len(keys) == len(set(keys)) and all(key in positions for key in keys), "projection_changes")
        order = [positions[key] for key in keys]
        require(order == sorted(order), "projection_changes")

        def body(tx: Transaction) -> ApplyResult | Abandon[ApplyResult]:
            row = _checkpoint(tx, stream, for_update=True)
            if row is None:
                return Abandon(ApplyResult.STALE_CHECKPOINT)
            if row.quarantine_reason is not None:
                return Abandon(ApplyResult.QUARANTINED)
            if row.generation != expected_generation or expected_block < row.deploy_block_number:
                return Abandon(ApplyResult.STALE_CHECKPOINT)
            if expected_block > row.block_number:
                return Abandon(ApplyResult.GAP)
            if expected_block < row.block_number:
                # Another writer got there first. Stored blocks and events must still be the ones given.
                last = min(row.block_number, blocks[-1].number)
                same = _blocks(tx, stream, blocks[0].number, last) == tuple(
                    b for b in blocks if b.number <= last
                ) and _events(tx, stream, blocks[0].number, last) == tuple(
                    e for e in events if e.block_number <= last
                )
                return Abandon(ApplyResult.STALE_CHECKPOINT if same else ApplyResult.CONFLICT)
            parents = (bytes(row.block_hash), *(b.block_hash for b in blocks[:-1]))
            if any(b.parent_hash != parent for b, parent in zip(blocks, parents, strict=True)):
                return Abandon(ApplyResult.GAP)
            for block in blocks:
                _insert_block(tx, stream, block)
            for event in events:
                _insert_event(tx, stream, event)
            for change in projection_changes:
                _apply_change(tx, stream, change)
            tx.execute(
                text(f"UPDATE indexer_checkpoints SET block_number = :number, block_hash = :hash WHERE {_WHERE}"),
                _key(stream) | {"number": blocks[-1].number, "hash": blocks[-1].block_hash},
            )
            return ApplyResult.APPLIED

        return self._write(stream, body, conflict=ApplyResult.CONFLICT)

    def quarantine(self, stream: DeploymentKey, expected_generation: int, reason: str) -> QuarantineResult:
        require(type(reason) is str and _REASON.fullmatch(reason) is not None, "reason")

        def body(tx: Transaction) -> QuarantineResult | Abandon[QuarantineResult]:
            row = _checkpoint(tx, stream, for_update=True)
            if row is None or row.generation != expected_generation:
                return Abandon(QuarantineResult.STALE_CHECKPOINT)
            if row.quarantine_reason is not None:
                return Abandon(QuarantineResult.QUARANTINED)  # final: the first reason stays
            tx.execute(
                text(
                    "UPDATE indexer_checkpoints SET quarantine_reason = :reason, generation = generation + 1"
                    f" WHERE {_WHERE}"
                ),
                _key(stream) | {"reason": reason},
            )
            return QuarantineResult.QUARANTINED

        return self._write(stream, body)

    def read_batch(self, stream: DeploymentKey, first_block: int, last_block: int) -> BatchReadback:
        return self._read(
            stream,
            lambda tx: BatchReadback(
                _as_checkpoint(stream, _checkpoint(tx, stream)),
                _blocks(tx, stream, first_block, last_block),
                _events(tx, stream, first_block, last_block),
            ),
        )
