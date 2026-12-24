"""Disposable local native runner. Only the cluster created in this temporary directory is stopped/deleted.

No credential is printed or persisted in repository files. Test-only logins are fixture-owned. No deployment step.
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import psycopg
from psycopg import sql


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pg-bin", type=Path, required=True)
    parser.add_argument(
        "--pytest-filter",
        help="Run only newly added cases without repeating valid native evidence",
    )
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="tv3-reader-0031-")).resolve()
    data = root / "data"
    password, token = secrets.token_hex(32), secrets.token_hex(32)
    pwfile = root / "owner-password"
    pwfile.write_text(password, encoding="utf-8")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    started = False

    def run(binary: str, *values: str) -> None:
        result = subprocess.run(
            [str(args.pg_bin / f"{binary}.exe"), *values],
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=45,
        )
        if result.returncode:
            # PostgreSQL output can include configuration details; expose only the closed failure.
            raise RuntimeError(f"{binary} failed (exit {result.returncode})")

    try:
        run(
            "initdb",
            "-D",
            str(data),
            "-U",
            "postgres",
            "--pwfile",
            str(pwfile),
            "--auth-local=trust",
            "--auth-host=scram-sha-256",
            "--encoding=UTF8",
            "--locale=C",
        )
        pwfile.unlink()
        with (data / "postgresql.conf").open("a", encoding="utf-8") as config:
            config.write(f"\nlisten_addresses='127.0.0.1'\nport={port}\n")
        run("pg_ctl", "-D", str(data), "-l", str(root / "server.log"), "-w", "start")
        started = True
        with psycopg.connect(
            host="127.0.0.1",
            port=port,
            user="postgres",
            password=password,
            dbname="postgres",
            autocommit=True,
        ) as connection:
            print(
                "DB version:",
                connection.execute("SHOW server_version").fetchone()[0],
                flush=True,
            )
            for database in ("gpm_disposable_test_cluster", "gpu_marketplace_test"):
                connection.execute(
                    sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database))
                )
            connection.execute(
                sql.SQL("COMMENT ON DATABASE gpm_disposable_test_cluster IS {}").format(
                    sql.Literal(token)
                )
            )
            connection.execute(
                "COMMENT ON DATABASE gpu_marketplace_test IS 'gpu-marketplace-disposable-test-db'"
            )
        env = os.environ.copy()
        env.update(
            {
                "GPU_MARKETPLACE_TEST_DATABASE_URL": f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/gpu_marketplace_test",
                "GPU_MARKETPLACE_TEST_CLUSTER_TOKEN": token,
                "GPU_MARKETPLACE_ALLOW_DESTRUCTIVE_DB_TESTS": "1",
            }
        )
        # The runner never inherits a production/development database authority into the tests.
        for key in (
            "GPU_MARKETPLACE_DATABASE_URL",
            "GPU_MARKETPLACE_MIGRATION_DATABASE_URL",
            "GPM_TEST_SHARD",
        ):
            env.pop(key, None)
        pytest_args = [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "tests/disputes/test_protected_reader_0031_native.py",
            "tests/disputes/test_reader_entrypoint_0031_native.py",
            "tests/disputes/test_reader_readiness_0031_native.py",
        ]
        if args.pytest_filter:
            pytest_args.extend(["-k", args.pytest_filter])
        result = subprocess.run(
            pytest_args,
            cwd=Path(__file__).resolve().parents[2],
            env=env,
            check=False,
        )
        return result.returncode
    finally:
        if started:
            run("pg_ctl", "-D", str(data), "-m", "fast", "-w", "stop")
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", port)) != 0, (
                "owned cluster port still open"
            )
        # Verify the resolved deletion target is the exact owned tempfile under the OS temporary directory.
        assert root.is_relative_to(
            Path(tempfile.gettempdir()).resolve()
        ) and root.name.startswith("tv3-reader-0031-")
        shutil.rmtree(root)
        assert not root.exists()
        print(
            "Cleanup PASS: owned cluster stopped, port closed, temporary data/log/password files removed.",
            flush=True,
        )


if __name__ == "__main__":
    raise SystemExit(main())
