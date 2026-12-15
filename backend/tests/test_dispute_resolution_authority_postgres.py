"""R291-04: what the REAL ``gpm_manager_app`` login can and cannot do to Dispute and correction rows, by direct SQL.

The candidate authority of ``dispute_pg_support`` (grants AND the guards of section 5.6 of ``TV2_B_DIS_IMPLEMENTATION.md``)
is applied by the owner in the disposable database. Every case below is an EXECUTED negative: it passes only when the
database itself refuses the statement or the COMMIT. Nothing here is an expected failure.

The two-way invariant is a COMMIT-time fact: a correction commits only together with the same Dispute RESOLVED as UPHELD,
and an UPHELD resolution commits only with exactly its correction.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from dispute_pg_support import MANAGER_LOGIN, apply_candidate_grants, insert_open_dispute, seed_job
from gpu_marketplace.jobs.reputation_policy import ReputationCategory as C
from test_dispute_resolution_postgres import mismatch, resolver, snapshot  # noqa: F401
from test_outbox_delivery_postgres import native  # noqa: F401 - fixture


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    apply_candidate_grants(migrated_database_with_teardown)
    return migrated_database_with_teardown


def manager_script(native, statements: Sequence[str], **params: object) -> None:  # noqa: F811
    """The statements as the real Manager login in ONE transaction, then COMMIT. The database error propagates."""
    with native(MANAGER_LOGIN)() as session, session.begin():
        for statement in statements:
            session.execute(text(statement), params)


def manager_sql(native, sql: str, **params: object) -> None:  # noqa: F811
    manager_script(native, [sql], **params)


def sqlstate(error: DBAPIError) -> str | None:
    return getattr(error.orig, "sqlstate", None)


CORRECT = (
    "UPDATE job_reputation_contributions SET effective_category = 'NONE', correction_version = 1, "
    "corrected_by_dispute_id = CAST(:d AS uuid) WHERE job_id = CAST(:j AS uuid)"
)
RESOLVE_UPHELD = (
    "UPDATE disputes SET status = 'RESOLVED', decision = 'UPHELD', resolved_at = now(), decision_reason = 'direct' "
    "WHERE id = CAST(:d AS uuid)"
)
RESOLVE_REJECTED = RESOLVE_UPHELD.replace("'UPHELD'", "'REJECTED'")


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
        # The row guard of 5.6 answers before the CHECK and the composite foreign key, which stay as a second line.
        ("UPDATE job_reputation_contributions SET correction_version = 1", "23000"),  # names no Dispute
        (
            "UPDATE job_reputation_contributions SET correction_version = 2, "
            "corrected_by_dispute_id = CAST(:d AS uuid)",
            "23000",
        ),
        (
            "UPDATE job_reputation_contributions SET correction_version = 1, "
            "corrected_by_dispute_id = '00000000-0000-4000-8000-0000000000aa'",
            "23000",  # no such Dispute
        ),
    ],
)
def test_direct_manager_statement_is_refused(owner: Engine, native, sql: str, expected: str) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    with pytest.raises(DBAPIError) as caught:
        manager_sql(native, sql, d=dispute_id)
    assert sqlstate(caught.value) == expected


@pytest.mark.parametrize(
    "column", ["reason", "decision_reason", "client_id", "filed_at"], ids=lambda value: f"disputes.{value}"
)
def test_the_manager_reads_only_the_lifecycle_columns_of_a_dispute(owner: Engine, native, column: str) -> None:  # noqa: F811
    """Consolidated read set (section 5.2): the lifecycle columns, never the free text or the filing evidence."""
    seeded = seed_job(owner, aggregate=(1, 0))
    insert_open_dispute(owner, seeded)
    with native(MANAGER_LOGIN)() as session:
        lifecycle = session.execute(
            text("SELECT id, job_id, signed_result_id, status, decision, resolved_at, next_retry_at, resolution_attempts FROM disputes")
        ).all()
        assert len(lifecycle) == 1
    with pytest.raises(DBAPIError) as caught, native(MANAGER_LOGIN)() as session:
        session.execute(text(f"SELECT {column} FROM disputes"))
    assert sqlstate(caught.value) == "42501"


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
    assert sqlstate(caught.value) == "23000"  # the row guard; the composite foreign key would say 23503


def test_a_resolved_dispute_is_immutable_even_for_the_manager(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    resolver(native, mismatch(C.WORKER_FAULT)).resolve(UUID(dispute_id))
    with pytest.raises(DBAPIError) as caught:
        manager_sql(native, "UPDATE disputes SET decision = 'REJECTED' WHERE id = :d", d=dispute_id)
    assert sqlstate(caught.value) == "23000"
    assert "dispute_resolved_immutable" in str(caught.value)


# ---- the two-way invariant, executed -------------------------------------------------------------------------


def refused(native, statements: Sequence[str], *messages: str, **params: object) -> None:  # noqa: F811
    """The database refuses with SQLSTATE 23000 and one of the guard messages (which deferred check fires first at
    COMMIT is an implementation detail; both name the same violated invariant)."""
    with pytest.raises(DBAPIError) as caught:
        manager_script(native, statements, **params)
    assert sqlstate(caught.value) == "23000"
    assert any(message in str(caught.value) for message in messages), str(caught.value)


def test_upheld_without_its_correction_is_refused_at_commit(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    refused(native, [RESOLVE_UPHELD], "dispute_upheld_without_correction", d=dispute_id)
    assert snapshot(owner, seeded)["dispute"][:2] == ("OPEN", None)  # type: ignore[index]


def test_a_correction_that_is_never_resolved_is_refused_at_commit(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    refused(native, [CORRECT], "contribution_correction_without_upheld_dispute", d=dispute_id, j=seeded.job_id)
    assert snapshot(owner, seeded)["contribution"] == ("SUCCESS", "SUCCESS", 0, None)


def test_rejected_with_a_correction_is_refused_at_commit(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    refused(
        native,
        [CORRECT, RESOLVE_REJECTED],
        "dispute_rejected_with_correction",
        "contribution_correction_without_upheld_dispute",
        d=dispute_id,
        j=seeded.job_id,
    )
    after = snapshot(owner, seeded)
    assert (after["dispute"][:2], after["contribution"]) == (("OPEN", None), ("SUCCESS", "SUCCESS", 0, None))  # type: ignore[index]


def test_a_correction_cannot_be_committed_after_the_dispute_is_rejected(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    manager_sql(native, RESOLVE_REJECTED, d=dispute_id)
    refused(native, [CORRECT], "contribution_correction_without_open_dispute", d=dispute_id, j=seeded.job_id)


def test_the_canonical_pair_in_one_transaction_commits(owner: Engine, native) -> None:  # noqa: F811
    """The guards must not refuse what the resolution transaction does: correct while OPEN, then resolve UPHELD."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    manager_script(native, [CORRECT, RESOLVE_UPHELD], d=dispute_id, j=seeded.job_id)
    after = snapshot(owner, seeded)
    assert after["dispute"][:2] == ("RESOLVED", "UPHELD")  # type: ignore[index]
    assert after["contribution"] == ("SUCCESS", "NONE", 1, dispute_id)


def test_a_corrected_contribution_cannot_change_again(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    resolver(native, mismatch(C.WORKER_FAULT)).resolve(UUID(dispute_id))
    before = snapshot(owner, seeded)
    refused(
        native,
        ["UPDATE job_reputation_contributions SET effective_category = 'NONE' WHERE job_id = CAST(:j AS uuid)"],
        "contribution_correction_immutable",
        j=seeded.job_id,
    )
    assert snapshot(owner, seeded) == before


def test_a_correction_cannot_be_undone(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    resolver(native, mismatch(C.WORKER_FAULT)).resolve(UUID(dispute_id))
    before = snapshot(owner, seeded)
    refused(
        native,
        [
            "UPDATE job_reputation_contributions SET effective_category = initial_category, correction_version = 0, "
            "corrected_by_dispute_id = NULL WHERE job_id = CAST(:j AS uuid)"
        ],
        "contribution_correction_immutable",
        j=seeded.job_id,
    )
    assert snapshot(owner, seeded) == before


def test_aggregate_equals_the_recount_of_the_effective_contributions_after_a_resolution(
    owner: Engine, native  # noqa: F811
) -> None:
    """Exactly-once lifetime delta: the aggregate cannot be guarded by a row trigger, so it is proven against the recount."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    adapter = resolver(native, mismatch(C.WORKER_FAULT))
    for _ in range(3):  # the replays must not apply the delta again
        adapter.resolve(UUID(dispute_id))
    with owner.connect() as c:
        recount = c.execute(
            text(
                "SELECT count(*) FILTER (WHERE effective_category = 'SUCCESS'), "
                "count(*) FILTER (WHERE effective_category = 'WORKER_FAULT') "
                "FROM job_reputation_contributions WHERE worker_id = :w"
            ),
            {"w": seeded.worker_id},
        ).one()
    assert tuple(recount) == snapshot(owner, seeded)["aggregate"] == (0, 1)
