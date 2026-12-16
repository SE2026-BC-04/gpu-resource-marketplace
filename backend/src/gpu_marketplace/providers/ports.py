"""The seams of the provider service. No adapter here: nothing is stored, and until TV2 lands the store it is inert.

``ProviderKind``, ``PendingIntent``, ``ProviderState`` and ``ProviderAuthority.read`` and ``prepare`` mirror
``repositories/provider_registrations.py`` of #295 at ``f844d411`` field for field. That module is not on ``main``.
When it lands, these three types are replaced by imports of TV2's own: its adapter compares kinds by identity, so a
mirrored value must not reach it.

``read_for_worker`` is NOT on #295 and is a requested delta: #295 reads a registration only by ``provider_ref``, and the
service holds a Worker. Nothing else supplies that locator.

The errors of the #295 adapter (a guard refusal, an unavailable store) are not caught by the service: nothing is durable
and they propagate.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.repositories.unit_of_work import Transaction


class ProviderKind(StrEnum):
    REGISTER = "REGISTER"
    UPDATE = "UPDATE"
    DEACTIVATE = "DEACTIVATE"
    REACTIVATE = "REACTIVATE"


@dataclass(frozen=True)
class PendingIntent:
    """Exactly one open action, with its binding and wallet unless deactivating."""

    kind: ProviderKind
    action_id: bytes
    action_digest: bytes
    expected_version: int
    binding_id: UUID | None
    binding_version: int | None
    wallet: bytes | None


@dataclass(frozen=True)
class ProviderState:
    """``chain_*`` and ``wallet`` come from finalized events only; ``pending`` is intent and proves nothing."""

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
    provider_ref: bytes
    state: ProviderState


class ProviderAuthority(Protocol):
    def read(self, stream: DeploymentKey, provider_ref: bytes) -> ProviderState | None:
        """Readback under the stream fence: an in-doubt writer is waited for."""
        ...

    def read_for_worker(self, stream: DeploymentKey, worker_id: UUID) -> ProviderRecord | None:
        """REQUESTED, not on #295: the Worker's one registration on this registry."""
        ...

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
        """Run ``enqueue`` after the locks and record the intent in the same transaction, or record neither."""
        ...


class WorkerDirectory(Protocol):
    def find_worker_id(self, user_id: UUID) -> UUID | None:
        """The one Worker of this account (``workers.user_id`` is unique)."""
        ...


class BindingReader(Protocol):
    """The part of ``WalletStore`` the service uses."""

    def read_binding(self, user_id: UUID, chain_id: int) -> CurrentBinding | None: ...
