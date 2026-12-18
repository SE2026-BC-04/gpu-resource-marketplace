"""B-DIS-SCHEMA (``0016_dispute_schema``) on real PostgreSQL: tables, constraints, guards and runtime privileges.

Covers the original ``disputes`` and ``retention_exceptions`` tables (database design 9.2 tables 14 and 17), the final
correction CHECK and the composite foreign key from ``job_reputation_contributions`` (9.3), the dispute and exception
guards, the delete barrier for an OPEN Dispute, and the scoped runtime privileges (API: insert and read Disputes;
Manager: retention exceptions only; nobody: protected reference, resolution, delete). Each case runs in a rolled-back
transaction (``conn``) and must fail on the *named* constraint or guard, because repositories map those names.

Time: every instant is relative to the database clock or a fixed timezone-aware value, so the local ``Asia/Bangkok``
cluster and UTC CI agree. Only the disposable cluster that passes ``db_safety.py`` is used; otherwise NOT_RUN.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from phase2_pg_support import (
    CONTRIBUTION_INSERT,
    FINISH_DUE_AT,
    Graph,
    contribution_params,
    insert_attempt,
    insert_inbox,
    insert_signed,
    seed_graph,
    seed_phase1,
)
from test_schema_constraints import new_id, violated

DENIED = "42501"

DISPUTE_INSERT = (
    "INSERT INTO disputes (job_id, signed_result_id, client_id, reason) "
    "VALUES (:job, :result, :client, :reason) RETURNING id"
)
EXCEPTION_INSERT = (
    "INSERT INTO retention_exceptions (job_id, dispute_id, reason_code, detected_at, warning_due_at, critical_due_at) "
    "VALUES (:job, :dispute, 'UNRESOLVED_DISPUTE', :at, :at + interval '1 hour', :at + interval '24 hours')"
)


def graph_without_contribution(conn: Connection) -> Graph:
    """Client, Worker, Listing, Job, attempt, inbox and accepted receipt; the contribution is up to the test."""
    seed = seed_phase1(conn)
    attempt_id = insert_attempt(conn, seed.job_id)
    result_id = new_id()
    inbox_id = insert_inbox(conn, seed.job_id, attempt_id, result=result_id)
    insert_signed(conn, seed, attempt_id, result=result_id)
    return Graph(seed, attempt_id, "", "", inbox_id, result_id)


@pytest.fixture
def graph(conn: Connection) -> Graph:
    return graph_without_contribution(conn)


def dispute_params(graph: Graph, **overrides: object) -> dict[str, object]:
    params: dict[str, object] = {
        "job": graph.phase1.job_id,
        "result": graph.result_id,
        "client": graph.phase1.client_id,
        "reason": "the receipt claims success but the output is wrong",
    }
    params.update(overrides)
    return params


def file_dispute(conn: Connection, graph: Graph, **overrides: object) -> str:
    return str(conn.execute(text(DISPUTE_INSERT), dispute_params(graph, **overrides)).scalar_one())


def resolve(conn: Connection, dispute_id: str, decision: str = "UPHELD") -> None:
    conn.execute(
        text(
            "UPDATE disputes SET status = 'RESOLVED', decision = :decision, resolved_at = clock_timestamp(), "
            "decision_reason = 'deterministic comparison' WHERE id = :id"
        ),
        {"decision": decision, "id": dispute_id},
    )


def open_exception(conn: Connection, graph: Graph, dispute_id: str) -> None:
    conn.execute(
        text(EXCEPTION_INSERT),
        {"job": graph.phase1.job_id, "dispute": dispute_id, "at": FINISH_DUE_AT},
    )


# -- disputes: shape and defaults ------------------------------------------------------------------


def test_dispute_positive_control_and_defaults(conn: Connection, graph: Graph) -> None:
    dispute_id = file_dispute(conn, graph)
    row = conn.execute(
        text(
            "SELECT status, decision, resolved_at, decision_reason, next_retry_at, resolution_attempts, "
            "filed_at <= clock_timestamp() AS clocked FROM disputes WHERE id = :id"
        ),
        {"id": dispute_id},
    ).one()
    assert tuple(row) == ("OPEN", None, None, None, None, 0, True)


def test_one_dispute_per_job(conn: Connection, graph: Graph) -> None:
    file_dispute(conn, graph)
    assert violated(conn, DISPUTE_INSERT, **dispute_params(graph)) == "uq_disputes_job_id"


def test_dispute_must_cite_the_accepted_receipt_of_the_same_job(conn: Connection, graph: Graph) -> None:
    other = graph_without_contribution(conn)
    params = dispute_params(graph, result=other.result_id)
    assert violated(conn, DISPUTE_INSERT, **params) == "fk_disputes_signed_result"


def test_dispute_must_be_filed_by_the_owner_of_the_job(conn: Connection, graph: Graph) -> None:
    other = graph_without_contribution(conn)
    params = dispute_params(graph, client=other.phase1.client_id)
    assert violated(conn, DISPUTE_INSERT, **params) == "fk_disputes_job_client"


def test_dispute_needs_an_existing_job(conn: Connection, graph: Graph) -> None:
    params = dispute_params(graph, job=new_id())
    assert violated(conn, DISPUTE_INSERT, **params) in {"fk_disputes_job_id", "fk_disputes_signed_result"}


@pytest.mark.parametrize(
    ("extra", "constraint"),
    [
        ("status = 'PENDING'", "ck_disputes_status"),
        ("status = 'RESOLVED', decision = 'MAYBE', resolved_at = clock_timestamp()", "ck_disputes_decision"),
        ("decision = 'UPHELD'", "ck_disputes_state"),  # decision without RESOLVED
        ("status = 'RESOLVED'", "ck_disputes_state"),  # RESOLVED without decision and time
        ("status = 'RESOLVED', decision = 'UPHELD'", "ck_disputes_state"),  # no resolved_at
        ("resolved_at = clock_timestamp()", "ck_disputes_state"),  # time without RESOLVED
        ("resolution_attempts = -1", "ck_disputes_resolution_attempts"),
    ],
)
def test_dispute_checks_are_enforced_by_name(conn: Connection, graph: Graph, extra: str, constraint: str) -> None:
    pairs = [part.split(" = ", 1) for part in extra.split(", ")]
    names = "".join(f", {name}" for name, _ in pairs)
    values = "".join(f", {value}" for _, value in pairs)
    statement = (
        f"INSERT INTO disputes (job_id, signed_result_id, client_id, reason{names}) "
        f"VALUES (:job, :result, :client, :reason{values})"
    )
    # PostgreSQL evaluates CHECKs by name; an invalid status also breaks the state CHECK, which sorts first.
    allowed = {constraint, "ck_disputes_state"} if constraint == "ck_disputes_status" else {constraint}
    assert violated(conn, statement, **dispute_params(graph)) in allowed


def test_resolved_dispute_positive_control(conn: Connection, graph: Graph) -> None:
    dispute_id = file_dispute(conn, graph)
    resolve(conn, dispute_id)
    row = conn.execute(text("SELECT status, decision FROM disputes WHERE id = :id"), {"id": dispute_id}).one()
    assert tuple(row) == ("RESOLVED", "UPHELD")


# -- disputes: guards -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "assignment",
    [
        "job_id = gen_random_uuid()",
        "client_id = gen_random_uuid()",
        "signed_result_id = gen_random_uuid()",
        "reason = 'rewritten'",
        "filed_at = filed_at + interval '1 second'",
        "id = gen_random_uuid()",
    ],
)
def test_dispute_identity_is_immutable(conn: Connection, graph: Graph, assignment: str) -> None:
    dispute_id = file_dispute(conn, graph)
    code = violated(conn, f"UPDATE disputes SET {assignment} WHERE id = :id", id=dispute_id)
    assert code == "trg_disputes_guard_update"


def test_a_resolved_dispute_is_frozen(conn: Connection, graph: Graph) -> None:
    dispute_id = file_dispute(conn, graph)
    resolve(conn, dispute_id, "REJECTED")
    for assignment in (
        "decision = 'UPHELD'",
        "decision_reason = 'changed'",
        "resolution_attempts = resolution_attempts + 1",
        "status = 'OPEN', decision = NULL, resolved_at = NULL",
    ):
        code = violated(conn, f"UPDATE disputes SET {assignment} WHERE id = :id", id=dispute_id)
        assert code == "trg_disputes_guard_update", assignment


def test_an_open_dispute_may_record_attempts_and_the_retry_clock(conn: Connection, graph: Graph) -> None:
    dispute_id = file_dispute(conn, graph)
    conn.execute(
        text(
            "UPDATE disputes SET resolution_attempts = 1, next_retry_at = clock_timestamp() + interval '15 minutes' "
            "WHERE id = :id"
        ),
        {"id": dispute_id},
    )
    assert conn.execute(text("SELECT resolution_attempts FROM disputes WHERE id = :id"), {"id": dispute_id}).scalar_one() == 1


def test_an_open_dispute_cannot_be_deleted(conn: Connection, graph: Graph) -> None:
    dispute_id = file_dispute(conn, graph)
    assert violated(conn, "DELETE FROM disputes WHERE id = :id", id=dispute_id) == "trg_disputes_guard_delete"


def test_an_open_dispute_blocks_the_delete_of_an_expired_job(conn: Connection) -> None:
    seed = seed_phase1(conn, status="COMPLETED", terminal_age=timedelta(days=40))
    attempt_id = insert_attempt(conn, seed.job_id)
    result_id = new_id()
    insert_inbox(conn, seed.job_id, attempt_id, result=result_id)
    insert_signed(conn, seed, attempt_id, result=result_id)
    graph = Graph(seed, attempt_id, "", "", "", result_id)
    dispute_id = file_dispute(conn, graph)

    assert violated(conn, "DELETE FROM jobs WHERE id = :id", id=seed.job_id) == "trg_disputes_guard_delete"

    resolve(conn, dispute_id)
    conn.execute(text("DELETE FROM jobs WHERE id = :id"), {"id": seed.job_id})
    for table in ("disputes", "signed_results", "execution_attempts"):
        count = conn.execute(text(f"SELECT count(*) FROM {table} WHERE job_id = :id"), {"id": seed.job_id}).scalar_one()  # noqa: S608
        assert count == 0, table


# -- retention_exceptions ---------------------------------------------------------------------------


def test_retention_exception_positive_control(conn: Connection, graph: Graph) -> None:
    dispute_id = file_dispute(conn, graph)
    open_exception(conn, graph, dispute_id)
    row = conn.execute(text("SELECT status, reason_code, closed_at FROM retention_exceptions")).one()
    assert tuple(row) == ("OPEN", "UNRESOLVED_DISPUTE", None)


def test_one_exception_per_job_and_per_dispute(conn: Connection, graph: Graph) -> None:
    dispute_id = file_dispute(conn, graph)
    open_exception(conn, graph, dispute_id)
    params = {"job": graph.phase1.job_id, "dispute": dispute_id, "at": FINISH_DUE_AT}
    assert violated(conn, EXCEPTION_INSERT, **params) == "pk_retention_exceptions"


def test_exception_must_reference_the_dispute_of_the_same_job(conn: Connection, graph: Graph) -> None:
    other = graph_without_contribution(conn)
    foreign_dispute = file_dispute(conn, other)
    params = {"job": graph.phase1.job_id, "dispute": foreign_dispute, "at": FINISH_DUE_AT}
    assert violated(conn, EXCEPTION_INSERT, **params) == "fk_retention_exceptions_dispute"


@pytest.mark.parametrize(
    ("extra", "constraint"),
    [
        ("status = 'GONE'", "ck_retention_exceptions_status"),
        ("reason_code = 'OTHER'", "ck_retention_exceptions_reason_code"),
        ("warning_due_at = :at + interval '2 hours'", "ck_retention_exceptions_clocks"),
        ("critical_due_at = :at + interval '23 hours'", "ck_retention_exceptions_clocks"),
        ("status = 'CLOSED'", "ck_retention_exceptions_closed"),  # CLOSED without closed_at
    ],
)
def test_exception_checks_are_enforced_by_name(conn: Connection, graph: Graph, extra: str, constraint: str) -> None:
    dispute_id = file_dispute(conn, graph)
    row = {
        "reason_code": "'UNRESOLVED_DISPUTE'",
        "warning_due_at": ":at + interval '1 hour'",
        "critical_due_at": ":at + interval '24 hours'",
    }
    name, value = extra.split(" = ", 1)
    row[name] = value
    columns = ", ".join(["job_id", "dispute_id", "detected_at", *row])
    values = ", ".join([":job", ":dispute", ":at", *row.values()])
    statement = f"INSERT INTO retention_exceptions ({columns}) VALUES ({values})"
    params = {"job": graph.phase1.job_id, "dispute": dispute_id, "at": FINISH_DUE_AT}
    # An invalid status also breaks the closed CHECK, which sorts first.
    allowed = {constraint, "ck_retention_exceptions_closed"} if constraint == "ck_retention_exceptions_status" else {constraint}
    assert violated(conn, statement, **params) in allowed


@pytest.mark.parametrize(
    "assignment",
    [
        "dispute_id = gen_random_uuid()",
        "detected_at = detected_at + interval '1 second'",
        "warning_due_at = warning_due_at + interval '1 second'",
        "critical_due_at = critical_due_at + interval '1 second'",
    ],
)
def test_exception_identity_and_clocks_are_immutable(conn: Connection, graph: Graph, assignment: str) -> None:
    dispute_id = file_dispute(conn, graph)
    open_exception(conn, graph, dispute_id)
    code = violated(conn, f"UPDATE retention_exceptions SET {assignment} WHERE job_id = :job", job=graph.phase1.job_id)
    assert code == "trg_retention_exceptions_guard_update"


def test_exception_progress_columns_may_change_and_a_closed_exception_is_frozen(conn: Connection, graph: Graph) -> None:
    dispute_id = file_dispute(conn, graph)
    open_exception(conn, graph, dispute_id)
    conn.execute(
        text("UPDATE retention_exceptions SET warning_raised_at = clock_timestamp(), last_retry_at = clock_timestamp()")
    )
    conn.execute(text("UPDATE retention_exceptions SET status = 'CLOSED', closed_at = clock_timestamp()"))
    code = violated(conn, "UPDATE retention_exceptions SET status = 'OPEN', closed_at = NULL")
    assert code == "trg_retention_exceptions_guard_update"


# -- job_reputation_contributions: final correction CHECK and composite FK -------------------------


def test_the_transitional_check_is_gone_and_the_final_one_is_in_place(conn: Connection, graph: Graph) -> None:
    names = set(
        conn.execute(
            text(
                "SELECT conname FROM pg_constraint WHERE conrelid = 'job_reputation_contributions'::regclass "
                "AND contype = 'c'"
            )
        ).scalars()
    )
    assert "ck_job_reputation_contributions_phase2_no_correction" not in names
    assert {"ck_job_reputation_contributions_correction", "ck_job_reputation_contributions_correction_version"} <= names


def test_a_contribution_can_be_corrected_once_by_its_own_dispute(conn: Connection, graph: Graph) -> None:
    dispute_id = file_dispute(conn, graph)
    resolve(conn, dispute_id)
    params = contribution_params(
        graph.phase1, initial="SUCCESS", effective="WORKER_FAULT", dispute=dispute_id, version=1
    )
    conn.execute(text(CONTRIBUTION_INSERT), params)
    stored = conn.execute(
        text("SELECT effective_category, correction_version FROM job_reputation_contributions")
    ).one()
    assert tuple(stored) == ("WORKER_FAULT", 1)


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"version": 1, "dispute": None}, "ck_job_reputation_contributions_correction"),
        ({"version": 0, "effective": "WORKER_FAULT"}, "ck_job_reputation_contributions_correction"),
        ({"version": 2}, "ck_job_reputation_contributions_correction_version"),
    ],
)
def test_contribution_correction_checks_are_enforced_by_name(
    conn: Connection, graph: Graph, overrides: dict[str, object], constraint: str
) -> None:
    params = contribution_params(graph.phase1, **overrides)
    assert violated(conn, CONTRIBUTION_INSERT, **params) in {constraint, "ck_job_reputation_contributions_correction"}


def test_a_correction_cannot_cite_a_dispute_of_another_job(conn: Connection, graph: Graph) -> None:
    other = graph_without_contribution(conn)
    foreign_dispute = file_dispute(conn, other)
    params = contribution_params(graph.phase1, effective="WORKER_FAULT", dispute=foreign_dispute, version=1)
    assert violated(conn, CONTRIBUTION_INSERT, **params) == "fk_job_reputation_contributions_dispute"


def test_a_dispute_cited_by_a_contribution_cannot_be_deleted_alone(conn: Connection, graph: Graph) -> None:
    dispute_id = file_dispute(conn, graph)
    resolve(conn, dispute_id)
    conn.execute(
        text(CONTRIBUTION_INSERT),
        contribution_params(graph.phase1, effective="WORKER_FAULT", dispute=dispute_id, version=1),
    )
    assert violated(conn, "DELETE FROM disputes WHERE id = :id", id=dispute_id) == "fk_job_reputation_contributions_dispute"


# -- runtime privileges (SET ROLE on the groups and the logins) --------------------------------------


def as_role(conn: Connection, role: str) -> None:
    conn.execute(text(f'SET LOCAL ROLE "{role}"'))


def denied(conn: Connection, role: str, statement: str, **params: object) -> bool:
    savepoint = conn.begin_nested()
    as_role(conn, role)
    try:
        with pytest.raises(DBAPIError) as caught:
            conn.execute(text(statement), params)
        return caught.value.orig.sqlstate == DENIED
    finally:
        savepoint.rollback()


@pytest.mark.parametrize("role", ["gpm_api_rw", "gpm_api_app"])
def test_the_api_files_and_reads_disputes_and_nothing_else(conn: Connection, graph: Graph, role: str) -> None:
    savepoint = conn.begin_nested()
    as_role(conn, role)
    dispute_id = conn.execute(text(DISPUTE_INSERT), dispute_params(graph)).scalar_one()
    row = conn.execute(
        text(
            "SELECT id, job_id, signed_result_id, client_id, reason, status, decision, filed_at, resolved_at, "
            "decision_reason FROM disputes WHERE id = :id"
        ),
        {"id": dispute_id},
    ).one()
    assert row.status == "OPEN"
    savepoint.rollback()

    dispute_id = file_dispute(conn, graph)
    for statement in (
        "SELECT next_retry_at FROM disputes",
        "SELECT resolution_attempts FROM disputes",
        "UPDATE disputes SET reason = 'x' WHERE id = :id",
        "UPDATE disputes SET status = 'RESOLVED', decision = 'UPHELD', resolved_at = now() WHERE id = :id",
        "DELETE FROM disputes WHERE id = :id",
        "SELECT job_id FROM retention_exceptions",
        "INSERT INTO retention_exceptions (job_id) VALUES (gen_random_uuid())",
    ):
        params = {"id": dispute_id} if ":id" in statement else {}
        assert denied(conn, role, statement, **params), statement


@pytest.mark.parametrize("role", ["gpm_api_rw", "gpm_api_app"])
def test_the_api_cannot_forge_the_filing_time_or_a_resolution(conn: Connection, graph: Graph, role: str) -> None:
    for columns, values in (
        ("filed_at", "now() - interval '8 days'"),
        ("status", "'RESOLVED'"),
        ("decision", "'UPHELD'"),
        ("resolved_at", "now()"),
        ("decision_reason", "'x'"),
        ("next_retry_at", "now()"),
        ("resolution_attempts", "9"),
        ("id", "gen_random_uuid()"),
    ):
        statement = (
            f"INSERT INTO disputes (job_id, signed_result_id, client_id, reason, {columns}) "
            f"VALUES (:job, :result, :client, :reason, {values})"
        )
        assert denied(conn, role, statement, **dispute_params(graph)), columns


@pytest.mark.parametrize("role", ["gpm_manager_rw", "gpm_manager_app"])
def test_the_manager_writes_retention_exceptions_only(conn: Connection, graph: Graph, role: str) -> None:
    dispute_id = file_dispute(conn, graph)
    savepoint = conn.begin_nested()
    as_role(conn, role)
    conn.execute(text(EXCEPTION_INSERT), {"job": graph.phase1.job_id, "dispute": dispute_id, "at": FINISH_DUE_AT})
    conn.execute(text("UPDATE retention_exceptions SET warning_raised_at = clock_timestamp()"))
    conn.execute(text("UPDATE retention_exceptions SET last_retry_at = clock_timestamp()"))
    assert conn.execute(text("SELECT status, critical_due_at FROM retention_exceptions")).one().status == "OPEN"
    savepoint.rollback()

    open_exception(conn, graph, dispute_id)
    for statement in (
        "UPDATE retention_exceptions SET dispute_id = gen_random_uuid()",
        "UPDATE retention_exceptions SET critical_due_at = critical_due_at + interval '1 day'",
        "UPDATE retention_exceptions SET detected_at = now()",
        "DELETE FROM retention_exceptions",
        # 0028 (B-DIS authority) gives the Manager the lifecycle read and the resolution update; the filing evidence,
        # the free text and every identity column stay out of reach.
        "SELECT reason FROM disputes",
        "SELECT client_id FROM disputes",
        "SELECT filed_at FROM disputes",
        "UPDATE disputes SET reason = 'x'",
        "UPDATE disputes SET client_id = gen_random_uuid()",
        "INSERT INTO disputes (job_id) VALUES (gen_random_uuid())",
        "DELETE FROM disputes",
    ):
        assert denied(conn, role, statement), statement


def test_no_runtime_role_reads_the_protected_reference(conn: Connection, graph: Graph) -> None:
    for role in ("gpm_api_rw", "gpm_api_app", "gpm_manager_rw", "gpm_manager_app", "gpm_purge_rw"):
        assert denied(conn, role, "SELECT * FROM simulation_references"), role


def test_the_purge_group_holds_nothing_on_the_new_tables(conn: Connection, graph: Graph) -> None:
    held = conn.execute(
        text(
            "SELECT t.relname, p.privilege FROM (VALUES ('disputes'), ('retention_exceptions')) AS t(relname) "
            "CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'), ('REFERENCES'), "
            "('TRIGGER')) AS p(privilege) WHERE has_table_privilege('gpm_purge_rw', 'public.' || t.relname, "
            "p.privilege)"
        )
    ).all()
    assert held == []
    columns = conn.execute(
        text(
            "SELECT count(*) FROM pg_attribute a WHERE a.attrelid IN ('disputes'::regclass, "
            "'retention_exceptions'::regclass) AND a.attnum > 0 AND NOT a.attisdropped AND "
            "(has_column_privilege('gpm_purge_rw', a.attrelid, a.attnum, 'SELECT') "
            "OR has_column_privilege('gpm_purge_rw', a.attrelid, a.attnum, 'UPDATE'))"
        )
    ).scalar_one()
    assert columns == 0
