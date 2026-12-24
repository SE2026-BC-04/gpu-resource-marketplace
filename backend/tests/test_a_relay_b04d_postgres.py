"""Exercise the A-RELAY consumer over TV2's real PostgreSQL B04D store."""

import asyncio
from datetime import timedelta

import pytest
from alembic import command
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.relay import Observation, Relay, transaction_hash
from gpu_marketplace.chain_relay.runtime import create_relay_group_runner
from test_a_relay import LANE, _sign_tx, _validation_context, vector_action
from test_a_relay_runtime import _context, _continue
from test_chain_relay_postgres import (  # noqa: F401 - re-export fixtures for pytest discovery
    RELAY_IDENTITY,
    engines,
    logins,
    PostgresRelayStore,
    manager,
    owner,
    unit,
    rolled_out,
    script,
)


@pytest.fixture
def database(owner, logins, alembic_config):
    # Exercise the current Alembic head, including migration 0031.
    command.upgrade(alembic_config, 'head')
    with owner.connect() as connection:
        assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == (
            "0031_dispute_evidence_version"
        )
    return owner


def test_live_attempt_restarts_over_b04d_and_rebroadcasts_persisted_bytes(
    manager, engines
) -> None:  # noqa: ANN001
    action = vector_action(p.ActionKind.UPDATE_PROVIDER)
    assert manager.enqueue(action) is p.EnqueueResult.CREATED


    signed: list[bytes] = []
    sent: list[bytes] = []

    def matches(wanted, lane, nonce, raw):
        return wanted == action and lane == LANE and nonce == 0 and signed == [raw]

    relay = PostgresRelayStore(unit(engines["relay"], RELAY_IDENTITY), signed_bytes_match=matches)

    (pending,) = relay.next_pending([action.kind], 1)

    def sign(lane, candidate, nonce, previous):  # noqa: ANN001, ANN202
        raw = _sign_tx(lane, candidate, nonce, previous)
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
        validation_context=_validation_context,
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
        validation_context=_validation_context,
    )
    results = []

    async def resume_cycle():
        result = await asyncio.to_thread(
            restarted.resume,
            1,
            lambda item: observe(
                item, precondition=p.PreconditionCode.PROVIDER_VERSION_PASSED
            ),
        )
        results.append(result)

    async def stop_after_cycle(_stop_event):  # noqa: ANN001
        context.stop_event.set()
        return True

    _, context = _context()
    runner = create_relay_group_runner(
        resume_cycle=resume_cycle,
        max_attempts_per_cycle=1,
        wait_before_retry=_continue,
        wait_after_cycle=stop_after_cycle,
    )
    asyncio.run(runner(context))
    result = results[0]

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
