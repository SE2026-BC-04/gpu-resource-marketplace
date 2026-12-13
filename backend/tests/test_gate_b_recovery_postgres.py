"""``0014_gate_b_recovery``: the offline recovery of a held settlement slot (GBA-1, GBA-7 and parts of W10/W11).

TV1 ``DEC-P2B-GATEB-STEP4-10`` (issue #159 comment 7441587406): test-first development on a disposable PostgreSQL,
approved scope only. Proposal: #159 comment 7440134875. Two ``SECURITY DEFINER`` functions owned by the ``NOLOGIN``
role ``gpm_recovery_owner``; approval and application are done by two different personal logins. The functions are
disabled until an owner installs bounds. No production role, actor, credential or parameter exists here: every login
below is created by a test and dropped again. Only the disposable cluster that passes ``db_safety.py`` is used;
otherwise these tests are NOT_RUN.

Every refusal must change nothing: the slot and every business row are compared before and after.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from conftest import reset_schema
from db_safety import TestDatabase
from test_finalization_repository_support import (  # noqa: F401  (fixtures)
    Candidate,
    RunningJob,
    manager_engine,
    snapshot,
)
from test_settlement_fence_migration_postgres import (
    fallback_effects,
    finalize_effects,
    move,
    open_slot,
    reject,
    seed,
    slot,
    tx,
)

PARENT = "0013_worker_security_hold"
REVISION = "0014_gate_b_recovery"
HEAD = "0018_signed_result_read_grants"  # what the migrated fixture holds
OWNER_ROLE = "gpm_recovery_owner"
APPROVER = "gpm_recovery_approver"
EXECUTOR = "gpm_recovery_executor"
APPROVE = "settlement_approve"
APPLY = "settlement_apply"
BOUNDS = "fn_settlement_recovery_bounds"
DIGEST = hashlib.sha256(b"offline evidence").digest()
ENTRIES, BYTES, REFERENCE = 8, 20000, 64
APPROVAL_FIXED, APPLY_WORST = 931, 916  # kept equal to the revision constants (checked by the worst-case test)
INT4_MAX, INT8_MAX = 2**31 - 1, 2**63 - 1


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


@pytest.fixture
def at_parent(db_engine: Engine, test_database: TestDatabase, alembic_config: Config) -> Iterator[Engine]:
    reset_schema(db_engine, test_database)
    command.upgrade(alembic_config, PARENT)
    try:
        yield db_engine
    finally:
        reset_schema(db_engine, test_database)


def run(engine: Engine, *statements: str) -> None:
    with engine.begin() as c:
        for statement in statements:
            c.exec_driver_sql(statement)


def install_bounds(owner: Engine, entries: int | None = ENTRIES, size: int | None = BYTES, ref: int | None = REFERENCE) -> None:
    """The reviewed owner step that enables recovery; a test stand-in with literals."""
    row = "" if entries is None else f"SELECT {entries}, {size}, {ref}"
    run(
        owner,
        f"CREATE OR REPLACE FUNCTION public.{BOUNDS}() RETURNS TABLE(max_entries integer, max_bytes integer, "
        f"evidence_ref_max_length integer) LANGUAGE sql STABLE SET search_path = pg_catalog AS $b$ "
        f"{row if row else 'SELECT 1, 1, 1 WHERE false'} $b$",
    )


@contextmanager
def personal_login(owner: Engine, test_database: TestDatabase, *groups: str, options: str = "") -> Iterator[tuple[str, Engine]]:
    """A named person as an operator would create it: own login, random password, always dropped again."""
    name = f"rec_{secrets.token_hex(5)}"
    password = secrets.token_hex(16)
    run(
        owner,
        f"CREATE ROLE {name} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT "
        f"PASSWORD '{password}'",
        *([f"ALTER ROLE {name} {options}"] if options else []),
        *(f"GRANT {group} TO {name}" for group in groups),
    )
    url = make_url(test_database.url).set(username=name, password=password)
    engine = create_engine(url.render_as_string(hide_password=False), poolclass=NullPool)
    try:
        yield name, engine
    finally:
        engine.dispose()
        run(
            owner,
            f"SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename = '{name}'",
            f"DROP ROLE IF EXISTS {name}",
        )


def held_job(owner: Engine, kind: str = "FALLBACK", state: str = "UNRESOLVED") -> tuple[RunningJob, Candidate | None, uuid.UUID]:
    """A RUNNING Job whose slot is held, effects absent (the Job graph of ``seed``)."""
    job, candidate = seed(owner, candidate=kind != "FALLBACK")
    with tx(owner) as c:
        operation = open_slot(c, job, kind, candidate)
    if state == "UNRESOLVED":
        with tx(owner) as c:
            move(c, job, "UNRESOLVED", reason="COMMIT_UNKNOWN")
    return job, candidate, operation


def settle(owner: Engine, job: RunningJob, candidate: Candidate | None, kind: str) -> None:
    """The effects of ``kind`` plus a committed closure, then the unresolved tightening: held with a settled graph."""
    with tx(owner) as c:
        if kind == "FINALIZE":
            finalize_effects(c, job, candidate)  # type: ignore[arg-type]
            c.execute(
                text(
                    "INSERT INTO job_reputation_contributions (job_id, worker_id, initial_category, effective_category, "
                    "applied_at, updated_at) VALUES (:j, :w, 'SUCCESS', 'SUCCESS', clock_timestamp(), clock_timestamp())"
                ),
                {"j": job.job_id, "w": job.worker_id},
            )
        elif kind == "FALLBACK":
            fallback_effects(c, job)
        else:
            reject(c, candidate)  # type: ignore[arg-type]
        move(c, job, "CLOSED", closed_as="COMMITTED")
    with tx(owner) as c:
        move(c, job, "UNRESOLVED", reason="COMMIT_UNKNOWN")


def approve_sql(**over: Any) -> tuple[str, dict[str, Any]]:
    values: dict[str, Any] = {
        "dec": "RELEASE", "dig": DIGEST, "opref": "ticket:INC-1", "evref": "bundle:2026-12-06/a", "req": str(uuid.uuid4()),
    }
    values.update(over)
    return (
        f"SELECT public.{APPROVE}(CAST(:job AS uuid), CAST(:op AS uuid), CAST(:ver AS bigint), :dec, "
        "CAST(:dig AS bytea), :opref, :evref, CAST(:req AS uuid))",
        values,
    )


def apply_sql(**over: Any) -> tuple[str, dict[str, Any]]:
    values: dict[str, Any] = {"dec": "RELEASE", "dig": DIGEST, "req": str(uuid.uuid4())}
    values.update(over)
    return (
        f"SELECT public.{APPLY}(CAST(:job AS uuid), CAST(:op AS uuid), CAST(:ver AS bigint), :dec, "
        "CAST(:dig AS bytea), CAST(:req AS uuid))",
        values,
    )


def identity(owner: Engine, job: RunningJob) -> dict[str, Any]:
    state = slot(owner, job)
    return {"job": job.job_id, "op": str(state["operation_id"]), "ver": state["version"]}


def call(engine: Engine, built: tuple[str, dict[str, Any]], **identity_values: Any) -> Any:
    statement, values = built
    with engine.begin() as c:
        return c.execute(text(statement), {**identity_values, **values}).scalar_one()


def refused_with(
    owner: Engine, subject: RunningJob, engine: Engine, built: tuple[str, dict[str, Any]], reason: str, **identity_values: Any
) -> str:
    """The call fails with the named refusal and the slot and every business row stay as they were."""
    before = snapshot(owner, subject), slot(owner, subject)
    with pytest.raises(DBAPIError) as caught:
        call(engine, built, **identity_values)
    assert reason in str(caught.value.orig), str(caught.value.orig)
    assert (snapshot(owner, subject), slot(owner, subject)) == before
    return str(getattr(caught.value.orig, "sqlstate", ""))


def log_of(owner: Engine, job: RunningJob) -> list[dict[str, Any]]:
    value = slot(owner, job)["recovery_log"]
    return value if isinstance(value, list) else json.loads(value)


def approved_and_applied(owner: Engine, test_database: TestDatabase, job: RunningJob, decision: str) -> tuple[Any, Any]:
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (_, executor):
        first = call(approver, approve_sql(dec=decision), **ids)
        second = call(executor, apply_sql(dec=decision), **ids)
    return first, second


# --- GBA-1: roles, ownership, grants, upgrade and downgrade -------------------------------


def test_the_revision_follows_the_hold_and_creates_the_functions_owned_by_the_recovery_owner(owner: Engine) -> None:
    with owner.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == HEAD
        rows = c.execute(
            text(
                "SELECT p.proname, r.rolname, p.prosecdef, p.proconfig, p.provolatile FROM pg_proc p "
                "JOIN pg_roles r ON r.oid = p.proowner WHERE p.pronamespace = 'public'::regnamespace "
                "AND p.proname IN (:a, :b, :c) ORDER BY p.proname"
            ),
            {"a": APPROVE, "b": APPLY, "c": BOUNDS},
        ).all()
    by_name = {row.proname: row for row in rows}
    assert set(by_name) == {APPROVE, APPLY, BOUNDS}
    for name in (APPROVE, APPLY):
        assert by_name[name].rolname == OWNER_ROLE and by_name[name].prosecdef
        assert by_name[name].proconfig == ["search_path=pg_catalog"]
    assert by_name[BOUNDS].rolname == OWNER_ROLE and not by_name[BOUNDS].prosecdef


def test_only_the_matching_group_may_execute_each_function(owner: Engine) -> None:
    with owner.connect() as c:
        def can(role: str, function: str) -> bool:
            return bool(
                c.execute(
                    text("SELECT has_function_privilege(CAST(:r AS name), p.oid, 'EXECUTE') FROM pg_proc p "
                         "WHERE p.pronamespace = 'public'::regnamespace AND p.proname = :f"),
                    {"r": role, "f": function},
                ).scalar_one()
            )

        assert can(APPROVER, APPROVE) and not can(EXECUTOR, APPROVE)
        assert can(EXECUTOR, APPLY) and not can(APPROVER, APPLY)
        for role in ("public", "gpm_api_rw", "gpm_manager_rw", "gpm_provision_rw"):
            for function in (APPROVE, APPLY, BOUNDS):
                assert not can(role, function), (role, function)
        assert not can(APPROVER, BOUNDS) and not can(EXECUTOR, BOUNDS)


def test_the_recovery_roles_are_nologin_and_the_owner_has_no_members(owner: Engine) -> None:
    with owner.connect() as c:
        rows = {
            row.rolname: row
            for row in c.execute(
                text("SELECT rolname, rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls "
                     "FROM pg_roles WHERE rolname IN (:o, :a, :e)"),
                {"o": OWNER_ROLE, "a": APPROVER, "e": EXECUTOR},
            )
        }
        members = c.execute(
            text("SELECT count(*) FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid WHERE g.rolname = :o"),
            {"o": OWNER_ROLE},
        ).scalar_one()
    assert set(rows) == {OWNER_ROLE, APPROVER, EXECUTOR}
    assert not any(
        row.rolcanlogin or row.rolsuper or row.rolcreaterole or row.rolcreatedb or row.rolreplication or row.rolbypassrls
        for row in rows.values()
    )
    assert members == 0


OWNER_READS = {
    ("execution_attempts", "job_id"), ("execution_attempts", "attempt_id"),
    *(("execution_attempts", f"settlement_{n}") for n in (
        "state", "version", "operation_id", "kind", "inbox_id", "result_id", "rejection_code",
        "unresolved_reason", "closed_as", "recovery_log")),
    *(("gpu_listings", n) for n in ("id",)),
    *(("jobs", n) for n in ("id", "listing_id", "status", "failure_reason", "requested_gpu_count")),
    *(("allocations", n) for n in ("job_id", "state", "gpu_count")),
    *(("result_inbox", n) for n in ("id", "bound_job_id", "bound_attempt_id", "result_id", "state", "rejection_code")),
    *(("signed_results", n) for n in ("job_id", "attempt_id", "result_id")),
    ("job_reputation_contributions", "job_id"),
}
OWNER_WRITES = {
    ("execution_attempts", f"settlement_{n}") for n in ("state", "version", "closed_as", "unresolved_reason", "recovery_log")
} | {("gpu_listings", "id"), ("jobs", "id")}


def column_privileges(owner: Engine, role: str, privilege: str) -> set[tuple[str, str]]:
    with owner.connect() as c:
        rows = c.execute(
            text(
                "SELECT c.relname, a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid "
                "AND a.attnum > 0 AND NOT a.attisdropped WHERE c.relnamespace = 'public'::regnamespace "
                "AND c.relkind = 'r' AND has_column_privilege(CAST(:r AS name), c.oid, a.attnum, CAST(:p AS text))"
            ),
            {"r": role, "p": privilege},
        )
        return {(row.relname, row.attname) for row in rows}


def test_the_owner_holds_exactly_the_approved_column_reads_and_writes(owner: Engine) -> None:
    assert column_privileges(owner, OWNER_ROLE, "SELECT") == OWNER_READS
    assert column_privileges(owner, OWNER_ROLE, "UPDATE") == OWNER_WRITES
    for privilege in ("INSERT", "REFERENCES"):
        assert column_privileges(owner, OWNER_ROLE, privilege) == set()
    with owner.connect() as c:
        assert not c.execute(
            text("SELECT bool_or(has_table_privilege(CAST(:r AS name), c.oid, p)) FROM pg_class c "
                 "CROSS JOIN unnest(ARRAY['DELETE','TRUNCATE','TRIGGER']) AS p WHERE c.relnamespace = 'public'::regnamespace "
                 "AND c.relkind = 'r'"),
            {"r": OWNER_ROLE},
        ).scalar_one()


@pytest.mark.parametrize("group", [APPROVER, EXECUTOR])
def test_the_groups_hold_the_same_reads_and_no_writes(owner: Engine, group: str) -> None:
    assert column_privileges(owner, group, "SELECT") == OWNER_READS
    for privilege in ("INSERT", "UPDATE", "REFERENCES"):
        assert column_privileges(owner, group, privilege) == set()


@pytest.mark.parametrize("grant", sorted(OWNER_READS | OWNER_WRITES), ids=lambda g: f"{g[0]}.{g[1]}")
def test_every_owner_grant_is_needed_by_the_two_functions(owner: Engine, test_database: TestDatabase, grant: tuple[str, str]) -> None:
    """Revoke one column grant: the approve and apply path of one Job must then fail. No grant without a reason."""
    table, column = grant
    privilege = "UPDATE" if grant in OWNER_WRITES else "SELECT"
    install_bounds(owner)
    job, _, _ = held_job(owner)
    run(owner, f"REVOKE {privilege} ({column}) ON public.{table} FROM {OWNER_ROLE}")
    with pytest.raises(DBAPIError) as caught:
        approved_and_applied(owner, test_database, job, "RELEASE")
    assert "permission denied" in str(caught.value.orig)


def test_the_happy_path_of_release_lifts_the_slot_and_changes_no_business_row(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, operation = held_job(owner)
    before = snapshot(owner, job)
    first, second = approved_and_applied(owner, test_database, job, "RELEASE")
    state = slot(owner, job)
    assert (state["state"], state["closed_as"], state["unresolved_reason"], state["version"]) == ("IDLE", "LIFTED", None, 3)
    assert state["operation_id"] == operation  # the identity stays until the next intent
    assert snapshot(owner, job) == before
    records = log_of(owner, job)
    assert [r["type"] for r in records] == ["APPROVAL", "APPLY"] and [r["seq"] for r in records] == [1, 2]
    assert first["seq"] == 1 and second["seq"] == 2 and records[1]["approval_seq"] == 1
    assert records[0]["actor"] != records[1]["actor"]


def test_downgrade_refuses_a_log_that_holds_recovery_records_and_changes_nothing(
    owner: Engine, test_database: TestDatabase, alembic_config: Config
) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    approved_and_applied(owner, test_database, job, "RELEASE")
    with pytest.raises(RuntimeError, match="recovery record"):
        command.downgrade(alembic_config, PARENT)
    with owner.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == HEAD
    assert len(log_of(owner, job)) == 2


def test_downgrade_of_an_unused_revision_restores_the_parent_and_drops_every_object(
    owner: Engine, alembic_config: Config
) -> None:
    command.downgrade(alembic_config, PARENT)
    with owner.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == PARENT
        assert not c.execute(
            text("SELECT count(*) FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND proname IN (:a, :b, :c)"),
            {"a": APPROVE, "b": APPLY, "c": BOUNDS},
        ).scalar_one()
    assert column_privileges(owner, OWNER_ROLE, "SELECT") == set()
    command.upgrade(alembic_config, REVISION)


def test_upgrade_refuses_a_missing_recovery_group_before_any_change(at_parent: Engine, alembic_config: Config) -> None:
    run(
        at_parent,
        f"DO $$ BEGIN EXECUTE format('REVOKE ALL ON DATABASE %%I FROM {EXECUTOR}', current_database()); END $$",
        f"DROP ROLE {EXECUTOR}",
    )
    try:
        with pytest.raises(RuntimeError, match=EXECUTOR):
            command.upgrade(alembic_config, REVISION)
        with at_parent.connect() as c:
            assert c.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == PARENT
            assert not c.execute(text("SELECT count(*) FROM pg_proc WHERE proname = :a"), {"a": APPROVE}).scalar_one()
    finally:
        run(at_parent, f"CREATE ROLE {EXECUTOR} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT")


def test_upgrade_refuses_a_member_of_the_recovery_owner_before_any_change(
    at_parent: Engine, test_database: TestDatabase, alembic_config: Config
) -> None:
    with personal_login(at_parent, test_database, OWNER_ROLE):
        with pytest.raises(RuntimeError, match="member"):
            command.upgrade(alembic_config, REVISION)
    with at_parent.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == PARENT


def test_upgrade_refuses_a_recovery_owner_that_can_log_in(at_parent: Engine, alembic_config: Config) -> None:
    run(at_parent, f"ALTER ROLE {OWNER_ROLE} LOGIN")
    try:
        with pytest.raises(RuntimeError, match="LOGIN"):
            command.upgrade(alembic_config, REVISION)
    finally:
        run(at_parent, f"ALTER ROLE {OWNER_ROLE} NOLOGIN")


# --- GBA-7 bounds: disabled by default, fail closed, nothing truncated ----------------------


def test_the_functions_are_disabled_until_an_owner_installs_bounds(owner: Engine, test_database: TestDatabase) -> None:
    job, _, _ = held_job(owner)
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        refused_with(owner, job, approver, approve_sql(), "recovery_bounds_invalid", **identity(owner, job))


@pytest.mark.parametrize(
    "bounds",
    [
        (0, BYTES, REFERENCE), (1, BYTES, REFERENCE), (ENTRIES, 100, REFERENCE), (ENTRIES, BYTES, 0),
        (ENTRIES, 2 * (APPROVAL_FIXED + 2 * 64) + 3, 64),
        (ENTRIES, INT4_MAX, INT4_MAX),  # the minimum for this reference length does not fit in 32 bits
    ],
    ids=["zero-entries", "one-entry", "small-bytes", "zero-reference", "one-byte-short", "reference-overflows-int4"],
)
def test_invalid_bounds_refuse_every_call(owner: Engine, test_database: TestDatabase, bounds: tuple[int, int, int]) -> None:
    install_bounds(owner, *bounds)
    job, _, _ = held_job(owner)
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        refused_with(owner, job, approver, approve_sql(), "recovery_bounds_invalid", **identity(owner, job))


def test_two_bounds_rows_are_not_a_valid_configuration(owner: Engine, test_database: TestDatabase) -> None:
    run(
        owner,
        f"CREATE OR REPLACE FUNCTION public.{BOUNDS}() RETURNS TABLE(max_entries integer, max_bytes integer, "
        f"evidence_ref_max_length integer) LANGUAGE sql STABLE SET search_path = pg_catalog AS $b$ "
        f"SELECT {ENTRIES}, {BYTES}, {REFERENCE} UNION ALL SELECT {ENTRIES}, {BYTES}, {REFERENCE} + 1 $b$",
    )
    job, _, _ = held_job(owner)
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        refused_with(owner, job, approver, approve_sql(), "recovery_bounds_invalid", **identity(owner, job))


def test_a_reference_beyond_the_bound_or_outside_the_ascii_format_is_refused(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        for field in ("opref", "evref"):
            for value in ("x" * (REFERENCE + 1), "", "été", "-lead", "has space", "a\nb"):
                refused_with(owner, job, approver, approve_sql(**{field: value}), "recovery_reference", **identity(owner, job))
        call(approver, approve_sql(opref="x" * REFERENCE, evref="y" * REFERENCE), **identity(owner, job))


def test_the_entry_limit_leaves_room_for_the_apply_and_a_full_log_refuses_without_truncation(
    owner: Engine, test_database: TestDatabase
) -> None:
    install_bounds(owner, entries=3)
    job, _, _ = held_job(owner)
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (_, executor):
        ids = identity(owner, job)
        call(approver, approve_sql(dec="KEEP"), **ids)  # 1 of 3
        call(approver, approve_sql(dec="KEEP"), **ids)  # 2 of 3
        # a third approval would leave no room for the apply: refused, nothing dropped
        refused_with(owner, job, approver, approve_sql(dec="RELEASE"), "recovery_log_full", **ids)
        call(approver, approve_sql(dec="KEEP"), **ids)  # the last entry is still possible for a KEEP
        refused_with(owner, job, approver, approve_sql(dec="KEEP"), "recovery_log_full", **ids)
        refused_with(owner, job, executor, apply_sql(dec="RELEASE"), "recovery_", **ids)
    assert len(log_of(owner, job)) == 3


def test_the_byte_limit_is_measured_on_the_resulting_log(owner: Engine, test_database: TestDatabase) -> None:
    worst = APPROVAL_FIXED + 2 * REFERENCE
    install_bounds(owner, entries=50, size=2 * worst + 4)
    job, _, _ = held_job(owner)
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        ids = identity(owner, job)
        call(approver, approve_sql(dec="KEEP"), **ids)
        used = len(json.dumps(log_of(owner, job)))  # a lower bound of the stored text size
        assert used < 2 * worst + 4
        for _ in range(10):
            try:
                call(approver, approve_sql(dec="KEEP"), **ids)
            except DBAPIError as error:
                assert "recovery_log_full" in str(error.orig)
                break
        else:  # pragma: no cover
            raise AssertionError("the byte limit never refused")


def log_bytes(owner: Engine, job: RunningJob) -> int:
    with owner.connect() as c:
        return c.execute(
            text("SELECT octet_length(settlement_recovery_log::text) FROM execution_attempts WHERE attempt_id = :a"),
            {"a": job.attempt_id},
        ).scalar_one()


def test_an_approval_leaves_room_for_the_larger_of_the_apply_and_a_keep_withdrawal(owner: Engine, test_database: TestDatabase) -> None:
    """R177-05: after a non-KEEP approval the operator can still withdraw it, and a withdrawal is an approval-sized record."""
    install_bounds(owner, entries=50, size=100000)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    long_refs = {"opref": "o" * REFERENCE, "evref": "e" * REFERENCE}
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        call(approver, approve_sql(dec="KEEP", **long_refs), **ids)
        used = log_bytes(owner, job)  # one record: '[' + record + ']'
        # the log after one more record of the same shape (a RELEASE record is 3 bytes longer than a KEEP record)
        after_next = 2 * used + 3
        worst_withdrawal = APPROVAL_FIXED + 2 * REFERENCE
        # room for the next approval and an apply record but not for an approval-sized withdrawal: refused
        install_bounds(owner, entries=50, size=after_next + (APPLY_WORST + worst_withdrawal) // 2)
        refused_with(owner, job, approver, approve_sql(dec="RELEASE", **long_refs), "recovery_log_full", **ids)
        # one byte short of the worst withdrawal and its ", " separator: refused
        install_bounds(owner, entries=50, size=after_next + worst_withdrawal + 1)
        refused_with(owner, job, approver, approve_sql(dec="RELEASE", **long_refs), "recovery_log_full", **ids)
        # exactly that room: accepted, and the withdrawal then still fits
        install_bounds(owner, entries=50, size=after_next + worst_withdrawal + 2)
        call(approver, approve_sql(dec="RELEASE", **long_refs), **ids)
        call(approver, approve_sql(dec="KEEP", **long_refs), **ids)
    assert [r["decision"] for r in log_of(owner, job)] == ["KEEP", "RELEASE", "KEEP"]


def text_size(owner: Engine, record: dict[str, Any]) -> int:
    with owner.connect() as c:
        return c.execute(text("SELECT octet_length(CAST(CAST(:r AS jsonb) AS text))"), {"r": json.dumps(record)}).scalar_one()


# Every value a record field can take at its longest: the widths of the column types, the longest member of each closed
# set, and a 63-byte role name of control characters (``jsonb`` writes each as six bytes; an oid is written as a string).
LONGEST_COMMON = f"""
    'seq', {INT4_MAX}, 'decision', 'CONFIRM_SETTLED', 'request_id', gen_random_uuid()::text,
    'operation_id', gen_random_uuid()::text, 'version', {INT8_MAX}, 'kind', 'FALLBACK', 'prior_state', 'UNRESOLVED',
    'reason', 'ROLLBACK_UNPROVEN', 'closed_as', 'ROLLED_BACK', 'graph', 'SETTLED_FALLBACK', 'actor', repeat(chr(1), 63),
    'actor_oid', '4294967295'::oid, 'at', '2026-12-07T00:00:00.000000Z', 'evidence_sha256', repeat('a', 64)
"""
LONGEST_APPROVAL = f"jsonb_build_object('type', 'APPROVAL', 'operator_ref', '', 'evidence_ref', '', {LONGEST_COMMON})"
LONGEST_APPLY = f"jsonb_build_object('type', 'APPLY', 'approval_seq', {INT4_MAX}, {LONGEST_COMMON})"


def test_the_record_constants_are_the_largest_record_of_the_accepted_domain(
    owner: Engine, test_database: TestDatabase, alembic_config: Config
) -> None:
    from alembic.script import ScriptDirectory

    module = ScriptDirectory.from_config(alembic_config).get_revision(REVISION).module
    with owner.connect() as c:
        approval = c.execute(text(f"SELECT octet_length({LONGEST_APPROVAL}::text), {LONGEST_APPROVAL}")).one()
        applied = c.execute(text(f"SELECT octet_length({LONGEST_APPLY}::text), {LONGEST_APPLY}")).one()
        values = c.execute(
            text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_execution_attempts_settlement_values'")
        ).scalar_one()
        widths = dict(
            c.execute(
                text(
                    "SELECT column_name, coalesce(character_maximum_length::text, data_type) FROM information_schema.columns "
                    "WHERE table_name = 'execution_attempts' AND column_name LIKE 'settlement%'"
                )
            ).all()
        )
    assert (module.APPROVAL_FIXED, module.APPROVAL_PER_REFERENCE_BYTE, module.APPLY_WORST) == (approval[0], 2, applied[0])
    assert (APPROVAL_FIXED, APPLY_WORST) == (approval[0], applied[0])
    # the closed sets the maxima were taken from (a new member needs this bound reviewed), and the type of the version
    assert set(re.findall(r"'([A-Z_]+)'", values)) == {
        "COMMITTED", "NO_EFFECT", "ROLLED_BACK", "LIFTED",
        "COMMIT_UNKNOWN", "VERDICT_CHANGED", "ROLLBACK_UNPROVEN", "CONTRADICTION",
    }
    assert widths["settlement_version"] == "bigint" and widths["settlement_kind"] == "8"
    # the real records have exactly the fields that were measured
    install_bounds(owner)
    first, second = approved_and_applied(owner, test_database, held_job(owner)[0], "RELEASE")
    assert set(first) == set(approval[1]) and set(second) == set(applied[1])


@contextmanager
def escaped_name_login(owner: Engine, test_database: TestDatabase, group: str, letter: str) -> Iterator[Engine]:
    """A 63-byte role name that ``jsonb`` writes six times as long."""
    name = chr(1) * 62 + letter
    password = secrets.token_hex(16)
    run(owner, f"CREATE ROLE \"{name}\" LOGIN PASSWORD '{password}'", f"GRANT {group} TO \"{name}\"")
    url = make_url(test_database.url).set(username=name, password=password)
    engine = create_engine(url, poolclass=NullPool)
    try:
        yield engine
    finally:
        engine.dispose()
        run(owner, f"SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename = '{name}'", f"DROP ROLE \"{name}\"")


def at_version(owner: Engine, job: RunningJob, version: int) -> None:
    """Fixture only: the guard allows one step at a time, so the boundary value is written with the guard off."""
    with owner.begin() as c:
        c.exec_driver_sql("ALTER TABLE execution_attempts DISABLE TRIGGER USER")
        c.execute(text("UPDATE execution_attempts SET settlement_version = :v WHERE job_id = :j"), {"v": version, "j": job.job_id})
        c.exec_driver_sql("ALTER TABLE execution_attempts ENABLE TRIGGER USER")


def test_the_longest_actor_names_and_version_fit_a_log_of_exactly_the_minimum_size(
    owner: Engine, test_database: TestDatabase
) -> None:
    job, _, _ = held_job(owner)
    at_version(owner, job, INT8_MAX - 1)
    minimum = 2 * (APPROVAL_FIXED + 2 * REFERENCE) + 4
    install_bounds(owner, entries=2, size=minimum)
    ids = identity(owner, job)
    refs = {"opref": "o" * REFERENCE, "evref": "e" * REFERENCE}
    with escaped_name_login(owner, test_database, APPROVER, "a") as approver, escaped_name_login(
        owner, test_database, EXECUTOR, "e"
    ) as executor:
        approval = call(approver, approve_sql(**refs), **ids)
        applied = call(executor, apply_sql(), **ids)
    assert approval["version"] == INT8_MAX - 1
    assert text_size(owner, approval) <= APPROVAL_FIXED + 2 * REFERENCE
    assert text_size(owner, applied) <= APPLY_WORST
    assert log_bytes(owner, job) <= minimum


def test_a_version_that_cannot_be_incremented_fails_closed(owner: Engine, test_database: TestDatabase) -> None:
    job, _, _ = held_job(owner)
    at_version(owner, job, INT8_MAX)
    install_bounds(owner)
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (_, executor):
        call(approver, approve_sql(), **ids)
        refused_with(owner, job, executor, apply_sql(), "bigint out of range", **ids)


def test_the_largest_integer_bounds_are_usable(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner, entries=INT4_MAX, size=INT4_MAX, ref=(INT4_MAX - 4) // 4 - APPROVAL_FIXED)
    job, _, _ = held_job(owner)
    approved_and_applied(owner, test_database, job, "RELEASE")
    assert [r["type"] for r in log_of(owner, job)] == ["APPROVAL", "APPLY"]


# --- GBA-7 actors: who may call, and as whom -----------------------------------------------


def test_self_approval_and_holding_both_groups_are_refused(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (name, person):
        call(person, approve_sql(), **ids)
        run(owner, f"GRANT {EXECUTOR} TO {name}")  # the same person later also holds the executor group
        refused_with(owner, job, person, apply_sql(), "recovery_actor", **ids)
        refused_with(owner, job, person, approve_sql(dec="KEEP"), "recovery_actor", **ids)


def test_a_login_in_the_wrong_group_cannot_call_the_function(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with personal_login(owner, test_database, EXECUTOR) as (_, executor), personal_login(owner, test_database, APPROVER) as (
        _,
        approver,
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            call(executor, approve_sql(), **ids)
        with pytest.raises(DBAPIError, match="permission denied"):
            call(approver, apply_sql(), **ids)
    assert log_of(owner, job) == []


@pytest.mark.parametrize("extra", ["gpm_api_rw", "gpm_manager_rw", "gpm_provision_rw"])
def test_a_runtime_or_provisioning_member_is_refused_as_an_actor(owner: Engine, test_database: TestDatabase, extra: str) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    with personal_login(owner, test_database, APPROVER, extra) as (_, person):
        refused_with(owner, job, person, approve_sql(), "recovery_actor", **identity(owner, job))


@pytest.mark.parametrize("attribute", ["SUPERUSER", "CREATEROLE", "REPLICATION", "BYPASSRLS"])
def test_a_privileged_login_is_refused_as_an_actor(owner: Engine, test_database: TestDatabase, attribute: str) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    with personal_login(owner, test_database, APPROVER, options=attribute) as (_, person):
        refused_with(owner, job, person, approve_sql(), "recovery_actor", **identity(owner, job))


def test_the_superuser_and_the_database_owner_are_never_actors_even_through_set_role(owner: Engine) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    statement, values = approve_sql()
    before = snapshot(owner, job), slot(owner, job)
    with owner.connect() as c:
        transaction = c.begin()
        c.exec_driver_sql(f"SET LOCAL ROLE {APPROVER}")  # session_user stays the owner: the actor is refused
        with pytest.raises(DBAPIError) as caught:
            c.execute(text(statement), {**identity(owner, job), **values})
        transaction.rollback()
    assert "recovery_actor" in str(caught.value.orig)
    assert (snapshot(owner, job), slot(owner, job)) == before


def test_a_recovery_login_has_no_dml_on_any_table(owner: Engine, test_database: TestDatabase) -> None:
    job, _, _ = held_job(owner)
    with personal_login(owner, test_database, APPROVER) as (_, person):
        for statement in (
            "UPDATE execution_attempts SET settlement_recovery_log = '[]'::jsonb",
            "UPDATE execution_attempts SET settlement_state = 'IDLE'",
            "UPDATE jobs SET status = 'FAILED'",
            "DELETE FROM execution_attempts",
            "INSERT INTO signed_results DEFAULT VALUES",
        ):
            with pytest.raises(DBAPIError, match="permission denied"), person.begin() as c:
                c.exec_driver_sql(statement)
    assert log_of(owner, job) == []


def test_a_hostile_search_path_and_temporary_objects_change_nothing(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    run(
        owner,
        "CREATE SCHEMA evil",
        f"GRANT USAGE ON SCHEMA evil TO {APPROVER}",
        "CREATE FUNCTION evil.jsonb_array_length(jsonb) RETURNS integer LANGUAGE sql AS 'SELECT 0'",
        "CREATE FUNCTION evil.clock_timestamp() RETURNS timestamptz LANGUAGE sql AS $$SELECT '1999-01-01'::timestamptz$$",
        f"GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA evil TO {APPROVER}",
    )
    try:
        with personal_login(owner, test_database, APPROVER) as (name, person):
            run(owner, f"DO $$ BEGIN EXECUTE format('GRANT TEMPORARY ON DATABASE %%I TO {name}', current_database()); END $$")
            statement, values = approve_sql()
            try:
                with person.begin() as c:
                    c.exec_driver_sql("SET LOCAL search_path = evil, public, pg_temp")
                    c.exec_driver_sql("CREATE TEMP TABLE execution_attempts (job_id uuid)")
                    record = c.execute(text(statement), {**identity(owner, job), **values}).scalar_one()
            finally:  # the database ACL outlives the schema reset and would block DROP ROLE
                run(owner, f"DO $$ BEGIN EXECUTE format('REVOKE TEMPORARY ON DATABASE %%I FROM {name}', current_database()); END $$")
        assert record["at"][:4] != "1999"
        assert len(log_of(owner, job)) == 1
    finally:
        run(owner, "DROP SCHEMA evil CASCADE")


# --- GBA-7 binding: an approval is for one operation, version, decision and digest -----------


@pytest.mark.parametrize(
    "mismatch",
    [
        {"op": str(uuid.uuid4())},
        {"ver": 99},
        {"dec": "CONFIRM_SETTLED"},
        {"dig": hashlib.sha256(b"other").digest()},
    ],
    ids=["operation", "version", "decision", "digest"],
)
def test_the_apply_refuses_any_difference_from_the_last_approval(
    owner: Engine, test_database: TestDatabase, mismatch: dict[str, Any]
) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (_, executor):
        call(approver, approve_sql(), **ids)
        reason = "recovery_stale" if set(mismatch) & {"op", "ver"} else "recovery_binding"
        refused_with(owner, job, executor, apply_sql(**mismatch), reason, **{**ids, **{k: v for k, v in mismatch.items() if k in ids}})
    assert slot(owner, job)["state"] == "UNRESOLVED"


def test_the_apply_without_any_approval_is_refused(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    with personal_login(owner, test_database, EXECUTOR) as (_, executor):
        refused_with(owner, job, executor, apply_sql(), "recovery_binding", **identity(owner, job))


def test_only_the_last_record_counts_and_a_keep_withdraws_an_approval(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (_, executor):
        call(approver, approve_sql(), **ids)
        call(approver, approve_sql(dec="KEEP"), **ids)
        refused_with(owner, job, executor, apply_sql(), "recovery_binding", **ids)
        call(approver, approve_sql(), **ids)  # a new approval is possible again
        call(executor, apply_sql(), **ids)
    assert [r["type"] for r in log_of(owner, job)] == ["APPROVAL", "APPROVAL", "APPROVAL", "APPLY"]


@pytest.mark.parametrize("change", ["nologin", "dropped", "recreated", "also-executor", "superuser"])
def test_an_approver_who_is_gone_or_changed_no_longer_backs_the_approval(owner: Engine, test_database: TestDatabase, change: str) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with personal_login(owner, test_database, EXECUTOR) as (_, executor):
        with personal_login(owner, test_database, APPROVER) as (name, approver):
            call(approver, approve_sql(), **ids)
            approver.dispose()
            if change == "nologin":
                run(owner, f"ALTER ROLE {name} NOLOGIN")
            elif change == "also-executor":
                run(owner, f"GRANT {EXECUTOR} TO {name}")
            elif change == "superuser":
                run(owner, f"ALTER ROLE {name} SUPERUSER")
            elif change in ("dropped", "recreated"):
                run(owner, f"SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename = '{name}'",
                    f"DROP ROLE {name}")
                if change == "recreated":
                    run(owner, f"CREATE ROLE {name} NOLOGIN", f"GRANT {APPROVER} TO {name}")
            refused_with(owner, job, executor, apply_sql(), "recovery_approver", **ids)
            run(owner, f"DROP ROLE IF EXISTS {name}") if change == "recreated" else None


@contextmanager
def recreated_login(owner: Engine, test_database: TestDatabase, name: str, *groups: str) -> Iterator[Engine]:
    """A login with the same name as a dropped one: a different role, a different OID."""
    password = secrets.token_hex(16)
    run(owner, f"CREATE ROLE {name} LOGIN NOSUPERUSER INHERIT PASSWORD '{password}'", *(f"GRANT {g} TO {name}" for g in groups))
    url = make_url(test_database.url).set(username=name, password=password)
    engine = create_engine(url.render_as_string(hide_password=False), poolclass=NullPool)
    try:
        yield engine
    finally:
        engine.dispose()
        run(owner, f"SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename = '{name}'", f"DROP ROLE IF EXISTS {name}")


def drop_login(owner: Engine, name: str) -> None:
    run(owner, f"SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename = '{name}'", f"DROP ROLE {name}")


# --- R177-02: a replay belongs to the role (OID) that wrote the record, not to a name that was reused ---------------


def test_a_replayed_approval_is_refused_for_a_login_that_only_reuses_the_name(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    request = str(uuid.uuid4())
    with personal_login(owner, test_database, APPROVER) as (name, approver):
        first = call(approver, approve_sql(req=request), **ids)
        approver.dispose()
        drop_login(owner, name)
        with recreated_login(owner, test_database, name, APPROVER) as again:
            refused_with(owner, job, again, approve_sql(req=request), "recovery_replay_conflict", **ids)
    assert log_of(owner, job) == [first]


def test_a_replayed_application_is_refused_for_a_login_that_only_reuses_the_name(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    request = str(uuid.uuid4())
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(owner, test_database, EXECUTOR) as (name, executor):
        call(approver, approve_sql(), **ids)
        done = call(executor, apply_sql(req=request), **ids)
        executor.dispose()
        drop_login(owner, name)
        with recreated_login(owner, test_database, name, EXECUTOR) as again:
            refused_with(owner, job, again, apply_sql(req=request), "recovery_replay_conflict", **ids)
    assert log_of(owner, job)[-1] == done


# --- R177-03: one eligibility rule for the actor and for the approver an apply relies on ----------------------------


@pytest.mark.parametrize("held", [APPROVER, EXECUTOR], ids=["approver", "executor"])
@pytest.mark.parametrize("admin_of", [APPROVER, EXECUTOR, OWNER_ROLE, "gpm_api_rw"])
def test_a_login_that_administers_a_recovery_or_runtime_role_is_refused_as_an_actor(
    owner: Engine, test_database: TestDatabase, held: str, admin_of: str
) -> None:
    """ADMIN OPTION lets a login grant itself the other group: the separation of duties would be a promise, not a rule."""
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with personal_login(owner, test_database, held) as (name, person):
        run(owner, f"GRANT {admin_of} TO {name} WITH ADMIN OPTION")
        built = approve_sql() if held == APPROVER else apply_sql()
        refused_with(owner, job, person, built, "recovery_actor", **ids)


@pytest.mark.parametrize("grant", [f"{EXECUTOR} WITH ADMIN OPTION", f"{APPROVER} WITH ADMIN OPTION", "gpm_manager_rw", "gpm_provision_rw"])
def test_an_approver_who_gained_a_forbidden_role_after_approving_no_longer_backs_the_approval(
    owner: Engine, test_database: TestDatabase, grant: str
) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (name, approver), personal_login(owner, test_database, EXECUTOR) as (_, executor):
        call(approver, approve_sql(), **ids)
        run(owner, f"GRANT {grant.replace(' WITH ADMIN OPTION', '')} TO {name}" + (" WITH ADMIN OPTION" if "ADMIN" in grant else ""))
        refused_with(owner, job, executor, apply_sql(), "recovery_approver", **ids)


def test_an_approver_who_became_the_database_owner_after_approving_no_longer_backs_the_approval(
    owner: Engine, test_database: TestDatabase
) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with owner.connect() as c:
        original = c.execute(text("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()")).scalar_one()
    with personal_login(owner, test_database, APPROVER) as (name, approver), personal_login(owner, test_database, EXECUTOR) as (_, executor):
        call(approver, approve_sql(), **ids)
        run(owner, f"DO $$ BEGIN EXECUTE format('ALTER DATABASE %%I OWNER TO {name}', current_database()); END $$")
        try:
            refused_with(owner, job, executor, apply_sql(), "recovery_approver", **ids)
        finally:
            run(owner, f"DO $$ BEGIN EXECUTE format('ALTER DATABASE %%I OWNER TO {original}', current_database()); END $$")


# --- R177-09: a session that outlives its login is no longer an actor ----------------------------------------------


@pytest.mark.parametrize("function", ["approve", "keep", "apply", "approve-replay", "apply-replay"])
def test_a_connected_session_of_a_login_that_became_nologin_is_refused(
    owner: Engine, test_database: TestDatabase, function: str
) -> None:
    """``ALTER ROLE ... NOLOGIN`` does not end a session; the functions refuse it, replays included."""
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    approval, application = str(uuid.uuid4()), str(uuid.uuid4())
    with personal_login(owner, test_database, APPROVER) as (approver_name, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (executor_name, executor):
        if function in ("apply", "approve-replay", "apply-replay"):
            call(approver, approve_sql(req=approval), **ids)
        if function == "apply-replay":
            call(executor, apply_sql(req=application), **ids)
        by_executor = function.startswith("apply")
        name, engine = (executor_name, executor) if by_executor else (approver_name, approver)
        statement, values = {
            "approve": approve_sql(),
            "keep": approve_sql(dec="KEEP"),
            "apply": apply_sql(),
            "approve-replay": approve_sql(req=approval),
            "apply-replay": apply_sql(req=application),
        }[function]
        with engine.connect() as session:
            session.exec_driver_sql("SELECT 1")
            session.commit()
            run(owner, f"ALTER ROLE {name} NOLOGIN")
            before = snapshot(owner, job), slot(owner, job)
            with pytest.raises(DBAPIError) as caught, session.begin():
                session.execute(text(statement), {**ids, **values})
        assert "recovery_actor" in str(caught.value.orig), str(caught.value.orig)
        assert (snapshot(owner, job), slot(owner, job)) == before


# --- R177-11: no way around the callable matrix through another membership, ownership or schema ----------------------

# Each entry gives ``{name}`` something the recovery matrix does not approve; ``{extra}`` is a throwaway role or schema.
BEYOND_THE_MATRIX = {
    "predefined-write": ["GRANT pg_write_all_data TO {name}"],
    "predefined-program": ["GRANT pg_execute_server_program TO {name}"],
    "another-role": ["CREATE ROLE {extra} NOLOGIN", "GRANT {extra} TO {name}"],
    "owns-table": ["CREATE TABLE public.{extra} (id integer)", "ALTER TABLE public.{extra} OWNER TO {name}"],
    "owns-schema": ["CREATE SCHEMA {extra} AUTHORIZATION {name}"],
    "owns-function": [
        "CREATE SCHEMA {extra}",
        "CREATE FUNCTION {extra}.f() RETURNS integer LANGUAGE sql AS 'SELECT 1'",
        "ALTER FUNCTION {extra}.f() OWNER TO {name}",
    ],
}


@contextmanager
def beyond_the_matrix(owner: Engine, name: str, kind: str) -> Iterator[None]:
    extra = f"rec_extra_{secrets.token_hex(5)}"
    run(owner, *(statement.format(name=name, extra=extra) for statement in BEYOND_THE_MATRIX[kind]))
    try:
        yield
    finally:
        run(
            owner,
            f"DROP TABLE IF EXISTS public.{extra}",
            f"DROP SCHEMA IF EXISTS {extra} CASCADE",
            f"DROP ROLE IF EXISTS {extra}",
        )


@pytest.mark.parametrize("kind", list(BEYOND_THE_MATRIX))
def test_a_login_with_a_membership_or_an_object_of_its_own_is_refused_as_an_actor(
    owner: Engine, test_database: TestDatabase, kind: str
) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (name, person), beyond_the_matrix(owner, name, kind):
        refused_with(owner, job, person, approve_sql(), "recovery_actor", **ids)


@pytest.mark.parametrize("kind", list(BEYOND_THE_MATRIX))
def test_an_approver_who_gained_a_membership_or_an_object_no_longer_backs_the_approval(
    owner: Engine, test_database: TestDatabase, kind: str
) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (name, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (_, executor):
        call(approver, approve_sql(), **ids)
        with beyond_the_matrix(owner, name, kind):
            refused_with(owner, job, executor, apply_sql(), "recovery_approver", **ids)


# What a recovery role itself must not reach. ``{role}`` is one of the three, ``{extra}`` a throwaway schema.
WIDER_THAN_THE_MATRIX = {
    "function-in-another-schema": [
        "CREATE SCHEMA {extra}",
        "GRANT USAGE ON SCHEMA {extra} TO {role}",
        "CREATE FUNCTION {extra}.f() RETURNS integer LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'",
    ],
    "table-in-another-schema": [
        "CREATE SCHEMA {extra}",
        "GRANT USAGE ON SCHEMA {extra} TO {role}",
        "CREATE TABLE {extra}.t (id integer)",
        "GRANT INSERT ON {extra}.t TO {role}",
    ],
    "column-in-another-schema": [
        "CREATE SCHEMA {extra}",
        "GRANT USAGE ON SCHEMA {extra} TO {role}",
        "CREATE TABLE {extra}.t (id integer)",
        "GRANT UPDATE (id) ON {extra}.t TO {role}",
    ],
    "create-in-public": ["GRANT CREATE ON SCHEMA public TO {role}"],
    "create-in-another-schema": ["CREATE SCHEMA {extra}", "GRANT CREATE ON SCHEMA {extra} TO {role}"],
    "owns-a-schema": ["CREATE SCHEMA {extra} AUTHORIZATION {role}"],
    "owns-a-table": ["CREATE SCHEMA {extra}", "CREATE TABLE {extra}.t (id integer)", "ALTER TABLE {extra}.t OWNER TO {role}"],
    "owns-a-function": [
        "CREATE SCHEMA {extra}",
        "CREATE FUNCTION {extra}.f() RETURNS integer LANGUAGE sql AS 'SELECT 1'",
        "ALTER FUNCTION {extra}.f() OWNER TO {role}",
    ],
}


@pytest.mark.parametrize("role", [OWNER_ROLE, APPROVER, EXECUTOR])
@pytest.mark.parametrize("kind", list(WIDER_THAN_THE_MATRIX))
def test_a_recovery_role_that_reaches_or_owns_anything_else_is_drift(
    owner: Engine, alembic_config: Config, kind: str, role: str
) -> None:
    from alembic.script import ScriptDirectory

    module = ScriptDirectory.from_config(alembic_config).get_revision(REVISION).module
    with owner.connect() as c:
        assert module.recovery_problems(c) == []
    extra = f"rec_extra_{secrets.token_hex(5)}"
    with owner.connect() as c:
        transaction = c.begin()  # every statement is undone, whatever the check finds
        try:
            for statement in WIDER_THAN_THE_MATRIX[kind]:
                c.exec_driver_sql(statement.format(role=role, extra=extra))
            problems = module.recovery_problems(c)
        finally:
            transaction.rollback()
    assert any(role in problem for problem in problems), problems


# --- GBA-7 replay and audit ------------------------------------------------------------------


def test_the_same_request_returns_the_same_record_and_writes_nothing_more(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    request = str(uuid.uuid4())
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (_, executor):
        first = call(approver, approve_sql(req=request), **ids)
        again = call(approver, approve_sql(req=request), **ids)
        assert again == first and len(log_of(owner, job)) == 1
        refused_with(owner, job, approver, approve_sql(req=request, dec="KEEP"), "recovery_replay_conflict", **ids)
        refused_with(owner, job, approver, approve_sql(req=request, evref="other-bundle"), "recovery_replay_conflict", **ids)
        apply_request = str(uuid.uuid4())
        done = call(executor, apply_sql(req=apply_request), **ids)
        # after the lift the slot is no longer held and the identity has a new version: the replay still answers
        assert call(executor, apply_sql(req=apply_request), **ids) == done
        refused_with(owner, job, executor, apply_sql(req=apply_request, dig=hashlib.sha256(b"x").digest()), "recovery_replay_conflict", **ids)
    assert [r["seq"] for r in log_of(owner, job)] == [1, 2]


def test_a_request_id_cannot_be_reused_for_the_other_function(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    request = str(uuid.uuid4())
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (_, executor):
        call(approver, approve_sql(req=request), **ids)
        refused_with(owner, job, executor, apply_sql(req=request), "recovery_replay_conflict", **ids)


@pytest.mark.parametrize("who", ["manager", "api"])
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE execution_attempts SET settlement_recovery_log = '[]'::jsonb",
        "UPDATE execution_attempts SET settlement_recovery_log = settlement_recovery_log || '[{}]'::jsonb",
    ],
)
def test_the_runtime_roles_cannot_change_the_log(owner: Engine, manager_engine: Engine, who: str, statement: str) -> None:
    job, _, _ = held_job(owner)
    engine = manager_engine
    if who == "api":
        pytest.skip("the API login has no UPDATE on execution_attempts at all; covered by the matrix test")
    with pytest.raises(DBAPIError, match="permission denied"), tx(engine) as c:
        c.exec_driver_sql(statement)
    assert log_of(owner, job) == []


def test_the_owner_can_only_append_exactly_one_record_or_lift_with_one_record(owner: Engine) -> None:
    """The slot guard's branch for ``gpm_recovery_owner``: append-only, one record, no other column."""
    job, _, _ = held_job(owner)
    record = "'{\"seq\":1}'::jsonb"
    base = f"UPDATE execution_attempts SET settlement_recovery_log = settlement_recovery_log || {record}"
    bad = [
        f"{base} || {record}",  # two records
        "UPDATE execution_attempts SET settlement_recovery_log = '[]'::jsonb",  # erasing
        f"{base}, settlement_state = 'OPEN'",  # a state change that is no lift
        f"{base}, settlement_version = settlement_version + 1",  # a version bump without the lift edge
        f"{base}, settlement_operation_id = gen_random_uuid()",  # identity
        f"{base}, settlement_state = 'IDLE', settlement_closed_as = 'COMMITTED', settlement_unresolved_reason = NULL, "
        "settlement_version = settlement_version + 1",  # a lift under another closure
    ]
    for statement in bad:
        before = slot(owner, job)
        with owner.connect() as c:
            transaction = c.begin()
            c.exec_driver_sql(f"SET LOCAL ROLE {OWNER_ROLE}")
            with pytest.raises(DBAPIError, match="settlement_"):
                c.exec_driver_sql(statement)
            transaction.rollback()
        assert slot(owner, job) == before, statement


# --- GBA-7 graph: which decision a Job graph allows ----------------------------------------------


def decide(owner: Engine, test_database: TestDatabase, job: RunningJob, decision: str) -> Any:
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        return call(approver, approve_sql(dec=decision), **ids)


def test_effects_absent_allows_release_and_keep_only(owner: Engine, test_database: TestDatabase) -> None:
    """FINALIZE and REJECT slots are KEEP-only while GB4-D05 is on hold (see the R177-01 tests below)."""
    install_bounds(owner)
    job, _, _ = held_job(owner, "FALLBACK")
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        ids = identity(owner, job)
        refused_with(owner, job, approver, approve_sql(dec="CONFIRM_SETTLED"), "recovery_graph", **ids)
        assert call(approver, approve_sql(dec="RELEASE"), **ids)["graph"] == "EFFECTS_ABSENT"
        assert call(approver, approve_sql(dec="KEEP"), **ids)["graph"] == "EFFECTS_ABSENT"


def test_a_settled_graph_allows_confirm_settled_and_keep_only(owner: Engine, test_database: TestDatabase) -> None:
    kind = "FALLBACK"  # FINALIZE and REJECT slots are KEEP-only while GB4-D05 is on hold
    install_bounds(owner)
    job, candidate = seed(owner, candidate=False)
    with tx(owner) as c:
        open_slot(c, job, kind, candidate)
    settle(owner, job, candidate, kind)
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        ids = identity(owner, job)
        refused_with(owner, job, approver, approve_sql(dec="RELEASE"), "recovery_graph", **ids)
        assert call(approver, approve_sql(dec="CONFIRM_SETTLED"), **ids)["graph"] == f"SETTLED_{kind}"
        call(approver, approve_sql(dec="KEEP"), **ids)


def test_a_rejected_row_is_classified_as_settled_reject_and_stays_keep_only(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, candidate = seed(owner)
    with tx(owner) as c:
        open_slot(c, job, "REJECT", candidate)
    settle(owner, job, candidate, "REJECT")
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        ids = identity(owner, job)
        refused_with(owner, job, approver, approve_sql(dec="CONFIRM_SETTLED"), "recovery_evidence_hold", **ids)
        assert call(approver, approve_sql(dec="KEEP"), **ids)["graph"] == "SETTLED_REJECT"


@pytest.mark.parametrize(
    ("damage", "kind", "reason"),
    [
        ("UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :j", "FALLBACK", "recovery_graph"),
        (
            "UPDATE jobs SET status = 'FAILED', failure_reason = 'SYSTEM_FAULT', terminal_at = clock_timestamp() WHERE id = :j",
            "FALLBACK",
            "recovery_graph",
        ),
        (  # a FINALIZE slot is refused by the evidence hold before the graph is judged
            "UPDATE result_inbox SET state = 'REJECTED', rejection_code = 'NOT_SELECTED', processed_at = clock_timestamp() "
            "WHERE bound_job_id = :j",
            "FINALIZE",
            "recovery_evidence_hold",
        ),
    ],
    ids=["released-allocation", "fallback-job", "other-rejection"],
)
def test_a_mixed_or_invalid_graph_allows_keep_only(
    owner: Engine, test_database: TestDatabase, damage: str, kind: str, reason: str
) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner, kind)
    with owner.begin() as c:  # the owner is the maintenance caller: the mixed graph is built by hand
        c.execute(text("ALTER TABLE jobs DISABLE TRIGGER USER"))
        c.execute(text("ALTER TABLE allocations DISABLE TRIGGER USER"))
        c.execute(text("ALTER TABLE result_inbox DISABLE TRIGGER USER"))
        c.execute(text(damage), {"j": job.job_id})
        c.execute(text("ALTER TABLE jobs ENABLE TRIGGER USER"))
        c.execute(text("ALTER TABLE allocations ENABLE TRIGGER USER"))
        c.execute(text("ALTER TABLE result_inbox ENABLE TRIGGER USER"))
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        ids = identity(owner, job)
        for decision in ("RELEASE", "CONFIRM_SETTLED"):
            refused_with(owner, job, approver, approve_sql(dec=decision), reason, **ids)
        assert call(approver, approve_sql(dec="KEEP"), **ids)["graph"] == "OTHER"


# --- R177-01 / GB4-D05: the evidence access is HOLD, so a FINALIZE or REJECT slot is KEEP-only ---------------------


@pytest.mark.parametrize("kind", ["FINALIZE", "REJECT"])
@pytest.mark.parametrize("settled", [False, True], ids=["effects-absent", "settled"])
def test_a_finalize_or_reject_slot_allows_keep_only_while_the_evidence_access_is_on_hold(
    owner: Engine, test_database: TestDatabase, kind: str, settled: bool
) -> None:
    install_bounds(owner)
    if settled:
        job, candidate = seed(owner, candidate=True)
        with tx(owner) as c:
            open_slot(c, job, kind, candidate)
        settle(owner, job, candidate, kind)
    else:
        job, _, _ = held_job(owner, kind)
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        for decision in ("RELEASE", "CONFIRM_SETTLED"):
            refused_with(owner, job, approver, approve_sql(dec=decision), "recovery_evidence_hold", **ids)
        assert call(approver, approve_sql(dec="KEEP"), **ids)["decision"] == "KEEP"


@pytest.mark.parametrize("kind", ["FINALIZE", "REJECT"])
def test_an_apply_of_a_finalize_or_reject_slot_is_refused_even_with_an_older_approval_on_record(
    owner: Engine, test_database: TestDatabase, kind: str
) -> None:
    """An approval written before the hold (here: by hand, as an older revision could have) never backs an apply."""
    install_bounds(owner)
    job, _, _ = held_job(owner, kind)
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (name, _), personal_login(owner, test_database, EXECUTOR) as (_, executor):
        approver_oid = owner_oid(owner, name)
        record = {
            "seq": 1, "type": "APPROVAL", "decision": "RELEASE", "request_id": str(uuid.uuid4()), "operation_id": ids["op"],
            "version": ids["ver"], "kind": kind, "graph": "EFFECTS_ABSENT", "actor": name, "actor_oid": approver_oid,
            "evidence_sha256": DIGEST.hex(), "operator_ref": "ticket:INC-1", "evidence_ref": "bundle:a",
        }
        run(
            owner,
            "ALTER TABLE execution_attempts DISABLE TRIGGER USER",
            f"UPDATE execution_attempts SET settlement_recovery_log = '{json.dumps([record])}'::jsonb WHERE job_id = '{job.job_id}'",
            "ALTER TABLE execution_attempts ENABLE TRIGGER USER",
        )
        refused_with(owner, job, executor, apply_sql(), "recovery_evidence_hold", **ids)
    assert slot(owner, job)["state"] == "UNRESOLVED"


def owner_oid(owner: Engine, name: str) -> int:
    with owner.connect() as c:
        return c.execute(text("SELECT oid::bigint FROM pg_roles WHERE rolname = :n"), {"n": name}).scalar_one()


def test_a_slot_that_is_not_held_or_a_stale_identity_is_refused(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _ = seed(owner, candidate=False)  # the slot is IDLE: nothing to recover
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        refused_with(owner, job, approver, approve_sql(dec="KEEP"), "recovery_not_held", **{
            "job": job.job_id, "op": str(uuid.uuid4()), "ver": 0})


def test_an_unknown_job_is_refused(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        with pytest.raises(DBAPIError, match="recovery_unknown_job"):
            call(approver, approve_sql(), job=str(uuid.uuid4()), op=str(uuid.uuid4()), ver=0)


# --- GBA-7 isolation and cessation ---------------------------------------------------------------


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_a_stronger_isolation_level_is_refused(owner: Engine, test_database: TestDatabase, level: str) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    statement, values = approve_sql()
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        with approver.connect().execution_options(isolation_level=level) as c, pytest.raises(DBAPIError) as caught:
            with c.begin():
                c.execute(text(statement), {**identity(owner, job), **values})
        assert "recovery_isolation" in str(caught.value.orig)
    assert log_of(owner, job) == []


def test_a_connected_manager_blocks_every_non_keep_call_but_not_a_keep(
    owner: Engine, test_database: TestDatabase, manager_engine: Engine
) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with manager_engine.connect() as manager, personal_login(owner, test_database, APPROVER) as (_, approver):
        manager.exec_driver_sql("SELECT 1")  # a live Manager backend
        refused_with(owner, job, approver, approve_sql(dec="RELEASE"), "recovery_cessation", **ids)
        call(approver, approve_sql(dec="KEEP"), **ids)


def test_a_manager_that_connects_after_the_approval_blocks_the_apply(
    owner: Engine, test_database: TestDatabase, manager_engine: Engine
) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (_, executor):
        call(approver, approve_sql(), **ids)
        with manager_engine.connect() as manager:
            manager.exec_driver_sql("SELECT 1")
            refused_with(owner, job, executor, apply_sql(), "recovery_cessation", **ids)
        manager_engine.dispose()  # a pooled connection is still a connected Manager
        call(executor, apply_sql(), **ids)  # all Managers gone: now it may lift
    assert slot(owner, job)["state"] == "IDLE"


def test_a_prepared_transaction_blocks_the_non_keep_calls(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with owner.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        enabled = int(c.exec_driver_sql("SHOW max_prepared_transactions").scalar_one())
    if not enabled:
        pytest.skip("max_prepared_transactions = 0 on this cluster; NOT_RUN")
    gid = f"gb4_{secrets.token_hex(4)}"
    with owner.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.exec_driver_sql("BEGIN")
        c.exec_driver_sql("SELECT 1")
        c.exec_driver_sql(f"PREPARE TRANSACTION '{gid}'")
    try:
        with personal_login(owner, test_database, APPROVER) as (_, approver):
            refused_with(owner, job, approver, approve_sql(dec="RELEASE"), "recovery_cessation", **ids)
    finally:
        with owner.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            c.exec_driver_sql(f"ROLLBACK PREPARED '{gid}'")


@contextmanager
def prepared_row_locks(owner: Engine, job: RunningJob) -> Iterator[str]:
    """A prepared transaction that still holds the Listing and Job row locks of ``job`` (a crashed settling writer)."""
    gid = f"gb4_{secrets.token_hex(4)}"
    with owner.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        if not int(c.exec_driver_sql("SHOW max_prepared_transactions").scalar_one()):
            pytest.skip("max_prepared_transactions = 0 on this cluster; NOT_RUN")
        c.exec_driver_sql("BEGIN")
        c.exec_driver_sql(f"SELECT id FROM gpu_listings WHERE id = '{job.listing_id}' FOR UPDATE")
        c.exec_driver_sql(f"SELECT id FROM jobs WHERE id = '{job.job_id}' FOR UPDATE")
        c.exec_driver_sql(f"PREPARE TRANSACTION '{gid}'")
    try:
        yield gid
    finally:
        with owner.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            c.exec_driver_sql(f"ROLLBACK PREPARED '{gid}'")


@pytest.mark.parametrize("built", [approve_sql(dec="RELEASE"), approve_sql(dec="KEEP")], ids=["release", "keep"])
def test_a_prepared_writer_holding_the_job_locks_makes_the_call_time_out_and_change_nothing(
    owner: Engine, test_database: TestDatabase, built: tuple[str, dict[str, Any]]
) -> None:
    """The functions wait for the Listing and Job locks like every writer; a caller that bounds the wait gets a clean timeout."""
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    statement, values = built
    before = snapshot(owner, job), slot(owner, job)
    with prepared_row_locks(owner, job), personal_login(owner, test_database, APPROVER) as (_, approver):
        with pytest.raises(DBAPIError) as caught, approver.begin() as c:
            c.exec_driver_sql("SET LOCAL lock_timeout = '700ms'")
            c.execute(text(statement), {**ids, **values})
        assert getattr(caught.value.orig, "sqlstate", "") == "55P03", str(caught.value.orig)  # lock_not_available
        assert (snapshot(owner, job), slot(owner, job)) == before
        # once the prepared writer is gone (the ``finally`` above) the very same request goes through
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        assert call(approver, built, **ids)["request_id"] == values["req"]


def test_a_manager_queued_behind_the_recovery_makes_it_refuse_and_then_proceeds(
    owner: Engine, test_database: TestDatabase, manager_engine: Engine
) -> None:
    """A Manager that connected and queued for the Listing lock is a live Manager: the non-KEEP call refuses, nothing changes."""
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    before = snapshot(owner, job), slot(owner, job)
    with personal_login(owner, test_database, APPROVER) as (approver_name, approver), ThreadPoolExecutor(max_workers=2) as pool:
        gate = owner.connect()
        try:
            transaction = gate.begin()
            gate.execute(text("SELECT id FROM gpu_listings WHERE id = :l FOR UPDATE"), {"l": job.listing_id})
            recovery = in_thread(pool, approver, approve_sql(dec="RELEASE"), **ids)
            waiting_on_a_lock(owner, [approver_name], 1)

            def manager_write() -> str:
                with manager_engine.begin() as m:
                    m.execute(text("SELECT id FROM gpu_listings WHERE id = :l FOR UPDATE"), {"l": job.listing_id})
                return "done"

            manager = pool.submit(manager_write)
            waiting_on_a_lock(owner, [make_url(str(manager_engine.url)).username or ""], 1)
            transaction.commit()
        finally:
            gate.close()
        status, detail = recovery.result(timeout=30)
        assert manager.result(timeout=30) == "done"

    assert status == "refused" and "recovery_cessation" in detail, (status, detail)
    assert (snapshot(owner, job), slot(owner, job)) == before


def test_a_manager_that_connects_after_the_cessation_read_is_not_stopped_by_the_database(
    owner: Engine, test_database: TestDatabase, manager_engine: Engine
) -> None:
    """R177-12, the boundary: the read is an observation at one instant. Nothing here keeps a Manager from starting
    before the recovery commits; that guarantee is the operators' and activation stays on HOLD until it is approved."""
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    statement, values = apply_sql()
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (_, executor):
        call(approver, approve_sql(), **ids)
        manager_engine.dispose()
        with executor.connect() as recovery:
            transaction = recovery.begin()
            recovery.execute(text(statement), {**ids, **values})  # the read has passed, nothing is committed
            with manager_engine.connect() as manager:
                assert manager.exec_driver_sql("SELECT 1").scalar_one() == 1
                transaction.commit()
    assert slot(owner, job)["state"] == "IDLE"


# --- GBA-7 stale owner and no business effect (W11 parts) ---------------------------------------


def test_a_late_manager_write_after_the_lift_finds_a_new_version_and_changes_nothing(
    owner: Engine, test_database: TestDatabase, manager_engine: Engine
) -> None:
    install_bounds(owner)
    job, _, operation = held_job(owner)
    ids = identity(owner, job)
    stale_version = ids["ver"]
    approved_and_applied(owner, test_database, job, "RELEASE")
    before = slot(owner, job)
    with tx(manager_engine) as c:
        rows = c.execute(
            text(
                "UPDATE execution_attempts SET settlement_state = 'CLOSED', settlement_version = settlement_version + 1, "
                "settlement_closed_as = 'ROLLED_BACK' WHERE attempt_id = :a AND settlement_operation_id = :op "
                "AND settlement_version = :v"
            ),
            {"a": job.attempt_id, "op": operation, "v": stale_version},
        ).rowcount
    assert rows == 0 and slot(owner, job) == before


def test_after_the_lift_a_new_intent_has_a_new_operation_and_the_old_one_stays_unusable(
    owner: Engine, test_database: TestDatabase, manager_engine: Engine
) -> None:
    install_bounds(owner)
    job, _, operation = held_job(owner)
    approved_and_applied(owner, test_database, job, "RELEASE")
    with tx(manager_engine) as c:
        with pytest.raises(DBAPIError, match="settlement_operation_reused"):
            c.execute(
                text(
                    "UPDATE execution_attempts SET settlement_state = 'OPEN', settlement_version = settlement_version + 1, "
                    "settlement_operation_id = :op, settlement_kind = 'FALLBACK', settlement_inbox_id = NULL, "
                    "settlement_result_id = NULL, settlement_opened_at = clock_timestamp(), "
                    "settlement_owner_instance = gen_random_uuid(), settlement_closed_as = NULL WHERE attempt_id = :a"
                ),
                {"op": operation, "a": job.attempt_id},
            )
    with tx(manager_engine) as c:
        c.execute(
            text(
                "UPDATE execution_attempts SET settlement_state = 'OPEN', settlement_version = settlement_version + 1, "
                "settlement_operation_id = gen_random_uuid(), settlement_kind = 'FALLBACK', settlement_inbox_id = NULL, "
                "settlement_result_id = NULL, settlement_opened_at = clock_timestamp(), "
                "settlement_owner_instance = gen_random_uuid(), settlement_closed_as = NULL WHERE attempt_id = :a"
            ),
            {"a": job.attempt_id},
        )
    assert slot(owner, job)["state"] == "OPEN"


# --- D04 / W11: recovery serializes with every writer through Listing -> Job -> attempt ------------


def waiting_on_a_lock(owner: Engine, names: list[str], expected: int, seconds: float = 20.0) -> None:
    """Block until ``expected`` backends of the given logins are waiting for a lock (deterministic, bounded)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        with owner.connect() as c:
            waiting = c.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE usename = ANY(CAST(:n AS text[])) "
                    "AND wait_event_type = 'Lock'"
                ),
                {"n": names},
            ).scalar_one()
        if waiting >= expected:
            return
        time.sleep(0.05)
    raise AssertionError(f"{expected} backend(s) never waited for a lock")


def in_thread(pool: ThreadPoolExecutor, engine: Engine, built: tuple[str, dict[str, Any]], **ids: Any):  # noqa: ANN201
    def attempt() -> tuple[str, Any]:
        try:
            return "ok", call(engine, built, **ids)
        except DBAPIError as error:
            return "refused", str(error.orig)

    return pool.submit(attempt)


def test_an_apply_waits_for_a_settling_writer_and_then_judges_the_committed_graph(
    owner: Engine, test_database: TestDatabase
) -> None:
    """A writer that holds Listing and Job (as every settling writer does) closes the slot with its effects first.

    FALLBACK only: a FINALIZE or REJECT slot cannot be approved for a non-``KEEP`` decision while GB4-D05 is on hold,
    so there is no approval for an apply to wait with. The FINALIZE writer order is pinned by the source inventory.
    """
    kind = "FALLBACK"
    install_bounds(owner)
    job, candidate, _ = held_job(owner, kind, state="OPEN")
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (executor_name, executor), ThreadPoolExecutor(max_workers=1) as pool:
        call(approver, approve_sql(), **ids)
        writer = owner.connect()
        try:
            transaction = writer.begin()
            writer.execute(text("SELECT id FROM gpu_listings WHERE id = :l FOR UPDATE"), {"l": job.listing_id})
            writer.execute(text("SELECT id FROM jobs WHERE id = :j FOR UPDATE"), {"j": job.job_id})
            if kind == "FINALIZE":
                finalize_effects(writer, job, candidate)  # type: ignore[arg-type]
                writer.execute(
                    text(
                        "INSERT INTO job_reputation_contributions (job_id, worker_id, initial_category, effective_category, "
                        "applied_at, updated_at) VALUES (:j, :w, 'SUCCESS', 'SUCCESS', clock_timestamp(), clock_timestamp())"
                    ),
                    {"j": job.job_id, "w": job.worker_id},
                )
            else:
                fallback_effects(writer, job)
            move(writer, job, "CLOSED", closed_as="COMMITTED")
            outcome = in_thread(pool, executor, apply_sql(), **ids)
            waiting_on_a_lock(owner, [executor_name], 1)
            assert not outcome.done()
            transaction.commit()
        finally:
            writer.close()
        status, detail = outcome.result(timeout=30)

    assert status == "refused" and "recovery_not_held" in detail, (status, detail)
    state = slot(owner, job)
    assert (state["state"], state["closed_as"], state["kind"]) == ("CLOSED", "COMMITTED", kind)
    assert len(log_of(owner, job)) == 1  # the approval only; the apply wrote nothing


def test_two_concurrent_applies_lift_once_and_the_other_is_refused(owner: Engine, test_database: TestDatabase) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (executor_name, executor), ThreadPoolExecutor(max_workers=2) as pool:
        call(approver, approve_sql(), **ids)
        gate = owner.connect()
        try:
            transaction = gate.begin()
            gate.execute(text("SELECT id FROM gpu_listings WHERE id = :l FOR UPDATE"), {"l": job.listing_id})
            first = in_thread(pool, executor, apply_sql(), **ids)
            second = in_thread(pool, executor, apply_sql(), **ids)
            waiting_on_a_lock(owner, [executor_name], 2)
            transaction.commit()
        finally:
            gate.close()
        results = sorted([first.result(timeout=30), second.result(timeout=30)], key=lambda item: item[0])

    assert [kind for kind, _ in results] == ["ok", "refused"], results
    assert "recovery_not_held" in results[1][1]
    after = slot(owner, job)
    assert (after["state"], after["version"]) == ("IDLE", ids["ver"] + 1)
    assert len(log_of(owner, job)) == 2


def test_two_concurrent_applies_with_one_request_id_lift_once_and_both_get_the_record(
    owner: Engine, test_database: TestDatabase
) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    request = str(uuid.uuid4())
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (executor_name, executor), ThreadPoolExecutor(max_workers=2) as pool:
        call(approver, approve_sql(), **ids)
        gate = owner.connect()
        try:
            transaction = gate.begin()
            gate.execute(text("SELECT id FROM gpu_listings WHERE id = :l FOR UPDATE"), {"l": job.listing_id})
            first = in_thread(pool, executor, apply_sql(req=request), **ids)
            second = in_thread(pool, executor, apply_sql(req=request), **ids)
            waiting_on_a_lock(owner, [executor_name], 2)
            transaction.commit()
        finally:
            gate.close()
        results = [first.result(timeout=30), second.result(timeout=30)]

    assert [kind for kind, _ in results] == ["ok", "ok"], results
    assert results[0][1] == results[1][1] and results[0][1]["request_id"] == request
    assert slot(owner, job)["version"] == ids["ver"] + 1 and len(log_of(owner, job)) == 2


def test_an_approval_waits_for_the_writer_holding_the_job_and_sees_its_committed_effects(
    owner: Engine, test_database: TestDatabase
) -> None:
    """An approval of RELEASE queued behind a settling writer judges the graph the writer committed, not the one before."""
    install_bounds(owner)
    job, candidate, _ = held_job(owner, "FINALIZE", state="OPEN")
    ids = identity(owner, job)
    with personal_login(owner, test_database, APPROVER) as (approver_name, approver), ThreadPoolExecutor(max_workers=1) as pool:
        writer = owner.connect()
        try:
            transaction = writer.begin()
            writer.execute(text("SELECT id FROM gpu_listings WHERE id = :l FOR UPDATE"), {"l": job.listing_id})
            writer.execute(text("SELECT id FROM jobs WHERE id = :j FOR UPDATE"), {"j": job.job_id})
            finalize_effects(writer, job, candidate)  # type: ignore[arg-type]
            writer.execute(
                text(
                    "INSERT INTO job_reputation_contributions (job_id, worker_id, initial_category, effective_category, "
                    "applied_at, updated_at) VALUES (:j, :w, 'SUCCESS', 'SUCCESS', clock_timestamp(), clock_timestamp())"
                ),
                {"j": job.job_id, "w": job.worker_id},
            )
            move(writer, job, "CLOSED", closed_as="COMMITTED")
            outcome = in_thread(pool, approver, approve_sql(dec="RELEASE"), **ids)
            waiting_on_a_lock(owner, [approver_name], 1)
            transaction.commit()
        finally:
            writer.close()
        status, detail = outcome.result(timeout=30)

    assert status == "refused" and "recovery_not_held" in detail, (status, detail)
    assert log_of(owner, job) == []


# --- W10: a backend that dies before COMMIT, and a COMMIT whose answer is lost -----------------------


def killed_before_commit(owner: Engine, engine: Engine, built: tuple[str, dict[str, Any]], **identity_values: Any) -> None:
    """Run the call in an open transaction, kill its backend from outside, then let the client try to commit."""
    statement, values = built
    connection = engine.connect()
    try:
        transaction = connection.begin()
        pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
        assert connection.execute(text(statement), {**identity_values, **values}).scalar_one()["request_id"]
        run(owner, f"SELECT pg_terminate_backend({pid}, 5000)")
        with pytest.raises(DBAPIError):
            transaction.commit()
    finally:
        connection.close()


def test_an_approval_whose_backend_dies_before_commit_leaves_nothing_and_the_same_request_can_be_retried(
    owner: Engine, test_database: TestDatabase
) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    before = snapshot(owner, job), slot(owner, job)
    request = str(uuid.uuid4())
    with personal_login(owner, test_database, APPROVER) as (_, approver):
        killed_before_commit(owner, approver, approve_sql(req=request), **ids)
        assert (snapshot(owner, job), slot(owner, job)) == before and log_of(owner, job) == []

        record = call(approver, approve_sql(req=request), **ids)

    assert [entry["request_id"] for entry in log_of(owner, job)] == [record["request_id"]] == [request]


def test_an_application_whose_backend_dies_before_commit_leaves_the_slot_held_and_can_be_retried(
    owner: Engine, test_database: TestDatabase
) -> None:
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    request = str(uuid.uuid4())
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (_, executor):
        call(approver, approve_sql(), **ids)
        held = slot(owner, job)
        killed_before_commit(owner, executor, apply_sql(req=request), **ids)
        assert slot(owner, job) == held and len(log_of(owner, job)) == 1

        record = call(executor, apply_sql(req=request), **ids)

    after = slot(owner, job)
    assert after["state"] == "IDLE" and after["version"] == ids["ver"] + 1
    assert [entry["request_id"] for entry in log_of(owner, job)][-1] == record["request_id"] == request
    assert len(log_of(owner, job)) == 2


def test_a_commit_whose_answer_is_lost_is_answered_by_the_stored_record_and_applies_nothing_twice(
    owner: Engine, test_database: TestDatabase
) -> None:
    """The client saw no answer for a transaction that did commit: the retry returns the record and changes nothing."""
    install_bounds(owner)
    job, _, _ = held_job(owner)
    ids = identity(owner, job)
    approval, application = str(uuid.uuid4()), str(uuid.uuid4())
    with personal_login(owner, test_database, APPROVER) as (_, approver), personal_login(
        owner, test_database, EXECUTOR
    ) as (_, executor):
        first_approval = call(approver, approve_sql(req=approval), **ids)
        assert call(approver, approve_sql(req=approval), **ids) == first_approval
        first_application = call(executor, apply_sql(req=application), **ids)
        settled = slot(owner, job), snapshot(owner, job)
        # after the lift the slot has a new version: the retry is answered by request id before any slot rule
        assert call(executor, apply_sql(req=application), **ids) == first_application
        assert (slot(owner, job), snapshot(owner, job)) == settled

    assert len(log_of(owner, job)) == 2


# --- readiness and drift -------------------------------------------------------------------------


def test_the_bounds_function_is_owned_by_the_recovery_owner_and_replaceable_only_by_it(owner: Engine, test_database: TestDatabase) -> None:
    """``CREATE OR REPLACE`` needs ownership: no approver, executor or runtime role can install their own bounds."""
    for role in (APPROVER, EXECUTOR, "gpm_manager_rw", "gpm_api_rw"):
        with owner.connect() as c:
            transaction = c.begin()
            c.exec_driver_sql(f"SET LOCAL ROLE {role}")
            with pytest.raises(DBAPIError, match="permission denied|must be owner"):
                c.exec_driver_sql(
                    f"CREATE OR REPLACE FUNCTION public.{BOUNDS}() RETURNS TABLE(a integer, b integer, c integer) "
                    "LANGUAGE sql AS 'SELECT 1, 1, 1'"
                )
            transaction.rollback()


@pytest.mark.parametrize(
    "statement",
    [
        "ALTER TABLE worker_public_keys DROP CONSTRAINT uq_worker_public_keys_raw",  # 0011
        "ALTER TABLE worker_public_keys DISABLE TRIGGER trg_worker_public_keys_guard_update",  # 0012
        "ALTER TABLE workers DISABLE TRIGGER trg_workers_security_hold_guard",  # 0013
        "ALTER TABLE workers DROP CONSTRAINT ck_workers_security_hold_state",
        "CREATE OR REPLACE FUNCTION public.fn_jobs_guard_delete() RETURNS trigger LANGUAGE plpgsql "
        "SET search_path = pg_catalog AS $g$ BEGIN RETURN OLD; END $g$",
        "ALTER TABLE execution_attempts DISABLE TRIGGER trg_execution_attempts_guard_update",  # 0010
        "ALTER TABLE execution_attempts DISABLE TRIGGER trg_execution_attempts_settlement_closure",
        "ALTER TABLE jobs DISABLE TRIGGER trg_jobs_settlement_effect",
        "ALTER FUNCTION public.fn_settlement_effect_guard() RESET search_path",
    ],
    ids=[
        "key-unique", "key-guard", "hold-guard", "hold-check", "delete-guard", "slot-trigger", "closure-trigger",
        "effect-trigger", "effect-function",
    ],
)
def test_upgrade_refuses_a_drifted_predecessor_before_any_change(
    at_parent: Engine, alembic_config: Config, statement: str
) -> None:
    run(at_parent, statement)

    with pytest.raises(RuntimeError, match="predecessor"):
        command.upgrade(alembic_config, REVISION)

    with at_parent.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == PARENT
        assert not c.execute(text("SELECT count(*) FROM pg_proc WHERE proname = :a"), {"a": APPROVE}).scalar_one()
