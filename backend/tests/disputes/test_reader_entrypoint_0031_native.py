"""The reader entrypoint on the real 0031 schema, and R291-03 through the real resolver.

The service is called in process over ASGI (no socket, TLS or deployed process). The reader connects as
``gpm_evidence_app``, provisioned by the fixtures of ``test_protected_reader_0031_native.py``; the resolver runs as
``gpm_manager_app`` behind the real rollout inspection. The owner writes fixtures and injects the controlled changes.

Not covered: a race of the real finalization and admission writers, a real network and production parameters.
"""

# ruff: noqa: F811 - imported pytest fixtures are named by test parameters

from __future__ import annotations

import asyncio
import secrets
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker
from test_dispute_resolution_postgres import snapshot
from test_protected_reader_0031_native import (  # noqa: F401 - fixtures form the real migration/login chain
    ALGORITHM,
    BUDGET,
    DIGEST,
    GROUP,
    LOGIN,
    SEED_TEXT,
    Native,
    at_head,
    build_bounded,
    build_unbounded,
    logins,
    native,
    owner,
    replace_receipt,
    reversion_reference,
    stored_pair,
)
from test_rollout_readiness_postgres import BUDGETS, script  # noqa: F401 - fixtures

from gpu_marketplace.disputes import reader_entrypoint, reader_wire
from gpu_marketplace.disputes.comparison_ports import DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.reader_client import (
    HttpProtectedVerdictClient,
    ReaderHttpResponse,
)
from gpu_marketplace.disputes.reader_service import ROUTE, UNIFORM_BODY
from gpu_marketplace.disputes.resolution_ports import (
    EvidenceVersion,
    ProtectedVerdict,
    Resolution,
    ResolutionState,
)
from gpu_marketplace.repositories.dispute_resolution import PostgresDisputeResolution
from gpu_marketplace.repositories.phase2_readiness import (
    PostgresPhase2ReadinessOperation,
)


@pytest.fixture(scope="module")
def entrypoint():
    return reader_entrypoint


def real_gate(logins, script) -> PostgresPhase2ReadinessOperation:
    return PostgresPhase2ReadinessOperation(logins.engine(), script, BUDGETS)


@contextmanager
def reader_connection(world: Native, identities: list | None = None):
    with world.reader.connect() as connection:
        # This is the test-only member's own connection, never an owner/superuser connection.
        connection.execute(text(f"SET LOCAL ROLE {GROUP}"))
        who = connection.execute(
            text(
                "SELECT session_user, current_user, r.rolsuper, r.rolbypassrls, "
                "current_setting('transaction_read_only') FROM pg_roles r WHERE rolname = current_user"
            )
        ).one()
        assert tuple(who) == (LOGIN, GROUP, False, False, "on")
        if identities is not None:
            identities.append(tuple(who))
        yield connection


@contextmanager
def app_for(entrypoint, world: Native, connect: Callable | None = None):
    token = secrets.token_hex(32)  # disposable authentication secret; never printed
    app = entrypoint.main(
        lambda: entrypoint.TrustedReaderInputs(
            connect=connect or (lambda: reader_connection(world)),
            budget_values=asdict(BUDGET),
            secret=token,
            other_secrets=(),
        )
    )
    try:
        yield app, token
    finally:
        app.shutdown()


async def post(app, token: str, subject: DisputeSubject):
    sent = []
    body = reader_wire.encode_request(subject)

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    await app(
        {
            "type": "http",
            "method": "POST",
            "path": ROUTE,
            "query_string": b"",
            "headers": [
                (b"authorization", f"Bearer {token}".encode()),
                (b"content-type", b"application/json"),
            ],
        },
        receive,
        send,
    )
    return sent[0]["status"], sent[1]["body"]


def answer(app, token, subject):
    status, body = asyncio.run(post(app, token, subject))
    assert status == 200
    result = reader_wire.parse_response(body, subject)
    assert result is not None
    # The wire carries only a verdict/refusal, subject, pair and rule revision, never the protected fields.
    for protected in (SEED_TEXT, DIGEST, ALGORITHM, "a" * 64, token):
        assert protected not in body.decode()
    return result


def test_entrypoint_native_pair_effective_role_and_verdict_only_ipc(
    entrypoint, native, caplog
):
    identities = []
    with app_for(entrypoint, native, lambda: reader_connection(native, identities)) as (
        app,
        token,
    ):
        result = answer(app, token, native.subject)
    assert type(result) is ProtectedVerdict
    assert result.evidence == EvidenceVersion(*stored_pair(native))
    assert len(identities) == 2
    assert not caplog.records


@pytest.mark.parametrize("which", ["job_id", "result_id", "dispute_id"])
def test_entrypoint_r29103_subject_refusals_are_bound_and_redacted(
    entrypoint, native, which
):
    values = {
        "dispute_id": native.subject.dispute_id,
        "job_id": native.subject.job_id,
        "result_id": native.subject.result_id,
        which: uuid4(),
    }
    asked = DisputeSubject(**values)
    with app_for(entrypoint, native) as (app, token):
        result = answer(app, token, asked)
    assert type(result) is Refused and result.subject == asked
    assert result.reason is (
        Refusal.SUBJECT_NOT_ELIGIBLE
        if which == "dispute_id"
        else Refusal.IDENTITY_MISMATCH
    )


@pytest.mark.parametrize("change", ["reversion", "replacement", "deletion"])
@pytest.mark.parametrize("order", ["before_read", "between_reads"])
def test_entrypoint_real_reference_mutation_race_fails_closed(
    entrypoint, native, change, order
):
    before = stored_pair(native)
    comparison_done, committed = threading.Event(), threading.Event()
    errors = []

    def mutate():
        try:
            assert comparison_done.wait(10)
            if change == "reversion":
                reversion_reference(native.owner, native.seeded.job_id)
            else:
                with native.owner.begin() as connection:
                    if change == "replacement":
                        connection.execute(
                            text(
                                "WITH d AS (DELETE FROM simulation_references WHERE job_id = :j RETURNING "
                                "job_id,seed_value,algorithm_version,expected_outcome,expected_failure_reason,expected_digest) "
                                "INSERT INTO simulation_references "
                                "(job_id,seed_value,algorithm_version,expected_outcome,expected_failure_reason,expected_digest) "
                                "SELECT * FROM d"
                            ),
                            {"j": native.seeded.job_id},
                        )
                    else:
                        connection.execute(
                            text("DELETE FROM simulation_references WHERE job_id = :j"),
                            {"j": native.seeded.job_id},
                        )
        except Exception as error:  # noqa: BLE001 - redact writer diagnostics
            errors.append(
                type(error).__name__
            )  # no DB diagnostic or values in the failure output
        finally:
            committed.set()

    worker = threading.Thread(target=mutate)
    worker.start()
    calls = 0

    @contextmanager
    def connect():
        nonlocal calls
        calls += 1
        if calls == (1 if order == "before_read" else 2):
            comparison_done.set()
            assert committed.wait(10)
        with reader_connection(native) as connection:
            yield connection

    try:
        with app_for(entrypoint, native, connect) as (app, token):
            result = answer(app, token, native.subject)
        assert not errors
        if order == "between_reads":
            assert (
                type(result) is Refused
                and result.reason is Refusal.EVIDENCE_UNAVAILABLE
            )
        elif change == "deletion":
            assert (
                type(result) is Refused
                and result.reason is Refusal.REFERENCE_UNAVAILABLE
            )
        else:
            assert type(result) is ProtectedVerdict
            assert result.evidence == EvidenceVersion(*stored_pair(native))
            assert result.evidence != EvidenceVersion(*before)
    finally:
        comparison_done.set()
        worker.join(15)
        assert not worker.is_alive()


@pytest.mark.parametrize("mutation", ["replacement", "deletion"])
def test_receipt_open_dispute_guard_preserves_pair_through_entrypoint(
    entrypoint, native, mutation
):
    before = stored_pair(native)
    with pytest.raises(DBAPIError, match="dispute_delete_open"):
        if mutation == "replacement":
            replace_receipt(native.owner, native.seeded.job_id)
        else:
            with native.owner.begin() as connection:
                connection.execute(
                    text("DELETE FROM signed_results WHERE job_id = :j"),
                    {"j": native.seeded.job_id},
                )
    assert stored_pair(native) == before
    with app_for(entrypoint, native) as (app, token):
        result = answer(app, token, native.subject)
    assert type(result) is ProtectedVerdict and result.evidence == EvidenceVersion(
        *before
    )


def test_entrypoint_auth_invalid_config_and_revoked_role_fail_closed(
    entrypoint, native
):
    calls = []

    def connect():
        calls.append(1)
        return reader_connection(native)

    with app_for(entrypoint, native, connect) as (app, token):
        assert asyncio.run(post(app, "invalid", native.subject)) == (503, UNIFORM_BODY)
        assert calls == []
        with native.owner.begin() as connection:
            connection.execute(text(f"REVOKE {GROUP} FROM {LOGIN}"))
        native.reader.dispose()
        result = answer(app, token, native.subject)
        assert (
            type(result) is Refused and result.reason is Refusal.CAPABILITY_UNAVAILABLE
        )
    invalid = entrypoint.build_reader_app(None)
    try:
        assert asyncio.run(post(invalid, "invalid", native.subject)) == (
            503,
            UNIFORM_BODY,
        )
    finally:
        invalid.shutdown()


def test_entrypoint_acl_denies_seed_receipt_bytes_and_all_writes(native):
    for sql in (
        "SELECT seed_value FROM public.simulation_references",
        "SELECT payload_jcs_raw FROM public.signed_results",
        "SELECT signature_raw FROM public.signed_results",
        "UPDATE public.simulation_references SET evidence_version = gen_random_uuid()",
        "DELETE FROM public.signed_results",
    ):
        with pytest.raises(DBAPIError), reader_connection(native) as connection:
            connection.execute(text(sql))


@pytest.mark.parametrize("missing_reference", [False, True])
def test_r29103_real_manager_resolver_uses_pair_ipc_without_oracle_grants(
    entrypoint, native, logins, script, missing_reference
):
    """Actual resolver + IPC client + entrypoint + real reader, not a fake verdict port. No lock-time race claim."""
    if missing_reference:
        with native.owner.begin() as connection:
            connection.execute(
                text("DELETE FROM simulation_references WHERE job_id = :j"),
                {"j": native.seeded.job_id},
            )
    manager = create_engine(
        logins.url("gpm_manager_app"), connect_args={"application_name": "gpm-pytest"}
    )
    try:
        with manager.connect() as connection:
            assert (
                connection.execute(text("SELECT current_user")).scalar_one()
                == "gpm_manager_app"
            )
            assert not connection.execute(
                text(
                    "SELECT has_column_privilege(current_user, 'public.simulation_references', 'seed_value', 'SELECT')"
                )
            ).scalar_one()
        with app_for(entrypoint, native) as (app, token):

            def transport(request):
                subject = reader_wire.parse_request(request.body)
                assert subject == native.subject
                status, body = asyncio.run(post(app, token, subject))
                return ReaderHttpResponse(status, "application/json", body)

            client = HttpProtectedVerdictClient(
                base_url="https://reader.invalid",
                secret=token,
                transport=transport,
                connect_timeout_ms=500,
                total_timeout_ms=6000,
                max_response_bytes=1024,
            )
            resolver = PostgresDisputeResolution(
                sessionmaker(manager),
                client,
                lock_timeout_ms=5000,
                statement_timeout_ms=10000,
                readiness=real_gate(logins, script),
            )
            outcome = resolver.resolve(native.subject.dispute_id)
            assert outcome.state is (
                ResolutionState.RETRY_SCHEDULED
                if missing_reference
                else ResolutionState.RESOLVED
            )
            if not missing_reference:
                assert outcome.decision == "REJECTED"
                assert (
                    resolver.resolve(native.subject.dispute_id).state
                    is ResolutionState.ALREADY_RESOLVED
                )
    finally:
        manager.dispose()


def persisted_versions(world: Native) -> tuple[list[UUID], list[UUID]]:
    """Both evidence versions as row lists, so that a deleted row reads as empty instead of raising."""
    with world.owner.connect() as connection:
        reference, receipt = (
            list(
                connection.execute(
                    text(f"SELECT evidence_version FROM {table} WHERE job_id = :j"),
                    {"j": world.seeded.job_id},
                ).scalars()
            )
            for table in ("simulation_references", "signed_results")
        )
    return reference, receipt


@pytest.mark.parametrize("change", ["reversion", "deletion", "replacement"])
def test_r29103_evidence_changed_after_real_pair_verdict_is_discarded_at_lock_time(
    entrypoint, native, logins, script, change
):
    """Controlled race: after the real pair verdict, a privileged owner changes the reference before the resolver locks.

    The verdict is delivered intact and names the old pair. The resolver must discard it: the Dispute stays OPEN with one
    scheduled retry, and no evidence version, contribution, aggregate or receipt is written by the resolver.
    """
    manager = create_engine(
        logins.url("gpm_manager_app"), connect_args={"application_name": "gpm-pytest"}
    )
    try:
        with app_for(entrypoint, native) as (app, token):
            before_pair = stored_pair(native)
            before = snapshot(native.owner, native.seeded)
            changed: list[tuple[list[UUID], list[UUID]]] = []
            delivered: list[ProtectedVerdict | Refused] = []

            def transport(request):
                assert reader_wire.parse_request(request.body) == native.subject
                status, body = asyncio.run(post(app, token, native.subject))
                assert status == 200
                if change == "reversion":
                    reversion_reference(native.owner, native.seeded.job_id)
                else:
                    sql = "DELETE FROM public.simulation_references WHERE job_id = :j"
                    if change == "replacement":
                        columns = (
                            "job_id,seed_value,algorithm_version,expected_outcome,expected_failure_reason,"
                            "expected_digest"
                        )
                        sql = (
                            f"WITH d AS ({sql} RETURNING {columns}) "
                            f"INSERT INTO public.simulation_references ({columns}) SELECT * FROM d"
                        )
                    with native.owner.begin() as connection:
                        connection.execute(text(sql), {"j": native.seeded.job_id})
                changed.append(persisted_versions(native))
                return ReaderHttpResponse(status, "application/json", body)

            client = HttpProtectedVerdictClient(
                base_url="https://reader.invalid",
                secret=token,
                transport=transport,
                connect_timeout_ms=500,
                total_timeout_ms=6000,
                max_response_bytes=1024,
            )

            class RecordingVerdicts:
                def verdict(self, subject):
                    delivered.append(client.verdict(subject))
                    return delivered[-1]

            resolver = PostgresDisputeResolution(
                sessionmaker(manager),
                RecordingVerdicts(),
                lock_timeout_ms=5000,
                statement_timeout_ms=10000,
                readiness=real_gate(logins, script),
            )
            outcome = resolver.resolve(native.subject.dispute_id)

        # The resolver really received the Reader's verdict for the pair that is no longer persisted.
        assert [type(item) for item in delivered] == [ProtectedVerdict]
        assert delivered[0].evidence == EvidenceVersion(*before_pair)
        [(reference, receipt)] = changed
        assert receipt == [before_pair[1]]
        assert (
            (reference == [])
            if change == "deletion"
            else (len(reference) == 1 and reference != [before_pair[0]])
        )

        assert outcome == Resolution(
            ResolutionState.RETRY_SCHEDULED, native.subject.dispute_id
        )
        assert persisted_versions(native) == (reference, receipt)
        after = snapshot(native.owner, native.seeded)
        status, decision, resolved, next_retry_at, attempts, reason = after["dispute"]
        assert (status, decision, resolved, attempts) == ("OPEN", None, False, 1)
        assert next_retry_at is not None
        assert reason == before["dispute"][5]
        for untouched in ("contribution", "aggregate", "receipt"):
            assert after[untouched] == before[untouched], untouched
    finally:
        manager.dispose()


@pytest.mark.parametrize(
    "build", [build_unbounded, build_bounded], ids=["unbounded", "bounded"]
)
@pytest.mark.parametrize("form", ["single", "pair"])
def test_f1_the_resolver_excludes_a_single_version_verdict_and_accepts_the_pair_of_the_same_evidence(
    native, logins, script, build, form
):
    """Nothing changes the evidence here: only the missing receipt version keeps the resolver from deciding."""
    keywords = {"receipt_version": True}
    if form == "single":
        keywords = {"receipt_version": False, "allow_single_version_for_tests": True}
    provider = build(lambda: reader_connection(native), **keywords)
    delivered = []

    class RecordingVerdicts:
        def verdict(self, subject):
            delivered.append(provider.verdict(subject))
            return delivered[-1]

    reference, receipt = stored_pair(native)
    before = snapshot(native.owner, native.seeded)
    manager = create_engine(
        logins.url("gpm_manager_app"), connect_args={"application_name": "gpm-pytest"}
    )
    try:
        resolver = PostgresDisputeResolution(
            sessionmaker(manager),
            RecordingVerdicts(),
            lock_timeout_ms=5000,
            statement_timeout_ms=10000,
            readiness=real_gate(logins, script),
        )
        outcome = resolver.resolve(native.subject.dispute_id)
    finally:
        manager.dispose()
    assert [type(item) for item in delivered] == [
        ProtectedVerdict
    ]  # a real verdict reached the resolver in both forms
    assert stored_pair(native) == (reference, receipt)
    after = snapshot(native.owner, native.seeded)
    if (
        form == "pair"
    ):  # control: the same evidence decides when the verdict names the pair
        assert delivered[0].evidence == EvidenceVersion(reference, receipt)
        assert (
            outcome.state is ResolutionState.RESOLVED
            and after["dispute"][0] == "RESOLVED"
        )
        return
    assert delivered[0].evidence == EvidenceVersion(reference)
    assert outcome == Resolution(
        ResolutionState.RETRY_SCHEDULED, native.subject.dispute_id
    )
    status, decision, resolved, next_retry_at, attempts, _reason = after["dispute"]
    assert (status, decision, resolved, attempts) == (
        "OPEN",
        None,
        False,
        1,
    ) and next_retry_at is not None
    for untouched in ("contribution", "aggregate", "receipt"):
        assert after[untouched] == before[untouched], untouched
