from __future__ import annotations

from pathlib import Path

from tools.ci.route_checks import MANAGER_FAST_TEST_PATHS


def test_manager_fast_ci_suite_is_explicit_and_excludes_integration_tests() -> None:
    root = Path(__file__).resolve().parents[2]
    assert "backend/tests/test_manager_fast_ci.py" in MANAGER_FAST_TEST_PATHS
    assert all((root / test_path).is_file() for test_path in MANAGER_FAST_TEST_PATHS)
    assert all(test_path.startswith("backend/tests/test_manager_") for test_path in MANAGER_FAST_TEST_PATHS)
    assert all("postgres" not in test_path.lower() for test_path in MANAGER_FAST_TEST_PATHS)
