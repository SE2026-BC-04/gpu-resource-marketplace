"""PostgreSQL provider of ``ResultIngressPort`` (TV2-P2B-12, ``TX-INBOX-INGRESS``).

Follows ``P2B_UOW_INTERFACES.md`` ``B-IF-02/03/04``, ``INBOX_DUPLICATE_PRIVILEGES.md``
(D-01 option C, D-02, D-17) and ``DEC-P2C-INGRESS-01``, on the shared unit of work with the
native API identity. Authentication, body bounds and strict parsing happen before this
adapter; it never verifies a signature, changes a Job or writes anything but one Inbox row.

One unit of work, ``READ COMMITTED``:

1. Unlocked locator ``job_id -> listing_id``, then lock Listing, then Job. The claimed
   Listing, Worker and attempt must match the locked rows. The attempt row is read under the
   Job lock without a row lock of its own: the API role holds no ``UPDATE`` on it and no
   runtime role may change it.
2. Probe the retained ``result_id`` before any eligibility test, so an exact replay stays a
   duplicate after the Job is terminal or the deadline has passed. ``SAME`` means equal
   SHA-256 **and** equal trusted Job/attempt binding. Under D-01 option C that is a collision
   resistance assumption, not literal byte equality; stored bytes are never selected.
3. A new candidate needs a bound attempt and a ``RUNNING`` Job. It is inserted with
   ``ON CONFLICT DO NOTHING`` (no target) and judged on the ``received_at`` PostgreSQL stored,
   taken after the locks: at or after ``hard_deadline_at`` the whole unit of work is rolled
   back. A suppressed conflict is explained by a fresh probe statement or fails closed.

An outcome leaves only after the unit of work has committed or rolled back. An unknown
COMMIT is decided by a new read-only unit of work from durable evidence; nothing is ever
inserted again.

**Cleanup reporting** (``DEC-P2A-DB-OWNERSHIP-01``). Each of the two units of work has its own
one-shot owner sink. ``report`` belongs to the write. ``reconcile_report`` issues the sink of the
reconciliation read and is called only when that read is about to run, after the write report
was published, so an owner never holds a capability that nothing will report to. The two are
given together or not at all: a managed write must not be followed by an unmanaged read. If no
second sink is issued, nothing is read and the COMMIT stays unknown. The unit of work alone
builds and publishes both reports; they never change an outcome.

Only the port's two exceptions cross the boundary, raised outside the
handler so that no driver error, statement or envelope stays attached to them. Log records
are fixed codes.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.repositories.unit_of_work import (
    API_IDENTITY,
    Abandon,
    Abandoned,
    Cleanup,
    Committed,
    CommitUnknown,
    PostgresUnitOfWork,
    Transaction,
    TransactionOwnershipLost,
)
from gpu_marketplace.result_ingress.ports import (
    Collision,
    CommitOutcomeUnknown,
    DependencyUnavailable,
    ExactDuplicate,
    Ineligible,
    IneligibleReason,
    IngestOutcome,
    Stored,
    UntrustedContext,
)

logger = logging.getLogger(__name__)

_LOCATE_SQL = text("SELECT listing_id FROM jobs WHERE id = :job_id")
_LOCK_LISTING_SQL = text("SELECT id FROM gpu_listings WHERE id = :listing_id FOR UPDATE")
_LOCK_JOB_SQL = text(
    "SELECT listing_id, worker_id, status FROM jobs "
    "WHERE id = :job_id AND listing_id = :listing_id FOR UPDATE"
)
_ATTEMPT_SQL = text(
    "SELECT hard_deadline_at FROM execution_attempts "
    "WHERE job_id = :job_id AND attempt_id = :attempt_id"
)
# Only columns the API may read: never the stored envelope.
_PROBE_SQL = text(
    "SELECT id, received_at, bound_job_id, bound_attempt_id, envelope_sha256 "
    "FROM result_inbox WHERE result_id = :result_id"
)
# No conflict target: naming one needs SELECT privileges on the arbiter columns and predicate.
_INSERT_SQL = text(
    "INSERT INTO result_inbox (result_id, claimed_job_id, claimed_attempt_id, bound_job_id, "
    "bound_attempt_id, original_envelope_raw, envelope_sha256) "
    "VALUES (:result_id, :job_id, :attempt_id, :job_id, :attempt_id, :raw, :sha256) "
    "ON CONFLICT DO NOTHING RETURNING id, received_at"
)


def is_late(received_at: datetime, hard_deadline_at: datetime) -> bool:
    """The deadline is strict: a receipt stored exactly at it is late."""
    return received_at >= hard_deadline_at


class PostgresResultIngress:
    """Synchronous Inbox adapter. ``sessions`` must log in as the native API role.

    Timeouts are required; their values belong to the runtime budget.
    """

    def __init__(
        self, sessions: Callable[[], Session], *, lock_timeout_ms: int, statement_timeout_ms: int
    ) -> None:
        self._unit = PostgresUnitOfWork(
            sessions,
            identity=API_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )

    def ingest_signed_result(
        self,
        raw: bytes,
        ctx: UntrustedContext,
        listing_hint: UUID,
        *,
        report: UowCleanupReportSink | None = None,
        reconcile_report: Callable[[], UowCleanupReportSink] | None = None,
    ) -> IngestOutcome:
        """Store one candidate receipt, or say why it was not stored.

        ``report`` and ``reconcile_report`` are the optional cleanup reporting pair described
        in the module docstring; a managed owner calls this method with both.
        """
        if (report is None) != (reconcile_report is None):
            raise TypeError("report and reconcile_report are given together or not at all")
        failure: type[Exception] = DependencyUnavailable
        try:
            digest = hashlib.sha256(raw).digest()
            result = self._unit.write(
                lambda tx: _admit(tx, raw, digest, ctx, listing_hint), report=report
            )
            if isinstance(result, Abandoned):
                return result.value
            if result.cleanup is not Cleanup.CLEAN:
                # The COMMIT classification stands; the release is not claimed to have worked.
                logger.error("ingress_cleanup_not_clean", extra={"cleanup": result.cleanup.value})
            if isinstance(result, Committed):
                return result.value
            if isinstance(result, CommitUnknown):
                reconciled = self._reconcile(result.intended, digest, ctx, reconcile_report)
                if reconciled is not None:
                    return reconciled
                failure = CommitOutcomeUnknown
                logger.error("ingress_commit_unknown_unreconciled")
            else:
                logger.error("ingress_commit_rolled_back")
        except TransactionOwnershipLost:
            failure = CommitOutcomeUnknown
            logger.error("ingress_ownership_lost")
        except Exception:  # noqa: BLE001 - only the port's own errors cross this boundary
            logger.error("ingress_dependency_failed")
        raise failure() from None

    def _reconcile(
        self,
        intended: Stored,
        digest: bytes,
        ctx: UntrustedContext,
        issue: Callable[[], UowCleanupReportSink] | None,
    ) -> IngestOutcome | None:
        """Decide an unknown COMMIT from what is durable now. ``None``: still unknown."""
        try:
            sink = None if issue is None else issue()
            if issue is not None and sink is None:
                return None
            row = self._unit.read(lambda tx: _retained(tx, ctx.result_id), report=sink)
        except Exception:  # noqa: BLE001 - no sink or an unreadable database reconciles nothing
            return None
        if row is None:
            return None
        if not _is_same(row, digest, (ctx.job_id, ctx.attempt_id)):
            return Collision()
        if row.id != intended.inbox_id:
            return ExactDuplicate()
        return Stored(row.id, row.received_at)


def _admit(
    tx: Transaction, raw: bytes, digest: bytes, ctx: UntrustedContext, listing_hint: UUID
) -> Stored | Abandon[IngestOutcome]:
    """The locked body. Only a new on-time row returns a bare value, which is committed."""
    job, attempt = _lock_context(tx, ctx, listing_hint)
    binding = None if attempt is None else (ctx.job_id, ctx.attempt_id)

    row = _retained(tx, ctx.result_id)
    if row is not None:
        return Abandon(_replay(row, digest, binding))
    if attempt is None:
        return Abandon(Ineligible(IneligibleReason.UNBOUND))
    if job.status != "RUNNING":
        return Abandon(Ineligible(IneligibleReason.NOT_RUNNING))

    inserted = tx.execute(
        _INSERT_SQL,
        {
            "result_id": ctx.result_id,
            "job_id": ctx.job_id,
            "attempt_id": ctx.attempt_id,
            "raw": raw,
            "sha256": digest,
        },
    ).one_or_none()
    if inserted is None:
        # Another Job's delivery of this result_id won the unique index; see what it stored.
        row = _retained(tx, ctx.result_id)
        if row is None:
            logger.error("ingress_conflict_unexplained")
            raise DependencyUnavailable()
        return Abandon(_replay(row, digest, binding))
    if is_late(inserted.received_at, attempt.hard_deadline_at):
        return Abandon(Ineligible(IneligibleReason.LATE))
    return Stored(inserted.id, inserted.received_at)


def _lock_context(tx: Transaction, ctx: UntrustedContext, listing_hint: UUID) -> tuple[Any, Any]:
    """Lock Listing then Job. The attempt is ``None`` unless every claim binds to them."""
    located = tx.execute(_LOCATE_SQL, {"job_id": ctx.job_id}).one_or_none()
    if located is None:
        return None, None
    tx.execute(_LOCK_LISTING_SQL, {"listing_id": located.listing_id}).one_or_none()
    job = tx.execute(
        _LOCK_JOB_SQL, {"job_id": ctx.job_id, "listing_id": located.listing_id}
    ).one_or_none()
    if job is None or job.listing_id != listing_hint or job.worker_id != ctx.worker_id:
        return job, None
    attempt = tx.execute(
        _ATTEMPT_SQL, {"job_id": ctx.job_id, "attempt_id": ctx.attempt_id}
    ).one_or_none()
    return job, attempt


def _retained(tx: Transaction, result_id: UUID) -> Any:
    return tx.execute(_PROBE_SQL, {"result_id": result_id}).one_or_none()


def _is_same(row: Any, digest: bytes, binding: tuple[UUID, UUID] | None) -> bool:
    return (
        binding is not None
        and bytes(row.envelope_sha256) == digest
        and (row.bound_job_id, row.bound_attempt_id) == binding
    )


def _replay(row: Any, digest: bytes, binding: tuple[UUID, UUID] | None) -> IngestOutcome:
    return ExactDuplicate() if _is_same(row, digest, binding) else Collision()
