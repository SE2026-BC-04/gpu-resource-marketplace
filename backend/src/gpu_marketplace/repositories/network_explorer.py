"""Bounded read-only adapter for the public network/explorer projection."""
from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.network_explorer import (
    EscrowState,
    ExplorerCheckpoint,
    ExplorerContract,
    ExplorerEscrow,
    ExplorerEventReference,
    ExplorerStream,
    NetworkExplorerSnapshot,
    ProjectionReason,
    ProjectionStatus,
    PublicNetworkManifest,
)

FreshnessCheck = Callable[[ExplorerContract, ExplorerCheckpoint], bool]
_PAGE_SIZE = 50
_QUERY_LIMIT = _PAGE_SIZE + 1
_CONTRACT_ORDER = tuple(ExplorerContract)

def _unavailable(contract: ExplorerContract, reason: ProjectionReason) -> ExplorerStream:
    return ExplorerStream(contract=contract, status=ProjectionStatus.UNAVAILABLE, reason=reason)

def _empty_snapshot(
    manifest: PublicNetworkManifest | None,
    reason: ProjectionReason,
) -> NetworkExplorerSnapshot:
    return NetworkExplorerSnapshot(
        schema_version=1,
        manifest=manifest,
        streams=tuple(_unavailable(contract, reason) for contract in _CONTRACT_ORDER),
    )

def _hex(value: bytes | memoryview) -> str:
    return "0x" + bytes(value).hex()

def _event(tx_hash: bytes | memoryview | None, log_index: int | None) -> ExplorerEventReference | None:
    if (tx_hash is None) != (log_index is None):
        raise ValueError("persisted event reference is incomplete")
    if tx_hash is None:
        return None
    return ExplorerEventReference(tx_hash=_hex(tx_hash), log_index=int(log_index))

def _state(value: int) -> EscrowState:
    try:
        return {
            1: EscrowState.FUNDED,
            2: EscrowState.BOUND,
            3: EscrowState.PAID,
            4: EscrowState.REFUNDED,
        }[int(value)]
    except (KeyError, TypeError, ValueError):
        raise ValueError("invalid persisted escrow state") from None

class PostgresNetworkExplorerReader:
    """Reads only the already-landed JobEscrow projection with the API database identity.

    No manifest means no database query. The other domain projections remain unavailable until
    their canonical TV2-owned stores and API read grants land. A healthy checkpoint without
    trusted freshness evidence is reported stale; this class does not choose a production age
    threshold.
    """

    def __init__(
        self,
        sessions: sessionmaker[Session],
        *,
        freshness_check: FreshnessCheck | None = None,
    ) -> None:
        self._sessions = sessions
        self._freshness_check = freshness_check

    def read(
        self,
        *,
        manifest: PublicNetworkManifest | None,
        after_escrow_id: bytes | None,
    ) -> NetworkExplorerSnapshot:
        if manifest is None:
            return _empty_snapshot(None, ProjectionReason.MANIFEST_UNCONFIGURED)

        streams = {
            contract: _unavailable(contract, ProjectionReason.PROJECTION_NOT_LANDED)
            for contract in _CONTRACT_ORDER
        }
        try:
            with self._sessions() as session:
                with session.begin():
                    session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                    session.execute(text("SET LOCAL lock_timeout = '5s'"))
                    session.execute(text("SET LOCAL statement_timeout = '10s'"))
                    streams[ExplorerContract.JOB_ESCROW] = self._read_escrows(
                        session, manifest, after_escrow_id
                    )
        except (SQLAlchemyError, OSError, ValueError):
            streams[ExplorerContract.JOB_ESCROW] = _unavailable(
                ExplorerContract.JOB_ESCROW,
                ProjectionReason.DATABASE_UNAVAILABLE,
            )
        return NetworkExplorerSnapshot(
            schema_version=1,
            manifest=manifest,
            streams=tuple(streams[contract] for contract in _CONTRACT_ORDER),
        )

    def _read_escrows(
        self,
        session: Session,
        manifest: PublicNetworkManifest,
        after_escrow_id: bytes | None,
    ) -> ExplorerStream:
        deployment = manifest.contracts[ExplorerContract.JOB_ESCROW.value]
        key = {
            "chain_id": manifest.chain_id,
            "contract": bytes.fromhex(deployment.address[2:]),
            "deployment_id": bytes.fromhex(deployment.stream_deployment_id[2:]),
        }
        checkpoint = session.execute(
            text(
                "SELECT block_number, block_hash, generation, quarantine_reason "
                "FROM indexer_checkpoints "
                "WHERE chain_id = :chain_id AND contract = :contract AND deployment_id = :deployment_id"
            ),
            key,
        ).first()
        if checkpoint is None:
            return ExplorerStream(
                contract=ExplorerContract.JOB_ESCROW,
                status=ProjectionStatus.PENDING,
                reason=ProjectionReason.STREAM_NOT_STARTED,
            )

        public_checkpoint = ExplorerCheckpoint(
            block_number=int(checkpoint.block_number),
            block_hash=_hex(checkpoint.block_hash),
            generation=int(checkpoint.generation),
        )
        if checkpoint.quarantine_reason is not None:
            return ExplorerStream(
                contract=ExplorerContract.JOB_ESCROW,
                status=ProjectionStatus.QUARANTINED,
                reason=ProjectionReason.CHECKPOINT_QUARANTINED,
                checkpoint=public_checkpoint,
            )

        result = session.execute(
            text(
                "SELECT escrow_id, payer, payee, CAST(amount AS text) AS amount_base_units, "
                "expires_at, state, funding_tx_hash, funding_log_index, binding_tx_hash, "
                "binding_log_index, terminal_tx_hash, terminal_log_index "
                "FROM chain_escrows "
                "WHERE chain_id = :chain_id AND contract = :contract AND deployment_id = :deployment_id "
                "AND (CAST(:after_escrow_id AS bytea) IS NULL OR escrow_id > :after_escrow_id) "
                "ORDER BY escrow_id LIMIT :query_limit"
            ),
            key
            | {
                "after_escrow_id": after_escrow_id,
                "query_limit": _QUERY_LIMIT,
            },
        )
        rows = list(result)
        has_more = len(rows) > _PAGE_SIZE
        rows = rows[:_PAGE_SIZE]
        escrows = tuple(
            ExplorerEscrow(
                escrow_id=_hex(row.escrow_id),
                payer=_hex(row.payer),
                payee=_hex(row.payee),
                amount_base_units=str(row.amount_base_units),
                expires_at=int(row.expires_at),
                state=_state(row.state),
                funding_event=_event(row.funding_tx_hash, row.funding_log_index),  # type: ignore[arg-type]
                binding_event=_event(row.binding_tx_hash, row.binding_log_index),
                terminal_event=_event(row.terminal_tx_hash, row.terminal_log_index),
            )
            for row in rows
        )
        if any(item.funding_event is None for item in escrows):
            raise ValueError("persisted escrow is missing its funding event")
        if self._freshness_check is None:
            status = ProjectionStatus.STALE
            reason = ProjectionReason.FRESHNESS_UNVERIFIED
        else:
            try:
                fresh = self._freshness_check(ExplorerContract.JOB_ESCROW, public_checkpoint)
            except Exception:
                fresh = None
            if fresh is True:
                status = ProjectionStatus.FINALIZED
                reason = None
            else:
                status = ProjectionStatus.STALE
                reason = (
                    ProjectionReason.FRESHNESS_STALE
                    if fresh is False
                    else ProjectionReason.FRESHNESS_UNVERIFIED
                )
        next_cursor = _hex(rows[-1].escrow_id) if has_more and rows else None
        return ExplorerStream(
            contract=ExplorerContract.JOB_ESCROW,
            status=status,
            reason=reason,
            checkpoint=public_checkpoint,
            escrows=escrows,
            next_after_escrow_id=next_cursor,
        )
