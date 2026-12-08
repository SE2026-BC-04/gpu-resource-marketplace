"""Conservative changed-path routing for draft Fast CI."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Sequence

LANES = ("backend", "simulator", "frontend")


def validate_manual_target(event: str, requested: str, actual: str) -> None:
    if event != "workflow_dispatch":
        return
    if not re.fullmatch(r"[0-9a-f]{40}", requested):
        raise ValueError("manual full CI requires an exact lowercase 40-character commit SHA")
    if actual != requested:
        raise ValueError("manual full CI checkout does not match requested SHA")


def classify_run(
    event: str,
    *,
    draft: bool,
    action: str,
    paths: Sequence[str] | None,
) -> tuple[str, frozenset[str]]:
    """Return full/fast and selected isolated lanes; ambiguous changes fail full."""
    if event != "pull_request" or not draft or action == "ready_for_review":
        return "full", frozenset(LANES)
    if not paths:
        return "full", frozenset(LANES)

    parts = [path.split("/") for path in paths]
    unknown = any(
        len(path_parts) < 2
        or path_parts[0] not in LANES
        or any(part in ("", ".", "..") for part in path_parts)
        for path_parts in parts
    )
    selected = frozenset(path_parts[0] for path_parts in parts if path_parts and path_parts[0] in LANES)
    if unknown or len(selected) != 1:
        return "full", frozenset(LANES)
    return "fast", selected


def _write_output(mode: str, selected: frozenset[str]) -> None:
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"mode={mode}\n")
        output.writelines(f"{lane}={'true' if lane in selected else 'false'}\n" for lane in LANES)
        output.write("local_setup=false\n")


def main() -> int:
    event = os.environ.get("EVENT_NAME", "")
    requested = os.environ.get("EVENT_SHA", "")
    if event == "workflow_dispatch":
        actual = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        try:
            validate_manual_target(event, requested, actual)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc

    paths: list[str] | None = None
    base, head = os.environ.get("BASE_SHA", ""), os.environ.get("HEAD_SHA", "")
    is_draft_pr = event == "pull_request" and os.environ.get("DRAFT", "false").lower() == "true"
    valid_diff_targets = re.fullmatch(r"[0-9a-f]{40}", base) and re.fullmatch(r"[0-9a-f]{40}", head)
    if is_draft_pr and valid_diff_targets:
        try:
            paths = subprocess.check_output(
                ["git", "diff", "--name-only", f"{base}...{head}"], text=True
            ).splitlines()
        except subprocess.CalledProcessError:
            paths = None

    mode, selected = classify_run(
        event,
        draft=os.environ.get("DRAFT", "false").lower() == "true",
        action=os.environ.get("EVENT_ACTION", ""),
        paths=paths,
    )
    _write_output(mode, selected)
    print(f"CI mode: {mode}; changed paths: {len(paths) if paths is not None else 'unknown'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
