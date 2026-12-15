"""B-ADMIT persistence: ``IntentAdmission`` over ``0023_escrow_intent_schema`` (PROPOSED, inert, not wired).

``DEC-P3-BADMIT-PREPARATION-01`` and ``docs/development/handoffs/phase3/TV2_B_ADMIT_PREPARATION.md`` are the contract.
Nothing here is enabled by a migration: the decision-column ``UPDATE`` it needs is the G3 candidate G-1 of
``TV2_B_ADMIT_G3_CANDIDATE.md``, so against a database without that grant ``admit`` and ``abort`` fail with
``IntentStoreUnavailable`` and write nothing.

Lock order of ``admit`` (``READ COMMITTED``, every fact re-read after the last wait, no RPC, signing or object I/O):

1. the shared Worker fence (``lock_worker_shared``) from an unlocked locator read;
2. the intent row ``FOR UPDATE``;
3. the Listing row ``FOR UPDATE`` (locator rechecked);
4. the shared stream fences of the Registry and JobEscrow streams, in ascending key order, deduplicated;
5. the wallet advisory locks of the payer and of the extra keys the provider fence names, ascending, deduplicated;
6. the ``escrow_id`` lock;
7. the new Job row (an insert, no existing Job is locked).

``PostgresIntentAbort`` is a separate capability for the Manager/Maintenance login. It takes the intent row and nothing
else, so a Worker hold never blocks a safe exit, and it rechecks the caller's eligibility predicate inside the
decision transaction. The database, not this module, refuses ``ABORTED_NO_JOB`` from the API login and ``ADMITTED`` from
the Manager login (the role-aware guard, C-1 of the G3 candidate).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol, TypeVar, cast
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey, require
from gpu_marketplace.escrow_intents.admission import (
    AbortOutcome,
    AbortResult,
    AdmitOutcome,
    AdmitResult,
    TrustedStateFailure,
)
from gpu_marketplace.escrow_intents.ports import IntentStoreUnavailable, QuoteTerms
from gpu_marketplace.jobs.reference import create_simulation_reference
from gpu_marketplace.repositories.audit import append_audit_event
from gpu_marketplace.repositories.escrow_intents import (
    _binding_current,
    _escrow_lock,
    _lock,
    _lock_intent,
    _pinned,
    _terms,
)
from gpu_marketplace.repositories.job_submit import _INSERT_REFERENCE_SQL
from gpu_marketplace.repositories.unit_of_work import (
    Abandoned,
    CommitRolledBack,
    Committed,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)
from gpu_marketplace.repositories.worker_fence import lock_worker_shared, worker_is_held

T = TypeVar("T")

_ESCROW_BOUND = 2  # chain_escrows.state: FUNDED 1, BOUND 2, PAID 3, REFUNDED 4
_ESCROW = (
    "SELECT state, payer, payee, amount, expires_at, binding_tx_hash, binding_log_index FROM chain_escrows"
    " WHERE chain_id = :chain AND contract = :contract AND deployment_id = :deployment AND escrow_id = :escrow"
)
_CHECKPOINT = (
    "SELECT quarantine_reason, block_number, generation FROM indexer_checkpoints"
    " WHERE chain_id = :chain AND contract = :contract AND deployment_id = :deployment"
)
_INSERT_JOB = text(
    "INSERT INTO jobs (client_id, listing_id, worker_id, requested_gpu_count, duration_seconds, submitted_at,"
    " correlation_id) VALUES (:client, :listing, :worker, :count, :duration, clock_timestamp(), :correlation)"
    " RETURNING id"
)


class ProviderFence(Protocol):
    """What B04B-P and D-LIST own: the registry stream, the provider's wallet lock and the commercial checks.

    No default exists: ``PostgresIntentAdmission`` cannot be built until a real fence does. The fence reads only; it
    takes no lock of its own, so the lock order above is the adapter's alone.
    """

    def registry_stream(self) -> DeploymentKey:
        """The manifest-pinned Registry deployment. Never compared with the JobEscrow deployment."""
        ...

    def extra_wallet_lock_keys(self, tx: Transaction, *, intent: Any, terms: QuoteTerms) -> tuple[str, ...]:
        """Keys such as the provider account's ``wallet:{user}:{chain}``. Read unlocked, rechecked by ``check``."""
        ...

    def check(self, tx: Transaction, *, intent: Any, listing: Any, terms: QuoteTerms) -> AdmitResult | None:
        """After every lock: ``LISTING_CHANGED`` for a changed ``listing_version``, ``price_version`` or price,
        ``PROVIDER_STALE`` for the provider and payee fence. ``None`` admits. Quarantined, missing or unverifiable
        evidence raises ``TrustedStateFailure``."""
        ...


class AbortEligibility(Protocol):
    """The maintenance predicate that makes an abort legal now, read inside the decision transaction.

    ``admit_by`` passed is a candidate only. The owner of the predicate (Manager/Maintenance, TV1 Q20) decides what else
    counts, for example that no first BIND attempt is in flight. No default exists.
    """

    def eligible(self, tx: Transaction, *, intent: Any) -> bool: ...


class EscrowEventAuthority(Protocol):
    """The narrow verification of the finalized BIND event, instead of a ``chain_events`` grant.

    The production implementation is a G3 candidate (a minimal read of exactly one event of the pinned stream).
    The expected identities arrive with the call: the intent (the obligation of the ``BIND`` action), ``terms`` (the
    deployment and the escrow id), the event key the ``BOUND`` row names, and the checkpoint block and generation read
    under the same fence. ``None`` accepts the event as **the** BIND of **this** escrow and obligation: right stream,
    right event kind, this escrow id, the canonical action id and digest of this intent's ``BIND``, on the
    checkpoint's canonical chain. A valid BIND of another escrow in the same stream must not satisfy it.
    ``ESCROW_NOT_FINALIZED`` is a retryable absence. A wrong event, kind, escrow, action, deployment or block raises
    ``TrustedStateFailure``. It reads only, takes no lock and makes no RPC or nested unit of work.
    """

    def verify_bind(
        self,
        tx: Transaction,
        *,
        intent_id: UUID,
        terms: QuoteTerms,
        tx_hash: bytes,
        log_index: int,
        checkpoint_block: int,
        checkpoint_generation: int,
    ) -> AdmitResult | None: ...


def _stream_name(stream: DeploymentKey) -> str:
    return f"chain_index:{stream.chain_id}:{stream.contract.hex()}:{stream.deployment_id.hex()}"


def _lock_shared(tx: Transaction, name: str) -> None:
    tx.execute(text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:name, 0))"), {"name": name})


def _write(unit: PostgresUnitOfWork, body: Callable[[Transaction], T]) -> T:
    try:
        result = unit.write(body)
    except DependencyUnavailable:
        raise IntentStoreUnavailable from None
    if isinstance(result, Committed):
        return result.value
    if isinstance(result, (CommitRolledBack, Abandoned)):
        raise IntentStoreUnavailable  # proven rolled back: nothing durable, the decision is still open
    raise CommitOutcomeUnknown  # read the decision back with ``read_intent``; never resend blindly


class PostgresIntentAdmission:
    """ADMIT only. Build it on the API unit of work; the Manager login cannot write ``ADMITTED`` (database guard)."""

    def __init__(
        self,
        unit_of_work: PostgresUnitOfWork,
        *,
        fence: ProviderFence,
        escrow_stream: DeploymentKey,
        events: EscrowEventAuthority,
    ) -> None:
        """``escrow_stream`` is the manifest-pinned JobEscrow deployment, never read from the quote."""
        require(fence is not None and events is not None, "fence")
        require(isinstance(escrow_stream, DeploymentKey), "escrow_stream")
        self._unit = unit_of_work
        self._fence = fence
        self._escrow_stream = escrow_stream
        self._events = events

    def _write(self, body: Callable[[Transaction], T]) -> T:
        return _write(self._unit, body)

    def admit(self, *, intent_id: UUID, client_id: UUID, correlation_id: UUID) -> AdmitOutcome:
        require(isinstance(intent_id, UUID) and isinstance(client_id, UUID), "ids")
        require(isinstance(correlation_id, UUID), "correlation_id")

        def body(tx: Transaction) -> AdmitOutcome:
            key = {"id": intent_id, "client": client_id}
            located = tx.execute(
                text(
                    "SELECT l.id AS listing_id, l.worker_id FROM escrow_intents i"
                    " JOIN gpu_listings l ON l.id = i.listing_id WHERE i.intent_id = :id AND i.client_id = :client"
                ),
                key,
            ).first()
            if located is None:
                return AdmitOutcome(AdmitResult.INTENT_NOT_FOUND, None)
            lock_worker_shared(tx, located.worker_id)
            row = _lock_intent(tx, intent_id, client_id)
            if row is None:
                return AdmitOutcome(AdmitResult.INTENT_NOT_FOUND, None)
            if row.state == "ADMITTED":
                return AdmitOutcome(AdmitResult.ALREADY_ADMITTED, row.job_id)
            if row.state == "ABORTED_NO_JOB":
                return AdmitOutcome(AdmitResult.ALREADY_ABORTED, None)
            listing = tx.execute(
                text(
                    "SELECT id, worker_id, status, total_gpu_count, listing_version, price_version,"
                    " price_per_gpu_second_base_units FROM gpu_listings WHERE id = :id"
                    " FOR UPDATE OF gpu_listings"
                ),
                {"id": row.listing_id},
            ).first()
            if listing is None or listing.worker_id != located.worker_id:
                raise TrustedStateFailure  # the locator columns are immutable: a change is a contradiction
            pinned = _pinned(tx, intent_id)
            terms = _terms(row, pinned)
            if terms is not None and terms.deployment != self._escrow_stream:
                raise TrustedStateFailure  # the quote names a stream the manifest does not pin
            if terms is not None:
                streams = sorted({_stream_name(self._fence.registry_stream()), _stream_name(terms.deployment)})
                for name in streams:
                    _lock_shared(tx, name)
                wallets = {f"wallet:{client_id}:{terms.deployment.chain_id}"}
                wallets.update(self._fence.extra_wallet_lock_keys(tx, intent=row, terms=terms))
                for name in sorted(wallets):
                    _lock(tx, name)
                _escrow_lock(tx, terms)
            if tx.execute(text("SELECT clock_timestamp() >= :deadline"), {"deadline": row.admit_by}).scalar():
                return AdmitOutcome(AdmitResult.DEADLINE_PASSED, None)
            if terms is None:
                return AdmitOutcome(AdmitResult.NOT_COMMITTED, None)
            if not _binding_current(tx, client_id, terms):
                return AdmitOutcome(AdmitResult.PAYER_BINDING_STALE, None)
            if row.signature is None:
                return AdmitOutcome(AdmitResult.NOT_PUBLISHED, None)
            if worker_is_held(tx, located.worker_id):
                return AdmitOutcome(AdmitResult.LISTING_UNAVAILABLE, None)
            if listing.status != "ACTIVE":
                return AdmitOutcome(AdmitResult.LISTING_UNAVAILABLE, None)
            if row.requested_gpu_count > listing.total_gpu_count:
                return AdmitOutcome(AdmitResult.LISTING_CHANGED, None)
            if (
                listing.listing_version != terms.listing_version
                or listing.price_version != terms.price_version
                or listing.price_per_gpu_second_base_units is None
                or int(listing.price_per_gpu_second_base_units) != terms.price_per_gpu_second_base_units
            ):
                return AdmitOutcome(AdmitResult.LISTING_CHANGED, None)  # D-LIST: the quote is not the current offer
            refused = self._fence.check(tx, intent=row, listing=listing, terms=terms)
            if refused is not None:
                return AdmitOutcome(refused, None)
            evidence = _escrow_evidence(tx, intent_id, terms, self._events)
            if evidence is not None:
                return AdmitOutcome(evidence, None)
            if not _attachment_authority(tx, row, pinned, terms):
                return AdmitOutcome(AdmitResult.PIN_MISMATCH, None)
            job_id = tx.execute(
                _INSERT_JOB,
                {
                    "client": client_id,
                    "listing": row.listing_id,
                    "worker": listing.worker_id,
                    "count": row.requested_gpu_count,
                    "duration": row.duration_seconds,
                    "correlation": correlation_id,
                },
            ).scalar_one()
            reference = create_simulation_reference(
                job_id=job_id,
                listing_id=row.listing_id,
                worker_id=listing.worker_id,
                requested_gpu_count=row.requested_gpu_count,
                duration_seconds=row.duration_seconds,
            )
            tx.execute(
                _INSERT_REFERENCE_SQL,
                {
                    "job_id": job_id,
                    "seed_value": reference.seed_value,
                    "algorithm_version": reference.algorithm_version,
                    "expected_outcome": reference.expected_outcome,
                    "expected_failure_reason": reference.expected_failure_reason,
                    "expected_digest": reference.expected_digest,
                },
            )
            # ``Transaction`` has the one method the audit writer uses; the writer's allowlist stays the only gate.
            append_audit_event(
                cast(Session, tx),
                actor_ref=str(client_id),
                correlation_id=correlation_id,
                subject_type="JOB",
                subject_id=job_id,
                event_type="JOB_SUBMIT",
                outcome="SUCCESS",
                metadata_redacted={
                    "requested_gpu_count": row.requested_gpu_count,
                    "duration_seconds": row.duration_seconds,
                },
            )
            decided = tx.execute(
                text(
                    "UPDATE escrow_intents SET state = 'ADMITTED', decided_at = clock_timestamp(), job_id = :job"
                    " WHERE intent_id = :id AND state = 'PENDING'"
                ),
                {"job": job_id, "id": intent_id},
            )
            if decided.rowcount != 1:
                raise TrustedStateFailure
            return AdmitOutcome(AdmitResult.ADMITTED, job_id)

        return self._write(body)


class PostgresIntentAbort:
    """ABORT only. Build it on the Manager unit of work; the API login cannot write ``ABORTED_NO_JOB`` (database guard)."""

    def __init__(self, unit_of_work: PostgresUnitOfWork, *, eligibility: AbortEligibility) -> None:
        require(eligibility is not None, "eligibility")
        self._unit = unit_of_work
        self._eligibility = eligibility

    def abort(self, *, intent_id: UUID) -> AbortOutcome:
        require(isinstance(intent_id, UUID), "intent_id")

        def body(tx: Transaction) -> AbortOutcome:
            # The intent row and nothing else: no Worker fence, Listing, stream, wallet or Job lock.
            row = tx.execute(
                text(
                    "SELECT intent_id, client_id, listing_id, state, job_id, created_at, admit_by, quote_committed_at"
                    " FROM escrow_intents WHERE intent_id = :id FOR UPDATE"
                ),
                {"id": intent_id},
            ).first()
            if row is None:
                return AbortOutcome(AbortResult.INTENT_NOT_FOUND, None)
            if row.state == "ADMITTED":
                return AbortOutcome(AbortResult.ALREADY_ADMITTED, row.job_id)
            if row.state == "ABORTED_NO_JOB":
                return AbortOutcome(AbortResult.ALREADY_ABORTED, None)
            if not self._eligibility.eligible(tx, intent=row):
                return AbortOutcome(AbortResult.NOT_ELIGIBLE, None)
            decided = tx.execute(
                text(
                    "UPDATE escrow_intents SET state = 'ABORTED_NO_JOB', decided_at = clock_timestamp()"
                    " WHERE intent_id = :id AND state = 'PENDING'"
                ),
                {"id": intent_id},
            )
            if decided.rowcount != 1:
                raise TrustedStateFailure
            return AbortOutcome(AbortResult.ABORTED, None)

        return _write(self._unit, body)


def _escrow_evidence(
    tx: Transaction, intent_id: UUID, terms: QuoteTerms, events: EscrowEventAuthority
) -> AdmitResult | None:
    """The finalized ``BOUND`` row, its BIND event and an unquarantined checkpoint, read under the stream fences.

    ``None`` admits. A retryable absence is a result; a contradiction or an unverifiable stream raises. The deployment
    was already compared with the manifest pin. The checkpoint's ``generation`` cannot change while the shared fence is
    held, so one read of it covers the event check; a ``chain_escrows`` row carries no generation of its own.
    """
    stream = {
        "chain": terms.deployment.chain_id,
        "contract": terms.deployment.contract,
        "deployment": terms.deployment.deployment_id,
    }
    checkpoint = tx.execute(text(_CHECKPOINT), stream).first()
    if checkpoint is None or checkpoint.quarantine_reason is not None:
        raise TrustedStateFailure
    escrow = tx.execute(text(_ESCROW), {**stream, "escrow": terms.escrow_id}).first()
    if escrow is None or escrow.state < _ESCROW_BOUND:
        return AdmitResult.ESCROW_NOT_FINALIZED
    if escrow.state != _ESCROW_BOUND or escrow.binding_tx_hash is None or escrow.binding_log_index is None:
        raise TrustedStateFailure  # already paid or refunded, or a BOUND row with no event: a contradiction
    if (
        bytes(escrow.payer) != terms.payer
        or bytes(escrow.payee) != terms.payee
        or int(escrow.amount) != terms.amount
        or escrow.expires_at != terms.expires_at
    ):
        raise TrustedStateFailure
    return events.verify_bind(
        tx,
        intent_id=intent_id,
        terms=terms,
        tx_hash=bytes(escrow.binding_tx_hash),
        log_index=escrow.binding_log_index,
        checkpoint_block=checkpoint.block_number,
        checkpoint_generation=checkpoint.generation,
    )


def _attachment_authority(tx: Transaction, row: Any, pinned: Any, terms: QuoteTerms) -> bool:
    """The pin and the object it names, read independently of the quote: owner, immutable reference, size, hash and
    lineage. Comparing the quote with the pin it was rebuilt from would prove nothing, so the object row is read."""
    if terms.attachment != pinned or (pinned is None) != (row.attachment_object_id is None):
        return False
    if pinned is None:
        return True
    obj = tx.execute(
        text(
            "SELECT owner_id, purpose, state, origin, content_version, sha256, size_bytes, source_object_id,"
            " source_content_version FROM storage_objects WHERE id = :id"
        ),
        {"id": pinned.object_id},
    ).first()
    if obj is None or obj.owner_id != row.client_id or obj.state != "AVAILABLE" or obj.purpose != "TEMP_JOB":
        return False
    stored = (obj.content_version, obj.sha256.strip(), obj.size_bytes)
    if stored != (pinned.content_version, pinned.sha256, pinned.size_bytes):
        return False
    if obj.origin == "SNAPSHOT":
        # A DURABLE_USER snapshot: the chosen object is the source, which the same owner must have owned. The source
        # may lawfully be deleted already (the copy is the attachment; the FK keeps its row), so its state is not read.
        if obj.source_object_id != row.attachment_object_id or not obj.source_content_version:
            return False
        source = tx.execute(
            text("SELECT owner_id, purpose, content_version, sha256, size_bytes FROM storage_objects WHERE id = :id"),
            {"id": obj.source_object_id},
        ).first()
        if source is None or source.owner_id != row.client_id or source.purpose != "DURABLE_USER":
            return False
        # The recorded source version must be the source's exact version and the copy must be that content, by hash
        # and size. A source that moved on is not a proven lineage: no approved immutable historical proof exists.
        return source.content_version == obj.source_content_version and (
            source.sha256.strip(),
            source.size_bytes,
        ) == (obj.sha256.strip(), obj.size_bytes)
    return obj.origin == "UPLOAD" and pinned.object_id == row.attachment_object_id
