"""``repositories/storage.py`` as ``gpm_api_app`` on real PostgreSQL: reservations, operation fencing and both ledgers.

No object store is involved: version ids are strings the adapter would return. Only the disposable cluster that passes
``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.repositories.storage import PostgresStorageRepository, StorageLimits
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, CommitUnknown, Committed, PostgresUnitOfWork
from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPurpose,
    ArtifactState,
    FinalizeDisposition,
    ObjectManifest,
    ReserveUpload,
)
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins, rolled_out and script are fixtures
    Logins,
    logins,
    owner,
    rolled_out,
    script,
)
from test_schema_constraints import add_user

LIMITS = StorageLimits(
    max_file_bytes=100,
    temp_quota_bytes=250,
    durable_quota_bytes=250,
    global_physical_bytes=1000,
    reservation_ttl=timedelta(minutes=30),
    lease=timedelta(seconds=60),
    max_attempts=3,
)
SHA = "a" * 64


def request(**overrides: object) -> ReserveUpload:
    base = ReserveUpload(ArtifactPurpose.TEMP_JOB, 100, SHA, "text/plain", "request-key-1")
    return replace(base, **overrides)  # type: ignore[arg-type]


@pytest.fixture
def database(owner: Engine, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, "0023_escrow_intent_schema")
    return owner


@pytest.fixture
def make_repository(database: Engine, logins: Logins) -> Iterator[object]:  # noqa: F811
    engine = logins.track(create_engine(logins.url(API_LOGIN)))

    def build(limits: StorageLimits = LIMITS) -> PostgresStorageRepository:
        unit = PostgresUnitOfWork(
            sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000
        )
        return PostgresStorageRepository(unit, limits)

    yield build


@pytest.fixture
def repository(make_repository) -> PostgresStorageRepository:  # noqa: ANN001
    return make_repository()


def new_client(database: Engine) -> UUID:
    with database.begin() as connection:
        return UUID(add_user(connection, "CLIENT"))


def ledger(database: Engine, owner_id: UUID | None = None) -> tuple[int, int, int]:
    where = "scope = 'GLOBAL'" if owner_id is None else "owner_id = :owner"
    with database.connect() as connection:
        row = connection.execute(
            text(f"SELECT used_bytes, reserved_bytes, physical_bytes FROM storage_quotas WHERE {where}"),
            {"owner": owner_id} if owner_id else {},
        ).one()
    return (row.used_bytes, row.reserved_bytes, row.physical_bytes)


def rejected(call, code: ArtifactErrorCode) -> None:  # noqa: ANN001
    with pytest.raises(ArtifactError) as caught:
        call()
    assert caught.value.code is code


def finished(repository: PostgresStorageRepository, owner_id: UUID, key: str = "request-key-1") -> ObjectManifest:
    reservation = repository.reserve(owner_id, request(request_key=key))
    upload = repository.begin_upload(owner_id, reservation.object_id)
    repository.complete_upload(upload, "staged-1")
    promote = repository.begin_finalize(owner_id, reservation.object_id)
    return repository.complete_finalize(promote, "final-1")


def finished_durable(
    repository: PostgresStorageRepository, owner_id: UUID, key: str = "durable-key-1"
) -> ObjectManifest:
    reservation = repository.reserve(owner_id, request(purpose=ArtifactPurpose.DURABLE_USER, request_key=key))
    upload = repository.begin_upload(owner_id, reservation.object_id)
    repository.complete_upload(upload, "staged-1")
    promote = repository.begin_finalize(owner_id, reservation.object_id)
    return repository.complete_finalize(promote, "final-1")


def test_reserve_charges_both_ledgers_once_and_replays_by_request_key(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)

    first = repository.reserve(client, request())
    again = repository.reserve(client, request())

    assert first == again
    assert ledger(database, client) == (0, 100, 0)
    assert ledger(database) == (0, 0, 200)
    rejected(lambda: repository.reserve(client, request(size_bytes=99)), ArtifactErrorCode.IDEMPOTENCY_CONFLICT)


def test_reserve_refuses_bad_input_and_quota(database, make_repository) -> None:  # noqa: ANN001
    client = new_client(database)
    repository = make_repository()

    rejected(lambda: repository.reserve(client, request(size_bytes=101)), ArtifactErrorCode.VALIDATION_ERROR)
    repository.reserve(client, request())
    repository.reserve(client, request(request_key="request-key-2"))
    rejected(lambda: repository.reserve(client, request(request_key="request-key-3")), ArtifactErrorCode.QUOTA_EXCEEDED)
    small = make_repository(replace(LIMITS, global_physical_bytes=500))
    rejected(lambda: small.reserve(new_client(database), request()), ArtifactErrorCode.QUOTA_EXCEEDED)
    assert ledger(database) == (0, 0, 400)


def test_two_sessions_cannot_exceed_the_global_quota(database, make_repository) -> None:  # noqa: ANN001
    repository = make_repository(replace(LIMITS, global_physical_bytes=300))
    clients = [new_client(database), new_client(database)]
    barrier = threading.Barrier(2)
    outcomes: list[object] = []

    def reserve(client: UUID) -> None:
        barrier.wait()
        try:
            outcomes.append(repository.reserve(client, request()))
        except ArtifactError as error:
            outcomes.append(error.code)

    threads = [threading.Thread(target=reserve, args=(client,)) for client in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert len(outcomes) == 2
    assert outcomes.count(ArtifactErrorCode.QUOTA_EXCEEDED) == 1
    assert ledger(database) == (0, 0, 200)


def test_upload_and_finalize_move_the_logical_bytes_from_reserved_to_used(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)

    manifest = finished(repository, client)

    assert manifest.state is ArtifactState.AVAILABLE
    assert (manifest.ref.content_version, manifest.ref.sha256, manifest.ref.size_bytes) == ("final-1", SHA, 100)
    assert ledger(database, client) == (100, 0, 0)
    assert ledger(database) == (0, 0, 200)
    assert repository.get_manifest(client, manifest.ref.object_id) == manifest
    assert repository.begin_finalize(client, manifest.ref.object_id) == manifest  # replay


def test_a_live_lease_blocks_a_second_attempt_and_another_attempt_is_charged(database, make_repository) -> None:  # noqa: ANN001
    client = new_client(database)
    repository = make_repository()
    object_id = repository.reserve(client, request()).object_id
    first = repository.begin_upload(client, object_id)

    rejected(lambda: repository.begin_upload(client, object_id), ArtifactErrorCode.UPLOAD_IN_PROGRESS)
    repository.close_failed(first)
    second = repository.begin_upload(client, object_id)

    assert second.generation == first.generation + 1
    assert ledger(database) == (0, 0, 300)


def test_a_superseded_completion_changes_nothing(database, make_repository) -> None:  # noqa: ANN001
    client = new_client(database)
    repository = make_repository(replace(LIMITS, lease=timedelta(microseconds=1)))
    object_id = repository.reserve(client, request()).object_id
    stale = repository.begin_upload(client, object_id)
    current = repository.begin_upload(client, object_id)  # the lease of ``stale`` has expired

    rejected(lambda: repository.complete_upload(stale, "late"), ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
    repository.complete_upload(current, "staged-2")

    with database.connect() as connection:
        version = connection.execute(text("SELECT staging_version_id FROM storage_objects")).scalar_one()
        states = sorted(connection.execute(text("SELECT state FROM storage_operations")).scalars())
    assert version == "staged-2"
    assert states == ["CLOSED", "CLOSED"]


def test_delete_waits_for_open_operations_and_versions_before_it_releases(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)
    object_id = repository.reserve(client, request()).object_id
    upload = repository.begin_upload(client, object_id)

    assert repository.mark_delete(client, object_id) is ArtifactState.DELETE_PENDING
    assert repository.delete_checkpoint(object_id) is None  # the write is still open
    rejected(lambda: repository.complete_upload(upload, "late"), ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
    checkpoint = repository.delete_checkpoint(object_id)
    assert not repository.confirm_deleted(object_id, checkpoint=checkpoint, remaining_versions=1)
    assert ledger(database) == (0, 0, 200)
    assert repository.confirm_deleted(object_id, checkpoint=checkpoint, remaining_versions=0)
    assert ledger(database, client) == (0, 0, 0)
    assert ledger(database) == (0, 0, 0)
    rejected(lambda: repository.mark_delete(client, object_id), ArtifactErrorCode.OBJECT_NOT_FOUND)


def test_deleting_a_finished_object_releases_used_bytes(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)
    object_id = finished(repository, client).ref.object_id

    repository.mark_delete(client, object_id)
    checkpoint = repository.delete_checkpoint(object_id)
    assert repository.confirm_deleted(object_id, checkpoint=checkpoint, remaining_versions=0)

    assert ledger(database, client) == (0, 0, 0)
    assert ledger(database) == (0, 0, 0)


@pytest.mark.parametrize("operation", ("begin_upload", "begin_finalize", "mark_delete", "get_manifest"))
def test_another_owner_sees_nothing(database, repository, operation: str) -> None:  # noqa: ANN001
    object_id = repository.reserve(new_client(database), request()).object_id

    rejected(lambda: getattr(repository, operation)(new_client(database), object_id), ArtifactErrorCode.OBJECT_NOT_FOUND)


@pytest.mark.parametrize("forged", ({"generation": 1}, {"generation": 99}))
def test_a_completion_must_match_the_recorded_generation(database, make_repository, forged) -> None:  # noqa: ANN001
    client = new_client(database)
    repository = make_repository(replace(LIMITS, lease=timedelta(microseconds=1)))
    object_id = repository.reserve(client, request()).object_id
    stale = repository.begin_upload(client, object_id)  # generation 1
    current = repository.begin_upload(client, object_id)  # generation 2
    ticket = replace(stale, generation=2 if forged["generation"] == 1 else 99)  # not what operation 1 recorded

    rejected(lambda: repository.complete_upload(ticket, "forged"), ArtifactErrorCode.OBJECT_VERSION_CONFLICT)

    with database.connect() as connection:
        version = connection.execute(text("SELECT staging_version_id FROM storage_objects")).scalar_one()
        states = sorted(connection.execute(text("SELECT state FROM storage_operations")).scalars())
    assert version is None
    assert states == ["OPEN", "OPEN"]
    repository.complete_upload(current, "staged-2")


def test_a_completion_must_match_the_recorded_kind(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)
    object_id = repository.reserve(client, request()).object_id
    upload = repository.begin_upload(client, object_id)

    rejected(lambda: repository.complete_finalize(upload, "final"), ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
    repository.complete_upload(upload, "staged")
    promote = repository.begin_finalize(client, object_id)
    rejected(lambda: repository.complete_upload(promote, "other"), ArtifactErrorCode.OBJECT_VERSION_CONFLICT)

    assert repository.complete_finalize(promote, "final-1").ref.content_version == "final-1"


def test_a_listing_taken_while_a_writer_was_open_cannot_confirm_the_delete(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)
    object_id = repository.reserve(client, request()).object_id
    upload = repository.begin_upload(client, object_id)
    repository.mark_delete(client, object_id)

    assert repository.delete_checkpoint(object_id) is None  # no listing taken now may confirm
    listed_while_open = 0  # the version does not exist yet
    rejected(lambda: repository.complete_upload(upload, "late"), ArtifactErrorCode.OBJECT_VERSION_CONFLICT)

    assert not repository.confirm_deleted(object_id, checkpoint=0, remaining_versions=listed_while_open)
    assert ledger(database) == (0, 0, 200)
    checkpoint = repository.delete_checkpoint(object_id)
    assert checkpoint == 1
    assert repository.confirm_deleted(object_id, checkpoint=checkpoint, remaining_versions=0)
    assert ledger(database) == (0, 0, 0)


def _race(*calls) -> list[object]:  # noqa: ANN002
    barrier = threading.Barrier(len(calls))
    outcomes: list[object] = [None] * len(calls)

    def run(index: int, call) -> None:  # noqa: ANN001
        barrier.wait()
        try:
            outcomes[index] = call()
        except ArtifactError as error:
            outcomes[index] = error.code

    threads = [threading.Thread(target=run, args=item) for item in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return outcomes


def test_concurrent_snapshots_of_one_key_make_one_copy(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)
    source = finished_durable(repository, client).ref

    for attempt in range(5):
        key = f"snapshot-key-{attempt}"
        outcomes = _race(*[lambda: repository.begin_snapshot(client, source, key)] * 2)

        assert outcomes.count(ArtifactErrorCode.UPLOAD_IN_PROGRESS) == 1
        winner = next(outcome for outcome in outcomes if not isinstance(outcome, ArtifactErrorCode))
        repository.close_failed(winner)
        repository.mark_delete(client, winner.object_id)
        assert repository.confirm_deleted(
            winner.object_id, checkpoint=repository.delete_checkpoint(winner.object_id), remaining_versions=0
        )


def test_a_source_delete_and_a_snapshot_never_both_win(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)

    for attempt in range(5):
        source = finished_durable(repository, client, f"durable-key-{attempt}").ref
        copied, deleted = _race(
            lambda: repository.begin_snapshot(client, source, f"snapshot-key-{attempt}"),
            lambda: repository.mark_delete(client, source.object_id),
        )

        if deleted is ArtifactErrorCode.OBJECT_HELD:  # the snapshot came first
            repository.close_failed(copied)
            repository.mark_delete(client, copied.object_id)
            repository.mark_delete(client, source.object_id)
            gone = (copied.object_id, source.object_id)
        else:
            assert (copied, deleted) == (ArtifactErrorCode.OBJECT_VERSION_CONFLICT, ArtifactState.DELETE_PENDING)
            gone = (source.object_id,)
        for object_id in gone:
            assert repository.confirm_deleted(
                object_id, checkpoint=repository.delete_checkpoint(object_id), remaining_versions=0
            )


def test_concurrent_snapshots_of_two_sources_under_one_key_conflict(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)
    first = finished_durable(repository, client).ref
    second = finished_durable(repository, client, "durable-key-2").ref

    outcomes = _race(
        lambda: repository.begin_snapshot(client, first, "snapshot-key-1"),
        lambda: repository.begin_snapshot(client, second, "snapshot-key-1"),
    )

    assert outcomes.count(ArtifactErrorCode.IDEMPOTENCY_CONFLICT) == 1


def test_a_finished_snapshot_is_found_after_its_source_is_deleted(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)
    source = finished_durable(repository, client).ref
    key = "snapshot-key-1"
    assert repository.find_snapshot(client, source.object_id, key) is None
    copy = repository.begin_snapshot(client, source, key)
    assert repository.find_snapshot(client, source.object_id, key) is None  # not finished
    manifest = repository.complete_snapshot(copy, "final-2")

    repository.mark_delete(client, source.object_id)

    assert repository.find_snapshot(client, source.object_id, key) == manifest
    assert repository.find_snapshot(new_client(database), source.object_id, key) is None
    rejected(lambda: repository.find_snapshot(client, uuid4(), key), ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
    repository.mark_delete(client, manifest.ref.object_id)
    rejected(lambda: repository.find_snapshot(client, source.object_id, key), ArtifactErrorCode.OBJECT_NOT_FOUND)


def _staged(repository: PostgresStorageRepository, owner_id: UUID, key: str = "request-key-1") -> UUID:
    object_id = repository.reserve(owner_id, request(request_key=key)).object_id
    repository.complete_upload(repository.begin_upload(owner_id, object_id), "staged-1")
    return object_id


def _operations(database: Engine, object_id: UUID) -> list[tuple[str, str]]:
    with database.connect() as connection:
        rows = connection.execute(
            text("SELECT kind, state FROM storage_operations WHERE object_id = :id ORDER BY generation"),
            {"id": object_id},
        )
        return [(row.kind, row.state) for row in rows]


def test_concurrent_identical_finalizes_promote_one_object_and_replay_the_rest(database, repository) -> None:  # noqa: ANN001
    for attempt in range(3):
        client = new_client(database)
        object_id = _staged(repository, client)

        outcomes = _race(*[lambda: repository.begin_finalize(client, object_id)] * 2)

        assert outcomes.count(ArtifactErrorCode.UPLOAD_IN_PROGRESS) == 1, attempt
        winner = next(outcome for outcome in outcomes if not isinstance(outcome, ArtifactErrorCode))
        manifest = repository.complete_finalize(winner, "final-1")
        assert repository.begin_finalize(client, object_id) == manifest  # the loser's retry is a replay
        assert repository.get_manifest(client, object_id) == manifest
        assert _operations(database, object_id) == [("UPLOAD", "CLOSED"), ("PROMOTE", "CLOSED")]
        assert ledger(database, client) == (100, 0, 0)


def test_a_finalize_completion_whose_answer_was_lost_reads_back_as_the_same_operation(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)
    object_id = _staged(repository, client)
    promote = repository.begin_finalize(client, object_id)
    lossy = _AnswerLostUnit(repository._unit)
    flaky = PostgresStorageRepository(lossy, LIMITS)

    lossy.lose_next = True
    rejected(lambda: flaky.complete_finalize(promote, "final-1"), ArtifactErrorCode.STORAGE_UNAVAILABLE)

    manifest = repository.get_manifest(client, object_id)  # the COMMIT was durable
    assert (manifest.state, manifest.ref.content_version) == (ArtifactState.AVAILABLE, "final-1")
    assert repository.complete_finalize(promote, "final-1") == manifest  # the same report again
    assert repository.begin_finalize(client, object_id) == manifest
    rejected(lambda: repository.complete_finalize(promote, "final-2"), ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
    assert repository.get_manifest(client, object_id) == manifest
    assert _operations(database, object_id) == [("UPLOAD", "CLOSED"), ("PROMOTE", "CLOSED")]
    assert ledger(database, client) == (100, 0, 0)
    assert ledger(database) == (0, 0, 200)


def test_a_finalize_start_whose_answer_was_lost_leaves_one_open_operation(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)
    object_id = _staged(repository, client)
    lossy = _AnswerLostUnit(repository._unit)
    flaky = PostgresStorageRepository(lossy, LIMITS)

    lossy.lose_next = True
    rejected(lambda: flaky.begin_finalize(client, object_id), ArtifactErrorCode.STORAGE_UNAVAILABLE)

    assert _operations(database, object_id) == [("UPLOAD", "CLOSED"), ("PROMOTE", "OPEN")]
    rejected(lambda: repository.begin_finalize(client, object_id), ArtifactErrorCode.UPLOAD_IN_PROGRESS)
    assert _operations(database, object_id) == [("UPLOAD", "CLOSED"), ("PROMOTE", "OPEN")]
    assert ledger(database, client) == (0, 100, 0)


def test_the_call_that_publishes_is_created_and_every_later_read_is_replayed(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)
    object_id = _staged(repository, client)
    promote = repository.begin_finalize(client, object_id)

    created = repository.complete_finalize_result(promote, "final-1")

    assert created.disposition is FinalizeDisposition.CREATED
    assert created.manifest == repository.get_manifest(client, object_id)
    assert repository.begin_finalize(client, object_id) == created.manifest  # a replay is a manifest, not a ticket
    assert ledger(database, client) == (100, 0, 0)


def test_a_finalize_completed_after_a_lost_answer_is_replayed_and_never_created(database, repository) -> None:  # noqa: ANN001
    client = new_client(database)
    object_id = _staged(repository, client)
    promote = repository.begin_finalize(client, object_id)
    lossy = _AnswerLostUnit(repository._unit)
    flaky = PostgresStorageRepository(lossy, LIMITS)

    lossy.lose_next = True
    rejected(lambda: flaky.complete_finalize_result(promote, "final-1"), ArtifactErrorCode.STORAGE_UNAVAILABLE)

    again = repository.complete_finalize_result(promote, "final-1")  # the same report, read back from the closed operation
    assert again.disposition is FinalizeDisposition.REPLAYED
    assert again.manifest == repository.get_manifest(client, object_id)
    assert _operations(database, object_id) == [("UPLOAD", "CLOSED"), ("PROMOTE", "CLOSED")]
    assert ledger(database, client) == (100, 0, 0)  # one charge, whatever was reported


class _AnswerLostUnit:
    """Runs the real unit of work, then reports the COMMIT as unknown although it is durable."""

    def __init__(self, unit: PostgresUnitOfWork) -> None:
        self._unit = unit
        self.lose_next = False

    def read(self, work, **kwargs):  # noqa: ANN001, ANN003, ANN201
        return self._unit.read(work, **kwargs)

    def write(self, work, **kwargs):  # noqa: ANN001, ANN003, ANN201
        result = self._unit.write(work, **kwargs)
        if not self.lose_next:
            return result
        self.lose_next = False
        assert isinstance(result, Committed)
        return CommitUnknown(None, result.value)
