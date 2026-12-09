"""Publish only the three images contained in a verified Compose CI archive."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

SERVICES = ("frontend", "backend", "simulator")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_PUSH_DIGEST = re.compile(r"digest:\s*(sha256:[0-9a-f]{64})")
_MISSING_MANIFEST_MARKERS = ("manifest unknown", "no such manifest")


def _manifest_is_absent(result: subprocess.CompletedProcess[str]) -> bool:
    message = f"{result.stdout}\n{result.stderr}".lower()
    return any(marker in message for marker in _MISSING_MANIFEST_MARKERS)


class CommandRunner(Protocol):
    def run(self, args: list[str], *, input_text: str | None = None,
            check: bool = True) -> subprocess.CompletedProcess[str]: ...


class DockerRunner:
    def run(self, args: list[str], *, input_text: str | None = None,
            check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["docker", *args], input=input_text, text=True, capture_output=True,
            check=False,
        )
        if check and result.returncode:
            raise RuntimeError(f"Docker operation failed ({args[0]})")
        return result


def _image_info(runner: CommandRunner, ref: str) -> dict:
    result = runner.run(["image", "inspect", ref])
    values = json.loads(result.stdout)
    if not isinstance(values, list) or len(values) != 1:
        raise ValueError("Docker returned an unexpected image inspection result")
    item = values[0]
    return {
        "image_id": item.get("Id"),
        "config_digest": item.get("Id"),
        "revision": (item.get("Config", {}).get("Labels") or {}).get(
            "org.opencontainers.image.revision"
        ),
        "os": item.get("Os"),
        "architecture": item.get("Architecture"),
        "repo_digests": item.get("RepoDigests") or [],
    }


def _archive_references(path: Path) -> set[str]:
    with tarfile.open(path, "r") as archive:
        member = archive.extractfile("manifest.json")
        if member is None:
            raise ValueError("image archive is missing manifest.json")
        entries = json.load(member)
    references = {tag for item in entries for tag in (item.get("RepoTags") or [])}
    if len(entries) != 3 or len(references) != 3:
        raise ValueError("image archive must contain exactly three tagged images")
    return references


def verify_archive(archive: Path, checksum_file: Path, provenance_file: Path,
                   *, repository: str, tested_sha: str, tested_tree: str,
                   run_id: str, run_attempt: str, event: str = "push",
                   requested_sha: str | None = None) -> tuple[dict, str]:
    if not _SHA.fullmatch(tested_sha) or not re.fullmatch(r"[0-9a-f]{40}", tested_tree):
        raise ValueError("tested commit and tree must be full Git object IDs")
    if event not in {"push", "pull_request", "workflow_dispatch"} or not repository or not run_id or not run_attempt:
        raise ValueError("image verification requires a supported event and exact workflow identity")
    if event == "workflow_dispatch":
        if not _SHA.fullmatch(str(requested_sha or "")) or requested_sha != tested_sha:
            raise ValueError("manual verification requires the exact requested commit SHA")
    elif requested_sha is not None:
        raise ValueError("a requested commit SHA is only valid for manual workflow verification")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    expected_checksum = checksum_file.read_text(encoding="utf-8").split()[0]
    if digest != expected_checksum:
        raise ValueError("image archive checksum does not match its evidence")
    provenance = json.loads(provenance_file.read_text(encoding="utf-8"))
    required = {
        "event": event,
        "tested_commit_sha": tested_sha,
        "tested_tree_sha": tested_tree,
        "workflow_run_id": str(run_id),
        "workflow_run_attempt": str(run_attempt),
        "repository": repository.lower(),
        "provenance_schema_version": 2,
        "requested_commit_sha": requested_sha,
    }
    for key, value in required.items():
        if provenance.get(key) != value:
            raise ValueError(f"provenance field {key} does not match this workflow run")
    for key in ("source_tree_sha", "tested_tree_sha"):
        if not _SHA.fullmatch(str(provenance.get(key, ""))):
            raise ValueError(f"provenance field {key} is not a full Git tree SHA")
    if event in {"push", "workflow_dispatch"}:
        if (provenance.get("source_commit_sha") != tested_sha
                or provenance.get("base_commit_sha") is not None
                or provenance.get("base_tree_sha") is not None
                or provenance.get("tested_merge_commit_sha") is not None
                or provenance.get("tested_merge_tree_sha") is not None
                or provenance.get("source_tree_sha") != provenance.get("tested_tree_sha")):
            raise ValueError("push/manual provenance must identify its tested source without PR-only SHAs")
    else:
        if (not _SHA.fullmatch(str(provenance.get("source_commit_sha", "")))
                or not _SHA.fullmatch(str(provenance.get("base_commit_sha", "")))
                or not _SHA.fullmatch(str(provenance.get("base_tree_sha", "")))
                or provenance.get("tested_merge_commit_sha") != tested_sha
                or provenance.get("tested_merge_tree_sha") != provenance.get("tested_tree_sha")):
            raise ValueError("PR provenance must identify source, base, and tested merge commit separately")
    images = provenance.get("images")
    if not isinstance(images, list) or [item.get("service") for item in images] != list(SERVICES):
        raise ValueError("provenance must identify exactly the Frontend, Backend, and Simulator images")
    references = {item.get("reference") for item in images}
    expected_refs = {
        f"ghcr.io/{repository.lower()}/{service}:{tested_sha}" for service in SERVICES
    }
    if references != expected_refs or _archive_references(archive) != expected_refs:
        raise ValueError("archive and provenance do not contain the exact tested image references")
    for item in images:
        if not str(item.get("image_id", "")).startswith("sha256:"):
            raise ValueError("provenance image identity is invalid")
        if item.get("revision") != tested_sha:
            raise ValueError("image source label does not match the tested commit")
        if not item.get("os") or not item.get("architecture"):
            raise ValueError("image platform provenance is incomplete")
    return provenance, digest


class VerifiedImagePublisher:
    def __init__(self, runner: CommandRunner, *, target_prefix: str,
                 push_attempts: int, login_username: str | None = None,
                 login_token: str | None = None) -> None:
        if push_attempts < 1:
            raise ValueError("push attempt limit must be a positive explicit input")
        if not target_prefix or "@" in target_prefix or " " in target_prefix:
            raise ValueError("registry target prefix is invalid")
        self.runner = runner
        self.target_prefix = target_prefix.rstrip("/")
        self.push_attempts = push_attempts
        self.login_username = login_username
        self.login_token = login_token

    def _verify_identity(self, reference: str, expected: dict, revision: str) -> dict:
        actual = _image_info(self.runner, reference)
        for key in ("image_id", "revision", "os", "architecture"):
            expected_value = revision if key == "revision" else expected[key]
            if actual.get(key) != expected_value:
                raise ValueError(f"registry image identity mismatch ({key})")
        return actual

    def publish(self, archive: Path, provenance: dict, archive_sha256: str,
                *, output_manifest: Path, source_context: dict,
                quality_gate_url: str, expected_alembic_head: str | None) -> dict:
        if self.login_token:
            if not self.login_username:
                raise ValueError("registry username is required with a token")
            host = self.target_prefix.split("/", 1)[0]
            self.runner.run(["login", host, "--username", self.login_username,
                             "--password-stdin"], input_text=self.login_token)
        self.runner.run(["image", "load", "--input", str(archive)])
        tested_sha = provenance["tested_commit_sha"]
        released = []
        for source in provenance["images"]:
            service = source["service"]
            local_ref = source["reference"]
            target_package = f"{self.target_prefix}-{service}"
            target_tag = f"{target_package}:{tested_sha}"
            expected = {key: source[key] for key in ("image_id", "os", "architecture")}
            self._verify_identity(local_ref, expected, tested_sha)

            push_result = None
            existing_pull = self.runner.run(["pull", target_tag], check=False)
            if existing_pull.returncode == 0:
                self._verify_identity(target_tag, expected, tested_sha)
            else:
                if not _manifest_is_absent(existing_pull):
                    raise RuntimeError("registry tag state is unknown; refusing to publish over it")
                self.runner.run(["image", "tag", local_ref, target_tag])
                pushed = False
                for _attempt in range(self.push_attempts):
                    result = self.runner.run(["push", target_tag], check=False)
                    if result.returncode == 0:
                        pushed = True
                        push_result = result
                        break
                    # A failed response may follow a committed upload. Reconcile by reading the tag.
                    reconciled = self.runner.run(["pull", target_tag], check=False)
                    if reconciled.returncode == 0:
                        self._verify_identity(target_tag, expected, tested_sha)
                        pushed = True
                        break
                    if not _manifest_is_absent(reconciled):
                        raise RuntimeError("registry state is unknown after a failed image push")
                if not pushed:
                    raise RuntimeError("image push attempts exhausted; no complete release manifest was written")

            info = self._verify_identity(target_tag, expected, tested_sha)
            repo_prefix = f"{target_package}@"
            candidates = [item[len(repo_prefix):] for item in info["repo_digests"]
                          if item.startswith(repo_prefix)]
            if candidates:
                manifest_digest = candidates[0]
            else:
                # The successful push response is authoritative for an upload where Engine
                # does not populate RepoDigests until a pull.
                result = push_result
                match = _PUSH_DIGEST.search((result.stdout if result else "") or "")
                if not match:
                    raise RuntimeError("registry manifest digest could not be resolved")
                manifest_digest = match.group(1)
            if not _DIGEST.fullmatch(manifest_digest):
                raise ValueError("registry returned an invalid manifest digest")
            immutable_ref = f"{target_package}@{manifest_digest}"
            self.runner.run(["pull", immutable_ref])
            pulled = self._verify_identity(immutable_ref, expected, tested_sha)
            released.append({
                "service": service,
                "source_reference": local_ref,
                "tag_reference": target_tag,
                "digest_reference": immutable_ref,
                "manifest_digest": manifest_digest,
                "image_id": pulled["image_id"],
                "config_digest": pulled["config_digest"],
                "revision": tested_sha,
                "os": pulled["os"],
                "architecture": pulled["architecture"],
            })

        record = {
            "schema_version": 1,
            "event": provenance["event"],
            "repository": provenance["repository"],
            "source_commit_sha": source_context["source_commit_sha"],
            "requested_commit_sha": provenance.get("requested_commit_sha"),
            "source_tree_sha": source_context["source_tree_sha"],
            "base_commit_sha": source_context.get("base_commit_sha"),
            "base_tree_sha": source_context.get("base_tree_sha"),
            "tested_commit_sha": provenance["tested_commit_sha"],
            "tested_tree_sha": provenance["tested_tree_sha"],
            "tested_merge_commit_sha": source_context.get("tested_merge_commit_sha"),
            "tested_merge_tree_sha": provenance.get("tested_merge_tree_sha"),
            "workflow_run_id": provenance["workflow_run_id"],
            "workflow_run_attempt": provenance["workflow_run_attempt"],
            "workflow_url": provenance.get("workflow_url"),
            "quality_gate": {"name": "Required technical quality gate", "result": "success",
                              "url": quality_gate_url},
            "archive_sha256": archive_sha256,
            "archive_artifact_id": provenance.get("archive_artifact_id"),
            "provenance_sha256": provenance.get("provenance_sha256"),
            "provenance_schema_version": provenance["provenance_schema_version"],
            "created_at": datetime.now(UTC).isoformat(),
            "expected_alembic_head": expected_alembic_head,
            "images": released,
        }
        output_manifest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=output_manifest.parent,
                                         delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(record, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(output_manifest)
        return record
