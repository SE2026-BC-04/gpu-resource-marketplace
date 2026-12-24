"""B-STORE / E-ATTACH: an API process is killed after the object store accepted its request (``TV2_B_STORE_WRITER_STOP.md``).

A real child process runs the real repository and artifact store as ``gpm_api_app`` and is killed (``SIGKILL``, or
``TerminateProcess`` on Windows) while it waits for the answer. The object store is a model in this process: it has the
complete request and commits it later. So the writer is gone while its write is not. These tests show what the database
keeps closed in that window. They prove nothing about SeaweedFS, and no abandon of a silent operation exists or is
tested here.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import pytest

from gpu_marketplace.storage.artifact_store import S3ArtifactStore
from gpu_marketplace.storage.ports import ArtifactErrorCode, ArtifactState
from storage_writer_process import BODY, URL_VARIABLE
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_storage_artifact_store_postgres import DATA, FakeObjects, Principal, download, finalize, reserve, upload
from test_storage_repository_postgres import (  # noqa: F401 - fixtures
    _operations,
    database,
    ledger,
    logins,
    make_repository,
    new_client,
    owner,
    rejected,
    rolled_out,
    script,
)

WRITER = Path(__file__).with_name("storage_writer_process.py")
LIVE_LEASE = 60_000_000  # microseconds
NO_LEASE = 1


class AcceptedRequest:
    """A request the remote store holds completely. ``commit`` applies it, whoever is still listening."""

    def __init__(self, objects: FakeObjects, header: dict, body: bytes) -> None:
        self._objects, self._header, self._body = objects, header, body

    def commit(self) -> None:
        key = self._header["key"]
        if self._header["operation"] == "put":
            self._objects._store(key, self._body)
        else:
            self._objects.copy_once(self._header["source"], self._header["version"], key)


@contextmanager
def killed_writer(
    logins, objects: FakeObjects, action: str, client: Principal, reservation, *, lease: int  # noqa: ANN001, F811
) -> Iterator[AcceptedRequest]:
    """Start the writer, wait until the store has its whole request, kill it, and yield the still pending request."""
    environment = os.environ | {URL_VARIABLE: logins.url(API_LOGIN)}
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(60)
        arguments = [action, str(client.user_id), str(reservation.reservation_id), str(server.getsockname()[1]), str(lease)]
        process = subprocess.Popen([sys.executable, str(WRITER), *arguments], env=environment)
        try:
            connection, _ = server.accept()
            with connection, connection.makefile("rb") as stream:
                header = json.loads(stream.readline())
                body = stream.read(header["length"])
                assert process.poll() is None, "the writer ended before it was killed"
                process.kill()
                assert process.wait(30) != 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(30)
    yield AcceptedRequest(objects, header, body)


@pytest.fixture
def objects() -> FakeObjects:
    return FakeObjects()


@pytest.fixture
def store(make_repository, objects: FakeObjects) -> S3ArtifactStore:  # noqa: ANN001, F811
    return S3ArtifactStore(make_repository(), objects)


@pytest.fixture
def client(database) -> Principal:  # noqa: ANN001, F811
    return Principal(new_client(database))


def staging(object_id: UUID) -> str:
    return f"staging/{object_id}"


def final(object_id: UUID) -> str:
    return f"final/{object_id}"


def test_a_killed_upload_stays_open_and_its_late_version_never_confirms_a_delete(
    database, logins, store, client, objects  # noqa: ANN001, F811
) -> None:
    assert BODY == DATA
    reservation = reserve(store, client)
    object_id = reservation.object_id
    with killed_writer(logins, objects, "upload", client, reservation, lease=LIVE_LEASE) as pending:
        charged = ledger(database)
        assert _operations(database, object_id) == [("UPLOAD", "OPEN")]
        rejected(lambda: upload(store, client, reservation), ArtifactErrorCode.UPLOAD_IN_PROGRESS)

        # No version is visible, yet the object is not deleted and no byte is released: the write may still land.
        assert store.delete(principal=client, object_id=object_id) is ArtifactState.DELETE_PENDING
        assert objects.versions(staging(object_id)) == []
        assert ledger(database) == charged

        pending.commit()
        assert len(objects.versions(staging(object_id))) == 1  # the killed writer's version appeared after its death

    # The version is removed, but the operation is still open, so nothing is confirmed or released.
    assert store.delete(principal=client, object_id=object_id) is ArtifactState.DELETE_PENDING
    assert objects.versions(staging(object_id)) == []
    assert _operations(database, object_id) == [("UPLOAD", "OPEN")]
    assert ledger(database) == charged


def test_a_killed_upload_is_superseded_after_its_lease_and_its_late_version_is_not_published(
    database, logins, store, client, objects  # noqa: ANN001, F811
) -> None:
    reservation = reserve(store, client)
    object_id = reservation.object_id
    with killed_writer(logins, objects, "upload", client, reservation, lease=NO_LEASE) as pending:
        upload(store, client, reservation)
        published = finalize(store, client, reservation)
        pending.commit()

    assert len(objects.versions(staging(object_id))) == 2
    assert download(store, client, object_id) == DATA
    assert finalize(store, client, reservation) == published
    assert _operations(database, object_id) == [("UPLOAD", "OPEN"), ("UPLOAD", "CLOSED"), ("PROMOTE", "CLOSED")]
    charged = ledger(database)
    assert store.delete(principal=client, object_id=object_id) is ArtifactState.DELETE_PENDING
    assert ledger(database) == charged


@pytest.mark.parametrize("late", ["before-the-retry", "after-the-retry"])
def test_a_killed_promotion_reconciles_to_one_final_version(
    database, logins, store, client, objects, late: str  # noqa: ANN001, F811
) -> None:
    reservation = reserve(store, client)
    object_id = reservation.object_id
    upload(store, client, reservation)
    with killed_writer(logins, objects, "finalize", client, reservation, lease=NO_LEASE) as pending:
        if late == "before-the-retry":
            pending.commit()
        published = finalize(store, client, reservation)
        if late == "after-the-retry":
            pending.commit()

    assert objects.versions(final(object_id)) == [published.ref.content_version]  # the create is conditional
    assert download(store, client, object_id) == DATA
    assert _operations(database, object_id) == [("UPLOAD", "CLOSED"), ("PROMOTE", "OPEN"), ("PROMOTE", "CLOSED")]
    charged = ledger(database)
    assert store.delete(principal=client, object_id=object_id) is ArtifactState.DELETE_PENDING
    assert ledger(database) == charged
