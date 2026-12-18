from __future__ import annotations

import json
from contextlib import AbstractContextManager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from gpu_marketplace.api.app import create_app
from gpu_marketplace.api.network_explorer import create_network_explorer_router
from gpu_marketplace.common.config import Settings
from gpu_marketplace.network_explorer import (
    ExplorerContract,
    NetworkExplorerSnapshot,
    ProjectionReason,
    ProjectionStatus,
    PublicNetworkManifest,
)
from gpu_marketplace.repositories.network_explorer import PostgresNetworkExplorerReader

JWT_SECRET = "api-network-explorer-tests-secret-32-bytes"
LISTING_CURSOR_SECRET = "api-explorer-listing-cursor-key-32-bytes"
JOBS_CURSOR_SECRET = "api-explorer-jobs-cursor-key-at-least-32-bytes"

def settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret=JWT_SECRET,
        listing_cursor_secret=LISTING_CURSOR_SECRET,
        jobs_cursor_secret=JOBS_CURSOR_SECRET,
    )

def cabi_manifest_document() -> dict[str, Any]:
    path = Path(__file__).parent / "fixtures" / "a02a" / "manifest_fixture_anvil.json"
    return json.loads(path.read_text(encoding="utf-8"))


def manifest() -> PublicNetworkManifest:
    return PublicNetworkManifest.from_validated_cabi(cabi_manifest_document())


def _stream_for(snapshot: NetworkExplorerSnapshot, contract: ExplorerContract):
    return next(stream for stream in snapshot.streams if stream.contract is contract)


def test_manifest_projection_uses_cabi_top_level_and_constructor_identity() -> None:
    projected = manifest()

    assert projected.manifest_version == 1
    assert projected.manifest_class == "placeholder-fixture"
    assert projected.environment == "anvil"
    assert projected.chain_id == 31337
    assert projected.deployment_id == "0x" + "dd" * 32
    assert projected.contracts["JobEscrow"].stream_deployment_id == projected.deployment_id
    assert projected.contracts["ComputeToken"].reused is False


def test_reused_compute_token_keeps_its_prior_stream_deployment_identity() -> None:
    document = deepcopy(cabi_manifest_document())
    prior_deployment_id = "0x" + "ab" * 32
    document["previousDeploymentId"] = prior_deployment_id
    token = document["contracts"]["ComputeToken"]
    token["reused"] = True
    token["priorManifest"] = {
        "deploymentId": prior_deployment_id,
        "manifestSha256": "0x" + "cd" * 32,
        "repositoryCommit": "0123456789abcdef0123456789abcdef01234567",
    }
    token["provenance"]["constructorArgs"]["deploymentId_"] = prior_deployment_id

    projected = PublicNetworkManifest.from_validated_cabi(document)

    assert projected.deployment_id != prior_deployment_id
    assert projected.contracts["ComputeToken"].stream_deployment_id == prior_deployment_id
    assert projected.contracts["ComputeToken"].prior_manifest_deployment_id == prior_deployment_id


def test_reused_compute_token_requires_a_previous_deployment() -> None:
    document = deepcopy(cabi_manifest_document())
    prior_deployment_id = "0x" + "ab" * 32
    token = document["contracts"]["ComputeToken"]
    token["reused"] = True
    token["priorManifest"] = {
        "deploymentId": prior_deployment_id,
        "manifestSha256": "0x" + "cd" * 32,
        "repositoryCommit": "0123456789abcdef0123456789abcdef01234567",
    }
    token["provenance"]["constructorArgs"]["deploymentId_"] = prior_deployment_id

    with pytest.raises(ValidationError):
        PublicNetworkManifest.from_validated_cabi(document)


def test_manifest_projection_does_not_invent_a_version_length_limit() -> None:
    document = deepcopy(cabi_manifest_document())
    version = "v" * 256
    document["contracts"]["JobEscrow"]["version"] = version

    projected = PublicNetworkManifest.from_validated_cabi(document)

    assert projected.contracts["JobEscrow"].version == version


def test_manifest_projection_rejects_contract_identity_mismatch() -> None:
    document = deepcopy(cabi_manifest_document())
    document["contracts"]["JobEscrow"]["provenance"]["constructorArgs"][
        "deploymentId_"
    ] = "0x" + "ef" * 32

    with pytest.raises(ValidationError):
        PublicNetworkManifest.from_validated_cabi(document)


class FakeReadResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def first(self) -> Any | None:
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)

class FakeSession(AbstractContextManager["FakeSession"]):
    def __init__(self, checkpoint: Any | None, rows: list[Any] | None = None) -> None:
        self.checkpoint = checkpoint
        self.rows = rows or []
        self.statements: list[tuple[str, dict[str, Any] | None]] = []

    def __enter__(self) -> FakeSession:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def begin(self) -> FakeSession:
        return self

    def execute(self, statement: Any, params: dict[str, Any] | None = None) -> FakeReadResult:
        sql = str(statement)
        self.statements.append((sql, params))
        if "FROM indexer_checkpoints" in sql:
            return FakeReadResult([] if self.checkpoint is None else [self.checkpoint])
        if "FROM chain_escrows" in sql:
            return FakeReadResult(self.rows)
        return FakeReadResult([])

class FakeSessions:
    def __init__(self, session: FakeSession) -> None:
        self.session = session

    def __call__(self) -> FakeSession:
        return self.session

def escrow(
    index: int,
    *,
    state: int = 1,
    binding: bool = False,
    terminal: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        escrow_id=bytes([index]) * 32,
        payer=bytes.fromhex("aa" * 20),
        payee=bytes.fromhex("bb" * 20),
        amount_base_units="9007199254740997",
        expires_at=2_000_000_000,
        state=state,
        funding_tx_hash=bytes([index + 1]) * 32,
        funding_log_index=index,
        binding_tx_hash=(bytes([index + 2]) * 32) if binding else None,
        binding_log_index=index + 1 if binding else None,
        terminal_tx_hash=(bytes([index + 3]) * 32) if terminal else None,
        terminal_log_index=index + 2 if terminal else None,
    )

def checkpoint(*, quarantine: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        block_number=123,
        block_hash=bytes.fromhex("cc" * 32),
        generation=2 if quarantine else 1,
        quarantine_reason=quarantine,
    )

def test_public_route_is_registered_and_fails_closed_without_manifest() -> None:
    app = create_app(
        settings(),
        database_probe=lambda: True,
        auth_schema_probe=lambda: True,
        account_sessions=FakeSessions(FakeSession(None)),  # type: ignore[arg-type]
    )

    with TestClient(app) as client:
        response = client.get("/api/v1/network/explorer")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["manifest"] is None
    assert [item["status"] for item in body["streams"]] == ["unavailable"] * 4
    assert all(item["reason"] == "manifest_unconfigured" for item in body["streams"])

def test_router_rejects_noncanonical_cursor_without_querying_reader() -> None:
    class Reader:
        def read(self, **kwargs: Any) -> NetworkExplorerSnapshot:
            raise AssertionError("reader must not receive an invalid cursor")

    app = FastAPI()
    app.include_router(create_network_explorer_router(Reader(), manifest=manifest()))

    with TestClient(app) as client:
        response = client.get("/api/v1/network/explorer?after_escrow_id=not-a-cursor")

    assert response.status_code == 422

def test_router_passes_a_valid_keyset_cursor_to_the_reader() -> None:
    observed: dict[str, bytes | None] = {}

    class Reader:
        def read(self, *, manifest: PublicNetworkManifest | None, after_escrow_id: bytes | None) -> NetworkExplorerSnapshot:
            observed["cursor"] = after_escrow_id
            from gpu_marketplace.network_explorer import ExplorerStream

            return NetworkExplorerSnapshot(
                schema_version=1,
                manifest=manifest,
                streams=tuple(
                    ExplorerStream(contract=contract, status=ProjectionStatus.UNAVAILABLE,
                                   reason=ProjectionReason.PROJECTION_NOT_LANDED)
                    for contract in ExplorerContract
                ),
            )

    app = FastAPI()
    app.include_router(create_network_explorer_router(Reader(), manifest=manifest()))
    cursor = "ab" * 32

    with TestClient(app) as client:
        response = client.get("/api/v1/network/explorer", params={"after_escrow_id": cursor})

    assert response.status_code == 200
    assert observed["cursor"] == bytes.fromhex(cursor)


def test_database_manifest_without_checkpoint_reports_pending_and_other_domains_unavailable() -> None:
    session = FakeSession(None)
    reader = PostgresNetworkExplorerReader(FakeSessions(session))  # type: ignore[arg-type]

    result = reader.read(manifest=manifest(), after_escrow_id=None)

    escrow_stream = _stream_for(result, ExplorerContract.JOB_ESCROW)
    assert escrow_stream.contract is ExplorerContract.JOB_ESCROW
    assert escrow_stream.status is ProjectionStatus.PENDING
    assert escrow_stream.reason is ProjectionReason.STREAM_NOT_STARTED
    assert all(
        item.status is ProjectionStatus.UNAVAILABLE
        for item in result.streams
        if item.contract is not ExplorerContract.JOB_ESCROW
    )
    assert not any("FROM chain_escrows" in sql for sql, _ in session.statements)

def test_quarantine_suppresses_projection_rows() -> None:
    session = FakeSession(checkpoint(quarantine="REORG_DETECTED"), [escrow(1)])
    reader = PostgresNetworkExplorerReader(FakeSessions(session))  # type: ignore[arg-type]

    result = reader.read(manifest=manifest(), after_escrow_id=None)

    stream = _stream_for(result, ExplorerContract.JOB_ESCROW)
    assert stream.status is ProjectionStatus.QUARANTINED
    assert stream.reason is ProjectionReason.CHECKPOINT_QUARANTINED
    assert stream.escrows == ()
    assert not any("FROM chain_escrows" in sql for sql, _ in session.statements)

def test_unverified_checkpoint_is_stale_and_exposes_only_public_projection_fields() -> None:
    session = FakeSession(checkpoint(), [escrow(7, state=3, binding=True, terminal=True)])
    reader = PostgresNetworkExplorerReader(FakeSessions(session))  # type: ignore[arg-type]

    result = reader.read(manifest=manifest(), after_escrow_id=None)

    stream = _stream_for(result, ExplorerContract.JOB_ESCROW)
    assert stream.status is ProjectionStatus.STALE
    assert stream.reason is ProjectionReason.FRESHNESS_UNVERIFIED
    assert stream.checkpoint is not None and stream.checkpoint.block_number == 123
    assert len(stream.escrows) == 1
    serialized = stream.escrows[0].model_dump(mode="json")
    assert serialized["state"] == "PAID"
    assert serialized["amount_base_units"] == "9007199254740997"
    assert "worker_id" not in serialized and "binding_id" not in serialized

def test_empty_verified_page_is_distinct_from_unavailable_domains() -> None:
    session = FakeSession(checkpoint(), [])
    reader = PostgresNetworkExplorerReader(
        FakeSessions(session),  # type: ignore[arg-type]
        freshness_check=lambda contract, point: True,
    )
    result = reader.read(manifest=manifest(), after_escrow_id=None)
    page = _stream_for(result, ExplorerContract.JOB_ESCROW)
    assert page.status is ProjectionStatus.FINALIZED
    assert page.escrows == () and page.next_after_escrow_id is None
    assert sum(item.status is ProjectionStatus.UNAVAILABLE for item in result.streams) == 3
    assert session.statements[0][0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    query = next(sql for sql, _ in session.statements if "FROM chain_escrows" in sql)
    assert "CAST(:after_escrow_id AS bytea) IS NULL" in query


def test_verified_checkpoint_is_finalized() -> None:
    session = FakeSession(checkpoint(), [escrow(9)])
    reader = PostgresNetworkExplorerReader(
        FakeSessions(session),  # type: ignore[arg-type]
        freshness_check=lambda contract, point: contract is ExplorerContract.JOB_ESCROW and point.block_number == 123,
    )

    result = reader.read(manifest=manifest(), after_escrow_id=None)

    assert _stream_for(result, ExplorerContract.JOB_ESCROW).status is ProjectionStatus.FINALIZED
    assert _stream_for(result, ExplorerContract.JOB_ESCROW).reason is None

def test_keyset_page_is_bounded_and_returns_progress_cursor() -> None:
    session = FakeSession(checkpoint(), [escrow(i) for i in range(1, 52)])
    reader = PostgresNetworkExplorerReader(FakeSessions(session))  # type: ignore[arg-type]

    result = reader.read(manifest=manifest(), after_escrow_id=bytes([1]) * 32)

    stream = _stream_for(result, ExplorerContract.JOB_ESCROW)
    assert len(stream.escrows) == 50
    assert stream.next_after_escrow_id == "0x" + (bytes([50]) * 32).hex()
    query, params = next((sql, p) for sql, p in session.statements if "FROM chain_escrows" in sql)
    assert "ORDER BY escrow_id LIMIT :query_limit" in query
    assert params is not None and params["query_limit"] == 51
    assert params["after_escrow_id"] == bytes([1]) * 32

def test_missing_manifest_does_not_touch_database() -> None:
    session = FakeSession(checkpoint(), [escrow(1)])
    reader = PostgresNetworkExplorerReader(FakeSessions(session))  # type: ignore[arg-type]

    result = reader.read(manifest=None, after_escrow_id=None)

    assert all(item.status is ProjectionStatus.UNAVAILABLE for item in result.streams)
    assert session.statements == []

def test_database_failure_is_redacted_and_unavailable() -> None:
    class BrokenSession(FakeSession):
        def execute(self, statement: Any, params: dict[str, Any] | None = None) -> FakeReadResult:
            raise OperationalError("SELECT", params, RuntimeError("private-dsn-secret"))

    reader = PostgresNetworkExplorerReader(FakeSessions(BrokenSession(None)))  # type: ignore[arg-type]

    result = reader.read(manifest=manifest(), after_escrow_id=None)

    assert _stream_for(result, ExplorerContract.JOB_ESCROW).status is ProjectionStatus.UNAVAILABLE
    assert _stream_for(result, ExplorerContract.JOB_ESCROW).reason is ProjectionReason.DATABASE_UNAVAILABLE
    assert "private-dsn-secret" not in repr(result.model_dump(mode="json"))
