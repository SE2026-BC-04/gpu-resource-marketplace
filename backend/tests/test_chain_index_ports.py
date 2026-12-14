from __future__ import annotations

import pytest

from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.chain_index.ports import (
    Bound,
    Checkpoint,
    EscrowChange,
    EscrowProjection,
    EscrowState,
    FinalizedBlock,
    FinalizedEvent,
    Funded,
    InitializationProof,
    InitializationReadback,
    check_initialization_shape,
    expected_initialization_proof,
    initial_escrow_projections,
    initialization_applied,
    initialization_absent,
)


STREAM = DeploymentKey(31337, bytes.fromhex("11" * 20), bytes.fromhex("22" * 32))
BLOCK = FinalizedBlock(0, bytes.fromhex("33" * 32), bytes.fromhex("00" * 32), 100)
ESCROW = bytes.fromhex("44" * 32)
TX_FUND = bytes.fromhex("55" * 32)
TX_BOUND = bytes.fromhex("66" * 32)


def event(tx_hash: bytes, log_index: int) -> FinalizedEvent:
    return FinalizedEvent(tx_hash, log_index, 0, BLOCK.block_hash, (bytes.fromhex("77" * 32),), b"", None, None)


def changes() -> tuple[EscrowChange, ...]:
    return (
        EscrowChange(ESCROW, TX_FUND, 0, Funded(bytes.fromhex("88" * 20), bytes.fromhex("99" * 20), 500, 200)),
        EscrowChange(ESCROW, TX_BOUND, 1, Bound()),
    )


def snapshot(changes_=None) -> InitializationReadback:
    facts = changes() if changes_ is None else changes_
    block_events = (event(TX_FUND, 0), event(TX_BOUND, 1))
    proof = expected_initialization_proof(STREAM, BLOCK, block_events, facts)
    return InitializationReadback(
        Checkpoint(STREAM, 0, BLOCK.block_hash, 0, None), proof
    )


def test_initialization_projects_same_block_funding_then_binding_at_block_zero():
    block_changes = changes()
    block_events = (event(TX_FUND, 0), event(TX_BOUND, 1))

    check_initialization_shape(BLOCK, block_events, block_changes)
    projection, = initial_escrow_projections(block_changes)

    assert projection.state is EscrowState.BOUND
    assert projection.funding_event == (TX_FUND, 0)
    assert projection.binding_event == (TX_BOUND, 1)
    assert projection.terminal_event is None
    assert projection.version == 2


def test_initialization_rejects_projection_change_without_exact_ordered_event():
    block_events = (event(TX_FUND, 0), event(TX_BOUND, 1))
    reversed_changes = tuple(reversed(changes()))

    with pytest.raises(ValueError):
        check_initialization_shape(BLOCK, block_events, reversed_changes)

    with pytest.raises(ValueError):
        check_initialization_shape(BLOCK, block_events[:1], changes())


def test_exact_initialization_readback_requires_checkpoint_block_events_and_projection():
    expected_changes = changes()
    complete = snapshot(expected_changes)

    assert initialization_applied(
        complete, STREAM, BLOCK, complete.proof.events, expected_changes
    )
    assert initialization_absent(InitializationReadback(None, None))

    wrong_projection = EscrowProjection(
        ESCROW, bytes.fromhex("88" * 20), bytes.fromhex("99" * 20), 500, 200,
        EscrowState.FUNDED, (TX_FUND, 0), None, None, 1,
    )
    assert complete.proof is not None
    incomplete_proof = InitializationProof(
        STREAM,
        complete.proof.block,
        complete.proof.events,
        complete.proof.projection_changes,
        (wrong_projection,),
    )
    incomplete = InitializationReadback(complete.checkpoint, incomplete_proof)
    assert not initialization_applied(
        incomplete, STREAM, BLOCK, complete.proof.events, expected_changes
    )
    assert not initialization_absent(incomplete)


def test_duplicate_initialization_projection_is_not_applied_twice():
    expected_changes = changes()
    exact = snapshot(expected_changes)
    assert exact.proof is not None
    assert exact.proof.escrow_projections == initial_escrow_projections(expected_changes)
    assert exact.proof.escrow_projections[0].version == 2
