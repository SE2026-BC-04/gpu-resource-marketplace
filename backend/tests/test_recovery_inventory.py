"""TV2 read contract ``8023520223``: statement order, and no partial inventory when a later statement fails."""

import pytest

from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.repositories.recovery_inventory import (
    InventoryUnavailable,
    read_recovery_inventory,
)
from gpu_marketplace.repositories.unit_of_work import (
    RELAY_IDENTITY,
    DependencyUnavailable,
)

STREAM = DeploymentKey(31337, b"\x11" * 20, b"\x22" * 32)


class Row:
    def __init__(self, **values):
        self._mapping = values


class Unit:
    _identity = RELAY_IDENTITY

    def __init__(self, *, fail_at=None, reason="FINALIZED_REORG"):
        self.fail_at, self.reason, self.statements = fail_at, reason, []

    def execute(self, statement, parameters):
        self.statements.append(str(statement))
        if len(self.statements) == self.fail_at:
            raise DependencyUnavailable()
        if "FROM indexer_checkpoints" in str(statement):
            return [Row(quarantine_reason=self.reason, generation=1)]
        return []

    def read(self, work):
        return work(self)


def test_the_shared_fence_is_first_and_actions_with_attempts_are_one_statement():
    unit = Unit()
    assert read_recovery_inventory(unit, STREAM).actions == ()
    assert "pg_advisory_xact_lock_shared" in unit.statements[0]
    tables = (
        "indexer_checkpoints",
        "chain_blocks",
        "chain_escrows",
        "chain_events",
        "chain_actions",
    )
    assert [
        next(name for name in tables if name in sql) for sql in unit.statements[1:]
    ] == list(tables)
    assert "chain_tx_attempts" in unit.statements[-1]
    assert not any(
        word in sql
        for sql in unit.statements
        for word in ("signed_tx", "calldata", "FOR UPDATE", "LIMIT")
    )


def test_a_stream_that_is_not_quarantined_reads_nothing_further():
    unit = Unit(reason=None)
    assert read_recovery_inventory(unit, STREAM) is None and len(unit.statements) == 2


@pytest.mark.parametrize("fail_at", range(1, 7))
def test_a_failure_at_any_statement_gives_no_partial_inventory(fail_at):
    with pytest.raises(InventoryUnavailable):
        read_recovery_inventory(Unit(fail_at=fail_at), STREAM)
