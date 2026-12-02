"""Fail CI if a required focused test suite is empty, skipped, or failed."""

from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 3:
        raise SystemExit("usage: verify_junit_evidence.py REPORT.xml SUITE_LABEL")

    report = Path(sys.argv[1])
    suite_label = sys.argv[2]
    if not report.is_file():
        raise SystemExit(f"required JUnit report is missing: {report}")

    root = ET.parse(report).getroot()
    cases = list(root.iter("testcase"))
    skipped = sum(case.find("skipped") is not None for case in cases)
    failures = sum(case.find("failure") is not None for case in cases)
    errors = sum(case.find("error") is not None for case in cases)
    passed = len(cases) - skipped - failures - errors

    if not cases:
        raise SystemExit(f"required suite collected zero tests: {suite_label}")
    if skipped or failures or errors:
        raise SystemExit(
            f"{suite_label}: {len(cases)} tests, {passed} passed, {skipped} skipped, "
            f"{failures} failed, {errors} errors"
        )

    print(f"PASS: {suite_label}: {passed} passed, 0 skipped, 0 failed, 0 errors")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        round_number = os.environ.get("CONCURRENCY_ROUND", "?")
        with Path(summary).open("a", encoding="utf-8") as output:
            output.write(f"| {round_number} | {suite_label} | {passed} | 0 | 0 | 0 |\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
