"""Explicit, test-only configuration for mounting the attachment API.

The profile is never loaded by the production entrypoint. A caller must supply
every provider, storage, byte-budget, timeout, temporary-volume, and cleanup
input; no production cap or resource default is inferred here.
"""

from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.api.attachments import DownloadSpoolPolicy
from gpu_marketplace.attachments.consumer import AttachmentConsumer
from gpu_marketplace.repositories.storage import PostgresStorageRepository, StorageLimits
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, PostgresUnitOfWork
from gpu_marketplace.storage.artifact_store import S3ArtifactStore
from gpu_marketplace.storage.s3_store import S3ObjectStore

_MVP_ATTACHMENT_CEILING_BYTES = 52_428_800


class DisposableAttachmentProfileError(ValueError):
    """A fixed redacted failure for incomplete or unsafe explicit TEST_PROFILE input."""

    def __init__(self) -> None:
        super().__init__("Invalid explicit API attachment TEST_PROFILE")


@dataclass(frozen=True, slots=True)
class DisposableAttachmentProfile:
    storage_limits: StorageLimits
    object_store: S3ObjectStore = field(repr=False)
    download_policy: DownloadSpoolPolicy
    lock_timeout_ms: int
    statement_timeout_ms: int
    close_storage: Callable[[], None] = field(repr=False)

    def __post_init__(self) -> None:
        try:
            limits = self.storage_limits
            policy = self.download_policy
            if type(limits) is not StorageLimits or type(policy) is not DownloadSpoolPolicy:
                raise ValueError("profile types")
            cap = limits.max_file_bytes
            if (
                type(cap) is not int
                or not 0 < cap <= _MVP_ATTACHMENT_CEILING_BYTES
                or policy.max_file_bytes != cap
                or policy.total_disk_bytes < cap
                or policy.total_memory_bytes < 3 * cap + 2 * policy.chunk_bytes
            ):
                raise ValueError("profile bounds")
            if (
                not isinstance(self.object_store, S3ObjectStore)
                or not callable(self.close_storage)
            ):
                raise ValueError("profile provider")
            if any(
                type(value) is not int or not 1 <= value <= 300_000
                for value in (self.lock_timeout_ms, self.statement_timeout_ms)
            ):
                raise ValueError("profile timeout")

            temp_dir = Path(policy.temp_dir)
            if temp_dir.is_symlink() or not temp_dir.is_dir():
                raise ValueError("profile temp dir")
            resolved_temp_dir = temp_dir.resolve(strict=True)
            if Path(tempfile.gettempdir()).resolve(strict=True) != resolved_temp_dir:
                raise ValueError("provider temp dir differs")
            metadata = resolved_temp_dir.stat()
            if (
                metadata.st_uid != os.geteuid()
                or stat.S_IMODE(metadata.st_mode) & 0o077
                or os.statvfs(resolved_temp_dir).f_bavail
                * os.statvfs(resolved_temp_dir).f_frsize
                < policy.total_disk_bytes
            ):
                raise ValueError("profile temp dir is not private/capable")
        except (OSError, TypeError, ValueError, AttributeError):
            raise DisposableAttachmentProfileError() from None

    def make_consumer(self, sessions: sessionmaker[Session]) -> AttachmentConsumer:
        """Compose the existing TV2 PostgreSQL/S3 adapter over the API sessions."""
        unit = PostgresUnitOfWork(
            sessions,
            identity=API_IDENTITY,
            lock_timeout_ms=self.lock_timeout_ms,
            statement_timeout_ms=self.statement_timeout_ms,
        )
        repository = PostgresStorageRepository(unit, self.storage_limits)
        store = S3ArtifactStore(repository, self.object_store)
        return AttachmentConsumer(store=store)
