"""Native PostgreSQL regression for E-ATTACH finalize lease takeover.

This test uses only the disposable database guarded by ``tests/conftest.py``.
It exercises the real TV2 storage repository, not a repository or transaction
double.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from gpu_marketplace.repositories.storage import PostgresStorageRepository
from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPurpose,
    FinalizeDisposition,
    ReserveUpload,
)
from test_storage_repository_postgres import (  # noqa: F401 - shared disposable fixtures/helpers
    database,
    logins,
    make_repository,
    new_client,
    owner,
)


def test_finalize_late_completion_after_expired_lease_cannot_overwrite_takeover(
    database: Engine, make_repository
) -> None:
    client_id = new_client(database)
    repository: PostgresStorageRepository = make_repository()
    reservation = repository.reserve(
        client_id,
        ReserveUpload(
            ArtifactPurpose.TEMP_JOB,
            100,
            "a" * 64,
            "text/plain",
            "late-finalize-takeover-01",
        ),
    )
    upload = repository.begin_upload(client_id, reservation.object_id)
    repository.complete_upload(upload, "staged-v1")

    late_ticket = repository.begin_finalize(client_id, reservation.object_id)
    with database.begin() as connection:
        updated = connection.execute(
            text(
                "UPDATE storage_operations SET lease_expires_at = clock_timestamp() - interval '1 second' "
                "WHERE id = :operation_id AND state = 'OPEN'"
            ),
            {"operation_id": late_ticket.operation_id},
        )
        assert updated.rowcount == 1

    takeover_ticket = repository.begin_finalize(client_id, reservation.object_id)
    assert takeover_ticket.generation > late_ticket.generation
    winner = repository.complete_finalize_result(takeover_ticket, "final-v2")
    assert winner.disposition is FinalizeDisposition.CREATED

    with pytest.raises(ArtifactError) as late:
        repository.complete_finalize_result(late_ticket, "final-v1")
    assert late.value.code is ArtifactErrorCode.OBJECT_VERSION_CONFLICT

    manifest = repository.get_manifest(client_id, reservation.object_id)
    assert manifest.ref.content_version == "final-v2"
    with database.connect() as connection:
        operations = connection.execute(
            text(
                "SELECT kind, state FROM storage_operations WHERE object_id = :object_id "
                "ORDER BY generation"
            ),
            {"object_id": reservation.object_id},
        ).all()
    assert [(row.kind, row.state) for row in operations] == [
        ("UPLOAD", "CLOSED"),
        ("PROMOTE", "CLOSED"),
        ("PROMOTE", "CLOSED"),
    ]
    with database.connect() as connection:
        quota = connection.execute(
            text(
                "SELECT used_bytes, reserved_bytes FROM storage_quotas "
                "WHERE owner_id = :owner_id AND scope = 'OWNER'"
            ),
            {"owner_id": client_id},
        ).one()
    assert (quota.used_bytes, quota.reserved_bytes) == (100, 0)
