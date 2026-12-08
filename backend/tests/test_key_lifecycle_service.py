"""TV3 Worker key lifecycle service: rules, lock order, admission and failure mapping.

Uses an in-memory connection (``key_lifecycle_fakes``): nothing here is database evidence.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

import gpu_marketplace.key_provisioning as package
from gpu_marketplace.key_provisioning.service import (
    KeyLifecycleError,
    WorkerKeyLifecycleV1,
)
from gpu_marketplace.result_verification.verifier_v1 import PublicKeyNotAdmissibleError
from key_fixtures_v1 import OFF_CURVE_KEY, SMALL_ORDER_OR_NONCANONICAL_KEYS
from key_lifecycle_fakes import ROLE, FakeDatabase, connection_lost, integrity_error, material

TIMEOUTS = {"lock_timeout_ms": 1_000, "statement_timeout_ms": 2_000}


def service(db: FakeDatabase) -> WorkerKeyLifecycleV1:
    return WorkerKeyLifecycleV1(db.connect, **TIMEOUTS, expected_db_role=ROLE)


def refused(code: str, call) -> KeyLifecycleError:
    with pytest.raises(KeyLifecycleError) as caught:
        call()
    assert caught.value.code == code
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert "SENTINEL" not in str(caught.value) + repr(caught.value)
    return caught.value


def writes(db: FakeDatabase) -> list[str]:
    return [sql for sql in db.log if sql.startswith(("INSERT", "UPDATE", "DELETE", "TRUNCATE"))]


def index_of(db: FakeDatabase, prefix: str) -> int:
    return next(i for i, sql in enumerate(db.log) if sql.startswith(prefix))


def assert_lock_order(db: FakeDatabase) -> None:
    isolation = index_of(db, "SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
    worker = index_of(db, "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('gpm:worker-key:'")
    key = index_of(db, "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('gpm:worker-key-id'), pg_catalog.hashtext(")
    domain = min(
        i for i, sql in enumerate(db.log)
        if any(table in sql for table in ("FROM public.workers", "worker_public_keys", "FROM public.jobs"))
    )
    assert isolation < worker < key < domain
    assert not any("FOR UPDATE" in sql or "FOR SHARE" in sql for sql in db.log)


# --- register -----------------------------------------------------------------------


def test_register_takes_worker_then_key_lock_before_any_row_and_commits_once() -> None:
    item = material()
    db = FakeDatabase(item.worker_id)
    result = service(db).register(item)
    assert (result.outcome, result.reconciled) == ("REGISTERED", False)
    assert db.keys[item.key_id] == [item.worker_id, item.public_key_raw, None]
    assert_lock_order(db)
    assert db.log.count("COMMIT") == 1 and db.log[-1] == "CLOSE"
    assert [sql.split()[0] for sql in writes(db)] == ["INSERT"]


@pytest.mark.parametrize(
    "over",
    [
        {"public_key_raw": OFF_CURVE_KEY},
        {"public_key_raw": SMALL_ORDER_OR_NONCANONICAL_KEYS["identity"]},
        {"public_key_raw": bytes(31)},
        {"self_check_signature": bytes(64)},
        {"key_id": uuid4()},
    ],
    ids=["off-curve", "identity", "short", "bad-signature", "other-key-id"],
)
@pytest.mark.parametrize("operation", ["register", "rotate"])
def test_a_key_that_fails_admission_never_opens_a_connection(over, operation) -> None:
    item = replace(material(), **over)
    db = FakeDatabase(item.worker_id)
    lifecycle = service(db)
    with pytest.raises(PublicKeyNotAdmissibleError):
        if operation == "register":
            lifecycle.register(item)
        else:
            lifecycle.rotate(item, expected_active_key_id=uuid4())
    assert db.connects == 0 and db.log == []


def test_register_refuses_an_unknown_worker() -> None:
    db = FakeDatabase()
    refused("WORKER_NOT_FOUND", lambda: service(db).register(material()))
    assert writes(db) == [] and "COMMIT" not in db.log


def test_a_second_key_is_added_by_rotation_and_a_third_is_refused() -> None:
    first = material()
    db = FakeDatabase(first.worker_id)
    lifecycle = service(db)
    lifecycle.register(first)
    lifecycle.rotate(material(first.worker_id), expected_active_key_id=first.key_id)
    refused("TOO_MANY_ACTIVE_KEYS", lambda: lifecycle.register(material(first.worker_id)))
    assert len(db.keys) == 2


def test_registering_the_same_facts_again_is_idempotent_and_writes_nothing() -> None:
    item = material()
    db = FakeDatabase()
    db.add_key(item)
    result = service(db).register(item)
    assert result.outcome == "ALREADY_REGISTERED"
    assert writes(db) == []


@pytest.mark.parametrize("change", ["worker", "material"])
def test_a_key_id_with_other_facts_is_a_conflict_and_is_never_edited(change) -> None:
    item = material()
    other = material(item.worker_id if change == "material" else None, item.key_id)
    db = FakeDatabase(other.worker_id)
    db.add_key(item)
    before = list(db.keys[item.key_id])
    refused("KEY_ID_CONFLICT", lambda: service(db).register(other))
    assert writes(db) == [] and db.keys[item.key_id] == before


def test_a_retired_key_is_not_registered_again() -> None:
    item = material()
    db = FakeDatabase()
    db.add_key(item, retired=True)
    refused("KEY_RETIRED", lambda: service(db).register(item))
    assert writes(db) == []


@pytest.mark.parametrize(
    "constraint,code",
    [
        ("uq_worker_public_keys_raw", "PUBLIC_KEY_ALREADY_REGISTERED"),
        ("pk_worker_public_keys", "KEY_ID_CONFLICT"),
        ("uq_worker_public_keys_worker_id_key_id", "KEY_ID_CONFLICT"),
        ("some_other_constraint", "DATABASE_UNAVAILABLE"),
    ],
)
@pytest.mark.parametrize("where", ["insert", "commit"])
def test_constraint_violations_are_typed_redacted_and_write_nothing(constraint, code, where) -> None:
    item = material()
    db = FakeDatabase(item.worker_id)
    if where == "insert":
        db.insert_error = integrity_error(constraint)
    else:
        db.commit_error = integrity_error(constraint, statement=None)
    refused(code, lambda: service(db).register(item))
    assert db.keys == {} and db.log[-1] == "CLOSE" and db.connects == 1


# --- unknown COMMIT -----------------------------------------------------------------


def test_an_unknown_commit_that_landed_is_reconciled_by_key_id_as_registered() -> None:
    item = material()
    db = FakeDatabase(item.worker_id)
    db.commit_error, db.commit_applies = connection_lost(), True
    result = service(db).register(item)
    assert (result.outcome, result.reconciled) == ("ALREADY_REGISTERED", True)
    assert len(writes(db)) == 1 and db.connects == 2


def test_an_unknown_commit_that_did_not_land_is_not_retried() -> None:
    item = material()
    db = FakeDatabase(item.worker_id)
    db.commit_error = connection_lost()
    refused("COMMIT_OUTCOME_UNKNOWN", lambda: service(db).register(item))
    assert len(writes(db)) == 1 and db.keys == {} and db.connects == 2


def test_an_unknown_commit_that_finds_other_facts_is_a_conflict() -> None:
    item = material()
    other = material(item.worker_id, item.key_id)
    db = FakeDatabase(item.worker_id)

    def connect():
        if db.connects == 1:  # the reconciliation connection finds someone else's row
            db.add_key(other)
        return db.connect()

    db.commit_error = connection_lost()
    lifecycle = WorkerKeyLifecycleV1(connect, **TIMEOUTS, expected_db_role=ROLE)
    refused("KEY_ID_CONFLICT", lambda: lifecycle.register(item))
    assert len(writes(db)) == 1


def test_a_failed_reconciliation_read_stays_unknown() -> None:
    item = material()
    db = FakeDatabase(item.worker_id)
    db.commit_error, db.commit_applies = connection_lost(), True

    def connect():
        if db.connects == 1:
            raise connection_lost()
        return db.connect()

    lifecycle = WorkerKeyLifecycleV1(connect, **TIMEOUTS, expected_db_role=ROLE)
    refused("COMMIT_OUTCOME_UNKNOWN", lambda: lifecycle.register(item))


def test_an_unknown_retire_commit_is_reconciled_from_retired_at() -> None:
    item = material()
    db = FakeDatabase()
    db.add_key(item)
    db.commit_error, db.commit_applies = connection_lost(), True
    result = service(db).retire(item.worker_id, item.key_id)
    assert (result.outcome, result.reconciled) == ("RETIRED", True)

    other = material()
    db.add_key(other)
    db.commit_error, db.commit_applies = connection_lost(), False
    refused("COMMIT_OUTCOME_UNKNOWN", lambda: service(db).retire(other.worker_id, other.key_id))


# --- rotate and retire --------------------------------------------------------------


def two_keys():
    k1 = material()
    k2 = material(k1.worker_id)
    db = FakeDatabase()
    db.add_key(k1)
    return db, k1, k2


def test_rotate_registers_k2_beside_k1_which_stays_active() -> None:
    db, k1, k2 = two_keys()
    result = service(db).rotate(k2, expected_active_key_id=k1.key_id)
    assert result.outcome == "REGISTERED"
    assert db.keys[k1.key_id][2] is None and db.keys[k2.key_id][2] is None
    assert_lock_order(db)


def test_rotate_refuses_when_the_active_set_is_not_the_expected_k1() -> None:
    db, _k1, k2 = two_keys()
    refused("UNEXPECTED_ACTIVE_KEYS", lambda: service(db).rotate(k2, expected_active_key_id=uuid4()))
    assert writes(db) == []


def test_completing_a_rotation_retires_only_k1_by_setting_retired_at() -> None:
    db, k1, k2 = two_keys()
    db.add_key(k2)
    facts = list(db.keys[k1.key_id][:2])
    result = service(db).complete_rotation(
        k1.worker_id, k1.key_id, keep_key_id=k2.key_id, signer_self_check_passed=True
    )
    assert result.outcome == "RETIRED"
    assert db.keys[k1.key_id][:2] == facts and db.keys[k1.key_id][2] is not None
    assert db.keys[k2.key_id][2] is None
    assert_lock_order(db)
    (update,) = writes(db)
    assert update.startswith("UPDATE public.worker_public_keys SET retired_at = pg_catalog.clock_timestamp() WHERE")
    assert "retired_at IS NULL" in update


@pytest.mark.parametrize("passed", [False, None, 1, "yes"])
def test_completing_a_rotation_needs_the_signer_self_check_result(passed) -> None:
    db, k1, k2 = two_keys()
    db.add_key(k2)
    refused(
        "SIGNER_SELF_CHECK_REQUIRED",
        lambda: service(db).complete_rotation(
            k1.worker_id, k1.key_id, keep_key_id=k2.key_id, signer_self_check_passed=passed
        ),
    )
    assert db.connects == 0


@pytest.mark.parametrize("keep", ["unrelated", "same-as-retired"])
def test_completing_a_rotation_needs_exactly_the_expected_pair(keep) -> None:
    db, k1, k2 = two_keys()
    db.add_key(k2)
    keep_id = k1.key_id if keep == "same-as-retired" else uuid4()
    refused(
        "UNEXPECTED_ACTIVE_KEYS",
        lambda: service(db).complete_rotation(
            k1.worker_id, k1.key_id, keep_key_id=keep_id, signer_self_check_passed=True
        ),
    )
    assert writes(db) == []


def test_a_plain_retire_cannot_end_a_rotation() -> None:
    db, k1, k2 = two_keys()
    db.add_key(k2)
    refused("UNEXPECTED_ACTIVE_KEYS", lambda: service(db).retire(k1.worker_id, k1.key_id))
    assert writes(db) == []


@pytest.mark.parametrize("completing", [False, True], ids=["plain", "rotation"])
def test_retire_is_refused_while_the_worker_has_a_running_job(completing) -> None:
    db, k1, k2 = two_keys()
    if completing:
        db.add_key(k2)
    db.running = 1
    lifecycle = service(db)
    if completing:
        call = lambda: lifecycle.complete_rotation(  # noqa: E731
            k1.worker_id, k1.key_id, keep_key_id=k2.key_id, signer_self_check_passed=True
        )
    else:
        call = lambda: lifecycle.retire(k1.worker_id, k1.key_id)  # noqa: E731
    refused("JOB_RUNNING", call)
    assert writes(db) == []
    assert index_of(db, "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended") < index_of(
        db, "SELECT pg_catalog.count(*) FROM public.jobs"
    )


def test_retire_is_idempotent_and_never_rewrites_retired_at() -> None:
    item = material()
    db = FakeDatabase()
    db.add_key(item, retired=True)
    db.running = 1
    assert service(db).retire(item.worker_id, item.key_id).outcome == "ALREADY_RETIRED"
    assert writes(db) == []


@pytest.mark.parametrize("case", ["absent", "other-worker"])
def test_retire_refuses_a_key_the_worker_does_not_own(case) -> None:
    item = material()
    db = FakeDatabase()
    db.add_key(item)
    worker_id = uuid4() if case == "other-worker" else item.worker_id
    key_id = uuid4() if case == "absent" else item.key_id
    refused("KEY_NOT_FOUND", lambda: service(db).retire(worker_id, key_id))
    assert writes(db) == []


# --- construction and hygiene -------------------------------------------------------


@pytest.mark.parametrize("missing", ["lock_timeout_ms", "statement_timeout_ms"])
def test_timeouts_are_required_and_positive(missing) -> None:
    db = FakeDatabase()
    with pytest.raises(TypeError):
        WorkerKeyLifecycleV1(db.connect, expected_db_role=ROLE, **{k: v for k, v in TIMEOUTS.items() if k != missing})
    with pytest.raises(ValueError):
        WorkerKeyLifecycleV1(db.connect, expected_db_role=ROLE, **{**TIMEOUTS, missing: 0})


def test_key_material_repr_shows_no_key_or_signature() -> None:
    item = material()
    assert "public_key_raw" not in repr(item) and "self_check_signature" not in repr(item)


def test_the_package_contains_no_delete_or_truncate_and_no_private_key_type() -> None:
    sources = "".join(path.read_text("utf-8") for path in Path(package.__file__).parent.glob("*.py"))
    for forbidden in ("DELETE", "TRUNCATE", ".delete(", "Ed25519PrivateKey"):
        assert forbidden not in sources
