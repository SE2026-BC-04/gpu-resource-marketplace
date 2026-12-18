"""The service's intents go through TV2's own preparation store, on a FAKE transaction.

The store compares ``ProviderKind`` by identity to choose the wallet lock and INSERT or UPDATE, so these cases show
which statements each of the four kinds reaches. No database runs: nothing here is evidence about SQL, guards or locks.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.providers import ports, service
from gpu_marketplace.providers.ports import ProviderRecord
from gpu_marketplace.providers.service import ProviderRegistrationService, lawful_no_event_close
from gpu_marketplace.repositories import provider_registrations as canonical
from gpu_marketplace.repositories.unit_of_work import Committed

from .test_provider_service import (
    REF,
    REGISTRY,
    ROW,
    USER,
    WALLET,
    DisposableBindings,
    DisposableWorkers,
)


class FakeTransaction:
    """Records each statement and answers the store's readback from what the store wrote."""

    def __init__(self) -> None:
        self.statements: list[tuple[str, dict]] = []
        self.written: dict = {}
        self.record: ProviderRecord | None = None

    def execute(self, statement, params):
        sql = str(statement)
        self.statements.append((sql, params))
        if sql.startswith(("INSERT", "UPDATE")):
            self.written = params
        if statement is canonical._ROW_FOR_WORKER and self.record is None:
            return SimpleNamespace(first=lambda: None)
        row = SimpleNamespace(
            id=ROW,
            provider_ref=REF,
            chain_version=3,
            chain_active=True if self.record is None else self.record.state.chain_active,
            wallet=WALLET,
            wallet_binding_id=None,
            wallet_binding_version=None,
            version=2,
            pending_action_id=self.written.get("action"),
            pending_kind=self.written.get("kind"),
            pending_action_digest=self.written.get("digest"),
            pending_expected_version=self.written.get("expected"),
            pending_binding_id=self.written.get("binding"),
            pending_binding_version=self.written.get("bversion"),
            pending_wallet=self.written.get("wallet"),
        )
        return SimpleNamespace(first=lambda: row, scalar_one_or_none=lambda: USER, rowcount=1)


class FakeUnitOfWork:
    def __init__(self) -> None:
        self.transaction = FakeTransaction()

    def write(self, body):
        return Committed(body(self.transaction))

    def read(self, body):
        return body(self.transaction)


def test_the_service_uses_the_types_of_the_store():
    for name in ("ProviderKind", "PendingIntent", "ProviderState", "ProviderRecord"):
        assert getattr(ports, name) is getattr(canonical, name)
    assert service.ProviderKind is canonical.ProviderKind
    assert service.PendingIntent is canonical.PendingIntent


@pytest.mark.parametrize("operation", ["register", "update", "deactivate", "reactivate"])
def test_each_kind_takes_its_own_path_in_the_store(operation):
    record = None
    if operation != "register":
        state = canonical.ProviderState(ROW, 3, operation != "reactivate", WALLET, None, None, None, 1)
        record = ProviderRecord(REF, state)
    unit = FakeUnitOfWork()
    unit.transaction.record = record
    store = canonical.PostgresProviderPreparationStore(unit)
    bindings = DisposableBindings()
    actions = []

    def enqueue_action(transaction, action):
        actions.append(action)
        return service.EnqueueResult.CREATED

    subject = ProviderRegistrationService(
        REGISTRY,
        workers=DisposableWorkers(),
        bindings=bindings,
        authority=store,
        worker_is_held=lambda transaction, worker_id: False,
        enqueue_action=enqueue_action,
    )
    method = getattr(subject, operation)
    principal = AuthenticatedPrincipal(USER, "WORKER")
    accepted = method(principal) if operation == "register" else method(principal, expected_version=3)

    statements = unit.transaction.statements
    wallet_locks = [params for _, params in statements if str(params.get("name", "")).startswith("wallet:")]
    (write,) = [sql for sql, _ in statements if sql.startswith(("INSERT", "UPDATE"))]
    written = unit.transaction.written

    assert accepted.kind is canonical.ProviderKind(operation.upper())
    assert write.split()[0] == ("INSERT" if operation == "register" else "UPDATE")
    assert [action.action_id for action in actions] == [accepted.action_id] == [written["action"]]
    assert written["kind"] == operation.upper()
    if operation == "deactivate":
        assert wallet_locks == [] and bindings.calls == []
        assert (written["binding"], written["bversion"], written["wallet"]) == (None, None, None)
    else:
        assert len(wallet_locks) == 1
        assert written["wallet"] == WALLET


def test_the_no_event_evidence_of_the_store_closes_exactly_its_own_intent():
    intent = canonical.PendingIntent(canonical.ProviderKind.DEACTIVATE, b"\x01" * 32, b"\x02" * 32, 3, None, None, None)
    row = SimpleNamespace(
        id=ROW,
        worker_id=USER,
        pending_kind="DEACTIVATE",
        pending_action_id=intent.action_id,
        pending_action_digest=intent.action_digest,
        pending_expected_version=intent.expected_version,
    )
    unit = FakeUnitOfWork()
    unit.transaction.execute = lambda statement, params: SimpleNamespace(first=lambda: row)
    store = canonical.PostgresProviderPreparationStore(unit)

    evidence = store.read_no_event_close(
        row_id=ROW, stream=REGISTRY, action_id=intent.action_id, action_digest=intent.action_digest
    )

    assert lawful_no_event_close(REGISTRY, ROW, intent, evidence, worker_id=USER) is True
