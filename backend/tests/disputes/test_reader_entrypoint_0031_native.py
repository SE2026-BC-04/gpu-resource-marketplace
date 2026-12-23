r"""Native entrypoint integration on real 0031, using only its real reader group's ACL.

agent-assisted, not a human review. Test-only member provisioning is inherited from W54; no production membership.
The entrypoint is loaded verbatim from the immutable #338 revision using git, since this trial intentionally does not
merge the delivery aggregate or alter src. Its imported provider/config/wire/service blobs match that candidate.
IPC is in-process ASGI (no socket/TLS/deployed process claim). Writers are owner test fixtures, never reader authority.
Full finalization/admission races remain NOT_RUN. A focused controlled post-verdict/pre-lock reference race below
requires the resolver to discard the stale pair verdict after re-versioning, deletion or replacement.

Historical run observed 2026-12-21, before the lock-time recheck (d2c5329b) existed; not #338 CI or acceptance:
Source trial HEAD 413784c3b803d1f136486c82d9a6206805a83dd2 (tree 8a87ed06e17ea9a7476642cccd8f187c8235d32d),
plus uncommitted fixture/tests. Entrypoint source #338 bcfeb3b8ed646fa16a2e0a24db8008e328f4e809,
blob 66418624460a377acfa8b62161f84e292d47f22d. Producer 0031 is byte-identical to #337
587eb9df93dafa94ed1527ee7732fc192ed23919 (blob f7dcdef7c3c0d2fa1a405e068a2edb494838208e).
From this worktree's backend directory, exact commands:
  .\\.venv\\Scripts\\python.exe -u tests/disputes/run_reader_0031_native.py --pg-bin D:\\PostgreSQL16\\pgsql\\bin
  .\\.venv\\Scripts\\python.exe -u tests/disputes/run_reader_0031_native.py --pg-bin D:\\PostgreSQL16\\pgsql\\bin --pytest-filter r29103_real_manager
First: 30 PASS, 1 strict XFAIL F-1, 0 FAIL, 0 SKIP, 129.63s. Second (new resolver cases only):
2 PASS, 31 deselected, 0 FAIL/SKIP, 9.46s. Total unique cases: 32 PASS + F-1 XFAIL.
Python 3.12.15; psycopg 3.3.6; PostgreSQL 16.15. Reader connections assert session_user
gpm_test_only_evidence_login, current_user gpm_evidence_reader, rolsuper=false, rolbypassrls=false,
transaction_read_only=on on BOTH acquisitions. The test-only membership permits SET ROLE; this is not the future
production membership approval (INHERIT TRUE/SET FALSE/ADMIN FALSE). Manager resolver runs as gpm_manager_app.
Owner is only migration/fixture writer. No reader table/schema/database grant is manufactured.
Both successful runs: cleanup PASS (owned cluster stopped, port closed, all temporary data/log/password files removed).
An initial Windows launcher pipe hang happened before pytest; its owned process/cluster were separately stopped and
the exact temporary directory removed. The runner now uses DEVNULL and a bounded child-process timeout.
Receipt replacement/deletion while a Dispute is OPEN is refused by dispute_delete_open; do not bypass that guard
to manufacture a receipt race. Reference reversion/replacement/deletion are exercised before and between reads.
F-1 in that run: a provider built without receipt_version returned a single-version verdict. Both providers now require
the keyword and refuse a single version without the test-only flag; the source pins below are of that revision. Production-
intended entrypoint/IPC uses pairs. Real resolver MATCH/replay and missing-reference retry run here.
In that historical run re-versioning after the pair verdict still resolved the Dispute. Its deletion case did not reach
the resolver: the old transport raised while reading the deleted row, so it showed a transport failure only. The current
lock-time cases assert that the verdict was delivered. Real finalization/admission writer races remain NOT_RUN.
Socket/TLS/private-network/process isolation, deployed login, production params and activation remain NOT_VERIFIED.
"""

# ruff: noqa: F811 - imported pytest fixtures are named by test parameters

from __future__ import annotations

import asyncio
import hashlib
import inspect
import secrets
import subprocess
import sys
import threading
import types
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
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

from gpu_marketplace.disputes import reader_wire
from gpu_marketplace.disputes.comparison_ports import DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.reader_client import HttpProtectedVerdictClient, ReaderHttpResponse
from gpu_marketplace.disputes.reader_service import ROUTE, UNIFORM_BODY
from gpu_marketplace.disputes.resolution_ports import EvidenceVersion, ProtectedVerdict, Resolution, ResolutionState
from gpu_marketplace.repositories.dispute_resolution import PostgresDisputeResolution

CANDIDATE = "bcfeb3b8ed646fa16a2e0a24db8008e328f4e809"
ENTRYPOINT = "backend/src/gpu_marketplace/disputes/reader_entrypoint.py"
SOURCE_ROOT = "backend/src/gpu_marketplace"
# Git blob ids of the #338 entrypoint and every part it imports; the two repositories/ parts are pinned at the revision that
# requires an explicit receipt_version. They are pinned here so the fixture needs no ``git show`` of the (possibly
# unfetched) candidate commit: the checked-out file must hash to the same blob id after CRLF -> LF normalisation, which is
# the same identity check the history lookup performed.
PINNED_BLOBS = {
    "disputes/reader_entrypoint.py": "66418624460a377acfa8b62161f84e292d47f22d",
    "disputes/reader_config.py": "9ffd58e81de66a31b4c849468a8f4aa91b2d1a34",
    "disputes/reader_service.py": "726a5c8aa775e20c8de7f0e3b13e6d72b83bb6a4",
    "disputes/reader_wire.py": "33c5b0cd80cc0a522bc28dbc5258ab5b54c2ff91",
    "repositories/protected_reader.py": "4f453dbd3b6aa0a277045e2d0ddfef1bacd1f7b7",
    "repositories/protected_reader_deadline.py": "a219c659d9168d28718fc38ebd9260b349c195d4",
    "disputes/comparison.py": "777b7c03da3dbf28fdf0fc94557fe45bc2cfcbab",
    "disputes/comparison_ports.py": "33ad761aeb10e5e36811628cd34eb68f396575f5",
    "disputes/resolution_ports.py": "fcae353065289aefe1102e1b7ce5e52cf4e4e407",
    "disputes/verdict_provider.py": "f7d3744da5c1f4149c48636d3c3dbaebd51b54af",
}


def blob_id(data: bytes) -> str:
    data = data.replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()  # git object id, not security


def verified_entrypoint_source(root: Path) -> bytes:
    """The entrypoint bytes after proving every imported part is the pinned #338 source; reads only the checkout."""
    for path, expected in PINNED_BLOBS.items():
        assert blob_id((root / SOURCE_ROOT / path).read_bytes()) == expected, path
    return (root / SOURCE_ROOT / "disputes/reader_entrypoint.py").read_bytes().replace(b"\r\n", b"\n")


@pytest.fixture(scope="module")
def entrypoint():
    # DB bootstrap stays on TV2's trial; the exact source identity is checked against the pinned blobs above.
    source = verified_entrypoint_source(Path(__file__).resolve().parents[3])
    name = "_tv3_exact_candidate_reader_entrypoint"
    module = types.ModuleType(name)
    sys.modules[name] = module  # dataclass resolves its defining module
    try:
        exec(compile(source, f"{CANDIDATE}:{ENTRYPOINT}", "exec"), module.__dict__)  # noqa: S102 - pinned trusted source
        yield module
    finally:
        sys.modules.pop(name, None)


def test_entrypoint_fixture_needs_no_history_in_a_depth_one_checkout(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[3]
    clone = tmp_path / "depth1"
    git = ["git", "-c", "protocol.file.allow=always"]
    subprocess.run([*git, "clone", "--quiet", "--depth", "1", root.as_uri(), str(clone)], check=True)
    assert subprocess.run(["git", "-C", str(clone), "rev-list", "--count", "HEAD"], capture_output=True, text=True).stdout.strip() == "1"
    # The candidate commit is genuinely absent here, so the old ``git show CANDIDATE:path`` lookup cannot work.
    assert subprocess.run(["git", "-C", str(clone), "cat-file", "-e", f"{CANDIDATE}^{{commit}}"], capture_output=True).returncode != 0
    source = verified_entrypoint_source(clone)
    assert blob_id(source) == PINNED_BLOBS["disputes/reader_entrypoint.py"]


def test_entrypoint_fixture_rejects_a_changed_part_and_never_calls_git(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[3]
    for path in PINNED_BLOBS:
        target = tmp_path / SOURCE_ROOT / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((root / SOURCE_ROOT / path).read_bytes())
    verified_entrypoint_source(tmp_path)
    changed = tmp_path / SOURCE_ROOT / "disputes/reader_wire.py"
    changed.write_bytes(changed.read_bytes() + b"# drift\n")
    with pytest.raises(AssertionError, match="reader_wire"):
        verified_entrypoint_source(tmp_path)
    fixture_source = inspect.getsource(verified_entrypoint_source) + inspect.getsource(entrypoint.__wrapped__)
    assert "subprocess" not in fixture_source and "git show" not in fixture_source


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
            "headers": [(b"authorization", f"Bearer {token}".encode()), (b"content-type", b"application/json")],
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


def test_entrypoint_native_pair_effective_role_and_verdict_only_ipc(entrypoint, native, caplog):
    identities = []
    with app_for(entrypoint, native, lambda: reader_connection(native, identities)) as (app, token):
        result = answer(app, token, native.subject)
    assert type(result) is ProtectedVerdict
    assert result.evidence == EvidenceVersion(*stored_pair(native))
    assert len(identities) == 2
    assert not caplog.records


@pytest.mark.parametrize("which", ["job_id", "result_id", "dispute_id"])
def test_entrypoint_r29103_subject_refusals_are_bound_and_redacted(entrypoint, native, which):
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
    assert result.reason is (Refusal.SUBJECT_NOT_ELIGIBLE if which == "dispute_id" else Refusal.IDENTITY_MISMATCH)


@pytest.mark.parametrize("change", ["reversion", "replacement", "deletion"])
@pytest.mark.parametrize("order", ["before_read", "between_reads"])
def test_entrypoint_real_reference_mutation_race_fails_closed(entrypoint, native, change, order):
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
                            text("DELETE FROM simulation_references WHERE job_id = :j"), {"j": native.seeded.job_id}
                        )
        except Exception as error:  # noqa: BLE001 - redact writer diagnostics
            errors.append(type(error).__name__)  # no DB diagnostic or values in the failure output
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
            assert type(result) is Refused and result.reason is Refusal.EVIDENCE_UNAVAILABLE
        elif change == "deletion":
            assert type(result) is Refused and result.reason is Refusal.REFERENCE_UNAVAILABLE
        else:
            assert type(result) is ProtectedVerdict
            assert result.evidence == EvidenceVersion(*stored_pair(native))
            assert result.evidence != EvidenceVersion(*before)
    finally:
        comparison_done.set()
        worker.join(15)
        assert not worker.is_alive()


@pytest.mark.parametrize("mutation", ["replacement", "deletion"])
def test_receipt_open_dispute_guard_preserves_pair_through_entrypoint(entrypoint, native, mutation):
    before = stored_pair(native)
    with pytest.raises(DBAPIError, match="dispute_delete_open"):
        if mutation == "replacement":
            replace_receipt(native.owner, native.seeded.job_id)
        else:
            with native.owner.begin() as connection:
                connection.execute(text("DELETE FROM signed_results WHERE job_id = :j"), {"j": native.seeded.job_id})
    assert stored_pair(native) == before
    with app_for(entrypoint, native) as (app, token):
        result = answer(app, token, native.subject)
    assert type(result) is ProtectedVerdict and result.evidence == EvidenceVersion(*before)


def test_entrypoint_auth_invalid_config_and_revoked_role_fail_closed(entrypoint, native):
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
        assert type(result) is Refused and result.reason is Refusal.CAPABILITY_UNAVAILABLE
    invalid = entrypoint.build_reader_app(None)
    try:
        assert asyncio.run(post(invalid, "invalid", native.subject)) == (503, UNIFORM_BODY)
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
    entrypoint, native, logins, missing_reference
):
    """Actual resolver + IPC client + entrypoint + real reader, not a fake verdict port. No lock-time race claim."""
    if missing_reference:
        with native.owner.begin() as connection:
            connection.execute(text("DELETE FROM simulation_references WHERE job_id = :j"), {"j": native.seeded.job_id})
    manager = create_engine(logins.url("gpm_manager_app"), connect_args={"application_name": "gpm-pytest"})
    try:
        with manager.connect() as connection:
            assert connection.execute(text("SELECT current_user")).scalar_one() == "gpm_manager_app"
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
            )
            outcome = resolver.resolve(native.subject.dispute_id)
            assert outcome.state is (ResolutionState.RETRY_SCHEDULED if missing_reference else ResolutionState.RESOLVED)
            if not missing_reference:
                assert outcome.decision == "REJECTED"
                assert resolver.resolve(native.subject.dispute_id).state is ResolutionState.ALREADY_RESOLVED
    finally:
        manager.dispose()


def persisted_versions(world: Native) -> tuple[list[UUID], list[UUID]]:
    """Both evidence versions as row lists, so that a deleted row reads as empty instead of raising."""
    with world.owner.connect() as connection:
        reference, receipt = (
            list(
                connection.execute(
                    text(f"SELECT evidence_version FROM {table} WHERE job_id = :j"),  # noqa: S608 - literal names
                    {"j": world.seeded.job_id},
                ).scalars()
            )
            for table in ("simulation_references", "signed_results")
        )
    return reference, receipt


@pytest.mark.parametrize("change", ["reversion", "deletion", "replacement"])
def test_r29103_evidence_changed_after_real_pair_verdict_is_discarded_at_lock_time(entrypoint, native, logins, change):
    """Controlled race: after the real pair verdict, a privileged owner changes the reference before the resolver locks.

    The verdict is delivered intact and names the old pair. The resolver must discard it: the Dispute stays OPEN with one
    scheduled retry, and no evidence version, contribution, aggregate or receipt is written by the resolver.
    """
    manager = create_engine(logins.url("gpm_manager_app"), connect_args={"application_name": "gpm-pytest"})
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
                            f"WITH d AS ({sql} RETURNING {columns}) "  # noqa: S608 - literal names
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
                sessionmaker(manager), RecordingVerdicts(), lock_timeout_ms=5000, statement_timeout_ms=10000
            )
            outcome = resolver.resolve(native.subject.dispute_id)

        # The resolver really received the Reader's verdict for the pair that is no longer persisted.
        assert [type(item) for item in delivered] == [ProtectedVerdict]
        assert delivered[0].evidence == EvidenceVersion(*before_pair)
        [(reference, receipt)] = changed
        assert receipt == [before_pair[1]]
        assert (reference == []) if change == "deletion" else (len(reference) == 1 and reference != [before_pair[0]])

        assert outcome == Resolution(ResolutionState.RETRY_SCHEDULED, native.subject.dispute_id)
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


@pytest.mark.parametrize("build", [build_unbounded, build_bounded], ids=["unbounded", "bounded"])
@pytest.mark.parametrize("form", ["single", "pair"])
def test_f1_the_resolver_excludes_a_single_version_verdict_and_accepts_the_pair_of_the_same_evidence(
    native, logins, build, form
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
    manager = create_engine(logins.url("gpm_manager_app"), connect_args={"application_name": "gpm-pytest"})
    try:
        resolver = PostgresDisputeResolution(
            sessionmaker(manager), RecordingVerdicts(), lock_timeout_ms=5000, statement_timeout_ms=10000
        )
        outcome = resolver.resolve(native.subject.dispute_id)
    finally:
        manager.dispose()
    assert [type(item) for item in delivered] == [ProtectedVerdict]  # a real verdict reached the resolver in both forms
    assert stored_pair(native) == (reference, receipt)
    after = snapshot(native.owner, native.seeded)
    if form == "pair":  # control: the same evidence decides when the verdict names the pair
        assert delivered[0].evidence == EvidenceVersion(reference, receipt)
        assert outcome.state is ResolutionState.RESOLVED and after["dispute"][0] == "RESOLVED"
        return
    assert delivered[0].evidence == EvidenceVersion(reference)
    assert outcome == Resolution(ResolutionState.RETRY_SCHEDULED, native.subject.dispute_id)
    status, decision, resolved, next_retry_at, attempts, _reason = after["dispute"]
    assert (status, decision, resolved, attempts) == ("OPEN", None, False, 1) and next_retry_at is not None
    for untouched in ("contribution", "aggregate", "receipt"):
        assert after[untouched] == before[untouched], untouched
