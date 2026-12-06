"""Native check of reconciliation after a COMMIT that raised a non-SQLAlchemy exception.

The failure is injected around a real transaction of a temporary test role on the disposable cluster, before
or after PostgreSQL's COMMIT. It is not a real network loss and not least-privilege evidence.
"""

from __future__ import annotations

import pytest
from sqlalchemy.engine import Engine

from gpu_marketplace.key_provisioning.service import KeyLifecycleError, WorkerKeyLifecycleV1
from key_lifecycle_fakes import material
from key_lifecycle_roles import writer_connect
from test_key_lifecycle_postgres import _ROLE, active_keys, new_worker, service, writer_role  # noqa: F401
from test_phase2_role_grants_postgres import r1_database, r2_database  # noqa: F401


class _FailingCommit:
    def __init__(self, transaction, failure, landed) -> None:
        self._transaction, self._failure, self._landed = transaction, failure, landed

    def commit(self):
        if self._landed:
            self._transaction.commit()
        raise self._failure("injected at COMMIT")

    def rollback(self):
        self._transaction.rollback()


class _Connection:
    def __init__(self, connection, failure, landed) -> None:
        self._connection, self._failure, self._landed = connection, failure, landed

    def begin(self):
        return _FailingCommit(self._connection.begin(), self._failure, self._landed)

    def __getattr__(self, name):
        return getattr(self._connection, name)


def failing_once(owner: Engine, failure, *, landed: bool) -> WorkerKeyLifecycleV1:
    """The first connection fails at COMMIT; the reconciliation connection is ordinary."""
    opened = []
    writer = writer_connect(owner, _ROLE[-1])

    def connect():
        opened.append(None)
        connection = writer()
        return _Connection(connection, failure, landed) if len(opened) == 1 else connection

    return service(owner, connect)


@pytest.mark.parametrize("failure", [RuntimeError, OSError])
@pytest.mark.parametrize("landed", [True, False], ids=["landed", "not-landed"])
def test_register_and_retire_are_reconciled_from_postgresql(r2_database: Engine, failure, landed) -> None:
    item = material(new_worker(r2_database))
    lifecycle = failing_once(r2_database, failure, landed=landed)
    if landed:
        assert lifecycle.register(item).outcome == "ALREADY_REGISTERED"
    else:
        with pytest.raises(KeyLifecycleError) as unknown:
            lifecycle.register(item)
        assert unknown.value.code == "COMMIT_OUTCOME_UNKNOWN"
        assert active_keys(r2_database, item.worker_id) == set()
        service(r2_database).register(item)  # the operator's explicit second run
    assert active_keys(r2_database, item.worker_id) == {item.key_id}

    lifecycle = failing_once(r2_database, failure, landed=landed)
    if landed:
        result = lifecycle.retire(item.worker_id, item.key_id)
        assert (result.outcome, result.reconciled) == ("RETIRED", True)
        assert active_keys(r2_database, item.worker_id) == set()
    else:
        with pytest.raises(KeyLifecycleError) as unknown:
            lifecycle.retire(item.worker_id, item.key_id)
        assert unknown.value.code == "COMMIT_OUTCOME_UNKNOWN"
        assert active_keys(r2_database, item.worker_id) == {item.key_id}
