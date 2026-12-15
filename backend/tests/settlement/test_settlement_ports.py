"""B-SETTLE proposed port values (BSET-T-01 to BSET-T-04). Value rules only: no adapter exists."""

import ast
from pathlib import Path
from uuid import uuid4

import pytest

from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey
from gpu_marketplace.settlement import ports as module
from gpu_marketplace.settlement.policy import Decision, HoldReason
from gpu_marketplace.settlement.ports import (
    EscrowRef,
    SettleOutcome,
    SettleResult,
    StoredSettlement,
)

DEPLOYMENT = DeploymentKey(31337, b"\x11" * 20, b"\xdd" * 32)


def test_bset_t_01_escrow_ref_validates_its_values():
    assert EscrowRef(DEPLOYMENT, b"\x01" * 32).escrow_id == b"\x01" * 32
    for bad_id in (b"\x00" * 32, b"\x01" * 31, "01" * 32, None):
        with pytest.raises(ChainValueError):
            EscrowRef(DEPLOYMENT, bad_id)
    with pytest.raises(ChainValueError):
        EscrowRef(("31337", b"", b""), b"\x01" * 32)


@pytest.mark.parametrize("outcome", [SettleOutcome.ENQUEUED, SettleOutcome.ALREADY_RECORDED])
def test_bset_t_02_recorded_outcomes_carry_the_decision(outcome):
    assert SettleResult(outcome, Decision.PAY).decision is Decision.PAY
    with pytest.raises(ChainValueError):
        SettleResult(outcome)
    with pytest.raises(ChainValueError):
        SettleResult(outcome, 1)  # an int is not a Decision


def test_bset_t_02_held_outcome_carries_only_its_reason():
    assert SettleResult(SettleOutcome.HELD, hold=HoldReason.DISPUTE_OPEN).hold is HoldReason.DISPUTE_OPEN
    with pytest.raises(ChainValueError):
        SettleResult(SettleOutcome.HELD)
    with pytest.raises(ChainValueError):
        SettleResult(SettleOutcome.HELD, Decision.PAY, HoldReason.DISPUTE_OPEN)


@pytest.mark.parametrize(
    "outcome", [SettleOutcome.NOT_FUNDED, SettleOutcome.NOT_TERMINAL, SettleOutcome.NOT_FOUND]
)
def test_bset_t_02_refusals_carry_nothing(outcome):
    assert SettleResult(outcome).decision is None
    with pytest.raises(ChainValueError):
        SettleResult(outcome, Decision.REFUND)
    with pytest.raises(ChainValueError):
        SettleResult(outcome, hold=HoldReason.DISPUTE_OPEN)


def test_bset_t_02_conflict_may_name_the_stored_decision():
    assert SettleResult(SettleOutcome.CONFLICT).decision is None
    assert SettleResult(SettleOutcome.CONFLICT, Decision.REFUND).decision is Decision.REFUND


def test_bset_t_03_stored_settlement_validates_its_values():
    stored = StoredSettlement(uuid4(), uuid4(), b"\x02" * 32, Decision.REFUND)
    assert stored.decision is Decision.REFUND
    with pytest.raises(ChainValueError):
        StoredSettlement(uuid4(), uuid4(), b"\x00" * 32, Decision.REFUND)
    with pytest.raises(ChainValueError):
        StoredSettlement(uuid4(), uuid4(), b"\x02" * 32, 2)
    with pytest.raises(ChainValueError):
        StoredSettlement("not-a-uuid", uuid4(), b"\x02" * 32, Decision.PAY)


def test_bset_t_04_port_module_imports_no_persistence_or_network():
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not {name for name in imported if name.split(".")[0] in {"sqlalchemy", "psycopg", "httpx", "boto3"}}
    assert not {name for name in imported if name.startswith("gpu_marketplace.repositories")}
    assert not {name for name in imported if name.startswith("gpu_marketplace.domain")}
