"""The seams of the provider service. No adapter here: the service is unwired, so it is inert.

``ProviderKind``, ``PendingIntent``, ``ProviderState`` and ``ProviderRecord`` are those of
``repositories.provider_registrations``, whose ``PostgresProviderPreparationStore`` provides ``read``,
``read_for_worker`` and ``prepare`` of :class:`ProviderAuthority`.

The store's errors (a guard refusal, an unavailable store) are not caught by the service: nothing is durable and they
propagate.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol
from uuid import UUID

from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.repositories.provider_registrations import (
    PendingIntent,
    ProviderKind,
    ProviderRecord,
    ProviderState,
)
from gpu_marketplace.repositories.unit_of_work import Transaction

__all__ = [
    "BindingReader",
    "PendingIntent",
    "ProviderAuthority",
    "ProviderKind",
    "ProviderRecord",
    "ProviderState",
    "WorkerDirectory",
]


class ProviderAuthority(Protocol):
    def read(self, stream: DeploymentKey, provider_ref: bytes) -> ProviderState | None:
        """Readback under the stream fence: an in-doubt writer is waited for."""
        ...

    def read_for_worker(self, stream: DeploymentKey, worker_id: UUID) -> ProviderRecord | None:
        """The Worker's one registration on this registry, under the stream fence."""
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
