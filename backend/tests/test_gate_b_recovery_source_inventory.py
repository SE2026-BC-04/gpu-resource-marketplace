"""D04 source inventory: every writer of the settlement graph takes Listing, then Job, before it writes.

``settlement_approve`` and ``settlement_apply`` lock Listing, Job and attempt only (no allocation or Inbox row lock).
That is sound only while every statement that writes an allocation, an Inbox row, a signed result or a reputation
contribution runs after the Listing and Job locks of the same transaction. This test pins the set of such writers
and the lock order inside each; a new writer, or a changed order, fails here and needs a review of the recovery
functions (DEC-P2B-GATEB-STEP4-10, GB4-D04). The deterministic native races are in
``test_gate_b_recovery_postgres.py``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "src" / "gpu_marketplace"
GRAPH_TABLES = ("allocations", "result_inbox", "signed_results", "job_reputation_contributions")
WRITE = re.compile(
    r"(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+(?:public\.)?(" + "|".join(GRAPH_TABLES) + r")\b", re.IGNORECASE
)
# A lock statement may be split over adjacent string literals; it never crosses into the next ``text(`` statement.
_WITHIN = r"(?:(?!text\().){0,300}?"
LISTING_LOCK = re.compile(r"FROM\s+gpu_listings\b" + _WITHIN + r"FOR\s+UPDATE", re.IGNORECASE | re.DOTALL)
JOB_LOCK = re.compile(r"FROM\s+jobs\b" + _WITHIN + r"FOR\s+UPDATE", re.IGNORECASE | re.DOTALL)

# The modules that write the graph today, and what each writes. Anything else that appears is a new writer.
EXPECTED_WRITERS = {
    "repositories/allocation.py": {"allocations"},
    "repositories/deadline_fallback.py": {"allocations"},
    "repositories/finalization.py": {"allocations", "result_inbox", "signed_results", "job_reputation_contributions"},
    "repositories/dispute_resolution.py": {"job_reputation_contributions"},  # B-DIS correction, once, after the locks
    "repositories/result_ingress.py": {"result_inbox"},
}


def writers() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for path in sorted(SOURCE.rglob("*.py")):
        relative = path.relative_to(SOURCE).as_posix()
        if relative.startswith(("domain/", "migrations/")):
            continue  # models and DDL are not statements a transaction executes against the graph
        tables = {match.group(1).lower() for match in WRITE.finditer(path.read_text(encoding="utf-8"))}
        if tables:
            found[relative] = tables
    return found


def test_the_set_of_graph_writers_is_the_reviewed_one() -> None:
    assert writers() == EXPECTED_WRITERS


@pytest.mark.parametrize("module", sorted(EXPECTED_WRITERS))
def test_each_graph_writer_locks_listing_before_job_before_it_writes(module: str) -> None:
    text = (SOURCE / module).read_text(encoding="utf-8")
    listing, job = LISTING_LOCK.search(text), JOB_LOCK.search(text)
    first_write = min(match.start() for match in WRITE.finditer(text))

    assert listing is not None, f"{module} has no Listing FOR UPDATE statement"
    assert job is not None, f"{module} has no Job FOR UPDATE statement"
    assert listing.start() < job.start(), f"{module} declares the Job lock before the Listing lock"
    assert job.start() < first_write, f"{module} declares a graph write before its Job lock"
