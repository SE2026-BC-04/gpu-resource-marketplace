import hashlib
import json
from pathlib import Path

import rfc8785

from gpu_marketplace.api.app import _validated_funded_cap
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose, ManifestValidationResult, load_and_validate_manifest_json,
)

FIXTURE = Path(__file__).parent / "fixtures/a02a/manifest_synthetic_anvil_verification.json"


def _fixture():
    raw = FIXTURE.read_text(encoding="utf-8")
    document = json.loads(raw)
    validated = load_and_validate_manifest_json(raw, purpose=ManifestPurpose.ANVIL_VERIFICATION)
    digest = hashlib.sha256(rfc8785.dumps(document)).hexdigest()
    return document, validated, digest


def test_validated_pinned_manifest_supplies_cap():
    document, validated, digest = _fixture()
    assert _validated_funded_cap(validated, digest) == document["config"]["token"]["supplyCapBaseUnits"]


def test_missing_and_mismatched_manifest_pins_fail_closed():
    _, validated, digest = _fixture()
    assert _validated_funded_cap(None, digest) is None
    assert _validated_funded_cap(validated, None) is None
    assert _validated_funded_cap(validated, "0" * 64) is None


def test_placeholder_and_internal_identity_mismatch_fail_closed():
    for mutate in ("placeholder", "identity"):
        document, validated, _ = _fixture()
        if mutate == "placeholder":
            document["config"]["token"]["supplyCapBaseUnits"] = "PENDING_PARAMS"
        else:
            document["commitment"]["deploymentId"] = "0x" + "a1" * 32
        digest = hashlib.sha256(rfc8785.dumps(document)).hexdigest()
        candidate = ManifestValidationResult(document, validated.purpose, validated.readiness)
        assert _validated_funded_cap(candidate, digest) is None

def test_create_app_injects_pinned_cap_into_listing_service(monkeypatch):
    from fastapi import APIRouter
    from sqlalchemy.orm import sessionmaker
    import gpu_marketplace.api.app as api_app
    from gpu_marketplace.common.config import Settings

    document, validated, digest = _fixture()
    captured = []
    def capture(*, service, principal_dependency):
        captured.append(service)
        return APIRouter()
    monkeypatch.setattr(api_app, "create_listing_router", capture)
    api_app.create_app(
        Settings(_env_file=None, jwt_secret="j" * 32,
                 listing_cursor_secret="l" * 32, jobs_cursor_secret="k" * 32),
        account_sessions=sessionmaker(), database_probe=lambda: True,
        auth_schema_probe=lambda: True, validated_manifest=validated,
        validated_manifest_sha256=digest,
    )
    assert captured[0]._funded_token_cap_base_units == document["config"]["token"]["supplyCapBaseUnits"]
