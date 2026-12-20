from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gpu_marketplace.listings.cursors import ListingCursorCodec
from gpu_marketplace.listings.router import create_listing_router
from gpu_marketplace.listings.service import ListingService
from listings.fakes import Store


def test_list_and_detail_only_show_time_for_evaluated_worker():
    store = Store()
    instant = datetime(2026, 1, 1, tzinfo=UTC)
    evaluated = {store.l1.worker.id}
    calls = []

    def reader(ids):
        calls.append(ids)
        return SimpleNamespace(states={worker: "READY" for worker in ids}, evaluated=evaluated, evaluated_at=instant)

    app = FastAPI()
    app.include_router(create_listing_router(
        service=ListingService(store.open, ListingCursorCodec(b"test-only-cursor-key-not-a-secret")),
        principal_dependency=lambda: store.actor, readiness_reader=reader,
    ))
    with TestClient(app) as client:
        detail = client.get(f"/api/v1/gpu-listings/{store.l1.id}")
        page = client.get("/api/v1/gpu-listings")
    assert detail.status_code == page.status_code == 200
    catalog = detail.json()["funded_catalog"]
    assert catalog["provider_readiness"] == "READY"
    assert catalog["readiness_evaluated_at"] == "2026-01-01T00:00:00.000000Z"
    assert "basis" not in catalog
    assert any(row["funded_catalog"] == catalog for row in page.json()["items"])
    assert len(calls) == 2


def test_missing_evaluated_row_does_not_leak_ready_or_time():
    store = Store()
    app = FastAPI()
    app.include_router(create_listing_router(
        service=ListingService(store.open, ListingCursorCodec(b"test-only-cursor-key-not-a-secret")),
        principal_dependency=lambda: store.actor,
        readiness_reader=lambda ids: SimpleNamespace(states={ids[0]: "READY"}, evaluated={uuid4()}, evaluated_at=datetime.now(UTC)),
    ))
    with TestClient(app) as client:
        response = client.get(f"/api/v1/gpu-listings/{store.l1.id}")
    assert response.status_code == 200
    assert response.json()["funded_catalog"]["provider_readiness"] == "UNKNOWN"
    assert response.json()["funded_catalog"]["readiness_evaluated_at"] is None


def test_ancillary_cleanup_exception_keeps_listing_list_and_detail_available():
    store = Store()
    app = FastAPI()

    def failed_reader(ids):
        raise RuntimeError("internal cleanup detail")

    app.include_router(create_listing_router(
        service=ListingService(store.open, ListingCursorCodec(b"test-only-cursor-key-not-a-secret")),
        principal_dependency=lambda: store.actor, readiness_reader=failed_reader,
    ))
    with TestClient(app, raise_server_exceptions=False) as client:
        detail = client.get(f"/api/v1/gpu-listings/{store.l1.id}")
        page = client.get("/api/v1/gpu-listings")
    assert detail.status_code == page.status_code == 200
    assert "internal cleanup detail" not in detail.text + page.text
    assert detail.json()["funded_catalog"]["provider_readiness"] == "UNKNOWN"
    assert detail.json()["funded_catalog"]["readiness_evaluated_at"] is None
    assert all(item["funded_catalog"]["provider_readiness"] == "UNKNOWN" for item in page.json()["items"])
