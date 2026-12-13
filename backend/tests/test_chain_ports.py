"""B-FIN-SCHEMA port value types (PROPOSED interface, §5 of TV2_B_FIN_SCHEMA_INTERFACE.md).

Pure tests: no database. They pin the value rules consumers can rely on and the operation names of each port.
"""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from uuid import uuid4

import pytest

from gpu_marketplace.chain_accounts import ports as accounts
from gpu_marketplace.chain_index import ports as index
from gpu_marketplace.chain_relay import ports as relay
from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey

B32 = b"\x01" * 32
ADDRESS = b"\x02" * 20
STREAM = DeploymentKey(chain_id=31337, contract=ADDRESS, deployment_id=B32)


def action(**overrides: object) -> relay.NewAction:
    values: dict[str, object] = {
        "deployment": STREAM, "action_id": B32, "kind": relay.ActionKind.SETTLE, "selector": b"\x01\x02\x03\x04",
        "calldata": b"\x01\x02\x03\x04" + B32, "decision": 1, "expected_digest": B32, "business_id": B32,
        "obligation_id": uuid4(),
    }
    return relay.NewAction(**(values | overrides))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "overrides",
    ({"chain_id": -1}, {"chain_id": True}, {"chain_id": 2**63}, {"contract": bytes(20)}, {"contract": ADDRESS + b"x"},
     {"deployment_id": bytes(32)}, {"deployment_id": "01" * 32}),
)
def test_deployment_key_rejects_bad_values(overrides: dict[str, object]) -> None:
    with pytest.raises(ChainValueError):
        replace(STREAM, **overrides)


def test_values_are_frozen() -> None:
    with pytest.raises(FrozenInstanceError):
        STREAM.chain_id = 1  # type: ignore[misc]


@pytest.mark.parametrize("topics", ((), (B32,) * 5, (b"short",)))
def test_event_needs_one_to_four_32_byte_topics(topics: tuple[bytes, ...]) -> None:
    with pytest.raises(ChainValueError):
        index.FinalizedEvent(B32, 0, 1, B32, topics, b"", None, None)


def test_escrow_amount_is_a_positive_uint256() -> None:
    funded = index.Funded(payer=ADDRESS, payee=ADDRESS, amount=2**256 - 1, expires_at=1)
    for amount in (0, 2**256, 1.5, True):
        with pytest.raises(ChainValueError):
            replace(funded, amount=amount)


def test_batch_must_start_after_the_expected_block_and_be_contiguous() -> None:
    blocks = (index.FinalizedBlock(5, B32, B32, 1), index.FinalizedBlock(7, B32, B32, 2))
    with pytest.raises(ChainValueError):
        index.check_batch_shape(expected_block=4, blocks=blocks, events=())
    with pytest.raises(ChainValueError):
        index.check_batch_shape(expected_block=5, blocks=blocks[:1], events=())
    index.check_batch_shape(expected_block=4, blocks=blocks[:1], events=())


def test_batch_events_are_ordered_and_name_a_block_of_the_batch() -> None:
    block = index.FinalizedBlock(5, B32, B32, 1)
    event = index.FinalizedEvent(B32, 1, 5, B32, (B32,), b"", None, None)
    with pytest.raises(ChainValueError):
        index.check_batch_shape(4, (block,), (event, replace(event, log_index=0)))
    with pytest.raises(ChainValueError):
        index.check_batch_shape(4, (block,), (replace(event, block_hash=b"\x09" * 32),))
    index.check_batch_shape(4, (block,), (event,))


@pytest.mark.parametrize("decision", (True, 1.0, 2.0, "1"))
def test_decision_must_be_an_exact_integer(decision: object) -> None:
    with pytest.raises(ChainValueError):
        action(decision=decision)


def test_decision_is_given_exactly_for_settle() -> None:
    action()
    for bad in ({"decision": None}, {"decision": 3}, {"kind": relay.ActionKind.BIND}):
        with pytest.raises(ChainValueError):
            action(**bad)
    action(kind=relay.ActionKind.BIND, decision=None)


def test_calldata_starts_with_the_selector() -> None:
    with pytest.raises(ChainValueError):
        action(calldata=b"\xff" * 36)


def test_call_fingerprint_is_stable_and_depends_on_every_call_field() -> None:
    base = action()
    assert len(base.call_fingerprint()) == 32
    assert base.call_fingerprint() == replace(base).call_fingerprint()
    changes = (
        {"action_id": b"\x07" * 32}, {"expected_digest": b"\x07" * 32}, {"business_id": b"\x07" * 32},
        {"decision": 2}, {"calldata": base.calldata + b"\x00"}, {"obligation_id": uuid4()},
        {"deployment": replace(STREAM, chain_id=1)},
    )
    assert len({replace(base, **change).call_fingerprint() for change in changes} | {base.call_fingerprint()}) == len(changes) + 1


def test_every_kind_belongs_to_exactly_one_signer_role() -> None:
    assert set(relay.SIGNER_ROLE_OF) == set(relay.ActionKind)
    assert set(relay.SIGNER_ROLE_OF.values()) == set(relay.SignerRole)


@pytest.mark.parametrize(
    ("port", "operations"),
    (
        (index.ChainIndexStore, ("read_checkpoint", "start_stream", "apply_finalized", "quarantine", "read_batch")),
        (relay.ChainActionStore, ("enqueue", "read_action")),
        (relay.RelayStore, ("ensure_lane", "claim_lane", "next_pending", "open_attempt", "authorize_send",
                            "record_outcome", "close_action", "quarantine_lane", "quarantine_action",
                            "read_lane", "read_attempt", "read_attempt_by_id",
                            "read_action_state")),
        (accounts.WalletStore, ("issue_challenge", "consume_and_bind", "read_challenge")),
        (accounts.FaucetStore, ("reserve_claim", "finish_claim", "read_claim", "read_claim_by_id")),
    ),
)
def test_each_port_names_its_operations(port: type, operations: tuple[str, ...]) -> None:
    assert {name for name in vars(port) if not name.startswith("_")} == set(operations)


def test_port_modules_import_no_database_rpc_or_api_code() -> None:
    for module in (index, relay, accounts):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        names = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        names |= {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        for banned in ("sqlalchemy", "psycopg", "fastapi", "httpx", "gpu_marketplace.repositories", "gpu_marketplace.common.a_rpc"):
            assert not any(name.startswith(banned) for name in names), (module.__name__, banned)


# --- readback after an unknown commit ------------------------------------------------

def event(block: int = 5, log_index: int = 0, data: bytes = b"") -> index.FinalizedEvent:
    return index.FinalizedEvent(B32, log_index, block, B32, (B32,), data, None, None)


BLOCK = index.FinalizedBlock(5, B32, B32, 1)


def readback(blocks=(BLOCK,), events=(), checkpoint_block: int = 5) -> index.BatchReadback:  # noqa: ANN001
    checkpoint = index.Checkpoint(STREAM, checkpoint_block, B32, 0, None)
    return index.BatchReadback(checkpoint=checkpoint, blocks=blocks, events=events)


def test_a_batch_is_applied_only_when_every_block_and_event_matches() -> None:
    assert index.batch_applied(readback(events=(event(),)), (BLOCK,), (event(),))
    # a checkpoint ahead of the batch is not enough
    assert not index.batch_applied(readback(blocks=(), checkpoint_block=9), (BLOCK,), ())
    other = replace(BLOCK, block_hash=b"\x09" * 32)
    assert not index.batch_applied(readback(blocks=(other,)), (BLOCK,), ())
    assert not index.batch_applied(readback(events=(event(data=b"x"),)), (BLOCK,), (event(),))
    assert not index.batch_applied(readback(events=()), (BLOCK,), (event(),))
    assert not index.batch_applied(readback(events=(event(), event(log_index=1))), (BLOCK,), (event(),))


def test_an_action_readback_is_the_same_action_only_by_its_whole_identity() -> None:
    wanted = action()
    stored = relay.StoredAction(
        action_ref=uuid4(), deployment=wanted.deployment, action_id=wanted.action_id, kind=wanted.kind,
        expected_digest=wanted.expected_digest, obligation_id=wanted.obligation_id,
        call_fingerprint=wanted.call_fingerprint(),
    )
    assert stored.records(wanted)
    for change in ({"call_fingerprint": B32}, {"expected_digest": b"\x07" * 32}, {"obligation_id": uuid4()},
                   {"kind": relay.ActionKind.BIND}, {"action_id": b"\x07" * 32}):
        assert not replace(stored, **change).records(wanted)
