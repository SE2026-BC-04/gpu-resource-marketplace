"""Build or verify a detached inventory of a staged nonsecret A07D bundle.

Source and tree are supplied by CI. Integrity alone establishes neither
artifact provenance nor completeness against G-RC1..8 or release approval.
"""
import argparse
import hashlib
import json
import re
import stat
import subprocess
from pathlib import Path


def _verify_git_tree(repository: Path, source: str, tree: str) -> None:
    if not repository.is_dir():
        raise ValueError("Git repository is required")
    try:
        actual = subprocess.check_output(
            ["git", "rev-parse", "--verify", f"{source}^{{tree}}"],
            cwd=repository,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError("source revision is not available in the supplied Git repository") from error
    if actual != tree:
        raise ValueError("source revision and tree do not match")


def inventory(root: Path, source: str, tree: str, repository: Path | None = None) -> bytes:
    if not all(re.fullmatch("[0-9a-f]{40}", v) for v in (source, tree)):
        raise ValueError("expected full Git source and tree IDs")
    if repository is not None:
        _verify_git_tree(repository, source, tree)
    files = {}
    reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)

    def visit(path: Path) -> None:
        meta = path.lstat()
        if getattr(meta, "st_file_attributes", 0) & reparse_point:
            raise ValueError("reparse point in bundle")
        if stat.S_ISDIR(meta.st_mode):
            for child in path.iterdir():
                visit(child)
        elif stat.S_ISREG(meta.st_mode):
            with path.open("rb") as stream:
                files[path.relative_to(root).as_posix()] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
        else:
            raise ValueError("link or special file in bundle")

    if not root.is_dir():
        raise ValueError("expected staged directory")
    visit(root)
    if not files:
        raise ValueError("empty bundle")
    data = {
        "schema": "gpm.a07d.inventory.v1",
        "disposition": "INVENTORY_ONLY",
        "source": source,
        "tree": tree,
        "sha256": files,
    }
    return (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode()


def verify(
    root: Path,
    source: str,
    tree: str,
    manifest: bytes,
    digest: str,
    repository: Path | None = None,
) -> None:
    if hashlib.sha256(manifest).hexdigest() != digest:
        raise ValueError("inventory differs from external SHA-256")
    if inventory(root, source, tree, repository) != manifest:
        raise ValueError("source, tree or artifact set differs")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--verify", metavar="TRUSTED_SHA256")
    args = parser.parse_args()
    if args.manifest.resolve().is_relative_to(args.root.resolve()):
        parser.error("store inventory outside the bundle")
    try:
        if args.verify is not None:
            verify(
                args.root,
                args.source,
                args.tree,
                args.manifest.read_bytes(),
                args.verify,
                args.repository,
            )
            print("Inventory matches")
        else:
            data = inventory(args.root, args.source, args.tree, args.repository)
            with args.manifest.open("xb") as output:
                output.write(data)
            print(hashlib.sha256(data).hexdigest())
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
