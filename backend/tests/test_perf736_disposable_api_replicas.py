from __future__ import annotations

import pytest
import json
import os
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from benchmarks.perf736.disposable_api_replicas import (
    DisposableApiReplicaError,
    _serve,
    run_replicas,
    validate_replica_settings,
    wait_until_ready,
    validate_replica_reports,
    validate_api_database_url,
)
from benchmarks.perf736.fixture_attestation import (
    FixtureAttestationError,
    fixture_dirty_marker_path,
    validate_replica_attestation,
    process_start_identity,
    write_dirty_marker,
)
from benchmarks.perf736.fixture_database import FixtureDatabaseError, _validate_fixture_inventory, database_identity_from_connection


@pytest.mark.skipif(os.name != "nt", reason="Windows process liveness regression")
def test_windows_process_liveness_never_sends_a_signal(monkeypatch):
    from benchmarks.perf736 import fixture_attestation

    def no_signal(*args):
        raise AssertionError("liveness must not terminate or signal a process")

    monkeypatch.setattr(fixture_attestation.os, "kill", no_signal)
    assert fixture_attestation.process_is_alive(os.getpid()) is True
    assert fixture_attestation.process_is_alive(0) is False


class FakeResult:
    def __init__(self, row=None, values=None):
        self.row = row
        self.values = values

    def one(self):
        return self.row

    def scalars(self):
        return self

    def all(self):
        return self.values

    def scalar_one(self):
        return self.row


class FakeConnection:
    def __init__(self, *, database, role, oid, revision="0015_job_purge", address="127.0.0.1"):
        self.database = database
        self.role = role
        self.oid = oid
        self.revision = revision
        self.address = address

    def execute(self, statement):
        query = str(statement)
        if "current_database(), current_user, current_schema()" in query:
            return FakeResult((self.database, self.role, "public"))
        if "pg_stat_activity" in query:
            return FakeResult(0)
        if "version_num" in query:
            return FakeResult(values=[self.revision])
        if "inet_server_addr()" in query:
            return FakeResult((
                self.database,
                self.address,
                5432,
                str(self.oid),
                datetime(2026, 12, 15, tzinfo=timezone.utc),
            ))
        raise AssertionError(f"unexpected query in disposable API identity check: {query}")


class FakeEngine:
    def __init__(self, connection):
        self.connection = connection
        self.disposed = False

    @contextmanager
    def connect(self):
        yield self.connection

    def dispose(self):
        self.disposed = True


class AliveProcess:
    def is_alive(self) -> bool:
        return True


def test_disposable_api_replicas_are_loopback_only_and_bounded() -> None:
    assert validate_replica_settings("127.0.0.1", 59188, 3, 60) == (
        "http://127.0.0.1:59188",
        "http://127.0.0.1:59189",
        "http://127.0.0.1:59190",
    )
    for args in (("0.0.0.0", 59188, 3, 60), ("127.0.0.1", 65535, 2, 60), ("127.0.0.1", 59188, 9, 60)):
        with pytest.raises(DisposableApiReplicaError):
            validate_replica_settings(*args)


def test_replica_ready_check_requires_every_loopback_api() -> None:
    urls = ("http://127.0.0.1:59188", "http://127.0.0.1:59189")
    probes: list[str] = []
    wait_until_ready(
        urls,
        [AliveProcess(), AliveProcess()],
        timeout_seconds=1,
        probe=lambda url: probes.append(url) is None,
        sleep=lambda _delay: None,
    )
    assert probes == list(urls)


def test_replica_database_attestation_rejects_missing_mixed_or_wrong_targets() -> None:
    urls = ("http://127.0.0.1:59188", "http://127.0.0.1:59189")
    reports = [
        {"state": "VERIFIED", "base_url": url, "pid": os.getpid(), "process_start_identity": process_start_identity(os.getpid()), "database_instance_sha256": "a" * 64}
        for url in urls
    ]
    validate_replica_reports(reports, urls, "a" * 64)
    for altered in (
        reports[:1],
        [{**reports[0], "base_url": urls[1]}, reports[1]],
        [reports[0], {**reports[1], "database_instance_sha256": "b" * 64}],
        [reports[0], {**reports[1], "state": "REFUSED"}],
    ):
        with pytest.raises(DisposableApiReplicaError):
            validate_replica_reports(altered, urls, "a" * 64)


def test_api_child_must_use_exact_local_disposable_database_and_runtime_role() -> None:
    validate_api_database_url(
        "postgresql+psycopg://gpm_api_app:test-only@127.0.0.1:5432/gpu_marketplace_perf736_test_one",
        expected_database="gpu_marketplace_perf736_test_one",
    )
    for url in (
        "postgresql+psycopg://gpm_api_app:test-only@127.0.0.1:5432/gpu_marketplace",
        "postgresql+psycopg://gpm_manager_app:test-only@127.0.0.1:5432/gpu_marketplace_perf736_test_one",
        "postgresql+psycopg://gpm_api_app:test-only@db.example:5432/gpu_marketplace_perf736_test_one",
    ):
        with pytest.raises(DisposableApiReplicaError):
            validate_api_database_url(url, expected_database="gpu_marketplace_perf736_test_one")


@pytest.mark.parametrize(
    ("database", "role", "oid", "revision", "should_serve"),
    [
        ("gpu_marketplace_perf736_test_unit", "gpm_api_app", 1001, "0015_job_purge", True),
        ("gpu_marketplace_perf736_test_other", "gpm_api_app", 1001, "0015_job_purge", False),
        ("gpu_marketplace_perf736_test_unit", "gpm_manager_app", 1001, "0015_job_purge", False),
        ("gpu_marketplace_perf736_test_unit", "gpm_api_app", 2002, "0015_job_purge", False),
        ("gpu_marketplace_perf736_test_unit", "gpm_api_app", 1001, "0014_recovery", True),
    ],
)
def test_api_child_verifies_live_database_identity_before_serving(
    monkeypatch, database: str, role: str, oid: int, revision: str, should_serve: bool
) -> None:
    from gpu_marketplace.common import config
    from gpu_marketplace.api import __main__ as api_main
    import uvicorn

    expected_database = "gpu_marketplace_perf736_test_unit"
    expected_identity = database_identity_from_connection(FakeConnection(
        database=expected_database, role="gpm_api_app", oid=1001
    ))
    engine = FakeEngine(FakeConnection(database=database, role=role, oid=oid, revision=revision))
    monkeypatch.setattr(
        config,
        "Settings",
        lambda **_kwargs: SimpleNamespace(
            database_url=(
                "postgresql+psycopg://gpm_api_app:test-only@127.0.0.1:5432/"
                "gpu_marketplace_perf736_test_unit"
            )
        ),
    )
    monkeypatch.setattr(
        "benchmarks.perf736.disposable_api_replicas.create_fixture_engine",
        lambda _url: (None, engine),
    )
    monkeypatch.setattr(api_main, "_application", lambda _settings: object())
    served: list[bool] = []
    monkeypatch.setattr(uvicorn, "run", lambda *_args, **_kwargs: served.append(True))
    reports: list[dict[str, object]] = []

    _serve(
        "127.0.0.1",
        59188,
        SimpleNamespace(put=reports.append),
        expected_database=expected_database,
        expected_instance_sha256=expected_identity["server_instance_sha256"],
    )

    assert engine.disposed is True
    # Migration revision is owner-attested before launch; this role must never
    # need SELECT on public.alembic_version.
    if should_serve:
        assert served == [True]
        assert reports == [{
            "state": "VERIFIED",
            "base_url": "http://127.0.0.1:59188",
            "pid": os.getpid(),
            "process_start_identity": process_start_identity(os.getpid()),
            "database_instance_sha256": expected_identity["server_instance_sha256"],
        }]
    else:
        assert served == []
        assert reports == [{"state": "REFUSED", "base_url": "http://127.0.0.1:59188", "pid": os.getpid()}]


def test_api_child_with_restricted_native_postgres_role(monkeypatch) -> None:
    """The real API role cannot read Alembic, yet may attest its DB identity."""
    from sqlalchemy import create_engine, text
    from gpu_marketplace.common import config
    from gpu_marketplace.api import __main__ as api_main
    import uvicorn

    database_url = os.environ.get("PR335_NATIVE_API_DATABASE_URL")
    if not database_url:
        pytest.skip("native disposable PostgreSQL role is not configured")
    engine = create_engine(database_url, hide_parameters=True)
    try:
        with engine.connect() as connection:
            database, role, schema = connection.execute(
                text("SELECT current_database(), current_user, current_schema()")
            ).one()
            assert role == "gpm_api_app" and schema == "public"
            assert connection.execute(text(
                "SELECT has_table_privilege(current_user, 'public.alembic_version', 'SELECT')"
            )).scalar_one() is False
            expected_identity = database_identity_from_connection(connection)
    finally:
        engine.dispose()

    monkeypatch.setattr(config, "Settings", lambda **_kwargs: SimpleNamespace(database_url=database_url))
    monkeypatch.setattr(api_main, "_application", lambda _settings: object())
    served: list[bool] = []
    monkeypatch.setattr(uvicorn, "run", lambda *_args, **_kwargs: served.append(True))
    reports: list[dict[str, object]] = []
    _serve(
        "127.0.0.1", 59188, SimpleNamespace(put=reports.append),
        expected_database=database, expected_instance_sha256=expected_identity["server_instance_sha256"],
    )
    assert served == [True]
    assert reports[0]["state"] == "VERIFIED"


def test_run_replicas_rejects_unrestored_fixture_before_spawning_api(monkeypatch, tmp_path: Path) -> None:
    from sqlalchemy.engine import make_url

    database = "gpu_marketplace_perf736_test_unit"
    plan = {"plan_sha256": "a" * 64}
    identity = database_identity_from_connection(FakeConnection(
        database=database, role="perf736_fixture_owner", oid=1001
    ))
    snapshot = {
        "sha256": "b" * 64,
        "summary": {"plan_sha256": plan["plan_sha256"], "database_identity": identity},
    }
    engine = FakeEngine(FakeConnection(database=database, role="perf736_fixture_owner", oid=1001))
    monkeypatch.setattr(
        "benchmarks.perf736.disposable_api_replicas.create_fixture_engine",
        lambda _url: (make_url(
            "postgresql+psycopg://perf736_fixture_owner:test-only@127.0.0.1:5432/"
            "gpu_marketplace_perf736_test_unit"
        ), engine),
    )
    monkeypatch.setattr(
        "benchmarks.perf736.disposable_api_replicas.capture_fixture_snapshot",
        lambda _engine, _plan: {
            "sha256": "c" * 64,
            "summary": {"plan_sha256": plan["plan_sha256"]},
        },
    )
    monkeypatch.setattr(
        "benchmarks.perf736.disposable_api_replicas.multiprocessing.get_context",
        lambda *_args, **_kwargs: pytest.fail("API workers must not spawn for a dirty fixture"),
    )
    attestation = tmp_path / "api-attestation.json"
    repository = tmp_path / "repository"
    repository.mkdir()

    with pytest.raises(DisposableApiReplicaError, match="does not match the approved clean snapshot"):
        run_replicas(
            "127.0.0.1",
            59188,
            1,
            10,
            fixture_database_url=(
                "postgresql+psycopg://perf736_fixture_owner:test-only@127.0.0.1:5432/"
                "gpu_marketplace_perf736_test_unit"
            ),
            plan=plan,
            snapshot=snapshot,
            expected_database=database,
            expected_role="perf736_fixture_owner",
            confirmation=database,
            expected_alembic_revision="0015_job_purge",
            attestation_output=attestation,
            repository_root=repository,
        )
    assert engine.disposed is True
    assert not attestation.exists()


def test_replica_relaunch_rejects_dirty_snapshot_marker_even_with_new_attestation_path(monkeypatch, tmp_path: Path) -> None:
    from benchmarks.perf736 import fixture_attestation

    monkeypatch.setattr(fixture_attestation, "_fixture_state_directory", lambda: tmp_path)
    lineage_hash = "c" * 64
    dirty_marker = fixture_dirty_marker_path(lineage_hash)
    dirty_marker.write_text("mutation outcome unknown", encoding="utf-8")
    attestation = tmp_path / "new-api-attestation.json"
    repository = tmp_path / "repository"
    repository.mkdir()
    monkeypatch.setattr(
        "benchmarks.perf736.disposable_api_replicas._verify_owner_fixture",
        lambda *_args, **_kwargs: {"database_lineage_sha256": lineage_hash},
    )
    monkeypatch.setattr(
        "benchmarks.perf736.disposable_api_replicas.multiprocessing.get_context",
        lambda *_args, **_kwargs: pytest.fail("a dirty database instance must not launch new API replicas"),
    )

    try:
        with pytest.raises(DisposableApiReplicaError, match="mutation-attempt marker"):
            run_replicas(
                "127.0.0.1",
                59188,
                1,
                10,
                fixture_database_url="unused",
                plan={},
                snapshot={},
                expected_database="gpu_marketplace_perf736_test_unit",
                expected_role="perf736_fixture_owner",
                confirmation="gpu_marketplace_perf736_test_unit",
                expected_alembic_revision="0015_job_purge",
                attestation_output=attestation,
                repository_root=repository,
            )

        assert not attestation.exists()
    finally:
        dirty_marker.unlink(missing_ok=True)


def test_snapshot_inventory_rejects_unplanned_job_even_when_planned_ids_match() -> None:
    plan = {
        "counts": {
            "clients": 1, "admins": 1, "workers": 1, "listings": 1,
            "terminal_jobs": 1, "queued_jobs": 1,
        },
        "listings": [{
            "id": "listing-1", "worker_id": "worker-1", "status": "ACTIVE",
            "total_gpu_count": 4, "mock_price_per_hour": "12.50",
        }],
    }
    expected = {
        "users": 3, "workers": 1, "listings": 1, "jobs": 2, "attempts": 1,
        "allocations": 1, "outbox": 1, "references": 1, "inbox": 1,
        "signed_results": 1, "contributions": 1, "reputation_aggregates": 1,
    }
    listing_rows = [{
        "listing_id": "listing-1", "worker_id": "worker-1", "gpu_model": "PERF736-DISPOSABLE",
        "vram_gb": 16, "total_gpu_count": 4, "allocated_gpu_count": 0,
        "status": "ACTIVE", "mock_price_per_hour": "12.50",
    }]
    totals = {**expected, "jobs": 3}

    with pytest.raises(FixtureDatabaseError, match="outside the approved disposable fixture"):
        _validate_fixture_inventory(plan, expected, totals, listing_rows)


def test_snapshot_inventory_rejects_listing_edit_even_when_a_new_snapshot_is_proposed() -> None:
    plan = {
        "counts": {
            "clients": 1, "admins": 1, "workers": 1, "listings": 1,
            "terminal_jobs": 1, "queued_jobs": 1,
        },
        "listings": [{
            "id": "listing-1", "worker_id": "worker-1", "status": "ACTIVE",
            "total_gpu_count": 4, "mock_price_per_hour": "12.50",
        }],
    }
    expected = {
        "users": 3, "workers": 1, "listings": 1, "jobs": 2, "attempts": 1,
        "allocations": 1, "outbox": 1, "references": 1, "inbox": 1,
        "signed_results": 1, "contributions": 1, "reputation_aggregates": 1,
    }
    edited_listing = [{
        "listing_id": "listing-1", "worker_id": "worker-1", "gpu_model": "PERF736-DISPOSABLE",
        "vram_gb": 16, "total_gpu_count": 4, "allocated_gpu_count": 0,
        "status": "ACTIVE", "mock_price_per_hour": "13.50",
    }]

    with pytest.raises(FixtureDatabaseError, match="Listing state differs"):
        _validate_fixture_inventory(plan, expected, expected, edited_listing)


def test_database_lineage_marker_survives_postgres_restart_and_changes_on_database_recreate(monkeypatch, tmp_path: Path) -> None:
    from datetime import datetime, timezone
    from benchmarks.perf736 import fixture_attestation

    monkeypatch.setattr(fixture_attestation, "_fixture_state_directory", lambda: tmp_path)

    class FakeResult:
        def __init__(self, row):
            self.row = row

        def one(self):
            return self.row

    class FakeConnection:
        def __init__(self, oid, started, address="127.0.0.1", port=5432):
            self.oid = oid
            self.started = started
            self.address = address
            self.port = port

        def execute(self, _statement):
            return FakeResult(("gpu_marketplace_perf736_test_one", self.address, self.port, str(self.oid), self.started))

    first_time = datetime(2026, 12, 15, tzinfo=timezone.utc)
    restart_time = datetime(2026, 12, 16, tzinfo=timezone.utc)
    first = database_identity_from_connection(FakeConnection(1001, first_time))
    same = database_identity_from_connection(FakeConnection(1001, first_time))
    restarted = database_identity_from_connection(FakeConnection(1001, restart_time, address="172.18.0.5"))
    recreated = database_identity_from_connection(FakeConnection(2002, restart_time))
    assert first == same
    assert first["server_instance_sha256"] != restarted["server_instance_sha256"]
    assert first["database_lineage_sha256"] == restarted["database_lineage_sha256"]
    assert fixture_dirty_marker_path(first["database_lineage_sha256"]) == fixture_dirty_marker_path(restarted["database_lineage_sha256"])
    assert first["database_lineage_sha256"] != recreated["database_lineage_sha256"]


def test_inventory_attestation_binds_fresh_plan_snapshot_and_every_live_replica() -> None:
    urls = ["http://127.0.0.1:59188", "http://127.0.0.1:59189"]
    attestation = {
        "schema": "perf736.disposable-api-attestation.v2",
        "state": "CLEAN",
        "attestation_id": "fresh-test-restore",
        "fixture_plan_sha256": "a" * 64,
        "fixture_snapshot_sha256": "b" * 64,
        "dirty_marker": os.path.abspath("replica-test-attestation.json.dirty"),
        "database_identity": {
            "database_name": "gpu_marketplace_perf736_test_unit",
            "server_instance_sha256": "c" * 64,
            "database_lineage_sha256": "d" * 64,
        },
        "replicas": [
            {"base_url": url, "pid": os.getpid(), "process_start_identity": process_start_identity(os.getpid()), "database_instance_sha256": "c" * 64}
            for url in urls
        ],
    }
    validate_replica_attestation(attestation, plan_sha256="a" * 64, fixture_sha256="b" * 64, base_urls=urls)
    with pytest.raises(FixtureAttestationError, match="stale"):
        validate_replica_attestation(attestation, plan_sha256="d" * 64, fixture_sha256="b" * 64, base_urls=urls)
    with pytest.raises(FixtureAttestationError, match="mixed"):
        validate_replica_attestation(attestation, plan_sha256="a" * 64, fixture_sha256="b" * 64, base_urls=urls[:1])
    dirty = {**attestation, "state": "DIRTY"}
    with pytest.raises(FixtureAttestationError, match="dirty"):
        validate_replica_attestation(dirty, plan_sha256="a" * 64, fixture_sha256="b" * 64, base_urls=urls)


def test_inventory_attestation_rejects_reused_live_pid_with_different_generation(monkeypatch) -> None:
    from benchmarks.perf736 import fixture_attestation

    url = "http://127.0.0.1:59188"
    attestation = {
        "schema": "perf736.disposable-api-attestation.v2",
        "state": "CLEAN",
        "attestation_id": "reused-pid-test",
        "fixture_plan_sha256": "a" * 64,
        "fixture_snapshot_sha256": "b" * 64,
        "dirty_marker": os.path.abspath("reused-pid-test.dirty"),
        "database_identity": {
            "database_name": "gpu_marketplace_perf736_test_unit",
            "server_instance_sha256": "c" * 64,
            "database_lineage_sha256": "d" * 64,
        },
        "replicas": [{
            "base_url": url,
            "pid": 1234,
            "process_start_identity": "linux:100",
            "database_instance_sha256": "c" * 64,
        }],
    }
    monkeypatch.setattr(fixture_attestation, "process_is_alive", lambda _pid: True)
    monkeypatch.setattr(fixture_attestation, "process_start_identity", lambda _pid: "linux:101")

    with pytest.raises(FixtureAttestationError, match="process generation"):
        validate_replica_attestation(attestation, plan_sha256="a" * 64, fixture_sha256="b" * 64, base_urls=[url])


def test_mutation_dirty_marker_is_durable_private_and_never_replaced(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "fixture-attestation.json.dirty"
    write_dirty_marker(marker, attestation_sha256="d" * 64, repository_root=repo)
    payload = json.loads(marker.read_text(encoding="utf-8"))
    assert payload["state"] == "MUTATION_ATTEMPTED_DISCARD_REQUIRED"
    assert payload["fixture_attestation_sha256"] == "d" * 64
    if os.name == "posix":
        assert marker.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FixtureAttestationError, match="new private"):
        write_dirty_marker(marker, attestation_sha256="e" * 64, repository_root=repo)


def test_node_campaign_admission_runs_process_generation_regression() -> None:
    repository_root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            "node",
            "--test",
            "--test-reporter=tap",
            "--test-name-pattern=account binding is identity-exact",
            "benchmarks/perf736/tests/tooling.test.mjs",
        ],
        cwd=repository_root,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output[-5000:]
    assert "account binding is identity-exact" in result.stdout, output[-5000:]
    assert "# pass 1" in result.stdout, output[-5000:]
    assert "# fail 0" in result.stdout, output[-5000:]
