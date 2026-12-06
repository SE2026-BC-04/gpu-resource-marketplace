"""Native Manager-login proofs for the active Worker key read (TV3 ``ActiveWorkerKeyReadPortV1``, KL-29, KL-34).

Rows are seeded by the disposable cluster's owner. No test grants a runtime role anything. Without the disposable
cluster every test is NOT_RUN.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy import event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence
from gpu_marketplace.manager.signer_readiness import (
    ActiveWorkerKeySnapshotV1,
    ActiveWorkerKeyV1,
    SignerKeyReadOwnershipFault,
    SignerKeyReadV1,
    SignerNotReady,
    SignerNotReadyReason,
    SignerReadinessVerifier,
)
from gpu_marketplace.repositories.active_worker_keys import PostgresActiveWorkerKeyReadV1
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from test_schema_constraints import add_worker
from test_trusted_verification_read_postgres import native, owner  # noqa: F401  (fixtures)

TIMEOUTS = {"lock_timeout_ms": 500, "statement_timeout_ms": 5_000}
INSERT = text("INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) VALUES (:key, :worker, :raw)")
RETIRE = text("UPDATE worker_public_keys SET retired_at = clock_timestamp() WHERE key_id = :key")


@pytest.fixture
def manager(native: dict[str, sessionmaker[Session]]) -> sessionmaker[Session]:  # noqa: F811
    return native["gpm_manager_app"]


def provider(sessions: Any) -> PostgresActiveWorkerKeyReadV1:
    return PostgresActiveWorkerKeyReadV1(sessions, **TIMEOUTS)


def worker(engine: Engine) -> uuid.UUID:
    with engine.begin() as c:
        return uuid.UUID(add_worker(c)[1])


def add_key(c: Connection, worker_id: uuid.UUID) -> ActiveWorkerKeyV1:
    row = ActiveWorkerKeyV1(worker_id, uuid.uuid4(), secrets.token_bytes(32))
    c.execute(INSERT, {"key": row.key_id, "worker": worker_id, "raw": row.public_key_raw})
    return row


def key(engine: Engine, worker_id: uuid.UUID, *, retired: bool = False) -> ActiveWorkerKeyV1:
    with engine.begin() as c:
        row = add_key(c, worker_id)
        if retired:
            c.execute(RETIRE, {"key": row.key_id})
    return row


def db_time(engine: Engine) -> Any:
    with engine.connect() as c:
        return c.execute(text("SELECT clock_timestamp()")).scalar_one()


def held(sessions: sessionmaker[Session]) -> int:
    return sessions.kw["bind"].pool.checkedout()


def on_the_key_statement(sessions: sessionmaker[Session], when: str, action: Callable[[Any], None]) -> None:
    fired: list[bool] = []

    def hook(connection: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if not fired and "FROM worker_public_keys" in statement:
            fired.append(True)
            action(connection.connection.dbapi_connection)

    event.listen(sessions.kw["bind"], when, hook)


def test_the_native_manager_reads_the_active_rows_of_one_worker_with_database_time(
    owner: Engine, manager: sessionmaker[Session]  # noqa: F811
) -> None:
    mine, other = worker(owner), worker(owner)
    key(owner, mine, retired=True)
    active = key(owner, mine)
    key(owner, other)
    before = db_time(owner)

    taken = provider(manager).read_active_worker_keys(mine)

    assert type(taken) is ActiveWorkerKeySnapshotV1
    assert taken.keys == (active,)
    assert type(taken.keys[0].public_key_raw) is bytes
    assert taken.db_now.utcoffset() == timedelta(0)
    assert before <= taken.db_now <= db_time(owner)
    assert held(manager) == 0


@pytest.mark.parametrize("known", [True, False], ids=["without-a-key", "unknown-worker"])
def test_no_active_key_is_an_empty_snapshot(
    owner: Engine, manager: sessionmaker[Session], known: bool  # noqa: F811
) -> None:
    target = worker(owner) if known else uuid.uuid4()
    if known:
        key(owner, target, retired=True)

    assert provider(manager).read_active_worker_keys(target).keys == ()


@pytest.mark.parametrize("active", [2, 3])
def test_two_or_more_active_rows_are_told_apart_from_one(
    owner: Engine, manager: sessionmaker[Session], active: int  # noqa: F811
) -> None:
    target = worker(owner)
    rows = {key(owner, target).key_id for _ in range(active)}

    taken = provider(manager).read_active_worker_keys(target)

    assert len(taken.keys) == 2 and {row.key_id for row in taken.keys} <= rows


def test_the_read_has_no_row_or_advisory_wait_and_sees_only_committed_rows(
    owner: Engine, manager: sessionmaker[Session]  # noqa: F811
) -> None:
    target = worker(owner)
    committed = key(owner, target)
    with owner.connect() as writer:
        writing = writer.begin()
        writer.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"),
            {"w": target},
        )
        add_key(writer, target)
        writer.execute(RETIRE, {"key": committed.key_id})

        assert provider(manager).read_active_worker_keys(target).keys == (committed,)
        writing.rollback()


def test_the_database_time_is_never_later_than_the_rows_it_came_with(
    owner: Engine, manager: sessionmaker[Session]  # noqa: F811
) -> None:
    """A proof expiry counted from ``db_now`` can only be too early, never too late."""
    target = worker(owner)
    first = key(owner, target)
    committed_during: list[Any] = []
    on_the_key_statement(manager, "before_cursor_execute", lambda _driver: committed_during.append(db_time(owner)))

    taken = provider(manager).read_active_worker_keys(target)

    assert taken.keys == (first,)
    assert committed_during and taken.db_now <= committed_during[0]


def test_another_runtime_login_gets_no_snapshot(owner: Engine, native: dict[str, Any]) -> None:  # noqa: F811
    target = worker(owner)
    key(owner, target)
    api = native["gpm_api_app"]

    with pytest.raises(Exception) as caught:
        provider(api).read_active_worker_keys(target)

    assert getattr(caught.value, "uow_cleanup", None) is not None
    assert held(api) == 0


def test_one_clean_report_per_read(owner: Engine, manager: sessionmaker[Session]) -> None:  # noqa: F811
    target = worker(owner)
    key(owner, target)
    published: list[Any] = []

    provider(manager).read_active_worker_keys(target, report=published.append)
    provider(manager).read_active_worker_keys(uuid.uuid4(), report=published.append)

    assert [report.disposition for report in published] == [CleanupDisposition.CLEAN] * 2
    assert all(CleanupEvidence.CHECKOUT_ENDED in report.evidence for report in published)
    assert held(manager) == 0


def test_a_blocked_read_raises_reports_and_releases(owner: Engine, manager: sessionmaker[Session]) -> None:  # noqa: F811
    target = worker(owner)
    key(owner, target)
    published: list[Any] = []
    with owner.connect() as blocker:
        blocking = blocker.begin()
        blocker.execute(text("LOCK TABLE worker_public_keys IN ACCESS EXCLUSIVE MODE"))

        with pytest.raises(DependencyUnavailable) as caught:
            provider(manager).read_active_worker_keys(target, report=published.append)
        blocking.rollback()

    assert caught.value.sqlstate == "55P03"
    assert [report.disposition for report in published] == [CleanupDisposition.CLEAN]
    assert held(manager) == 0


@pytest.mark.parametrize("worker_id", [None, "not-a-uuid", 7])
def test_a_value_that_is_no_uuid_opens_nothing(worker_id: Any) -> None:
    opened: list[bool] = []
    published: list[Any] = []

    with pytest.raises(TypeError):
        provider(lambda: opened.append(True)).read_active_worker_keys(worker_id, report=published.append)

    assert (opened, published) == ([], [])


# --- with TV3's consumer --------------------------------------------------------------


class _NoHttp:
    def post_signer_proof(self, **_: Any) -> Any:
        raise AssertionError("the database step sends nothing")


def verifier(sessions: Any) -> SignerReadinessVerifier:
    return SignerReadinessVerifier(
        keys=provider(sessions),
        transport=_NoHttp(),
        proof_ttl_seconds=30,
        nonce_lifetime_seconds=10,
        http_timeout_seconds=5,
        max_response_bytes=4_096,
        retry_spacing_seconds=1,
    )


def test_the_signer_gate_takes_the_key_and_its_expiry_from_this_read(
    owner: Engine, manager: sessionmaker[Session]  # noqa: F811
) -> None:
    target = worker(owner)
    # A real Ed25519 public key: the gate screens unusable encodings.
    raw = Ed25519PrivateKey.generate().public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    key_id = uuid.uuid4()
    with owner.begin() as c:
        c.execute(INSERT, {"key": key_id, "worker": target, "raw": raw})
    published: list[Any] = []
    before = db_time(owner)

    read = verifier(manager).read_key_snapshot(published.append, target)

    assert type(read) is SignerKeyReadV1, read
    assert read.key == ActiveWorkerKeyV1(target, key_id, raw)
    assert before + timedelta(seconds=30) <= read.expires_at <= db_time(owner) + timedelta(seconds=30)
    assert [report.disposition for report in published] == [CleanupDisposition.CLEAN]


def test_a_release_that_fails_is_never_a_proof(owner: Engine, manager: sessionmaker[Session]) -> None:  # noqa: F811
    target = worker(owner)
    key(owner, target)
    published: list[Any] = []

    def fail(*_: Any) -> None:
        raise RuntimeError("release fault")

    on_the_key_statement(manager, "after_cursor_execute", lambda driver: setattr(driver, "rollback", fail))

    read = verifier(manager).read_key_snapshot(published.append, target)

    assert type(read) is SignerNotReady and read.reason is SignerNotReadyReason.KEY_SNAPSHOT_UNAVAILABLE, read
    assert [report.disposition for report in published] == [CleanupDisposition.INVALIDATED]
    assert held(manager) == 0


@pytest.mark.parametrize("rollback_also_fails", [False, True], ids=["check-in", "rollback-and-check-in"])
def test_a_pool_check_in_that_fails_is_the_typed_ownership_fault(
    owner: Engine, manager: sessionmaker[Session], rollback_also_fails: bool  # noqa: F811
) -> None:
    target = worker(owner)
    key(owner, target)
    published: list[Any] = []
    engine = manager.kw["bind"]

    def fail(*_: Any) -> None:
        raise RuntimeError("release fault")

    if rollback_also_fails:
        on_the_key_statement(manager, "after_cursor_execute", lambda driver: setattr(driver, "rollback", fail))
    event.listen(engine, "checkin", fail)
    try:
        with pytest.raises(SignerKeyReadOwnershipFault):
            verifier(manager).read_key_snapshot(published.append, target)
    finally:
        event.remove(engine, "checkin", fail)

    assert [report.disposition for report in published] == [CleanupDisposition.UNRESOLVED]
    assert held(manager) == 1  # the slot never came back: the owner has to keep it
