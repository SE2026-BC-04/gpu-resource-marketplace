"""Trusted verification read provider for V-OUT (TV2-P2B-13).

Implements TV3's ``TrustedVerificationReadPortV1`` over the shared unit of work, as the
native Manager login, under DEC-P2C-TRUSTED-READ-01. The consumer types and obligations
are in ``result_verification/trusted_snapshot_v1.py``. Nothing mounts or calls this yet.

Consistency strategy (two statements, one source):

1. The signed ``key_id`` is not a column; it exists only inside the retained bytes. The
   first statement reads the row's state, bytes and stored hash, and TV3's
   ``read_signed_key_id_v1`` takes the ``key_id`` from them.
2. The second statement reads the Inbox row, its bound attempt and Job, and the key row
   of that ``key_id`` together. Under ``READ COMMITTED`` one statement sees one
   snapshot, and **every value handed out comes from this statement**.
3. If it no longer finds the row ``PENDING`` with the bytes and hash the ``key_id`` was
   taken from, there is no snapshot.

No row lock is taken and the isolation level is not changed. The snapshot may be stale
once returned; the locked recheck of the finalization ports stays authoritative.

The key is looked up by ``key_id`` (primary key) without a Worker filter, so another
Worker's row reaches the verifier. Only the absence of that row in a statement that
succeeded is ``KEY_ABSENT``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.repositories.unit_of_work import (
    MANAGER_IDENTITY,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
    TransactionOwnershipLost,
)
from gpu_marketplace.result_verification.trusted_snapshot_v1 import (
    InboxCandidateSnapshotV1,
    TrustedContextSnapshotV1,
    TrustedReadUnavailableV1,
    VerificationSnapshotV1,
)
from gpu_marketplace.result_verification.verifier_v1 import (
    KEY_ABSENT,
    TrustedWorkerKeyV1,
    read_signed_key_id_v1,
)

logger = logging.getLogger(__name__)

_CANDIDATE_SQL = text(
    "SELECT state, original_envelope_raw, envelope_sha256 "
    "FROM result_inbox WHERE id = :inbox_id"
)
_SNAPSHOT_SQL = text(
    "SELECT i.state, i.id AS inbox_id, i.result_id, i.envelope_sha256, i.original_envelope_raw, "
    "i.bound_job_id, i.bound_attempt_id, i.received_at, "
    "a.job_id, a.attempt_id, j.worker_id, j.listing_id, "
    "k.key_id, k.worker_id AS key_worker_id, k.public_key_raw, k.retired_at "
    "FROM result_inbox AS i "
    "JOIN execution_attempts AS a "
    "ON a.job_id = i.bound_job_id AND a.attempt_id = i.bound_attempt_id "
    "JOIN jobs AS j ON j.id = a.job_id "
    "LEFT JOIN worker_public_keys AS k ON k.key_id = :key_id "
    "WHERE i.id = :inbox_id"
)


class PostgresTrustedVerificationReadV1:
    """``read_verification_snapshot`` in one short read-only Manager unit of work.

    ``sessions`` must connect as the native Manager login. The two timeouts belong to the
    runtime budget. ``max_bytes`` and ``max_depth`` must be the approved parser limits the
    consumer verifies with; nothing here can check that the two sides agree.

    Every raised ``TrustedReadUnavailableV1`` and every verifier fault carries the shared
    unit of work's ``uow_cleanup``. ``read_and_verify_v1`` re-raises unavailability fresh,
    so an owner that must act on the cleanup status has to call this method directly.
    """

    def __init__(
        self,
        sessions: Callable[[], Session],
        *,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
        max_bytes: int,
        max_depth: int,
    ) -> None:
        for name, value in (("max_bytes", max_bytes), ("max_depth", max_depth)):
            if type(value) is not int:
                raise TypeError(f"{name} must be an int")
            if value < 1:
                raise ValueError(f"{name} must be positive")
        self._unit = PostgresUnitOfWork(
            sessions,
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )
        self._max_bytes = max_bytes
        self._max_depth = max_depth

    def read_verification_snapshot(
        self, inbox_id: UUID, *, report: UowCleanupReportSink | None = None
    ) -> VerificationSnapshotV1:
        """Return a detached snapshot after the Session is released.

        ``report`` is the optional one-shot cleanup sink of this operation, handed to the unit
        of work only; a refused ``inbox_id`` publishes nothing. ``read_and_verify_v1`` does not
        pass it, so a managed caller binds it around this method.

        Raises ``TrustedReadUnavailableV1`` (candidate missing, not ``PENDING``, drifted or
        unreadable, a dependency or cleanup failure, or lost transaction ownership) or the
        ``SignedV1VerificationFault`` of ``read_signed_key_id_v1``. Neither is a verdict and
        nothing is written.
        """
        if type(inbox_id) is not UUID:
            raise TypeError("inbox_id must be a uuid.UUID")
        try:
            return self._unit.read(lambda transaction: self._read(transaction, inbox_id), report=report)
        except (DependencyUnavailable, TransactionOwnershipLost) as error:
            cleanup = error.uow_cleanup
        # Raised outside the handler: ``TransactionOwnershipLost`` holds the value that was
        # read, and nothing may lead from the boundary error back to it.
        unavailable = TrustedReadUnavailableV1()
        unavailable.uow_cleanup = cleanup  # type: ignore[attr-defined]
        raise unavailable

    def _read(self, transaction: Transaction, inbox_id: UUID) -> VerificationSnapshotV1:
        candidate = transaction.execute(_CANDIDATE_SQL, {"inbox_id": inbox_id}).one_or_none()
        if candidate is None or candidate.state != "PENDING":
            raise TrustedReadUnavailableV1()
        key_id = read_signed_key_id_v1(
            candidate.original_envelope_raw,
            envelope_sha256=candidate.envelope_sha256,
            max_bytes=self._max_bytes,
            max_depth=self._max_depth,
        )
        row = transaction.execute(
            _SNAPSHOT_SQL, {"inbox_id": inbox_id, "key_id": key_id}
        ).one_or_none()
        if (
            row is None
            or row.state != "PENDING"
            or row.original_envelope_raw != candidate.original_envelope_raw
            or row.envelope_sha256 != candidate.envelope_sha256
        ):
            raise TrustedReadUnavailableV1()
        if row.result_id is None:
            # B-IF-07 item 9: the schema accepts it, the contract says it cannot exist. The
            # port has no outcome of its own for it, so the alert is this log record.
            logger.error("trusted_read_invariant_break", extra={"reason": "PENDING_WITHOUT_RESULT_ID"})
            raise TrustedReadUnavailableV1()
        try:
            return _snapshot(row)
        except (TypeError, ValueError):
            logger.error("trusted_read_row_unreadable")
            raise TrustedReadUnavailableV1() from None


def _snapshot(row: Any) -> VerificationSnapshotV1:
    key = (
        KEY_ABSENT
        if row.key_id is None
        else TrustedWorkerKeyV1(
            key_id=row.key_id,
            worker_id=row.key_worker_id,
            public_key_raw=row.public_key_raw,
            retired_at=row.retired_at,
        )
    )
    return VerificationSnapshotV1(
        inbox=InboxCandidateSnapshotV1(
            inbox_id=row.inbox_id,
            result_id=row.result_id,
            envelope_sha256=row.envelope_sha256,
            original_envelope_raw=row.original_envelope_raw,
            bound_job_id=row.bound_job_id,
            bound_attempt_id=row.bound_attempt_id,
            received_at=row.received_at,
        ),
        context=TrustedContextSnapshotV1(
            job_id=row.job_id,
            attempt_id=row.attempt_id,
            worker_id=row.worker_id,
            listing_id=row.listing_id,
        ),
        key=key,
    )
