"""Exercise the A-RELAY consumer over TV2's real PostgreSQL B04D store."""

from datetime import timedelta

import pytest
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.relay import Observation, Relay, transaction_hash
from test_a_relay import vector_action
from test_chain_relay_postgres import (  # noqa: F401 - re-export fixtures for pytest discovery
    LANE,
    database,
    engines,
    logins,
    make_relay,
    manager,
    owner,
    relay,
    rolled_out,
    script,
)


def test_live_attempt_restarts_over_b04d_and_rebroadcasts_persisted_bytes(
    manager, relay
) -> None:  # noqa: ANN001
    action = vector_action(p.ActionKind.UPDATE_PROVIDER)
    assert manager.enqueue(action) is p.EnqueueResult.CREATED
    (pending,) = relay.next_pending([action.kind], 1)

    signed: list[bytes] = []
    sent: list[bytes] = []

    def sign(lane, candidate, nonce, previous):  # noqa: ANN001, ANN202
        raw = b"signed:" + bytes([nonce]) + candidate.action_id
        signed.append(raw)
        return raw

    def send(raw: bytes) -> bytes:
        sent.append(raw)
        if len(sent) == 1:
            raise OSError("simulated lost RPC response")
        return transaction_hash(raw)

    first = Relay(
        relay,
        LANE,
        p.SignerRole.REGISTRAR,
        "b04d-relay-test",
        timedelta(seconds=30),
        sign,
        send,
    )

    def observe(item, *, precondition=None):  # noqa: ANN001
        proof = p.FinalizedProof(
            action.deployment,
            action.action_id,
            10,
            b"b" * 32,
            bytes(32),
            None,
            precondition,
        )
        return Observation(LANE, item.action.call_fingerprint(), 0, proof)

    assert first.step(pending, observe(pending)) == "SEND_UNKNOWN"

    persisted, = relay.read_attempts(pending.action_ref)
    assert persisted.outcome == "UNRESOLVED"
    assert persisted.signed_tx == signed[0]
    assert relay.read_lane(LANE).open_action_ref == pending.action_ref

    restarted = Relay(
        relay,
        LANE,
        p.SignerRole.REGISTRAR,
        "b04d-relay-test",
        timedelta(seconds=30),
        lambda *_: pytest.fail("restart must not sign a second transaction"),
        send,
    )
    result = restarted.resume(
        1,
        lambda item: observe(
            item, precondition=p.PreconditionCode.PROVIDER_VERSION_PASSED
        ),
    )

    assert result == "SUBMITTED"
    assert signed == [persisted.signed_tx]
    assert sent == [persisted.signed_tx, persisted.signed_tx]
    (only_attempt,) = relay.read_attempts(pending.action_ref)
    assert only_attempt.attempt_id == persisted.attempt_id
    assert only_attempt.outcome == "UNRESOLVED"
    assert relay.read_action_state(pending.action_ref).state == "PENDING"
    state = relay.read_lane(LANE)
    assert (state.open_action_ref, state.open_nonce, state.next_nonce) == (
        pending.action_ref,
        persisted.nonce,
        persisted.nonce + 1,
    )
