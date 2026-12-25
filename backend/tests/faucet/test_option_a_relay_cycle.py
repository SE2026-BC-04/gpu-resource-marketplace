from __future__ import annotations

import asyncio
from dataclasses import replace
from unittest.mock import Mock, patch
from uuid import UUID

import pytest
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.relay import PendingRelaySend, Relay, transaction_hash
from gpu_marketplace.chain_relay.runtime import (
    RelayManagerUowUnresolved,
    run_manager_verified_relay_cycle,
)
from gpu_marketplace.repositories.faucet import NotVerified, VerifiedReservation
from test_a_relay import (
    CLAIM as RELAY_CLAIM,
)
from test_a_relay import (
    ITEM as RELAY_ITEM,
)
from test_a_relay import (
    LANE as RELAY_LANE,
)
from test_a_relay import (
    PROOF as RELAY_PROOF,
)
from test_a_relay import (
    STATE as RELAY_STATE,
)
from test_a_relay import (
    VIEW as RELAY_VIEW,
)
from test_a_relay import (
    _validation_context,
    _binding_for,
    vector_action,
)
from test_a_relay import relay as _relay


@pytest.fixture
def relay_fixture():
    return _relay.__wrapped__()


def test_selection_keeps_recovered_open_action_exclusive(relay_fixture):
    relay_fixture.store.read_lane.return_value = replace(
        RELAY_STATE,
        open_nonce=4,
        open_action_ref=RELAY_ITEM.action_ref,
    )
    relay_fixture.store.read_pending.return_value = RELAY_ITEM

    with patch(
        "gpu_marketplace.chain_relay.relay.p.recover_open_attempts", return_value=True
    ) as recover:
        selection = relay_fixture.select_pending(4)

    assert selection.items == (RELAY_ITEM,)
    assert selection.open_attempt is True
    recover.assert_called_once_with(relay_fixture.store, RELAY_LANE)
    relay_fixture.store.next_pending.assert_not_called()


class FakeVerifier:
    def __init__(self, results, events=None):
        self.results = list(results)
        self.calls = []
        self.events = events

    async def verify_reservation(self, obligation_id, action_id, deployment):
        self.calls.append((obligation_id, action_id, deployment))
        if self.events is not None:
            self.events.append("verify")
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _mint_case(relay):
    action = vector_action(p.ActionKind.MINT_CLAIM)
    lane = p.LaneKey(action.deployment.chain_id, RELAY_LANE.signer)
    pending = replace(RELAY_ITEM, action=action)
    view = replace(
        RELAY_VIEW,
        lane=lane,
        fingerprint=action.call_fingerprint(),
        proof=replace(
            RELAY_PROOF, deployment=action.deployment, action_id=action.action_id
        ),
    )
    relay.store.read_lane.return_value = replace(
        RELAY_STATE, lane=lane, role=p.SignerRole.FAUCET_MINTER
    )
    relay.store.claim_lane.return_value = replace(RELAY_CLAIM, lane=lane)
    relay.store.read_action_state.return_value = p.ActionState(
        pending.action_ref, "PENDING", pending.version, None
    )
    relay.store.read_attempts.return_value = ()
    relay.store.next_pending.return_value = (pending,)
    candidate = replace(
        relay,
        lane=lane,
        role=p.SignerRole.FAUCET_MINTER,
        validation_context=_validation_context,
        manifest_binding=_binding_for(action),
    )
    return candidate, pending, view


def _verified(pending):
    return VerifiedReservation(
        pending.action.obligation_id,
        pending.action.action_id,
        pending.action.deployment,
    )


def _persisting_store(candidate, pending, events):
    store = candidate.store
    initial_state = store.read_lane.return_value

    def persist(_claim, attempt):
        events.append("persist")
        saved = p.StoredAttempt(
            UUID(int=902),
            attempt.action_ref,
            attempt.nonce,
            attempt.signed_tx,
            attempt.tx_hash,
            "UNRESOLVED",
            None,
            None,
            replaces=attempt.replaces,
            cleared_block_number=attempt.cleared_block_number,
            cleared_block_hash=attempt.cleared_block_hash,
            receipt_status=None,
            event=None,
        )
        store.read_attempts.return_value = (saved,)
        store.read_attempt.return_value = saved
        store.read_lane.return_value = replace(
            initial_state,
            open_nonce=attempt.nonce,
            open_action_ref=pending.action_ref,
            next_nonce=attempt.nonce + 1,
        )
        return p.OpenedAttempt(p.OpenAttemptResult.OPENED, saved.attempt_id)

    def authorize(_claim, attempt_id):
        events.append("authorize")
        saved = store.read_attempt.return_value
        assert attempt_id == saved.attempt_id
        return p.SendAuthorization(saved.signed_tx, None)

    store.open_attempt.side_effect = persist
    store.authorize_send.side_effect = authorize
    candidate = replace(
        candidate,
        send=Mock(
            side_effect=lambda raw: events.append("send") or transaction_hash(raw)
        ),
    )
    return candidate


def test_option_a_verifies_exact_item_before_persist_then_rechecks_before_send(
    relay_fixture,
):
    async def scenario() -> None:
        events = []
        candidate, pending, view = _mint_case(relay_fixture)
        candidate = _persisting_store(candidate, pending, events)
        verifier = FakeVerifier((_verified(pending), _verified(pending)), events)

        result = await run_manager_verified_relay_cycle(
            relay=candidate,
            reservation_verifier=verifier,
            limit=1,
            observe=lambda item: view,
        )

        assert result == "SUBMITTED"
        assert events == ["verify", "persist", "verify", "authorize", "send"]
        assert verifier.calls == [
            (
                pending.action.obligation_id,
                pending.action.action_id,
                pending.action.deployment,
            ),
            (
                pending.action.obligation_id,
                pending.action.action_id,
                pending.action.deployment,
            ),
        ]
        candidate.store.open_attempt.assert_called_once()
        candidate.store.authorize_send.assert_called_once()

    asyncio.run(scenario())


def test_mismatched_or_unavailable_first_verification_never_opens_attempt(
    relay_fixture,
):
    async def scenario(result, expected):
        candidate, _, view = _mint_case(relay_fixture)
        verifier = FakeVerifier((result,))
        answer = await run_manager_verified_relay_cycle(
            relay=candidate,
            reservation_verifier=verifier,
            limit=1,
            observe=lambda item: view,
        )
        assert answer == expected
        candidate.store.open_attempt.assert_not_called()
        candidate.store.authorize_send.assert_not_called()
        candidate.send.assert_not_called()

    wrong = VerifiedReservation(
        UUID(int=999), b"\x44" * 32, RELAY_ITEM.action.deployment
    )
    asyncio.run(scenario(wrong, "VALIDATION_REFUSED"))

    candidate, _, view = _mint_case(relay_fixture)
    verifier = FakeVerifier((NotVerified.UNAVAILABLE,))
    result = asyncio.run(
        run_manager_verified_relay_cycle(
            relay=candidate,
            reservation_verifier=verifier,
            limit=1,
            observe=lambda item: view,
        )
    )
    assert result == "VALIDATION_UNKNOWN"
    candidate.store.open_attempt.assert_not_called()


def test_unknown_fresh_read_after_persistence_never_authorizes_or_sends(relay_fixture):
    async def scenario() -> None:
        events = []
        candidate, pending, view = _mint_case(relay_fixture)
        candidate = _persisting_store(candidate, pending, events)
        verifier = FakeVerifier((_verified(pending), NotVerified.UNAVAILABLE), events)

        result = await run_manager_verified_relay_cycle(
            relay=candidate,
            reservation_verifier=verifier,
            limit=1,
            observe=lambda item: view,
        )

        assert result == "VALIDATION_UNKNOWN"
        assert events == ["verify", "persist", "verify"]
        candidate.store.open_attempt.assert_called_once()
        candidate.store.authorize_send.assert_not_called()
        candidate.send.assert_not_called()

    asyncio.run(scenario())


def test_recovered_open_attempt_gets_fresh_verification_before_authorize_send(
    relay_fixture,
):
    async def scenario() -> None:
        events = []
        candidate, pending, view = _mint_case(relay_fixture)
        raw = candidate.sign(candidate.lane, pending.action, view.nonce, None)
        saved = p.StoredAttempt(
            UUID(int=903),
            pending.action_ref,
            view.nonce,
            raw,
            transaction_hash(raw),
            "UNRESOLVED",
            None,
            None,
            replaces=None,
            cleared_block_number=None,
            cleared_block_hash=None,
            receipt_status=None,
            event=None,
        )
        candidate.store.read_lane.return_value = replace(
            candidate.store.read_lane.return_value,
            open_nonce=view.nonce,
            open_action_ref=pending.action_ref,
            next_nonce=view.nonce + 1,
        )
        candidate.store.read_pending.return_value = pending
        candidate.store.read_attempts.return_value = (saved,)
        candidate.store.authorize_send.side_effect = lambda _claim, _attempt_id: (
            events.append("authorize") or p.SendAuthorization(raw, None)
        )
        candidate.send.side_effect = lambda sent: (
            events.append("send") or transaction_hash(sent)
        )
        verifier = FakeVerifier((_verified(pending), _verified(pending)), events)

        with patch(
            "gpu_marketplace.chain_relay.relay.p.recover_open_attempts",
            return_value=True,
        ):
            result = await run_manager_verified_relay_cycle(
                relay=candidate,
                reservation_verifier=verifier,
                limit=1,
                observe=lambda _item: view,
            )

        assert result == "SUBMITTED"
        assert events == ["verify", "verify", "authorize", "send"]
        candidate.store.open_attempt.assert_not_called()
        candidate.store.authorize_send.assert_called_once_with(
            candidate.store.claim_lane.return_value, saved.attempt_id
        )

    asyncio.run(scenario())


def test_already_finalized_action_can_close_without_a_live_reservation(relay_fixture):
    async def scenario() -> None:
        candidate, pending, view = _mint_case(relay_fixture)
        view = replace(
            view,
            proof=replace(
                view.proof,
                digest_at_block=pending.action.expected_digest,
                event=(b"\xaa" * 32, 0),
            ),
        )
        candidate.store.close_action.return_value = p.CloseResult.CLOSED
        verifier = FakeVerifier((NotVerified.NOT_RESERVED,))

        result = await run_manager_verified_relay_cycle(
            relay=candidate,
            reservation_verifier=verifier,
            limit=1,
            observe=lambda _item: view,
        )

        assert result is p.CloseResult.CLOSED
        candidate.store.close_action.assert_called_once()
        candidate.store.open_attempt.assert_not_called()
        candidate.store.authorize_send.assert_not_called()

    asyncio.run(scenario())


def test_each_advanced_item_gets_its_own_exact_verdict(relay_fixture):
    async def scenario() -> None:
        candidate, first, view = _mint_case(relay_fixture)
        second_action = replace(
            first.action, obligation_id=UUID(int=77), action_id=b"\x77" * 32
        )
        second = replace(first, action_ref=UUID(int=78), action=second_action)
        candidate.store.next_pending.return_value = (first, second)
        verifier = FakeVerifier((_verified(first), _verified(second)))
        seen = []

        def step(_self, item, _view, **_kwargs):
            seen.append(item.action_ref)
            return "WAIT"

        with (
            patch.object(Relay, "step", autospec=True, side_effect=step),
            patch.object(
                Relay, "_can_advance_after_wait", autospec=True, return_value=True
            ),
        ):
            result = await run_manager_verified_relay_cycle(
                relay=candidate,
                reservation_verifier=verifier,
                limit=2,
                observe=lambda _item: view,
            )

        assert result == "WAIT"
        assert seen == [first.action_ref, second.action_ref]
        assert verifier.calls == [
            (
                first.action.obligation_id,
                first.action.action_id,
                first.action.deployment,
            ),
            (
                second.action.obligation_id,
                second.action.action_id,
                second.action.deployment,
            ),
        ]

    asyncio.run(scenario())


def test_second_item_sends_only_with_its_own_fresh_verdict_after_first_wait(
    relay_fixture,
):
    async def scenario() -> None:
        candidate, first, view = _mint_case(relay_fixture)
        second_action = replace(
            first.action, obligation_id=UUID(int=78), action_id=b"\x78" * 32
        )
        second = replace(first, action_ref=UUID(int=79), action=second_action)
        candidate.store.next_pending.return_value = (first, second)
        first_verdict = _verified(first)
        second_verdict = _verified(second)
        verifier = FakeVerifier((first_verdict, second_verdict, second_verdict))
        step_seen = []
        send_seen = []
        pending_send = PendingRelaySend(second, object(), object())

        def step(_self, item, _view, **kwargs):
            step_seen.append((item.action_ref, kwargs["reservation_verification"]))
            return "WAIT" if item.action_ref == first.action_ref else pending_send

        def send_persisted(_self, candidate_send, verification):
            send_seen.append((candidate_send, verification))
            return "SUBMITTED"

        with (
            patch.object(Relay, "step", autospec=True, side_effect=step),
            patch.object(
                Relay, "_can_advance_after_wait", autospec=True, return_value=True
            ),
            patch.object(
                Relay, "send_persisted", autospec=True, side_effect=send_persisted
            ),
        ):
            result = await run_manager_verified_relay_cycle(
                relay=candidate,
                reservation_verifier=verifier,
                limit=2,
                observe=lambda _item: view,
            )

        assert result == "SUBMITTED"
        assert step_seen == [
            (first.action_ref, first_verdict),
            (second.action_ref, second_verdict),
        ]
        assert send_seen == [(pending_send, second_verdict)]
        assert verifier.calls == [
            (first.action.obligation_id, first.action.action_id, first.action.deployment),
            (second.action.obligation_id, second.action.action_id, second.action.deployment),
            (second.action.obligation_id, second.action.action_id, second.action.deployment),
        ]

    asyncio.run(scenario())


def test_second_item_refuses_send_if_fresh_read_returns_first_items_verdict(
    relay_fixture,
):
    async def scenario() -> None:
        candidate, first, view = _mint_case(relay_fixture)
        second_action = replace(
            first.action, obligation_id=UUID(int=80), action_id=b"\x80" * 32
        )
        second = replace(first, action_ref=UUID(int=81), action=second_action)
        candidate.store.next_pending.return_value = (first, second)
        first_verdict = _verified(first)
        second_verdict = _verified(second)
        verifier = FakeVerifier((first_verdict, second_verdict, first_verdict))
        pending_send = PendingRelaySend(second, object(), object())
        step_results = iter(("WAIT", pending_send))

        with (
            patch.object(
                Relay,
                "step",
                autospec=True,
                side_effect=lambda *_args, **_kwargs: next(step_results),
            ),
            patch.object(
                Relay, "_can_advance_after_wait", autospec=True, return_value=True
            ),
            patch.object(Relay, "send_persisted", autospec=True) as send,
        ):
            result = await run_manager_verified_relay_cycle(
                relay=candidate,
                reservation_verifier=verifier,
                limit=2,
                observe=lambda _item: view,
            )

        assert result == "VALIDATION_REFUSED"
        send.assert_not_called()
        assert verifier.calls[-1] == (
            second.action.obligation_id,
            second.action.action_id,
            second.action.deployment,
        )

    asyncio.run(scenario())


def test_cancel_during_verification_does_not_start_relay_step(relay_fixture):
    async def scenario() -> None:
        candidate, _, view = _mint_case(relay_fixture)
        entered = asyncio.Event()

        class BlockingVerifier:
            async def verify_reservation(self, *_args):
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(
            run_manager_verified_relay_cycle(
                relay=candidate,
                reservation_verifier=BlockingVerifier(),
                limit=1,
                observe=lambda _item: view,
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        try:
            try:
                await task
            except asyncio.CancelledError:
                pass
            else:
                raise AssertionError("canceled verification must stop the cycle")
        finally:
            candidate.store.open_attempt.assert_not_called()
            candidate.store.authorize_send.assert_not_called()

    asyncio.run(scenario())


def test_unresolved_manager_report_stops_relay_cycle_instead_of_unknown_verdict(
    relay_fixture,
):
    async def scenario() -> None:
        candidate, _, view = _mint_case(relay_fixture)

        class UnresolvedVerifier:
            async def verify_reservation(self, *_args):
                raise RelayManagerUowUnresolved

        with pytest.raises(RelayManagerUowUnresolved):
            await run_manager_verified_relay_cycle(
                relay=candidate,
                reservation_verifier=UnresolvedVerifier(),
                limit=1,
                observe=lambda _item: view,
            )

        candidate.store.open_attempt.assert_not_called()
        candidate.store.authorize_send.assert_not_called()
        candidate.send.assert_not_called()

    asyncio.run(scenario())


def test_unresolved_second_verdict_keeps_persisted_attempt_and_never_sends(
    relay_fixture,
):
    async def scenario() -> None:
        events = []
        candidate, pending, view = _mint_case(relay_fixture)
        candidate = _persisting_store(candidate, pending, events)
        verifier = FakeVerifier(
            (_verified(pending), RelayManagerUowUnresolved()), events
        )

        with pytest.raises(RelayManagerUowUnresolved):
            await run_manager_verified_relay_cycle(
                relay=candidate,
                reservation_verifier=verifier,
                limit=1,
                observe=lambda _item: view,
            )

        assert events == ["verify", "persist", "verify"]
        candidate.store.open_attempt.assert_called_once()
        candidate.store.authorize_send.assert_not_called()
        candidate.send.assert_not_called()

    asyncio.run(scenario())


def test_cancel_during_post_persist_verification_leaves_attempt_recoverable(
    relay_fixture,
):
    async def scenario() -> None:
        events = []
        candidate, pending, view = _mint_case(relay_fixture)
        candidate = _persisting_store(candidate, pending, events)
        entered_second_verification = asyncio.Event()

        class BlockSecondVerifier:
            def __init__(self) -> None:
                self.calls = 0

            async def verify_reservation(self, *_args):
                self.calls += 1
                events.append("verify")
                if self.calls == 1:
                    return _verified(pending)
                entered_second_verification.set()
                await asyncio.Event().wait()

        verifier = BlockSecondVerifier()
        task = asyncio.create_task(
            run_manager_verified_relay_cycle(
                relay=candidate,
                reservation_verifier=verifier,
                limit=1,
                observe=lambda _item: view,
            )
        )
        await asyncio.wait_for(entered_second_verification.wait(), timeout=1)

        assert verifier.calls == 2
        assert events == ["verify", "persist", "verify"]
        candidate.store.open_attempt.assert_called_once()
        saved = candidate.store.read_attempt.return_value
        assert saved is not None
        assert saved.action_ref == pending.action_ref
        assert saved.tx_hash == transaction_hash(saved.signed_tx)

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        candidate.store.authorize_send.assert_not_called()
        candidate.send.assert_not_called()
        assert candidate.store.read_attempt.return_value == saved
        assert candidate.store.read_attempts.return_value == (saved,)
        candidate.store.read_pending.return_value = pending

        selection = candidate.select_pending(1)
        assert selection.open_attempt is True
        assert selection.items == (pending,)
        candidate.store.read_attempts.assert_any_call(pending.action_ref)

    asyncio.run(scenario())


def test_mint_step_without_verdict_or_guard_fails_closed(relay_fixture):
    candidate, pending, view = _mint_case(relay_fixture)
    candidate = replace(candidate, validation_context=_validation_context)

    result = candidate.step(pending, view)

    assert result == "VALIDATION_REQUIRED"
    candidate.store.open_attempt.assert_not_called()
    candidate.store.authorize_send.assert_not_called()


def test_callback_marker_cannot_replace_reservation_verdict(relay_fixture):
    candidate, pending, view = _mint_case(relay_fixture)

    def context(*args):
        return _validation_context(*args)

    context._faucet_reservation_guard = True
    candidate = replace(candidate, validation_context=context)
    assert candidate.step(pending, view) == "VALIDATION_REQUIRED"
    candidate.store.open_attempt.assert_not_called()
    candidate.store.authorize_send.assert_not_called()


def test_reservation_matching_rejects_untyped_lookalike(relay_fixture):
    from types import SimpleNamespace

    candidate, pending, _view = _mint_case(relay_fixture)
    fake = SimpleNamespace(
        obligation_id=pending.action.obligation_id,
        claim_id=pending.action.action_id,
        deployment=pending.action.deployment,
    )
    assert not candidate._reservation_matches(pending.action, fake)
