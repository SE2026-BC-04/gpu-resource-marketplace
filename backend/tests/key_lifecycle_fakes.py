"""In-memory stand-in for one database connection of the Worker key lifecycle service.

It answers the service's statements from a small state and records their order. It is no
evidence for PostgreSQL locks, constraints, isolation or privileges.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError, OperationalError

from gpu_marketplace.key_provisioning.service import KeyMaterialV1
from gpu_marketplace.result_verification.verifier_v1 import key_registration_message_v1
from key_fixtures_v1 import new_signer

RETIRED = datetime(2026, 11, 1, tzinfo=timezone.utc)
ROLE = "gpm_provision_app"  # the only name the writer accepts (R186-01)


class _Driver(Exception):
    def __init__(self, sqlstate: str | None, constraint: str | None) -> None:
        super().__init__("DRIVER-TEXT-SENTINEL")
        self.sqlstate = sqlstate
        self.diag = SimpleNamespace(constraint_name=constraint)


def integrity_error(constraint: str, statement: str | None = "INSERT") -> IntegrityError:
    return IntegrityError(statement, {"raw": b"PARAMETER-SENTINEL"}, _Driver("23505", constraint))


def connection_lost() -> OperationalError:
    return OperationalError(None, None, _Driver(None, None))


def material(worker_id: UUID | None = None, key_id: UUID | None = None) -> KeyMaterialV1:
    signer = new_signer(key_id or uuid4(), worker_id or uuid4())
    return KeyMaterialV1(
        worker_id=signer.worker_id,
        key_id=signer.key_id,
        public_key_raw=signer.public_key_raw,
        self_check_signature=signer.private_key.sign(
            key_registration_message_v1(signer.worker_id, signer.key_id)
        ),
    )


class FakeDatabase:
    """Rows are ``key_id -> [worker_id, public_key_raw, retired_at]``."""

    def __init__(self, *workers: UUID) -> None:
        self.workers = set(workers)
        self.keys: dict[UUID, list] = {}
        self.running = 0
        self.identity_allowed = True
        self.log: list[str] = []
        self.parameters: list[dict] = []
        self.connects = 0
        self.insert_error: Exception | None = None
        self.commit_error: Exception | None = None
        self.commit_applies = False  # whether a failing COMMIT still made the writes durable

    def add_key(self, item: KeyMaterialV1, *, retired: bool = False) -> None:
        self.workers.add(item.worker_id)
        self.keys[item.key_id] = [item.worker_id, item.public_key_raw, RETIRED if retired else None]

    def connect(self) -> "FakeConnection":
        self.connects += 1
        return FakeConnection(self)


class _Result:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def one_or_none(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return self._rows

    def scalar_one(self):
        return self._rows[0]

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None


class FakeConnection:
    def __init__(self, database: FakeDatabase) -> None:
        self.db = database
        self.pending: list = []

    def begin(self):
        self.db.log.append("BEGIN")
        return self

    def commit(self) -> None:
        self.db.log.append("COMMIT")
        error, self.db.commit_error = self.db.commit_error, None
        if error is None or self.db.commit_applies:
            for apply in self.pending:
                apply()
        self.pending = []
        if error is not None:
            raise error

    def rollback(self) -> None:
        self.db.log.append("ROLLBACK")
        self.pending = []

    def close(self) -> None:
        self.db.log.append("CLOSE")

    def execute(self, statement, parameters=None) -> _Result:
        sql = " ".join(str(statement).split())
        p = dict(parameters or {})
        db = self.db
        db.log.append(sql)
        db.parameters.append(p)
        if sql.startswith(
            ("SELECT current_user = ", "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles r", "SELECT COALESCE(")
        ):
            return _Result([db.identity_allowed])
        if sql.startswith(("SET ", "SELECT pg_catalog.set_config", "SELECT pg_catalog.pg_advisory")):
            return _Result([None])
        if sql.startswith("SELECT id FROM public.workers"):
            return _Result([p["worker_id"]] if p["worker_id"] in db.workers else [])
        if sql.startswith("SELECT worker_id, public_key_raw, retired_at FROM public.worker_public_keys"):
            row = db.keys.get(p["key_id"])
            return _Result([] if row is None else [SimpleNamespace(
                worker_id=row[0], public_key_raw=row[1], retired_at=row[2])])
        if sql.startswith("SELECT key_id FROM public.worker_public_keys"):
            return _Result([
                SimpleNamespace(key_id=key_id) for key_id, row in db.keys.items()
                if row[0] == p["worker_id"] and row[2] is None
            ])
        if sql.startswith("SELECT pg_catalog.count(*) FROM public.jobs"):
            return _Result([db.running])
        if sql.startswith("INSERT INTO public.worker_public_keys"):
            if db.insert_error is not None:
                raise db.insert_error
            self.pending.append(lambda: db.keys.__setitem__(
                p["key_id"], [p["worker_id"], p["public_key_raw"], None]))
            return _Result([])
        if sql.startswith("UPDATE public.worker_public_keys SET retired_at"):
            self.pending.append(lambda: db.keys[p["key_id"]].__setitem__(2, RETIRED))
            return _Result([p["key_id"]])
        raise AssertionError(f"unexpected statement: {sql}")
