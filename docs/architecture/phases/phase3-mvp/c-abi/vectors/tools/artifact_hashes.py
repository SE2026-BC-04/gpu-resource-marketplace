"""Documentation tool: SHA-256 and size of every file under c-abi/, for ../../FREEZE_RECORD.md.

Not part of the application and not run by CI. Standard library and git only.

  python artifact_hashes.py            print the table
  python artifact_hashes.py --write    replace the table in FREEZE_RECORD.md
  python artifact_hashes.py --check    compare that table with the files; exit 1 on any difference

The file list is what git tracks, plus untracked files that are not ignored. Line endings are normalized to LF before
hashing, so a checkout with CRLF gives the committed values. FREEZE_RECORD.md holds the table and is left out.
"""
import hashlib
import pathlib
import subprocess
import sys

CABI = pathlib.Path(__file__).resolve().parents[2]
RECORD = CABI / "FREEZE_RECORD.md"
BEGIN, END = "<!-- artifacts:begin -->", "<!-- artifacts:end -->"


def rows():
    command = ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    listed = subprocess.run(command, cwd=CABI, check=True, capture_output=True).stdout.decode("utf-8")
    result = {}
    for name in sorted(set(filter(None, listed.split("\0")))):
        path = CABI / name
        if path == RECORD or not path.is_file():
            continue
        data = path.read_bytes().replace(b"\r\n", b"\n")
        result[name] = f"| `{name}` | `{hashlib.sha256(data).hexdigest()}` | {len(data)} |"
    return result


def main(arguments):
    if arguments not in ([], ["--write"], ["--check"]):
        print(__doc__)
        return 2
    current = rows()
    table = ["| File | SHA-256 | Bytes |", "|---|---|---|", *current.values()]
    if not arguments:
        print("\n".join(table))
        return 0
    text = RECORD.read_text(encoding="utf-8")
    head, rest = text.split(BEGIN, 1)
    recorded, tail = rest.split(END, 1)
    if arguments == ["--write"]:
        RECORD.write_text(head + BEGIN + "\n" + "\n".join(table) + "\n" + END + tail, encoding="utf-8", newline="\n")
        print(f"files={len(current)} written")
        return 0
    listed = {line.split("`")[1]: line for line in recorded.strip().splitlines()[2:]}
    different = sorted(name for name in set(current) | set(listed) if current.get(name) != listed.get(name))
    for name in different:
        state = "NOT_IN_RECORD" if name not in listed else "MISSING_FILE" if name not in current else "DIFFERENT"
        print(state, name)
    print(f"files={len(current)} recorded={len(listed)} different={len(different)}")
    return 1 if different else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
