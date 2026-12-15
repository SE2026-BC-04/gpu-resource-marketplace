"""R291-04: what the REAL ``gpm_manager_app`` login can and cannot do to Dispute and correction rows, by direct SQL.

The candidate grants of ``dispute_pg_support`` are applied by the owner in the disposable database. Two groups:

* ENFORCED: refusals that the schema (``0016`` guards, CHECKs, composite foreign key) and the grant matrix already give.
* GAPS: invariants the canonical resolution transaction keeps but that nothing in the database forces on a direct writer
  holding the candidate grants. They are strict expected failures that state the PROTECTION that is missing; each turns
  into a failing XPASS the day a guard lands, which is the signal to remove the marker. They are evidence for the guard
  proposed in ``TV2_B_DIS_IMPLEMENTATION.md`` section 5.6, not a claim that production data is corrupted.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from dispute_pg_support import MANAGER_LOGIN, apply_candidate_grants, insert_open_dispute, seed_job
from gpu_marketplace.jobs.reputation_policy import ReputationCategory as C
from test_dispute_resolution_postgres import mismatch, resolver  # noqa: F401
from test_outbox_delivery_postgres import native  # noqa: F401 - fixture


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    apply_candidate_grants(migrated_database_with_teardown)
    return migrated_database_with_teardown


def manager_sql(native, sql: str, **params: object) -> None:  # noqa: F811
    """One statement as the real Manager login, committed. The database error propagates to the caller."""
    with native(MANAGER_LOGIN)() as session, session.begin():
        session.execute(text(sql), params)


def sqlstate(error: DBAPIError) -> str | None:
    return getattr(error.orig, "sqlstate", None)


# ---- enforced -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("UPDATE disputes SET job_id = job_id WHERE id = :d", "42501"),  # identity columns carry no UPDATE grant
        ("UPDATE disputes SET reason = 'edited' WHERE id = :d", "42501"),
        ("UPDATE disputes SET filed_at = now() WHERE id = :d", "42501"),
        ("DELETE FROM disputes WHERE id = :d", "42501"),
        ("UPDATE signed_results SET accepted_at = now()", "42501"),  # the receipt is never writable
        ("UPDATE disputes SET status = 'RESOLVED', resolved_at = now(), decision = NULL WHERE id = :d", "23514"),
        ("UPDATE disputes SET status = 'RESOLVED', decision = 'UPHELD' WHERE id = :d", "23514"),  # no resolved_at
        ("UPDATE job_reputation_contributions SET correction_version = 1", "23514"),  # no corrected_by_dispute_id
        (
            "UPDATE job_reputation_contributions SET correction_version = 2, "
            "corrected_by_dispute_id = CAST(:d AS uuid)",
            "23514",
        ),
        (
            "UPDATE job_reputation_contributions SET correction_version = 1, "
            "corrected_by_dispute_id = '00000000-0000-4000-8000-0000000000aa'",
            "23503",  # composite foreign key (job_id, corrected_by_dispute_id) -> disputes (job_id, id)
        ),
    ],
)
def test_direct_manager_statement_is_refused(owner: Engine, native, sql: str, expected: str) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    with pytest.raises(DBAPIError) as caught:
        manager_sql(native, sql, d=dispute_id)
    assert sqlstate(caught.value) == expected


def test_a_correction_cannot_name_the_dispute_of_another_job(owner: Engine, native) -> None:  # noqa: F811
    first = seed_job(owner, aggregate=(1, 0))
    second = seed_job(owner, aggregate=(1, 0))
    insert_open_dispute(owner, first)
    foreign = insert_open_dispute(owner, second)
    with pytest.raises(DBAPIError) as caught:
        manager_sql(
            native,
            "UPDATE job_reputation_contributions SET correction_version = 1, "
            "corrected_by_dispute_id = CAST(:d AS uuid) WHERE job_id = CAST(:j AS uuid)",
            d=foreign,
            j=first.job_id,
        )
    assert sqlstate(caught.value) == "23503"


def test_a_resolved_dispute_is_immutable_even_for_the_manager(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    resolver(native, mismatch(C.WORKER_FAULT)).resolve(UUID(dispute_id))
    with pytest.raises(DBAPIError) as caught:
        manager_sql(native, "UPDATE disputes SET decision = 'REJECTED' WHERE id = :d", d=dispute_id)
    assert sqlstate(caught.value) == "23000"
    assert "dispute_resolved_immutable" in str(caught.value)


# ---- gaps: the protection that is missing ---------------------------------------------------------------------

_GAP = "no database guard yet; see TV2_B_DIS_IMPLEMENTATION.md section 5.6 (R291-04)"


@pytest.mark.xfail(strict=True, reason=f"UPHELD without the correction is accepted: {_GAP}")
def test_gap_upheld_without_a_correction_must_be_refused(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    with pytest.raises(DBAPIError):
        manager_sql(
            native,
            "UPDATE disputes SET status = 'RESOLVED', decision = 'UPHELD', resolved_at = now(), "
            "decision_reason = 'direct' WHERE id = :d",
            d=dispute_id,
        )


@pytest.mark.xfail(strict=True, reason=f"a correction of a still OPEN Dispute is accepted: {_GAP}")
def test_gap_correction_by_an_unresolved_dispute_must_be_refused(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    with pytest.raises(DBAPIError):
        manager_sql(
            native,
            "UPDATE job_reputation_contributions SET effective_category = 'NONE', correction_version = 1, "
            "corrected_by_dispute_id = CAST(:d AS uuid) WHERE job_id = CAST(:j AS uuid)",
            d=dispute_id,
            j=seeded.job_id,
        )


@pytest.mark.xfail(strict=True, reason=f"a second rewrite of a corrected contribution is accepted: {_GAP}")
def test_gap_a_corrected_contribution_must_not_change_again(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    resolver(native, mismatch(C.WORKER_FAULT)).resolve(UUID(dispute_id))
    with pytest.raises(DBAPIError):
        manager_sql(
            native,
            "UPDATE job_reputation_contributions SET effective_category = 'NONE' WHERE job_id = CAST(:j AS uuid)",
            j=seeded.job_id,
        )


@pytest.mark.xfail(strict=True, reason=f"a correction can be reset to version 0: {_GAP}")
def test_gap_a_correction_must_not_be_undone(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    resolver(native, mismatch(C.WORKER_FAULT)).resolve(UUID(dispute_id))
    with pytest.raises(DBAPIError):
        manager_sql(
            native,
            "UPDATE job_reputation_contributions SET effective_category = initial_category, correction_version = 0, "
            "corrected_by_dispute_id = NULL WHERE job_id = CAST(:j AS uuid)",
            j=seeded.job_id,
        )
