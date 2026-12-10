"""``ActiveSignerProvider`` over already committed Worker key bundles.

The caller supplies records that the provisioning identity has already written to
Simulator-local secret storage and registered in ``worker_public_keys``. The
Simulator has no database access and therefore cannot check that registration
itself: the Manager does, by verifying the G1 proof against the sole active row.

This module reads no file or environment variable, generates no key, defines no
secret-file format, performs no wiring and has no default admission gate.
``admit_public_key`` is mandatory: it admits by returning ``None``; raising, or
returning anything else, rejects the key.

Rotation history is process memory. After a restart, never re-publishing a
retired ``key_id`` is the provisioning side's responsibility.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import islice
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gpu_marketplace_simulator.active_signer import (
    ActiveSignerBundle,
    ActiveSignerUnavailable,
    ActiveSignerUnavailableCode as _Code,
    WorkerKeyBundleNotFound,
)


@dataclass(frozen=True, slots=True, eq=False)
class CommittedKeyBundle:
    """One provisioned record. ``private_key_raw`` is the 32-byte Ed25519 seed."""

    worker_id: UUID
    key_id: UUID
    public_key_raw: bytes
    private_key_raw: bytes = field(repr=False)


class _BoundSigner:
    __slots__ = ("_private_key", "_public_key_raw")

    def __init__(self, private_key: Ed25519PrivateKey) -> None:
        self._private_key = private_key
        self._public_key_raw = private_key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )

    @property
    def public_key_raw(self) -> bytes:
        return self._public_key_raw

    def sign(self, message: bytes) -> bytes:
        return self._private_key.sign(message)


# A Worker resolves either to its one ready bundle or to the reason it is not ready.
_Resolved = ActiveSignerBundle | _Code


class CommittedKeyBundleProvider:
    """Immutable bundle per Worker, with bounded snapshot, leases and rotation.

    Do not call ``quiesce`` or ``rotate`` from inside a lease of the same Worker:
    it would wait for itself. ``drain_timeout`` is chosen by the caller (seconds,
    or ``None`` to wait without limit); no budget is defined here.

    ``max_records`` bounds source consumption and defaults to one for the existing
    single-key B9 caller. Multi-key callers must provide their explicit bound.
    """

    def __init__(
        self,
        records: Iterable[CommittedKeyBundle],
        *,
        admit_public_key: Callable[[bytes], None],
        max_records: int = 1,
    ) -> None:
        if not callable(admit_public_key):
            raise TypeError("admit_public_key must be callable")
        if type(max_records) is not int:
            raise TypeError("max_records must be an integer")
        if max_records < 1:
            raise ValueError("max_records must be positive")
        self._admit = admit_public_key
        try:
            # Read at most one item beyond the configured bound so an infinite or
            # oversized source is rejected without an unbounded snapshot.
            snapshot = tuple(islice(iter(records), max_records + 1))
            readable = len(snapshot) <= max_records and all(
                type(record) is CommittedKeyBundle
                and type(record.worker_id) is UUID
                and type(record.key_id) is UUID
                for record in snapshot
            )
        except Exception:
            readable = False
        if not readable:
            # A partly read source could hide an ambiguity or report a false 404.
            raise ActiveSignerUnavailable(_Code.KEY_BUNDLE_UNREADABLE)

        by_worker: dict[UUID, list[CommittedKeyBundle]] = {}
        key_owners: dict[UUID, set[UUID]] = {}
        for record in snapshot:
            by_worker.setdefault(record.worker_id, []).append(record)
            key_owners.setdefault(record.key_id, set()).add(record.worker_id)

        self._workers: dict[UUID, _Resolved] = {}
        for worker_id, owned in by_worker.items():
            if len(owned) != 1 or len(key_owners[owned[0].key_id]) != 1:
                self._workers[worker_id] = _Code.IDENTITY_MISMATCH
                continue
            try:
                self._workers[worker_id] = self._load(owned[0])
            except ActiveSignerUnavailable as fault:
                self._workers[worker_id] = fault.code

        self._used_key_ids = set(key_owners)
        self._leases: dict[UUID, int] = {}
        self._quiescing: set[UUID] = set()
        self._state = threading.Condition()
        self._lifecycle = threading.Lock()  # one quiesce/resume/rotate at a time

    def _load(self, record: CommittedKeyBundle) -> ActiveSignerBundle:
        """Check one record completely and build its immutable bundle."""
        seed = record.private_key_raw
        public = record.public_key_raw
        if type(seed) is not bytes or len(seed) != 32:
            raise ActiveSignerUnavailable(_Code.KEY_BUNDLE_UNREADABLE)
        if type(public) is not bytes or len(public) != 32:
            raise ActiveSignerUnavailable(_Code.KEY_BUNDLE_UNREADABLE)
        try:
            signer = _BoundSigner(Ed25519PrivateKey.from_private_bytes(seed))
        except Exception:
            raise ActiveSignerUnavailable(_Code.KEY_BUNDLE_UNREADABLE) from None
        if signer.public_key_raw != public:
            raise ActiveSignerUnavailable(_Code.IDENTITY_MISMATCH)
        try:
            admitted = self._admit(public) is None
        except Exception:
            admitted = False
        if not admitted:
            raise ActiveSignerUnavailable(_Code.KEY_BUNDLE_UNREADABLE)
        return ActiveSignerBundle(record.worker_id, record.key_id, public, signer)

    @contextmanager
    def acquire_active(self, *, worker_id: UUID) -> Iterator[ActiveSignerBundle]:
        with self._state:
            resolved = self._resolve(worker_id)
            if worker_id in self._quiescing:
                raise ActiveSignerUnavailable(_Code.QUIESCING)
            if isinstance(resolved, _Code):
                raise ActiveSignerUnavailable(resolved)
            self._leases[worker_id] = self._leases.get(worker_id, 0) + 1
        try:
            yield resolved
        finally:
            with self._state:
                self._leases[worker_id] -= 1
                self._state.notify_all()

    def _resolve(self, worker_id: UUID) -> _Resolved:
        try:
            return self._workers[worker_id]
        except KeyError:
            raise WorkerKeyBundleNotFound() from None

    def quiesce(self, *, worker_id: UUID, drain_timeout: float | None) -> bool:
        """Refuse new leases and wait for old ones; ``False`` if not drained.

        The Worker stays quiesced in both cases, until ``resume`` or ``rotate``.
        """
        with self._lifecycle:
            return self._drain(worker_id, drain_timeout)

    def resume(self, *, worker_id: UUID) -> None:
        """Abort path: reopen leases on the unchanged bundle."""
        with self._lifecycle, self._state:
            self._resolve(worker_id)
            self._quiescing.discard(worker_id)

    def rotate(
        self, replacement: CommittedKeyBundle, *, drain_timeout: float | None
    ) -> bool:
        """Replace one Worker's bundle under a never-used ``key_id``.

        An invalid replacement raises and changes nothing. ``False`` means the
        old leases did not drain: nothing is published, the Worker stays quiesced.
        """
        with self._lifecycle:
            with self._state:
                self._resolve(replacement.worker_id)
            if replacement.key_id in self._used_key_ids:
                raise ActiveSignerUnavailable(_Code.IDENTITY_MISMATCH)
            bundle = self._load(replacement)
            if not self._drain(bundle.worker_id, drain_timeout):
                return False
            with self._state:
                self._workers[bundle.worker_id] = bundle
                self._used_key_ids.add(bundle.key_id)
                self._quiescing.discard(bundle.worker_id)
            return True

    def _drain(self, worker_id: UUID, timeout: float | None) -> bool:
        with self._state:
            self._resolve(worker_id)
            self._quiescing.add(worker_id)
            return self._state.wait_for(
                lambda: not self._leases.get(worker_id), timeout
            )
