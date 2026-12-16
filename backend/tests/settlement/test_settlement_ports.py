"""B-SETTLE proposed port values and the pure replay rule (BSET-T-01 to BSET-T-06). No adapter exists."""

import ast
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey
from gpu_marketplace.settlement import ports as module
from gpu_marketplace.settlement.policy import Decision, HoldReason
from gpu_marketplace.settlement.ports import (
    EscrowRef,
    ObligationKind,
    SettleOutcome,
    SettleResult,
    StoredSettlement,
    UndecidedObligation,
    replay_outcome,
)

DEPLOYMENT = DeploymentKey(31337, b"\x11" * 20, b"\xdd" * 32)
INTENT = UUID(int=0x1CE)


def stored(decision=Decision.REFUND, *, obligation=INTENT, action_id=b"\x02" * 32):
    return StoredSettlement(obligation, uuid4(), action_id, decision)


def test_bset_t_01_escrow_ref_validates_its_values():
    assert EscrowRef(DEPLOYMENT, b"\x01" * 32).escrow_id == b"\x01" * 32
    for bad_id in (b"\x00" * 32, b"\x01" * 31, "01" * 32, None):
        with pytest.raises(ChainValueError):
            EscrowRef(DEPLOYMENT, bad_id)
    with pytest.raises(ChainValueError):
        EscrowRef(("31337", b"", b""), b"\x01" * 32)


@pytest.mark.parametrize("outcome", [SettleOutcome.ENQUEUED, SettleOutcome.ALREADY_DECIDED])
def test_bset_t_02_recorded_outcomes_carry_the_canonical_settlement(outcome):
    one = stored(Decision.PAY)
    assert SettleResult(outcome, one).settlement is one
    for missing in (None, Decision.PAY, "settlement"):
        with pytest.raises(ChainValueError):
            SettleResult(outcome, missing)


def test_bset_t_02_held_outcome_carries_only_its_reason():
    assert SettleResult(SettleOutcome.HELD, hold=HoldReason.DISPUTE_OPEN).hold is HoldReason.DISPUTE_OPEN
    with pytest.raises(ChainValueError):
        SettleResult(SettleOutcome.HELD)
    with pytest.raises(ChainValueError):
        SettleResult(SettleOutcome.HELD, stored(), HoldReason.DISPUTE_OPEN)


@pytest.mark.parametrize(
    "outcome", [SettleOutcome.NOT_FUNDED, SettleOutcome.NOT_TERMINAL, SettleOutcome.NOT_FOUND, SettleOutcome.EVIDENCE_UNAVAILABLE]
)
def test_bset_t_02_refusals_carry_nothing(outcome):
    assert SettleResult(outcome).settlement is None
    with pytest.raises(ChainValueError):
        SettleResult(outcome, stored())
    with pytest.raises(ChainValueError):
        SettleResult(outcome, hold=HoldReason.DISPUTE_OPEN)


def test_bset_t_02_conflict_may_name_the_stored_settlement():
    assert SettleResult(SettleOutcome.CONFLICT).settlement is None
    one = stored(Decision.PAY)
    assert SettleResult(SettleOutcome.CONFLICT, one).settlement is one
    with pytest.raises(ChainValueError):
        SettleResult(SettleOutcome.CONFLICT, Decision.REFUND)


def test_bset_t_03_stored_settlement_validates_its_values():
    assert stored().decision is Decision.REFUND
    with pytest.raises(ChainValueError):
        stored(action_id=b"\x00" * 32)
    with pytest.raises(ChainValueError):
        StoredSettlement(INTENT, uuid4(), b"\x02" * 32, 2)
    with pytest.raises(ChainValueError):
        StoredSettlement("not-a-uuid", uuid4(), b"\x02" * 32, Decision.PAY)


def test_bset_t_04_undecided_obligation_names_both_kinds_by_intent_id():
    assert {kind.value for kind in ObligationKind} == {"ADMITTED_JOB", "NO_JOB_ABORT"}
    assert UndecidedObligation(INTENT, ObligationKind.NO_JOB_ABORT).intent_id == INTENT
    for bad in ((INTENT, "NO_JOB_ABORT"), ("job", ObligationKind.ADMITTED_JOB), (None, None)):
        with pytest.raises(ChainValueError):
            UndecidedObligation(*bad)


def test_bset_t_05_r290_02_replay_returns_the_canonical_identity_whatever_id_was_proposed():
    """The replay rule has no action-id input: the loser's proposed id cannot reach the answer."""
    assert replay_outcome(None, intent_id=INTENT, verdict=Decision.PAY) is None
    winner = stored(Decision.PAY, action_id=b"\x0a" * 32)
    assert replay_outcome(winner, intent_id=INTENT, verdict=Decision.PAY) is SettleOutcome.ALREADY_DECIDED
    import inspect

    assert set(inspect.signature(replay_outcome).parameters) == {"stored", "intent_id", "verdict"}


@pytest.mark.parametrize("stored_decision", list(Decision))
def test_bset_t_05_r290_02_divergent_decision_or_foreign_obligation_is_a_conflict(stored_decision):
    other = Decision.REFUND if stored_decision is Decision.PAY else Decision.PAY
    assert replay_outcome(stored(stored_decision), intent_id=INTENT, verdict=other) is SettleOutcome.CONFLICT
    foreign = stored(stored_decision, obligation=UUID(int=2))
    assert replay_outcome(foreign, intent_id=INTENT, verdict=stored_decision) is SettleOutcome.CONFLICT


@pytest.mark.parametrize("bad", [(None, Decision.PAY), (INTENT, 1), (str(INTENT), Decision.PAY)])
def test_bset_t_05_replay_refuses_malformed_inputs(bad):
    with pytest.raises(ChainValueError):
        replay_outcome(stored(), intent_id=bad[0], verdict=bad[1])


def test_bset_t_06_port_module_imports_no_persistence_or_network():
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
