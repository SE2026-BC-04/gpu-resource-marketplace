"""Phase 2B R2 (``0007_phase2b_r2_grants``) on real PostgreSQL: column grants and the two guard triggers.

Covers P2B-DRT-01 (two-revision upgrade), P2B-DRT-02 / G-02..G-04 / G-06 for the representative statements,
P2B-GUARD-01/02/03/09 and the fail-closed, rollback and round-trip rules of the revision. The real unit-of-work
statements do not exist yet, so the positive cases use representative SQL; an adapter that later needs another
privilege goes back to review.

The API privileges on ``result_inbox`` (D-01 option C) and the P1 columns ``INSERT(attempt_id)`` /
``INSERT(event_id)`` (D-05/D-13) rest on the TV1 delegated, scoped owner acceptance
``DEC-P2B-R2-SCOPED-ACK-01`` (PR #112), which is not a signature or review by TV3, TV4 or TV5. Only the disposable
cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import DBAPIError

from conftest import reset_schema
from db_safety import TestDatabase
from phase2_pg_support import (
    ENVELOPE,
    PHASE2_TABLE_ORDER,
    dispatch_payload,
    insert_attempt,
    insert_inbox,
    row_counts,
    seed_graph,
    seed_phase1,
)
from role_credentials import restored_login_role_credentials
from test_grants import API_INSERT, API_SELECT, API_UPDATE, ALL_COLUMNS, column_privileges, table_columns
from test_schema_constraints import new_id, violated

BACKEND_ROOT = Path(__file__).resolve().parents[1]
VERSIONS = BACKEND_ROOT / "migrations" / "versions"
R1_REVISION = "0006_phase2b_schema"
R2_REVISION = "0007_phase2b_r2_grants"

API_GROUP = "gpm_api_rw"
MANAGER_GROUP = "gpm_manager_rw"
API_LOGIN = "gpm_api_app"
MANAGER_LOGIN = "gpm_manager_app"
RUNTIME_ROLES = (API_GROUP, MANAGER_GROUP, API_LOGIN, MANAGER_LOGIN)
DENIED = "42501"
ALLOCATION_GUARD = "ck_allocations_release_once"
INBOX_GUARD = "ck_result_inbox_transition"
GUARD_FUNCTIONS = ("fn_allocations_guard_update", "fn_result_inbox_guard_update")

# The checked-in expected inventory (PHASE2_ROLE_GRANTS.md sections 1-3). Phase 1 API entries come from test_grants.
API_INBOX_INSERT = (
    "result_id",
    "claimed_job_id",
    "claimed_attempt_id",
    "bound_job_id",
    "bound_attempt_id",
    "original_envelope_raw",
    "envelope_sha256",
)
API_PHASE2 = {
    "SELECT": {
        "execution_attempts": {"job_id", "attempt_id", "hard_deadline_at"},
        # RETURNING (id, received_at) and the restricted duplicate probe; never the stored envelope.
        "result_inbox": {"id", "received_at", "result_id", "bound_job_id", "bound_attempt_id", "envelope_sha256"},
    },
    "INSERT": {"result_inbox": set(API_INBOX_INSERT)},
}
MANAGER_MATRIX: dict[str, dict[str, object]] = {
    "SELECT": {
        "gpu_listings": {"id", "worker_id", "status", "total_gpu_count", "allocated_gpu_count"},
        "jobs": {
            "id",
            "listing_id",
            "worker_id",
            "status",
            "requested_gpu_count",
            "duration_seconds",
            "submitted_at",
            "enqueue_seq",
            "started_at",
            "terminal_at",
            "failure_reason",
        },
        "worker_public_keys": {"key_id", "worker_id", "public_key_raw", "registered_at", "retired_at"},
        "worker_reputation_aggregates": {"worker_id", "successful_jobs", "worker_fault_jobs"},
        **{table: ALL_COLUMNS for table in PHASE2_TABLE_ORDER},
    },
    "INSERT": {
        "worker_reputation_aggregates": {"worker_id", "successful_jobs", "worker_fault_jobs", "updated_at"},
        "execution_attempts": {"attempt_id", "job_id", "started_at", "finish_due_at", "hard_deadline_at"},
        "allocations": {"job_id", "listing_id", "gpu_count", "allocated_at"},
        "execution_outbox": {"event_id", "attempt_id", "event_type", "dispatch_payload", "next_retry_at"},
        "signed_results": {
            "result_id",
            "job_id",
            "attempt_id",
            "worker_id",
            "listing_id",
            "key_id",
            "schema_version",
            "outcome",
            "failure_reason",
            "result_digest",
            "finished_at_wire",
            "payload_jcs_raw",
            "original_envelope_raw",
            "signature_raw",
            "verified_at",
            "accepted_at",
        },
        "job_reputation_contributions": {
            "job_id",
            "worker_id",
            "initial_category",
            "effective_category",
            "applied_at",
            "updated_at",
        },
    },
    "UPDATE": {
        "gpu_listings": {"allocated_gpu_count"},
        "jobs": {"status", "started_at", "terminal_at", "failure_reason"},
        "worker_reputation_aggregates": {"successful_jobs", "worker_fault_jobs", "updated_at"},
        "allocations": {"state", "released_at"},
        "execution_outbox": {
            "state",
            "delivery_attempts",
            "next_retry_at",
            "lease_owner",
            "lease_until",
            "lease_version",
            "acked_at",
            "updated_at",
        },
        "result_inbox": {"state", "rejection_code", "processed_at"},
    },
}
AGGREGATE_UPSERT = (
    "INSERT INTO worker_reputation_aggregates (worker_id, successful_jobs, worker_fault_jobs, updated_at) "
    "VALUES (:w, 1, 0, :t) ON CONFLICT (worker_id) DO UPDATE SET "
    "successful_jobs = worker_reputation_aggregates.successful_jobs + EXCLUDED.successful_jobs, "
    "worker_fault_jobs = worker_reputation_aggregates.worker_fault_jobs + EXCLUDED.worker_fault_jobs, "
    "updated_at = :t"
)


def r2_module():
    files = sorted(VERSIONS.glob("0007_*.py"))
    assert len(files) == 1, "Phase 2B R2 must ship exactly one revision file"
    spec = importlib.util.spec_from_file_location("phase2b_r2_revision", files[0])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def expected_privileges(connection: Connection, role: str, privilege: str) -> dict[str, set[str]]:
    columns = table_columns(connection)
    if role in (API_GROUP, API_LOGIN):
        spec: dict[str, object] = dict({"SELECT": API_SELECT, "INSERT": API_INSERT, "UPDATE": API_UPDATE}[privilege])
        spec.update(API_PHASE2.get(privilege, {}))
    else:
        spec = MANAGER_MATRIX[privilege]
    return {table: set(columns[table]) if cols == ALL_COLUMNS else set(cols) for table, cols in spec.items()}


def acl_entries(connection: Connection) -> set[tuple[str, str, str, str, bool]]:
    """Every explicit table, column and sequence ACL entry in schema public that does not belong to the owner."""
    rows = connection.execute(
        text(
            "SELECT c.relname, '' AS attname, coalesce(g.rolname, 'PUBLIC'), a.privilege_type, a.is_grantable "
            "FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) AS a LEFT JOIN pg_roles g ON g.oid = a.grantee "
            "WHERE c.relnamespace = 'public'::regnamespace AND a.grantee <> c.relowner "
            "UNION ALL "
            "SELECT c.relname, att.attname, coalesce(g.rolname, 'PUBLIC'), a.privilege_type, a.is_grantable "
            "FROM pg_class c JOIN pg_attribute att ON att.attrelid = c.oid AND NOT att.attisdropped "
            "CROSS JOIN LATERAL aclexplode(att.attacl) AS a LEFT JOIN pg_roles g ON g.oid = a.grantee "
            "WHERE c.relnamespace = 'public'::regnamespace"
        )
    )
    return {tuple(row) for row in rows}


def guard_objects(connection: Connection) -> tuple[set[str], set[str]]:
    triggers = set(
        connection.execute(
            text(
                "SELECT t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                "WHERE c.relnamespace = 'public'::regnamespace AND NOT t.tgisinternal "
                "AND c.relname = ANY(CAST(:tables AS text[]))"
            ),
            {"tables": list(PHASE2_TABLE_ORDER)},
        ).scalars()
    )
    functions = set(
        connection.execute(
            text(
                "SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace "
                "AND proname = ANY(CAST(:names AS text[]))"
            ),
            {"names": list(GUARD_FUNCTIONS)},
        ).scalars()
    )
    return triggers, functions


def alembic_version(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return list(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())


@pytest.fixture
def r1_database(clean_database: Engine, alembic_config: Config, test_database: TestDatabase) -> Iterator[Engine]:
    command.upgrade(alembic_config, R1_REVISION)
    try:
        yield clean_database
    finally:
        # Rows seeded at an old revision can fail a later revision's preflight, and CI runs "upgrade head" on the
        # database that the last test of a shard leaves behind.
        reset_schema(clean_database, test_database)


@pytest.fixture
def r2_database(r1_database: Engine, alembic_config: Config) -> Engine:
    command.upgrade(alembic_config, R2_REVISION)
    return r1_database


@pytest.fixture
def r2(r2_database: Engine) -> Iterator[Connection]:
    with r2_database.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


def as_role(connection: Connection, role: str) -> None:
    connection.execute(text(f'SET LOCAL ROLE "{role}"'))


# -- P2B-DRT-01 and the grant inventory (P2B-DRT-02) -----------------------------------------------


def test_r2_revises_r1_in_a_graph_with_one_head(alembic_config: Config) -> None:
    scripts = ScriptDirectory.from_config(alembic_config)
    assert len(scripts.get_heads()) == 1
    assert scripts.get_revision(R2_REVISION).down_revision == R1_REVISION


def test_r2_upgrades_from_r1_without_adding_or_removing_a_table(r1_database: Engine, alembic_config: Config) -> None:
    with r1_database.connect() as connection:
        before = table_columns(connection)
    command.upgrade(alembic_config, R2_REVISION)
    assert alembic_version(r1_database) == [R2_REVISION]
    with r1_database.connect() as connection:
        assert table_columns(connection) == before


@pytest.mark.parametrize("role", RUNTIME_ROLES)
@pytest.mark.parametrize("privilege", ["SELECT", "INSERT", "UPDATE"])
def test_column_privileges_equal_the_checked_in_inventory(r2: Connection, role: str, privilege: str) -> None:
    assert column_privileges(r2, role, privilege) == expected_privileges(r2, role, privilege)


@pytest.mark.parametrize("role", RUNTIME_ROLES)
def test_runtime_roles_get_no_destructive_or_structural_privilege(r2: Connection, role: str) -> None:
    for table in table_columns(r2):
        for privilege in ("DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
            granted = r2.execute(
                text("SELECT has_table_privilege(CAST(:r AS name), :t, :p)"),
                {"r": role, "t": f"public.{table}", "p": privilege},
            ).scalar_one()
            assert granted is False, f"{role} {privilege} on {table}"


def test_grants_go_to_the_two_groups_only(r2: Connection) -> None:
    entries = acl_entries(r2)
    assert {grantee for _, _, grantee, _, _ in entries} == {API_GROUP, MANAGER_GROUP}
    assert not [entry for entry in entries if entry[4]], "no grant option"


# -- representative positive statements under the native logins ------------------------------------


@pytest.fixture
def native_engines(r2_database: Engine, test_database: TestDatabase) -> Iterator[dict[str, Engine]]:
    """Real ``gpm_api_app`` / ``gpm_manager_app`` connections; role passwords are restored afterwards."""
    with restored_login_role_credentials(r2_database):
        passwords = {role: secrets.token_hex(16) for role in (API_LOGIN, MANAGER_LOGIN)}
        with r2_database.begin() as connection:
            for role, password in passwords.items():
                connection.exec_driver_sql(f'ALTER ROLE "{role}" LOGIN PASSWORD \'{password}\'')
        engines = {
            role: create_engine(
                make_url(test_database.url).set(username=role, password=password).render_as_string(hide_password=False),
                connect_args={"application_name": "gpm-phase2-r2", "connect_timeout": 5},
            )
            for role, password in passwords.items()
        }
        try:
            yield engines
        finally:
            for engine in engines.values():
                engine.dispose()


def test_native_manager_login_runs_the_allocation_statements(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        before = owner.execute(
            text("SELECT updated_at FROM gpu_listings WHERE id = :id"), {"id": seed.listing_id}
        ).scalar_one()
    with native_engines[MANAGER_LOGIN].begin() as manager:
        assert tuple(manager.execute(text("SELECT current_user, session_user")).one()) == (MANAGER_LOGIN, MANAGER_LOGIN)
        manager.execute(
            text("SELECT pg_advisory_xact_lock_shared(hashtextextended(CAST(:w AS text), 0))"), {"w": seed.worker_id}
        )
        manager.execute(
            text(
                "SELECT id, worker_id, status, total_gpu_count, allocated_gpu_count FROM gpu_listings "
                "WHERE id = :id FOR UPDATE"
            ),
            {"id": seed.listing_id},
        ).one()
        manager.execute(
            text(
                "SELECT key_id, worker_id, public_key_raw, registered_at, retired_at FROM worker_public_keys "
                "WHERE worker_id = :w"
            ),
            {"w": seed.worker_id},
        ).one()
        head = manager.execute(
            text(
                "SELECT id, listing_id, worker_id, status, requested_gpu_count, duration_seconds, submitted_at, "
                "enqueue_seq, started_at, terminal_at, failure_reason FROM jobs "
                "WHERE listing_id = :l AND status = 'QUEUED' ORDER BY enqueue_seq LIMIT 1 FOR UPDATE"
            ),
            {"l": seed.listing_id},
        ).one()
        manager.execute(
            text("UPDATE gpu_listings SET allocated_gpu_count = allocated_gpu_count + 1 WHERE id = :id"),
            {"id": seed.listing_id},
        )
        manager.execute(
            text("UPDATE jobs SET status = 'RUNNING', started_at = clock_timestamp() WHERE id = :id"), {"id": head.id}
        )
        manager.execute(
            text(
                "INSERT INTO allocations (job_id, listing_id, gpu_count, allocated_at) "
                "VALUES (:j, :l, 1, clock_timestamp()) RETURNING id, state"
            ),
            {"j": head.id, "l": seed.listing_id},
        ).one()
        manager.execute(
            text(
                "INSERT INTO execution_attempts (job_id, started_at, finish_due_at, hard_deadline_at) "
                "SELECT :j, t, t + interval '60 seconds', t + interval '180 seconds' "
                "FROM (SELECT clock_timestamp() AS t) AS now RETURNING attempt_id"
            ),
            {"j": head.id},
        ).one()
    with r2_database.connect() as owner:
        after = owner.execute(
            text("SELECT updated_at, allocated_gpu_count FROM gpu_listings WHERE id = :id"), {"id": seed.listing_id}
        ).one()
    # P2B-GUARD-10: the D7 trigger still maintains updated_at for a role that cannot write that column.
    assert after.allocated_gpu_count == 1 and after.updated_at > before


def test_native_manager_login_runs_the_outbox_and_settlement_statements(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        graph = seed_graph(owner)
        seed = seed_phase1(owner)
        attempt = insert_attempt(owner, seed.job_id)
        owner.execute(
            text(
                "INSERT INTO allocations (job_id, listing_id, gpu_count, allocated_at) "
                "VALUES (:j, :l, 1, clock_timestamp())"
            ),
            {"j": seed.job_id, "l": seed.listing_id},
        )
        owner.execute(text("UPDATE gpu_listings SET allocated_gpu_count = 1 WHERE id = :id"), {"id": seed.listing_id})
        inbox = insert_inbox(owner, seed.job_id, attempt)
    with native_engines[MANAGER_LOGIN].begin() as manager:
        manager.execute(
            text(
                "UPDATE execution_outbox SET state = 'CLAIMED', lease_owner = 'm1', "
                "lease_until = clock_timestamp() + interval '30 seconds', lease_version = lease_version + 1, "
                "delivery_attempts = delivery_attempts + 1, updated_at = clock_timestamp() "
                "WHERE event_id = :e AND state = 'PENDING' RETURNING *"
            ),
            {"e": graph.event_id},
        ).one()
        manager.execute(
            text(
                "UPDATE execution_outbox SET state = 'ACKED', acked_at = clock_timestamp(), lease_owner = NULL, "
                "lease_until = NULL, next_retry_at = clock_timestamp(), updated_at = clock_timestamp() "
                "WHERE event_id = :e AND state = 'CLAIMED' AND lease_owner = 'm1' RETURNING event_id"
            ),
            {"e": graph.event_id},
        ).one()
    with native_engines[MANAGER_LOGIN].begin() as manager:
        manager.execute(text("SELECT id FROM gpu_listings WHERE id = :id FOR UPDATE"), {"id": seed.listing_id})
        manager.execute(text("SELECT id FROM jobs WHERE id = :id FOR UPDATE"), {"id": seed.job_id})
        manager.execute(text("SELECT * FROM allocations WHERE job_id = :j FOR UPDATE"), {"j": seed.job_id}).one()
        manager.execute(text("SELECT * FROM result_inbox WHERE id = :id FOR UPDATE"), {"id": inbox}).one()
        manager.execute(
            text(
                "INSERT INTO signed_results (result_id, job_id, attempt_id, worker_id, listing_id, key_id, "
                "schema_version, outcome, failure_reason, result_digest, finished_at_wire, payload_jcs_raw, "
                "original_envelope_raw, signature_raw, verified_at, accepted_at) "
                "SELECT result_id, bound_job_id, bound_attempt_id, :w, :l, :k, '1', 'SUCCESS', NULL, :digest, "
                ":wire, :payload, original_envelope_raw, :signature, clock_timestamp(), clock_timestamp() "
                "FROM result_inbox WHERE id = :id"
            ),
            {
                "w": seed.worker_id,
                "l": seed.listing_id,
                "k": seed.key_id,
                "digest": "sha256:" + "a" * 64,
                "wire": "2026-11-27T10:01:00.000000Z",
                "payload": b"opaque-test-payload",
                "signature": bytes(64),
                "id": inbox,
            },
        )
        manager.execute(
            text(
                "UPDATE jobs SET status = 'COMPLETED', terminal_at = clock_timestamp() WHERE id = :id"
            ),
            {"id": seed.job_id},
        )
        manager.execute(
            text(
                "UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() "
                "WHERE job_id = :j AND state = 'ACTIVE' RETURNING id"
            ),
            {"j": seed.job_id},
        ).one()
        manager.execute(
            text("UPDATE gpu_listings SET allocated_gpu_count = allocated_gpu_count - 1 WHERE id = :id"),
            {"id": seed.listing_id},
        )
        manager.execute(
            text("UPDATE result_inbox SET state = 'ACCEPTED', processed_at = clock_timestamp() WHERE id = :id"),
            {"id": inbox},
        )
        manager.execute(
            text(
                "INSERT INTO job_reputation_contributions (job_id, worker_id, initial_category, effective_category, "
                "applied_at, updated_at) VALUES (:j, :w, 'SUCCESS', 'SUCCESS', clock_timestamp(), clock_timestamp())"
            ),
            {"j": seed.job_id, "w": seed.worker_id},
        )
        first = manager.execute(text("SELECT clock_timestamp()")).scalar_one()
        manager.execute(text(AGGREGATE_UPSERT), {"w": seed.worker_id, "t": first})
        second = manager.execute(text("SELECT clock_timestamp()")).scalar_one()
        manager.execute(text(AGGREGATE_UPSERT), {"w": seed.worker_id, "t": second})
    with r2_database.connect() as owner:
        row = owner.execute(
            text("SELECT successful_jobs, updated_at FROM worker_reputation_aggregates WHERE worker_id = :w"),
            {"w": seed.worker_id},
        ).one()
        assert (row.successful_jobs, row.updated_at) == (2, second)


def test_the_upsert_must_not_read_excluded_updated_at(r2: Connection) -> None:
    """Why erratum DB-R02 changed ``B-IF-07``: ``updated_at = EXCLUDED.updated_at`` reads a column the matrix does
    not let the Manager select. The grant is not widened; the statement binds the same instant a second time."""
    seed = seed_phase1(r2)
    as_role(r2, MANAGER_LOGIN)
    literal = AGGREGATE_UPSERT.replace("updated_at = :t", "updated_at = EXCLUDED.updated_at")
    assert violated(r2, literal, w=seed.worker_id, t="2026-12-02T00:00:00Z") == DENIED


def test_native_api_login_reads_only_the_attempt_deadline_columns(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        graph = seed_graph(owner)
    with native_engines[API_LOGIN].connect() as api:
        assert tuple(api.execute(text("SELECT current_user, session_user")).one()) == (API_LOGIN, API_LOGIN)
        row = api.execute(
            text("SELECT job_id, attempt_id, hard_deadline_at FROM execution_attempts WHERE attempt_id = :a"),
            {"a": graph.attempt_id},
        ).one()
        assert str(row.job_id) == graph.phase1.job_id
        api.rollback()
        with pytest.raises(DBAPIError) as caught:
            api.execute(text("SELECT started_at FROM execution_attempts"))
        assert caught.value.orig.sqlstate == DENIED  # type: ignore[attr-defined]


# -- DB-R01: Inbox ingress (D-01 option C) and the P1 identifiers (D-05/D-13) ----------------------

INGRESS_INSERT = (
    f"INSERT INTO result_inbox ({', '.join(API_INBOX_INSERT)}) "
    "VALUES (:result, :job, :attempt, :job, :attempt, :raw, :sha) ON CONFLICT DO NOTHING RETURNING id, received_at"
)
DUPLICATE_PROBE = "SELECT bound_job_id, bound_attempt_id, envelope_sha256 FROM result_inbox WHERE result_id = :result"


def ingress_params(job_id: str, attempt_id: str, result_id: str, raw: bytes = ENVELOPE) -> dict[str, object]:
    return {"result": result_id, "job": job_id, "attempt": attempt_id, "raw": raw, "sha": hashlib.sha256(raw).digest()}


def test_native_api_login_runs_the_bound_ingress_and_duplicate_probe_statements(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """Representative SQL only: the ingress provider, its locks and its deadline rule are a later slice."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner)
        attempt = insert_attempt(owner, seed.job_id)
    result = new_id()
    first = ingress_params(seed.job_id, attempt, result)
    changed = ingress_params(seed.job_id, attempt, result, ENVELOPE + b" ")
    with native_engines[API_LOGIN].begin() as api:
        assert tuple(api.execute(text("SELECT current_user, session_user")).one()) == (API_LOGIN, API_LOGIN)
        assert api.execute(text(DUPLICATE_PROBE), {"result": result}).one_or_none() is None
        admitted = api.execute(text(INGRESS_INSERT), first).one()
    for repeat in (first, changed):
        with native_engines[API_LOGIN].begin() as api:
            assert api.execute(text(INGRESS_INSERT), repeat).one_or_none() is None
            stored = api.execute(text(DUPLICATE_PROBE), {"result": result}).one()
            assert (str(stored.bound_job_id), str(stored.bound_attempt_id)) == (seed.job_id, attempt)
            assert bytes(stored.envelope_sha256) == first["sha"]
    with r2_database.connect() as owner:
        row = owner.execute(text("SELECT id, received_at, state, original_envelope_raw FROM result_inbox")).one()
    assert (row.id, row.received_at, row.state) == (admitted.id, admitted.received_at, "PENDING")
    assert bytes(row.original_envelope_raw) == ENVELOPE


def test_the_database_rejects_an_ingress_digest_that_does_not_match_the_bytes(r2: Connection) -> None:
    seed = seed_phase1(r2)
    attempt = insert_attempt(r2, seed.job_id)
    as_role(r2, API_LOGIN)
    params = dict(ingress_params(seed.job_id, attempt, new_id()), sha=bytes(32))
    assert violated(r2, INGRESS_INSERT, **params).startswith("ck_result_inbox")


def test_native_manager_login_inserts_the_caller_generated_identifiers(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        seed = seed_phase1(owner)
    attempt, event = new_id(), new_id()
    payload = dispatch_payload(
        event_id=event, attempt_id=attempt, job_id=seed.job_id, worker_id=seed.worker_id, listing_id=seed.listing_id
    )
    with native_engines[MANAGER_LOGIN].begin() as manager:
        manager.execute(
            text(
                "INSERT INTO execution_attempts (attempt_id, job_id, started_at, finish_due_at, hard_deadline_at) "
                "SELECT :a, :j, t, t + interval '60 seconds', t + interval '180 seconds' "
                "FROM (SELECT clock_timestamp() AS t) AS now RETURNING attempt_id"
            ),
            {"a": attempt, "j": seed.job_id},
        ).one()
        manager.execute(
            text(
                "INSERT INTO execution_outbox (event_id, attempt_id, event_type, dispatch_payload, next_retry_at) "
                "VALUES (:e, :a, 'EXECUTE_JOB', CAST(:p AS jsonb), clock_timestamp()) RETURNING event_id"
            ),
            {"e": event, "a": attempt, "p": json.dumps(payload)},
        ).one()
    with r2_database.connect() as owner:
        stored = owner.execute(text("SELECT event_id, attempt_id, dispatch_payload FROM execution_outbox")).one()
    assert (str(stored.event_id), str(stored.attempt_id)) == (event, attempt)
    assert stored.dispatch_payload == payload and len(stored.dispatch_payload) == 10


# -- G-02 / G-03 / P2B-GUARD-01 / P2B-GUARD-02 negatives -------------------------------------------

API_REFUSED = (
    "UPDATE allocations SET state = 'RELEASED'",
    "UPDATE execution_outbox SET state = 'ACKED'",
    "UPDATE signed_results SET outcome = 'FAILED'",
    "UPDATE job_reputation_contributions SET effective_category = 'NONE'",
    "UPDATE worker_reputation_aggregates SET successful_jobs = 9",
    "SELECT original_envelope_raw FROM result_inbox",
    "SELECT * FROM result_inbox",
    "SELECT state FROM result_inbox",
    "SELECT claimed_job_id FROM result_inbox",
    "SELECT claimed_attempt_id FROM result_inbox",
    "SELECT processed_at FROM result_inbox",
    "SELECT id FROM result_inbox FOR UPDATE",
    "INSERT INTO result_inbox (id) VALUES (gen_random_uuid())",
    "INSERT INTO result_inbox (received_at) VALUES (clock_timestamp())",
    "INSERT INTO result_inbox (state) VALUES ('ACCEPTED')",
    "UPDATE result_inbox SET state = 'ACCEPTED'",
    "UPDATE result_inbox SET result_id = result_id",
    "DELETE FROM result_inbox",
    "SELECT * FROM execution_attempts",
    "SELECT started_at FROM execution_attempts",
    "SELECT * FROM allocations",
    "SELECT * FROM execution_outbox",
    "SELECT * FROM signed_results",
    "SELECT * FROM job_reputation_contributions",
    "SELECT * FROM simulation_references",
    "INSERT INTO execution_attempts DEFAULT VALUES",
    "INSERT INTO signed_results DEFAULT VALUES",
)

MANAGER_REFUSED = (
    "INSERT INTO result_inbox DEFAULT VALUES",
    "UPDATE result_inbox SET original_envelope_raw = original_envelope_raw",
    "UPDATE result_inbox SET envelope_sha256 = envelope_sha256",
    "UPDATE result_inbox SET received_at = received_at",
    "UPDATE result_inbox SET bound_job_id = bound_job_id",
    "UPDATE execution_attempts SET attempt_id = attempt_id",
    "UPDATE execution_attempts SET started_at = started_at",
    "UPDATE execution_attempts SET hard_deadline_at = hard_deadline_at",
    "UPDATE signed_results SET payload_jcs_raw = payload_jcs_raw",
    "UPDATE signed_results SET signature_raw = signature_raw",
    "UPDATE job_reputation_contributions SET updated_at = updated_at",
    "UPDATE allocations SET gpu_count = 2",
    "UPDATE execution_outbox SET dispatch_payload = dispatch_payload",
    "UPDATE execution_outbox SET event_id = event_id",
    "UPDATE execution_outbox SET attempt_id = attempt_id",
    "UPDATE jobs SET requested_gpu_count = 2",
    "UPDATE gpu_listings SET status = 'PAUSED'",
    "UPDATE gpu_listings SET total_gpu_count = 9",
    "UPDATE worker_public_keys SET retired_at = clock_timestamp()",
    "INSERT INTO worker_public_keys DEFAULT VALUES",
    "SELECT client_id FROM jobs",
    "SELECT idempotency_key FROM jobs",
    "SELECT request_sha256 FROM jobs",
    "SELECT correlation_id FROM jobs",
    "SELECT mock_price_per_hour FROM gpu_listings",
    "SELECT * FROM simulation_references",
    "SELECT * FROM audit_events",
    "INSERT INTO audit_events DEFAULT VALUES",
    "SELECT * FROM users",
    "SELECT * FROM workers",
    "SELECT * FROM user_roles",
    "DELETE FROM allocations",
    "DELETE FROM execution_attempts",
    "DELETE FROM execution_outbox",
    "DELETE FROM result_inbox",
    "DELETE FROM signed_results",
    "DELETE FROM job_reputation_contributions",
    "DELETE FROM jobs",
    "TRUNCATE allocations",
    "CREATE TABLE public.not_allowed (id integer)",
    "CREATE TEMP TABLE not_allowed (id integer)",
)


@pytest.mark.parametrize(
    ("role", "statement"),
    [(API_LOGIN, statement) for statement in API_REFUSED]
    + [(MANAGER_LOGIN, statement) for statement in MANAGER_REFUSED],
)
def test_statements_outside_the_matrix_are_refused(r2: Connection, role: str, statement: str) -> None:
    seed_graph(r2)
    as_role(r2, role)
    assert violated(r2, statement) == DENIED


# -- the two guard triggers (P2B-GUARD-03 and -09) -------------------------------------------------


def snapshot(connection: Connection, table: str) -> list[tuple[object, ...]]:
    return [tuple(row) for row in connection.execute(text(f"SELECT * FROM {table}"))]  # noqa: S608 (fixed names)


def test_manager_releases_an_allocation_exactly_once(r2: Connection) -> None:
    graph = seed_graph(r2)
    as_role(r2, MANAGER_LOGIN)
    assert violated(r2, "UPDATE allocations SET state = 'ACTIVE', released_at = clock_timestamp()") == ALLOCATION_GUARD
    assert violated(r2, "UPDATE allocations SET state = 'ACTIVE'") == ALLOCATION_GUARD
    assert violated(r2, "UPDATE allocations SET state = 'RELEASED'") == ALLOCATION_GUARD
    r2.execute(
        text("UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE id = :id"),
        {"id": graph.allocation_id},
    )
    released = snapshot(r2, "allocations")
    for statement in (
        "UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp()",
        "UPDATE allocations SET state = 'RELEASED'",
        "UPDATE allocations SET released_at = released_at + interval '1 second'",
        "UPDATE allocations SET state = 'ACTIVE', released_at = NULL",
    ):
        assert violated(r2, statement) == ALLOCATION_GUARD, statement
    assert snapshot(r2, "allocations") == released


@pytest.mark.parametrize(
    "extra", ["gpu_count = gpu_count + 1", "allocated_at = allocated_at + interval '1 second'", "id = gen_random_uuid()"]
)
def test_release_cannot_carry_another_column_change_even_for_the_owner(r2: Connection, extra: str) -> None:
    seed_graph(r2)
    statement = f"UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp(), {extra}"
    assert violated(r2, statement) == ALLOCATION_GUARD


@pytest.mark.parametrize(
    ("state", "code"), [("ACCEPTED", None), ("REJECTED", "INVALID_SIGNATURE")], ids=["accept", "reject"]
)
def test_manager_settles_a_pending_inbox_row_once(r2: Connection, state: str, code: str | None) -> None:
    graph = seed_graph(r2)
    as_role(r2, MANAGER_LOGIN)
    for statement in (
        "UPDATE result_inbox SET processed_at = clock_timestamp()",
        "UPDATE result_inbox SET state = 'PENDING'",
        "UPDATE result_inbox SET state = 'ACCEPTED'",
        "UPDATE result_inbox SET state = 'REJECTED', processed_at = clock_timestamp()",
        "UPDATE result_inbox SET state = 'ACCEPTED', rejection_code = 'NOT_SELECTED', processed_at = clock_timestamp()",
    ):
        assert violated(r2, statement) == INBOX_GUARD, statement
    r2.execute(
        text("UPDATE result_inbox SET state = :s, rejection_code = :c, processed_at = clock_timestamp() WHERE id = :id"),
        {"s": state, "c": code, "id": graph.inbox_id},
    )
    settled = snapshot(r2, "result_inbox")
    for statement in (
        "UPDATE result_inbox SET state = 'PENDING', rejection_code = NULL, processed_at = NULL",
        "UPDATE result_inbox SET state = 'ACCEPTED', rejection_code = NULL, processed_at = clock_timestamp()",
        "UPDATE result_inbox SET state = 'REJECTED', rejection_code = 'ALREADY_TERMINAL', processed_at = clock_timestamp()",
        "UPDATE result_inbox SET processed_at = clock_timestamp()",
    ):
        assert violated(r2, statement) == INBOX_GUARD, statement
    assert snapshot(r2, "result_inbox") == settled


@pytest.mark.parametrize(
    "extra",
    [
        "received_at = received_at + interval '1 second'",
        "result_id = gen_random_uuid()",
        "claimed_job_id = NULL",
        "original_envelope_raw = 'x'::bytea, envelope_sha256 = sha256('x'::bytea)",
    ],
)
def test_settlement_cannot_rewrite_the_admitted_row_even_for_the_owner(r2: Connection, extra: str) -> None:
    seed_graph(r2)
    statement = f"UPDATE result_inbox SET state = 'ACCEPTED', processed_at = clock_timestamp(), {extra}"
    assert violated(r2, statement) == INBOX_GUARD


def test_guard_functions_and_triggers_follow_the_d7_style(r2: Connection) -> None:
    triggers, functions = guard_objects(r2)
    assert triggers == {"trg_allocations_guard_update", "trg_result_inbox_guard_update"}
    assert functions == set(GUARD_FUNCTIONS)
    for name in GUARD_FUNCTIONS:
        security_definer, config = r2.execute(
            text("SELECT prosecdef, proconfig FROM pg_proc WHERE proname = :n"), {"n": name}
        ).one()
        assert security_definer is False and config == ["search_path=pg_catalog"]
        for role in RUNTIME_ROLES:
            assert r2.execute(
                text("SELECT has_function_privilege(CAST(:r AS name), CAST(:f AS regprocedure), 'EXECUTE')"),
                {"r": role, "f": f"public.{name}()"},
            ).scalar_one() is False
    definitions = r2.execute(
        text("SELECT pg_get_triggerdef(oid) FROM pg_trigger WHERE tgname = ANY(CAST(:n AS text[]))"),
        {"n": sorted(triggers)},
    ).scalars()
    for definition in definitions:
        assert "BEFORE UPDATE ON public." in definition and "FOR EACH ROW" in definition


# -- fail closed, rollback and round trip ----------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        "GRANT SELECT ON allocations TO gpm_api_rw",
        "GRANT DELETE ON allocations TO gpm_manager_rw",
        "GRANT UPDATE (client_id) ON jobs TO gpm_manager_rw",
        "GRANT SELECT ON simulation_references TO gpm_manager_app",
        "GRANT SELECT (id) ON gpu_listings TO gpm_manager_app",
        "GRANT SELECT (job_id) ON execution_attempts TO PUBLIC",
        "GRANT SELECT (id) ON gpu_listings TO gpm_manager_rw WITH GRANT OPTION",
        "GRANT INSERT (attempt_id) ON execution_attempts TO gpm_manager_rw",
        "GRANT SELECT (id) ON result_inbox TO gpm_api_rw",
        # Inside the matrix, but granted by hand before R2: a later downgrade would silently take it away.
        "GRANT SELECT (id) ON gpu_listings TO gpm_manager_rw",
    ],
)
def test_r2_refuses_and_rolls_back_when_a_privilege_exceeds_the_matrix(
    r1_database: Engine, alembic_config: Config, statement: str
) -> None:
    with r1_database.begin() as connection:
        connection.execute(text(statement))
    with r1_database.connect() as connection:
        before = acl_entries(connection)
    with pytest.raises(RuntimeError, match="Phase 2B R2 refused"):
        command.upgrade(alembic_config, R2_REVISION)
    assert alembic_version(r1_database) == [R1_REVISION]
    with r1_database.connect() as connection:
        assert acl_entries(connection) == before, "a refused upgrade must not grant anything"
        assert guard_objects(connection) == (set(), set())


# -- DB-R03: database and schema privileges of the Phase 1 baseline --------------------------------


def namespace_acls(connection: Connection) -> tuple[str, str]:
    return tuple(  # type: ignore[return-value]
        connection.execute(
            text(
                "SELECT (SELECT coalesce(datacl::text, '') FROM pg_database WHERE datname = current_database()), "
                "(SELECT coalesce(nspacl::text, '') FROM pg_namespace WHERE nspname = 'public')"
            )
        ).one()
    )


@contextmanager
def altered_acl(engine: Engine, statements: tuple[str, ...], undo: tuple[str, ...]) -> Iterator[None]:
    """Database ACLs survive the schema reset between tests, so every change made here is undone."""
    database = engine.url.database

    def run(batch: tuple[str, ...]) -> None:
        with engine.begin() as connection:
            for statement in batch:
                connection.execute(text(statement.format(db=f'"{database}"')))

    run(statements)
    try:
        yield
    finally:
        run(undo)


@pytest.mark.parametrize(
    ("statements", "undo"),
    [
        pytest.param(
            ("GRANT CONNECT ON DATABASE {db} TO PUBLIC",),
            ("REVOKE CONNECT ON DATABASE {db} FROM PUBLIC",),
            id="public-connect",
        ),
        pytest.param(
            ("GRANT TEMPORARY ON DATABASE {db} TO PUBLIC",),
            ("REVOKE TEMPORARY ON DATABASE {db} FROM PUBLIC",),
            id="public-temporary",
        ),
        pytest.param(
            ("GRANT CONNECT ON DATABASE {db} TO gpm_api_app",),
            ("REVOKE CONNECT ON DATABASE {db} FROM gpm_api_app",),
            id="direct-login-connect",
        ),
        pytest.param(
            ("GRANT CONNECT ON DATABASE {db} TO gpm_manager_rw WITH GRANT OPTION",),
            ("REVOKE GRANT OPTION FOR CONNECT ON DATABASE {db} FROM gpm_manager_rw",),
            id="connect-grant-option",
        ),
        pytest.param(
            ("GRANT USAGE ON SCHEMA public TO gpm_manager_app",),
            ("REVOKE USAGE ON SCHEMA public FROM gpm_manager_app",),
            id="direct-login-usage",
        ),
        pytest.param(
            ("GRANT USAGE ON SCHEMA public TO gpm_api_rw WITH GRANT OPTION",),
            ("REVOKE GRANT OPTION FOR USAGE ON SCHEMA public FROM gpm_api_rw",),
            id="usage-grant-option",
        ),
        pytest.param(
            ("REVOKE CONNECT ON DATABASE {db} FROM gpm_manager_rw",),
            ("GRANT CONNECT ON DATABASE {db} TO gpm_manager_rw",),
            id="missing-connect",
        ),
        pytest.param(
            ("REVOKE USAGE ON SCHEMA public FROM gpm_api_rw",),
            ("GRANT USAGE ON SCHEMA public TO gpm_api_rw",),
            id="missing-usage",
        ),
        pytest.param(
            ("REVOKE USAGE ON SCHEMA public FROM gpm_manager_rw", "GRANT USAGE ON SCHEMA public TO PUBLIC"),
            ("REVOKE USAGE ON SCHEMA public FROM PUBLIC", "GRANT USAGE ON SCHEMA public TO gpm_manager_rw"),
            id="group-usage-only-through-public",
        ),
    ],
)
def test_r2_refuses_database_or_schema_privilege_drift(
    r1_database: Engine, alembic_config: Config, statements: tuple[str, ...], undo: tuple[str, ...]
) -> None:
    with altered_acl(r1_database, statements, undo):
        with r1_database.connect() as connection:
            before = (acl_entries(connection), namespace_acls(connection))
        with pytest.raises(RuntimeError, match="Phase 2B R2 refused"):
            command.upgrade(alembic_config, R2_REVISION)
        assert alembic_version(r1_database) == [R1_REVISION]
        with r1_database.connect() as connection:
            assert (acl_entries(connection), namespace_acls(connection)) == before, "no grant and no repair"
            assert guard_objects(connection) == (set(), set())


def test_r2_keeps_the_default_public_usage_on_schema_public(r1_database: Engine, alembic_config: Config) -> None:
    with altered_acl(
        r1_database, ("GRANT USAGE ON SCHEMA public TO PUBLIC",), ("REVOKE USAGE ON SCHEMA public FROM PUBLIC",)
    ):
        with r1_database.connect() as connection:
            before = namespace_acls(connection)
        command.upgrade(alembic_config, R2_REVISION)
        with r1_database.connect() as connection:
            assert namespace_acls(connection) == before


def test_r2_preflight_refuses_role_membership_drift(r1_database: Engine, alembic_config: Config) -> None:
    heads = ScriptDirectory.from_config(alembic_config).get_heads()
    with r1_database.connect() as connection:
        transaction = connection.begin()
        try:
            r2_module().run_preflight(connection, heads)
            stranger = f"gpm_stranger_{new_id()[:8]}"
            connection.execute(text(f'CREATE ROLE "{stranger}" NOLOGIN'))
            connection.execute(text(f'GRANT {MANAGER_GROUP} TO "{stranger}"'))
            with pytest.raises(RuntimeError, match="Phase 2B R2 refused"):
                r2_module().run_preflight(connection, heads)
        finally:
            transaction.rollback()


def test_r2_preflight_refuses_without_r1_or_with_two_heads(clean_database: Engine, alembic_config: Config) -> None:
    heads = ScriptDirectory.from_config(alembic_config).get_heads()
    command.upgrade(alembic_config, "0005_listing_d7")
    with clean_database.connect() as connection:
        with pytest.raises(RuntimeError, match="Phase 2B R2 refused.*0006_phase2b_schema"):
            r2_module().run_preflight(connection, heads)
    command.upgrade(alembic_config, R1_REVISION)
    with clean_database.connect() as connection:
        with pytest.raises(RuntimeError, match="Phase 2B R2 refused.*head"):
            r2_module().run_preflight(connection, [R2_REVISION, "9999_other_head"])


def test_downgrade_removes_only_what_r2_added_and_the_round_trip_repeats(
    r1_database: Engine, alembic_config: Config
) -> None:
    with r1_database.connect() as connection:
        before = acl_entries(connection)
    command.upgrade(alembic_config, R2_REVISION)
    with r1_database.begin() as connection:
        seed_graph(connection)
        rows = row_counts(connection)
        upgraded = acl_entries(connection)
    command.downgrade(alembic_config, R1_REVISION)
    assert alembic_version(r1_database) == [R1_REVISION]
    with r1_database.connect() as connection:
        assert acl_entries(connection) == before
        assert guard_objects(connection) == (set(), set())
        assert row_counts(connection) == rows
    command.upgrade(alembic_config, R2_REVISION)
    with r1_database.connect() as connection:
        assert acl_entries(connection) == upgraded
        assert guard_objects(connection)[1] == set(GUARD_FUNCTIONS)
