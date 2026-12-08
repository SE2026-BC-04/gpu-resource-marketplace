"""Any exception raised by COMMIT is an unknown outcome and is reconciled (TV3).

In-memory connection only (``key_lifecycle_fakes``); the native cases are in
``test_key_lifecycle_commit_unknown_postgres.py``.
"""

from __future__ import annotations

import pytest

from gpu_marketplace.key_provisioning import __main__ as cli
from gpu_marketplace.key_provisioning.service import KeyLifecycleError, WorkerKeyLifecycleV1
from key_lifecycle_fakes import ROLE, FakeDatabase, material

TIMEOUTS = {"lock_timeout_ms": 1_000, "statement_timeout_ms": 2_000}
URL = "postgresql+psycopg://operator:x@127.0.0.1:1/x"
FAILURES = pytest.mark.parametrize("failure", [RuntimeError, OSError])
OPERATIONS = pytest.mark.parametrize("operation", ["register", "rotate", "retire", "complete-rotation"])


def scenario(operation):
    """(database, item whose row is being written, call(service))."""
    k1 = material()
    k2 = material(k1.worker_id)
    db = FakeDatabase(k1.worker_id)
    if operation == "register":
        return db, k1, lambda service: service.register(k1)
    db.add_key(k1)
    if operation == "rotate":
        return db, k2, lambda service: service.rotate(k2, expected_active_key_id=k1.key_id)
    if operation == "retire":
        return db, k1, lambda service: service.retire(k1.worker_id, k1.key_id)
    db.add_key(k2)
    return db, k1, lambda service: service.complete_rotation(
        k1.worker_id, k1.key_id, keep_key_id=k2.key_id, signer_self_check_passed=True
    )


def fail_commit(db, failure, *, landed):
    db.commit_error, db.commit_applies = failure("DRIVER-TEXT-SENTINEL"), landed


def writes(db):
    return [sql for sql in db.log if sql.startswith(("INSERT", "UPDATE"))]


def reconciliation_log(db):
    first_commit = db.log.index("COMMIT")
    return db.log[first_commit + 1:]


def assert_reconciled_under_both_locks(db):
    after = reconciliation_log(db)
    worker = next(i for i, sql in enumerate(after) if "'gpm:worker-key:'" in sql)
    key = next(i for i, sql in enumerate(after) if "'gpm:worker-key-id'" in sql)
    read = next(i for i, sql in enumerate(after) if "FROM public.worker_public_keys WHERE key_id" in sql)
    assert after.index("BEGIN") < worker < key < read
    assert "COMMIT" not in after


def refused_unknown(call, service):
    with pytest.raises(KeyLifecycleError) as caught:
        call(service)
    assert caught.value.code == "COMMIT_OUTCOME_UNKNOWN"
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert "SENTINEL" not in str(caught.value)


@FAILURES
@OPERATIONS
def test_a_commit_that_landed_is_reconciled_from_the_row(operation, failure) -> None:
    db, item, call = scenario(operation)
    fail_commit(db, failure, landed=True)
    result = call(WorkerKeyLifecycleV1(db.connect, **TIMEOUTS, expected_db_role=ROLE))
    expected = "ALREADY_REGISTERED" if operation in ("register", "rotate") else "RETIRED"
    assert (result.outcome, result.key_id, result.reconciled) == (expected, item.key_id, True)
    assert db.connects == 2 and len(writes(db)) == 1
    assert_reconciled_under_both_locks(db)


@FAILURES
@OPERATIONS
def test_a_commit_that_is_not_visible_stays_unknown_and_is_not_resent(operation, failure) -> None:
    db, _item, call = scenario(operation)
    fail_commit(db, failure, landed=False)
    refused_unknown(call, WorkerKeyLifecycleV1(db.connect, **TIMEOUTS, expected_db_role=ROLE))
    assert db.connects == 2 and len(writes(db)) == 1
    assert_reconciled_under_both_locks(db)


@FAILURES
@pytest.mark.parametrize("operation", ["register", "rotate"])
def test_other_facts_under_the_key_id_are_a_conflict(operation, failure) -> None:
    db, item, call = scenario(operation)
    other = material(item.worker_id, item.key_id)
    fail_commit(db, failure, landed=False)

    def connect():
        if db.connects == 1:
            db.add_key(other)
        return db.connect()

    with pytest.raises(KeyLifecycleError) as caught:
        call(WorkerKeyLifecycleV1(connect, **TIMEOUTS, expected_db_role=ROLE))
    assert caught.value.code == "KEY_ID_CONFLICT"
    assert len(writes(db)) == 1


@FAILURES
@OPERATIONS
def test_a_reconciliation_that_fails_with_any_exception_stays_unknown(operation, failure) -> None:
    db, _item, call = scenario(operation)
    fail_commit(db, RuntimeError, landed=True)

    def connect():
        if db.connects == 1:
            raise failure("DRIVER-TEXT-SENTINEL")
        return db.connect()

    refused_unknown(call, WorkerKeyLifecycleV1(connect, **TIMEOUTS, expected_db_role=ROLE))


@FAILURES
def test_an_exception_before_commit_is_not_treated_as_a_commit_outcome(failure) -> None:
    db, _item, call = scenario("register")

    def connect():
        raise failure("before")

    with pytest.raises(failure):
        call(WorkerKeyLifecycleV1(connect, **TIMEOUTS, expected_db_role=ROLE))


def cli_arguments(operation, db):
    k1 = next(iter(db.keys))
    return ["retire", "--worker-id", str(db.keys[k1][0]), "--key-id", str(k1)]


@FAILURES
@pytest.mark.parametrize("landed,code", [(False, 3), (True, 0)], ids=["unknown", "reconciled"])
def test_cli_exit_code_after_a_failing_commit(monkeypatch, capsys, failure, landed, code) -> None:
    db, _item, _call = scenario("retire")
    fail_commit(db, failure, landed=landed)
    monkeypatch.setattr(cli, "open_database", lambda url: db.connect)
    argv = [*cli_arguments("retire", db), "--lock-timeout-ms", "1000", "--statement-timeout-ms", "2000"]
    assert cli.main(argv, env={
        "GPU_MARKETPLACE_PROVISIONING_DATABASE_URL": URL,
        "GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE": ROLE,
    }) == code
    out, err = capsys.readouterr()
    assert "SENTINEL" not in out + err
    assert ("COMMIT_OUTCOME_UNKNOWN" in err) is (code == 3)
