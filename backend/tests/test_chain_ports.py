"""B-FIN-SCHEMA port value types (PROPOSED interface, §5 of TV2_B_FIN_SCHEMA_INTERFACE.md).

Pure tests: no database. They pin the value rules consumers can rely on and the operation names of each port.
"""

from __future__ import annotations

import ast
import inspect
from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, datetime, timedelta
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
        (index.ChainIndexStore, ("read_checkpoint", "start_stream", "read_initialization", "apply_finalized", "quarantine", "read_batch")),
        (relay.ChainActionStore, ("enqueue", "read_action")),
        (relay.RelayStore, ("ensure_lane", "claim_lane", "next_pending", "open_attempt", "authorize_send",
                            "record_outcome", "close_action", "quarantine_lane", "quarantine_action",
                            "read_lane", "read_attempt", "read_attempt_by_id", "read_attempts", "read_pending",
                            "read_action_state")),
        (accounts.WalletStore, ("issue_challenge", "load_challenge", "read_binding", "consume_and_bind", "read_challenge")),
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


# --- B04A: TV3 consumer actions on the wallet and faucet ports ------------------------

def challenge(**overrides: object) -> accounts.NewChallenge:
    values: dict[str, object] = {
        "user_id": uuid4(), "chain_id": 31337, "address": ADDRESS, "domain": "gpu.example",
        "purpose": accounts.ChallengePurpose.BIND, "binding_version": 0, "nonce_digest": B32,
        "render": lambda challenge_id, issued_at, expires_at: "message", "ttl": timedelta(minutes=5),
    }
    return accounts.NewChallenge(**(values | overrides))  # type: ignore[arg-type]


def claim(**overrides: object) -> accounts.ClaimRequest:
    values: dict[str, object] = {
        "user_id": uuid4(), "request_key": uuid4(), "request_fingerprint": B32, "binding_id": uuid4(),
        "recipient": ADDRESS, "claim_epoch": 10, "expires_at": 10 * 86400 + 60,
    }
    return accounts.ClaimRequest(**(values | overrides))  # type: ignore[arg-type]


def test_the_challenge_purposes_are_the_signed_words() -> None:
    assert [purpose.value for purpose in accounts.ChallengePurpose] == ["BIND", "REBIND"]


def test_a_challenge_needs_the_binding_version_and_the_message_renderer() -> None:
    assert challenge(binding_version=3, purpose=accounts.ChallengePurpose.REBIND).binding_version == 3
    for change in ({"binding_version": -1}, {"binding_version": True}, {"render": "text"}):
        with pytest.raises(ChainValueError):
            challenge(**change)


def test_consume_takes_the_stored_version_and_has_no_replay_success() -> None:
    assert list(inspect.signature(accounts.WalletStore.consume_and_bind).parameters) == [
        "self", "challenge_id", "user_id",
    ]
    assert {result.value for result in accounts.BindResult} == {
        "BOUND", "NOT_FOUND", "EXPIRED", "CONSUMED", "ADDRESS_IN_USE", "STALE_VERSION",
        "PURPOSE_MISMATCH",
    }


@pytest.mark.parametrize(
    "overrides",
    ({"recipient": bytes(20)}, {"claim_epoch": -1}, {"expires_at": 10 * 86400}, {"expires_at": 11 * 86400 + 1},
     {"expires_at": True}),
)
def test_a_claim_expires_inside_its_epoch(overrides: dict[str, object]) -> None:
    claim(expires_at=11 * 86400)  # the last allowed second
    with pytest.raises(ChainValueError):
        claim(**overrides)


def test_a_claim_action_is_a_mint_whose_action_and_business_ids_are_the_claim_id() -> None:
    mint = action(kind=relay.ActionKind.MINT_CLAIM, decision=None)
    accounts.check_claim_action(mint)
    for change in ({"kind": relay.ActionKind.BIND}, {"business_id": b"\x07" * 32}):
        with pytest.raises(ChainValueError):
            accounts.check_claim_action(replace(mint, **change))


def test_faucet_limits_keep_the_manifest_order_and_a_positive_cooldown() -> None:
    accounts.FaucetLimits(amount=5, cooldown=timedelta(seconds=1), daily_cap=5)
    for change in ({"daily_cap": 4}, {"cooldown": timedelta(0)}):
        with pytest.raises(ChainValueError):
            accounts.FaucetLimits(**({"amount": 5, "cooldown": timedelta(seconds=1), "daily_cap": 5} | change))


def test_eligibility_names_a_time_exactly_for_a_cooldown() -> None:
    until = datetime(2026, 1, 1, tzinfo=UTC)
    accounts.Eligibility(accounts.ReserveResult.COOLDOWN, until)
    accounts.Eligibility(accounts.ReserveResult.RESERVED, None)
    for result, when in ((accounts.ReserveResult.COOLDOWN, None), (accounts.ReserveResult.CAP_REACHED, until),
                         (accounts.ReserveResult.KEY_REUSED, None)):
        with pytest.raises(ChainValueError):
            accounts.Eligibility(result, when)


def test_a_claim_readback_takes_the_token_deployment_and_carries_the_whole_claim() -> None:
    assert list(inspect.signature(accounts.FaucetStore.read_claim).parameters) == [
        "self", "deployment", "user_id", "request_key",
    ]
    assert {field.name for field in fields(accounts.ClaimState)} >= {
        "binding_id", "recipient", "claim_epoch", "expires_at",
    }
    assert [status.value for status in accounts.ClaimStatus] == ["RESERVED", "MINTED", "RELEASED"]


# --- B04D: recovery after a restart --------------------------------------------------

class PersistedRelay:
    """Only what survives a restart: the lane row and the attempt rows, answered by the two reads recovery uses."""

    def __init__(self, lane: relay.LaneState, attempts: tuple[relay.StoredAttempt, ...]) -> None:
        self.lane, self.attempts = lane, attempts

    def read_lane(self, lane: relay.LaneKey) -> relay.LaneState | None:
        return self.lane if lane == self.lane.lane else None

    def read_attempts(self, action_ref):  # noqa: ANN001, ANN201
        return tuple(row for row in self.attempts if row.action_ref == action_ref)


LANE = relay.LaneKey(31337, ADDRESS)


def lane_state(open_nonce: int | None, open_action_ref) -> relay.LaneState:  # noqa: ANN001
    return relay.LaneState(LANE, relay.SignerRole.SETTLEMENT, 9, open_nonce, open_action_ref, None, 2, None, None, 4)


def stored(action_ref, nonce: int, tx: bytes) -> relay.StoredAttempt:  # noqa: ANN001
    return relay.StoredAttempt(uuid4(), action_ref, nonce, tx, B32, "UNRESOLVED", None, None)


def test_a_restart_finds_the_open_attempts_from_the_lane_key_alone() -> None:
    action_ref = uuid4()
    reverted, first, replacement = (
        stored(action_ref, 7, b"old"), stored(action_ref, 8, b"first"), stored(action_ref, 8, b"replacement"),
    )
    store = PersistedRelay(lane_state(8, action_ref), (reverted, first, replacement))

    # nothing but the configured lane is passed in: no attempt id, hash or action ref from the old process
    found = relay.recover_open_attempts(store, relay.LaneKey(31337, ADDRESS))  # type: ignore[arg-type]

    assert found == (first, replacement)
    assert [row.signed_tx for row in found] == [b"first", b"replacement"]


def test_a_free_or_unknown_lane_has_nothing_to_recover() -> None:
    store = PersistedRelay(lane_state(None, None), (stored(uuid4(), 8, b"mined"),))

    assert relay.recover_open_attempts(store, LANE) == ()  # type: ignore[arg-type]
    assert relay.recover_open_attempts(store, relay.LaneKey(1, ADDRESS)) == ()  # type: ignore[arg-type]

def test_the_open_action_is_found_by_reference_when_it_is_outside_the_due_page() -> None:
    wanted = relay.PendingAction(uuid4(), action(), 3, datetime(2026, 1, 2, tzinfo=UTC))
    other = relay.PendingAction(uuid4(), action(action_id=b"\x07" * 32), 1, datetime(2026, 1, 1, tzinfo=UTC))

    class Store(PersistedRelay):
        def next_pending(self, kinds, limit):  # noqa: ANN001, ANN202
            return (other, wanted)[:limit]  # oldest due first; the bounded page never reaches ``wanted``

        def read_pending(self, action_ref):  # noqa: ANN001, ANN202
            return {row.action_ref: row for row in (other, wanted)}.get(action_ref)

    store = Store(lane_state(8, wanted.action_ref), (stored(wanted.action_ref, 8, b"tx"),))
    assert wanted not in store.next_pending((relay.ActionKind.SETTLE,), 1)

    (attempt,) = relay.recover_open_attempts(store, LANE)  # type: ignore[arg-type]

    assert store.read_pending(attempt.action_ref) == wanted
    assert list(inspect.signature(relay.RelayStore.read_pending).parameters) == ["self", "action_ref"]


# --- B04D: typed readback after an unknown commit of an attempt or an outcome ----------

def signed_attempt(**overrides: object) -> relay.SignedAttempt:
    values: dict[str, object] = {
        "action_ref": uuid4(), "nonce": 8, "signed_tx": b"tx", "tx_hash": B32, "replaces": uuid4(),
        "cleared_block_number": 12, "cleared_block_hash": B32,
    }
    return relay.SignedAttempt(**(values | overrides))  # type: ignore[arg-type]


def stored_attempt(attempt: relay.SignedAttempt, **overrides: object) -> relay.StoredAttempt:
    values: dict[str, object] = {
        "attempt_id": uuid4(), "action_ref": attempt.action_ref, "nonce": attempt.nonce,
        "signed_tx": attempt.signed_tx, "tx_hash": attempt.tx_hash, "outcome": "MINED_SUCCESS", "block_number": 20,
        "block_hash": B32, "replaces": attempt.replaces, "cleared_block_number": attempt.cleared_block_number,
        "cleared_block_hash": attempt.cleared_block_hash, "receipt_status": 1, "event": (B32, 0),
    }
    return relay.StoredAttempt(**(values | overrides))  # type: ignore[arg-type]


def test_an_attempt_readback_compares_every_written_field() -> None:
    wanted = signed_attempt()
    inserted: dict[str, object] = {
        "outcome": "UNRESOLVED", "block_number": None, "block_hash": None, "receipt_status": None, "event": None,
    }
    assert stored_attempt(wanted, **inserted).records_attempt(wanted)
    for change in ({"action_ref": uuid4()}, {"nonce": 9}, {"signed_tx": b"other"}, {"tx_hash": b"\x07" * 32},
                   {"replaces": None}, {"cleared_block_number": 13}, {"cleared_block_hash": b"\x07" * 32}):
        assert not stored_attempt(wanted, **(inserted | change)).records_attempt(wanted)
    # a row that is not as inserted is contradictory or already resolved, so it proves nothing here
    for change in ({"outcome": "MINED_SUCCESS"}, {"outcome": "CANNOT_TAKE_EFFECT"}, {"block_number": 20},
                   {"block_hash": B32}, {"receipt_status": 1}, {"event": (B32, 0)}):
        assert not stored_attempt(wanted, **(inserted | change)).records_attempt(wanted)


def test_an_outcome_readback_compares_the_whole_finality() -> None:
    finality = relay.Finality(relay.MinedOutcome.MINED_SUCCESS, 20, B32, 1, (B32, 0))
    wanted = signed_attempt()
    assert stored_attempt(wanted).records_outcome(finality)
    for change in ({"outcome": "UNRESOLVED"}, {"block_number": 21}, {"block_hash": b"\x07" * 32},
                   {"receipt_status": 0}, {"event": (B32, 1)}, {"event": None}):
        assert not stored_attempt(wanted, **change).records_outcome(finality)


def test_an_adapter_that_omits_the_new_fields_proves_nothing() -> None:
    wanted = signed_attempt()
    bare = relay.StoredAttempt(
        uuid4(), wanted.action_ref, wanted.nonce, wanted.signed_tx, wanted.tx_hash, "MINED_SUCCESS", 20, B32
    )
    assert not bare.records_attempt(wanted)
    assert not bare.records_outcome(relay.Finality(relay.MinedOutcome.MINED_SUCCESS, 20, B32, 1, None))


def test_a_legacy_readback_does_not_match_an_initial_attempt_whose_fields_are_all_null() -> None:
    wanted = signed_attempt(replaces=None, cleared_block_number=None, cleared_block_hash=None)
    legacy = relay.StoredAttempt(
        uuid4(), wanted.action_ref, wanted.nonce, wanted.signed_tx, wanted.tx_hash, "UNRESOLVED", None, None
    )
    assert not legacy.records_attempt(wanted)
    complete = replace(
        legacy, replaces=None, cleared_block_number=None, cleared_block_hash=None, receipt_status=None, event=None
    )
    assert complete.records_attempt(wanted)
