"""D-CATALOG Provider readiness read port (``PostgresCatalogReadiness``) on the migrated schema, as the real API login.

The statement is TV3's, copied unchanged; what is proved here is the port around it on the real tables and the real
``gpm_api_app`` grants: the state mapping with real registrations and evidence, UNKNOWN for every fault and doubt, the
absence of locks, the page cap and a truthful ``evaluated_at``. The owner connection stands in for the Indexer, the
Manager and the hold setter. Skipped with the shared NOT_RUN reason when no disposable cluster is set.

Written, not verified: CI is the test run.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import time
from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker
from test_provider_registrations_postgres import (  # noqa: F401 - fixtures
    CHAIN,
    DEPLOYMENT,
    REGISTRY,
    Scene,
    api_engine,
    database,
    fence_sql,
    h,
    manager_engine,
    quarantine,
    registered,
    scene,
)
from test_rollout_readiness_postgres import logins, owner  # noqa: F401 - fixtures
from test_schema_constraints import add_worker

from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey
from gpu_marketplace.repositories.catalog_readiness import (
    MAX_WORKERS,
    READINESS_SQL,
    PostgresCatalogReadiness,
    Readiness,
    bound_micros,
)
from gpu_marketplace.repositories.unit_of_work import (
    API_IDENTITY,
    DependencyUnavailable,
    PostgresUnitOfWork,
    StatementRefused,
    TransactionOwnershipLost,
)

STREAM_KEY = DeploymentKey(CHAIN, REGISTRY, DEPLOYMENT)
BOUND = Decimal("60")


def make_reader(engine: Engine, *, statement_timeout_ms: int = 5000) -> PostgresCatalogReadiness:
    return PostgresCatalogReadiness(
        PostgresUnitOfWork(
            sessionmaker(engine),
            identity=API_IDENTITY,
            lock_timeout_ms=1000,
            statement_timeout_ms=statement_timeout_ms,
        )
    )


@pytest.fixture
def reader(api_engine: Engine) -> PostgresCatalogReadiness:
    return make_reader(api_engine)


def worker_of(scene: Scene) -> UUID:
    return UUID(scene.worker_id)


def hold(scene: Scene) -> None:
    """What the hold setter does: the Worker lock, then one compare-and-set."""
    with scene.owner.begin() as connection:
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"),
            {"w": scene.worker_id},
        )
        connection.execute(
            text(
                "UPDATE workers SET security_hold = true, security_hold_at = clock_timestamp(),"
                " security_hold_version = security_hold_version + 1 WHERE id = :w"
            ),
            {"w": scene.worker_id},
        )


def add_plain_worker(scene: Scene) -> UUID:
    with scene.owner.begin() as connection:
        _, worker = add_worker(connection)
    return UUID(worker)


def state_of(reader: PostgresCatalogReadiness, worker: UUID, bound: Decimal | int | None = BOUND) -> Readiness:
    return reader.read(STREAM_KEY, bound, [worker]).states[worker]


def database_clock(scene: Scene):  # noqa: ANN201
    with scene.owner.connect() as connection:
        return connection.execute(text("SELECT clock_timestamp()")).scalar_one()


# --- RD-01: the one READY ---------------------------------------------------------------------------------------------


def test_rd01_a_fresh_finalized_active_registration_is_ready_with_a_database_clock_instant(
    registered: Scene, reader: PostgresCatalogReadiness
) -> None:
    before = database_clock(registered)
    page = reader.read(STREAM_KEY, BOUND, [worker_of(registered)])
    after = database_clock(registered)
    assert page.states == {worker_of(registered): Readiness.READY}
    assert page.evaluated_at is not None and before <= page.evaluated_at <= after
    assert page.evaluated == {worker_of(registered)}


# --- RD-02: the state mapping on real rows ----------------------------------------------------------------------------


def test_rd02_an_unregistered_worker_is_not_ready_only_on_fresh_authoritative_evidence(
    registered: Scene, reader: PostgresCatalogReadiness
) -> None:
    other = add_plain_worker(registered)
    assert state_of(reader, other) is Readiness.NOT_READY  # fresh stream, no registration: authoritative absence
    time.sleep(0.05)
    assert state_of(reader, other, Decimal("0.01")) is Readiness.UNKNOWN  # unverified absence is not absence


def test_rd02_an_unknown_worker_id_is_unknown_and_has_no_instant(registered: Scene, reader: PostgresCatalogReadiness) -> None:
    ghost = uuid4()
    page = reader.read(STREAM_KEY, BOUND, [ghost])
    assert page.states == {ghost: Readiness.UNKNOWN} and page.evaluated_at is None and page.evaluated == frozenset()


def test_rd02_a_missing_row_and_an_evaluated_unknown_are_told_apart_on_one_page(
    registered: Scene, reader: PostgresCatalogReadiness
) -> None:
    ghost = uuid4()
    registered.prepare("UPDATE")  # an open action: evaluated, and UNKNOWN
    page = reader.read(STREAM_KEY, BOUND, [worker_of(registered), ghost])
    assert page.states == {worker_of(registered): Readiness.UNKNOWN, ghost: Readiness.UNKNOWN}
    assert page.evaluated == {worker_of(registered)}  # the ghost has no row, so it carries no instant
    assert page.evaluated_at is not None


def test_rd02_a_pending_change_is_unknown_and_a_finalized_deactivation_is_not_ready(
    registered: Scene, reader: PostgresCatalogReadiness
) -> None:
    worker = worker_of(registered)
    registered.prepare("DEACTIVATE")
    assert state_of(reader, worker) is Readiness.UNKNOWN  # any open action
    registered.apply()
    registered.verify()
    assert state_of(reader, worker) is Readiness.NOT_READY  # finalized inactive on fresh evidence
    time.sleep(0.05)
    assert state_of(reader, worker, Decimal("0.01")) is Readiness.UNKNOWN  # stale: inactive is not proof either
    registered.prepare("REACTIVATE")
    registered.apply()
    registered.verify()
    assert state_of(reader, worker) is Readiness.READY


def test_rd02_a_hold_is_not_ready_whatever_the_chain_says_and_is_not_distinguishable_from_inactive(
    registered: Scene, reader: PostgresCatalogReadiness
) -> None:
    worker = worker_of(registered)
    registered.prepare("UPDATE")  # a pending change does not hide the hold
    assert state_of(reader, worker) is Readiness.UNKNOWN
    hold(registered)
    held = reader.read(STREAM_KEY, BOUND, [worker])
    assert held.states == {worker: Readiness.NOT_READY}
    time.sleep(0.05)
    assert state_of(reader, worker, Decimal("0.01")) is Readiness.NOT_READY  # a hold needs no chain evidence
    assert set(vars(held)) == {"states", "evaluated_at", "evaluated"}  # no basis, no reason


def test_rd02_a_quarantined_stream_is_unknown_for_a_registration_and_a_hold_still_wins(
    registered: Scene, reader: PostgresCatalogReadiness
) -> None:
    other = add_plain_worker(registered)
    quarantine(registered)  # the Indexer's own path: stream fence first, then the guarded update
    assert state_of(reader, worker_of(registered)) is Readiness.UNKNOWN
    assert state_of(reader, other) is Readiness.UNKNOWN  # no fresh authority: no absence either
    hold(registered)
    assert state_of(reader, worker_of(registered)) is Readiness.NOT_READY


def test_rd02_a_checkpoint_ahead_of_the_evidence_is_unknown_until_verified(
    registered: Scene, reader: PostgresCatalogReadiness
) -> None:
    worker = worker_of(registered)
    with registered.owner.begin() as connection:
        registered.add_block(connection, registered.head + 1)
        registered.head += 1
        connection.execute(text(fence_sql(False))).scalar_one_or_none()  # a checkpoint advance holds the stream fence
        connection.execute(
            text("UPDATE indexer_checkpoints SET block_number = :n, block_hash = :h"),
            {"n": registered.head, "h": h(registered.head)},
        )
    assert state_of(reader, worker) is Readiness.UNKNOWN
    registered.verify()
    assert state_of(reader, worker) is Readiness.READY


def test_rd02_another_stream_or_no_deployment_finds_nothing(registered: Scene, reader: PostgresCatalogReadiness) -> None:
    worker = worker_of(registered)
    elsewhere = DeploymentKey(CHAIN, REGISTRY, h(0x51DE))
    unseen = reader.read(elsewhere, BOUND, [worker])
    assert unseen.states == {worker: Readiness.UNKNOWN}  # no checkpoint: evaluated, and doubtful
    assert unseen.evaluated == {worker} and unseen.evaluated_at is not None
    page = reader.read(None, BOUND, [worker])
    assert page.states == {worker: Readiness.UNKNOWN} and page.evaluated_at is None and not page.evaluated


# --- RD-03: the bound -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bound",
    [None, 0, -1, Decimal("0"), Decimal("-0.5"), 60.0, True, "60", Decimal("NaN"), Decimal("Infinity"),
     Decimal("0.0000001"), Decimal("1e300")],
)
def test_rd03_an_unusable_bound_makes_every_worker_unknown_without_an_instant(
    registered: Scene, reader: PostgresCatalogReadiness, bound: object
) -> None:
    other = add_plain_worker(registered)
    page = reader.read(STREAM_KEY, bound, [worker_of(registered), other])  # type: ignore[arg-type]
    assert set(page.states.values()) == {Readiness.UNKNOWN} and page.evaluated_at is None and not page.evaluated


def test_rd03_bound_micros_is_exact_and_fails_closed() -> None:
    assert bound_micros(60) == 60_000_000
    assert bound_micros(Decimal("0.000001")) == 1
    assert bound_micros(Decimal("1.5")) == 1_500_000
    for bad in (None, True, False, 0, -1, 1.5, "1", Decimal("NaN"), Decimal("Infinity"), Decimal("0.0000015"), 10**30):
        assert bound_micros(bad) is None


def test_rd03_a_sub_microsecond_part_is_refused_at_any_number_of_digits() -> None:
    # 29 significant digits: a 28-digit decimal context would round this to a whole number of seconds and accept it
    assert bound_micros(Decimal("10000000000000.000000000000001")) is None
    assert bound_micros(Decimal("1.0000001")) is None
    assert bound_micros(Decimal("1.0000000")) == 1_000_000  # trailing zeros are not a sub-microsecond part
    assert bound_micros(Decimal("1E+2")) == 100_000_000
    assert bound_micros(Decimal("0.000001")) == 1 and bound_micros(Decimal("0.0000009")) is None


def test_rd03_bound_micros_refuses_extreme_magnitudes_without_building_them() -> None:
    for bad in (Decimal("1E+999999999"), Decimal("1E-999999999"), Decimal("1E+14"), Decimal("9E+13")):
        assert bound_micros(bad) is None, bad.adjusted()
    # A coefficient past CPython's int-from-string digit limit stays exact and never raises.
    assert bound_micros(Decimal("1." + "0" * 5000)) == 1_000_000
    assert bound_micros(Decimal("1." + "0" * 5000 + "1")) is None
    largest = Decimal("86399999999999.999999")  # timedelta.max in seconds
    assert bound_micros(largest) == 86_399_999_999_999_999_999
    assert bound_micros(Decimal("86400000000000")) is None


def test_rd03_an_exact_decimal_boundary_survives_the_round_trip(registered: Scene, reader: PostgresCatalogReadiness) -> None:
    assert state_of(reader, worker_of(registered), Decimal("9007199254.740993")) is Readiness.READY  # 16 digits, exact


# --- RD-04: the page --------------------------------------------------------------------------------------------------


def test_rd04_a_full_page_is_one_answer_per_distinct_worker_in_request_order(
    registered: Scene, reader: PostgresCatalogReadiness
) -> None:
    ids = [worker_of(registered)] + [uuid4() for _ in range(MAX_WORKERS - 1)]
    page = reader.read(STREAM_KEY, BOUND, ids + [ids[0], ids[1]])  # duplicates collapse
    assert list(page.states) == ids
    assert page.states[ids[0]] is Readiness.READY
    assert all(page.states[worker] is Readiness.UNKNOWN for worker in ids[1:])
    assert page.evaluated_at is not None and page.evaluated == {ids[0]}


def test_rd04_an_over_large_page_is_all_unknown_and_the_statement_does_not_run(
    registered: Scene, reader: PostgresCatalogReadiness
) -> None:
    ids = [worker_of(registered)] + [uuid4() for _ in range(MAX_WORKERS)]
    page = reader.read(STREAM_KEY, BOUND, ids)
    assert len(page.states) == MAX_WORKERS + 1
    assert set(page.states.values()) == {Readiness.UNKNOWN} and page.evaluated_at is None and not page.evaluated


def test_rd04_an_empty_page_is_empty_and_a_bad_argument_is_a_programming_error(
    registered: Scene, reader: PostgresCatalogReadiness
) -> None:
    assert reader.read(STREAM_KEY, BOUND, []).states == {}
    for bad in ("not-a-uuid", str(uuid4()), 7, None):
        with pytest.raises(ChainValueError):
            reader.read(STREAM_KEY, BOUND, [bad])  # type: ignore[list-item]
    with pytest.raises(ChainValueError):
        reader.read(("chain", REGISTRY, DEPLOYMENT), BOUND, [uuid4()])  # type: ignore[arg-type]


# --- RD-05: faults give UNKNOWN, never a state, and the next page recovers --------------------------------------------


def test_rd05_a_revoked_evidence_column_is_unknown_without_an_instant_and_recovers(
    registered: Scene, reader: PostgresCatalogReadiness
) -> None:
    worker = worker_of(registered)
    with registered.owner.begin() as connection:
        connection.execute(text("REVOKE SELECT (quarantine_reason) ON indexer_checkpoints FROM gpm_api_rw"))
    try:
        page = reader.read(STREAM_KEY, BOUND, [worker])
        assert page.states == {worker: Readiness.UNKNOWN} and page.evaluated_at is None and not page.evaluated
    finally:
        with registered.owner.begin() as connection:
            connection.execute(text("GRANT SELECT (quarantine_reason) ON indexer_checkpoints TO gpm_api_rw"))
    assert state_of(reader, worker) is Readiness.READY


def test_rd05_a_blocked_statement_is_cut_by_the_statement_timeout_and_the_next_page_recovers(
    registered: Scene, api_engine: Engine
) -> None:
    worker = worker_of(registered)
    quick = make_reader(api_engine, statement_timeout_ms=50)
    with registered.owner.connect() as holder:
        with holder.begin():
            holder.execute(text("LOCK TABLE workers IN ACCESS EXCLUSIVE MODE"))
            started = time.monotonic()
            page = quick.read(STREAM_KEY, BOUND, [worker])
            assert time.monotonic() - started < 3
    assert page.states == {worker: Readiness.UNKNOWN} and page.evaluated_at is None and not page.evaluated
    assert state_of(make_reader(api_engine), worker) is Readiness.READY


def test_rd05_a_terminated_backend_is_unknown_and_the_next_page_recovers(
    registered: Scene, api_engine: Engine
) -> None:
    worker = worker_of(registered)
    reader = make_reader(api_engine)
    assert state_of(reader, worker) is Readiness.READY
    with registered.owner.begin() as connection:
        connection.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE usename = 'gpm_api_app' AND pid <> pg_backend_pid()"
            )
        )
    first = reader.read(STREAM_KEY, BOUND, [worker])
    assert first.states[worker] in (Readiness.UNKNOWN, Readiness.READY)  # the pool may hand out a fresh connection
    assert state_of(reader, worker) is Readiness.READY


# --- RD-06: no lock, read only ----------------------------------------------------------------------------------------


def test_rd06_the_read_neither_waits_for_nor_takes_locks(registered: Scene, reader: PostgresCatalogReadiness) -> None:
    worker = worker_of(registered)
    with registered.owner.connect() as holder:
        with holder.begin():
            holder.execute(text("SELECT id FROM workers FOR UPDATE"))
            holder.execute(text("SELECT id FROM provider_registrations FOR UPDATE"))
            holder.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('gpm:stream:registry', 0))"))
            started = time.monotonic()
            assert state_of(reader, worker) is Readiness.READY
            assert time.monotonic() - started < 3
            assert (
                holder.execute(text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted")).scalar_one()
                == 1
            )  # only the holder's own


def test_rd06_the_login_cannot_write_what_it_reads(registered: Scene, api_engine: Engine) -> None:
    with api_engine.connect() as connection:
        for statement in (
            "UPDATE provider_registrations SET chain_active = false",
            "UPDATE indexer_stream_verifications SET verified_generation = 0",
            "DELETE FROM provider_registrations",
        ):
            with pytest.raises(Exception, match="permission denied"):
                connection.execute(text(statement))
            connection.rollback()


# --- RD-07: the boundary of the predicate, pinned with a frozen clock ----------------------------------------------------

FROZEN_SQL = READINESS_SQL.replace("clock_timestamp()", "CAST(:now AS timestamptz)")


def frozen_state(scene: Scene, now, bound: Decimal = BOUND) -> Readiness:  # noqa: ANN001
    """The production statement with its one clock read replaced by a parameter, run as the owner (a test device)."""
    with scene.owner.connect() as connection:
        row = connection.execute(
            text(FROZEN_SQL),
            {
                "chain_id": CHAIN,
                "contract": REGISTRY,
                "deployment_id": DEPLOYMENT,
                "bound_seconds": bound,
                "worker_ids": [worker_of(scene)],
                "now": now,
            },
        ).one()
    return Readiness(row.state)


def test_rd07_the_frozen_statement_is_the_production_statement_with_one_clock_read() -> None:
    assert READINESS_SQL.count("clock_timestamp()") == 1 and FROZEN_SQL.count(":now") == 1
    assert "clock_timestamp" not in FROZEN_SQL


def test_rd07_age_below_the_bound_is_ready_at_the_bound_it_is_not_and_in_the_future_it_is_not(registered: Scene) -> None:
    with registered.owner.connect() as connection:
        verified_at = connection.execute(text("SELECT verified_at FROM indexer_stream_verifications")).scalar_one()
    bound = timedelta(seconds=60)
    one = timedelta(microseconds=1)
    assert frozen_state(registered, verified_at + bound - one) is Readiness.READY  # age < bound
    assert frozen_state(registered, verified_at + bound) is Readiness.UNKNOWN  # age == bound: the strict comparison
    assert frozen_state(registered, verified_at + bound + one) is Readiness.UNKNOWN
    assert frozen_state(registered, verified_at) is Readiness.READY  # age 0, verified_at <= now
    assert frozen_state(registered, verified_at - one) is Readiness.UNKNOWN  # verified_at in the future


def test_rd07_an_unfinalized_first_activation_is_unknown_even_with_fresh_evidence(
    scene: Scene, reader: PostgresCatalogReadiness
) -> None:
    scene.register()  # chain_version 0 and a pending action: a first activation that is not finalized
    scene.verify()
    assert state_of(reader, worker_of(scene)) is Readiness.UNKNOWN


# --- RD-08: what the statement takes and how many statements a page costs ------------------------------------------------


def test_rd08_the_statement_takes_only_access_share_locks(registered: Scene, api_engine: Engine) -> None:
    unit = PostgresUnitOfWork(
        sessionmaker(api_engine), identity=API_IDENTITY, lock_timeout_ms=1000, statement_timeout_ms=5000
    )
    parameters = {
        "chain_id": CHAIN,
        "contract": REGISTRY,
        "deployment_id": DEPLOYMENT,
        "bound_seconds": BOUND,
        "worker_ids": [worker_of(registered)],
    }

    def body(tx):  # noqa: ANN001, ANN202
        assert tx.execute(text(READINESS_SQL), parameters).all()
        return tx.execute(
            text(
                "SELECT locktype, mode FROM pg_locks WHERE pid = pg_backend_pid()"
                " AND locktype IN ('relation', 'tuple', 'page', 'advisory', 'transactionid', 'object')"
            )
        ).all()

    held = unit.read(body)
    assert {row.mode for row in held} == {"AccessShareLock"}
    assert {row.locktype for row in held} == {"relation"}  # no row, advisory or transaction-id lock


def test_rd08_a_page_of_101_is_one_readiness_statement_in_a_read_only_transaction(
    registered: Scene, api_engine: Engine
) -> None:
    statements: list[str] = []

    def record(connection, cursor, statement, parameters, context, executemany):  # noqa: ANN001, ANN202
        statements.append(statement)

    event.listen(api_engine, "before_cursor_execute", record)
    try:
        page = make_reader(api_engine).read(
            STREAM_KEY, BOUND, [worker_of(registered)] + [uuid4() for _ in range(MAX_WORKERS - 1)]
        )
    finally:
        event.remove(api_engine, "before_cursor_execute", record)
    assert page.states[worker_of(registered)] is Readiness.READY
    assert sum("provider_registrations" in statement for statement in statements) == 1  # no per-Worker query
    assert any("transaction_read_only" in statement for statement in statements)


# --- RD-09: a fault after the read is ancillary too ----------------------------------------------------------------------


class _Failing(PostgresUnitOfWork):
    def __init__(self, error: BaseException) -> None:
        super().__init__(lambda: None, identity=API_IDENTITY, lock_timeout_ms=1, statement_timeout_ms=1)  # type: ignore[arg-type]
        self._error = error

    def read(self, work, *, report=None):  # noqa: ANN001, ANN201
        raise self._error


@pytest.mark.parametrize(
    "error",
    [DependencyUnavailable(), StatementRefused(), RuntimeError("release failed"), TransactionOwnershipLost(object())],
    ids=["unavailable", "refused", "release", "ownership"],
)
def test_rd09_any_fault_of_the_read_is_unknown_without_an_instant_and_programming_errors_still_raise(
    error: BaseException,
) -> None:
    worker = uuid4()
    page = PostgresCatalogReadiness(_Failing(error)).read(STREAM_KEY, BOUND, [worker])
    assert page.states == {worker: Readiness.UNKNOWN} and page.evaluated_at is None and not page.evaluated
    with pytest.raises(ChainValueError):
        PostgresCatalogReadiness(_Failing(error)).read(STREAM_KEY, BOUND, ["not-a-uuid"])  # type: ignore[list-item]
