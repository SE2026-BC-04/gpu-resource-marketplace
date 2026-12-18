"""B04B-P persistence: the provider store and the Indexer projection over ``0025_provider_registrations`` (PROPOSED).

Two adapters, one per runtime identity, and no port: the registry-event port amendment is TV1/Agent C's (DEC-P3-B04BP-
PREPARATION-01 Q5), so this module is the persistence the typed port will wrap.

* :class:`PostgresProviderPreparationStore` runs as ``gpm_manager_app``. One unit of work takes the locks in the order of
  ``TV2_D_LIST_PERSISTENCE.md`` section 5 as amended: the Worker fence (shared), the registry stream fence (exclusive),
  the account wallet lock (exclusive, except for a deactivation), then writes. The relay ``enqueue`` callback runs inside
  the same transaction, before the pending intent is written, so the action and the intent commit together or not at all.
  The ``0025`` guard refuses a writer that did not take those locks, and no RPC, signing or nested unit of work runs
  under them.
* :class:`PostgresProviderProjection` runs as the Indexer: the stream fence first and nothing else, one transaction with
  the verified observation and the projection of exactly the matching event.
* A COMMIT whose answer is lost is :class:`CommitOutcomeUnknown`: read back with :meth:`read` (it takes the same fence,
  so an in-doubt transaction is waited for) and never mint a second action.
* A refusal by the guards is :class:`ProviderRefused` and nothing is durable. Anything else that stops the call is
  :class:`ProviderStoreUnavailable`.

``read_current`` is the one quote-path read. It answers only when the state is current, and it never reports a reason a
caller could act on: no row is ``PROVIDER_STALE``. The freshness bound is a parameter (``PENDING_PARAMS``): an absent or
non-positive bound refuses.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy import text

from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey, require, require_bytes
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

PROVIDER_GUARD = "trg_provider_registrations_guard"
EVIDENCE_GUARD = "trg_indexer_stream_verifications_guard"


class ProviderKind(StrEnum):
    REGISTER = "REGISTER"
    UPDATE = "UPDATE"
    DEACTIVATE = "DEACTIVATE"
    REACTIVATE = "REACTIVATE"


class ProviderStoreUnavailable(Exception):
    """The database did not complete the call and nothing is durable."""


class ProviderRefused(Exception):
    """A guard of ``0025`` refused the change; nothing is durable. Carries the guard name only."""

    def __init__(self, guard: str) -> None:
        super().__init__("provider registration change refused")
        self.guard = guard


@dataclass(frozen=True)
class PendingIntent:
    """What the Manager intends: exactly one open action of one kind, with its binding and wallet unless deactivating."""

    kind: ProviderKind
    action_id: bytes
    action_digest: bytes
    expected_version: int
    binding_id: UUID | None
    binding_version: int | None
    wallet: bytes | None

    def __post_init__(self) -> None:
        require(isinstance(self.kind, ProviderKind), "kind")
        require_bytes(self.action_id, 32, "action_id", nonzero=True)
        require_bytes(self.action_digest, 32, "action_digest", nonzero=True)
        require(type(self.expected_version) is int and self.expected_version >= 0, "expected_version")
        require((self.kind is ProviderKind.REGISTER) == (self.expected_version == 0), "expected_version")
        if self.kind is ProviderKind.DEACTIVATE:
            require(self.binding_id is None and self.binding_version is None and self.wallet is None, "binding")
        else:
            require(isinstance(self.binding_id, UUID), "binding_id")
            require(type(self.binding_version) is int and self.binding_version >= 1, "binding_version")
            require_bytes(self.wallet, 20, "wallet", nonzero=True)


class NotVerifiedReason(StrEnum):
    NOT_FOUND = "NOT_FOUND"
    NOT_PENDING = "NOT_PENDING"
    CONTRADICTORY = "CONTRADICTORY"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class NotVerified:
    """No send is eligible: the registration is missing, no longer pending, contradicts the action, or was unreadable."""

    reason: NotVerifiedReason


@dataclass(frozen=True)
class VerifiedProviderObligation:
    """Exactly one current registration that is bound to the action. Carries the verified fields only."""

    row_id: UUID
    stream: DeploymentKey
    provider_ref: bytes
    worker_id: UUID
    kind: ProviderKind
    action_id: bytes
    action_digest: bytes
    expected_version: int


@dataclass(frozen=True)
class ProviderState:
    row_id: UUID
    chain_version: int
    chain_active: bool
    wallet: bytes | None
    binding_id: UUID | None
    binding_version: int | None
    pending: PendingIntent | None
    version: int


@dataclass(frozen=True)
class ProviderRecord:
    """A Worker's one registration on a stream: the provider reference with the stored state."""

    provider_ref: bytes
    state: ProviderState


@dataclass(frozen=True)
class ClosedNoEventEvidence:
    """Stored proof that the relay closed this registration's pending action with no event: read, never asserted.

    Every field is read from the registration row and its ``chain_actions`` row in one transaction under the shared
    stream fence; the caller supplies only what to look for. ``state`` is ``NOT_APPLICABLE`` and ``precondition_code``
    is ``PROVIDER_VERSION_PASSED`` by construction. It carries no close block, hash or digest: the Manager has no read
    of them, so it is not a ``FinalizedProof`` and cannot be turned into one.
    """

    row_id: UUID
    stream: DeploymentKey
    worker_id: UUID
    kind: ProviderKind
    action_id: bytes
    action_digest: bytes
    expected_version: int


# The reference currentness read: a row only when the finalized state is current. Parameters are the exact stream, the
# Worker, the provider reference, the quoted version and payee, and the freshness bound in seconds.
CURRENT_READ = text(
    """
SELECT p.id FROM public.provider_registrations AS p
JOIN public.workers AS w ON w.id = p.worker_id
JOIN public.wallet_bindings AS b ON b.id = p.wallet_binding_id
JOIN public.indexer_checkpoints AS c
    ON c.chain_id = p.chain_id AND c.contract = p.contract AND c.deployment_id = p.deployment_id
JOIN public.indexer_stream_verifications AS v
    ON v.chain_id = p.chain_id AND v.contract = p.contract AND v.deployment_id = p.deployment_id
WHERE p.chain_id = :chain_id AND p.contract = :contract AND p.deployment_id = :deployment_id
    AND p.worker_id = :worker_id AND p.provider_ref = :provider_ref
    AND p.chain_version >= 1 AND p.chain_active AND p.chain_version = :version AND p.wallet = :payee
    AND p.pending_action_id IS NULL
    AND b.state = 'ACTIVE' AND b.user_id = w.user_id AND b.chain_id = p.chain_id
    AND b.version = p.wallet_binding_version AND b.address = p.wallet
    AND c.quarantine_reason IS NULL AND c.block_number >= p.block_number
    AND v.verified_block_number = c.block_number AND v.verified_block_hash = c.block_hash
    AND v.verified_generation = c.generation
    AND v.verified_at <= clock_timestamp()
    AND v.verified_at > clock_timestamp() - make_interval(secs => CAST(:bound AS double precision))
"""
)

_ROW = text(
    "SELECT id, chain_version, chain_active, wallet, wallet_binding_id, wallet_binding_version, version,"
    " pending_action_id, pending_kind, pending_action_digest, pending_expected_version, pending_binding_id,"
    " pending_binding_version, pending_wallet FROM public.provider_registrations"
    " WHERE chain_id = :chain_id AND contract = :contract AND deployment_id = :deployment_id"
    " AND provider_ref = :provider_ref"
)
_ROW_FOR_WORKER = text(
    "SELECT id, provider_ref, chain_version, chain_active, wallet, wallet_binding_id, wallet_binding_version, version,"
    " pending_action_id, pending_kind, pending_action_digest, pending_expected_version, pending_binding_id,"
    " pending_binding_version, pending_wallet FROM public.provider_registrations"
    " WHERE chain_id = :chain_id AND contract = :contract AND deployment_id = :deployment_id"
    " AND worker_id = :worker_id"
)
# The guard's own predicate of the no-event clear (``0025`` with the quarantine condition of ``0029``), read-only, with
# the columns the Manager may read. A closed action that carries a ``quarantine_reason`` is never evidence.
_NO_EVENT_CLOSE = text(
    "SELECT r.id, r.worker_id, r.pending_kind, r.pending_action_id, r.pending_action_digest,"
    " r.pending_expected_version FROM public.provider_registrations AS r"
    " JOIN public.chain_actions AS a ON a.chain_id = r.chain_id AND a.target_contract = r.contract"
    " AND a.deployment_id = r.deployment_id AND a.action_id = r.pending_action_id"
    " AND a.expected_digest = r.pending_action_digest AND a.kind = r.pending_kind || '_PROVIDER'"
    " AND a.obligation_id = r.id"
    " WHERE r.id = :id AND r.chain_id = :chain_id AND r.contract = :contract AND r.deployment_id = :deployment_id"
    " AND r.pending_action_id = :action_id AND r.pending_action_digest = :action_digest"
    " AND r.pending_kind <> 'REGISTER' AND a.state = 'NOT_APPLICABLE'"
    " AND a.precondition_code = 'PROVIDER_VERSION_PASSED' AND a.quarantine_reason IS NULL"
)
_OBLIGATION = text(
    "SELECT id, worker_id, chain_id, contract, deployment_id, provider_ref, pending_action_id, pending_kind,"
    " pending_action_digest, pending_expected_version FROM public.provider_registrations"
    " WHERE id = :id OR (chain_id = :chain_id AND contract = :contract AND deployment_id = :deployment_id"
    " AND (provider_ref = :provider_ref OR pending_action_id = :action_id))"
)
_WORKER_LOCK = text(
    "SELECT pg_catalog.pg_advisory_xact_lock_shared(pg_catalog.hashtextextended('gpm:worker-key:' || CAST(:name AS pg_catalog.text), 0))"
)
_EXCLUSIVE_LOCK = text("SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(:name, 0))")
_SHARED_LOCK = text("SELECT pg_catalog.pg_advisory_xact_lock_shared(pg_catalog.hashtextextended(:name, 0))")
_ACCOUNT = text("SELECT user_id FROM public.workers WHERE id = :worker_id")


def _stream_name(stream: DeploymentKey) -> str:
    return f"chain_index:{stream.chain_id}:{stream.contract.hex()}:{stream.deployment_id.hex()}"


def _key(stream: DeploymentKey, provider_ref: bytes) -> dict[str, Any]:
    return {
        "chain_id": stream.chain_id,
        "contract": stream.contract,
        "deployment_id": stream.deployment_id,
        "provider_ref": provider_ref,
    }


def _state(row: Any) -> ProviderState:
    pending = None
    if row.pending_action_id is not None:
        pending = PendingIntent(
            ProviderKind(row.pending_kind),
            bytes(row.pending_action_id),
            bytes(row.pending_action_digest),
            row.pending_expected_version,
            row.pending_binding_id,
            row.pending_binding_version,
            None if row.pending_wallet is None else bytes(row.pending_wallet),
        )
    return ProviderState(
        row.id,
        row.chain_version,
        row.chain_active,
        None if row.wallet is None else bytes(row.wallet),
        row.wallet_binding_id,
        row.wallet_binding_version,
        pending,
        row.version,
    )


class _Store:
    def __init__(self, unit_of_work: PostgresUnitOfWork) -> None:
        self._unit = unit_of_work

    def _write(self, body: Callable[[Transaction], T | Abandon[T]], guards: tuple[str, ...]) -> T:
        try:
            result = self._unit.write(body)
        except DependencyUnavailable as error:
            if error.constraint in guards:
                raise ProviderRefused(error.constraint) from None
            raise ProviderStoreUnavailable from None
        if isinstance(result, Committed | Abandoned):
            return result.value
        if isinstance(result, CommitUnknown):
            raise CommitOutcomeUnknown
        raise ProviderStoreUnavailable

    def read(self, stream: DeploymentKey, provider_ref: bytes) -> ProviderState | None:
        """Read back the row under the shared stream fence; an in-doubt writer is waited for, so absent means rolled back."""
        require_bytes(provider_ref, 32, "provider_ref", nonzero=True)

        def body(tx: Transaction) -> ProviderState | None:
            tx.execute(_SHARED_LOCK, {"name": _stream_name(stream)})
            row = tx.execute(_ROW, _key(stream, provider_ref)).first()
            return None if row is None else _state(row)

        try:
            return self._unit.read(body)
        except DependencyUnavailable:
            raise ProviderStoreUnavailable from None

    def read_for_worker(self, stream: DeploymentKey, worker_id: UUID) -> ProviderRecord | None:
        """The Worker's one registration on this stream, read under the shared stream fence; absent is ``None``.

        ``uq_provider_registrations_worker`` allows at most one row per Worker and stream. Only the stored columns the
        API and the Manager already read are selected, and the stream fence is taken as in :meth:`read`, so an in-doubt
        writer is waited for.
        """
        if not isinstance(worker_id, UUID):
            raise ProviderStoreUnavailable

        def body(tx: Transaction) -> ProviderRecord | None:
            tx.execute(_SHARED_LOCK, {"name": _stream_name(stream)})
            row = tx.execute(
                _ROW_FOR_WORKER,
                {
                    "chain_id": stream.chain_id,
                    "contract": stream.contract,
                    "deployment_id": stream.deployment_id,
                    "worker_id": worker_id,
                },
            ).first()
            return None if row is None else ProviderRecord(bytes(row.provider_ref), _state(row))

        try:
            return self._unit.read(body)
        except DependencyUnavailable:
            raise ProviderStoreUnavailable from None

    def read_current(
        self,
        stream: DeploymentKey,
        *,
        worker_id: UUID,
        provider_ref: bytes,
        version: int,
        payee: bytes,
        freshness_bound_seconds: float | None,
    ) -> bool:
        """True only for current provider state. Absent, stale, pending, quarantined or unbound all answer False."""
        if (
            freshness_bound_seconds is None
            or isinstance(freshness_bound_seconds, bool)
            or not math.isfinite(freshness_bound_seconds)
            or freshness_bound_seconds <= 0
        ):
            return False  # PENDING_PARAMS: without an approved positive finite bound nothing is current
        require_bytes(provider_ref, 32, "provider_ref", nonzero=True)
        require_bytes(payee, 20, "payee", nonzero=True)

        def body(tx: Transaction) -> bool:
            tx.execute(_SHARED_LOCK, {"name": _stream_name(stream)})  # position 4 of the lock order
            return (
                tx.execute(
                    CURRENT_READ,
                    {
                        "chain_id": stream.chain_id,
                        "contract": stream.contract,
                        "deployment_id": stream.deployment_id,
                        "worker_id": worker_id,
                        "provider_ref": provider_ref,
                        "version": version,
                        "payee": payee,
                        "bound": float(freshness_bound_seconds),
                    },
                ).first()
                is not None
            )

        try:
            return self._unit.read(body)
        except DependencyUnavailable:
            raise ProviderStoreUnavailable from None


class PostgresProviderPreparationStore(_Store):
    """The Manager's side: durable intent, atomic with the relay action."""

    def prepare(
        self,
        stream: DeploymentKey,
        *,
        row_id: UUID,
        worker_id: UUID,
        provider_ref: bytes,
        intent: PendingIntent,
        enqueue: Callable[[Transaction], None],
    ) -> ProviderState:
        """Insert (register) or update the row with ``intent``. ``enqueue`` writes the relay action in the same unit.

        ``enqueue`` must create the ``chain_actions`` row whose ``obligation_id`` is ``row_id`` and whose digest and kind
        are the intent's; the guard refuses anything else. It runs after the locks and before the intent.
        """
        require_bytes(provider_ref, 32, "provider_ref", nonzero=True)

        def body(tx: Transaction) -> ProviderState:
            tx.execute(_WORKER_LOCK, {"name": worker_id})
            tx.execute(_EXCLUSIVE_LOCK, {"name": _stream_name(stream)})
            if intent.kind is not ProviderKind.DEACTIVATE:
                user = tx.execute(_ACCOUNT, {"worker_id": worker_id}).scalar_one_or_none()
                if user is None:
                    raise ProviderStoreUnavailable
                tx.execute(_EXCLUSIVE_LOCK, {"name": f"wallet:{user}:{stream.chain_id}"})
            enqueue(tx)
            values = {
                "action": intent.action_id,
                "kind": intent.kind.value,
                "digest": intent.action_digest,
                "expected": intent.expected_version,
                "binding": intent.binding_id,
                "bversion": intent.binding_version,
                "wallet": intent.wallet,
            }
            if intent.kind is ProviderKind.REGISTER:
                tx.execute(
                    text(
                        "INSERT INTO public.provider_registrations (id, worker_id, chain_id, contract, deployment_id,"
                        " provider_ref, pending_action_id, pending_kind, pending_action_digest,"
                        " pending_expected_version, pending_binding_id, pending_binding_version, pending_wallet)"
                        " VALUES (:id, :worker_id, :chain_id, :contract, :deployment_id, :provider_ref, :action, :kind,"
                        " :digest, :expected, :binding, :bversion, :wallet)"
                    ),
                    _key(stream, provider_ref) | values | {"id": row_id, "worker_id": worker_id},
                )
            else:
                updated = tx.execute(
                    text(
                        "UPDATE public.provider_registrations SET version = version + 1, pending_action_id = :action,"
                        " pending_kind = :kind, pending_action_digest = :digest, pending_expected_version = :expected,"
                        " pending_binding_id = :binding, pending_binding_version = :bversion, pending_wallet = :wallet"
                        " WHERE id = :id AND worker_id = :worker_id AND chain_id = :chain_id AND contract = :contract"
                        " AND deployment_id = :deployment_id AND provider_ref = :provider_ref"
                    ),
                    # the full identity the caller supplied: the state read back below is this very row's
                    _key(stream, provider_ref) | values | {"id": row_id, "worker_id": worker_id},
                )
                if updated.rowcount != 1:
                    # no row has this id, Worker, stream and provider reference together: nothing was changed, and
                    # raising here rolls back the action written by ``enqueue`` as well
                    raise ProviderStoreUnavailable
            row = tx.execute(_ROW, _key(stream, provider_ref)).first()
            if row is None:
                raise ProviderStoreUnavailable
            return _state(row)

        return self._write(body, (PROVIDER_GUARD,))


    def read_no_event_close(
        self,
        *,
        row_id: UUID,
        stream: DeploymentKey,
        action_id: bytes,
        action_digest: bytes,
    ) -> ClosedNoEventEvidence | None:
        """The stored evidence for the guarded no-event clear, or ``None`` when the relay has not closed it so.

        One read under the shared stream fence of exactly the predicate the ``0025`` guard applies: the registration
        is pending on this action, the kind is not a register, and the ``chain_actions`` row of the same stream, action
        id, digest, kind and obligation is ``NOT_APPLICABLE`` with ``PROVIDER_VERSION_PASSED`` and carries no
        ``quarantine_reason`` (the Manager reads it since ``0029``; a role that cannot read it raises
        :class:`ProviderStoreUnavailable`, never evidence). It is an early answer
        only: the guard re-judges the clear itself (version, fence, quarantine), so a ``None`` here is final for this
        read and a value never replaces the guard. The quarantine column read requires the ``0029`` grant. An unreadable store raises
        :class:`ProviderStoreUnavailable`.
        """
        require_bytes(action_id, 32, "action_id", nonzero=True)
        require_bytes(action_digest, 32, "action_digest", nonzero=True)
        if not isinstance(row_id, UUID):
            raise ProviderStoreUnavailable

        def body(tx: Transaction) -> Any:
            tx.execute(_SHARED_LOCK, {"name": _stream_name(stream)})
            return tx.execute(
                _NO_EVENT_CLOSE,
                {
                    "id": row_id,
                    "chain_id": stream.chain_id,
                    "contract": stream.contract,
                    "deployment_id": stream.deployment_id,
                    "action_id": bytes(action_id),
                    "action_digest": bytes(action_digest),
                },
            ).first()

        try:
            row = self._unit.read(body)
        except DependencyUnavailable:
            raise ProviderStoreUnavailable from None
        if row is None:
            return None
        return ClosedNoEventEvidence(
            row.id,
            stream,
            row.worker_id,
            ProviderKind(row.pending_kind),
            bytes(row.pending_action_id),
            bytes(row.pending_action_digest),
            row.pending_expected_version,
        )

    def verify_provider_obligation(
        self,
        *,
        row_id: UUID,
        stream: DeploymentKey,
        provider_ref: bytes,
        worker_id: UUID,
        kind: ProviderKind,
        action_id: bytes,
        action_digest: bytes,
        expected_version: int,
    ) -> VerifiedProviderObligation | NotVerified:
        """One read under the shared stream fence: is exactly one registration pending on exactly this action?

        Never raises. The row id, stream, provider reference, Worker, pending kind, action id, digest and expected
        version must all belong to the same single row. A row that is missing is ``NOT_FOUND``; one whose intent was
        cleared is ``NOT_PENDING``; more than one candidate, a foreign row or any field that differs is
        ``CONTRADICTORY``; an unreadable store or a lock timeout is ``UNAVAILABLE``. Only a verified result for the exact
        action makes a send eligible.
        """
        try:
            if not (
                isinstance(row_id, UUID)
                and isinstance(worker_id, UUID)
                and isinstance(kind, ProviderKind)
                and isinstance(provider_ref, bytes | bytearray)
                and isinstance(action_id, bytes | bytearray)
                and isinstance(action_digest, bytes | bytearray)
                and len(provider_ref) == len(action_id) == len(action_digest) == 32
                and type(expected_version) is int
            ):
                return NotVerified(NotVerifiedReason.CONTRADICTORY)

            def body(tx: Transaction) -> list[Any]:
                tx.execute(_SHARED_LOCK, {"name": _stream_name(stream)})
                return list(
                    tx.execute(
                        _OBLIGATION,
                        {
                            "id": row_id,
                            "chain_id": stream.chain_id,
                            "contract": stream.contract,
                            "deployment_id": stream.deployment_id,
                            "provider_ref": bytes(provider_ref),
                            "action_id": bytes(action_id),
                        },
                    ).all()
                )

            rows = self._unit.read(body)
            if len(rows) == 0:
                return NotVerified(NotVerifiedReason.NOT_FOUND)
            if len(rows) != 1:
                return NotVerified(NotVerifiedReason.CONTRADICTORY)
            row = rows[0]
            if (
                row.id != row_id
                or row.worker_id != worker_id
                or row.chain_id != stream.chain_id
                or bytes(row.contract) != stream.contract
                or bytes(row.deployment_id) != stream.deployment_id
                or bytes(row.provider_ref) != bytes(provider_ref)
            ):
                return NotVerified(NotVerifiedReason.CONTRADICTORY)
            if row.pending_action_id is None:
                return NotVerified(NotVerifiedReason.NOT_PENDING)
            if (
                bytes(row.pending_action_id) != bytes(action_id)
                or bytes(row.pending_action_digest) != bytes(action_digest)
                or row.pending_kind != kind.value
                or row.pending_expected_version != expected_version
            ):
                return NotVerified(NotVerifiedReason.CONTRADICTORY)
            return VerifiedProviderObligation(
                row.id, stream, bytes(provider_ref), worker_id, kind, bytes(action_id), bytes(action_digest),
                expected_version,
            )
        except Exception:  # noqa: BLE001 - this read answers every failure as a closed gate and never raises
            return NotVerified(NotVerifiedReason.UNAVAILABLE)


_PROJECT = text(
    "UPDATE public.provider_registrations SET chain_version = :chain_version,"
    " chain_active = :chain_active, wallet = :wallet, wallet_binding_id = :binding_id,"
    " wallet_binding_version = :binding_version, block_number = :block_number, tx_hash = :tx_hash,"
    " log_index = :log_index, version = version + 1, pending_action_id = NULL, pending_kind = NULL,"
    " pending_action_digest = NULL, pending_expected_version = NULL, pending_binding_id = NULL,"
    " pending_binding_version = NULL, pending_wallet = NULL WHERE id = :row_id"
)
# Pending rows of one stream whose action id and digest match an event that is already stored (finalized and decoded
# by the consumer), in log order. The stored event, not the caller, supplies the position.
_RECONCILABLE = text(
    "SELECT r.id, r.wallet, r.wallet_binding_id, r.wallet_binding_version, r.pending_kind, r.pending_wallet,"
    " r.pending_binding_id, r.pending_binding_version, r.pending_expected_version,"
    " e.block_number AS event_block, e.tx_hash AS event_tx, e.log_index AS event_log"
    " FROM public.provider_registrations AS r JOIN public.chain_events AS e"
    " ON e.chain_id = r.chain_id AND e.contract = r.contract AND e.deployment_id = r.deployment_id"
    " AND e.action_id = r.pending_action_id AND e.action_digest = r.pending_action_digest"
    " WHERE r.chain_id = :chain_id AND r.contract = :contract AND r.deployment_id = :deployment_id"
    " AND r.pending_action_id IS NOT NULL ORDER BY e.block_number, e.log_index"
)


def _project(
    tx: Transaction, row: Any, kind: ProviderKind, version: int, block_number: int, tx_hash: bytes, log_index: int
) -> None:
    """Write the projection of one event over the row's pending intent. The ``0025`` guard judges the result."""
    deactivating = kind is ProviderKind.DEACTIVATE
    tx.execute(
        _PROJECT,
        {
            "row_id": row.id,
            "chain_version": version,
            "chain_active": not deactivating,
            "wallet": row.wallet if deactivating else row.pending_wallet,
            "binding_id": row.wallet_binding_id if deactivating else row.pending_binding_id,
            "binding_version": row.wallet_binding_version if deactivating else row.pending_binding_version,
            "block_number": block_number,
            "tx_hash": tx_hash,
            "log_index": log_index,
        },
    )


def reconcile_pending_in(tx: Transaction, stream: DeploymentKey) -> int:
    """The body of :meth:`PostgresProviderProjection.reconcile_pending`, for a transaction that is already open."""
    tx.execute(_EXCLUSIVE_LOCK, {"name": _stream_name(stream)})
    rows = tx.execute(
        _RECONCILABLE,
        {"chain_id": stream.chain_id, "contract": stream.contract, "deployment_id": stream.deployment_id},
    ).all()
    for row in rows:
        _project(
            tx,
            row,
            ProviderKind(row.pending_kind),
            row.pending_expected_version + 1,
            row.event_block,
            bytes(row.event_tx),
            row.event_log,
        )
    return len(rows)


@dataclass(frozen=True)
class FinalizedProviderEvent:
    """One finalized registry event, with only what a decoded log carries (no row id, no binding, no wallet).

    The adapter resolves the registration row and the pending intent inside its own transaction, after the stream fence;
    the wallet and binding written to the projection are the pending intent's, never supplied by the caller. The
    ``0025`` guard then checks the stored event (topic0, provider reference, action id, digest, version, data layout).
    """

    kind: ProviderKind
    provider_ref: bytes
    action_id: bytes
    action_digest: bytes
    version: int
    block_number: int
    tx_hash: bytes
    log_index: int

    def __post_init__(self) -> None:
        require(isinstance(self.kind, ProviderKind), "kind")
        require_bytes(self.provider_ref, 32, "provider_ref", nonzero=True)
        require_bytes(self.action_id, 32, "action_id", nonzero=True)
        require_bytes(self.action_digest, 32, "action_digest", nonzero=True)
        require(type(self.version) is int and self.version >= 1, "version")
        require(type(self.block_number) is int and self.block_number >= 0, "block_number")
        require_bytes(self.tx_hash, 32, "tx_hash")
        require(type(self.log_index) is int and self.log_index >= 0, "log_index")


class PostgresProviderProjection(_Store):
    """The Indexer's side. Runs as the Indexer identity once its login exists (NOT_RUN until then)."""

    def observe(self, stream: DeploymentKey, *, block_number: int, block_hash: bytes, generation: int) -> None:
        """Record that the checkpoint head was verified against the chain. Never call this for a heartbeat."""
        require_bytes(block_hash, 32, "block_hash")

        def body(tx: Transaction) -> None:
            tx.execute(_EXCLUSIVE_LOCK, {"name": _stream_name(stream)})
            values = {
                "chain_id": stream.chain_id,
                "contract": stream.contract,
                "deployment_id": stream.deployment_id,
                "number": block_number,
                "hash": block_hash,
                "generation": generation,
            }
            updated = tx.execute(
                text(
                    "UPDATE public.indexer_stream_verifications SET verified_block_number = :number,"
                    " verified_block_hash = :hash, verified_generation = :generation WHERE chain_id = :chain_id"
                    " AND contract = :contract AND deployment_id = :deployment_id"
                ),
                values,
            )
            if updated.rowcount == 0:
                tx.execute(
                    text(
                        "INSERT INTO public.indexer_stream_verifications (chain_id, contract, deployment_id,"
                        " verified_block_number, verified_block_hash, verified_generation) VALUES (:chain_id,"
                        " :contract, :deployment_id, :number, :hash, :generation)"
                    ),
                    values,
                )

        self._write(body, (EVIDENCE_GUARD,))

    def apply_finalized(self, stream: DeploymentKey, event: FinalizedProviderEvent) -> bool:
        """Project the event of the pending action and clear the intent. False: no pending row matches, nothing changed.

        An event of another party's provider, or one already applied, is a normal chain fact and returns False. A
        pending row that the event contradicts is refused by the guard.
        """

        def body(tx: Transaction) -> bool:
            tx.execute(_EXCLUSIVE_LOCK, {"name": _stream_name(stream)})
            row = tx.execute(_ROW, _key(stream, event.provider_ref)).first()
            if (
                row is None
                or row.pending_action_id is None
                or bytes(row.pending_action_id) != event.action_id
                or bytes(row.pending_action_digest) != event.action_digest
                or row.pending_kind != event.kind.value
            ):
                return False
            _project(
                tx, row, event.kind, event.version, event.block_number, event.tx_hash, event.log_index
            )
            return True

        return self._write(body, (PROVIDER_GUARD,))

    def reconcile_pending(self, stream: DeploymentKey) -> int:
        """Re-apply finalized provider events whose pending intent is still set; returns how many rows were applied.

        This closes the window in which the chain index commit (events, escrow projection, checkpoint) and the provider
        projection are separate transactions: a crash between them leaves the event stored and the intent pending. The
        projection is re-derived from the stored event. Call ``observe`` for the current head first: the ``0025`` guard
        refuses an apply until the verification equals the checkpoint. A cleared row, a pending row with no stored event
        of its action and digest, and an event stored under another stream are never touched.
        """

        return self._write(lambda tx: reconcile_pending_in(tx, stream), (PROVIDER_GUARD,))
