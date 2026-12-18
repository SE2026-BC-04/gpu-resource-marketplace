"""E-INTENT persistence: the ``EscrowIntentStore`` port over ``0023_escrow_intent_schema``.

Every call is one ``READ COMMITTED`` unit of work as ``gpm_api_app``; signing happens outside it. Lock order (D-LIST,
``TV2_D_LIST_PERSISTENCE.md`` section 5, with the registry stream of B04B-P): the Worker fence (shared), the request-key
advisory lock or the intent row, the Listing row, the registry stream fence (shared, a NEW commit only), the locks a
wallet rebind takes (the Client's exclusive; for a NEW commit also the Worker account's, shared; the two in name order),
then the ``escrow_id``. A rebind takes no intent lock. The Worker hold, the clock, the bindings, the Listing and the
provider are read after the last of them.

Provider and payee (B04B-P, TV1 decision on #282, comment 7777971897): a NEW ``commit_quote`` refuses with
``PROVIDER_STALE`` unless ``provider_registrations.CURRENT_READ`` finds the Worker's registration exactly as the terms
state it. The stream fence excludes the Manager's prepare and the Indexer (projection, verification, checkpoint), and
the Worker account's wallet lock excludes a payee rebind, so the facts read cannot change before the COMMIT. The
registry pin and the freshness bound are deployment configuration; either missing refuses (``PENDING_PARAMS``).
``read_quote_preparation`` is the one owner-scoped preparation read for the quote mapper, under the same fences; it is
never issuance authority. A readback takes the same lock as the write it reads back. Admission and abort are B-ADMIT
and are not here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, TypeVar
from uuid import UUID, uuid4

from sqlalchemy import text

from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey, require
from gpu_marketplace.common.rollout_readiness import LISTING_VERSION_FINGERPRINTS
from gpu_marketplace.escrow_intents.ports import (
    CommitQuoteOutcome,
    CommittedQuote,
    CreateOutcome,
    CreateResult,
    Intent,
    IntentRecord,
    IntentStoreUnavailable,
    NewIntent,
    PublishOutcome,
    QuoteResult,
    QuoteTerms,
    SignedQuote,
    require_request_key,
    require_signature,
)
from gpu_marketplace.escrow_intents.quote_terms_policy import (
    ScopedCurrentBinding,
    TrustedListingQuoteSnapshot,
    TrustedProviderQuoteSnapshot,
    TrustedQuotePreparationSnapshot,
)
from gpu_marketplace.pricing.listing_quote_policy import ListingQuoteFacts
from gpu_marketplace.repositories.provider_registrations import CURRENT_READ
from gpu_marketplace.repositories.provider_registrations import _stream_name as _registry_stream_name
from gpu_marketplace.repositories.worker_fence import lock_worker_shared, worker_is_held
from gpu_marketplace.repositories.unit_of_work import (
    Committed,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)
from gpu_marketplace.storage.ports import AttachmentRef, IntentState

T = TypeVar("T")

_INTENT = "SELECT * FROM escrow_intents WHERE "
_TERMS = (
    "request_sha256 price_per_gpu_second_base_units price_version listing_version chain_id contract deployment_id"
    " escrow_id payer payee amount expires_at provider_ref provider_version payer_binding_id payer_binding_version"
).split()


def _lock(tx: Transaction, name: str) -> None:
    tx.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": name})


def _lock_request(tx: Transaction, client_id: UUID, request_key: str) -> None:
    _lock(tx, f"escrow_intent:{client_id}:{request_key}")


def _lock_intent(tx: Transaction, intent_id: UUID, client_id: UUID) -> Any:
    """Lock first, then read: clock comparisons must come from after the lock wait."""
    key = {"id": intent_id, "client": client_id}
    where = "intent_id = :id AND client_id = :client"
    if tx.execute(text(f"SELECT 1 FROM escrow_intents WHERE {where} FOR UPDATE"), key).first() is None:
        return None
    return tx.execute(text(_INTENT + where), key).one()


def _binding_current(tx: Transaction, client_id: UUID, terms: QuoteTerms) -> bool:
    return (
        tx.execute(
            text(
                "SELECT 1 FROM wallet_bindings WHERE id = :id AND user_id = :user AND chain_id = :chain"
                " AND address = :address AND version = :version AND state = 'ACTIVE'"
            ),
            {
                "id": terms.payer_binding_id,
                "user": client_id,
                "chain": terms.deployment.chain_id,
                "address": terms.payer,
                "version": terms.payer_binding_version,
            },
        ).first()
        is not None
    )


def _lock_shared(tx: Transaction, name: str) -> None:
    tx.execute(text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:name, 0))"), {"name": name})


def _worker_account(tx: Transaction, worker_id: UUID | None) -> UUID | None:
    if worker_id is None:
        return None
    return tx.execute(text("SELECT user_id FROM workers WHERE id = :id"), {"id": worker_id}).scalar_one_or_none()


def _lock_wallets(tx: Transaction, client_id: UUID, chain_id: int, account: UUID | None, registry_chain: int | None) -> None:
    """The Client's wallet lock (exclusive) and, for a NEW commit, the Worker account's (shared), in name order.

    ``consume_and_bind`` takes the same names exclusively, so neither binding can change before the COMMIT; the order
    keeps two commits whose Client and Worker accounts are swapped from waiting on each other.
    """
    wanted = {f"wallet:{client_id}:{chain_id}": True}
    if account is not None and registry_chain is not None:
        wanted.setdefault(f"wallet:{account}:{registry_chain}", False)
    for name in sorted(wanted):
        (_lock if wanted[name] else _lock_shared)(tx, name)


@dataclass(frozen=True)
class _Registry:
    """The registry pin and the freshness bound of the deployment. ``None`` means not configured: nothing is current."""

    stream: DeploymentKey | None
    bound: timedelta | None

    @property
    def ready(self) -> bool:
        return self.stream is not None and self.bound is not None

    def lock(self, tx: Transaction) -> None:
        if self.stream is not None:
            _lock_shared(tx, _registry_stream_name(self.stream))

    def current(self, tx: Transaction, worker_id: UUID, provider_ref: bytes, version: int, payee: bytes) -> bool:
        """``CURRENT_READ`` for the Worker, after the stream fence and the Worker account's wallet lock."""
        if self.stream is None or self.bound is None:
            return False
        stream = self.stream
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
                    "bound": self.bound.total_seconds(),
                },
            ).first()
            is not None
        )

    def refusal(self, tx: Transaction, worker_id: UUID | None, terms: QuoteTerms) -> QuoteResult | None:
        if (
            worker_id is None
            or self.stream is None
            or self.stream.chain_id != terms.deployment.chain_id
            or self.stream == terms.deployment
            or not self.current(tx, worker_id, terms.provider_ref, terms.provider_version, terms.payee)
        ):
            return QuoteResult.PROVIDER_STALE
        return None


def _escrow_lock(tx: Transaction, terms: QuoteTerms) -> None:
    deployment = terms.deployment
    _lock(tx, f"escrow_id:{deployment.chain_id}:{deployment.contract.hex()}:{terms.escrow_id.hex()}")


def _locate(tx: Transaction, intent_id: UUID, client_id: UUID) -> Any:
    """The Listing's immutable Worker, read without a lock so the Worker fence can be taken first.

    ``None`` when the client has no such intent; ``worker_id`` is ``None`` when the Listing row is missing.
    """
    return tx.execute(
        text(
            "SELECT l.worker_id FROM escrow_intents AS i LEFT JOIN gpu_listings AS l ON l.id = i.listing_id"
            " WHERE i.intent_id = :id AND i.client_id = :client"
        ),
        {"id": intent_id, "client": client_id},
    ).first()


# The version trigger of 0024 as reviewed. Stored terms match a Listing again if a broken guard let a commercial change
# through without a bump, so no quote call goes on unless the guard is intact (checked after the Listing lock).
_VERSION_GUARD = text(
    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_trigger AS t JOIN pg_catalog.pg_proc AS p ON p.oid = t.tgfoid"
    " JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace"
    " WHERE t.tgrelid = 'public.gpu_listings'::pg_catalog.regclass AND t.tgname = 'trg_gpu_listings_versions'"
    " AND NOT t.tgisinternal AND t.tgenabled IN ('O', 'A') AND t.tgtype = 23 AND t.tgqual IS NULL"
    " AND t.tgattr = ''::pg_catalog.int2vector AND n.nspname = 'public' AND p.proname = 'fn_gpu_listings_versions'"
    " AND p.pronargs = 0 AND NOT p.prosecdef AND 'search_path=pg_catalog' = ANY(p.proconfig)"
    " AND pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(p.prosrc, 'UTF8')), 'hex')"
    f" = '{LISTING_VERSION_FINGERPRINTS['fn_gpu_listings_versions']}'"
    " AND pg_catalog.current_setting('session_replication_role') = 'origin')"
)


def _lock_listing(tx: Transaction, listing_id: UUID, worker_id: UUID | None) -> Any:
    """The Listing row ``FOR UPDATE``, the mode every other Listing path uses; the Worker locator is compared again."""
    listing = tx.execute(
        text(
            "SELECT worker_id, status, total_gpu_count, price_per_gpu_second_base_units AS price, listing_version,"
            " price_version FROM gpu_listings WHERE id = :id FOR UPDATE"
        ),
        {"id": listing_id},
    ).first()
    if listing is not None and listing.worker_id != worker_id:
        raise DependencyUnavailable  # the locator is immutable; a difference is an integrity failure
    if not tx.execute(_VERSION_GUARD).scalar_one():
        raise DependencyUnavailable  # fail closed: nothing durable, no quote
    return listing


def _listing_refusal(
    tx: Transaction, row: Any, listing: Any, terms: QuoteTerms, *, commit: bool
) -> QuoteResult | None:
    """``TV2_D_LIST_PERSISTENCE.md`` 4.1 on the locked Listing, after the Worker fence and the Listing lock."""
    if listing is None or worker_is_held(tx, listing.worker_id) or listing.status != "ACTIVE" or listing.price is None:
        return QuoteResult.LISTING_UNAVAILABLE
    price = int(listing.price)
    if (listing.listing_version, listing.price_version, price) != (
        terms.listing_version,
        terms.price_version,
        terms.price_per_gpu_second_base_units,
    ):
        return QuoteResult.LISTING_CHANGED
    if commit and (
        row.requested_gpu_count > listing.total_gpu_count
        or terms.amount != price * row.requested_gpu_count * row.duration_seconds
    ):
        return QuoteResult.LISTING_CHANGED
    return None


def _refusal(
    tx: Transaction,
    row: Any,
    terms: QuoteTerms | None,
    worker_id: UUID | None,
    *,
    new_escrow_id: bool = False,
    commit: bool = False,
    provider: _Registry | None = None,
) -> QuoteResult | None:
    """The fence of a quote call, under the intent row lock. Takes every further lock before it reads the clock.

    The wallet locks are the account locks of ``consume_and_bind`` (``repositories/wallet.py``), held to the commit. The
    Listing row is locked before them (D-LIST lock order), and the registry stream fence between the two when
    ``provider`` is given (a NEW commit); the Worker fence was taken before the intent.
    """
    if row.state != IntentState.PENDING:
        return QuoteResult.NOT_PENDING
    listing = None
    if terms is not None:
        listing = _lock_listing(tx, row.listing_id, worker_id)
        account = None
        if provider is not None and provider.ready:
            provider.lock(tx)
            account = _worker_account(tx, worker_id)
        registry_chain = None if account is None or provider is None or provider.stream is None else provider.stream.chain_id
        _lock_wallets(tx, row.client_id, terms.deployment.chain_id, account, registry_chain)
        if new_escrow_id:
            _escrow_lock(tx, terms)
    if tx.execute(text("SELECT clock_timestamp() >= :deadline"), {"deadline": row.admit_by}).scalar():
        return QuoteResult.DEADLINE_PASSED
    if terms is not None and not _binding_current(tx, row.client_id, terms):
        return QuoteResult.PAYER_BINDING_STALE
    if terms is not None:
        refused = _listing_refusal(tx, row, listing, terms, commit=commit)
        if refused is not None or provider is None:
            return refused
        return provider.refusal(tx, worker_id, terms)
    return None


def _intent(row: Any) -> Intent:
    request = NewIntent(
        row.client_id,
        row.request_key,
        row.listing_id,
        row.requested_gpu_count,
        row.duration_seconds,
        row.attachment_object_id,
    )
    return Intent(
        row.intent_id,
        request,
        IntentState(row.state),
        row.created_at,
        row.admit_by,
        getattr(row, "decided_at", None),
        getattr(row, "job_id", None),
    )


def _pinned(tx: Transaction, intent_id: UUID) -> AttachmentRef | None:
    row = tx.execute(
        text(
            "SELECT object_id, content_version, sha256, size_bytes FROM storage_attachment_pins WHERE intent_id = :id"
        ),
        {"id": intent_id},
    ).first()
    return None if row is None else AttachmentRef(row.object_id, row.content_version, row.sha256, row.size_bytes)


def _terms(row: Any, pinned: AttachmentRef | None) -> QuoteTerms | None:
    if row.quote_committed_at is None:
        return None
    return QuoteTerms(
        request_sha256=bytes(row.request_sha256),
        price_per_gpu_second_base_units=int(row.price_per_gpu_second_base_units),
        price_version=row.price_version,
        listing_version=row.listing_version,
        deployment=DeploymentKey(row.chain_id, bytes(row.contract), bytes(row.deployment_id)),
        escrow_id=bytes(row.escrow_id),
        payer=bytes(row.payer),
        payee=bytes(row.payee),
        amount=int(row.amount),
        expires_at=row.expires_at,
        provider_ref=bytes(row.provider_ref),
        provider_version=row.provider_version,
        payer_binding_id=row.payer_binding_id,
        payer_binding_version=row.payer_binding_version,
        attachment=pinned,
    )


def _committed(row: Any, pinned: AttachmentRef | None) -> CommittedQuote | None:
    terms = _terms(row, pinned)
    if terms is None:
        return None
    return CommittedQuote(terms, row.quote_committed_at, row.signature is not None)


def _signed(row: Any, terms: QuoteTerms) -> SignedQuote:
    return SignedQuote(terms, bytes(row.signature), row.quote_committed_at, row.quote_published_at)


def _record(tx: Transaction, row: Any) -> IntentRecord:
    pinned = _pinned(tx, row.intent_id)
    return IntentRecord(_intent(row), pinned, _committed(row, pinned))


class PostgresEscrowIntentStore:
    def __init__(
        self,
        unit_of_work: PostgresUnitOfWork,
        *,
        admission_ttl: timedelta,
        registry: DeploymentKey | None,
        registry_freshness_bound: timedelta | None,
    ) -> None:
        """``admission_ttl``, ``registry`` (the GPURegistry stream of the validated manifest) and
        ``registry_freshness_bound`` are deployment configuration (``PENDING_PARAMS``); there is deliberately no
        default. ``None`` for either registry value is accepted and makes every NEW ``commit_quote`` refuse with
        ``PROVIDER_STALE`` and every preparation read return no provider.
        """
        require(type(admission_ttl) is timedelta and admission_ttl > timedelta(0), "admission_ttl")
        require(registry is None or isinstance(registry, DeploymentKey), "registry")
        require(
            registry_freshness_bound is None
            or (type(registry_freshness_bound) is timedelta and registry_freshness_bound > timedelta(0)),
            "registry_freshness_bound",
        )
        self._unit = unit_of_work
        self._admission_ttl = admission_ttl
        self._registry = _Registry(registry, registry_freshness_bound)

    def _write(self, body: Callable[[Transaction], T]) -> T:
        try:
            result = self._unit.write(body)
        except DependencyUnavailable:
            raise IntentStoreUnavailable from None
        if not isinstance(result, Committed):
            raise CommitOutcomeUnknown
        return result.value

    def create_intent(self, new: NewIntent) -> CreateOutcome:
        def body(tx: Transaction) -> CreateOutcome:
            _lock_request(tx, new.client_id, new.request_key)
            key = {"client": new.client_id, "key": new.request_key}
            where = "client_id = :client AND request_key = :key"
            row = tx.execute(text(_INTENT + where), key).first()
            if row is not None:
                stored = _intent(row)
                if stored.request != new:
                    return CreateOutcome(CreateResult.IDEMPOTENCY_CONFLICT, None)
                return CreateOutcome(CreateResult.REPLAYED, stored)
            found = tx.execute(text("SELECT 1 FROM gpu_listings WHERE id = :id"), {"id": new.listing_id}).first()
            if found is None:
                return CreateOutcome(CreateResult.LISTING_NOT_FOUND, None)
            row = tx.execute(
                text(
                    "INSERT INTO escrow_intents (intent_id, client_id, request_key, listing_id, requested_gpu_count,"
                    " duration_seconds, attachment_object_id, created_at, admit_by)"
                    " SELECT :id, :client, :key, :listing, :count, :duration, :attachment, t, t + :ttl"
                    " FROM (SELECT clock_timestamp() AS t) AS now"
                    " RETURNING intent_id"
                ),
                {
                    **key,
                    "id": uuid4(),
                    "listing": new.listing_id,
                    "count": new.requested_gpu_count,
                    "duration": new.duration_seconds,
                    "attachment": new.attachment_object_id,
                    "ttl": self._admission_ttl,
                },
            ).one()
            created = tx.execute(text(_INTENT + "intent_id = :id"), {"id": row.intent_id}).one()
            return CreateOutcome(CreateResult.CREATED, _intent(created))

        return self._write(body)

    def commit_quote(self, *, intent_id: UUID, client_id: UUID, terms: QuoteTerms) -> CommitQuoteOutcome:
        def body(tx: Transaction) -> CommitQuoteOutcome:
            located = _locate(tx, intent_id, client_id)
            if located is None:
                return CommitQuoteOutcome(QuoteResult.INTENT_NOT_FOUND, None)
            if located.worker_id is not None:
                lock_worker_shared(tx, located.worker_id)
            row = _lock_intent(tx, intent_id, client_id)
            if row is None:
                return CommitQuoteOutcome(QuoteResult.INTENT_NOT_FOUND, None)
            pinned = _pinned(tx, intent_id)
            stored = _terms(row, pinned)
            if stored is not None and stored != terms:
                return CommitQuoteOutcome(QuoteResult.QUOTE_CONFLICT, None)
            refused = _refusal(
                tx,
                row,
                terms,
                located.worker_id,
                new_escrow_id=stored is None,
                commit=True,
                provider=self._registry if stored is None else None,
            )
            if refused is not None:
                return CommitQuoteOutcome(refused, None)
            if stored is not None:
                return CommitQuoteOutcome(QuoteResult.ALREADY_COMMITTED, _committed(row, pinned))
            if terms.attachment != pinned or (pinned is None) != (row.attachment_object_id is None):
                return CommitQuoteOutcome(QuoteResult.PIN_MISMATCH, None)
            values: dict[str, Any] = {
                "request_sha256": terms.request_sha256,
                "price_per_gpu_second_base_units": terms.price_per_gpu_second_base_units,
                "price_version": terms.price_version,
                "listing_version": terms.listing_version,
                "chain_id": terms.deployment.chain_id,
                "contract": terms.deployment.contract,
                "deployment_id": terms.deployment.deployment_id,
                "escrow_id": terms.escrow_id,
                "payer": terms.payer,
                "payee": terms.payee,
                "amount": terms.amount,
                "expires_at": terms.expires_at,
                "provider_ref": terms.provider_ref,
                "provider_version": terms.provider_version,
                "payer_binding_id": terms.payer_binding_id,
                "payer_binding_version": terms.payer_binding_version,
            }
            taken = tx.execute(
                text(
                    "SELECT 1 FROM escrow_intents WHERE quote_committed_at IS NOT NULL AND chain_id = :chain_id"
                    " AND contract = :contract AND deployment_id = :deployment_id AND escrow_id = :escrow_id"
                ),
                {name: values[name] for name in ("chain_id", "contract", "deployment_id", "escrow_id")},
            ).first()
            if taken is not None:
                return CommitQuoteOutcome(QuoteResult.QUOTE_CONFLICT, None)
            assignments = ", ".join(f"{name} = :{name}" for name in _TERMS)
            tx.execute(
                text(
                    f"UPDATE escrow_intents SET quote_committed_at = clock_timestamp(), {assignments}"
                    " WHERE intent_id = :id"
                ),
                {**values, "id": intent_id},
            )
            written = tx.execute(text(_INTENT + "intent_id = :id"), {"id": intent_id}).one()
            return CommitQuoteOutcome(QuoteResult.COMMITTED, _committed(written, pinned))

        return self._write(body)

    def publish_quote(self, *, intent_id: UUID, client_id: UUID, signature: bytes) -> PublishOutcome:
        require_signature(signature)
        return self._release(intent_id, client_id, signature)

    def release_quote(self, *, intent_id: UUID, client_id: UUID) -> PublishOutcome:
        return self._release(intent_id, client_id, None)

    def _release(self, intent_id: UUID, client_id: UUID, signature: bytes | None) -> PublishOutcome:
        def body(tx: Transaction) -> PublishOutcome:
            located = _locate(tx, intent_id, client_id)
            if located is None:
                return PublishOutcome(QuoteResult.INTENT_NOT_FOUND, None)
            if located.worker_id is not None:
                lock_worker_shared(tx, located.worker_id)
            row = _lock_intent(tx, intent_id, client_id)
            if row is None:
                return PublishOutcome(QuoteResult.INTENT_NOT_FOUND, None)
            terms = _terms(row, _pinned(tx, intent_id))
            refused = _refusal(tx, row, terms, located.worker_id)
            if refused is not None:
                return PublishOutcome(refused, None)
            if terms is None:
                return PublishOutcome(QuoteResult.NOT_COMMITTED, None)
            if row.signature is not None:
                return PublishOutcome(QuoteResult.ALREADY_PUBLISHED, _signed(row, terms))
            if signature is None:
                return PublishOutcome(QuoteResult.NOT_PUBLISHED, None)
            tx.execute(
                text(
                    "UPDATE escrow_intents SET signature = :signature, quote_published_at = clock_timestamp()"
                    " WHERE intent_id = :id"
                ),
                {"signature": signature, "id": intent_id},
            )
            written = tx.execute(text(_INTENT + "intent_id = :id"), {"id": intent_id}).one()
            return PublishOutcome(QuoteResult.PUBLISHED, _signed(written, terms))

        return self._write(body)

    def read_quote_preparation(self, *, intent_id: UUID, client_id: UUID) -> TrustedQuotePreparationSnapshot | None:
        """The one owner-scoped preparation read for ``prepare_quote_terms`` (TV2, TV1 decision on #282).

        ``None`` when the Client has no such intent. One read-only unit of work: the Listing's Worker is located without a
        lock, then the Worker fence (shared), the registry stream fence (shared) and the Worker account's wallet lock
        (shared) exclude every writer of the Worker's hold and key, of its provider row and evidence, and of its binding.
        The Listing, the Worker account and the Worker's single registration are read in one statement; the provider is
        returned only when ``CURRENT_READ`` confirms it, otherwise it is ``None`` (the mapper refuses ``PROVIDER_STALE``).
        A held Worker reads as a paused Listing, as in the quote calls. Candidate input only: ``commit_quote`` rechecks
        every fact under its own locks.
        """
        registry = self._registry

        def body(tx: Transaction) -> TrustedQuotePreparationSnapshot | None:
            located = _locate(tx, intent_id, client_id)
            if located is None:
                return None
            if located.worker_id is None:
                raise DependencyUnavailable  # an intent always names a Listing; a missing row is an integrity failure
            lock_worker_shared(tx, located.worker_id)
            if registry.ready:
                registry.lock(tx)
                account = _worker_account(tx, located.worker_id)
                if account is None:
                    raise DependencyUnavailable
                _lock_shared(tx, f"wallet:{account}:{registry.stream.chain_id}")  # type: ignore[union-attr]  # ready: pinned
            stream = registry.stream
            pin = {"chain": None, "contract": None, "deployment": None} if stream is None else {
                "chain": stream.chain_id,
                "contract": stream.contract,
                "deployment": stream.deployment_id,
            }  # NULL keys join no provider row and no binding when nothing is pinned
            row = tx.execute(
                text(
                    "SELECT l.id AS listing_id, l.worker_id, w.user_id AS account_id, w.security_hold, l.gpu_model,"
                    " l.vram_gb, l.total_gpu_count, l.status, l.price_per_gpu_second_base_units AS price,"
                    " l.listing_version, l.price_version, p.provider_ref, p.chain_version, p.chain_active, p.wallet,"
                    " p.wallet_binding_id, p.wallet_binding_version, b.id AS binding_id, b.address AS binding_address,"
                    " b.version AS binding_version"
                    " FROM escrow_intents AS i JOIN gpu_listings AS l ON l.id = i.listing_id"
                    " JOIN workers AS w ON w.id = l.worker_id"
                    " LEFT JOIN provider_registrations AS p ON p.worker_id = l.worker_id"
                    " AND p.chain_id = CAST(:chain AS bigint) AND p.contract = CAST(:contract AS bytea)"
                    " AND p.deployment_id = CAST(:deployment AS bytea)"
                    " LEFT JOIN wallet_bindings AS b ON b.user_id = w.user_id AND b.chain_id = CAST(:chain AS bigint)"
                    " AND b.state = 'ACTIVE'"
                    " WHERE i.intent_id = :id AND i.client_id = :client"
                ),
                {"id": intent_id, "client": client_id, **pin},
            ).one_or_none()
            if row is None or row.worker_id != located.worker_id:
                raise DependencyUnavailable  # the locator is immutable; a difference is an integrity failure
            if row.security_hold is not True and row.security_hold is not False:
                raise DependencyUnavailable
            status = "PAUSED" if row.security_hold else row.status
            listing = TrustedListingQuoteSnapshot(
                listing_id=row.listing_id,
                worker_id=row.worker_id,
                worker_account_id=row.account_id,
                facts=ListingQuoteFacts(
                    gpu_model=row.gpu_model,
                    vram_gb=row.vram_gb,
                    total_gpu_count=row.total_gpu_count,
                    status=status,
                    price_per_gpu_second_base_units=None if row.price is None else str(int(row.price)),
                    listing_version=row.listing_version,
                    price_version=row.price_version,
                ),
            )
            provider = None
            if (
                stream is not None
                and registry.ready
                and row.provider_ref is not None
                and row.wallet is not None
                and row.binding_id is not None
                and registry.current(tx, row.worker_id, bytes(row.provider_ref), row.chain_version, bytes(row.wallet))
            ):
                provider = TrustedProviderQuoteSnapshot(
                    worker_id=row.worker_id,
                    registry_deployment=stream,
                    provider_ref=bytes(row.provider_ref),
                    provider_version=row.chain_version,
                    payee=bytes(row.wallet),
                    chain_active=row.chain_active,
                    registration_binding_id=row.wallet_binding_id,
                    registration_binding_version=row.wallet_binding_version,
                    current_binding=ScopedCurrentBinding(
                        account_id=row.account_id,
                        chain_id=stream.chain_id,
                        binding=CurrentBinding(row.binding_id, bytes(row.binding_address), row.binding_version),
                    ),
                )
            return TrustedQuotePreparationSnapshot(listing=listing, provider=provider)

        try:
            return self._unit.read(body)
        except DependencyUnavailable:
            raise IntentStoreUnavailable from None

    def read_intent(self, *, intent_id: UUID, client_id: UUID) -> IntentRecord | None:
        def body(tx: Transaction) -> IntentRecord | None:
            row = _lock_intent(tx, intent_id, client_id)
            return None if row is None else _record(tx, row)

        return self._write(body)

    def read_intent_by_key(self, *, client_id: UUID, request_key: str) -> IntentRecord | None:
        require_request_key(request_key)

        def body(tx: Transaction) -> IntentRecord | None:
            _lock_request(tx, client_id, request_key)
            found = tx.execute(
                text("SELECT intent_id FROM escrow_intents WHERE client_id = :client AND request_key = :key"),
                {"client": client_id, "key": request_key},
            ).scalar()
            if found is None:
                return None
            return _record(tx, _lock_intent(tx, found, client_id))

        return self._write(body)
