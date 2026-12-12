"""Fail when the JUnit report does not contain exactly the pinned test inventory.

usage: check_inventory.py REPORT.xml [--write]
Complements tools/verify_junit_evidence.py (non-empty, no skip/failure): that cannot see a deleted test.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

EXPECTED = Path(__file__).resolve().parent / "expected_tests.txt"


def main() -> int:
    report = Path(sys.argv[1])
    found = sorted(f"{c.get('classname')}::{c.get('name')}" for c in ET.parse(report).getroot().iter("testcase"))
    if sys.argv[2:] == ["--write"]:
        EXPECTED.write_text("".join(f"{line}\n" for line in found), encoding="utf-8", newline="\n")
        return 0
    expected = EXPECTED.read_text(encoding="utf-8").splitlines()
    missing = sorted(set(expected) - set(found))
    extra = sorted(set(found) - set(expected))
    if missing or extra or len(found) != len(expected):
        raise SystemExit(f"test inventory differs: missing={missing} unexpected={extra} "
                         f"count={len(found)}/{len(expected)}")
    print(f"PASS: test inventory matches ({len(found)} tests)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
