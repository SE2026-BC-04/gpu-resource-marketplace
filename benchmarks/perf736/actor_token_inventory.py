"""Acquire PERF-736 tokens through the real API Login and current-identity routes."""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack
from urllib.parse import urlsplit
from typing import Any

import httpx

from .fixture_provisioner import normalized_fixture_snapshot_sha256, validate_fixture_plan
from .fixture_attestation import (
    FixtureAttestationError,
    fixture_dirty_marker_path,
    sha256_bytes,
    validate_replica_attestation,
    write_dirty_marker,
)


class ActorTokenInventoryError(RuntimeError):
    """Redacted error for failed disposable authentication or workload smoke."""


_READ_ROUTE_TEMPLATES = {
    "browse_listings": "/api/v1/gpu-listings?scope=marketplace&limit=20",
    "read_job": "/api/v1/jobs/{job_id}",
    "read_signed_result": "/api/v1/jobs/{job_id}/signed-result",
    "read_owned_listings": "/api/v1/gpu-listings?scope=mine&limit=20",
    "read_assigned_jobs": "/api/v1/jobs?scope=assigned&limit=20",
    "read_reputation": "/api/v1/workers/{worker_id}/reputation",
    "read_dashboard": "/api/v1/dashboard/admin",
    "read_all_jobs": "/api/v1/jobs?scope=all&limit=20",
    "review_dispute_or_reputation": "/api/v1/workers/{worker_id}/reputation",
}


def _validate_api_base(base_url: str) -> str:
    parsed = urlsplit(base_url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"localhost", "127.0.0.1", "::1", "api", "backend"}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ActorTokenInventoryError("actor login requires an explicit local disposable API URL")
    return base_url.rstrip("/")


def _actors_by_role(plan: Mapping[str, Any]) -> dict[str, list[Mapping[str, Any]]]:
    validate_fixture_plan(dict(plan))
    return {
        "CLIENT": list(plan["client_accounts"]),
        "WORKER": [item for item in plan["workers"] if item["active_test_worker"] is True],
        "ADMIN": list(plan["admin_accounts"]),
    }


async def authenticate_test_cohort(
    plan: Mapping[str, Any],
    *,
    fixture_sha256: str,
    base_urls: list[str],
    password: str,
    timeout_seconds: float,
    login_concurrency: int,
    minimum_token_runway_seconds: int,
    fixture_attestation: Mapping[str, Any],
    attestation_sha256: str,
    smoke_workload_mutations: bool = False,
    before_mutation: Callable[[], None] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    wall_clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Log in each planned identity, confirm ``/me``, and smoke exact PERF-736 reads.

    ``transport`` exists only for unit tests. The command-line path always uses
    HTTP to the explicit local API endpoint and stores no password. Optional
    workload mutation smoke creates one queued Job and changes one reserved
    Listing price; use a disposable fixture that will be discarded afterward.
    """
    started_at = time.monotonic()
    if len(fixture_sha256) != 64 or any(c not in "0123456789abcdef" for c in fixture_sha256):
        raise ActorTokenInventoryError("fixture snapshot digest is invalid")
    if not base_urls:
        raise ActorTokenInventoryError("at least one explicit local API URL is required")
    apis = [_validate_api_base(value) for value in base_urls]
    if (
        not isinstance(password, str)
        or len(password) < 16
        or timeout_seconds <= 0
        or not 1 <= login_concurrency <= 32
        or not 1 <= minimum_token_runway_seconds <= 900
        or type(smoke_workload_mutations) is not bool
    ):
        raise ActorTokenInventoryError("disposable authentication inputs are invalid")
    try:
        validate_replica_attestation(
            fixture_attestation,
            plan_sha256=str(plan.get("plan_sha256", "")),
            fixture_sha256=fixture_sha256,
            base_urls=apis,
        )
    except FixtureAttestationError as error:
        raise ActorTokenInventoryError(str(error)) from None
    if len(attestation_sha256) != 64 or any(c not in "0123456789abcdef" for c in attestation_sha256):
        raise ActorTokenInventoryError("fixture API attestation digest is invalid")
    actors = _actors_by_role(plan)
    tokens: dict[str, list[dict[str, Any]]] = {role: [] for role in actors}
    routes = {
        "CLIENT": (("browse_listings", _READ_ROUTE_TEMPLATES["browse_listings"]),),
        "WORKER": (
            ("read_owned_listings", _READ_ROUTE_TEMPLATES["read_owned_listings"]),
            ("read_assigned_jobs", _READ_ROUTE_TEMPLATES["read_assigned_jobs"]),
        ),
        "ADMIN": (
            ("read_all_jobs", _READ_ROUTE_TEMPLATES["read_all_jobs"]),
            ("read_dashboard", _READ_ROUTE_TEMPLATES["read_dashboard"]),
        ),
    }
    active_worker_ids = [worker["id"] for worker in actors["WORKER"] if isinstance(worker.get("id"), str) and worker["id"]]
    if not active_worker_ids:
        raise ActorTokenInventoryError("fixture plan has no active Worker reputation targets")
    first_client = actors["CLIENT"][0]
    signed_result_job = next(
        (
            job
            for job in plan["terminal_jobs"]
            if job.get("client_id") == first_client["user_id"]
            and job.get("lifecycle") == "terminal_with_signed_result"
        ),
        None,
    )
    if signed_result_job is None:
        raise ActorTokenInventoryError(
            "fixture plan has no owned retained Signed Result for Client smoke"
        )
    signed_result_job_id = signed_result_job.get("id")
    if not isinstance(signed_result_job_id, str) or not signed_result_job_id:
        raise ActorTokenInventoryError("fixture plan Signed Result Job identity is invalid")
    admin_worker_targets = {
        admin["user_id"]: active_worker_ids[index % len(active_worker_ids)]
        for index, admin in enumerate(actors["ADMIN"])
    }
    smoke_statuses: dict[str, list[int]] = {role: [] for role in actors}
    smoke_routes: dict[str, list[dict[str, Any]]] = {role: [] for role in actors}
    mutation_statuses: dict[str, int] | None = None
    try:
        async with AsyncExitStack() as stack:
            clients = [
                await stack.enter_async_context(httpx.AsyncClient(base_url=api, timeout=timeout_seconds, transport=transport))
                for api in apis
            ]
            semaphore = asyncio.Semaphore(login_concurrency)

            async def authenticate_one(role: str, identity: Mapping[str, Any], first_for_role: bool, client: httpx.AsyncClient) -> tuple[dict[str, Any], float]:
                async with semaphore:
                    response = await client.post(
                        "/api/v1/auth/login",
                        json={"login_name": identity["login_name"], "password": password},
                    )
                    if response.status_code != 200:
                        raise ActorTokenInventoryError(f"real {role} Login route rejected a fixture identity ({response.status_code})")
                    body = response.json()
                    user = body.get("user") if isinstance(body, dict) else None
                    token = body.get("access_token") if isinstance(body, dict) else None
                    expires_in = body.get("expires_in") if isinstance(body, dict) else None
                    if (
                        not isinstance(user, dict)
                        or user.get("id") != identity["user_id"]
                        or user.get("login_name") != identity["login_name"]
                        or user.get("role") != role
                        or not isinstance(token, str)
                        or len(token) < 32
                        or type(expires_in) is not int
                        or expires_in != 900
                    ):
                        raise ActorTokenInventoryError("Login identity or bearer token did not match the plan")
                    expires_at = wall_clock() + expires_in
                    current = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
                    if current.status_code != 200 or current.json() != user:
                        raise ActorTokenInventoryError("real current-identity route rejected a freshly issued token")
                    if first_for_role:
                        role_routes = list(routes[role])
                        if role == "CLIENT":
                            role_routes.extend(
                                (
                                    ("read_job", f"/api/v1/jobs/{signed_result_job_id}"),
                                    (
                                        "read_signed_result",
                                        f"/api/v1/jobs/{signed_result_job_id}/signed-result",
                                    ),
                                )
                            )
                        elif role == "WORKER":
                            role_routes.append(
                                (
                                    "read_reputation",
                                    f"/api/v1/workers/{identity['id']}/reputation",
                                )
                            )
                        elif role == "ADMIN":
                            worker_id = admin_worker_targets[identity["user_id"]]
                            role_routes.append(
                                (
                                    "review_dispute_or_reputation",
                                    f"/api/v1/workers/{worker_id}/reputation",
                                )
                            )
                        for action_id, route in role_routes:
                            read = await client.get(route, headers={"Authorization": f"Bearer {token}"})
                            if read.status_code != 200:
                                raise ActorTokenInventoryError(f"authenticated {role} read smoke failed on an existing API route ({read.status_code})")
                            smoke_statuses[role].append(read.status_code)
                            smoke_routes[role].append(
                                {
                                    "action_id": action_id,
                                    "method": "GET",
                                    "route_template": _READ_ROUTE_TEMPLATES[action_id],
                                    "status": read.status_code,
                                }
                            )
                    return {"profile_id": identity["user_id"], "access_token": token}, expires_at

            requests: list[tuple[str, Mapping[str, Any], bool, int]] = []
            global_index = 0
            for role, identities in actors.items():
                for index, identity in enumerate(identities):
                    requests.append((role, identity, index == 0, global_index))
                    global_index += 1
            results = await asyncio.gather(*(
                authenticate_one(role, identity, first_for_role, clients[global_index % len(clients)])
                for role, identity, first_for_role, global_index in requests
            ))
            expiries: list[float] = []
            for (role, identity, _first_for_role, _global_index), (token, expires_at) in zip(requests, results, strict=True):
                if role == "ADMIN":
                    token["review_targets"] = [{"kind": "reputation", "worker_id": admin_worker_targets[identity["user_id"]]}]
                tokens[role].append(token)
                expiries.append(expires_at)
            minimum_remaining = int(min(expiries) - wall_clock())
            if minimum_remaining < minimum_token_runway_seconds:
                raise ActorTokenInventoryError(
                    f"test tokens expire before the explicit workload runway ({minimum_remaining}s available)"
                )
            if smoke_workload_mutations:
                if before_mutation is None:
                    raise ActorTokenInventoryError("mutation smoke requires a durable fixture dirty guard")
                worker_identity = actors["WORKER"][0]
                worker_listings = [
                    listing for listing in plan["listings"]
                    if listing.get("worker_id") == worker_identity["id"]
                ]
                submit_listing = next(
                    (listing for listing in worker_listings if listing.get("reserved_for_worker_price_edit") is False),
                    None,
                )
                price_listing = next(
                    (listing for listing in worker_listings if listing.get("reserved_for_worker_price_edit") is True),
                    None,
                )
                if (
                    submit_listing is None
                    or price_listing is None
                    or not isinstance(price_listing.get("worker_price_edit_value"), str)
                    or price_listing["worker_price_edit_value"] == price_listing.get("mock_price_per_hour")
                ):
                    raise ActorTokenInventoryError("fixture plan lacks distinct submission and price-edit targets")
                client_token = tokens["CLIENT"][0]["access_token"]
                worker_token = tokens["WORKER"][0]["access_token"]
                client_api = clients[0]
                worker_api = clients[len(actors["CLIENT"]) % len(clients)]
                request_key = f"perf736-smoke-{plan['dataset'].lower()}-{fixture_sha256[:32]}"
                try:
                    # Persist discard-required state before the first request can reach the API.
                    before_mutation()
                    submit = await client_api.post(
                        "/api/v1/jobs",
                        headers={
                            "Authorization": f"Bearer {client_token}",
                            "Idempotency-Key": request_key,
                        },
                        json={
                            "listing_id": submit_listing["id"],
                            "gpu_count": 1,
                            "duration_seconds": 2,
                        },
                    )
                    if submit.status_code not in {200, 201}:
                        raise ActorTokenInventoryError(
                            f"workload mutation smoke failed ({submit.status_code}); fixture may have changed; discard and recreate it"
                        )
                    job = submit.json()
                    if (
                        not isinstance(job, dict)
                        or not isinstance(job.get("id"), str)
                        or job.get("status") != "QUEUED"
                        or job.get("listing_id") != submit_listing["id"]
                        or job.get("gpu_count") != 1
                        or job.get("duration_seconds") != 2
                    ):
                        raise ActorTokenInventoryError(
                            "workload mutation smoke returned an unexpected Job; discard and recreate the fixture"
                        )
                    price = await worker_api.patch(
                        f"/api/v1/gpu-listings/{price_listing['id']}",
                        headers={"Authorization": f"Bearer {worker_token}"},
                        json={"mock_price_per_hour": price_listing["worker_price_edit_value"]},
                    )
                    if price.status_code != 200:
                        raise ActorTokenInventoryError(
                            f"workload mutation smoke failed ({price.status_code}); fixture may have changed; discard and recreate it"
                        )
                    listing = price.json()
                    if (
                        not isinstance(listing, dict)
                        or listing.get("id") != price_listing["id"]
                        or listing.get("mock_price_per_hour") != price_listing["worker_price_edit_value"]
                    ):
                        raise ActorTokenInventoryError(
                            "workload mutation smoke returned an unexpected Listing; discard and recreate the fixture"
                        )
                    mutation_statuses = {
                        "client_submit_job": submit.status_code,
                        "worker_edit_mock_price": price.status_code,
                    }
                except ActorTokenInventoryError:
                    raise
                except asyncio.CancelledError:
                    raise ActorTokenInventoryError(
                        "workload mutation smoke outcome is unknown; discard and recreate the disposable fixture"
                    ) from None
                except Exception:
                    raise ActorTokenInventoryError(
                        "workload mutation smoke outcome is unknown; discard and recreate the disposable fixture"
                    ) from None
    except ActorTokenInventoryError:
        raise
    except Exception as error:
        raise ActorTokenInventoryError(
            f"local API authentication smoke failed ({type(error).__name__}); response details were suppressed"
        ) from None
    return {
        "schema": "perf736.actor-tokens.v1",
        "source_revision": plan["source_revision"],
        "fixture_epoch_utc": plan["fixture_epoch_utc"],
        "fixture_plan_sha256": plan["plan_sha256"],
        "fixture_sha256": fixture_sha256,
        "fixture_attestation_sha256": attestation_sha256,
        "fixture_attestation_id": fixture_attestation["attestation_id"],
        "api_replica_urls": apis,
        "accounts": tokens,
        "minimum_token_runway_seconds": minimum_remaining,
        "provisioning_duration_seconds": round(time.monotonic() - started_at, 3),
        "api_replica_count": len(apis),
        "smoke": {
            "login_and_me_verified": {role: len(items) for role, items in tokens.items()},
            "read_route_statuses": smoke_statuses,
            "read_routes": smoke_routes,
        },
        "workload_mutation_smoke": mutation_statuses,
        "fixture_discard_required": smoke_workload_mutations,
    }


def main() -> int:
    import argparse
    import json
    import os
    import sys
    from pathlib import Path

    from .fixture_provisioner import write_private_json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("TEST_PROFILE",), required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--attestation", type=Path, required=True)
    parser.add_argument("--api-base-url", action="append", required=True)
    parser.add_argument("--password-env", required=True)
    parser.add_argument("--timeout-seconds", type=float, required=True)
    parser.add_argument("--login-concurrency", type=int, required=True)
    parser.add_argument("--minimum-token-runway-seconds", type=int, required=True)
    parser.add_argument(
        "--smoke-workload-mutations",
        action="store_true",
        help="opt in to one Job submit and one mock-price edit on a disposable fixture that will be discarded",
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--dirty-marker", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    try:
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
        password = os.environ.get(args.password_env, "")
        if (
            snapshot.get("schema") != "perf736.fixture-snapshot.v1"
            or snapshot.get("summary", {}).get("plan_sha256") != plan.get("plan_sha256")
            or snapshot.get("sha256") != normalized_fixture_snapshot_sha256(snapshot.get("summary", {}))
            or not isinstance(snapshot.get("summary", {}).get("database_identity"), dict)
        ):
            raise ActorTokenInventoryError("fixture snapshot and source plan do not match")
        attestation_raw = args.attestation.read_bytes()
        attestation = json.loads(attestation_raw)
        attestation_sha256 = sha256_bytes(attestation_raw)
        normalized_apis = [_validate_api_base(value) for value in args.api_base_url]
        validate_replica_attestation(
            attestation,
            plan_sha256=plan["plan_sha256"],
            fixture_sha256=snapshot["sha256"],
            base_urls=normalized_apis,
        )
        if snapshot["summary"].get("database_identity") != attestation.get("database_identity"):
            raise ActorTokenInventoryError("snapshot database identity does not match the verified API replicas")
        snapshot_identity = snapshot["summary"]["database_identity"]["database_lineage_sha256"]
        dirty_marker = fixture_dirty_marker_path(snapshot_identity)
        attested_marker = Path(str(attestation.get("dirty_marker", "")))
        requested_marker = args.dirty_marker or dirty_marker
        if requested_marker.resolve() != dirty_marker.resolve() or attested_marker.resolve() != dirty_marker.resolve():
            raise ActorTokenInventoryError("dirty marker path does not match the approved fixture snapshot")
        if dirty_marker.exists() or dirty_marker.is_symlink():
            raise ActorTokenInventoryError("fixture was previously mutated or has an unknown mutation outcome; restore it before inventory")

        def mark_dirty() -> None:
            write_dirty_marker(
                dirty_marker,
                attestation_sha256=attestation_sha256,
                repository_root=root,
            )

        result = asyncio.run(authenticate_test_cohort(
            plan,
            fixture_sha256=snapshot["sha256"],
            base_urls=args.api_base_url,
            password=password,
            timeout_seconds=args.timeout_seconds,
            login_concurrency=args.login_concurrency,
            minimum_token_runway_seconds=args.minimum_token_runway_seconds,
            fixture_attestation=attestation,
            attestation_sha256=attestation_sha256,
            smoke_workload_mutations=args.smoke_workload_mutations,
            before_mutation=mark_dirty if args.smoke_workload_mutations else None,
        ))
        write_private_json(args.output, result, repository_root=root)
        status = "DISPOSABLE_FIXTURE_SMOKED_DISCARD_REQUIRED" if args.smoke_workload_mutations else "AUTHENTICATED_TEST_COHORT_READY"
        print(json.dumps({"status": status, "counts": result["smoke"]["login_and_me_verified"], "read_routes": result["smoke"]["read_routes"], "workload_mutation_smoke": result["workload_mutation_smoke"], "fixture_discard_required": result["fixture_discard_required"], "output": str(args.output)}))
        return 0
    except ActorTokenInventoryError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        suffix = (
            "; discard and recreate the disposable fixture because a mutation may have reached the API"
            if args.smoke_workload_mutations
            else ""
        )
        print(
            f"ERROR: actor token provisioning failed ({type(error).__name__}); "
            f"sensitive details were suppressed{suffix}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
