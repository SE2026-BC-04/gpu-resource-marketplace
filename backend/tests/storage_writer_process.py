"""One API-like writer process for ``test_storage_writer_kill_postgres.py``: it is killed while the store owes an answer.

Run as a script. The database URL comes from the environment (it holds a disposable password), the rest from argv:
``upload|finalize``, the owner id, the reservation id, the port of the remote store and the lease in microseconds.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import sys
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from gpu_marketplace.repositories.storage import PostgresStorageRepository, StorageLimits
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, PostgresUnitOfWork
from gpu_marketplace.storage.artifact_store import S3ArtifactStore

URL_VARIABLE = "GPM_TEST_WRITER_DATABASE_URL"
BODY = b"x" * 100
SHA = hashlib.sha256(BODY).hexdigest()


class RemoteObjects:
    """Sends the whole request, then waits for the answer, as an S3 client does."""

    def __init__(self, port: int) -> None:
        self._port = port

    def _request(self, header: dict[str, object], body: bytes = b"") -> str:
        with socket.create_connection(("127.0.0.1", self._port), timeout=30) as connection:
            connection.sendall(json.dumps(header | {"length": len(body)}).encode() + b"\n" + body)
            connection.settimeout(120)
            return connection.makefile("r").readline().strip()

    def put(self, key: str, body: Any, *, size: int, sha256: str, content_type: str) -> str:
        return self._request({"operation": "put", "key": key}, body.read())

    def copy_once(self, source_key: str, source_version: str, key: str) -> str:
        return self._request({"operation": "copy", "key": key, "source": source_key, "version": source_version})


def main(action: str, owner: str, reservation: str, port: str, lease_microseconds: str) -> None:
    limits = StorageLimits(100, 250, 250, 1000, timedelta(minutes=30), timedelta(microseconds=int(lease_microseconds)), 3)
    unit = PostgresUnitOfWork(
        sessionmaker(create_engine(os.environ[URL_VARIABLE], poolclass=NullPool)),
        identity=API_IDENTITY,
        lock_timeout_ms=5000,
        statement_timeout_ms=5000,
    )
    store = S3ArtifactStore(PostgresStorageRepository(unit, limits), RemoteObjects(int(port)))
    principal = SimpleNamespace(user_id=UUID(owner), role="CLIENT")
    if action == "upload":
        store.upload(principal=principal, reservation_id=UUID(reservation), chunks=(BODY,))
    else:
        store.finalize_upload(principal=principal, reservation_id=UUID(reservation))


if __name__ == "__main__":
    main(*sys.argv[1:])
