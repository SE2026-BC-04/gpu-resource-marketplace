"""Unit checks for the non-root bind mounts used by the R11 E2E harness."""

from __future__ import annotations

import stat

from tools.r11_process_recovery import _make_container_readable_profile


def test_generated_runtime_profile_is_readable_by_nonroot_container_uid(tmp_path):
    profile = tmp_path / "runtime.test-profile.json"
    profile.write_text('{"profile":"TEST_PROFILE"}', encoding="utf-8")
    profile.chmod(stat.S_IRUSR | stat.S_IWUSR)

    _make_container_readable_profile(profile)

    mode = stat.S_IMODE(profile.stat().st_mode)
    assert mode == 0o644
    assert mode & stat.S_IROTH
    assert not mode & stat.S_IWOTH
