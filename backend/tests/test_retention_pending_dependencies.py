"""B-CLEAN work that cannot be proved yet. Every case is skipped and names what is missing.

A skip is NOT_RUN. None of these is a pass, and none may be turned into one by an assertion of something else. When the
named dependency lands, replace the case with a real test in the same place.
"""

from __future__ import annotations

import pytest

PENDING = (
    (
        "retention_marker_writer_and_monitor",
        "Needs a Manager read of OPEN Disputes of expired Jobs: gpm_manager_rw has no SELECT on disputes "
        "(0016 grants, TV2_B_DIS_SCHEMA.md 'Runtime privileges'). DDL/ACL proposal needs G3: TV2_B_CLEAN_RETENTION.md.",
    ),
    (
        "typed_dispute_held_refusal",
        "PurgeRefusal has no DISPUTE_HELD and the purge login has no privilege on disputes; the hold surfaces as "
        "GUARD_REFUSED. A new closed outcome needs TV1/TV3 acceptance (TV2_B_CLEAN_RETENTION.md question 1).",
    ),
    (
        "post_resolution_cleanup_within_3600s",
        "Needs B-DIS TX-RESOLVE-DISPUTE (resolution transaction, resolved_at writer) which is not on main.",
    ),
    (
        "settlement_obligation_hold",
        "Needs B-SETTLE obligations (anchor/settlement), not on main; only the Phase 2 settlement fence is checked.",
    ),
    (
        "storage_cleanup_and_db_s3_restore",
        "Needs B-STORE delete-pending driver with its own cleanup port and scoped credential (B-STORE handoff "
        "section 4), a TEMP_JOB lifetime, and an accepted backup/restore procedure; backups are not an MVP feature "
        "(NFR section 5) and backup coverage is undecided (NORMATIVE_DELTA_C_ABI.md section 'not decided').",
    ),
    (
        "listing_and_admit_retention_hooks",
        "Needs B-ADMIT (escrow intent lifecycle) and unlanded D-LIST/B04B-P tables; no retention rule is defined "
        "for them in any accepted document.",
    ),
)


@pytest.mark.parametrize(("name", "missing"), PENDING, ids=[name for name, _ in PENDING])
def test_pending_dependency(name: str, missing: str) -> None:
    pytest.skip(f"NOT_RUN, {name}: {missing}")
