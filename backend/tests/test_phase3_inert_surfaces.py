"""D9 (PR 338): the Phase 3 parts that land before their dependencies are not reachable from the running services.

Static checks over the source that is shipped: nothing constructs or calls them, the Manager process mounts no Phase 3
runner, the API imports none of them and the compose files start none of them. A change that mounts one of them must
change this file, in the open.
"""

from __future__ import annotations

import ast
from pathlib import Path
from uuid import uuid4

import pytest
from test_api_auth_mount import app_settings

from gpu_marketplace.api.app import create_app
from gpu_marketplace.disputes.comparison_ports import DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.reader_service import ROUTE as READER_ROUTE
from gpu_marketplace.disputes.verdict_provider import ProtectedVerdictProvider

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "backend/src/gpu_marketplace"
MODULES = {
    path.relative_to(SRC).as_posix(): ast.parse(path.read_text(encoding="utf-8"))
    for path in SRC.rglob("*.py")
}


def callers(name: str) -> set[str]:
    found = set()
    for module, tree in MODULES.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                target = node.func
                called = (
                    target.id
                    if isinstance(target, ast.Name)
                    else getattr(target, "attr", None)
                )
                if called == name:
                    found.add(module)
    return found


@pytest.mark.parametrize(
    "name",
    [
        "FaucetService",
        "create_postgres_faucet_finish_sweeper",
        "create_relay_finish_tail_cycle",
        "load_disposable_faucet_manifest_binding",
        "PostgresDisputeResolution",
        "HttpProtectedVerdictClient",
        "read_pinned_manifest",
    ],
)
def test_nothing_in_the_shipped_source_calls_an_unmounted_part(name: str) -> None:
    assert callers(name) == set()


@pytest.mark.parametrize(
    ("name", "allowed"),
    [
        (
            "FinishSweeper",
            {"manager/composition.py"},
        ),  # inside the factory nothing calls
        ("build_reader_app", {"disputes/reader_entrypoint.py"}),
        ("start_reader_app", {"disputes/reader_entrypoint.py"}),
        (
            "BoundedReferenceProvider",
            {
                "disputes/reader_entrypoint.py",
                "repositories/protected_reader_deadline.py",
            },
        ),
    ],
)
def test_an_unmounted_part_is_built_only_inside_its_own_module(
    name: str, allowed: set[str]
) -> None:
    assert callers(name) <= allowed


def test_the_manager_process_mounts_no_phase3_runner() -> None:
    values = [
        keyword.value
        for node in ast.walk(MODULES["manager/__main__.py"])
        if isinstance(node, ast.Call)
        for keyword in node.keywords
        if keyword.arg == "phase3_runner_factories"
    ]
    assert values and all(
        isinstance(value, ast.Constant) and value.value is None for value in values
    )


def test_the_api_imports_no_unmounted_part() -> None:
    unmounted = (
        "faucet",
        "disputes.reader",
        "dispute_resolution",
        "protected_reader",
        "pinned_manifest",
    )
    for module, tree in MODULES.items():
        if not module.startswith("api/"):
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                imported = [getattr(node, "module", None) or ""] + [
                    alias.name for alias in node.names
                ]
                assert not [
                    item for item in imported if any(part in item for part in unmounted)
                ], module


def test_the_built_api_serves_no_faucet_or_reader_route() -> None:
    paths = {
        getattr(route, "path", "")
        for route in create_app(app_settings(), database_probe=lambda: True).routes
    }
    assert "/health/ready" in paths  # the application really was built
    assert not [
        path
        for path in paths
        if path == READER_ROUTE or "faucet" in path or "evidence-reader" in path
    ]


@pytest.mark.parametrize(
    "launcher",
    [
        "compose.yaml",
        "compose.deploy.yaml",
        "backend/Dockerfile",
        "simulator/Dockerfile",
        "frontend/Dockerfile",
    ],
)
def test_nothing_that_starts_a_service_starts_a_reader_or_faucet(launcher: str) -> None:
    text = (ROOT / launcher).read_text(encoding="utf-8").lower()
    assert not [
        word for word in ("reader_entrypoint", "gpm_evidence", "faucet") if word in text
    ]


def test_without_an_evidence_source_no_verdict_is_made_up() -> None:
    subject = DisputeSubject(dispute_id=uuid4(), job_id=uuid4(), result_id=uuid4())
    assert ProtectedVerdictProvider().verdict(subject) == Refused(
        subject, Refusal.CAPABILITY_UNAVAILABLE
    )
