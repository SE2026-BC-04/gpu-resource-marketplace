"""Conservative changed-path routing for draft Fast CI."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

LANES = ("backend", "manager", "simulator", "frontend")
FAST_ONLY_JOBS = ("backend-fast", "manager-fast")
FAST_JOB_BY_LANE = {
    "backend": "backend-fast",
    "manager": "manager-fast",
    "simulator": "simulator",
    "frontend": "frontend",
}
FULL_GATE_JOBS = (
    "route",
    "validate",
    "backend-postgres",
    "simulator",
    "frontend",
    "storage-s3-compat",
    "contracts-foundry",
    "compose-integration",
    "image-archive-roundtrip",
    "local-setup-powershell",
)

# This explicit suite stays in the locked backend environment and avoids PostgreSQL,
# browser, and whole-repository test entry points. Unknown Manager tests route Full.
MANAGER_FAST_TEST_PATHS = (
    "backend/tests/test_manager_allocation_outcome_policy.py",
    "backend/tests/test_manager_bounded_executor.py",
    "backend/tests/test_manager_config.py",
    "backend/tests/test_manager_executor_lifecycle.py",
    "backend/tests/test_manager_fifo_policy.py",
    "backend/tests/test_manager_finalization.py",
    "backend/tests/test_manager_finalization_resource_adapter.py",
    "backend/tests/test_manager_resource_admission.py",
    "backend/tests/test_manager_supervisor.py",
    "backend/tests/test_manager_fast_ci.py",
    # These unit-only Outbox claim/runtime regressions are part of Agent C's #111 consumer.
    "backend/tests/test_manager_outbox_claim_runtime.py",
    "backend/tests/test_manager_outbox_executor.py",
    "backend/tests/test_manager_outbox_repair_runtime.py",
    "backend/tests/test_manager_db_ownership_composition.py",
)
_MANAGER_TEST_SET = frozenset(MANAGER_FAST_TEST_PATHS)

# A small DB/browser-free backend regression suite for Draft Fast CI. Only the
# Jobs and Identity source areas have matching focused coverage here. Changes to
# API composition, Listings, persistence, verifier/key custody, migrations, or
# tests outside this explicit allowlist conservatively fall through to Full CI.
BACKEND_FAST_TEST_PATHS = (
    "backend/tests/test_identity_normalization.py",
    "backend/tests/test_identity_passwords.py",
    "backend/tests/test_identity_service.py",
    "backend/tests/test_identity_tokens.py",
    "backend/tests/test_jobs_cancel_foundation.py",
    "backend/tests/test_jobs_foundation.py",
    "backend/tests/test_jobs_reference.py",
    "backend/tests/test_jobs_submit_service.py",
    "backend/tests/test_signed_v1_redaction.py",
    "backend/tests/test_signed_v1_wire.py",
)
_BACKEND_TEST_SET = frozenset(BACKEND_FAST_TEST_PATHS)

_BACKEND_FAST_SOURCE_PREFIXES = (
    "backend/src/gpu_marketplace/identity/",
    "backend/src/gpu_marketplace/jobs/",
)


def validate_manual_target(event: str, requested: str, actual: str) -> None:
    if event != "workflow_dispatch":
        return
    if not re.fullmatch(r"[0-9a-f]{40}", requested):
        raise ValueError("manual full CI requires an exact lowercase 40-character commit SHA")
    if actual != requested:
        raise ValueError("manual full CI checkout does not match requested SHA")


def manager_fast_test_paths(root: Path = Path(".")) -> tuple[str, ...]:
    """Return only allowlisted Manager tests present in this exact checkout."""
    return tuple(path for path in MANAGER_FAST_TEST_PATHS if (root / path).is_file())


def backend_fast_test_paths(root: Path = Path(".")) -> tuple[str, ...]:
    """Return only the explicit DB/browser-free Backend tests in this checkout."""
    return tuple(path for path in BACKEND_FAST_TEST_PATHS if (root / path).is_file())


def checkpoint_paths(
    before_sha: str, after_sha: str, *, expected_head_sha: str
) -> list[str] | None:
    """Return the whole pushed commit range; uncertainty or force-push falls back to Full CI."""
    if (
        not re.fullmatch(r"[0-9a-f]{40}", before_sha)
        or before_sha == "0" * 40
        or not re.fullmatch(r"[0-9a-f]{40}", after_sha)
        or after_sha != expected_head_sha
    ):
        return None
    try:
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", before_sha, after_sha],
            check=True,
            capture_output=True,
            text=True,
        )
        return subprocess.check_output(
            ["git", "diff", "--name-only", "--no-renames", before_sha, after_sha],
            text=True,
        ).splitlines()
    except (OSError, subprocess.CalledProcessError):
        return None


def _lane_for_path(path: str) -> str | None:
    normalized = path.replace("\\", "/")
    parts = normalized.split("/")
    if (
        len(parts) < 2
        or normalized.startswith("/")
        or any(part in ("", ".", "..") for part in parts)
        or any("lock" in part.lower() for part in parts)
    ):
        return None

    if normalized.startswith("backend/src/gpu_marketplace/manager/"):
        return "manager"
    if normalized in _MANAGER_TEST_SET:
        return "manager"
    if normalized.startswith(_BACKEND_FAST_SOURCE_PREFIXES) or normalized in _BACKEND_TEST_SET:
        return "backend"
    if normalized.startswith(("simulator/src/", "simulator/tests/")):
        return "simulator"
    if normalized.startswith(("frontend/src/", "frontend/tests/")):
        return "frontend"
    return None


def classify_run(
    event: str,
    *,
    draft: bool,
    action: str,
    paths: Sequence[str] | None,
) -> tuple[str, frozenset[str]]:
    """Route only a known, single-lane synchronize checkpoint to non-gating Fast CI."""
    if event != "pull_request" or not draft or action != "synchronize":
        return "full", frozenset(LANES)
    if not paths:
        return "full", frozenset(LANES)

    selected = frozenset(_lane_for_path(path) for path in paths)
    if None in selected or len(selected) != 1:
        return "full", frozenset(LANES)
    return "fast", frozenset(selected)  # type: ignore[arg-type]


def quality_gate_failures(
    mode: str,
    selected_lanes: set[str] | frozenset[str],
    results: Mapping[str, str],
) -> dict[str, dict[str, str]]:
    """Check actual job conclusions against the exact lane selected by the router."""
    if mode == "fast":
        expected = {name: "skipped" for name in FULL_GATE_JOBS}
        expected["route"] = "success"
        expected.update({job: "skipped" for job in FAST_ONLY_JOBS})
        for lane in selected_lanes:
            job = FAST_JOB_BY_LANE.get(lane)
            if job is None:
                return {"route": {"expected": "known selected lane", "actual": lane}}
            expected[job] = "success"
    else:
        expected = {name: "success" for name in FULL_GATE_JOBS}
        expected.update({job: "skipped" for job in FAST_ONLY_JOBS})

    return {
        name: {"expected": wanted, "actual": results.get(name, "missing")}
        for name, wanted in expected.items()
        if results.get(name, "missing") != wanted
    }


def _write_output(mode: str, selected: frozenset[str]) -> None:
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"mode={mode}\n")
        output.writelines(f"{lane}={'true' if lane in selected else 'false'}\n" for lane in LANES)
        output.write("local_setup=false\n")


def main() -> int:
    event = os.environ.get("EVENT_NAME", "")
    requested = os.environ.get("EVENT_SHA", "")
    if event == "workflow_dispatch":
        actual = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        try:
            validate_manual_target(event, requested, actual)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc

    paths: list[str] | None = None
    is_draft_sync = (
        event == "pull_request"
        and os.environ.get("DRAFT", "false").lower() == "true"
        and os.environ.get("EVENT_ACTION", "") == "synchronize"
    )
    if is_draft_sync:
        paths = checkpoint_paths(
            os.environ.get("BEFORE_SHA", ""),
            os.environ.get("AFTER_SHA", ""),
            expected_head_sha=os.environ.get("HEAD_SHA", ""),
        )

    mode, selected = classify_run(
        event,
        draft=os.environ.get("DRAFT", "false").lower() == "true",
        action=os.environ.get("EVENT_ACTION", ""),
        paths=paths,
    )
    _write_output(mode, selected)
    print(
        f"CI mode: {mode}; checkpoint paths: "
        f"{len(paths) if paths is not None else 'unknown'}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
