"""The SBOM reconciliation hashes committed Git blobs, so a CRLF checkout cannot change them."""

import hashlib
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

SBOM = Path(__file__).resolve().parents[2] / "docs/development/handoffs/phase3/sbom"
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is required")


def _blobhash():
    spec = importlib.util.spec_from_file_location("blobhash", SBOM / "tools/blobhash.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.committed_blob_sha256


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], check=True, capture_output=True)


def _repo(tmp_path, autocrlf):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "core.autocrlf", autocrlf)
    return tmp_path


def test_hash_is_the_lf_blob_even_when_the_working_copy_is_crlf(tmp_path):
    repo = _repo(tmp_path, "true")
    f = repo / "lock.json"
    f.write_bytes(b'{"a": 1}\r\n')  # autocrlf=true stores this as an LF blob
    _git(repo, "add", "lock.json")
    _git(repo, "commit", "-qm", "x")
    f.unlink()
    _git(repo, "checkout", "--", "lock.json")  # materialises with CRLF on the autocrlf=true checkout
    blob = hashlib.sha256(b'{"a": 1}\n').hexdigest()
    assert _blobhash()(f) == blob
    if f.read_bytes() == b'{"a": 1}\r\n':  # git honoured CRLF checkout: working-copy bytes differ from the blob
        assert hashlib.sha256(f.read_bytes()).hexdigest() != blob


def test_hash_follows_the_blob_not_the_working_copy_when_no_conversion(tmp_path):
    repo = _repo(tmp_path, "false")
    f = repo / "lock.json"
    f.write_bytes(b"x\r\ny\r\n")  # stored verbatim with CRLF
    _git(repo, "add", "lock.json")
    _git(repo, "commit", "-qm", "x")
    f.write_bytes(b"changed\n")  # uncommitted edit must not matter
    assert _blobhash()(f) == hashlib.sha256(b"x\r\ny\r\n").hexdigest()


def test_untracked_file_is_an_error(tmp_path):
    repo = _repo(tmp_path, "false")
    (repo / "seed").write_text("s")
    _git(repo, "add", "seed")
    _git(repo, "commit", "-qm", "x")
    f = repo / "lock.json"
    f.write_text("{}")
    with pytest.raises(subprocess.CalledProcessError):
        _blobhash()(f)


def test_committed_reconciliation_records_the_blob_hash_of_each_lock_sbom():
    doc = json.loads((SBOM / "IMAGE_RECONCILIATION_D31.json").read_text(encoding="utf-8"))
    blobhash = _blobhash()
    for image in ("backend", "frontend", "simulator"):
        assert doc["images"][image]["lock_sbom_git_blob_sha256"] == blobhash(SBOM / f"{image}.lock.cdx.json")
