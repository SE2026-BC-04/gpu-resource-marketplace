"""Inert D-LIST composition contract."""
import json
import hashlib
from dataclasses import replace
import rfc8785
import pytest
from pathlib import Path
from fastapi import APIRouter
from sqlalchemy.orm import sessionmaker
import gpu_marketplace.api.app as api_app
import gpu_marketplace.api.__main__ as api_main
from gpu_marketplace.api.deployment_context import FundedPriceAuthorization, ValidatedDeploymentContext
from gpu_marketplace.common.a_rpc_chain_verifier import _thaw
from gpu_marketplace.common.a_rpc_manifest import ManifestPurpose, ManifestValidationResult, load_and_validate_manifest_json
from gpu_marketplace.common.config import Settings

FIXTURE = Path(__file__).parent / "fixtures/a02a/manifest_synthetic_anvil_verification.json"
JWT = "j" * 32
LISTING = "l" * 32
JOBS = "k" * 32


def _settings():
    return Settings(_env_file=None, jwt_secret=JWT, listing_cursor_secret=LISTING, jobs_cursor_secret=JOBS)


def _validated():
    return load_and_validate_manifest_json(FIXTURE.read_bytes(), purpose=ManifestPurpose.ANVIL_VERIFICATION)


def _context():
    result = _validated()
    cap = result.manifest["config"]["token"]["supplyCapBaseUnits"]
    digest = hashlib.sha256(rfc8785.dumps(_thaw(result.manifest))).hexdigest()
    deployment_id = result.manifest["deploymentId"]
    return ValidatedDeploymentContext(result, cap, deployment_id, digest,
        FundedPriceAuthorization(deployment_id, digest, "funded-listing-price-cap"))


@pytest.mark.parametrize("field,value", [
    ("readiness", None), ("readiness", "requires-rpc-verification"),
    ("manifest_deployment", 42), ("deployment_id", None),
    ("authorization_deployment", 42), ("manifest_sha256", b"invalid"),
    ("manifest_sha256", "é" * 64), ("authorization_sha256", 42),
    ("authorization_sha256", "é" * 64),
])
def test_malformed_context_keeps_http_listing_routes_fail_closed(monkeypatch, field, value):
    from fastapi.testclient import TestClient
    from gpu_marketplace.listings.cursors import ListingCursorCodec
    from gpu_marketplace.listings.router import create_listing_router
    from gpu_marketplace.listings.service import ListingService
    from listings.fakes import Store

    context = _context()
    if field == "readiness":
        context = replace(context, validation=replace(context.validation, readiness=value))
    elif field == "manifest_deployment":
        manifest = _thaw(context.validation.manifest)
        manifest["deploymentId"] = value
        context = replace(context, validation=replace(context.validation, manifest=manifest))
    elif field.startswith("authorization_"):
        key = {"authorization_deployment": "deployment_id", "authorization_sha256": "manifest_sha256"}[field]
        context = replace(context, authorization=replace(context.authorization, **{key: value}))
    else:
        context = replace(context, **{field: value})

    store = Store()
    def router(*, service, principal_dependency):
        actual = ListingService(store.open, ListingCursorCodec(b"test-only-cursor-key-not-a-secret"),
                                funded_token_cap_base_units=service._funded_token_cap_base_units)
        return create_listing_router(service=actual, principal_dependency=lambda: store.actor)
    monkeypatch.setattr(api_app, "create_listing_router", router)
    app = api_app.create_app(_settings(), account_sessions=sessionmaker(), database_probe=lambda: True,
                             auth_schema_probe=lambda: True, deployment_manifest_context=context)
    path = f"/api/v1/gpu-listings/{store.l1.id}"
    with TestClient(app) as client:
        assert client.patch(path + "/funded-price", json={"expected_listing_version": "1",
                            "price_per_gpu_second_base_units": "7"}).status_code == 503
        assert client.get(path + "/funded-price").status_code == 200
        assert client.get(path).status_code == 200


def _app_service(monkeypatch, context=None):
    services = []
    monkeypatch.setattr(api_app, "create_listing_router", lambda *, service, principal_dependency: (services.append(service), APIRouter())[1])
    api_app.create_app(_settings(), account_sessions=sessionmaker(), database_probe=lambda: True,
                       auth_schema_probe=lambda: True, deployment_manifest_context=context)
    return services[0]


def test_authorized_context_injects_exact_canonical_cap(monkeypatch):
    result = _validated()
    cap = result.manifest["config"]["token"]["supplyCapBaseUnits"]
    digest = hashlib.sha256(rfc8785.dumps(_thaw(result.manifest))).hexdigest()
    deployment_id = result.manifest["deploymentId"]
    context = ValidatedDeploymentContext(
        result, cap, deployment_id, digest,
        FundedPriceAuthorization(deployment_id, digest, "funded-listing-price-cap"),
    )
    service = _app_service(monkeypatch, context)
    assert service._funded_token_cap_base_units == cap


def test_validation_result_alone_or_invalid_context_never_grants_cap(monkeypatch):
    result = _validated()
    assert _app_service(monkeypatch, result)._funded_token_cap_base_units is None
    placeholder = ManifestValidationResult(result.manifest, ManifestPurpose.FIXTURE, result.readiness)
    assert _app_service(monkeypatch, ValidatedDeploymentContext(placeholder, "100", "wrong", "0"*64, FundedPriceAuthorization("wrong", "0"*64, "untrusted")))._funded_token_cap_base_units is None
    assert _app_service(monkeypatch)._funded_token_cap_base_units is None


def test_production_entrypoint_does_not_invent_authorized_context(monkeypatch):
    received = []
    monkeypatch.setattr(api_main, "create_app", lambda settings, **kwargs: received.append(kwargs) or object())
    api_main._application(_settings())
    assert received == [{}]


def test_production_entrypoint_keeps_funded_patch_closed_and_owner_get_legacy_routes(monkeypatch):
    service = _app_service(monkeypatch)
    assert service._funded_token_cap_base_units is None
    assert hasattr(api_app.create_app(_settings(), account_sessions=sessionmaker(), database_probe=lambda: True,
                                     auth_schema_probe=lambda: True), "openapi")
