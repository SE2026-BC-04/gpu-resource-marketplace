from datetime import UTC, datetime
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.repositories.worker_reputation import WorkerReputationRecord
from gpu_marketplace.repositories.worker_reputation import WorkerReputationUnavailable
from gpu_marketplace.workers import WorkerReputationDTO, create_worker_reputation_router


class Reader:
    def __init__(self, record: WorkerReputationRecord | None) -> None:
        self.record = record

    def get(self, worker_id):
        return self.record


def client_for(record: WorkerReputationRecord | None) -> TestClient:
    app = FastAPI()
    app.include_router(
        create_worker_reputation_router(
            reader=Reader(record),  # type: ignore[arg-type]
            principal_dependency=lambda: AuthenticatedPrincipal(user_id=uuid4(), role="CLIENT"),
        )
    )
    return TestClient(app)


def test_reputation_projection_formats_decimal_ratio_and_utc_timestamp() -> None:
    dto = WorkerReputationDTO.from_record(
        WorkerReputationRecord(
            worker_id=uuid4(),
            successful_jobs=7,
            worker_fault_jobs=3,
            updated_at=datetime(2026, 11, 2, 1, 2, 3, tzinfo=UTC),
        )
    )

    assert dto.success_rate == "0.7000"
    assert isinstance(dto.success_rate, str)
    assert dto.model_dump(mode="json")["updated_at"] == "2026-11-02T01:02:03.000000Z"


def test_reputation_projection_returns_null_for_zero_denominator() -> None:
    dto = WorkerReputationDTO.from_record(
        WorkerReputationRecord(
            worker_id=uuid4(),
            successful_jobs=0,
            worker_fault_jobs=0,
            updated_at=datetime(2026, 11, 2, 1, 2, 3, tzinfo=UTC),
        )
    )

    assert dto.success_rate is None


def test_reputation_route_returns_private_projection_and_rejects_mutation() -> None:
    worker_id = uuid4()
    record = WorkerReputationRecord(
        worker_id=worker_id,
        successful_jobs=7,
        worker_fault_jobs=3,
        updated_at=datetime(2026, 11, 2, 1, 2, 3, tzinfo=UTC),
    )
    with client_for(record) as client:
        response = client.get(f"/api/v1/workers/{worker_id}/reputation")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json()["success_rate"] == "0.7000"

        mutation = client.patch(f"/api/v1/workers/{worker_id}/reputation", json={"successful_jobs": 0})
        assert mutation.status_code == 405
        assert mutation.headers["Cache-Control"] == "no-store"
        assert mutation.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


def test_reputation_route_hides_unprovisioned_and_unknown_workers() -> None:
    worker_id = uuid4()
    with client_for(None) as client:
        unknown = client.get(f"/api/v1/workers/{worker_id}/reputation")
        assert unknown.status_code == 404
        assert unknown.headers["Cache-Control"] == "no-store"
        assert unknown.json()["error"]["code"] == "WORKER_NOT_FOUND"

    app = FastAPI()

    class MissingAggregateReader:
        def get(self, worker_id):
            raise WorkerReputationUnavailable()

    app.include_router(
        create_worker_reputation_router(
            reader=MissingAggregateReader(),  # type: ignore[arg-type]
            principal_dependency=lambda: AuthenticatedPrincipal(user_id=uuid4(), role="WORKER"),
        )
    )
    with TestClient(app) as client:
        unavailable = client.get(f"/api/v1/workers/{worker_id}/reputation")
        assert unavailable.status_code == 503
        assert unavailable.headers["Cache-Control"] == "no-store"
        assert unavailable.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
