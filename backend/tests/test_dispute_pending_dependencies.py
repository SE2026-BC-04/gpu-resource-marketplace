"""B-DIS work that cannot be proved yet. Every case is skipped and names what is missing.

A skip is NOT_RUN. None of these is a pass, and none may be turned into one by an assertion of something else. When the
named dependency lands, replace the case with a real test in the same place.
"""

from __future__ import annotations

import pytest

PENDING = (
    (
        "protected_verdict_adapter",
        "Needs C-COMPARE (TV3): a protected-reference capability that returns the verdict AND the expected category "
        "(question Q3 of TV2_B_DIS_IMPLEMENTATION.md). The resolution tests use an in-process fake of the port; "
        "oracle isolation of the real adapter (no runtime SELECT on simulation_references) is not proved.",
    ),
    (
        "adjudication_retry_driver",
        "Needs the Manager resolver loop (claim OPEN Disputes by next_retry_at, 15 minute cadence, escalation) and the "
        "next_retry_at default decision (question Q2). Only the single-Dispute transaction exists.",
    ),
    (
        "public_filing_route",
        "Needs the API route POST /api/v1/jobs/{job_id}/dispute (auth principal, 1000 character validation, "
        "404/409 mapping of FilingRefusal) and TV1 acceptance of its mapping (question Q5).",
    ),
    (
        "post_resolution_cleanup_within_3600s",
        "Needs B-CLEAN (PR #287) retention marker writer and monitor; this change closes an existing marker at "
        "resolution and records disputes.resolved_at, nothing more (question Q6).",
    ),
    (
        "funded_admission_ordering",
        "B-ADMIT (B04C) is a migration-order dependency only: no B-DIS statement reads an admission table. "
        "Nothing to test; listed so the order D-LIST, B04B-P, B-ADMIT, B-SETTLE, B-DIS is not mistaken for a code "
        "dependency.",
    ),
)


@pytest.mark.parametrize(("name", "missing"), PENDING, ids=[name for name, _ in PENDING])
def test_pending_dependency(name: str, missing: str) -> None:
    pytest.skip(f"NOT_RUN, {name}: {missing}")
