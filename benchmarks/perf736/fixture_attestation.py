"""Fail-closed validation for PERF-736 restored-fixture/API identity receipts."""
from __future__ import annotations

import ctypes
import hashlib
import os
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .fixture_provisioner import write_private_json


class FixtureAttestationError(RuntimeError):
    """Redacted refusal for stale, dirty, or unbound fixture evidence."""


_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_DB_NAME = re.compile(r"gpu_marketplace_perf736_test_[a-z0-9]{1,16}\Z")
_PROCESS_IDENTITY = re.compile(r"(?:linux|windows):[0-9]+\Z")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _fixture_state_directory() -> Path:
    if os.name == "nt":
        state_root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        state_dir = state_root / "SE2026-BC-04" / "gpu-resource-marketplace" / "perf736" / "dirty"
    else:
        state_root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
        state_dir = state_root / "gpu-resource-marketplace" / "perf736" / "dirty"
    try:
        state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if state_dir.is_symlink():
            raise OSError
        if os.name != "nt":
            os.chmod(state_dir, 0o700)
            if state_dir.stat().st_mode & 0o077:
                raise OSError
        return state_dir.resolve(strict=True)
    except Exception:
        raise FixtureAttestationError("could not prepare the private persistent PERF736 state directory") from None


def fixture_dirty_marker_path(database_lineage_sha256: str) -> Path:
    """Return a persistent per-user dirty guard stable across PostgreSQL restarts."""
    if _SHA256.fullmatch(database_lineage_sha256) is None:
        raise FixtureAttestationError("fixture database lineage digest is invalid")
    return _fixture_state_directory() / f"perf736-fixture-{database_lineage_sha256}.dirty"


def process_is_alive(pid: int) -> bool:
    if type(pid) is not int or pid < 1:
        return False
    if os.name == "nt":
        # Windows os.kill(pid, 0) calls TerminateProcess; use the existing
        # read-only process query and fail closed if it cannot be inspected.
        return process_start_identity(pid) is not None
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


def process_start_identity(pid: int) -> str | None:
    """Return an OS process-generation token; fail closed on unsupported hosts."""
    if type(pid) is not int or pid < 1:
        return None
    if sys.platform == "linux":
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
            close = stat.rfind(")")
            if close < 0:
                return None
            fields = stat[close + 2:].split()
            start_ticks = fields[19]
            return f"linux:{start_ticks}" if start_ticks.isdecimal() else None
        except (OSError, IndexError, UnicodeError):
            return None
    if os.name == "nt":
        try:
            from ctypes import wintypes

            class _FileTime(ctypes.Structure):
                _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetProcessTimes.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(_FileTime),
                ctypes.POINTER(_FileTime),
                ctypes.POINTER(_FileTime),
                ctypes.POINTER(_FileTime),
            ]
            kernel.GetProcessTimes.restype = wintypes.BOOL
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle.restype = wintypes.BOOL
            handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return None
            try:
                created = _FileTime()
                exited = _FileTime()
                kernel_time = _FileTime()
                user_time = _FileTime()
                if not kernel.GetProcessTimes(
                    handle, ctypes.byref(created), ctypes.byref(exited),
                    ctypes.byref(kernel_time), ctypes.byref(user_time),
                ):
                    return None
                if exited.high or exited.low:
                    return None
                filetime = (created.high << 32) | created.low
                return f"windows:{filetime}"
            finally:
                kernel.CloseHandle(handle)
        except Exception:
            return None
    return None


def validate_replica_attestation(
    attestation: Mapping[str, Any],
    *,
    plan_sha256: str,
    fixture_sha256: str,
    base_urls: Sequence[str],
    require_live_processes: bool = True,
) -> None:
    """Bind exact restored snapshot and every requested URL to launched API children."""
    if (
        type(attestation) is not dict
        or attestation.get("schema") != "perf736.disposable-api-attestation.v2"
        or attestation.get("state") != "CLEAN"
        or attestation.get("fixture_plan_sha256") != plan_sha256
        or attestation.get("fixture_snapshot_sha256") != fixture_sha256
        or not isinstance(attestation.get("attestation_id"), str)
        or not attestation["attestation_id"]
    ):
        raise FixtureAttestationError("fixture API attestation is missing, dirty, or stale")
    database = attestation.get("database_identity")
    dirty_marker = attestation.get("dirty_marker")
    if (
        type(database) is not dict
        or not isinstance(database.get("database_name"), str)
        or _DB_NAME.fullmatch(database["database_name"]) is None
        or not isinstance(database.get("server_instance_sha256"), str)
        or _SHA256.fullmatch(database["server_instance_sha256"]) is None
        or not isinstance(database.get("database_lineage_sha256"), str)
        or _SHA256.fullmatch(database["database_lineage_sha256"]) is None
        or not isinstance(dirty_marker, str)
        or not (dirty_marker.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", dirty_marker))
    ):
        raise FixtureAttestationError("fixture API attestation has no verified disposable database identity")
    replicas = attestation.get("replicas")
    if (
        not isinstance(replicas, list)
        or len(replicas) != len(base_urls)
        or [row.get("base_url") for row in replicas if isinstance(row, dict)] != list(base_urls)
        or any(
            not isinstance(row, dict)
            or type(row.get("pid")) is not int
            or row["pid"] < 1
            or row.get("database_instance_sha256") != database["server_instance_sha256"]
            or not isinstance(row.get("process_start_identity"), str)
            or _PROCESS_IDENTITY.fullmatch(row["process_start_identity"]) is None
            for row in replicas
        )
    ):
        raise FixtureAttestationError("fixture API replica set is incomplete or mixed")
    if require_live_processes and any(
        not process_is_alive(row["pid"])
        or process_start_identity(row["pid"]) != row["process_start_identity"]
        for row in replicas
    ):
        raise FixtureAttestationError("a fixture API replica no longer matches the verified process generation")


def write_dirty_marker(path: str | Path, *, attestation_sha256: str, repository_root: str | Path) -> None:
    """Durably mark a fixture unusable before the first mutating request is sent."""
    if _SHA256.fullmatch(attestation_sha256) is None:
        raise FixtureAttestationError("fixture API attestation digest is invalid")
    destination = Path(path)
    root = Path(repository_root).resolve(strict=True)
    resolved = destination.resolve(strict=False)
    if (
        not destination.is_absolute()
        or resolved == root
        or root in resolved.parents
        or destination.exists()
        or destination.is_symlink()
        or not destination.parent.is_dir()
    ):
        raise FixtureAttestationError("fixture dirty marker must be a new private artifact outside the repository")
    try:
        write_private_json(destination, {
            "schema": "perf736.fixture-dirty.v1",
            "fixture_attestation_sha256": attestation_sha256,
            "state": "MUTATION_ATTEMPTED_DISCARD_REQUIRED",
        }, repository_root=root)
    except Exception:
        raise FixtureAttestationError("could not durably mark the fixture dirty before mutation") from None
