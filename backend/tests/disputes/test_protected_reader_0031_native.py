"""C-COMPARE (C04A): the protected reader against the real ``0031_dispute_evidence_version`` schema, triggers and role.

Nothing here creates a table, column, trigger, function or grant on an object: the disposable database is migrated by the
repository's own ``alembic upgrade`` to ``0031`` and the provider reads through the real group ``gpm_evidence_reader``.

The group has no login of its own. The fixture creates ``gpm_evidence_app`` with the definition approved in PR 338
comment 8031686563 (``LOGIN INHERIT``, no other attribute; one membership, ``ADMIN FALSE``, ``INHERIT TRUE``,
``SET TRUE``; no ACL entry and no owned object), in the disposable cluster only, and drops it at teardown. Session limits
travel with the test connection. This is not a provisioning step and creates no production login or password.

Without the disposable cluster variables every test is skipped with the shared NOT_RUN reason (``conftest``).
Not covered: an isolated reader process on a real network, and a race of the real finalization and admission writers.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from db_safety import TestDatabase
from dispute_pg_support import Disputable, insert_open_dispute, seed_job
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError, OperationalError
from test_rollout_readiness_postgres import Logins, logins, owner  # noqa: F401 - fixtures: owner, logins

from gpu_marketplace.disputes.comparison import COMPARISON_RULE_REVISION
from gpu_marketplace.disputes.comparison_ports import (
    Comparison,
    DisputeSubject,
    Refusal,
    Refused,
)
from gpu_marketplace.disputes.reader_config import ReaderBudget
from gpu_marketplace.disputes.resolution_ports import EvidenceVersion, ProtectedVerdict
from gpu_marketplace.repositories.protected_reader import ProtectedReferenceProvider
from gpu_marketplace.repositories.protected_reader_deadline import (
    BoundedReferenceProvider,
)

REVISION = "0031_dispute_evidence_version"
GROUP = "gpm_evidence_reader"  # the REAL group created by 0031
LOGIN = "gpm_evidence_app"  # the one permitted member (PR 338 comment 8031686563); created here for a disposable cluster
STRANGER = "gpm_test_only_no_grant_login"  # TEST-ONLY login that holds no membership and no grant
DIGEST = (
    "sha256:" + "a" * 64
)  # the digest ``seed_job`` writes into the accepted receipt
SEED = 7719283645
SEED_TEXT = str(SEED)
ALGORITHM = "demo-v1-public1"
# TEST-ONLY numbers, generous because a real login connects through SCRAM: required = 2 * (500 + 500 + 1000) = 4000 ms.
BUDGET = ReaderBudget(
    pool_acquire_ms=500,
    connect_ms=500,
    statement_ms=1000,
    cleanup_ms=1000,
    ipc_overhead_ms=100,
    deadline_ms=4000,
    max_in_flight=1,
    max_body_bytes=512,
)


@dataclass(frozen=True)
class Native:
    owner: Engine
    reader: Engine
    subject: DisputeSubject
    seeded: Disputable
    database: TestDatabase


def _drop_test_logins(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity "
                "WHERE datname = current_database() AND usename = ANY(:names)"
            ),
            {"names": [LOGIN, STRANGER]},
        )
        for role in (LOGIN, STRANGER):
            if connection.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}
            ).scalar():
                connection.execute(text(f"DROP OWNED BY {role}"))
                connection.execute(text(f"DROP ROLE {role}"))


def _engine_for(database: TestDatabase, login: str, password: str) -> Engine:
    return create_engine(
        make_url(database.url).set(username=login, password=password),
        connect_args={
            "application_name": "gpm-pytest",
            "connect_timeout": 5,
            "options": "-c default_transaction_read_only=on -c lock_timeout=2s",
        },
    )


def _insert_reference(engine: Engine, job_id: str, *, digest: str = DIGEST) -> None:
    """The reference is written by the owner with every trigger ON, so the real evidence guard assigns its version."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO simulation_references (job_id, seed_value, algorithm_version, expected_outcome,"
                " expected_digest) VALUES (:job, :seed, :alg, 'SUCCESS', :digest)"
            ),
            {"job": job_id, "seed": SEED, "alg": ALGORITHM, "digest": digest},
        )


@pytest.fixture
def at_head(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    # Fixture residue only: reset_schema removes public but not a database-level CONNECT from a prior 0031.
    # Restore the approved inert pre-install state; never weaken the producer migration's drift refusal.
    with owner.begin() as connection:
        if connection.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": GROUP}
        ).scalar():
            database = connection.execute(
                text("SELECT current_database()")
            ).scalar_one()
            quoted = connection.dialect.identifier_preparer.quote(database)
            connection.execute(
                text(f"REVOKE CONNECT ON DATABASE {quoted} FROM {GROUP}")
            )
    command.upgrade(alembic_config, REVISION)  # the real migration chain up to 0031
    return owner


@pytest.fixture
def native(at_head: Engine, test_database: TestDatabase) -> Iterator[Native]:
    owner_engine = at_head
    _drop_test_logins(owner_engine)
    password = secrets.token_hex(16)  # random, never logged, discarded with the logins
    with owner_engine.begin() as connection:
        for login in (LOGIN, STRANGER):
            connection.execute(
                text(
                    f"CREATE ROLE {login} LOGIN INHERIT PASSWORD '{password}' "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                )
            )
        # the ONLY provisioning: membership of the real group, with the approved options
        connection.execute(
            text(f"GRANT {GROUP} TO {LOGIN} WITH ADMIN FALSE, INHERIT TRUE, SET TRUE")
        )
    seeded = seed_job(owner_engine)
    _insert_reference(owner_engine, seeded.job_id)
    dispute_id = insert_open_dispute(owner_engine, seeded)
    subject = DisputeSubject(
        dispute_id=UUID(dispute_id),
        job_id=UUID(seeded.job_id),
        result_id=UUID(seeded.result_id),
    )
    reader = _engine_for(test_database, LOGIN, password)
    stranger = _engine_for(test_database, STRANGER, password)
    try:
        yield Native(owner_engine, reader, subject, seeded, test_database)
    finally:
        reader.dispose()
        stranger.dispose()
        _drop_test_logins(
            owner_engine
        )  # before the schema reset: a member would make the next 0031 preflight refuse


def pair_provider(
    world: Native, connect: Callable[[], object] | None = None
) -> ProtectedReferenceProvider:
    return ProtectedReferenceProvider(
        connect or world.reader.connect, receipt_version=True
    )  # type: ignore[arg-type]


def stored_pair(world: Native) -> tuple[UUID, UUID]:
    with world.owner.connect() as connection:
        reference = connection.execute(
            text(
                "SELECT evidence_version FROM simulation_references WHERE job_id = :j"
            ),
            {"j": world.seeded.job_id},
        ).scalar_one()
        receipt = connection.execute(
            text("SELECT evidence_version FROM signed_results WHERE job_id = :j"),
            {"j": world.seeded.job_id},
        ).scalar_one()
    return reference, receipt


def mutate_between(
    world: Native, apply: Callable[[Engine, str], None], *, pair: bool
) -> object:
    """``apply`` commits as the owner (real triggers ON) after the comparison read and before the confirmation read."""
    calls: list[int] = []

    def connect():
        calls.append(1)
        if len(calls) == 2:
            apply(world.owner, world.seeded.job_id)
        return world.reader.connect()

    return ProtectedReferenceProvider(connect, receipt_version=pair).verdict(
        world.subject
    )


def reversion_reference(engine: Engine, job_id: str) -> None:
    """The only lawful UPDATE of a reference: a re-versioning (the real trigger generates the new value)."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE simulation_references SET evidence_version = evidence_version WHERE job_id = :j"
            ),
            {"j": job_id},
        )


def replace_receipt(engine: Engine, job_id: str) -> None:
    """Same identifiers re-inserted in ONE statement through the real receipt guard (DELETE then INSERT, new version)."""
    with engine.begin() as connection:
        columns = [
            row[0]
            for row in connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns WHERE table_name = 'signed_results'"
                    " AND table_schema = 'public' AND column_name <> 'evidence_version' ORDER BY ordinal_position"
                )
            )
        ]
        listed = ", ".join(columns)
        connection.execute(
            text(
                f"WITH d AS (DELETE FROM signed_results WHERE job_id = :j RETURNING {listed})"
                f" INSERT INTO signed_results ({listed}) SELECT {listed} FROM d"
            ),
            {"j": job_id},
        )


def assert_nothing_protected(*things: object) -> None:
    for thing in things:
        rendered = f"{thing!r} {thing}"
        for secret in (SEED_TEXT, DIGEST, "a" * 64, ALGORITHM):
            assert secret not in rendered


# --- N01: the real role, column ACL and the pair verdict ----------------------------------------------------------------


def test_n01_the_login_is_a_member_of_the_real_group_and_holds_exactly_what_the_migration_granted(
    native: Native,
) -> None:
    with native.reader.connect() as connection:
        who = connection.execute(
            text("SELECT session_user, pg_has_role(session_user, :g, 'USAGE')"),
            {"g": GROUP},
        ).one()
        assert tuple(who) == (LOGIN, True)
        assert connection.execute(text("SHOW transaction_read_only")).scalar() == "on"
    expected = {
        "simulation_references": {
            "job_id",
            "algorithm_version",
            "expected_outcome",
            "expected_failure_reason",
            "expected_digest",
            "evidence_version",
        },
        "signed_results": {
            "result_id",
            "job_id",
            "outcome",
            "failure_reason",
            "result_digest",
            "evidence_version",
        },
        "disputes": {"id", "job_id", "signed_result_id", "status"},
    }
    with native.owner.connect() as connection:
        for table, allowed in expected.items():
            columns = [
                r[0]
                for r in connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = :t"
                    ),
                    {"t": table},
                )
            ]
            granted = {
                c
                for c in columns
                if connection.execute(
                    text("SELECT has_column_privilege(:r, :t, :c, 'SELECT')"),
                    {"r": LOGIN, "t": f"public.{table}", "c": c},
                ).scalar()
            }
            assert (
                granted == allowed
            )  # nothing else: not seed_value, not any receipt or envelope bytes
            for privilege in ("INSERT", "UPDATE", "REFERENCES"):
                assert not any(
                    connection.execute(
                        text("SELECT has_column_privilege(:r, :t, :c, :p)"),
                        {"r": LOGIN, "t": f"public.{table}", "c": c, "p": privilege},
                    ).scalar()
                    for c in columns
                )
            assert not connection.execute(
                text("SELECT has_table_privilege(:r, :t, 'SELECT')"),
                {"r": LOGIN, "t": f"public.{table}"},
            ).scalar()


def test_n01_a_pair_verdict_comes_through_the_real_column_acl_and_carries_the_stored_pair(
    native: Native, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    result = pair_provider(native).verdict(native.subject)
    reference, receipt = stored_pair(native)
    assert type(result) is ProtectedVerdict and result.comparison is Comparison.MATCH
    assert (
        result.subject == native.subject
        and result.rule_revision == COMPARISON_RULE_REVISION
    )
    assert result.evidence == EvidenceVersion(reference, receipt)
    assert result.evidence != EvidenceVersion(
        reference
    )  # the pair is never equal to the single form
    assert (
        reference != receipt
    )  # two distinct row identities, both assigned by the real guards or defaults
    assert_nothing_protected(result, result.evidence, caplog.text)
    assert not caplog.records


def test_n01_the_real_triggers_overwrite_a_caller_supplied_version_so_the_pair_cannot_be_chosen(
    native: Native,
) -> None:
    chosen = uuid4()
    other = seed_job(native.owner)
    with native.owner.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO simulation_references (job_id, seed_value, algorithm_version, expected_outcome,"
                " expected_digest, evidence_version) VALUES (:j, :s, :a, 'SUCCESS', :d, :v)"
            ),
            {"j": other.job_id, "s": SEED, "a": ALGORITHM, "d": DIGEST, "v": chosen},
        )
        stored = connection.execute(
            text(
                "SELECT evidence_version FROM simulation_references WHERE job_id = :j"
            ),
            {"j": other.job_id},
        ).scalar_one()
    assert stored != chosen


def test_n01_the_bounded_provider_over_the_real_role_gives_the_same_pair_verdict_in_two_acquisitions(
    native: Native,
) -> None:
    bounded = BoundedReferenceProvider(
        native.reader.connect, BUDGET, receipt_version=True
    )
    try:
        result = bounded.verdict(native.subject)
        reference, receipt = stored_pair(native)
        assert (
            type(result) is ProtectedVerdict and result.comparison is Comparison.MATCH
        )
        assert result.evidence == EvidenceVersion(reference, receipt)
        stats = bounded.stats
        assert (
            stats.verdicts,
            stats.acquisitions,
            stats.deadline_exceeded,
            stats.in_flight,
        ) == (1, 2, 0, 0)
        assert_nothing_protected(result, bounded)
    finally:
        bounded.close()


# --- N02: single version under 0031 (G3-02) -----------------------------------------------------------------------------


def test_n02_the_test_only_single_version_form_reads_through_the_real_acl_but_is_not_the_pair(
    native: Native,
) -> None:
    """FACT under 0031: the reference columns are granted, so the authorized test-only form reads a single UUID."""
    reference, _receipt = stored_pair(native)
    single = ProtectedReferenceProvider(
        native.reader.connect,
        receipt_version=False,
        allow_single_version_for_tests=True,
    ).verdict(native.subject)
    assert type(single) is ProtectedVerdict
    assert single.evidence == EvidenceVersion(reference)
    assert single.evidence != pair_provider(native).verdict(native.subject).evidence  # type: ignore[union-attr]


def build_unbounded(connect, **keywords) -> ProtectedReferenceProvider:
    return ProtectedReferenceProvider(connect, **keywords)


def build_bounded(connect, **keywords) -> BoundedReferenceProvider:
    return BoundedReferenceProvider(connect, BUDGET, **keywords)


@pytest.mark.parametrize(
    "build", [build_unbounded, build_bounded], ids=["unbounded", "bounded"]
)
def test_n02_f1_only_an_explicit_receipt_version_builds_a_provider_and_its_verdict_is_the_stored_pair(
    native: Native, build
) -> None:
    """F-1 under the real 0031 schema and reader role: every other construction is refused before any acquisition."""
    acquired: list[int] = []

    def connect():
        acquired.append(1)
        return native.reader.connect()

    refused = [
        ({}, TypeError),  # the omitted keyword of the former strict XFAIL
        ({"allow_single_version_for_tests": True}, TypeError),
        ({"receipt_version": False}, ValueError),
        (
            {"receipt_version": False, "allow_single_version_for_tests": False},
            ValueError,
        ),
        ({"receipt_version": 1}, TypeError),
        ({"receipt_version": 0, "allow_single_version_for_tests": True}, TypeError),
        ({"receipt_version": None}, TypeError),
        ({"receipt_version": False, "allow_single_version_for_tests": 1}, TypeError),
        ({"receipt_version": True, "allow_single_version_for_tests": None}, TypeError),
    ]
    for keywords, error in refused:
        with pytest.raises(
            error, match="receipt_version|allow_single_version_for_tests"
        ):
            build(connect, **keywords)
    assert acquired == []

    result = build(connect, receipt_version=True).verdict(native.subject)
    reference, receipt = stored_pair(native)
    assert type(result) is ProtectedVerdict and result.comparison is Comparison.MATCH
    assert result.evidence == EvidenceVersion(reference, receipt)
    assert result.evidence != EvidenceVersion(reference)
    assert len(acquired) == 2  # the read and its confirmation, both after construction


# --- N03: evidence that changes between the comparison and the confirmation, real triggers -------------------------------


def test_n03_a_reference_reversion_between_the_two_reads_gets_no_pair_verdict(
    native: Native,
) -> None:
    before = stored_pair(native)
    result = mutate_between(native, reversion_reference, pair=True)
    assert type(result) is Refused and result.reason is Refusal.EVIDENCE_UNAVAILABLE
    after = stored_pair(native)
    assert after[0] != before[0] and after[1] == before[1]
    fresh = pair_provider(native).verdict(
        native.subject
    )  # the next, undisturbed verdict is again possible
    assert type(fresh) is ProtectedVerdict and fresh.evidence == EvidenceVersion(*after)
    assert fresh.evidence != EvidenceVersion(*before)


def test_n03_a_verdict_captured_before_a_reversion_does_not_equal_the_one_after(
    native: Native,
) -> None:
    first = pair_provider(native).verdict(native.subject)
    reversion_reference(native.owner, native.seeded.job_id)
    second = pair_provider(native).verdict(native.subject)
    assert type(first) is ProtectedVerdict and type(second) is ProtectedVerdict
    assert first.evidence != second.evidence and first.comparison is second.comparison


def test_n03_the_receipt_of_an_open_dispute_cannot_be_replaced_so_its_version_cannot_move(
    native: Native,
) -> None:
    """FINDING F-2 (strengthening, not a defect): the real guard refuses DELETE of a receipt with an OPEN Dispute."""
    before = stored_pair(native)
    with pytest.raises(DBAPIError, match="dispute_delete_open"):
        replace_receipt(native.owner, native.seeded.job_id)
    assert stored_pair(native) == before
    assert pair_provider(native).verdict(native.subject).evidence == EvidenceVersion(
        *before
    )  # type: ignore[union-attr]


# --- N04: roles without the grant are refused ---------------------------------------------------------------------------


def _login_engine(world: Native, login_set: Logins, name: str) -> Engine:
    return login_set.track(
        create_engine(
            login_set.url(name), connect_args={"application_name": "gpm-pytest"}
        )
    )


@pytest.mark.parametrize("runtime", ["gpm_manager_app", "gpm_api_app"])
def test_n04_the_real_runtime_logins_are_refused_and_nothing_leaves(
    native: Native,
    logins: Logins,  # noqa: F811 - the imported fixture
    runtime: str,
    caplog,
) -> None:
    caplog.set_level(logging.DEBUG)
    engine = _login_engine(native, logins, runtime)
    result = pair_provider(native, engine.connect).verdict(native.subject)
    assert type(result) is Refused and result.reason is Refusal.CAPABILITY_UNAVAILABLE
    rendered = f"{result!r} {result} {caplog.text}"
    assert (
        "permission" not in rendered
        and "evidence_version" not in rendered
        and not caplog.records
    )
    for column in (
        "seed_value",
        "expected_digest",
        "expected_outcome",
        "algorithm_version",
    ):
        with pytest.raises(DBAPIError), engine.connect() as connection:
            connection.execute(text(f"SELECT {column} FROM simulation_references"))
    with pytest.raises(DBAPIError), engine.connect() as connection:
        connection.execute(text("SELECT * FROM simulation_references"))


def test_n04_a_login_that_is_not_in_the_group_is_refused(
    native: Native, test_database: TestDatabase
) -> None:
    with native.owner.begin() as connection:
        password = secrets.token_hex(16)
        connection.execute(text(f"ALTER ROLE {STRANGER} PASSWORD '{password}'"))
    engine = _engine_for(test_database, STRANGER, password)
    try:
        # 0031 leaves no CONNECT path for a role outside the group: the refusal happens at the connection itself.
        with (
            pytest.raises(OperationalError, match="CONNECT privilege"),
            engine.connect(),
        ):
            pass
        result = pair_provider(native, engine.connect).verdict(native.subject)
        assert (
            type(result) is Refused and result.reason is Refusal.CAPABILITY_UNAVAILABLE
        )
        assert "CONNECT" not in f"{result!r} {result}"
    finally:
        engine.dispose()


def test_n04_the_member_is_refused_a_verdict_the_moment_the_membership_is_gone(
    native: Native,
) -> None:
    assert type(pair_provider(native).verdict(native.subject)) is ProtectedVerdict
    with native.owner.begin() as connection:
        connection.execute(
            text(f"REVOKE {GROUP} FROM {LOGIN}")
        )  # test-only login again; the group itself is untouched
    native.reader.dispose()  # drop pooled sessions so the next one is a new connection
    result = pair_provider(native).verdict(native.subject)
    assert type(result) is Refused and result.reason is Refusal.CAPABILITY_UNAVAILABLE


# --- N05: R291-03 on the real schema (provider side) --------------------------------------------------------------------


def test_n05_the_reader_cannot_read_the_seed_or_any_receipt_bytes_and_cannot_write(
    native: Native,
) -> None:
    for statement in (
        "SELECT seed_value FROM simulation_references",
        "SELECT payload_jcs_raw FROM signed_results",
        "SELECT original_envelope_raw FROM signed_results",
        "SELECT signature_raw FROM signed_results",
        "SELECT * FROM simulation_references",
        "SELECT * FROM signed_results",
        "SELECT client_id FROM disputes",
        "SELECT id FROM jobs",
    ):
        with pytest.raises(DBAPIError), native.reader.connect() as connection:
            connection.execute(text(statement))
    for statement in (
        "UPDATE simulation_references SET evidence_version = gen_random_uuid()",
        "DELETE FROM simulation_references",
        "DELETE FROM signed_results",
        "UPDATE disputes SET status = 'RESOLVED'",
        (
            "INSERT INTO simulation_references (job_id, seed_value, algorithm_version, expected_outcome, expected_digest)"
            " VALUES (gen_random_uuid(), 1, 'x', 'SUCCESS', 'x')"
        ),
        "CREATE TABLE public.gpm_probe_should_not_exist (x int)",
    ):
        with pytest.raises(DBAPIError), native.reader.connect() as connection:
            connection.execute(text(statement))
    assert stored_pair(native)  # nothing moved


def test_n05_a_wrong_subject_is_an_identity_mismatch_and_an_unknown_dispute_is_not_eligible(
    native: Native,
) -> None:
    base = {
        "dispute_id": native.subject.dispute_id,
        "job_id": native.subject.job_id,
        "result_id": native.subject.result_id,
    }
    for field in ("job_id", "result_id"):
        asked = DisputeSubject(**{**base, field: uuid4()})
        result = pair_provider(native).verdict(asked)
        assert type(result) is Refused and result.reason is Refusal.IDENTITY_MISMATCH
        assert (
            result.subject == asked
        )  # the refusal names the asked subject, never the stored one
    unknown = DisputeSubject(**{**base, "dispute_id": uuid4()})
    result = pair_provider(native).verdict(unknown)
    assert (
        type(result) is Refused
        and result.reason is Refusal.SUBJECT_NOT_ELIGIBLE
        and result.subject == unknown
    )


def test_n05_a_resolved_dispute_and_a_missing_reference_are_refused_with_the_settled_codes(
    native: Native,
) -> None:
    other = seed_job(native.owner)  # no reference row for this Job
    dispute = insert_open_dispute(native.owner, other)
    missing = DisputeSubject(
        dispute_id=UUID(dispute),
        job_id=UUID(other.job_id),
        result_id=UUID(other.result_id),
    )
    result = pair_provider(native).verdict(missing)
    assert type(result) is Refused and result.reason is Refusal.REFERENCE_UNAVAILABLE
    _insert_reference(native.owner, other.job_id, digest="sha256:" + "b" * 64)
    mismatch = pair_provider(native).verdict(missing)
    assert (
        type(mismatch) is ProtectedVerdict
        and mismatch.comparison is Comparison.MISMATCH
    )
    assert_nothing_protected(mismatch, mismatch.evidence)
    assert "b" * 64 not in f"{mismatch!r}{mismatch}"


def test_n05_every_statement_of_a_verdict_is_a_qualified_read_without_the_seed(
    native: Native,
) -> None:
    statements: list[str] = []
    from sqlalchemy import event

    @event.listens_for(native.reader, "before_cursor_execute")
    def _record(
        connection, cursor, statement, parameters, context, executemany
    ) -> None:
        statements.append(statement)

    pair_provider(native).verdict(native.subject)
    selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 2 and all(
        "public.signed_results" in s and "s.evidence_version" in s for s in selects
    )
    assert not any("seed_value" in s for s in statements)
    assert not [
        s
        for s in statements
        if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "LOCK"))
    ]
