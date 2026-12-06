"""KL-08 / KL-16, review R04: ``register`` is only for a Worker without an active key.

A second key goes through ``rotate`` with the expected K1, checked under the same locks.
In-memory stand-in: not database evidence.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from gpu_marketplace.key_provisioning import __main__ as cli
from key_lifecycle_fakes import FakeDatabase, connection_lost, material
from test_key_lifecycle_service import refused, service, writes


def _with_k1():
    k1 = material()
    db = FakeDatabase()
    db.add_key(k1)
    return db, k1, material(k1.worker_id)


def test_kl08_register_beside_an_active_key_is_refused_and_writes_nothing() -> None:
    db, _k1, k2 = _with_k1()
    refused("ROTATION_REQUIRED", lambda: service(db).register(k2))
    assert writes(db) == [] and "COMMIT" not in db.log and k2.key_id not in db.keys


def test_kl08_register_is_allowed_again_when_every_key_is_retired() -> None:
    db = FakeDatabase()
    old = material()
    db.add_key(old, retired=True)
    assert service(db).register(material(old.worker_id)).outcome == "REGISTERED"


def test_kl16_the_second_key_goes_through_rotate_with_the_expected_k1() -> None:
    db, k1, k2 = _with_k1()
    refused("UNEXPECTED_ACTIVE_KEYS", lambda: service(db).rotate(k2, expected_active_key_id=uuid4()))
    assert service(db).rotate(k2, expected_active_key_id=k1.key_id).outcome == "REGISTERED"


def test_kl11_repeating_either_committed_key_stays_idempotent_during_a_rotation() -> None:
    db, k1, k2 = _with_k1()
    db.add_key(k2)
    for item in (k1, k2):
        assert service(db).register(item).outcome == "ALREADY_REGISTERED"
    assert writes(db) == []


def test_kl11_an_unknown_first_registration_is_reconciled_not_repeated() -> None:
    item = material()
    db = FakeDatabase(item.worker_id)
    db.commit_error, db.commit_applies = connection_lost(), True
    assert service(db).register(item).reconciled is True
    assert len(writes(db)) == 1 and list(db.keys) == [item.key_id]


def test_kl16_the_cli_help_says_register_is_for_the_first_key(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--help"], env={})
    out = " ".join(capsys.readouterr().out.split())
    assert "register the first key of a Worker with no active key" in out
