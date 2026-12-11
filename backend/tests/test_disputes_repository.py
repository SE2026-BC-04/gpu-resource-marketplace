from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.repositories import disputes
from gpu_marketplace.repositories.disputes import DisputeReadRecord, PostgresDisputeReader


class _Result:
    def __init__(self, row: dict[str, object]) -> None:
        self._row = row

    def mappings(self) -> _Result:
        return self

    def one_or_none(self) -> dict[str, object]:
        return self._row


class _Transaction:
    def __init__(self, row: dict[str, object]) -> None:
        self.row = row
        self.statements: list[tuple[object, object]] = []

    def execute(self, statement: object, parameters: object) -> _Result:
        self.statements.append((statement, parameters))
        return _Result(self.row)


class _UnitOfWork:
    def __init__(self, transaction: _Transaction) -> None:
        self.transaction = transaction
        self.report: object | None = None

    def read(self, work, *, report: UowCleanupReportSink | None = None):
        self.report = report
        return work(self.transaction)


def test_dispute_read_uses_one_scoped_projection_and_forwards_its_cleanup_sink(monkeypatch) -> None:
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)
    dispute_id, job_id = uuid4(), uuid4()
    transaction = _Transaction(
        {
            "id": dispute_id,
            "job_id": job_id,
            "status": "OPEN",
            "decision": None,
            "reason": None,
            "filed_at": now,
            "resolved_at": None,
            "decision_reason": None,
        }
    )
    unit = _UnitOfWork(transaction)

    def create_unit(sessions, *, identity, lock_timeout_ms, statement_timeout_ms):
        assert callable(sessions)
        assert identity == disputes.API_IDENTITY
        assert (lock_timeout_ms, statement_timeout_ms) == (250, 3000)
        return unit

    monkeypatch.setattr(disputes, "PostgresUnitOfWork", create_unit)
    reader = PostgresDisputeReader(lambda: None, lock_timeout_ms=250, statement_timeout_ms=3000)
    principal = AuthenticatedPrincipal(uuid4(), "WORKER")
    report = object()

    record = reader.read_visible(job_id=job_id, principal=principal, report=report)

    assert record == DisputeReadRecord(
        id=dispute_id,
        job_id=job_id,
        status="OPEN",
        decision=None,
        reason=None,
        filed_at=now,
        resolved_at=None,
        decision_reason=None,
    )
    assert unit.report is report
    assert len(transaction.statements) == 1
    statement, parameters = transaction.statements[0]
    sql = str(statement).lower()
    assert "from public.disputes as d" in sql
    assert "j.client_id = :principal_id" in sql
    assert "w.user_id = :principal_id" in sql
    assert "case when :role = 'worker' then null else d.reason end" in sql
    assert "case when :role = 'worker' then null else d.decision_reason end" in sql
    assert not any(secret in sql for secret in (
        "signed_result_id", "client_id,", "original_envelope_raw", "simulation_references", "public.worker_public_keys"
    ))
    assert parameters == {
        "job_id": job_id,
        "principal_id": principal.user_id,
        "role": "WORKER",
    }
