"""R291-04: what the REAL ``gpm_manager_app`` login can and cannot do to Dispute and correction rows, by direct SQL.

The authority of migration ``0028_dispute_authority`` (grants AND the guards of section 5.6 of
``TV2_B_DIS_IMPLEMENTATION.md``) is what the disposable database holds at head. Every case below is an EXECUTED negative: it passes only when the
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

from dispute_pg_support import MANAGER_LOGIN, insert_open_dispute
from gpu_marketplace.disputes.policy import correction_delta
from gpu_marketplace.jobs.reputation_policy import ReputationCategory as C
from test_dispute_resolution_postgres import (  # noqa: F401 - the autouse fixture attests the evidence versions
    _attested_from_the_database,
    mismatch,
    resolver,
    seed_job,
    snapshot,
)
from test_outbox_delivery_postgres import native  # noqa: F401 - fixture


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


def manager_script(native, statements: Sequence[str], **params: object) -> None:  # noqa: F811
    """The statements as the real Manager login in ONE transaction, then COMMIT. The database error propagates."""
    with native(MANAGER_LOGIN)() as session, session.begin():
        for statement in statements:
            session.execute(text(statement), params)


def manager_nested(native, steps: Sequence[tuple[str, Sequence[str]]], **params: object) -> None:  # noqa: F811
    """Statements as the real Manager login in ONE top-level transaction, grouped by SAVEPOINT scope.

    A step is ``(scope, statements)``: ``plain`` runs in the top-level transaction, ``release`` runs inside a savepoint that
    is RELEASEd, ``rollback`` runs inside a savepoint that is ROLLED BACK TO. The COMMIT follows the last step."""
    with native(MANAGER_LOGIN)() as session, session.begin():
        for scope, statements in steps:
            if scope == "plain":
                for statement in statements:
                    session.execute(text(statement), params)
            elif scope == "release":
                with session.begin_nested():
                    for statement in statements:
                        session.execute(text(statement), params)
            else:
                nested = session.begin_nested()
                for statement in statements:
                    session.execute(text(statement), params)
                nested.rollback()


def manager_sql(native, sql: str, **params: object) -> None:  # noqa: F811
    manager_script(native, [sql], **params)


def sqlstate(error: DBAPIError) -> str | None:
    return getattr(error.orig, "sqlstate", None)


def correct(category: str = "NONE") -> str:
    return (
        f"UPDATE job_reputation_contributions SET effective_category = '{category}', correction_version = 1, "
        "corrected_by_dispute_id = CAST(:d AS uuid) WHERE job_id = CAST(:j AS uuid)"
    )


CORRECT = correct()
AGGREGATE = {"SUCCESS": (1, 0), "WORKER_FAULT": (0, 1), "NONE": (0, 0)}


def marker_status(owner: Engine, dispute_id: str) -> str:
    with owner.connect() as c:
        return c.execute(
            text("SELECT status FROM retention_exceptions WHERE dispute_id = :d"), {"d": dispute_id}
        ).scalar_one()
RESOLVE_UPHELD = (
    "UPDATE disputes SET status = 'RESOLVED', decision = 'UPHELD', resolved_at = now(), decision_reason = 'direct' "
    "WHERE id = CAST(:d AS uuid)"
)
RESOLVE_REJECTED = RESOLVE_UPHELD.replace("'UPHELD'", "'REJECTED'")
CLOSE_MARKER = (
    "UPDATE retention_exceptions SET status = 'CLOSED', resolved_at = now(), closed_at = now() "
    "WHERE dispute_id = CAST(:d AS uuid)"
)
EXTRA_DELTA = (
    "UPDATE worker_reputation_aggregates SET successful_jobs = successful_jobs + 5, worker_fault_jobs = worker_fault_jobs + 3 "
    "WHERE worker_id = CAST(:w AS uuid)"
)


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
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    before = snapshot(owner, seeded)
    refused(native, [RESOLVE_UPHELD], "dispute_upheld_without_correction", d=dispute_id)
    assert snapshot(owner, seeded) == before
    assert marker_status(owner, dispute_id) == "OPEN"


def test_a_correction_that_is_never_resolved_is_refused_at_commit(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    before = snapshot(owner, seeded)
    refused(native, [CORRECT], "contribution_correction_without_upheld_dispute", d=dispute_id, j=seeded.job_id)
    # the correction AND its aggregate delta are one write set: the refused COMMIT leaves neither
    assert snapshot(owner, seeded) == before
    assert before["aggregate"] == (1, 0)
    assert marker_status(owner, dispute_id) == "OPEN"


def test_rejected_with_a_correction_is_refused_at_commit(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    before = snapshot(owner, seeded)
    refused(
        native,
        [CORRECT, RESOLVE_REJECTED],
        "dispute_rejected_with_correction",
        "dispute_resolved_with_open_marker",
        "contribution_correction_without_upheld_dispute",
        d=dispute_id,
        j=seeded.job_id,
    )
    assert snapshot(owner, seeded) == before
    assert marker_status(owner, dispute_id) == "OPEN"


def test_a_correction_cannot_be_committed_after_the_dispute_is_rejected(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    manager_sql(native, RESOLVE_REJECTED, d=dispute_id)
    refused(native, [CORRECT], "contribution_correction_without_open_dispute", d=dispute_id, j=seeded.job_id)


@pytest.mark.parametrize(
    ("signed", "expected"),
    [
        (C.SUCCESS, C.WORKER_FAULT),
        (C.SUCCESS, C.NONE),
        (C.WORKER_FAULT, C.SUCCESS),
        (C.NONE, C.WORKER_FAULT),
        (C.SUCCESS, C.SUCCESS),  # a zero net delta
    ],
)
def test_the_canonical_pair_commits_with_exactly_its_net_delta(
    owner: Engine, native, signed: C, expected: C  # noqa: F811
) -> None:
    """The statement that writes the correction also applies its net delta, once. The direct pair therefore cannot leave a
    stale aggregate: there is no statement that corrects without moving the aggregate."""
    start = AGGREGATE[signed.value]
    seeded = seed_job(owner, category=signed.value, aggregate=start)
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    manager_script(native, [correct(expected.value), RESOLVE_UPHELD, CLOSE_MARKER], d=dispute_id, j=seeded.job_id)
    delta = correction_delta(signed, expected)
    assert marker_status(owner, dispute_id) == "CLOSED"
    after = snapshot(owner, seeded)
    assert after["dispute"][:2] == ("RESOLVED", "UPHELD")  # type: ignore[index]
    assert after["contribution"] == (signed.value, expected.value, 1, dispute_id)
    assert after["aggregate"] == (start[0] + delta.successful_jobs, start[1] + delta.worker_fault_jobs)


@pytest.mark.parametrize("decision", ["UPHELD", "REJECTED"])
def test_resolution_with_an_open_marker_is_refused_at_commit(owner: Engine, native, decision: str) -> None:  # noqa: F811
    """An existing retention marker closes atomically with the resolution, for either decision."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    before = snapshot(owner, seeded)
    statements = [correct("WORKER_FAULT"), RESOLVE_UPHELD] if decision == "UPHELD" else [RESOLVE_REJECTED]
    refused(native, statements, "dispute_resolved_with_open_marker", d=dispute_id, j=seeded.job_id)
    assert snapshot(owner, seeded) == before
    assert marker_status(owner, dispute_id) == "OPEN"


def test_rejected_with_its_marker_closed_commits_and_touches_no_reputation(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    before = snapshot(owner, seeded)
    manager_script(native, [RESOLVE_REJECTED, CLOSE_MARKER], d=dispute_id)
    after = snapshot(owner, seeded)
    assert after["dispute"][:2] == ("RESOLVED", "REJECTED")  # type: ignore[index]
    assert (after["contribution"], after["aggregate"]) == (before["contribution"], before["aggregate"])
    assert marker_status(owner, dispute_id) == "CLOSED"


def test_a_resolution_without_a_marker_needs_none(owner: Engine, native) -> None:  # noqa: F811
    """No marker is fabricated: a Dispute that never had one resolves with the pair alone."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    manager_script(native, [correct("WORKER_FAULT"), RESOLVE_UPHELD], d=dispute_id, j=seeded.job_id)
    assert snapshot(owner, seeded)["aggregate"] == (0, 1)
    with owner.connect() as c:
        assert c.execute(text("SELECT count(*) FROM retention_exceptions WHERE dispute_id = :d"), {"d": dispute_id}).scalar_one() == 0


def test_the_adapter_closes_the_marker_atomically_and_its_replay_is_a_noop(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    adapter = resolver(native, mismatch(C.WORKER_FAULT))
    assert adapter.resolve(UUID(dispute_id)).state.value == "RESOLVED"
    settled = snapshot(owner, seeded)
    assert marker_status(owner, dispute_id) == "CLOSED"
    assert adapter.resolve(UUID(dispute_id)).state.value == "ALREADY_RESOLVED"
    assert snapshot(owner, seeded) == settled and settled["aggregate"] == (0, 1)


@pytest.mark.parametrize(
    "order", ["extra-after", "extra-before", "extra-with-zero-delta"], ids=lambda value: value
)
def test_an_additional_aggregate_write_in_the_resolution_transaction_is_refused(
    owner: Engine, native, order: str  # noqa: F811
) -> None:
    """The Manager keeps its aggregate UPDATE for finalization, but a resolution transaction writes the aggregate once,
    through the correction. An extra non-negative delta (it violates no CHECK) before or after it, or next to a zero-delta
    correction, is a second write and the whole transaction is refused."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    before = snapshot(owner, seeded)
    category = "SUCCESS" if order == "extra-with-zero-delta" else "WORKER_FAULT"
    pair = [correct(category), RESOLVE_UPHELD, CLOSE_MARKER]
    statements = [EXTRA_DELTA, *pair] if order == "extra-before" else [*pair[:1], EXTRA_DELTA, *pair[1:]]
    refused(native, statements, "aggregate_second_write_in_transaction", d=dispute_id, j=seeded.job_id, w=seeded.worker_id)
    assert snapshot(owner, seeded) == before
    assert marker_status(owner, dispute_id) == "OPEN"


@pytest.mark.parametrize(
    "steps",
    [
        pytest.param([("release", [EXTRA_DELTA]), ("release", ["CORRECT"]), ("plain", ["RESOLVE", "CLOSE"])], id="extra-then-correction-released-savepoints"),
        pytest.param([("release", ["CORRECT"]), ("release", [EXTRA_DELTA]), ("plain", ["RESOLVE", "CLOSE"])], id="correction-then-extra-released-savepoints"),
        pytest.param([("release", [EXTRA_DELTA, "CORRECT"]), ("plain", ["RESOLVE", "CLOSE"])], id="both-in-one-savepoint"),
        pytest.param([("release", [EXTRA_DELTA]), ("plain", ["CORRECT", "RESOLVE", "CLOSE"])], id="extra-in-savepoint-correction-top-level"),
        pytest.param([("plain", ["CORRECT"]), ("release", [EXTRA_DELTA]), ("plain", ["RESOLVE", "CLOSE"])], id="correction-top-level-extra-in-savepoint"),
        pytest.param([("release", [EXTRA_DELTA]), ("rollback", ["CORRECT"]), ("plain", ["CORRECT", "RESOLVE", "CLOSE"])], id="correction-retried-after-rollback-still-sees-the-extra"),
    ],
)
def test_savepoint_scopes_do_not_hide_an_additional_aggregate_write(owner: Engine, native, steps) -> None:  # noqa: F811
    """The writer of the old aggregate version inside a SAVEPOINT is a subtransaction id, not the top-level id. Every
    forbidden combined write set is still refused, and nothing of it survives."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    before = snapshot(owner, seeded)
    sql = {"CORRECT": correct("WORKER_FAULT"), "RESOLVE": RESOLVE_UPHELD, "CLOSE": CLOSE_MARKER}
    resolved = [(scope, [sql.get(item, item) for item in statements]) for scope, statements in steps]
    with pytest.raises(DBAPIError) as caught:
        manager_nested(native, resolved, d=dispute_id, j=seeded.job_id, w=seeded.worker_id)
    assert sqlstate(caught.value) == "23000"
    assert "aggregate_second_write_in_transaction" in str(caught.value), str(caught.value)
    assert snapshot(owner, seeded) == before
    assert marker_status(owner, dispute_id) == "OPEN"


@pytest.mark.parametrize(
    "steps",
    [
        pytest.param([("rollback", [EXTRA_DELTA]), ("plain", ["CORRECT", "RESOLVE", "CLOSE"])], id="extra-rolled-back-then-correction"),
        pytest.param([("rollback", ["CORRECT"]), ("plain", ["CORRECT", "RESOLVE", "CLOSE"])], id="correction-rolled-back-then-retried"),
        pytest.param([("release", ["CORRECT"]), ("release", ["RESOLVE", "CLOSE"])], id="canonical-pair-in-released-savepoints"),
        pytest.param([("rollback", [EXTRA_DELTA]), ("rollback", ["CORRECT"]), ("release", ["CORRECT", "RESOLVE", "CLOSE"])], id="two-rolled-back-attempts-then-one-write"),
    ],
)
def test_a_rolled_back_write_does_not_count_and_the_canonical_pair_still_commits(owner: Engine, native, steps) -> None:  # noqa: F811
    """After ROLLBACK TO SAVEPOINT the aborted version is gone, so the retry is the first write and applies exactly
    its net delta once."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    sql = {"CORRECT": correct("WORKER_FAULT"), "RESOLVE": RESOLVE_UPHELD, "CLOSE": CLOSE_MARKER}
    resolved = [(scope, [sql.get(item, item) for item in statements]) for scope, statements in steps]
    manager_nested(native, resolved, d=dispute_id, j=seeded.job_id, w=seeded.worker_id)
    after = snapshot(owner, seeded)
    assert after["aggregate"] == (0, 1)  # exactly (1,0) + the net delta of SUCCESS -> WORKER_FAULT, once
    assert after["dispute"][:2] == ("RESOLVED", "UPHELD")  # type: ignore[index]
    assert after["contribution"] == ("SUCCESS", "WORKER_FAULT", 1, dispute_id)
    assert marker_status(owner, dispute_id) == "CLOSED"


def test_one_aggregate_write_per_transaction_leaves_finalization_alone(owner: Engine, native) -> None:  # noqa: F811
    """A single aggregate write outside a resolution is the existing finalization capability and still commits; a second
    write to the same row in one transaction does not."""
    seeded = seed_job(owner, aggregate=(1, 0))

    def aggregate() -> tuple[int, int]:  # no Dispute exists here, so the joined snapshot has nothing to return
        with owner.connect() as c:
            return tuple(
                c.execute(
                    text("SELECT successful_jobs, worker_fault_jobs FROM worker_reputation_aggregates WHERE worker_id = :w"),
                    {"w": seeded.worker_id},
                ).one()
            )

    manager_script(native, [EXTRA_DELTA], w=seeded.worker_id)
    assert aggregate() == (6, 3)
    refused(native, [EXTRA_DELTA, EXTRA_DELTA], "aggregate_second_write_in_transaction", w=seeded.worker_id)
    assert aggregate() == (6, 3)


def test_a_replayed_or_repeated_correction_cannot_apply_a_second_delta(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    manager_script(native, [correct("WORKER_FAULT"), RESOLVE_UPHELD], d=dispute_id, j=seeded.job_id)
    settled = snapshot(owner, seeded)
    assert settled["aggregate"] == (0, 1)
    refused(native, [correct("NONE")], "contribution_correction_immutable", d=dispute_id, j=seeded.job_id)
    refused(native, [correct("SUCCESS")], "contribution_correction_immutable", d=dispute_id, j=seeded.job_id)
    refused(native, [RESOLVE_UPHELD], "dispute_resolved_immutable", d=dispute_id)
    resolver(native, mismatch(C.WORKER_FAULT)).resolve(UUID(dispute_id))  # the adapter replay is a no-op too
    assert snapshot(owner, seeded) == settled


def test_a_correction_without_an_aggregate_row_is_refused_whole(owner: Engine, native) -> None:  # noqa: F811
    """An incomplete write set: the aggregate the delta needs does not exist, so no part of the correction commits."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    with owner.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text("DELETE FROM worker_reputation_aggregates WHERE worker_id = :w"), {"w": seeded.worker_id})
    with owner.connect() as c:
        contribution_before = c.execute(
            text("SELECT effective_category, correction_version FROM job_reputation_contributions WHERE job_id = :j"),
            {"j": seeded.job_id},
        ).one()
    refused(
        native,
        [correct("WORKER_FAULT"), RESOLVE_UPHELD],
        "contribution_correction_without_aggregate",
        d=dispute_id,
        j=seeded.job_id,
    )
    with owner.connect() as c:
        assert (
            c.execute(
                text("SELECT effective_category, correction_version FROM job_reputation_contributions WHERE job_id = :j"),
                {"j": seeded.job_id},
            ).one()
            == contribution_before
        )
        assert c.execute(text("SELECT status FROM disputes WHERE id = :d"), {"d": dispute_id}).scalar_one() == "OPEN"
    assert marker_status(owner, dispute_id) == "OPEN"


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
