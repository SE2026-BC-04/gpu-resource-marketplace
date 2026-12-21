"""Hash of the exact bytes Git stores for a committed file (the blob), independent of the working-copy line endings."""
import hashlib
import subprocess
from pathlib import Path


def committed_blob_sha256(path, rev="HEAD"):
    """SHA-256 of ``path`` as committed at ``rev``. Raises if the file is not tracked at that revision.

    The working copy is never read, so a CRLF checkout (core.autocrlf) cannot change the result.
    """
    path = Path(path).resolve()
    out = subprocess.run(["git", "-C", str(path.parent), "show", f"{rev}:./{path.name}"], capture_output=True, check=True)
    return hashlib.sha256(out.stdout).hexdigest()
