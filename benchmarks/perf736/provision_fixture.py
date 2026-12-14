"""Seed deterministic identities and truthful terminal graphs in a disposable database."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Sequence

from gpu_marketplace.identity.passwords import ScryptPasswordHasher

from .fixture_database import (
    FixtureDatabaseError,
    create_fixture_engine,
    materialize_job_graphs,
    restore_identity_fixture,
)
from .fixture_provisioner import build_active_worker_manifest, validate_fixture_plan, write_private_json


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("TEST_PROFILE",), required=True)
    parser.add_argument("--phase", choices=("identities", "jobs"), required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--database-url-env", required=True)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--expected-role", required=True)
    parser.add_argument("--confirm-database", required=True)
    parser.add_argument("--expected-alembic-revision", required=True)
    parser.add_argument("--lock-timeout-ms", type=int, required=True)
    parser.add_argument("--statement-timeout-ms", type=int, required=True)
    parser.add_argument("--batch-size", type=int, required=True)
    parser.add_argument("--password-env")
    parser.add_argument("--worker-manifest-output", type=Path)
    parser.add_argument("--signer-source", type=Path)
    parser.add_argument("--verification-profile", type=Path)
    parser.add_argument("--snapshot-output", type=Path)
    return parser


def main(argv: Sequence[str] | None = None, *, env: dict[str, str] | None = None) -> int:
    args = _parser().parse_args(argv)
    environment = os.environ if env is None else env
    root = Path(__file__).resolve().parents[2]
    if args.profile != "TEST_PROFILE":
        print("ERROR: TEST_PROFILE_REQUIRED", file=sys.stderr)
        return 2
    database_url = environment.get(args.database_url_env)
    if not database_url:
        print("ERROR: FIXTURE_DATABASE_CONFIGURATION_REQUIRED", file=sys.stderr)
        return 2
    try:
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        validate_fixture_plan(plan)
        parsed_url, engine = create_fixture_engine(database_url)
        try:
            common = {
                "expected_database": args.expected_database,
                "expected_role": args.expected_role,
                "confirmation": args.confirm_database,
                "expected_alembic_revision": args.expected_alembic_revision,
                "lock_timeout_ms": args.lock_timeout_ms,
                "statement_timeout_ms": args.statement_timeout_ms,
                "batch_size": args.batch_size,
            }
            if args.phase == "identities":
                if not args.password_env or not args.worker_manifest_output:
                    raise FixtureDatabaseError("identity phase requires password environment and worker-manifest output")
                password = environment.get(args.password_env)
                if not password or len(password) < 16:
                    raise FixtureDatabaseError("disposable bootstrap password must be supplied out-of-band")
                # Hash with the same application hasher/profile used by the real Login service.
                password_hash = ScryptPasswordHasher().hash_password(password)
                counts = restore_identity_fixture(engine, parsed_url, plan, password_hash=password_hash, **common)
                manifest = build_active_worker_manifest(plan)
                write_private_json(args.worker_manifest_output, manifest, repository_root=root)
                print(json.dumps({"status": "IDENTITIES_READY", "counts": counts, "worker_manifest": str(args.worker_manifest_output)}))
                return 0

            if not args.signer_source or not args.verification_profile or not args.snapshot_output:
                raise FixtureDatabaseError("jobs phase requires registered signer source, explicit test verifier profile, and private snapshot output")
            profile = json.loads(args.verification_profile.read_text(encoding="utf-8"))
            callback = profile.get("callback") if profile.get("profile") == "TEST_PROFILE" else None
            if type(callback) is not dict or set(callback) != {
                "max_bytes", "max_depth", "lock_timeout_ms", "statement_timeout_ms", "max_in_flight", "shutdown_timeout_seconds"
            }:
                raise FixtureDatabaseError("explicit TEST_PROFILE verifier limits are missing")
            snapshot = materialize_job_graphs(
                engine,
                parsed_url,
                plan,
                args.signer_source,
                limits={"max_bytes": callback["max_bytes"], "max_depth": callback["max_depth"]},
                **common,
            )
            write_private_json(args.snapshot_output, snapshot, repository_root=root)
            print(json.dumps({"status": "JOB_GRAPHS_READY", "fixture_sha256": snapshot["sha256"], "row_counts": snapshot["summary"]["row_counts"], "snapshot": str(args.snapshot_output)}))
            return 0
        finally:
            engine.dispose()
    except FixtureDatabaseError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except Exception:
        print("ERROR: fixture provisioning failed; sensitive details were suppressed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
