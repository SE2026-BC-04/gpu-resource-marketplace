from __future__ import annotations

from pathlib import Path

from tools.ci.route_checks import (
    MANAGER_FAST_TEST_PATHS,
    classify_run,
    manager_fast_test_paths,
)


def test_manager_fast_ci_suite_is_explicit_and_excludes_integration_tests() -> None:
    root = Path(__file__).resolve().parents[2]
    assert "backend/tests/test_manager_fast_ci.py" in MANAGER_FAST_TEST_PATHS
    assert all(test_path.startswith("backend/tests/test_manager_") for test_path in MANAGER_FAST_TEST_PATHS)
    assert all("postgres" not in test_path.lower() for test_path in MANAGER_FAST_TEST_PATHS)
    assert all((root / test_path).is_file() for test_path in manager_fast_test_paths(root))


def test_manager_fast_ci_includes_the_current_111_outbox_unit_regressions() -> None:
    expected = {
        "backend/tests/test_manager_outbox_claim_runtime.py",
        "backend/tests/test_manager_outbox_executor.py",
        "backend/tests/test_manager_outbox_repair_runtime.py",
        "backend/tests/test_manager_db_ownership_composition.py",
    }
    assert expected <= set(MANAGER_FAST_TEST_PATHS)


def test_manager_fast_ci_selects_the_complete_allowlist_subset_present_in_this_checkout() -> None:
    root = Path(__file__).resolve().parents[2]
    expected = tuple(
        path for path in MANAGER_FAST_TEST_PATHS if (root / path).is_file()
    )
    assert manager_fast_test_paths(root) == expected


def test_manager_fast_selector_is_stable_for_partial_checkouts(tmp_path: Path) -> None:
    selected = (
        "backend/tests/test_manager_outbox_executor.py",
        "backend/tests/test_manager_resource_admission.py",
    )
    for test_path in reversed(selected):
        path = tmp_path / test_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    assert manager_fast_test_paths(tmp_path) == tuple(
        test_path for test_path in MANAGER_FAST_TEST_PATHS if test_path in selected
    )


def test_manager_test_checkpoint_routes_to_manager_fast_only() -> None:
    mode, selected_lanes = classify_run(
        "pull_request",
        draft=True,
        action="synchronize",
        paths=("backend/tests/test_manager_fast_ci.py",),
    )

    assert mode == "fast"
    assert selected_lanes == frozenset({"manager"})
