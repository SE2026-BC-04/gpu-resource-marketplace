"""T16 full disposable PostgreSQL and Chromium Manager journey.

The test starts the real five-service Compose composition. Local runs without
Docker or installed frontend browser dependencies are explicitly skipped; CI
must fail if its declared prerequisites are absent.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

_SMOKE_SPEC = importlib.util.spec_from_file_location(
    "gpu_marketplace_t16_runtime_smoke", TOOLS / "simulator_runtime_smoke.py"
)
assert _SMOKE_SPEC is not None and _SMOKE_SPEC.loader is not None
runtime_smoke = importlib.util.module_from_spec(_SMOKE_SPEC)
_SMOKE_SPEC.loader.exec_module(runtime_smoke)


def _missing_prerequisites() -> tuple[str, ...]:
    missing: list[str] = []
    docker = shutil.which("docker")
    if docker is None:
        missing.append("Docker CLI")
    else:
        try:
            probe = subprocess.run(
                [docker, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            missing.append("Docker engine")
        else:
            if probe.returncode != 0:
                missing.append("Docker engine")

    if shutil.which("node") is None:
        missing.append("Node.js")
    if not (FRONTEND / "node_modules" / "@playwright" / "test" / "cli.js").is_file():
        missing.append("installed frontend Playwright package")
    return tuple(missing)


def test_t16_full_five_service_browser_manager_journey() -> None:
    missing = _missing_prerequisites()
    if missing:
        reason = "T16 prerequisites unavailable: " + ", ".join(missing)
        if os.environ.get("CI", "").lower() == "true":
            pytest.fail(reason)
        pytest.skip(reason)

    assert runtime_smoke.run(browser=True) == 0
