"""Real SeaweedFS fixtures for the B-S3 gate. No mocks: every test talks to the pinned container."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

HERE = Path(__file__).resolve().parent
COMPOSE_FILE = HERE.parent / "compose.yaml"
BUCKET = "gpm-compat"
VERSIONED_BUCKET = "gpm-compat-ver"
LOCK_BUCKET = "gpm-compat-lock"
SCRATCH_BUCKET = "gpm-compat-scratch"
STAGING = "staging"
FINAL = "final"


@dataclass(frozen=True)
class Identity:
    name: str
    access_key: str
    secret_key: str


def _identity(name: str) -> Identity:
    return Identity(name, "AK" + secrets.token_hex(8).upper(), secrets.token_hex(24))


def _render_s3_config(identities: dict[str, Identity]) -> dict:
    def entry(ident: Identity, actions: list[str]) -> dict:
        return {
            "name": ident.name,
            "credentials": [{"accessKey": ident.access_key, "secretKey": ident.secret_key}],
            "actions": actions,
        }

    def scoped(who: str) -> list[str]:
        actions = []
        for bucket in (BUCKET, VERSIONED_BUCKET):
            actions += [f"{verb}:{bucket}/{STAGING}/{who}/*" for verb in ("Read", "Write", "List", "Tagging")]
            actions += [f"Read:{bucket}/{FINAL}/{who}/*", f"List:{bucket}/{FINAL}/{who}/*"]
        return actions

    return {
        "identities": [
            entry(identities["backend"], ["Admin", "Read", "Write", "List", "Tagging"]),
            entry(identities["tenant_a"], scoped("a")),
            entry(identities["tenant_b"], scoped("b")),
            # Candidate runtime credential: object verbs on the two data buckets, no Admin.
            entry(identities["service"], [f"{verb}:{b}" for b in (BUCKET, VERSIONED_BUCKET, LOCK_BUCKET)
                                          for verb in ("Read", "Write", "List", "Tagging")]),
            entry(identities["reader"], [f"Read:{BUCKET}", f"List:{BUCKET}"]),
        ]
    }


class Backend:
    """Handle on one disposable Compose project holding the pinned SeaweedFS."""

    def __init__(self, project: str, config_dir: Path, identities: dict[str, Identity]) -> None:
        self.project = project
        self.config_dir = config_dir
        self.identities = identities
        self.env = {
            **os.environ,
            "COMPOSE_PROJECT_NAME": project,
            "S3_CONFIG_DIR": str(config_dir),
        }

    def compose(self, *args: str, check: bool = True, timeout: int = 240) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE_FILE), *args],
            env=self.env,
            check=check,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    @property
    def endpoint(self) -> str:
        out = self.compose("port", "seaweedfs", "8333").stdout.strip()
        return "http://127.0.0.1:" + out.rsplit(":", 1)[1]

    def client(self, who: str, *, read_timeout: float = 30, connect_timeout: float = 5, retries: int = 1):
        ident = self.identities[who]
        return boto3.client(
            "s3",
            endpoint_url=self.endpoint,
            aws_access_key_id=ident.access_key,
            aws_secret_access_key=ident.secret_key,
            region_name="us-east-1",
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                read_timeout=read_timeout,
                connect_timeout=connect_timeout,
                retries={"max_attempts": retries, "mode": "standard"},
            ),
        )

    def wait_ready(self, deadline_s: float = 120) -> None:
        end = time.monotonic() + deadline_s
        client = self.client("backend", read_timeout=5, retries=1)
        last: Exception | None = None
        while time.monotonic() < end:
            try:
                client.list_buckets()
                return
            except (BotoCoreError, ClientError) as exc:
                last = exc
                time.sleep(1)
        raise RuntimeError(f"SeaweedFS S3 not ready within {deadline_s}s: {type(last).__name__}")

    def logs(self) -> str:
        return self.compose("logs", "--no-color", "--tail", "200", check=False).stdout


@pytest.fixture(scope="session")
def backend():
    # CI pins the project name so its cleanup step can remove exactly this run's resources and nothing else.
    project = os.environ.get("GPM_S3_COMPAT_PROJECT") or f"gpm-s3-compat-{secrets.token_hex(4)}"
    if not project.startswith("gpm-s3-compat-"):
        raise RuntimeError("GPM_S3_COMPAT_PROJECT must start with gpm-s3-compat-")
    identities = {n: _identity(n) for n in ("backend", "service", "tenant_a", "tenant_b", "reader")}
    with tempfile.TemporaryDirectory(prefix="gpm-s3-cfg-") as tmp:
        # The 0700 parent keeps other host users out. The bind-mounted child stays readable because the
        # container user differs from the host user; the per-run credentials are disposable fixtures.
        os.chmod(tmp, 0o700)
        cfg = Path(tmp) / "config"
        cfg.mkdir()
        (cfg / "s3.json").write_text(json.dumps(_render_s3_config(identities)), encoding="utf-8")
        os.chmod(cfg, 0o755)
        os.chmod(cfg / "s3.json", 0o644)  # container user must read it; secrets are per-run and disposable
        be = Backend(project, cfg, identities)
        try:
            be.compose("up", "-d", "--wait", "--wait-timeout", "120")
            be.wait_ready()
            admin = be.client("backend")
            for bucket in (BUCKET, VERSIONED_BUCKET, SCRATCH_BUCKET):
                admin.create_bucket(Bucket=bucket)
            admin.create_bucket(Bucket=LOCK_BUCKET, ObjectLockEnabledForBucket=True)
            admin.put_bucket_versioning(Bucket=VERSIONED_BUCKET, VersioningConfiguration={"Status": "Enabled"})
            yield be
        finally:
            be.compose("down", "--volumes", "--remove-orphans", check=False)


@pytest.fixture()
def admin(backend):
    return backend.client("backend")


@pytest.fixture()
def service(backend):
    """Non-Admin object credential: the candidate runtime identity."""
    return backend.client("service")


@pytest.fixture()
def tenant_a(backend):
    return backend.client("tenant_a")


@pytest.fixture()
def tenant_b(backend):
    return backend.client("tenant_b")


@pytest.fixture()
def reader(backend):
    return backend.client("reader")


@pytest.fixture()
def key():
    """Unique object suffix so tests never collide inside the shared bucket."""
    return secrets.token_hex(6)


def error_code(exc: ClientError) -> str:
    return exc.response.get("Error", {}).get("Code", "")


def status(exc: ClientError) -> int:
    return exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)


def sha256_hex(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def http(method: str, url: str, data: bytes | None = None, headers: dict | None = None) -> int:
    """Raw HTTP without any S3 SDK, to observe exactly what an unauthenticated caller gets."""
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
