"""Run one command against a disposable pinned SeaweedFS as the non-Admin ``service`` identity.

    uv run --project storage/s3-compat python storage/s3-compat/run_with_backend.py COMMAND...

The command receives ``GPM_STORAGE_TEST_S3_ENDPOINT``, ``_ACCESS_KEY``, ``_SECRET_KEY`` and ``_BUCKET`` (versioned).
The admin identity only creates that bucket. The Compose project, its volume and the credentials live for one run.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "tests"))

from conftest import VERSIONED_BUCKET, Backend, _identity, _render_s3_config  # noqa: E402


def main(command: list[str]) -> int:
    if not command:
        raise SystemExit("usage: run_with_backend.py COMMAND...")
    project = os.environ.get("GPM_S3_BACKEND_PROJECT") or f"gpm-s3-compat-{secrets.token_hex(4)}"
    if not project.startswith("gpm-s3-compat-"):
        raise SystemExit("GPM_S3_BACKEND_PROJECT must start with gpm-s3-compat-")
    identities = {name: _identity(name) for name in ("backend", "service", "tenant_a", "tenant_b", "reader")}
    with tempfile.TemporaryDirectory(prefix="gpm-s3-cfg-") as tmp:
        os.chmod(tmp, 0o700)  # same layout as tests/conftest.py: only the mounted child is readable
        config = Path(tmp) / "config"
        config.mkdir()
        (config / "s3.json").write_text(json.dumps(_render_s3_config(identities)), encoding="utf-8")
        os.chmod(config, 0o755)
        os.chmod(config / "s3.json", 0o644)
        backend = Backend(project, config, identities)
        try:
            backend.compose("up", "-d", "--wait", "--wait-timeout", "120")
            backend.wait_ready()
            admin = backend.client("backend")
            admin.create_bucket(Bucket=VERSIONED_BUCKET)
            admin.put_bucket_versioning(Bucket=VERSIONED_BUCKET, VersioningConfiguration={"Status": "Enabled"})
            service = identities["service"]
            variables = {
                "ENDPOINT": backend.endpoint,
                "ACCESS_KEY": service.access_key,
                "SECRET_KEY": service.secret_key,
                "BUCKET": VERSIONED_BUCKET,
            }
            environment = os.environ | {f"GPM_STORAGE_TEST_S3_{name}": value for name, value in variables.items()}
            return subprocess.run(command, env=environment).returncode
        finally:
            backend.compose("down", "--volumes", "--remove-orphans", check=False)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
