"""Command-line entry point for verified image promotion."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from pathlib import Path

from tools.cd.publisher import DockerRunner, VerifiedImagePublisher, verify_archive


def _alembic_head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(Config(str(Path("backend/alembic.ini"))))
    heads = script.get_heads()
    if len(heads) != 1:
        raise ValueError("repository must have exactly one Alembic head")
    return heads[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--checksum", type=Path, required=True)
    parser.add_argument("--provenance", type=Path, required=True)
    parser.add_argument("--target-prefix", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verification-only", action="store_true")
    args = parser.parse_args(argv)
    env = os.environ
    try:
        if args.verification_only:
            registry = args.target_prefix.split("/", 1)[0].split(":", 1)[0]
            if registry not in {"localhost", "127.0.0.1", "::1"}:
                raise ValueError("verification-only mode is restricted to a loopback registry")
            push_attempts = 1
            login_user = login_token = None
        else:
            if env.get("GPM_REGISTRY_PUBLISH_ENABLED") != "true":
                raise ValueError("registry publication activation is not enabled")
            if env.get("GITHUB_EVENT_NAME") != "push" or env.get("GITHUB_REF") != "refs/heads/main":
                raise ValueError("registry publication is restricted to protected-main pushes")
            if env.get("GITHUB_REPOSITORY", "").lower() != "se2026-bc-04/gpu-resource-marketplace":
                raise ValueError("registry publication repository identity is not authorized")
            if not env.get("GPM_QUALITY_GATE_URL"):
                raise ValueError("successful required quality-gate evidence is missing")
            if not env.get("GPM_ARCHIVE_ROUNDTRIP_VERIFIED") == "true":
                raise ValueError("same-run archive round-trip evidence is missing")
            if not env.get("GPM_ARCHIVE_ARTIFACT_ID"):
                raise ValueError("same-run archive artifact identity is missing")
            if args.target_prefix != f"ghcr.io/{env['GITHUB_REPOSITORY'].lower()}":
                raise ValueError("registry package namespace differs from the approved repository packages")
            configured = env.get("GPM_REGISTRY_PUSH_ATTEMPTS", "")
            if not re.fullmatch(r"[1-9][0-9]?", configured):
                raise ValueError("an explicit positive registry push attempt limit is required")
            push_attempts = int(configured)
            login_user = env.get("GITHUB_ACTOR")
            login_token = env.get("GITHUB_TOKEN")
            if not login_user or not login_token:
                raise ValueError("scoped workflow registry credentials are unavailable")
        repository = env.get("GITHUB_REPOSITORY", "SE2026-BC-04/gpu-resource-marketplace").lower()
        # Actions uses GITHUB_SHA as the event's default ref; manual verification must
        # instead bind to the SHA that every checkout was required to test.
        sha = env.get("TESTED_COMMIT_SHA")
        tree = env.get("GPM_TESTED_TREE_SHA")
        run_id = env.get("GITHUB_RUN_ID")
        attempt = env.get("GITHUB_RUN_ATTEMPT")
        provenance, archive_digest = verify_archive(
            args.archive, args.checksum, args.provenance, repository=repository,
            tested_sha=sha or "", tested_tree=tree or "", run_id=run_id or "",
            run_attempt=attempt or "", event=env.get("GITHUB_EVENT_NAME", "push"),
            requested_sha=env.get("GPM_REQUESTED_COMMIT_SHA") or None,
        )
        provenance["archive_artifact_id"] = env.get("GPM_ARCHIVE_ARTIFACT_ID")
        provenance["provenance_sha256"] = hashlib.sha256(
            args.provenance.read_bytes()
        ).hexdigest()
        source_context = {
            "source_commit_sha": provenance["source_commit_sha"],
            "source_tree_sha": provenance["source_tree_sha"],
            "base_commit_sha": provenance.get("base_commit_sha"),
            "base_tree_sha": provenance.get("base_tree_sha"),
            "tested_merge_commit_sha": provenance.get("tested_merge_commit_sha"),
        }
        publisher = VerifiedImagePublisher(
            DockerRunner(), target_prefix=args.target_prefix,
            push_attempts=push_attempts, login_username=login_user,
            login_token=login_token,
        )
        record = publisher.publish(
            args.archive, provenance, archive_digest, output_manifest=args.output,
            source_context=source_context,
            quality_gate_url=env.get("GPM_QUALITY_GATE_URL", "LOCAL_DISPOSABLE_REGISTRY_TEST"),
            expected_alembic_head=_alembic_head(),
        )
        checksum = hashlib.sha256(args.output.read_bytes()).hexdigest()
        args.output.with_suffix(args.output.suffix + ".sha256").write_text(
            f"{checksum}  {args.output.name}\n", encoding="utf-8"
        )
        print(f"PASS: published and digest-verified {len(record['images'])} images; complete manifest written")
        return 0
    except Exception as exc:  # noqa: BLE001 - redact Docker and registry diagnostics from command output.
        print(f"FAIL: image promotion stopped ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
