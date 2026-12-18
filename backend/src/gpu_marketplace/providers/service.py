"""Register, update, deactivate and reactivate a Worker's own provider record.

The service decides whether a request may become an intent. It stores nothing, projects nothing and sends nothing: the
authority records the intent with its relay action in one transaction, and only a finalized event changes the record.

* The account is the authenticated principal, the Worker is that account's, the registry is the manifest-pinned one and
  the wallet is the account's ``ACTIVE`` binding on that chain. A caller supplies only ``expected_version``, compared
  with the finalized version and never trusted as a source.
* One open action per record: while it is open every further request is refused.
* Deactivation needs no wallet and is not stopped by a security hold; the other three are.
* An unknown COMMIT is read back: the same row and the whole intent, or the outcome stays unknown. No second action.

The codes of :class:`ProviderServiceError` are internal: no HTTP route or public DTO exists for this service.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID, uuid4

from gpu_marketplace.chain_relay.ports import EnqueueResult, NewAction
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.providers.action import ProviderActionBuilder
from gpu_marketplace.providers.ports import (
    BindingReader,
    PendingIntent,
    ProviderAuthority,
    ProviderKind,
    ProviderRecord,
    WorkerDirectory,
)
from gpu_marketplace.repositories.provider_registrations import ClosedNoEventEvidence
from gpu_marketplace.repositories.unit_of_work import Transaction


class ProviderServiceError(Exception):
    """A refusal or an unknown outcome. It carries a code only."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class AcceptedAction:
    """The intent is durable. It is not on chain until a finalized event says so."""

    kind: ProviderKind
    row_id: UUID
    provider_ref: bytes
    action_id: bytes


def lawful_no_event_close(
    registry: DeploymentKey,
    row_id: UUID,
    pending: PendingIntent,
    evidence: ClosedNoEventEvidence | None,
    *,
    worker_id: UUID,
) -> bool:
    """Whether the evidence would allow ``pending`` to end without its event (``CONTRACTS.md`` section 10.3).

    The evidence is what ``read_no_event_close`` of the provider store read: A-RELAY's ``NOT_APPLICABLE`` /
    ``PROVIDER_VERSION_PASSED`` close of the action this row is pending on. Here it must be for exactly this registry,
    Worker, row and intent: ``worker_id`` is the Worker of the action's record, and evidence of any other Worker, or a
    ``worker_id`` that is not a ``UUID``, is False. No evidence, or anything that is not the store's
    ``ClosedNoEventEvidence``, is False: a timeout, an absent row, an open attempt or ``CONFLICT`` gives none. A
    registration is never closed this way.

    Quarantine is not judged here. ``DEC-P3-B04BP-QUARANTINE-06`` puts ``quarantine_reason IS NULL`` in that read and in
    the store's clear guard (``0029``): a quarantined action gives no evidence, and a role that cannot read the column
    gets ``ProviderStoreUnavailable`` from the read, never evidence.

    Nothing calls this to release a record. The clear is the guarded UPDATE on the Manager path, which no adapter method
    performs, so a pending action stays pending.
    """
    if not isinstance(evidence, ClosedNoEventEvidence) or pending.kind is ProviderKind.REGISTER:
        return False
    if not isinstance(worker_id, UUID):
        return False
    return (
        evidence.stream == registry
        and evidence.worker_id == worker_id
        and evidence.row_id == row_id
        and evidence.kind is pending.kind
        and evidence.action_id == pending.action_id
        and evidence.action_digest == pending.action_digest
        and evidence.expected_version == pending.expected_version
    )


class ProviderRegistrationService:
    def __init__(
        self,
        registry: DeploymentKey,
        *,
        workers: WorkerDirectory,
        bindings: BindingReader,
        authority: ProviderAuthority,
        worker_is_held: Callable[[Transaction, UUID], bool],
        enqueue_action: Callable[[Transaction, NewAction], EnqueueResult],
    ) -> None:
        """``worker_is_held`` and ``enqueue_action`` are the canonical ones of ``repositories``."""
        self._registry = registry
        self._workers = workers
        self._bindings = bindings
        self._authority = authority
        self._worker_is_held = worker_is_held
        self._enqueue_action = enqueue_action
        self._actions = ProviderActionBuilder(registry)

    def register(self, principal: AuthenticatedPrincipal) -> AcceptedAction:
        worker_id = self._own_worker(principal)
        if self._authority.read_for_worker(self._registry, worker_id) is not None:
            raise ProviderServiceError("ALREADY_REGISTERED")
        # A random reference, independent of the internal Worker id (CONTRACTS.md section 4).
        return self._prepare(principal, ProviderKind.REGISTER, worker_id, uuid4(), secrets.token_bytes(32), 0)

    def update(self, principal: AuthenticatedPrincipal, *, expected_version: int) -> AcceptedAction:
        return self._change(principal, ProviderKind.UPDATE, expected_version)

    def deactivate(self, principal: AuthenticatedPrincipal, *, expected_version: int) -> AcceptedAction:
        return self._change(principal, ProviderKind.DEACTIVATE, expected_version)

    def reactivate(self, principal: AuthenticatedPrincipal, *, expected_version: int) -> AcceptedAction:
        return self._change(principal, ProviderKind.REACTIVATE, expected_version)

    def _own_worker(self, principal: AuthenticatedPrincipal) -> UUID:
        if not isinstance(getattr(principal, "user_id", None), UUID) or getattr(principal, "status", None) != "ACTIVE":
            raise ProviderServiceError("UNAUTHORIZED")
        if principal.role != "WORKER":
            raise ProviderServiceError("FORBIDDEN")
        worker_id = self._workers.find_worker_id(principal.user_id)
        if worker_id is None:
            raise ProviderServiceError("WORKER_PROFILE_REQUIRED")
        return worker_id

    def _change(self, principal: AuthenticatedPrincipal, kind: ProviderKind, expected_version: int) -> AcceptedAction:
        worker_id = self._own_worker(principal)
        record: ProviderRecord | None = self._authority.read_for_worker(self._registry, worker_id)
        if record is None:
            raise ProviderServiceError("NOT_REGISTERED")
        state = record.state
        if state.pending is not None:
            raise ProviderServiceError("PENDING_ACTION")
        if type(expected_version) is not int or expected_version < 1 or expected_version != state.chain_version:
            raise ProviderServiceError("STALE_VERSION")
        if state.chain_active is (kind is ProviderKind.REACTIVATE):
            raise ProviderServiceError("INVALID_TRANSITION")
        return self._prepare(principal, kind, worker_id, state.row_id, record.provider_ref, expected_version)

    def _prepare(
        self,
        principal: AuthenticatedPrincipal,
        kind: ProviderKind,
        worker_id: UUID,
        row_id: UUID,
        provider_ref: bytes,
        expected_version: int,
    ) -> AcceptedAction:
        binding = None
        if kind is not ProviderKind.DEACTIVATE:
            # Read outside the preparing transaction; the store's guard re-checks this exact binding under its locks.
            binding = self._bindings.read_binding(principal.user_id, self._registry.chain_id)
            if binding is None:
                raise ProviderServiceError("NO_ACTIVE_BINDING")
        action = self._actions.build(
            kind,
            provider_ref=provider_ref,
            wallet=None if binding is None else binding.address,
            expected_version=expected_version,
            action_id=secrets.token_bytes(32),
            obligation_id=row_id,
        )
        intent = PendingIntent(
            kind,
            action.action_id,
            action.expected_digest,
            expected_version,
            None if binding is None else binding.binding_id,
            None if binding is None else binding.version,
            None if binding is None else binding.address,
        )

        def enqueue(transaction: Transaction) -> None:
            # A later statement than the Worker fence the authority holds, so the hold setter cannot interleave.
            if kind is not ProviderKind.DEACTIVATE and self._worker_is_held(transaction, worker_id):
                raise ProviderServiceError("WORKER_HELD")
            if self._enqueue_action(transaction, action) is not EnqueueResult.CREATED:
                raise ProviderServiceError("ACTION_CONFLICT")

        accepted = AcceptedAction(kind, row_id, provider_ref, action.action_id)
        try:
            self._authority.prepare(
                self._registry,
                row_id=row_id,
                worker_id=worker_id,
                provider_ref=provider_ref,
                intent=intent,
                enqueue=enqueue,
            )
        except CommitOutcomeUnknown:
            self._read_back(provider_ref, row_id, intent)
        return accepted

    def _read_back(self, provider_ref: bytes, row_id: UUID, intent: PendingIntent) -> None:
        """Accepted only when our row holds exactly our open intent. Anything else stays unknown: no retry."""
        try:
            state = self._authority.read(self._registry, provider_ref)
        except Exception:  # noqa: BLE001 - no read, so no claim about the outcome
            raise ProviderServiceError("OUTCOME_UNKNOWN") from None
        if state is None or state.row_id != row_id or state.pending != intent:
            raise ProviderServiceError("OUTCOME_UNKNOWN")
