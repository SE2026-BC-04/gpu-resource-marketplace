"""Set-hold writer against a stand-in connection (incident fence delta section 2.2).

No evidence for PostgreSQL locks, the guard of migration 0013 or privileges: those are
FEN-DB tests and stay NOT_RUN.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from gpu_marketplace.key_provisioning.security_hold import (
    PROVISION_LOGIN,
    WorkerSecurityHoldV1,
)
from gpu_marketplace.key_provisioning.service import KeyLifecycleError
from key_lifecycle_fakes import connection_lost

AT = datetime(2026, 12, 5, tzinfo=UTC)
ROLE = PROVISION_LOGIN


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def one_or_none(self):
        return self.rows[0] if self.rows else None

    def scalar_one(self):
        return self.rows[0]


class _Database:
    def __init__(self, *, held=False, version=0, exists=True):
        self.worker_id = uuid4()
        self.exists = exists
        self.row = [held, AT if version else None, version]
        self.identity_allowed = True
        self.commit_error = None
        self.commit_applies = False
        self.fail_connect_from = None
        self.connects = 0
        self.log = []

    def connect(self):
        self.connects += 1
        if self.fail_connect_from is not None and self.connects >= self.fail_connect_from:
            raise connection_lost()
        return _Connection(self)


class _Connection:
    def __init__(self, db):
        self.db, self.pending = db, []

    def begin(self):
        return self

    def commit(self):
        self.db.log.append("COMMIT")
        error, self.db.commit_error = self.db.commit_error, None
        if error is None or self.db.commit_applies:
            for apply in self.pending:
                apply()
        if error is not None:
            raise error

    def rollback(self):
        self.pending = []

    def close(self):
        self.pending = []

    def execute(self, statement, parameters=None):
        sql = " ".join(str(statement).split())
        p, db = dict(parameters or {}), self.db
        db.log.append(sql)
        if sql.startswith(
            ("SELECT current_user = ", "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles r", "SELECT COALESCE(")
        ):
            return _Result([db.identity_allowed])
        if sql.startswith(("SET ", "SELECT pg_catalog.set_config", "SELECT pg_catalog.pg_advisory")):
            return _Result([None])
        known = db.exists and p["worker_id"] == db.worker_id
        if sql.startswith("UPDATE public.workers SET security_hold"):
            held, _, version = db.row
            if not known or held or version != p["expected_version"]:
                return _Result([])
            new = [True, AT, version + 1]
            self.pending.append(lambda: setattr(db, "row", new))
            return _Result([SimpleNamespace(security_hold_version=new[2], security_hold_at=AT)])
        if sql.startswith("SELECT security_hold, security_hold_at, security_hold_version FROM public.workers"):
            held, at, version = db.row
            return _Result([SimpleNamespace(
                security_hold=held, security_hold_at=at, security_hold_version=version)] if known else [])
        raise AssertionError(f"unexpected statement: {sql}")


def _writer(db):
    return WorkerSecurityHoldV1(
        db.connect, expected_db_role=ROLE, lock_timeout_ms=11, statement_timeout_ms=13
    )


def _refusal(db, expected_version=0):
    with pytest.raises(KeyLifecycleError) as caught:
        _writer(db).set_hold(db.worker_id, expected_version=expected_version)
    return caught.value.code


def test_set_takes_the_exclusive_worker_lock_first_and_locks_no_row() -> None:
    db = _Database()
    result = _writer(db).set_hold(db.worker_id, expected_version=0)

    assert (result.outcome, result.version, result.held_at, result.reconciled) == ("HELD", 1, AT, False)
    statements = " | ".join(db.log)
    assert statements.index("pg_advisory_xact_lock(pg_catalog.hashtextextended('gpm:worker-key:'") < statements.index(
        "UPDATE public.workers"
    )
    assert "READ COMMITTED" in db.log[0]
    assert "FOR UPDATE" not in statements and "FOR NO KEY UPDATE" not in statements
    assert "gpm:worker-key-id" not in statements
    assert db.log[-1] == "COMMIT" and db.row == [True, AT, 1]


def test_an_already_held_worker_is_reported_and_not_changed() -> None:
    db = _Database(held=True, version=1)
    result = _writer(db).set_hold(db.worker_id, expected_version=0)

    assert (result.outcome, result.version, result.held_at) == ("ALREADY_HELD", 1, AT)
    assert "COMMIT" not in db.log


@pytest.mark.parametrize(
    ("db", "code"),
    [(_Database(), "STALE_VERSION"), (_Database(exists=False), "WORKER_NOT_FOUND")],
    ids=["stale", "no-worker"],
)
def test_refusals_write_nothing(db, code) -> None:
    assert _refusal(db, expected_version=4) == code
    assert "COMMIT" not in db.log


def test_a_refused_identity_takes_no_lock() -> None:
    db = _Database()
    db.identity_allowed = False

    assert _refusal(db) == "IDENTITY_NOT_ALLOWED"
    assert not any("pg_advisory" in sql or "UPDATE public.workers" in sql for sql in db.log)


def test_unknown_commit_that_applied_reports_held_without_claiming_attribution() -> None:
    db = _Database()
    db.commit_error, db.commit_applies = connection_lost(), True
    result = _writer(db).set_hold(db.worker_id, expected_version=0)

    assert (result.outcome, result.version, result.reconciled) == ("HELD", 1, True)
    assert db.log.count("COMMIT") == 1 and db.connects == 2


def test_unknown_commit_that_did_not_apply_is_not_redriven() -> None:
    db = _Database()
    db.commit_error = connection_lost()

    assert _refusal(db) == "HOLD_NOT_COMMITTED"
    assert db.log.count("COMMIT") == 1 and db.row == [False, None, 0]


def test_unknown_commit_with_another_state_escalates() -> None:
    db = _Database()
    db.commit_error = connection_lost()
    original = db.connect

    def connect():
        if db.connects:
            db.row = [True, AT, 3]
        return original()

    db.connect = connect
    assert _refusal(db) == "UNEXPECTED_HOLD_STATE"


def test_unknown_commit_without_a_read_back_claims_nothing() -> None:
    db = _Database()
    db.commit_error, db.commit_applies = connection_lost(), True
    db.fail_connect_from = 2

    assert _refusal(db) == "COMMIT_OUTCOME_UNKNOWN"


@pytest.mark.parametrize("expected_version", [-1, True, None])
def test_the_expected_version_must_be_a_non_negative_integer(expected_version) -> None:
    db = _Database()
    with pytest.raises(ValueError):
        _writer(db).set_hold(db.worker_id, expected_version=expected_version)
    assert db.connects == 0
