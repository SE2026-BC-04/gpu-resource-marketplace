from __future__ import annotations

import asyncio
import base64
import json
import os
import time

import httpx
import pytest

from benchmarks.perf736 import actor_token_inventory as inventory
from benchmarks.perf736.fixture_attestation import process_start_identity


def _attestation(plan_sha256: str, fixture_sha256: str, urls: list[str]) -> dict[str, object]:
    return {
        "schema": "perf736.disposable-api-attestation.v2",
        "state": "CLEAN",
        "attestation_id": "unit-attestation",
        "fixture_plan_sha256": plan_sha256,
        "fixture_snapshot_sha256": fixture_sha256,
        "dirty_marker": os.path.abspath("unit-fixture-attestation.json.dirty"),
        "database_identity": {
            "database_name": "gpu_marketplace_perf736_test_unit",
            "server_instance_sha256": "1" * 64,
            "database_lineage_sha256": "2" * 64,
        },
        "replicas": [
            {"base_url": url, "pid": os.getpid(), "process_start_identity": process_start_identity(os.getpid()), "database_instance_sha256": "1" * 64}
            for url in urls
        ],
    }


def test_real_auth_inventory_uses_bounded_parallelism_and_smokes_each_role(monkeypatch) -> None:
    actors = {
        "CLIENT": [{"user_id": "client-1", "login_name": "client-one"}, {"user_id": "client-2", "login_name": "client-two"}],
        "WORKER": [
            {"id": "worker-id-1", "user_id": "worker-1", "login_name": "worker-one"},
            {"id": "worker-id-2", "user_id": "worker-2", "login_name": "worker-two"},
        ],
        "ADMIN": [{"user_id": "admin-1", "login_name": "admin-one"}, {"user_id": "admin-2", "login_name": "admin-two"}],
    }
    monkeypatch.setattr(inventory, "_actors_by_role", lambda _plan: actors)
    identities = {
        account["login_name"]: {"id": account["user_id"], "login_name": account["login_name"], "role": role}
        for role, records in actors.items()
        for account in records
    }
    active = 0
    maximum_active = 0
    role_read_paths: dict[str, list[str]] = {role: [] for role in actors}
    role_read_operations: dict[str, list[tuple[str, str, str]]] = {role: [] for role in actors}

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, maximum_active
        if request.url.path == "/api/v1/auth/login":
            active += 1
            maximum_active = max(maximum_active, active)
            await asyncio.sleep(0.01)
            body = json.loads(request.content)
            user = identities[body["login_name"]]
            active -= 1
            encode = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")
            token = f"{encode({'alg': 'HS256'})}.{encode({'sub': user['id'], 'exp': int(time.time()) + 900})}.signature"
            return httpx.Response(200, json={"user": user, "access_token": token, "expires_in": 900})
        if request.url.path == "/api/v1/auth/me":
            token = request.headers["Authorization"].removeprefix("Bearer ")
            payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "==="))
            user_id = payload["sub"]
            user = next(value for value in identities.values() if value["id"] == user_id)
            return httpx.Response(200, json=user)
        token = request.headers["Authorization"].removeprefix("Bearer ")
        payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "==="))
        role = next(user["role"] for user in identities.values() if user["id"] == payload["sub"])
        role_read_paths[role].append(request.url.path)
        role_read_operations[role].append(
            (request.method, request.url.path, request.url.query.decode("ascii"))
        )
        return httpx.Response(200, json=[])

    result = asyncio.run(inventory.authenticate_test_cohort(
        {
            "source_revision": "a" * 40,
            "fixture_epoch_utc": "2026-12-10T12:00:00Z",
            "plan_sha256": "b" * 64,
            "terminal_jobs": [
                {"id": "terminal-job-1", "client_id": "client-1", "lifecycle": "terminal_with_signed_result"}
            ],
        },
        fixture_sha256="c" * 64,
        base_urls=["http://127.0.0.1:8000"],
        fixture_attestation=_attestation("b" * 64, "c" * 64, ["http://127.0.0.1:8000"]),
        attestation_sha256="d" * 64,
        password="disposable-test-password",
        timeout_seconds=5,
        login_concurrency=2,
        minimum_token_runway_seconds=720,
        transport=httpx.MockTransport(handler),
    ))

    assert maximum_active == 2
    assert {role: len(paths) for role, paths in role_read_paths.items()} == {"CLIENT": 3, "WORKER": 3, "ADMIN": 3}
    assert "/api/v1/workers/worker-id-1/reputation" in role_read_paths["WORKER"]
    assert "/api/v1/workers/worker-id-1/reputation" in role_read_paths["ADMIN"]
    assert role_read_operations == {
        "CLIENT": [
            ("GET", "/api/v1/gpu-listings", "scope=marketplace&limit=20"),
            ("GET", "/api/v1/jobs/terminal-job-1", ""),
            ("GET", "/api/v1/jobs/terminal-job-1/signed-result", ""),
        ],
        "WORKER": [
            ("GET", "/api/v1/gpu-listings", "scope=mine&limit=20"),
            ("GET", "/api/v1/jobs", "scope=assigned&limit=20"),
            ("GET", "/api/v1/workers/worker-id-1/reputation", ""),
        ],
        "ADMIN": [
            ("GET", "/api/v1/jobs", "scope=all&limit=20"),
            ("GET", "/api/v1/dashboard/admin", ""),
            ("GET", "/api/v1/workers/worker-id-1/reputation", ""),
        ],
    }
    assert result["smoke"]["login_and_me_verified"] == {"CLIENT": 2, "WORKER": 2, "ADMIN": 2}
    assert result["smoke"]["read_route_statuses"] == {"CLIENT": [200, 200, 200], "WORKER": [200, 200, 200], "ADMIN": [200, 200, 200]}
    assert result["smoke"]["read_routes"]["CLIENT"] == [
        {"action_id": "browse_listings", "method": "GET", "route_template": "/api/v1/gpu-listings?scope=marketplace&limit=20", "status": 200},
        {"action_id": "read_job", "method": "GET", "route_template": "/api/v1/jobs/{job_id}", "status": 200},
        {"action_id": "read_signed_result", "method": "GET", "route_template": "/api/v1/jobs/{job_id}/signed-result", "status": 200},
    ]
    assert result["smoke"]["read_routes"]["WORKER"] == [
        {"action_id": "read_owned_listings", "method": "GET", "route_template": "/api/v1/gpu-listings?scope=mine&limit=20", "status": 200},
        {"action_id": "read_assigned_jobs", "method": "GET", "route_template": "/api/v1/jobs?scope=assigned&limit=20", "status": 200},
        {"action_id": "read_reputation", "method": "GET", "route_template": "/api/v1/workers/{worker_id}/reputation", "status": 200},
    ]
    assert result["smoke"]["read_routes"]["ADMIN"] == [
        {"action_id": "read_all_jobs", "method": "GET", "route_template": "/api/v1/jobs?scope=all&limit=20", "status": 200},
        {"action_id": "read_dashboard", "method": "GET", "route_template": "/api/v1/dashboard/admin", "status": 200},
        {"action_id": "review_dispute_or_reputation", "method": "GET", "route_template": "/api/v1/workers/{worker_id}/reputation", "status": 200},
    ]
    assert result["accounts"]["ADMIN"][0]["review_targets"] == [{"kind": "reputation", "worker_id": "worker-id-1"}]
    assert result["accounts"]["ADMIN"][1]["review_targets"] == [{"kind": "reputation", "worker_id": "worker-id-2"}]
    assert result["minimum_token_runway_seconds"] >= 720
    assert result["workload_mutation_smoke"] is None
    assert result["fixture_discard_required"] is False
    assert result["fixture_attestation_sha256"] == "d" * 64
    assert result["fixture_attestation_id"] == "unit-attestation"
    assert result["api_replica_urls"] == ["http://127.0.0.1:8000"]
    assert "disposable-test-password" not in json.dumps(result)


@pytest.mark.parametrize(
    "failure",
    [None, "post_timeout", "post_malformed", "patch_timeout", "patch_rejected"],
)
def test_opt_in_mutation_smoke_submits_and_edits_only_reserved_disposable_targets(
    monkeypatch, failure: str | None
) -> None:
    actors = {
        "CLIENT": [{"user_id": "client-1", "login_name": "client-one"}],
        "WORKER": [{"id": "worker-id-1", "user_id": "worker-1", "login_name": "worker-one"}],
        "ADMIN": [{"user_id": "admin-1", "login_name": "admin-one"}],
    }
    monkeypatch.setattr(inventory, "_actors_by_role", lambda _plan: actors)
    identities = {
        account["login_name"]: {"id": account["user_id"], "login_name": account["login_name"], "role": role}
        for role, records in actors.items()
        for account in records
    }
    writes: list[tuple[str, str, dict[str, object], str | None]] = []
    events: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/login":
            user = identities[json.loads(request.content)["login_name"]]
            encode = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")
            token = f"{encode({'alg': 'HS256'})}.{encode({'sub': user['id'], 'exp': int(time.time()) + 900})}.signature"
            return httpx.Response(200, json={"user": user, "access_token": token, "expires_in": 900})
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "==="))
        user = next(value for value in identities.values() if value["id"] == payload["sub"])
        if request.url.path == "/api/v1/auth/me":
            return httpx.Response(200, json=user)
        if request.method == "POST" and request.url.path == "/api/v1/jobs":
            body = json.loads(request.content)
            writes.append((request.method, request.url.path, body, request.headers.get("Idempotency-Key")))
            events.append("post")
            if failure == "post_timeout":
                raise httpx.ReadTimeout("unit timeout")
            if failure == "post_malformed":
                return httpx.Response(201, text="not-json")
            return httpx.Response(201, json={
                "id": "smoke-job-id",
                "listing_id": body["listing_id"],
                "status": "QUEUED",
                "gpu_count": body["gpu_count"],
                "duration_seconds": body["duration_seconds"],
            })
        if request.method == "PATCH":
            body = json.loads(request.content)
            writes.append((request.method, request.url.path, body, None))
            events.append("patch")
            if failure == "patch_timeout":
                raise httpx.ReadTimeout("unit timeout")
            return httpx.Response(503 if failure == "patch_rejected" else 200, json={"id": "price-listing-1", **body})
        return httpx.Response(200, json=[])

    plan = {
        "source_revision": "a" * 40,
        "fixture_epoch_utc": "2026-12-10T12:00:00Z",
        "plan_sha256": "b" * 64,
        "dataset": "SCA-1X",
        "terminal_jobs": [{
            "id": "terminal-job-1",
            "client_id": "client-1",
            "lifecycle": "terminal_with_signed_result",
        }],
        "listings": [
            {
                "id": "submit-listing-1",
                "worker_id": "worker-id-1",
                "reserved_for_worker_price_edit": False,
                "mock_price_per_hour": "12.50",
                "worker_price_edit_value": None,
            },
            {
                "id": "price-listing-1",
                "worker_id": "worker-id-1",
                "reserved_for_worker_price_edit": True,
                "mock_price_per_hour": "12.50",
                "worker_price_edit_value": "13.50",
            },
        ],
    }
    def run() -> dict[str, object]:
        return asyncio.run(inventory.authenticate_test_cohort(
            plan,
            fixture_sha256="c" * 64,
            base_urls=["http://127.0.0.1:8000", "http://127.0.0.1:8001"],
            fixture_attestation=_attestation("b" * 64, "c" * 64, ["http://127.0.0.1:8000", "http://127.0.0.1:8001"]),
            attestation_sha256="d" * 64,
            password="disposable-test-password",
            timeout_seconds=5,
            login_concurrency=2,
            minimum_token_runway_seconds=720,
            smoke_workload_mutations=True,
            before_mutation=lambda: events.append("dirty-marker"),
            transport=httpx.MockTransport(handler),
        ))

    expected_writes = [
        (
            "POST",
            "/api/v1/jobs",
            {"listing_id": "submit-listing-1", "gpu_count": 1, "duration_seconds": 2},
            f"perf736-smoke-sca-1x-{'c' * 32}",
        ),
        (
            "PATCH",
            "/api/v1/gpu-listings/price-listing-1",
            {"mock_price_per_hour": "13.50"},
            None,
        ),
    ]
    if failure is not None:
        with pytest.raises(inventory.ActorTokenInventoryError):
            run()
        assert events[0] == "dirty-marker"
        assert writes == (expected_writes[:1] if failure in {"post_timeout", "post_malformed"} else expected_writes)
        assert events.count("post") == 1
        assert events.count("patch") == (0 if failure in {"post_timeout", "post_malformed"} else 1)
        return
    result = run()
    assert events[0] == "dirty-marker"
    assert writes == expected_writes
    assert result["workload_mutation_smoke"] == {
        "client_submit_job": 201,
        "worker_edit_mock_price": 200,
    }
    assert result["fixture_discard_required"] is True


def test_auth_inventory_rejects_unbounded_login_concurrency() -> None:
    with pytest.raises(inventory.ActorTokenInventoryError, match="inputs are invalid"):
        asyncio.run(inventory.authenticate_test_cohort(
            {"source_revision": "a" * 40},
            fixture_sha256="b" * 64,
            base_urls=["http://localhost:8000"],
            fixture_attestation=_attestation("b" * 64, "b" * 64, ["http://localhost:8000"]),
            attestation_sha256="d" * 64,
            password="disposable-test-password",
            timeout_seconds=5,
            login_concurrency=33,
            minimum_token_runway_seconds=720,
        ))


@pytest.mark.parametrize("corruption", ["dirty", "stale_snapshot", "mixed_replica", "unknown_replica"])
def test_invalid_fixture_or_replica_identity_refuses_before_any_api_request(corruption: str) -> None:
    plan_sha, fixture_sha = "b" * 64, "c" * 64
    urls = ["http://127.0.0.1:8000", "http://127.0.0.1:8001"]
    attestation = _attestation(plan_sha, fixture_sha, urls)
    if corruption == "dirty":
        attestation["state"] = "DIRTY"
    elif corruption == "stale_snapshot":
        attestation["fixture_snapshot_sha256"] = "e" * 64
    elif corruption == "mixed_replica":
        attestation["replicas"][1]["database_instance_sha256"] = "f" * 64
    else:
        attestation["replicas"].pop()
    requests: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(500)

    with pytest.raises(inventory.ActorTokenInventoryError):
        asyncio.run(inventory.authenticate_test_cohort(
            {"source_revision": "a" * 40, "plan_sha256": plan_sha},
            fixture_sha256=fixture_sha,
            base_urls=urls,
            fixture_attestation=attestation,
            attestation_sha256="d" * 64,
            password="disposable-test-password",
            timeout_seconds=5,
            login_concurrency=2,
            minimum_token_runway_seconds=720,
            transport=httpx.MockTransport(handler),
        ))
    assert requests == []


def test_auth_inventory_rejects_tokens_that_will_expire_before_the_requested_runway(monkeypatch) -> None:
    actors = {
        role: [{
            **({"id": "worker-id-1"} if role == "WORKER" else {}),
            "user_id": f"{role.lower()}-1",
            "login_name": f"{role.lower()}-one",
        }]
        for role in ("CLIENT", "WORKER", "ADMIN")
    }
    monkeypatch.setattr(inventory, "_actors_by_role", lambda _plan: actors)
    identities = {
        account["login_name"]: {"id": account["user_id"], "login_name": account["login_name"], "role": role}
        for role, records in actors.items()
        for account in records
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        encode = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")
        if request.url.path == "/api/v1/auth/login":
            user = identities[json.loads(request.content)["login_name"]]
            token = f"{encode({'alg': 'HS256'})}.{encode({'sub': user['id'], 'exp': int(time.time()) + 900})}.signature"
            return httpx.Response(200, json={"user": user, "access_token": token, "expires_in": 900})
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        payload = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "==="))
        if request.url.path == "/api/v1/auth/me":
            user = next(value for value in identities.values() if value["id"] == payload["sub"])
            return httpx.Response(200, json=user)
        return httpx.Response(200, json=[])

    clock_calls = 0

    def wall_clock() -> float:
        nonlocal clock_calls
        clock_calls += 1
        return 1000.0 if clock_calls <= 3 else 1200.0

    with pytest.raises(inventory.ActorTokenInventoryError, match="workload runway"):
        asyncio.run(inventory.authenticate_test_cohort(
            {
                "source_revision": "a" * 40,
                "fixture_epoch_utc": "2026-12-10T12:00:00Z",
                "plan_sha256": "b" * 64,
                "terminal_jobs": [
                    {"id": "terminal-job-1", "client_id": "client-1", "lifecycle": "terminal_with_signed_result"}
                ],
            },
            fixture_sha256="c" * 64,
            base_urls=["http://127.0.0.1:8000"],
            fixture_attestation=_attestation("b" * 64, "c" * 64, ["http://127.0.0.1:8000"]),
            attestation_sha256="d" * 64,
            password="disposable-test-password",
            timeout_seconds=5,
            login_concurrency=2,
            minimum_token_runway_seconds=720,
            transport=httpx.MockTransport(handler),
            wall_clock=wall_clock,
        ))


def test_auth_inventory_requires_a_client_owned_signed_result_smoke_target(monkeypatch) -> None:
    actors = {
        "CLIENT": [{"user_id": "client-1", "login_name": "client-one"}],
        "WORKER": [{"id": "worker-id-1", "user_id": "worker-1", "login_name": "worker-one"}],
        "ADMIN": [{"user_id": "admin-1", "login_name": "admin-one"}],
    }
    monkeypatch.setattr(inventory, "_actors_by_role", lambda _plan: actors)
    identities = {
        account["login_name"]: {"id": account["user_id"], "login_name": account["login_name"], "role": role}
        for role, records in actors.items()
        for account in records
    }
    users_by_token: dict[str, dict[str, str]] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/login":
            identity = identities[json.loads(request.content)["login_name"]]
            token = f"test-only-{identity['id']}-token-not-a-credential"
            users_by_token[token] = identity
            return httpx.Response(200, json={"user": identity, "access_token": token, "expires_in": 900})
        if request.url.path == "/api/v1/auth/me":
            token = request.headers["Authorization"].removeprefix("Bearer ")
            return httpx.Response(200, json=users_by_token[token])
        return httpx.Response(200, json=[])

    with pytest.raises(inventory.ActorTokenInventoryError, match="no owned retained Signed Result"):
        asyncio.run(
            inventory.authenticate_test_cohort(
                {
                    "source_revision": "a" * 40,
                    "fixture_epoch_utc": "2026-12-10T12:00:00Z",
                    "plan_sha256": "b" * 64,
                    "terminal_jobs": [],
                },
                fixture_sha256="b" * 64,
                base_urls=["http://127.0.0.1:8000"],
                fixture_attestation=_attestation("b" * 64, "b" * 64, ["http://127.0.0.1:8000"]),
                attestation_sha256="d" * 64,
                password="disposable-test-password",
                timeout_seconds=5,
                login_concurrency=2,
                minimum_token_runway_seconds=720,
                transport=httpx.MockTransport(handler),
            )
        )
