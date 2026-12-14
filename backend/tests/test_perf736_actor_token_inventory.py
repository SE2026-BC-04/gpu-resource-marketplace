from __future__ import annotations

import asyncio
import base64
import json
import time

import httpx
import pytest

from benchmarks.perf736 import actor_token_inventory as inventory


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
        return httpx.Response(200, json=[])

    result = asyncio.run(inventory.authenticate_test_cohort(
        {"source_revision": "a" * 40, "fixture_epoch_utc": "2026-12-10T12:00:00Z", "plan_sha256": "b" * 64},
        fixture_sha256="c" * 64,
        base_urls=["http://127.0.0.1:8000"],
        password="disposable-test-password",
        timeout_seconds=5,
        login_concurrency=2,
        minimum_token_runway_seconds=720,
        transport=httpx.MockTransport(handler),
    ))

    assert maximum_active == 2
    assert {role: len(paths) for role, paths in role_read_paths.items()} == {"CLIENT": 2, "WORKER": 3, "ADMIN": 3}
    assert "/api/v1/workers/worker-id-1/reputation" in role_read_paths["WORKER"]
    assert "/api/v1/workers/worker-id-1/reputation" in role_read_paths["ADMIN"]
    assert result["smoke"]["login_and_me_verified"] == {"CLIENT": 2, "WORKER": 2, "ADMIN": 2}
    assert result["smoke"]["read_route_statuses"] == {"CLIENT": [200, 200], "WORKER": [200, 200, 200], "ADMIN": [200, 200, 200]}
    assert result["accounts"]["ADMIN"][0]["review_targets"] == [{"kind": "reputation", "worker_id": "worker-id-1"}]
    assert result["accounts"]["ADMIN"][1]["review_targets"] == [{"kind": "reputation", "worker_id": "worker-id-2"}]
    assert result["minimum_token_runway_seconds"] >= 720
    assert "disposable-test-password" not in json.dumps(result)


def test_auth_inventory_rejects_unbounded_login_concurrency() -> None:
    with pytest.raises(inventory.ActorTokenInventoryError, match="inputs are invalid"):
        asyncio.run(inventory.authenticate_test_cohort(
            {"source_revision": "a" * 40},
            fixture_sha256="b" * 64,
            base_urls=["http://localhost:8000"],
            password="disposable-test-password",
            timeout_seconds=5,
            login_concurrency=33,
            minimum_token_runway_seconds=720,
        ))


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
            {"source_revision": "a" * 40, "fixture_epoch_utc": "2026-12-10T12:00:00Z", "plan_sha256": "b" * 64},
            fixture_sha256="c" * 64,
            base_urls=["http://127.0.0.1:8000"],
            password="disposable-test-password",
            timeout_seconds=5,
            login_concurrency=2,
            minimum_token_runway_seconds=720,
            transport=httpx.MockTransport(handler),
            wall_clock=wall_clock,
        ))
