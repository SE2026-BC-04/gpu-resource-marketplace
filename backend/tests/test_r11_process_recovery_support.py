"""Unit checks for the non-root bind mounts used by the R11 E2E harness."""

from __future__ import annotations

import stat
from pathlib import Path

from tools.r11_process_recovery import (
    _MANAGER_SIGNER_PROBE,
    _make_container_readable_profile,
)


def test_generated_runtime_profile_is_readable_by_nonroot_container_uid(tmp_path):
    profile = tmp_path / "runtime.test-profile.json"
    profile.write_text('{"profile":"TEST_PROFILE"}', encoding="utf-8")
    profile.chmod(stat.S_IRUSR | stat.S_IWUSR)

    _make_container_readable_profile(profile)

    mode = stat.S_IMODE(profile.stat().st_mode)
    assert mode == 0o644
    assert mode & stat.S_IROTH
    assert not mode & stat.S_IWOTH


def test_manager_signer_probe_uses_production_readiness_path():
    compile(_MANAGER_SIGNER_PROBE, "<r11-manager-signer-probe>", "exec")
    assert "PostgresActiveWorkerKeyReadV1" in _MANAGER_SIGNER_PROBE
    assert "SignerProofHttpTransport" in _MANAGER_SIGNER_PROBE
    assert "SignerReadinessVerifier" in _MANAGER_SIGNER_PROBE
    assert "type(error).__name__" in _MANAGER_SIGNER_PROBE
    assert "type(current).__name__" in _MANAGER_SIGNER_PROBE
    assert "socket.create_connection" in _MANAGER_SIGNER_PROBE
    assert "getattr(current, 'errno', None)" in _MANAGER_SIGNER_PROBE
    assert "target.hostname" in _MANAGER_SIGNER_PROBE
    assert "print(error)" not in _MANAGER_SIGNER_PROBE


def test_r11_host_proxies_bind_the_exact_gateway_used_by_containers():
    root = Path(__file__).resolve().parents[2]
    overlay = (root / "compose.r11-process-recovery-test.yaml").read_text(encoding="utf-8")
    harness = (root / "tools/r11_process_recovery.py").read_text(encoding="utf-8")

    assert overlay.count("host.docker.internal:${R11_HOST_GATEWAY:") == 2
    assert '"R11_HOST_GATEWAY": gateway_ip' in harness
    assert '"host.docker.internal:host-gateway"' not in overlay


def test_r11_simulator_receives_only_the_generated_manager_dispatch_credential():
    root = Path(__file__).resolve().parents[2]
    overlay = (root / "compose.r11-process-recovery-test.yaml").read_text(encoding="utf-8")

    assert "SIMULATOR_MANAGER_DISPATCH_TOKEN:" in overlay
    assert "${GPU_MARKETPLACE_MANAGER_DISPATCH_TOKEN:?" in overlay
