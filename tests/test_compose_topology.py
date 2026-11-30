import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

import yaml

ROOT = Path(__file__).resolve().parents[1]
_SMOKE_SPEC = importlib.util.spec_from_file_location(
    "gpu_marketplace_compose_smoke", ROOT / "tools" / "compose_smoke.py"
)
assert _SMOKE_SPEC is not None and _SMOKE_SPEC.loader is not None
compose_smoke = importlib.util.module_from_spec(_SMOKE_SPEC)
_SMOKE_SPEC.loader.exec_module(compose_smoke)
_JUNIT_SPEC = importlib.util.spec_from_file_location(
    "gpu_marketplace_junit_evidence", ROOT / "tools" / "verify_junit_evidence.py"
)
assert _JUNIT_SPEC is not None and _JUNIT_SPEC.loader is not None
junit_evidence = importlib.util.module_from_spec(_JUNIT_SPEC)
_JUNIT_SPEC.loader.exec_module(junit_evidence)


def test_compose_has_exactly_five_expected_services_and_isolated_networks() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert set(services) == {"frontend", "api", "manager", "simulator", "postgres"}
    assert set(services["simulator"]["networks"]) == {"app"}
    assert set(services["postgres"]["networks"]) == {"database", "postgres-host"}
    assert set(services["frontend"]["networks"]) == {"frontend"}
    assert set(services["api"]["networks"]) == {"app", "database", "api-host"}
    assert set(services["manager"]["networks"]) == {"app", "database"}
    assert services["postgres"]["ports"] == ["127.0.0.1:${POSTGRES_HOST_PORT:-5432}:5432"]
    networks = compose["networks"]
    assert networks["frontend"].get("internal", False) is False
    assert networks["api-host"].get("internal", False) is False
    assert networks["postgres-host"].get("internal", False) is False
    assert networks["app"]["internal"] is True
    assert networks["database"]["internal"] is True
    assert {name for name, config in services.items() if "postgres-host" in config["networks"]} == {"postgres"}
    assert "ports" not in services["simulator"]
    assert "volumes" not in services["simulator"]
    assert "env_file" not in services["simulator"]
    simulator_env = str(services["simulator"].get("environment", {})).lower()
    assert not any(word in simulator_env for word in ("database", "postgres", "password", "oracle"))


def test_simulator_has_no_database_driver_or_access_configuration() -> None:
    pyproject = (ROOT / "simulator" / "pyproject.toml").read_text(encoding="utf-8").lower()
    source = "\n".join(
        file.read_text(encoding="utf-8")
        for file in (ROOT / "simulator" / "src").rglob("*.py")
    ).lower()
    assert "sqlalchemy" not in pyproject and "psycopg" not in pyproject and "alembic" not in pyproject
    assert "database_url" not in source and "postgres" not in source


def test_frontend_compose_builds_production_bundle_for_selected_api_host_port() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    frontend = compose["services"]["frontend"]
    dockerfile = (ROOT / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    production_server = (ROOT / "frontend" / "server.mjs").read_text(encoding="utf-8")

    assert frontend["build"]["args"]["VITE_API_BASE_URL"] == "http://localhost:${API_HOST_PORT:-8000}"
    assert frontend["environment"]["GPU_MARKETPLACE_PUBLIC_API_URL"] == "${GPU_MARKETPLACE_PUBLIC_API_URL:-}"
    assert frontend["ports"] == ["127.0.0.1:${FRONTEND_HOST_PORT:-5173}:5173"]
    assert "AS build" in dockerfile and "AS runtime" in dockerfile
    assert "RUN npm run build" in dockerfile
    assert 'CMD ["node", "server.mjs"]' in dockerfile
    assert 'CMD ["npm", "run", "dev"' not in dockerfile
    assert "VITE_API_BASE_URL=${VITE_API_BASE_URL}" in dockerfile
    assert "GPU_MARKETPLACE_PUBLIC_API_URL" in production_server
    assert "runtime-config.js" in (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert (ROOT / "frontend" / "public" / "runtime-config.js").is_file()
    assert "file = indexFile;" in production_server
    assert '"Cache-Control": "no-store"' in production_server
    assert "Object.freeze" in production_server


def test_app_images_are_commit_tagged_and_api_manager_share_one_backend_build() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    services = compose["services"]

    assert services["api"]["image"] == "${GPM_IMAGE_NAMESPACE:-gpu-resource-marketplace}/backend:${GPM_IMAGE_TAG:-local}"
    assert services["manager"]["image"] == services["api"]["image"]
    assert services["manager"]["pull_policy"] == "never"
    assert "build" not in services["manager"]
    for service_name in ("frontend", "api", "simulator"):
        assert services[service_name]["pull_policy"] == "${GPM_PULL_POLICY:-build}"
        build = services[service_name]["build"]
        assert build["labels"]["org.opencontainers.image.source"] == (
            "https://github.com/SE2026-BC-04/gpu-resource-marketplace"
        )
        assert build["labels"]["org.opencontainers.image.revision"] == "${GPM_SOURCE_SHA:-local}"


def test_readme_local_setup_fails_fast_uses_root_alembic_config_and_syncs_runtime_dsns() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert ". .\\tools\\local_setup.ps1" in readme
    assert "Invoke-LocalSetupNativeCommand -Step 'Runtime role bootstrap'" in readme
    assert "Invoke-LocalSetupNativeCommand -Step 'Alembic migration to head'" in readme
    assert "alembic -c backend/alembic.ini upgrade head" in readme
    migration_readme = (ROOT / "backend" / "migrations" / "README.md").read_text(encoding="utf-8")
    assert "--project backend --locked alembic -c backend/alembic.ini upgrade head" in migration_readme
    assert "Set-LocalRuntimeDatabaseUrls -EnvPath .env" in readme
    assert "docker compose --env-file .env config --format json" in readme
    assert "gpm_api_app" in readme and "gpm_manager_app" in readme


def test_compose_smoke_verifies_native_session_users_owner_and_restart_persistence() -> None:
    smoke = (ROOT / "tools" / "compose_smoke.py").read_text(encoding="utf-8")

    assert "SELECT current_user, session_user" in smoke
    assert "pg_get_userbyid(datdba)" in smoke
    assert "has_database_privilege(current_user,current_database(),'CREATE')" in smoke
    assert "has_schema_privilege(current_user,'public','CREATE')" in smoke
    assert "verify_runtime_roles_from_host" in smoke
    assert '"down", "--remove-orphans"' in smoke
    assert "verify_restart_persistence" in smoke


def test_compose_smoke_verifies_runtime_api_url_and_standalone_manager_build() -> None:
    smoke = (ROOT / "tools" / "compose_smoke.py").read_text(encoding="utf-8")

    assert '"GPU_MARKETPLACE_PUBLIC_API_URL": runtime_api_url' in smoke
    assert '"/runtime-config.js"' in smoke
    assert 'runtime_headers.get("cache-control") != "no-store"' in smoke
    assert "verify_standalone_manager(set(ports.values()))" in smoke
    assert '"build", "api", process_env=manager_process_env' in smoke
    assert '"--no-build"' in smoke
    assert "local_images_before.issubset(local_images_after)" in smoke


def test_junit_evidence_rejects_missing_report(tmp_path: Path, monkeypatch) -> None:
    missing = tmp_path / "missing.xml"
    monkeypatch.setattr(sys, "argv", ["verify_junit_evidence.py", str(missing), "race suite"])

    with pytest.raises(SystemExit, match="required JUnit report is missing"):
        junit_evidence.main()


@pytest.mark.parametrize(
    ("case_xml", "diagnostic"),
    [
        ("<testsuite tests='0' />", "collected zero tests"),
        (
            "<testsuite tests='1'><testcase name='race'><skipped /></testcase></testsuite>",
            "1 skipped",
        ),
        (
            "<testsuite tests='1'><testcase name='race'><failure /></testcase></testsuite>",
            "1 failed",
        ),
        (
            "<testsuite tests='1'><testcase name='race'><error /></testcase></testsuite>",
            "1 errors",
        ),
    ],
)
def test_junit_evidence_rejects_empty_skipped_failed_and_error_suites(
    tmp_path: Path, monkeypatch, case_xml: str, diagnostic: str
) -> None:
    report = tmp_path / "race.xml"
    report.write_text(case_xml, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["verify_junit_evidence.py", str(report), "race suite"])

    with pytest.raises(SystemExit, match=diagnostic):
        junit_evidence.main()


def test_junit_evidence_records_per_round_counts(tmp_path: Path, monkeypatch) -> None:
    report = tmp_path / "race.xml"
    summary = tmp_path / "summary.md"
    report.write_text(
        "<testsuite tests='2'><testcase name='race-a'/><testcase name='race-b'/></testsuite>",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "argv", ["verify_junit_evidence.py", str(report), "race suite"])
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("CONCURRENCY_ROUND", "3")

    assert junit_evidence.main() == 0
    assert summary.read_text(encoding="utf-8") == "| 3 | race suite | 2 | 0 | 0 | 0 |\n"


def test_smoke_env_file_is_not_overridden_by_ambient_process_values(
    tmp_path: Path, monkeypatch
) -> None:
    env_file = tmp_path / "smoke.env"
    env_file.write_text(
        "GPU_MARKETPLACE_LISTING_CURSOR_SECRET=smoke-cursor-key\n"
        "POSTGRES_HOST_PORT=45678\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GPU_MARKETPLACE_LISTING_CURSOR_SECRET", "ambient-ci-key")
    monkeypatch.setenv("POSTGRES_HOST_PORT", "5432")
    captured: dict[str, object] = {}

    def capture_run(command, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(compose_smoke.subprocess, "run", capture_run)
    compose_smoke.compose(env_file, "isolated-smoke", "config")

    child_env = captured["env"]
    assert isinstance(child_env, dict)
    assert "GPU_MARKETPLACE_LISTING_CURSOR_SECRET" not in child_env
    assert "POSTGRES_HOST_PORT" not in child_env


def test_smoke_uses_a_project_scoped_local_image_namespace(tmp_path: Path, monkeypatch) -> None:
    env_file = tmp_path / "smoke.env"
    env_file.write_text("POSTGRES_HOST_PORT=45678\n", encoding="utf-8")
    monkeypatch.delenv("GPM_IMAGE_NAMESPACE", raising=False)
    monkeypatch.delenv("GPM_IMAGE_TAG", raising=False)
    captured: dict[str, object] = {}

    def capture_run(command, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(compose_smoke.subprocess, "run", capture_run)
    compose_smoke.compose(env_file, "isolated-smoke", "config")

    child_env = captured["env"]
    assert isinstance(child_env, dict)
    assert child_env["GPM_IMAGE_NAMESPACE"] == "gpu-marketplace-smoke/isolated-smoke"
    assert child_env["GPM_IMAGE_TAG"] == "local"


def test_smoke_cleanup_removes_only_its_local_images_and_preserves_ci_archive_images() -> None:
    assert compose_smoke.smoke_cleanup_args({}) == (
        "down", "--volumes", "--remove-orphans", "--rmi", "all"
    )
    assert compose_smoke.smoke_cleanup_args(
        {"GPM_IMAGE_NAMESPACE": "ghcr.io/example/repo", "GPM_CI_ARTIFACT_DIR": "ci-artifacts"}
    ) == ("down", "--volumes", "--remove-orphans")
    assert compose_smoke.smoke_cleanup_args(
        {"GPM_IMAGE_NAMESPACE": "custom/team/repo"}
    ) == ("down", "--volumes", "--remove-orphans")


def test_compose_failure_diagnostics_redact_credentials_and_dsn_values(monkeypatch) -> None:
    output = (
        "POSTGRES_PASSWORD=database-secret\n"
        "POSTGRES_PASSWORD=runner-generated-secret\n"
        "could not connect to postgresql://app:database-secret@127.0.0.1/test"
    )
    monkeypatch.setenv("POSTGRES_PASSWORD", "runner-generated-secret")

    sanitized = compose_smoke.sanitize_diagnostics(
        output,
        {
            "POSTGRES_PASSWORD": "database-secret",
            "GPU_MARKETPLACE_DATABASE_URL": "postgresql://app:database-secret@127.0.0.1/test",
        },
    )

    assert "database-secret" not in sanitized
    assert "runner-generated-secret" not in sanitized
    assert "postgresql://app:database-secret@127.0.0.1/test" not in sanitized
    assert sanitized.count("[REDACTED]") == 3


def test_compose_failure_diagnostics_redact_ambient_ci_secrets(monkeypatch) -> None:
    monkeypatch.setenv("GPM_CI_MANAGER_DB_PASSWORD", "manager-secret-value")
    monkeypatch.setenv(
        "GPU_MARKETPLACE_MIGRATION_DATABASE_URL",
        "postgresql+psycopg://owner:manager-secret-value@127.0.0.1/test",
    )

    sanitized = compose_smoke.sanitize_diagnostics(
        "connection failed for postgresql+psycopg://owner:manager-secret-value@127.0.0.1/test",
        {},
    )

    assert "manager-secret-value" not in sanitized
    assert "postgresql+psycopg://owner:manager-secret-value@127.0.0.1/test" not in sanitized
