"""Where an upload body lives before the object store is called. No database, no object store."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pytest

from gpu_marketplace.repositories.storage import OperationTicket
from gpu_marketplace.storage import artifact_store
from gpu_marketplace.storage.artifact_store import S3ArtifactStore

LIMIT = 16
CLIENT = SimpleNamespace(user_id=uuid4(), role="CLIENT")


class Repository:
    def __init__(self, body: bytes) -> None:
        self.ticket = OperationTicket(
            uuid4(), uuid4(), 1, len(body), hashlib.sha256(body).hexdigest(), "text/plain", None
        )
        self.closed: list[OperationTicket] = []
        self.completed: list[str] = []

    def begin_upload(self, _owner, _reservation) -> OperationTicket:  # noqa: ANN001
        return self.ticket

    def close_failed(self, ticket: OperationTicket) -> None:
        self.closed.append(ticket)

    def complete_upload(self, _ticket, version: str) -> None:  # noqa: ANN001
        self.completed.append(version)


class Objects:
    def __init__(self) -> None:
        self.received: list[bytes] = []

    def put(self, _key, body, **_facts) -> str:  # noqa: ANN001, ANN003
        self.received.append(body.read())
        return "v1"


@pytest.fixture(autouse=True)
def _small_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(artifact_store, "_IN_MEMORY", LIMIT)


def upload(repository: Repository, objects: Objects, body: bytes, directory: str) -> None:
    store = S3ArtifactStore(repository, objects, spool_directory=directory)  # type: ignore[arg-type]
    store.upload(principal=CLIENT, reservation_id=uuid4(), chunks=(body[:LIMIT], body[LIMIT:]))


def test_a_large_body_uses_the_configured_directory_and_leaves_nothing(tmp_path) -> None:  # noqa: ANN001
    body = b"x" * (LIMIT + 1)
    repository, objects = Repository(body), Objects()

    upload(repository, objects, body, str(tmp_path))

    assert (objects.received, repository.completed, repository.closed) == ([body], ["v1"], [])
    assert list(tmp_path.iterdir()) == []


def test_an_unusable_directory_closes_the_operation_before_any_object_write(tmp_path) -> None:  # noqa: ANN001
    body = b"x" * (LIMIT + 1)
    repository, objects = Repository(body), Objects()

    with pytest.raises(OSError):
        upload(repository, objects, body, str(tmp_path / "missing"))

    assert (objects.received, repository.completed) == ([], [])
    assert repository.closed == [repository.ticket]
