"""D-LIST API/service contract; PostgreSQL lock/trigger races are TV2 DL tests."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gpu_marketplace.listings.commercial_request import FundedPriceChange
from gpu_marketplace.listings.cursors import ListingCursorCodec
from gpu_marketplace.listings.errors import ListingDependencyUnavailable
from gpu_marketplace.listings.models import FundedPrice
from gpu_marketplace.listings.router import create_listing_router
from gpu_marketplace.listings.service import ListingService

from .fakes import Store


@pytest.fixture
def env():
    store = Store()
    service = ListingService(
        store.open,
        ListingCursorCodec(b"test-only-cursor-key-not-a-secret"),
        funded_token_cap_base_units="1000",
    )
    app = FastAPI()
    app.include_router(create_listing_router(service=service, principal_dependency=lambda: store.actor))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield SimpleNamespace(store=store, service=service, client=client)


def path(env, listing_id=None):
    return f"/api/v1/gpu-listings/{listing_id or env.store.l1.id}/funded-price"


def change(price="7", version="1"):
    return {"expected_listing_version": version, "price_per_gpu_second_base_units": price}


def test_owner_reads_authoritative_price_without_cap_or_write(env):
    env.service._funded_token_cap_base_units = None
    before = (env.store.commits, len(env.store.audit_events))
    response = env.client.get(path(env))
    assert response.status_code == 200
    assert response.json() == {"price_per_gpu_second_base_units": None, "listing_version": "1", "price_version": "1"}
    assert (env.store.commits, len(env.store.audit_events)) == before
    assert not any(event[0] == "lock" for event in env.store.events)


def test_owner_read_preserves_large_decimal_precision(env):
    exact_price = 2**80 + 17
    exact_version = 2**53 + 19
    env.store.funded_prices[env.store.l1.id] = FundedPrice(exact_price, exact_version, exact_version)
    response = env.client.get(path(env))
    assert response.status_code == 200
    assert response.json() == {
        "price_per_gpu_second_base_units": str(exact_price),
        "listing_version": str(exact_version),
        "price_version": str(exact_version),
    }


def test_owner_read_after_set_and_clear_and_safe_refusals(env):
    assert env.client.patch(path(env), json=change()).status_code == 200
    assert env.client.get(path(env)).json() == {"price_per_gpu_second_base_units": "7", "listing_version": "2", "price_version": "2"}
    env.store.actor = env.store.w2
    foreign = env.client.get(path(env))
    missing = env.client.get(path(env, "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"))
    assert (foreign.status_code, foreign.json()["error"]["code"]) == (404, "LISTING_NOT_FOUND")
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "LISTING_NOT_FOUND")
    env.store.actor = env.store.client
    assert env.client.get(path(env)).status_code == 403
    env.store.actor = env.store.w1
    assert env.client.patch(path(env), json=change(None, "2")).status_code == 200
    assert env.client.get(path(env)).json() == {"price_per_gpu_second_base_units": None, "listing_version": "3", "price_version": "3"}


def test_worker_sets_noops_and_clears_exact_decimal_price(env):
    original = env.store.records[env.store.l1.id]
    result = env.client.patch(path(env), json=change()).json()
    assert result == {"price_per_gpu_second_base_units": "7", "listing_version": "2", "price_version": "2"}
    assert env.store.funded_prices[original.id] == FundedPrice(7, 2, 2)
    assert env.store.records[original.id] == original  # mock price and capacity unchanged
    assert len(env.store.audit_events) == 1
    same = env.client.patch(path(env), json=change("7", "2"))
    assert same.status_code == 200
    assert same.json() == result
    assert len(env.store.audit_events) == 1
    cleared = env.client.patch(path(env), json=change(None, "2"))
    assert cleared.status_code == 200
    assert cleared.json() == {"price_per_gpu_second_base_units": None, "listing_version": "3", "price_version": "3"}


def test_stale_precondition_rejects_even_equal_price_and_keeps_state(env):
    assert env.client.patch(path(env), json=change()).status_code == 200
    before = env.store.funded_prices[env.store.l1.id]
    response = env.client.patch(path(env), json=change("7", "1"))
    assert (response.status_code, response.json()["error"]["code"]) == (409, "STALE_LISTING_VERSION")
    assert env.store.funded_prices[env.store.l1.id] == before


def test_owner_and_role_are_enforced_before_mutation(env):
    env.store.actor = env.store.w2
    other = env.client.patch(path(env), json=change())
    missing = env.client.patch(path(env, "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"), json=change())
    assert (other.status_code, other.json()["error"]["code"]) == (404, "LISTING_NOT_FOUND")
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "LISTING_NOT_FOUND")
    env.store.actor = env.store.client
    forbidden = env.client.patch(path(env), json=change())
    assert (forbidden.status_code, forbidden.json()["error"]["code"]) == (403, "FORBIDDEN")
    assert env.store.funded_prices[env.store.l1.id] == FundedPrice(None, 1, 1)


@pytest.mark.parametrize("payload,code,status", [
    ({"expected_listing_version": "01", "price_per_gpu_second_base_units": "7"}, "VALIDATION_ERROR", 422),
    ({"expected_listing_version": 1, "price_per_gpu_second_base_units": "7"}, "VALIDATION_ERROR", 422),
    ({"expected_listing_version": "1", "price_per_gpu_second_base_units": 7}, "VALIDATION_ERROR", 422),
    ({"expected_listing_version": "1", "price_per_gpu_second_base_units": "7.0"}, "VALIDATION_ERROR", 422),
    ({"expected_listing_version": "1", "price_per_gpu_second_base_units": "1001"}, "VALIDATION_ERROR", 422),
    ({"expected_listing_version": "1"}, "VALIDATION_ERROR", 422),
    ({"expected_listing_version": "1", "price_per_gpu_second_base_units": "7", "worker_id": "bad"}, "VALIDATION_ERROR", 422),
])
def test_invalid_body_or_over_cap_refuses_without_write(env, payload, code, status):
    response = env.client.patch(path(env), json=payload)
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert response.headers["X-Request-ID"] == response.json()["error"]["request_id"]
    assert env.store.funded_prices[env.store.l1.id] == FundedPrice(None, 1, 1)


def test_version_exhaustion_and_missing_trusted_cap_fail_safely(env):
    env.store.funded_prices[env.store.l1.id] = FundedPrice(None, 2**63 - 1, 1)
    response = env.client.patch(path(env), json=change("7", str(2**63 - 1)))
    assert (response.status_code, response.json()["error"]["code"]) == (409, "LISTING_VERSION_EXHAUSTED")
    assert env.store.funded_prices[env.store.l1.id].price_per_gpu_second_base_units is None
    env.store.funded_prices[env.store.l1.id] = FundedPrice(None, 1, 1)
    unavailable = ListingService(
        env.store.open, ListingCursorCodec(b"test-only-cursor-key-not-a-secret")
    )
    with pytest.raises(ListingDependencyUnavailable):
        unavailable.set_funded_price(
            env.store.w1, env.store.l1.id, FundedPriceChange.model_validate(change())
        )
    assert env.store.funded_prices[env.store.l1.id] == FundedPrice(None, 1, 1)


def test_missing_config_and_unknown_commit_have_safe_503_with_no_claimed_price(env):
    env.service._funded_token_cap_base_units = None  # simulate unavailable trusted manifest input
    missing = env.client.patch(path(env), json=change())
    assert (missing.status_code, missing.json()["error"]["code"]) == (503, "DEPENDENCY_UNAVAILABLE")
    env.service._funded_token_cap_base_units = "1000"
    env.store.fail_commit = ListingDependencyUnavailable()
    unknown = env.client.patch(path(env), json=change())
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (503, "DEPENDENCY_UNAVAILABLE")
    assert env.store.funded_prices[env.store.l1.id] == FundedPrice(None, 1, 1)

@pytest.mark.parametrize("price", [None, "7"])
def test_missing_manifest_cap_blocks_clear_and_noop(env, price):
    assert env.client.patch(path(env), json=change()).status_code == 200
    before = (env.store.commits, env.store.funded_prices[env.store.l1.id])
    env.service._funded_token_cap_base_units = None
    response = env.client.patch(path(env), json=change(price, "2"))
    assert response.status_code == 503
    assert (env.store.commits, env.store.funded_prices[env.store.l1.id]) == before
