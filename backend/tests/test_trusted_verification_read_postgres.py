"""Native Manager-login PostgreSQL proofs for the trusted verification read (TV2-P2B-13).

The provider needs the Manager's Phase 2 column grants, which belong to the R2 revision
``0007_phase2b_r2_grants`` (TV2-P2B-08). While that revision is not in the migration
chain every test here is skipped as NOT_RUN. No test grants a runtime role anything.

Rows are seeded by the disposable cluster's owner. Concurrent changes are committed by
the owner between the provider's two data statements through a cursor event, so each
interleaving is deterministic.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from conftest import BACKEND_ROOT
from gpu_marketplace.repositories.trusted_verification_read import PostgresTrustedVerificationReadV1
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence
from gpu_marketplace.repositories.unit_of_work import Cleanup
from gpu_marketplace.result_verification.trusted_snapshot_v1 import (
    TrustedReadUnavailableV1,
    read_and_verify_v1,
)
from gpu_marketplace.result_verification.verifier_v1 import (
    KEY_ABSENT,
    EvidenceIntegrityError,
    ParserDriftError,
    RejectionCodeV1,
    VerifiedV1Receipt,
)
from phase2_pg_support import Phase1Seed, insert_attempt, insert_inbox, new_id, seed_phase1
from role_credentials import RUNTIME_LOGIN_ROLES, restored_login_role_credentials
from test_schema_constraints import add_worker
from test_trusted_snapshot_v1 import LIMITS, public_bytes, signed_envelope

R2_REVISION = "0007_phase2b_r2_grants"
TIMEOUTS = {"lock_timeout_ms": 500, "statement_timeout_ms": 5_000}


def _r2_in_chain() -> bool:
    try:
        return ScriptDirectory.from_config(Config(str(BACKEND_ROOT / "alembic.ini"))).get_revision(R2_REVISION) is not None
    except CommandError:
        return False


pytestmark = pytest.mark.skipif(
    not _r2_in_chain(),
    reason=f"NOT_RUN: needs the Manager Phase 2 grants of {R2_REVISION} (TV2-P2B-08, not merged)",
)


@dataclass(frozen=True)
class Candidate:
    seed: Phase1Seed
    attempt_id: str
    inbox_id: uuid.UUID
    result_id: uuid.UUID
    key_id: uuid.UUID
    private: Ed25519PrivateKey
    raw: bytes


def _register_key(connection: Connection, worker_id: str, key_id: str, private: Ed25519PrivateKey) -> None:
    connection.execute(
        text("INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) VALUES (:k, :w, :raw)"),
        {"k": key_id, "w": worker_id, "raw": public_bytes(private)},
    )


def _candidate(
    owner: Engine,
    *,
    register_key: bool = True,
    key_owner: str | None = None,
    signed: dict[str, str] | None = None,
    inbox: dict[str, object] | None = None,
) -> Candidate:
    """One RUNNING Job with its attempt and one stored, genuinely signed Inbox row."""
    private = Ed25519PrivateKey.generate()
    key_id, result_id = new_id(), new_id()
    with owner.begin() as connection:
        seed = seed_phase1(connection)
        attempt_id = insert_attempt(connection, seed.job_id)
        if register_key:
            holder = seed.worker_id if key_owner is None else add_worker(connection)[1]
            _register_key(connection, holder, key_id, private)
        claims = {
            "result_id": result_id,
            "job_id": seed.job_id,
            "attempt_id": attempt_id,
            "worker_id": seed.worker_id,
            "listing_id": seed.listing_id,
            "key_id": key_id,
        }
        claims.update(signed or {})
        raw = signed_envelope(private, **claims)
        row: dict[str, object] = {"result": result_id, "raw": raw}
        row.update(inbox or {})
        inbox_id = insert_inbox(connection, seed.job_id, attempt_id, **row)
    return Candidate(
        seed, attempt_id, uuid.UUID(inbox_id), uuid.UUID(result_id), uuid.UUID(key_id), private, raw
    )


@pytest.fixture
def native(
    migrated_database_with_teardown: Engine, test_database: Any
) -> Iterator[dict[str, sessionmaker[Session]]]:
    """Session factories that really log in as the runtime roles (no SET ROLE)."""
    owner = migrated_database_with_teardown
    with restored_login_role_credentials(owner):
        engines: list[Engine] = []
        factories: dict[str, sessionmaker[Session]] = {}
        try:
            for role in RUNTIME_LOGIN_ROLES:
                password = secrets.token_hex(16)
                with owner.begin() as connection:
                    connection.exec_driver_sql(f"ALTER ROLE {role} PASSWORD '{password}'")
                url = make_url(test_database.url).set(username=role, password=password)
                engine = create_engine(url.render_as_string(hide_password=False))
                engines.append(engine)
                factories[role] = sessionmaker(engine)
            yield factories
        finally:
            for engine in engines:
                engine.dispose()


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


def _provider(sessions: Any, **over: Any) -> PostgresTrustedVerificationReadV1:
    arguments: dict[str, Any] = {**TIMEOUTS, **LIMITS}
    arguments.update(over)
    return PostgresTrustedVerificationReadV1(sessions, **arguments)


@pytest.fixture
def provider(native: dict[str, sessionmaker[Session]]) -> PostgresTrustedVerificationReadV1:
    return _provider(native["gpm_manager_app"])


def _between_the_statements(sessions: sessionmaker[Session], action: Callable[[Any], None]) -> list[str]:
    """Run ``action(driver_connection)`` once, right after the candidate statement."""
    fired: list[str] = []

    def after(connection: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if not fired and statement.startswith("SELECT state, original_envelope_raw"):
            fired.append(statement)
            action(connection.connection.dbapi_connection)

    event.listen(sessions.kw["bind"], "after_cursor_execute", after)
    return fired


def _scalar(owner: Engine, sql: str, **params: object) -> Any:
    with owner.connect() as connection:
        return connection.execute(text(sql), params).scalar_one()


def _row_version(owner: Engine, inbox_id: uuid.UUID) -> str:
    return _scalar(owner, "SELECT xmin::text || ':' || ctid::text FROM result_inbox WHERE id = :i", i=inbox_id)


# --- the snapshot over native grants -------------------------------------------------


def test_the_native_manager_reads_a_detached_snapshot_that_verifies_and_writes_nothing(
    owner: Engine, native: dict[str, Any], provider: PostgresTrustedVerificationReadV1
) -> None:
    stored = _candidate(owner)
    before = _row_version(owner, stored.inbox_id)

    taken = provider.read_verification_snapshot(stored.inbox_id)

    pool = native["gpm_manager_app"].kw["bind"].pool
    assert pool.checkedout() == 0
    assert (taken.inbox.inbox_id, taken.inbox.result_id) == (stored.inbox_id, stored.result_id)
    assert taken.inbox.original_envelope_raw == stored.raw
    assert taken.inbox.received_at == _scalar(
        owner, "SELECT received_at FROM result_inbox WHERE id = :i", i=stored.inbox_id
    )
    context = taken.context
    assert (str(context.job_id), str(context.attempt_id)) == (stored.seed.job_id, stored.attempt_id)
    assert (str(context.worker_id), str(context.listing_id)) == (stored.seed.worker_id, stored.seed.listing_id)
    assert taken.key.key_id == stored.key_id  # type: ignore[union-attr]
    result = read_and_verify_v1(provider, stored.inbox_id, **LIMITS)
    assert type(result) is VerifiedV1Receipt
    assert _row_version(owner, stored.inbox_id) == before


def test_the_context_is_the_one_the_row_is_bound_to_not_the_signed_claim(
    owner: Engine, provider: PostgresTrustedVerificationReadV1
) -> None:
    other = _candidate(owner)
    wrong = _candidate(owner, signed={"job_id": other.seed.job_id, "attempt_id": other.attempt_id})

    taken = provider.read_verification_snapshot(wrong.inbox_id)

    assert str(taken.context.job_id) == wrong.seed.job_id
    assert str(taken.context.worker_id) == wrong.seed.worker_id
    result = read_and_verify_v1(provider, wrong.inbox_id, **LIMITS)
    assert result.rejection_code is RejectionCodeV1.CONTEXT_MISMATCH
    assert type(read_and_verify_v1(provider, other.inbox_id, **LIMITS)) is VerifiedV1Receipt


def test_a_key_registered_to_another_worker_is_key_worker_mismatch(
    owner: Engine, provider: PostgresTrustedVerificationReadV1
) -> None:
    stored = _candidate(owner, key_owner="another worker")

    assert str(provider.read_verification_snapshot(stored.inbox_id).key.worker_id) != stored.seed.worker_id  # type: ignore[union-attr]
    result = read_and_verify_v1(provider, stored.inbox_id, **LIMITS)
    assert result.rejection_code is RejectionCodeV1.KEY_WORKER_MISMATCH


def test_a_retired_key_still_verifies_its_receipt(
    owner: Engine, provider: PostgresTrustedVerificationReadV1
) -> None:
    stored = _candidate(owner)
    with owner.begin() as connection:
        connection.execute(
            text("UPDATE worker_public_keys SET retired_at = clock_timestamp() WHERE key_id = :k"),
            {"k": stored.key_id},
        )

    assert provider.read_verification_snapshot(stored.inbox_id).key.retired_at is not None  # type: ignore[union-attr]
    assert type(read_and_verify_v1(provider, stored.inbox_id, **LIMITS)) is VerifiedV1Receipt


def test_a_key_id_with_no_row_is_definitively_absent(
    owner: Engine, provider: PostgresTrustedVerificationReadV1
) -> None:
    stored = _candidate(owner, register_key=False)

    assert provider.read_verification_snapshot(stored.inbox_id).key is KEY_ABSENT
    result = read_and_verify_v1(provider, stored.inbox_id, **LIMITS)
    assert result.rejection_code is RejectionCodeV1.UNKNOWN_KEY


# --- no snapshot ---------------------------------------------------------------------


def test_an_unreadable_key_registry_is_unavailable_and_never_absent(
    owner: Engine, provider: PostgresTrustedVerificationReadV1
) -> None:
    stored = _candidate(owner, register_key=False)
    with owner.begin() as connection:
        # Less than the approved matrix; the schema reset at teardown discards it.
        connection.execute(text("REVOKE SELECT (public_key_raw) ON worker_public_keys FROM gpm_manager_rw"))

    with pytest.raises(TrustedReadUnavailableV1) as caught:
        provider.read_verification_snapshot(stored.inbox_id)

    assert caught.value.uow_cleanup is Cleanup.CLEAN  # type: ignore[attr-defined]


@pytest.mark.parametrize("who", ["api", "owner"])
def test_only_the_native_manager_login_gets_a_snapshot(
    owner: Engine, native: dict[str, Any], who: str
) -> None:
    stored = _candidate(owner)
    sessions = native["gpm_api_app"] if who == "api" else sessionmaker(owner)

    with pytest.raises(TrustedReadUnavailableV1):
        _provider(sessions).read_verification_snapshot(stored.inbox_id)


def test_an_unknown_inbox_id_is_unavailable(
    owner: Engine, provider: PostgresTrustedVerificationReadV1
) -> None:
    _candidate(owner)
    with pytest.raises(TrustedReadUnavailableV1):
        provider.read_verification_snapshot(uuid.uuid4())


_SETTLE = (
    "UPDATE result_inbox SET state = 'REJECTED', rejection_code = 'INVALID_SIGNATURE', "
    "processed_at = clock_timestamp() WHERE id = :i"
)


def test_a_settled_candidate_is_unavailable(
    owner: Engine, provider: PostgresTrustedVerificationReadV1
) -> None:
    stored = _candidate(owner)
    with owner.begin() as connection:
        connection.execute(text(_SETTLE), {"i": stored.inbox_id})

    with pytest.raises(TrustedReadUnavailableV1):
        provider.read_verification_snapshot(stored.inbox_id)


def test_a_pending_row_without_result_id_is_not_handed_out(
    owner: Engine, provider: PostgresTrustedVerificationReadV1, caplog: pytest.LogCaptureFixture
) -> None:
    stored = _candidate(owner, inbox={"result": None})

    with caplog.at_level(logging.ERROR), pytest.raises(TrustedReadUnavailableV1):
        provider.read_verification_snapshot(stored.inbox_id)

    assert "trusted_read_invariant_break" in [record.getMessage() for record in caplog.records]


@pytest.mark.parametrize(
    ("over", "limits", "fault"),
    [
        ({"raw": b'{"not":"signed v1"}'}, {}, ParserDriftError),
        ({}, {"max_bytes": 16}, ParserDriftError),
    ],
    ids=["bytes-not-v1", "over-the-configured-size"],
)
def test_drift_of_the_retained_bytes_stays_a_verifier_fault(
    owner: Engine, native: dict[str, Any], over: dict[str, object], limits: dict[str, int], fault: type
) -> None:
    stored = _candidate(owner, inbox=over)
    provider = _provider(native["gpm_manager_app"], **limits)

    with pytest.raises(fault) as caught:
        provider.read_verification_snapshot(stored.inbox_id)

    assert not isinstance(caught.value, EvidenceIntegrityError)
    assert native["gpm_manager_app"].kw["bind"].pool.checkedout() == 0


# --- locks and concurrent change -----------------------------------------------------


def test_the_read_waits_for_no_row_lock_of_a_finalizer(
    owner: Engine, provider: PostgresTrustedVerificationReadV1
) -> None:
    stored = _candidate(owner)
    with owner.connect() as holder, holder.begin():
        for table, key in (("gpu_listings", stored.seed.listing_id), ("jobs", stored.seed.job_id), ("result_inbox", stored.inbox_id)):
            holder.execute(text(f"SELECT id FROM {table} WHERE id = :i FOR UPDATE"), {"i": key})

        assert provider.read_verification_snapshot(stored.inbox_id).inbox.inbox_id == stored.inbox_id


def test_a_candidate_settled_between_the_statements_fails_closed(
    owner: Engine, native: dict[str, Any]
) -> None:
    stored = _candidate(owner)

    def settle(_driver: Any) -> None:
        with owner.begin() as connection:
            connection.execute(text(_SETTLE), {"i": stored.inbox_id})

    fired = _between_the_statements(native["gpm_manager_app"], settle)

    with pytest.raises(TrustedReadUnavailableV1):
        _provider(native["gpm_manager_app"]).read_verification_snapshot(stored.inbox_id)

    assert len(fired) == 1


def test_a_key_registered_between_the_statements_is_in_the_snapshot(
    owner: Engine, native: dict[str, Any]
) -> None:
    stored = _candidate(owner, register_key=False)

    def register(_driver: Any) -> None:
        with owner.begin() as connection:
            _register_key(connection, stored.seed.worker_id, str(stored.key_id), stored.private)

    fired = _between_the_statements(native["gpm_manager_app"], register)

    taken = _provider(native["gpm_manager_app"]).read_verification_snapshot(stored.inbox_id)

    assert len(fired) == 1
    assert taken.key.key_id == stored.key_id  # type: ignore[union-attr]


def test_a_backend_lost_between_the_statements_is_unavailable_and_releases_the_connection(
    owner: Engine, native: dict[str, Any]
) -> None:
    stored = _candidate(owner)
    sessions = native["gpm_manager_app"]

    def kill(driver: Any) -> None:
        with owner.begin() as connection:
            assert connection.execute(
                text("SELECT pg_terminate_backend(:p, 5000)"), {"p": driver.info.backend_pid}
            ).scalar_one()

    fired = _between_the_statements(sessions, kill)
    provider = _provider(sessions)

    with pytest.raises(TrustedReadUnavailableV1):
        provider.read_verification_snapshot(stored.inbox_id)

    assert len(fired) == 1
    assert sessions.kw["bind"].pool.checkedout() == 0
    assert provider.read_verification_snapshot(stored.inbox_id).inbox.inbox_id == stored.inbox_id


def test_a_transaction_replaced_under_the_read_gives_no_snapshot(
    owner: Engine, native: dict[str, Any]
) -> None:
    stored = _candidate(owner)
    sessions = native["gpm_manager_app"]
    fired = _between_the_statements(sessions, lambda driver: driver.rollback())

    with pytest.raises(TrustedReadUnavailableV1) as caught:
        _provider(sessions).read_verification_snapshot(stored.inbox_id)

    assert len(fired) == 1
    assert caught.value.__context__ is None
    assert caught.value.uow_cleanup is Cleanup.CLEAN  # type: ignore[attr-defined]
    assert sessions.kw["bind"].pool.checkedout() == 0


def _fail(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("injected driver fault")


def test_a_rollback_fault_on_a_real_connection_gives_no_snapshot(
    owner: Engine, native: dict[str, Any]
) -> None:
    stored = _candidate(owner)
    sessions = native["gpm_manager_app"]
    broken: list[Any] = []

    def break_rollback(driver: Any) -> None:
        broken.append(driver)
        driver.rollback = _fail

    _between_the_statements(sessions, break_rollback)

    with pytest.raises((TrustedReadUnavailableV1, RuntimeError)) as caught:
        _provider(sessions).read_verification_snapshot(stored.inbox_id)

    assert caught.value.uow_cleanup is Cleanup.INVALIDATED  # type: ignore[union-attr]
    assert broken[0].closed
    assert sessions.kw["bind"].pool.checkedout() == 0


def test_a_native_read_attests_its_own_checkout(
    owner: Engine, native: dict[str, sessionmaker[Session]], provider: PostgresTrustedVerificationReadV1
) -> None:
    """#123 forwarding: one report per call, from the real pool check-in, with or without a snapshot."""
    stored = _candidate(owner)
    published: list[Any] = []

    provider.read_verification_snapshot(stored.inbox_id, report=published.append)
    with pytest.raises(TrustedReadUnavailableV1):
        provider.read_verification_snapshot(uuid.uuid4(), report=published.append)

    assert [report.disposition for report in published] == [CleanupDisposition.CLEAN] * 2
    assert all(CleanupEvidence.CHECKOUT_ENDED in report.evidence for report in published)
    assert native["gpm_manager_app"].kw["bind"].pool.checkedout() == 0
