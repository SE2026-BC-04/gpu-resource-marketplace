"""C-COMPARE (C04A): the real protected reader on a DISPOSABLE PostgreSQL.

TEST-ONLY SCHEMA AND ROLES. Everything below (the three tables, the version trigger, the ``gpm_test_only_*`` roles and
their grants) is created by this module's fixture inside the disposable test database and dropped again. It is NOT a
migration, NOT a proposal that is applied anywhere, and NOT evidence about the real ``0028``/TV2 schema: the real
``evidence_version`` column, triggers, reader group and grants do not exist yet (G3 review pending). What these tests
prove is the behaviour of ``repositories.protected_reader`` against a database that has the PROPOSED shape.

Without the disposable cluster variables every test is skipped with the shared NOT_RUN reason (``conftest``).
R291-03 and the lock-time recheck of the resolver stay NOT_RUN (TV2).
"""

from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from db_safety import TestDatabase
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import DBAPIError

from gpu_marketplace.disputes.comparison import COMPARISON_RULE_REVISION
from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.resolution_ports import EvidenceVersion, ProtectedVerdict
from gpu_marketplace.jobs.reputation_policy import ReputationCategory
from gpu_marketplace.repositories import protected_reader
from gpu_marketplace.repositories.protected_reader import SNAPSHOT_PAIR_SQL, SNAPSHOT_SQL, ProtectedReferenceProvider

# TEST-ONLY role names. They never exist outside a test run.
GROUP = "gpm_test_only_protected_reader"  # NOLOGIN group: the proposed shape of the protected-reader group
READER = "gpm_test_only_reader_login"  # member of GROUP only
OUTSIDER = "gpm_test_only_manager_like"  # stands for the Manager: SELECT (job_id, evidence_version) only
TEST_ROLES = (READER, OUTSIDER, GROUP)

SEED = "918273645546372819"
EXPECTED_DIGEST = "sha256:" + "e7" * 32
CLAIMED_DIGEST = "sha256:" + "c1" * 32
PROTECTED = (SEED, EXPECTED_DIGEST, "e7" * 32, CLAIMED_DIGEST, "demo-v1-public1", "seed_value")

TEST_SCHEMA = (
    # Only the columns of the real tables that matter here (names verified against migrations 0001, 0006, 0016).
    """CREATE TABLE simulation_references (
        job_id uuid PRIMARY KEY, seed_value bigint NOT NULL, algorithm_version varchar(32) NOT NULL,
        expected_outcome varchar(8) NOT NULL, expected_failure_reason varchar(16), expected_digest varchar(71) NOT NULL,
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        evidence_version uuid NOT NULL DEFAULT gen_random_uuid())""",
    """CREATE TABLE signed_results (
        result_id uuid PRIMARY KEY, job_id uuid NOT NULL, outcome varchar(8) NOT NULL, failure_reason varchar(16),
        result_digest varchar(71) NOT NULL, payload_jcs_raw bytea NOT NULL DEFAULT '\\x00',
        evidence_version uuid NOT NULL DEFAULT gen_random_uuid())""",
    """CREATE TABLE disputes (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), job_id uuid NOT NULL, signed_result_id uuid NOT NULL,
        client_id uuid NOT NULL DEFAULT gen_random_uuid(), reason text NOT NULL DEFAULT 'x',
        status varchar(8) NOT NULL DEFAULT 'OPEN')""",
    # TEST-ONLY stand-in for the proposed version trigger and the Q3 receipt guard: any change of the reference or of
    # its receipt rotates the version of the same Job. The real mechanism is TV2's.
    """CREATE FUNCTION test_only_rotate() RETURNS trigger LANGUAGE plpgsql AS $$
       BEGIN
         IF TG_TABLE_NAME = 'simulation_references' THEN
           IF TG_OP = 'UPDATE' THEN NEW.evidence_version := gen_random_uuid(); END IF;
         ELSE
           UPDATE simulation_references SET evidence_version = gen_random_uuid() WHERE job_id = OLD.job_id;
         END IF;
         RETURN NEW;
       END $$""",
    "CREATE TRIGGER test_only_ref BEFORE UPDATE ON simulation_references FOR EACH ROW EXECUTE FUNCTION test_only_rotate()",
    "CREATE TRIGGER test_only_rcpt BEFORE UPDATE ON signed_results FOR EACH ROW EXECUTE FUNCTION test_only_rotate()",
)

REFERENCE_COLUMNS = {
    "job_id",
    "algorithm_version",
    "expected_outcome",
    "expected_failure_reason",
    "expected_digest",
    "evidence_version",
}
RECEIPT_COLUMNS = {"result_id", "job_id", "outcome", "failure_reason", "result_digest"}
DISPUTE_COLUMNS = {"id", "job_id", "signed_result_id", "status"}
ALLOWED = {
    "simulation_references": REFERENCE_COLUMNS,
    "signed_results": RECEIPT_COLUMNS,
    "disputes": DISPUTE_COLUMNS,
}


@dataclass(frozen=True)
class World:
    owner: Engine
    reader: Engine
    subject: DisputeSubject
    statements: list[str]


def _grant_sql() -> list[str]:
    statements = [
        f"GRANT SELECT ({', '.join(sorted(columns))}) ON {table} TO {GROUP}" for table, columns in ALLOWED.items()
    ]
    statements.append(f"GRANT SELECT (job_id, evidence_version) ON simulation_references TO {OUTSIDER}")
    statements += [f"GRANT USAGE ON SCHEMA public TO {GROUP}", f"GRANT USAGE ON SCHEMA public TO {OUTSIDER}"]
    return statements


def _database_connect(connection: Connection, verb: str, direction: str, role: str) -> None:
    """Fixture-only database CONNECT for a synthetic role.

    Migration 0002 revokes PUBLIC CONNECT and the shared cleanup never restores it, so these test-only roles get their
    own grant (and revoke it again in ``_drop_roles``). No shipped role, PUBLIC or production ACL is touched.
    """
    database = connection.execute(text("SELECT current_database()")).scalar_one()
    quoted = connection.dialect.identifier_preparer.quote(database)
    connection.execute(text(f"{verb} CONNECT ON DATABASE {quoted} {direction} {role}"))


def _drop_roles(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity "
                "WHERE datname = current_database() AND usename = ANY(:names)"
            ),
            {"names": list(TEST_ROLES)},
        )
        for role in TEST_ROLES:
            if connection.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar():
                _database_connect(connection, "REVOKE", "FROM", role)  # fixture-only grant; explicit, not left to DROP OWNED
                connection.execute(text(f"DROP OWNED BY {role}"))
                connection.execute(text(f"DROP ROLE {role}"))


def _insert_case(connection: Connection, **changes: object) -> DisputeSubject:
    job_id, result_id, dispute_id = uuid4(), uuid4(), uuid4()
    values: dict[str, object] = {
        "outcome": "SUCCESS",
        "reason": None,
        "claimed": CLAIMED_DIGEST,
        "expected_outcome": "SUCCESS",
        "expected_reason": None,
        "expected_digest": CLAIMED_DIGEST,
        "algorithm": "demo-v1-public1",
        "status": "OPEN",
        "reference": True,
        "receipt": True,
    }
    values.update(changes)
    if values["reference"]:
        connection.execute(
            text(
                "INSERT INTO simulation_references (job_id, seed_value, algorithm_version, expected_outcome, "
                "expected_failure_reason, expected_digest) VALUES (:j, :seed, :alg, :eo, :er, :ed)"
            ),
            {
                "j": job_id,
                "seed": int(SEED),
                "alg": values["algorithm"],
                "eo": values["expected_outcome"],
                "er": values["expected_reason"],
                "ed": values["expected_digest"],
            },
        )
    if values["receipt"]:
        connection.execute(
            text(
                "INSERT INTO signed_results (result_id, job_id, outcome, failure_reason, result_digest) "
                "VALUES (:r, :j, :o, :f, :d)"
            ),
            {"r": result_id, "j": job_id, "o": values["outcome"], "f": values["reason"], "d": values["claimed"]},
        )
    connection.execute(
        text("INSERT INTO disputes (id, job_id, signed_result_id, status) VALUES (:i, :j, :r, :s)"),
        {"i": dispute_id, "j": job_id, "r": result_id, "s": values["status"]},
    )
    return DisputeSubject(dispute_id=dispute_id, job_id=job_id, result_id=result_id)


@pytest.fixture
def world(clean_database: Engine, test_database: TestDatabase) -> Iterator[World]:
    owner = clean_database
    _drop_roles(owner)
    password = secrets.token_hex(16)  # random, never logged, discarded with the roles
    with owner.begin() as connection:
        for statement in TEST_SCHEMA:
            connection.execute(text(statement))
        connection.execute(text(f"CREATE ROLE {GROUP} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT"))
        for login in (READER, OUTSIDER):
            connection.execute(
                text(f"CREATE ROLE {login} LOGIN PASSWORD '{password}' NOSUPERUSER NOCREATEDB NOCREATEROLE")
            )
        connection.execute(text(f"GRANT {GROUP} TO {READER}"))
        connection.execute(text(f"ALTER ROLE {READER} SET default_transaction_read_only = on"))
        connection.execute(text(f"ALTER ROLE {READER} SET lock_timeout = '2s'"))
        for statement in _grant_sql():
            connection.execute(text(statement))
        for role in (GROUP, OUTSIDER):  # READER connects through GROUP; the outsider is a separate, unprivileged login
            _database_connect(connection, "GRANT", "TO", role)
        subject = _insert_case(connection)
    url = make_url(test_database.url)
    reader = create_engine(url.set(username=READER, password=password), connect_args={"application_name": "gpm-pytest"})
    statements: list[str] = []

    @event.listens_for(reader, "before_cursor_execute")
    def _record(connection, cursor, statement, parameters, context, executemany) -> None:
        statements.append(statement)

    try:
        yield World(owner, reader, subject, statements)
    finally:
        reader.dispose()
        _drop_roles(owner)


SINGLE_VERSION = {"receipt_version": False, "allow_single_version_for_tests": True}  # the explicit test-only form


def provider(world: World) -> ProtectedReferenceProvider:
    return ProtectedReferenceProvider(world.reader.connect, **SINGLE_VERSION)


def outsider_engine(world: World, test_database: TestDatabase) -> Engine:
    secret = secrets.token_hex(16)
    with world.owner.begin() as connection:
        connection.execute(text(f"ALTER ROLE {OUTSIDER} PASSWORD '{secret}'"))
    return create_engine(make_url(test_database.url).set(username=OUTSIDER, password=secret))


def assert_nothing_protected(*things: object) -> None:
    for thing in things:
        rendered = f"{thing!r} {thing}"
        for secret in PROTECTED:
            assert secret not in rendered


# --- exact columns, isolation ---------------------------------------------------------------------------------------


def test_the_statement_names_exactly_the_proposed_columns_and_never_the_seed() -> None:
    sql = str(SNAPSHOT_SQL)
    assert "seed_value" not in sql and "*" not in sql
    for table in ALLOWED:
        assert table in sql
    for column in REFERENCE_COLUMNS | RECEIPT_COLUMNS | DISPUTE_COLUMNS:
        assert column in sql
    assert protected_reader.SNAPSHOT_COLUMNS == (
        "disputes: id, job_id, signed_result_id, status",
        "signed_results: result_id, job_id, outcome, failure_reason, result_digest",
        (
            "simulation_references: job_id, algorithm_version, expected_outcome, expected_failure_reason, "
            "expected_digest, evidence_version"
        ),
    )


def test_the_reader_can_select_exactly_the_listed_columns_and_nothing_else(world: World) -> None:
    with world.owner.connect() as connection:
        for table, allowed in ALLOWED.items():
            columns = [
                r[0]
                for r in connection.execute(
                    text("SELECT column_name FROM information_schema.columns WHERE table_name = :t"), {"t": table}
                )
            ]
            granted = {
                c
                for c in columns
                if connection.execute(
                    text("SELECT has_column_privilege(:r, :t, :c, 'SELECT')"), {"r": READER, "t": table, "c": c}
                ).scalar()
            }
            assert granted == allowed
            assert not any(
                connection.execute(
                    text("SELECT has_column_privilege(:r, :t, :c, :p)"),
                    {"r": READER, "t": table, "c": c, "p": privilege},
                ).scalar()
                for c in columns
                for privilege in ("INSERT", "UPDATE", "REFERENCES")
            )
            assert not any(
                connection.execute(
                    text("SELECT has_table_privilege(:r, :t, :p)"), {"r": READER, "t": table, "p": p}
                ).scalar()
                for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "TRIGGER", "REFERENCES")
            )


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT seed_value FROM simulation_references",
        "SELECT * FROM simulation_references",
        "SELECT created_at FROM simulation_references",
        "SELECT payload_jcs_raw FROM signed_results",
        "SELECT client_id FROM disputes",
        "SELECT reason FROM disputes",
    ],
)
def test_the_reader_is_refused_every_unlisted_column_including_the_seed(world: World, statement: str) -> None:
    with pytest.raises(DBAPIError), world.reader.connect() as connection:
        connection.execute(text(statement))


@pytest.mark.parametrize(
    "statement",
    [
        (
            "INSERT INTO simulation_references (job_id, seed_value, algorithm_version, expected_outcome, expected_digest)"
            " VALUES (gen_random_uuid(), 1, 'x', 'SUCCESS', 'x')"
        ),
        "UPDATE simulation_references SET expected_outcome = 'FAILED'",
        "DELETE FROM simulation_references",
        "TRUNCATE simulation_references",
        "UPDATE signed_results SET outcome = 'FAILED'",
        "DELETE FROM signed_results",
        "UPDATE disputes SET status = 'RESOLVED'",
        "DELETE FROM disputes",
        "CREATE TABLE gpm_test_only_x (a int)",
    ],
)
def test_the_reader_cannot_write_anything(world: World, statement: str) -> None:
    with pytest.raises(DBAPIError), world.reader.connect() as connection:
        connection.execute(text(statement))
    with world.owner.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM simulation_references")).scalar() == 1


def test_the_reader_session_is_read_only(world: World) -> None:
    with world.reader.connect() as connection:
        assert connection.execute(text("SHOW default_transaction_read_only")).scalar() == "on"


def test_the_reader_has_no_membership_beyond_its_group_and_the_group_has_no_other_member(world: World) -> None:
    with world.owner.connect() as connection:
        memberships = {
            (member, role)
            for member, role in connection.execute(
                text(
                    "SELECT m.rolname, g.rolname FROM pg_auth_members a JOIN pg_roles m ON m.oid = a.member "
                    "JOIN pg_roles g ON g.oid = a.roleid WHERE m.rolname = ANY(:n) OR g.rolname = ANY(:n)"
                ),
                {"n": list(TEST_ROLES)},
            )
        }
        assert memberships == {(READER, GROUP)}
        flags = connection.execute(
            text(
                "SELECT rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolreplication "
                "FROM pg_roles WHERE rolname = :g"
            ),
            {"g": GROUP},
        ).one()
        assert tuple(flags) == (False, False, False, False, False, False)
    with pytest.raises(DBAPIError), world.reader.connect() as connection:
        connection.execute(text(f"SET ROLE {OUTSIDER}"))


def test_the_manager_like_login_cannot_read_the_reference_content(world: World, test_database: TestDatabase) -> None:
    engine = outsider_engine(world, test_database)
    try:
        with engine.connect() as connection:  # may see only that a row exists and its random version
            assert connection.execute(text("SELECT job_id, evidence_version FROM simulation_references")).all()
        for column in ("expected_digest", "expected_outcome", "seed_value", "algorithm_version"):
            with pytest.raises(DBAPIError), engine.connect() as connection:
                connection.execute(text(f"SELECT {column} FROM simulation_references"))
        with pytest.raises(DBAPIError), engine.connect() as connection:
            connection.execute(text("SELECT outcome FROM signed_results"))
    finally:
        engine.dispose()


# --- verdicts -------------------------------------------------------------------------------------------------------


def test_a_match_is_a_verdict_with_the_attested_version_and_the_landed_rule_revision(world: World) -> None:
    result = provider(world).verdict(world.subject)
    assert type(result) is ProtectedVerdict
    assert (result.subject, result.comparison, result.expected_category) == (world.subject, Comparison.MATCH, None)
    assert result.rule_revision == COMPARISON_RULE_REVISION == "c04a-1"
    with world.owner.connect() as connection:
        stored = connection.execute(text("SELECT evidence_version FROM simulation_references")).scalar()
    assert type(stored) is UUID and result.evidence._value == stored  # the version is the stored one, not made up


@pytest.mark.parametrize(
    ("changes", "category"),
    [
        ({"expected_outcome": "FAILED", "expected_reason": "WORKER_FAULT"}, ReputationCategory.WORKER_FAULT),
        ({"expected_outcome": "FAILED", "expected_reason": "JOB_FAULT"}, ReputationCategory.NONE),
    ],
)
def test_a_mismatch_carries_only_the_category_of_the_reference(world: World, changes: dict, category) -> None:
    with world.owner.begin() as connection:
        subject = _insert_case(connection, **changes)
    result = provider(world).verdict(subject)
    assert type(result) is ProtectedVerdict and result.comparison is Comparison.MISMATCH
    assert result.expected_category is category
    assert_nothing_protected(result)


@pytest.mark.parametrize(
    ("changes", "refusal"),
    [
        ({"reference": False}, Refusal.REFERENCE_UNAVAILABLE),
        ({"receipt": False}, Refusal.EVIDENCE_UNAVAILABLE),
        ({"algorithm": "demo-v2"}, Refusal.REFERENCE_UNSUPPORTED),
        ({"expected_digest": "not-a-digest"}, Refusal.REFERENCE_UNSUPPORTED),
        ({"outcome": "SUCCESS", "reason": "WORKER_FAULT"}, Refusal.EVIDENCE_UNAVAILABLE),
        ({"status": "RESOLVED"}, Refusal.SUBJECT_NOT_ELIGIBLE),
    ],
)
def test_missing_unsupported_or_closed_evidence_is_refused_with_the_settled_code(world, changes, refusal) -> None:
    with world.owner.begin() as connection:
        if changes.get("expected_digest") == "not-a-digest":
            connection.execute(text("ALTER TABLE simulation_references ALTER expected_digest TYPE text"))
        subject = _insert_case(connection, **changes)
    result = provider(world).verdict(subject)
    assert type(result) is Refused and result.reason is refusal and result.subject == subject


def test_an_unknown_dispute_is_not_eligible(world: World) -> None:
    unknown = DisputeSubject(dispute_id=uuid4(), job_id=world.subject.job_id, result_id=world.subject.result_id)
    result = provider(world).verdict(unknown)
    assert type(result) is Refused and result.reason is Refusal.SUBJECT_NOT_ELIGIBLE


@pytest.mark.parametrize("field", ["job_id", "result_id"])
def test_a_wrong_subject_is_an_identity_mismatch_and_no_verdict(world: World, field: str) -> None:
    other = {
        "dispute_id": world.subject.dispute_id,
        "job_id": world.subject.job_id,
        "result_id": world.subject.result_id,
    }
    other[field] = uuid4()
    result = provider(world).verdict(DisputeSubject(**other))
    assert type(result) is Refused and result.reason is Refusal.IDENTITY_MISMATCH


def test_a_receipt_of_another_job_is_an_identity_mismatch(world: World) -> None:
    with world.owner.begin() as connection:
        connection.execute(text("ALTER TABLE signed_results DISABLE TRIGGER test_only_rcpt"))
        connection.execute(text("UPDATE signed_results SET job_id = gen_random_uuid()"))
    result = provider(world).verdict(world.subject)
    assert type(result) is Refused and result.reason is Refusal.IDENTITY_MISMATCH


def test_a_null_or_unusable_version_is_unsupported_and_never_made_up(world: World) -> None:
    with world.owner.begin() as connection:
        connection.execute(text("ALTER TABLE simulation_references ALTER evidence_version DROP NOT NULL"))
        connection.execute(text("ALTER TABLE simulation_references DISABLE TRIGGER test_only_ref"))
        connection.execute(text("UPDATE simulation_references SET evidence_version = NULL"))
    result = provider(world).verdict(world.subject)
    assert type(result) is Refused and result.reason is Refusal.REFERENCE_UNSUPPORTED


# --- one statement, one snapshot, no locks --------------------------------------------------------------------------


def test_every_read_is_one_statement_and_none_names_the_seed(world: World) -> None:
    provider(world).verdict(world.subject)
    selects = [s for s in world.statements if s.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 2  # the read, and the confirmation of the version, each a single statement
    assert all(
        " public.disputes " in f" {s} "
        and "JOIN public.signed_results" in s
        and "JOIN public.simulation_references" in s
        for s in selects
    )
    assert not any("seed_value" in s for s in world.statements)
    assert not [
        s for s in world.statements if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "SET", "LOCK"))
    ]


def test_the_provider_takes_no_lock_and_is_not_blocked_by_a_resolver_holding_them(world: World) -> None:
    holder = world.owner.connect()
    try:
        holder.execute(text("SELECT 1 FROM disputes FOR UPDATE"))
        holder.execute(text("SELECT 1 FROM simulation_references FOR UPDATE"))
        holder.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('gpm:dispute-evidence:' || :j, 0))"),
            {"j": str(world.subject.job_id)},
        )
        result: list[object] = []
        thread = threading.Thread(target=lambda: result.append(provider(world).verdict(world.subject)))
        thread.start()
        thread.join(timeout=10)  # lock_timeout of the reader is 2s: a blocked read would have been refused instead
        assert not thread.is_alive()
        assert type(result[0]) is ProtectedVerdict
    finally:
        holder.rollback()
        holder.close()
    with world.owner.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a USING (pid) "
                    "WHERE a.usename = :r AND l.granted AND l.locktype <> 'virtualxid'"
                ),
                {"r": READER},
            ).scalar()
            == 0
        )


# --- evidence changing between the comparison and the confirmation --------------------------------------------------


def mutate_between(world: World, sql: str) -> ProtectedReferenceProvider:
    """A provider whose second connection (the confirmation) is opened only after ``sql`` committed as the owner."""
    calls: list[int] = []

    def connect():
        calls.append(1)
        if len(calls) == 2:
            with world.owner.begin() as connection:
                connection.execute(text(sql), {"j": world.subject.job_id})
        return world.reader.connect()

    return ProtectedReferenceProvider(connect, **SINGLE_VERSION)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE simulation_references SET expected_digest = 'sha256:' || repeat('a', 64) WHERE job_id = :j",
        "UPDATE signed_results SET outcome = 'FAILED', failure_reason = 'WORKER_FAULT' WHERE job_id = :j",
        "DELETE FROM simulation_references WHERE job_id = :j",
        (
            "WITH d AS (DELETE FROM simulation_references WHERE job_id = :j RETURNING job_id, seed_value, "
            "algorithm_version, expected_outcome, expected_failure_reason, expected_digest) INSERT INTO "
            "simulation_references (job_id, seed_value, algorithm_version, expected_outcome, expected_failure_reason, "
            "expected_digest) SELECT job_id, seed_value, algorithm_version, expected_outcome, expected_failure_reason, "
            "expected_digest FROM d"
        ),
        "UPDATE disputes SET status = 'RESOLVED' WHERE job_id = :j",
    ],
    ids=[
        "reference-changed",
        "receipt-changed",
        "reference-deleted",
        "reference-replaced-same-content",
        "resolved-first",
    ],
)
def test_evidence_that_changes_between_the_comparison_and_the_confirmation_gets_no_verdict(world, sql) -> None:
    result = mutate_between(world, sql).verdict(world.subject)
    assert type(result) is Refused and result.reason is Refusal.EVIDENCE_UNAVAILABLE


def test_the_version_is_new_after_every_change_and_never_repeats(world: World) -> None:
    seen = []
    for index in range(3):
        with world.owner.begin() as connection:
            if index:
                connection.execute(text("UPDATE simulation_references SET expected_digest = expected_digest"))
            seen.append(connection.execute(text("SELECT evidence_version FROM simulation_references")).scalar())
    assert len(set(seen)) == 3


# --- redaction and source failures ----------------------------------------------------------------------------------


def test_a_denied_reader_is_capability_unavailable_and_nothing_of_the_error_leaves(world, caplog) -> None:
    with world.owner.begin() as connection:
        connection.execute(text(f"REVOKE SELECT (expected_digest) ON simulation_references FROM {GROUP}"))
    caplog.set_level(logging.DEBUG)
    result = provider(world).verdict(world.subject)
    assert type(result) is Refused and result.reason is Refusal.CAPABILITY_UNAVAILABLE
    assert_nothing_protected(result)
    rendered = f"{result!r} {result} {caplog.text}"
    assert "expected_digest" not in rendered and "permission" not in rendered and not caplog.records


def test_an_unreachable_source_is_capability_unavailable_without_its_error(world, caplog) -> None:
    secret_text = f"connection to {EXPECTED_DIGEST} seed_value {SEED} failed"

    def broken():
        raise OSError(secret_text)

    caplog.set_level(logging.DEBUG)
    result = ProtectedReferenceProvider(broken, **SINGLE_VERSION).verdict(world.subject)
    assert type(result) is Refused and result.reason is Refusal.CAPABILITY_UNAVAILABLE
    assert_nothing_protected(result)
    assert not caplog.records and secret_text not in caplog.text


def test_a_stopped_reader_login_is_capability_unavailable(world: World) -> None:
    with world.owner.begin() as connection:
        connection.execute(text(f"ALTER ROLE {READER} NOLOGIN"))
    world.reader.dispose()
    result = provider(world).verdict(world.subject)
    assert type(result) is Refused and result.reason is Refusal.CAPABILITY_UNAVAILABLE


def test_nothing_protected_is_in_a_verdict_its_repr_the_provider_or_the_log(world: World, caplog) -> None:
    with world.owner.begin() as connection:
        mismatch = _insert_case(
            connection, expected_outcome="FAILED", expected_reason="WORKER_FAULT", expected_digest=EXPECTED_DIGEST
        )
    caplog.set_level(logging.DEBUG)
    reader = provider(world)
    for subject in (world.subject, mismatch):
        verdict = reader.verdict(subject)
        assert type(verdict) is ProtectedVerdict
        assert_nothing_protected(verdict, verdict.evidence, reader)
        assert str(verdict.evidence._value) not in f"{verdict!r}{verdict}"
        with pytest.raises(TypeError):
            import pickle

            pickle.dumps(reader)
    assert not caplog.records and not [s for s in PROTECTED if s in caplog.text]


# --- D2 option (b): the pair (reference version, receipt version), behind the receipt_version seam -------------------
# TEST-ONLY schema again: ``signed_results.evidence_version`` here is a plain column of the fixture, not the real one.
# The default ``world`` does NOT grant it to the reader; ``pair_world`` adds exactly that one column grant.

PAIR_RECEIPT_COLUMNS = RECEIPT_COLUMNS | {"evidence_version"}


@pytest.fixture
def pair_world(world: World) -> World:
    with world.owner.begin() as connection:
        connection.execute(text(f"GRANT SELECT (evidence_version) ON signed_results TO {GROUP}"))
        connection.execute(text(f"GRANT SELECT (evidence_version) ON signed_results TO {OUTSIDER}"))
    return world


def pair_provider(world: World) -> ProtectedReferenceProvider:
    return ProtectedReferenceProvider(world.reader.connect, receipt_version=True)


def stored_pair(world: World) -> tuple[UUID, UUID]:
    with world.owner.connect() as connection:
        reference = connection.execute(text("SELECT evidence_version FROM simulation_references")).scalar()
        receipt = connection.execute(text("SELECT evidence_version FROM signed_results")).scalar()
    return reference, receipt


def test_the_pair_statement_adds_exactly_the_receipt_version_and_never_the_seed() -> None:
    plain, pair = str(SNAPSHOT_SQL), str(SNAPSHOT_PAIR_SQL)
    assert "seed_value" not in pair and "*" not in pair
    assert "s.evidence_version" not in plain  # the default statement never names the receipt column
    assert pair.replace(", s.evidence_version", "") == plain  # the pair form is the same statement plus that one column


def test_the_pair_reader_may_select_exactly_the_receipt_columns_plus_the_receipt_version(pair_world: World) -> None:
    with pair_world.owner.connect() as connection:
        granted = {
            column
            for column in ("result_id", "job_id", "outcome", "failure_reason", "result_digest", "payload_jcs_raw")
            + ("evidence_version",)
            if connection.execute(
                text("SELECT has_column_privilege(:r, 'signed_results', :c, 'SELECT')"), {"r": READER, "c": column}
            ).scalar()
        }
    assert granted == PAIR_RECEIPT_COLUMNS
    with pytest.raises(DBAPIError), pair_world.reader.connect() as connection:
        connection.execute(text("SELECT payload_jcs_raw FROM signed_results"))


def test_a_manager_like_login_reads_the_receipt_version_and_no_receipt_content(
    pair_world: World, test_database: TestDatabase
) -> None:
    engine = outsider_engine(pair_world, test_database)
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT evidence_version FROM signed_results")).all()
        for column in ("outcome", "result_digest", "payload_jcs_raw", "failure_reason"):
            with pytest.raises(DBAPIError), engine.connect() as connection:
                connection.execute(text(f"SELECT {column} FROM signed_results"))
    finally:
        engine.dispose()


def test_a_pair_verdict_carries_the_stored_pair_and_not_the_reference_version_alone(pair_world: World) -> None:
    result = pair_provider(pair_world).verdict(pair_world.subject)
    reference, receipt = stored_pair(pair_world)
    assert type(result) is ProtectedVerdict and result.comparison is Comparison.MATCH
    assert result.evidence == EvidenceVersion(reference, receipt)
    assert result.evidence != EvidenceVersion(reference)  # the two forms never compare equal
    assert_nothing_protected(result, result.evidence)
    assert str(receipt) not in f"{result!r}{result}{result.evidence!r}"


def test_the_pair_read_is_two_single_statements_without_the_seed_and_without_writes(pair_world: World) -> None:
    pair_provider(pair_world).verdict(pair_world.subject)
    selects = [s for s in pair_world.statements if s.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 2 and all("s.evidence_version" in s for s in selects)
    assert not any("seed_value" in s for s in pair_world.statements)
    assert not [
        s for s in pair_world.statements if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "SET", "LOCK"))
    ]


def mutate_between_pair(world: World, sql: str) -> ProtectedReferenceProvider:
    """Like ``mutate_between`` for the pair form: ``sql`` commits as the owner before the confirmation connection."""
    calls: list[int] = []

    def connect():
        calls.append(1)
        if len(calls) == 2:
            with world.owner.begin() as connection:
                connection.execute(text("ALTER TABLE signed_results DISABLE TRIGGER test_only_rcpt"))
                connection.execute(text(sql), {"j": world.subject.job_id})
        return world.reader.connect()

    return ProtectedReferenceProvider(connect, receipt_version=True)


RECEIPT_ONLY_CHANGES = [
    "UPDATE signed_results SET evidence_version = gen_random_uuid() WHERE job_id = :j",
    (
        "WITH d AS (DELETE FROM signed_results WHERE job_id = :j RETURNING result_id, job_id, outcome, failure_reason, "
        "result_digest) INSERT INTO signed_results (result_id, job_id, outcome, failure_reason, result_digest) "
        "SELECT result_id, job_id, outcome, failure_reason, result_digest FROM d"
    ),
]


@pytest.mark.parametrize("sql", RECEIPT_ONLY_CHANGES, ids=["receipt-version-rotated", "receipt-deleted-and-reinserted"])
def test_a_receipt_version_that_changes_between_the_comparison_and_the_confirmation_gets_no_verdict(
    pair_world: World, sql: str
) -> None:
    result = mutate_between_pair(pair_world, sql).verdict(pair_world.subject)
    assert type(result) is Refused and result.reason is Refusal.EVIDENCE_UNAVAILABLE
    with pair_world.owner.connect() as connection:  # the reference version did not move: only the receipt one did
        assert connection.execute(text("SELECT count(*) FROM simulation_references")).scalar() == 1


def test_a_reference_version_that_changes_between_the_comparison_and_the_confirmation_gets_no_verdict(
    pair_world: World,
) -> None:
    sql = "UPDATE simulation_references SET evidence_version = gen_random_uuid() WHERE job_id = :j"
    result = mutate_between_pair(pair_world, sql).verdict(pair_world.subject)
    assert type(result) is Refused and result.reason is Refusal.EVIDENCE_UNAVAILABLE


@pytest.mark.parametrize("sql", RECEIPT_ONLY_CHANGES, ids=["receipt-version-rotated", "receipt-deleted-and-reinserted"])
def test_without_the_seam_a_receipt_only_change_is_not_seen_which_is_why_the_pair_form_exists(
    world: World, sql: str
) -> None:
    calls: list[int] = []

    def connect():
        calls.append(1)
        if len(calls) == 2:
            with world.owner.begin() as connection:
                connection.execute(text("ALTER TABLE signed_results DISABLE TRIGGER test_only_rcpt"))
                connection.execute(text(sql), {"j": world.subject.job_id})
        return world.reader.connect()

    result = ProtectedReferenceProvider(connect, **SINGLE_VERSION).verdict(world.subject)  # the reference version alone
    assert type(result) is ProtectedVerdict  # documents the gap of the single-version form; not a recommended mode


def test_a_null_receipt_version_is_unsupported_and_never_made_up(pair_world: World) -> None:
    with pair_world.owner.begin() as connection:
        connection.execute(text("ALTER TABLE signed_results ALTER evidence_version DROP NOT NULL"))
        connection.execute(text("UPDATE signed_results SET evidence_version = NULL"))
    result = pair_provider(pair_world).verdict(pair_world.subject)
    assert type(result) is Refused and result.reason is Refusal.REFERENCE_UNSUPPORTED


def test_the_pair_form_without_the_receipt_column_grant_is_capability_unavailable_and_leaks_nothing(
    world: World, caplog
) -> None:
    caplog.set_level(logging.DEBUG)  # ``world`` does not grant signed_results.evidence_version to the reader
    result = ProtectedReferenceProvider(world.reader.connect, receipt_version=True).verdict(world.subject)
    assert type(result) is Refused and result.reason is Refusal.CAPABILITY_UNAVAILABLE
    rendered = f"{result!r} {result} {caplog.text}"
    assert "evidence_version" not in rendered and "permission" not in rendered and not caplog.records


def test_the_seam_takes_a_real_bool_only(world: World) -> None:
    for wrong in (1, "yes", None):
        with pytest.raises(TypeError):
            ProtectedReferenceProvider(world.reader.connect, receipt_version=wrong)  # type: ignore[arg-type]


# --- schema qualification and search_path (DEC-P3-CCOMPARE-READER-G3-02, item 1) ------------------------------------
# The reader login of the future deployment pins search_path to pg_catalog; every table must then be named ``public.x``.

SHADOW_SCHEMA = "gpm_test_only_shadow"


def test_every_table_of_both_statements_is_schema_qualified() -> None:
    import re

    for statement in (SNAPSHOT_SQL, SNAPSHOT_PAIR_SQL):
        sql = str(statement)
        references = re.findall(r"\b(?:FROM|JOIN)\s+(\S+)", sql)
        assert len(references) == 3
        assert all(reference.startswith("public.") for reference in references)
        assert {reference.removeprefix("public.") for reference in references} == set(ALLOWED)


def test_the_single_version_form_is_documented_as_compatibility_only_and_the_pair_as_production() -> None:
    assert "COMPATIBILITY/TEST-ONLY" in (protected_reader.PostgresEvidenceSource.__doc__ or "")
    assert "Production contract" in (protected_reader.ProtectedReferenceProvider.__doc__ or "")
    assert protected_reader.ACQUISITIONS_PER_VERDICT == 2


def pin_search_path(world: World, value: str) -> None:
    with world.owner.begin() as connection:
        connection.execute(text(f"ALTER ROLE {READER} SET search_path = {value}"))
    world.reader.dispose()  # a new session picks up the role setting


@pytest.mark.parametrize("pair", [False, True], ids=["single-compat", "pair"])
def test_the_statement_works_for_a_login_whose_search_path_is_pg_catalog_only(pair_world: World, pair: bool) -> None:
    pin_search_path(pair_world, "pg_catalog")
    with pair_world.reader.connect() as connection:
        assert connection.execute(text("SHOW search_path")).scalar() == "pg_catalog"
        with pytest.raises(DBAPIError):  # control: an unqualified name does not resolve for this login
            connection.execute(text("SELECT count(*) FROM disputes"))
        connection.rollback()
    form = {"receipt_version": True} if pair else SINGLE_VERSION
    result = ProtectedReferenceProvider(pair_world.reader.connect, **form).verdict(pair_world.subject)
    assert type(result) is ProtectedVerdict and result.comparison is Comparison.MATCH
    reference, receipt = stored_pair(pair_world)
    assert result.evidence == (EvidenceVersion(reference, receipt) if pair else EvidenceVersion(reference))


@pytest.mark.parametrize("pair", [False, True], ids=["single-compat", "pair"])
def test_an_object_planted_in_another_schema_cannot_shadow_a_table(pair_world: World, pair: bool) -> None:
    subject = pair_world.subject
    with pair_world.owner.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {SHADOW_SCHEMA}"))
        for table, columns in ALLOWED.items():
            connection.execute(text(f"CREATE TABLE {SHADOW_SCHEMA}.{table} (LIKE public.{table} INCLUDING DEFAULTS)"))
            names = ", ".join(sorted(columns | ({"evidence_version"} if table == "signed_results" else set())))
            connection.execute(text(f"GRANT SELECT ({names}) ON {SHADOW_SCHEMA}.{table} TO {GROUP}"))
        connection.execute(text(f"GRANT USAGE ON SCHEMA {SHADOW_SCHEMA} TO {GROUP}"))
        # The planted Dispute has the same id but is not OPEN: if it won, the verdict would be SUBJECT_NOT_ELIGIBLE.
        connection.execute(
            text(
                f"INSERT INTO {SHADOW_SCHEMA}.disputes (id, job_id, signed_result_id, status) "
                "VALUES (:i, :j, :r, 'RESOLVED')"
            ),
            {"i": subject.dispute_id, "j": subject.job_id, "r": subject.result_id},
        )
    try:
        pin_search_path(pair_world, f"{SHADOW_SCHEMA}, public, pg_catalog")
        with pair_world.reader.connect() as connection:  # control: an unqualified name WOULD resolve to the plant
            assert connection.execute(text("SELECT status FROM disputes")).scalar() == "RESOLVED"
            connection.rollback()
        form = {"receipt_version": True} if pair else SINGLE_VERSION
        result = ProtectedReferenceProvider(pair_world.reader.connect, **form).verdict(subject)
        assert type(result) is ProtectedVerdict and result.comparison is Comparison.MATCH
    finally:
        with pair_world.owner.begin() as connection:
            connection.execute(text(f"DROP SCHEMA IF EXISTS {SHADOW_SCHEMA} CASCADE"))
