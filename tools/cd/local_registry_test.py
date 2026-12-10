"""Exercise the promotion code against a loopback-only disposable registry."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from tools.cd.publish_cli import main as publish_main


def main() -> int:
    prefix = os.environ.get("GPM_LOCAL_REGISTRY_PREFIX", "")
    if not re.fullmatch(r"(?:localhost|127\.0\.0\.1):[0-9]+/gpm-ci/[a-z0-9-]+", prefix):
        print("FAIL: test registry reference is not a loopback target", file=sys.stderr)
        return 1
    sha = os.environ.get("TESTED_COMMIT_SHA", "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        print("FAIL: exact tested commit SHA is unavailable", file=sys.stderr)
        return 1
    requested_sha = os.environ.get("GPM_REQUESTED_COMMIT_SHA") or None
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and requested_sha != sha:
        print("FAIL: manual registry verification is not bound to the exact requested SHA", file=sys.stderr)
        return 1
    temp_dir = Path(tempfile.mkdtemp(prefix="gpm-local-release-"))
    output = temp_dir / "release.json"
    try:
        code = publish_main([
            "--archive", "artifacts/compose-images.tar",
            "--checksum", "artifacts/compose-images.tar.sha256",
            "--provenance", "artifacts/image-provenance.json",
            "--target-prefix", prefix,
            "--output", str(output),
            "--verification-only",
        ])
        if code:
            return code
        release = json.loads(output.read_text(encoding="utf-8"))
        if len(release.get("images", [])) != 3:
            raise ValueError("local registry did not verify exactly three images")
        if release.get("tested_commit_sha") != sha:
            raise ValueError("local registry manifest lost source commit identity")
        if release.get("requested_commit_sha") != requested_sha:
            raise ValueError("local registry manifest lost requested-SHA provenance")
        print("PASS: loopback registry accepted and returned all three exact tested images by digest")
        return 0
    except Exception as exc:  # noqa: BLE001 - keep disposable registry diagnostics sanitized.
        print(f"FAIL: disposable registry test stopped ({type(exc).__name__})", file=sys.stderr)
        return 1
    finally:
        for service in ("frontend", "backend", "simulator"):
            reference = f"{prefix}-{service}:{sha}"
            subprocess.run(["docker", "image", "rm", reference], capture_output=True,
                           text=True, check=False)
        shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
