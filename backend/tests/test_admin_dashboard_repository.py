from __future__ import annotations

from collections.abc import Mapping

import pytest
from sqlalchemy import text

from gpu_marketplace.repositories import admin_dashboard
from gpu_marketplace.repositories.admin_dashboard import (
    AdminDashboardAvailableCounts,
    AdminDashboardReadUnavailable,
    PostgresAdminDashboardReader,
)
from phase2_pg_support import Graph, insert_attempt, insert_inbox, insert_signed, new_id, seed_phase1
from test_dispute_schema_postgres import file_dispute
from test_schema_constraints import add_job, add_listing, add_user, add_worker
from test_trusted_verification_read_postgres import native, owner  # noqa: F401


class _Result:
    def __init__(self, row: Mapping[str, object]) -> None:
        self._row = row

    def mappings(self) -> _Result:
        return self

    def one(self) -> Mapping[str, object]:
        return self._row


class _Transaction:
    def __init__(self, row: Mapping[str, object]) -> None:
        self.row = row
        self.statements: list[object] = []

    def execute(self, statement: object, parameters: object = None) -> _Result:
        self.statements.append(statement)
        assert parameters is None
        return _Result(self.row)


class _UnitOfWork:
    def __init__(self, transaction: _Transaction) -> None:
        self.transaction = transaction
        self.read_calls = 0
        self.report: object | None = None

    def read(self, work, *, report=None):
        self.read_calls += 1
        self.report = report
        return work(self.transaction)


def _reader(transaction: _Transaction, monkeypatch: pytest.MonkeyPatch) -> tuple[PostgresAdminDashboardReader, _UnitOfWork]:
    unit = _UnitOfWork(transaction)

    def create_unit(sessions, *, identity, lock_timeout_ms, statement_timeout_ms):
        assert callable(sessions)
        assert identity == admin_dashboard.API_IDENTITY
        assert lock_timeout_ms == 500
        assert statement_timeout_ms == 5000
        return unit

    monkeypatch.setattr(admin_dashboard, "PostgresUnitOfWork", create_unit)
    return (
        PostgresAdminDashboardReader(lambda: None, lock_timeout_ms=500, statement_timeout_ms=5000),
        unit,
    )


def _row(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "worker_count": 147,
        "listing_count": 600,
        "queued_jobs": 30,
        "running_jobs": 8,
        "completed_jobs": 12000,
        "failed_jobs": 3,
        "open_disputes": 1,
    }
    values.update(overrides)
    return values


def test_available_admin_counts_use_one_uow_operation_and_one_aggregate_statement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transaction = _Transaction(_row())
    reader, unit = _reader(transaction, monkeypatch)
    report = object()

    counts = reader.read_available_counts(report=report)

    assert counts == AdminDashboardAvailableCounts(147, 600, 30, 8, 12000, 3, 1)
    assert unit.read_calls == 1
    assert unit.report is report
    assert len(transaction.statements) == 1
    sql = str(transaction.statements[0]).lower()
    assert not sql.rstrip().endswith(";")
    assert all(alias in sql for alias in (
        "worker_count", "listing_count", "queued_jobs", "running_jobs", "completed_jobs", "failed_jobs",
        "open_disputes"
    ))
    assert all(table in sql for table in ("workers", "gpu_listings", "jobs"))
    assert "disputes" in sql
    assert not any(secret in sql for secret in (
        "signed_results", "result_inbox", "simulation_references",
        "payload_jcs_raw", "signature_raw", "original_envelope_raw", "expected_digest"
    ))


@pytest.mark.parametrize(
    "overrides",
    [
        {"worker_count": None},
        {"queued_jobs": -1},
        {"failed_jobs": True},
        {"open_disputes": None},
        {"extra_count": 7},
    ],
)
def test_unavailable_or_malformed_admin_count_never_becomes_zero(
    overrides: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    reader, _ = _reader(_Transaction(_row(**overrides)), monkeypatch)

    with pytest.raises(AdminDashboardReadUnavailable):
        reader.read_available_counts()


def test_missing_admin_count_is_not_defaulted_to_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    row = _row()
    del row["failed_jobs"]
    reader, _ = _reader(_Transaction(row), monkeypatch)

    with pytest.raises(AdminDashboardReadUnavailable):
        reader.read_available_counts()


def test_native_api_login_reads_available_aggregates_from_a_disposable_database(native, owner) -> None:
    reader = PostgresAdminDashboardReader(
        native["gpm_api_app"], lock_timeout_ms=500, statement_timeout_ms=5000
    )
    assert reader.read_available_counts() == AdminDashboardAvailableCounts(0, 0, 0, 0, 0, 0, 0)

    with owner.begin() as connection:
        _worker_user, worker_id = add_worker(connection)
        listing_id = add_listing(connection, worker_id)
        client_id = add_user(connection, "CLIENT")
        add_job(connection, client_id, listing_id, worker_id)
        seed = seed_phase1(connection, status="COMPLETED")
        attempt_id = insert_attempt(connection, seed.job_id)
        result_id = new_id()
        inbox_id = insert_inbox(connection, seed.job_id, attempt_id, result=result_id)
        insert_signed(connection, seed, attempt_id, result=result_id)
        file_dispute(connection, Graph(seed, attempt_id, "", "", inbox_id, result_id))

    counts = reader.read_available_counts()

    assert counts == AdminDashboardAvailableCounts(2, 2, 1, 0, 1, 0, 1)
    assert native["gpm_api_app"].kw["bind"].pool.checkedout() == 0


def test_native_api_role_confirms_missing_dashboard_sources_are_not_readable(native, owner) -> None:
    with native["gpm_api_app"]() as session:
        (
            current_user,
            login,
            signed_job_id,
            inbox_state,
            dispute_status,
            dispute_reason,
            dispute_retry,
            disputes_exist,
        ) = session.execute(
            text(
                "SELECT current_user, session_user, "
                "has_column_privilege(current_user, 'public.signed_results', 'job_id', 'SELECT'), "
                "has_column_privilege(current_user, 'public.result_inbox', 'state', 'SELECT'), "
                "has_column_privilege(current_user, 'public.disputes', 'status', 'SELECT'), "
                "has_column_privilege(current_user, 'public.disputes', 'reason', 'SELECT'), "
                "has_column_privilege(current_user, 'public.disputes', 'next_retry_at', 'SELECT'), "
                "to_regclass('public.disputes') IS NOT NULL"
            )
        ).one()

    assert (current_user, login) == ("gpm_api_app", "gpm_api_app")
    assert (
        signed_job_id,
        inbox_state,
        dispute_status,
        dispute_reason,
        dispute_retry,
        disputes_exist,
    ) == (False, False, True, True, False, True)
    with owner.connect() as connection:
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert version == "0016_dispute_schema"
