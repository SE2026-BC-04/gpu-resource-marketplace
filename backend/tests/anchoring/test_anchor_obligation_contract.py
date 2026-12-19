"""Executable contract of the proposed ``AnchorStore`` port (``anchoring/ports.py``).

``AnchorStoreContract`` is what every store must pass. A store factory is a zero-argument callable that returns an object
with the ``AnchorStore`` methods plus ``restart()`` (a new process over the same durable state) and
``lose_next_commit(after=bool)`` (the next commit raises ``CommitOutcomeUnknown``, keeping or rolling back the write).
TV2's adapter joins by subclassing the contract and overriding the ``factory`` fixture. ``FakeAnchorStore`` (a test-only
in-memory model) is the only subject today; passing here proves the contract is coherent, not any adapter.
"""

from __future__ import annotations

import dataclasses
import re
from uuid import UUID

import pytest
from fake_anchor_store import FakeAnchorStore

from gpu_marketplace.anchoring.commitment_v1 import (
    AnchorContextV1,
    result_commitment_v1,
)
from gpu_marketplace.anchoring.ports import (
    AnchorObligation,
    AnchorPublisher,
    AnchorStateConflict,
    AnchorStatus,
    PublishOutcome,
    PublishResult,
    ReserveOutcome,
    ReserveResult,
    build_publish_action,
)
from gpu_marketplace.chain_relay import ports as relay
from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey

DEPLOYMENT = DeploymentKey(31337, b"\x11" * 20, b"\xdd" * 32)
SALT = b"\x5a" * 32  # secret: must never be stored or published
SIGNATURE = b"\xc3" * 64  # raw receipt part
PAYLOAD = b'{"job":"SECRET-JOB-INTERNAL-ID-0001"}'
JOB_ID = UUID("0a0b0c0d-1111-4222-8333-444455556666")  # an internal id that must never appear
OBLIGATION_ID = UUID("6f1c1f0a-3d0e-4c55-9d0b-0b9a4a6b2f10")
STORED_FIELDS = {"deployment", "anchor_id", "commitment", "scheme_version", "action_id", "obligation_id", "status"}


def make(number: int = 1, **over) -> AnchorObligation:
    values = {
        "deployment": DEPLOYMENT,
        "anchor_id": number.to_bytes(32, "big"),
        "commitment": (0x1000 + number).to_bytes(32, "big"),
        "scheme_version": 1,
        "action_id": (0x2000 + number).to_bytes(32, "big"),
        "obligation_id": UUID(int=0x6F1C1F0A000000000000000000000000 + number),
    }
    values.update(over)
    return AnchorObligation(**values)


class AnchorStoreContract:
    """Subclass and override ``factory`` to run the suite against another store."""

    @pytest.fixture
    def factory(self):
        return FakeAnchorStore

    @pytest.fixture
    def store(self, factory):
        return factory()

    # reserve and replay ------------------------------------------------------------------------------------------

    def test_reserve_then_read_returns_the_same_values(self, store):
        row = make()
        result = store.reserve(row)
        assert result == ReserveResult(ReserveOutcome.RESERVED, row)
        assert store.read(obligation_id=row.obligation_id) == row
        assert store.read(obligation_id=make(2).obligation_id) is None

    def test_equal_reserve_replay_is_idempotent_and_writes_nothing(self, store):
        row = make()
        store.reserve(row)
        again = store.reserve(row)
        assert again.outcome is ReserveOutcome.ALREADY_RESERVED
        assert again.stored == row

    def test_replay_after_a_terminal_move_returns_the_stored_status(self, store):
        row = make()
        store.reserve(row)
        store.mark_published(obligation_id=row.obligation_id)
        again = store.reserve(row)
        assert again.outcome is ReserveOutcome.ALREADY_RESERVED
        assert again.stored.status is AnchorStatus.PUBLISHED

    def test_same_obligation_with_other_values_is_a_conflict_and_rewrites_nothing(self, store):
        row = make()
        store.reserve(row)
        for changed in (
            make(commitment=b"\x77" * 32),
            make(action_id=b"\x78" * 32),
            make(anchor_id=b"\x79" * 32),
        ):
            assert store.reserve(changed).outcome is ReserveOutcome.CONFLICT
        assert store.read(obligation_id=row.obligation_id) == row

    def test_duplicate_anchor_id_under_another_obligation_is_idempotent(self, store):
        first = make(1)
        store.reserve(first)
        second = make(2, anchor_id=first.anchor_id)
        result = store.reserve(second)
        assert result.outcome is ReserveOutcome.DUPLICATE_ANCHOR
        assert result.stored == first
        assert store.read(obligation_id=second.obligation_id) is None
        assert store.reserve(second).outcome is ReserveOutcome.DUPLICATE_ANCHOR  # repeating changes nothing
        assert store.read(obligation_id=first.obligation_id) == first

    def test_reused_action_id_under_another_obligation_is_a_conflict(self, store):
        first = make(1)
        store.reserve(first)
        assert store.reserve(make(2, action_id=first.action_id)).outcome is ReserveOutcome.CONFLICT
        assert store.read(obligation_id=make(2).obligation_id) is None

    # state machine -----------------------------------------------------------------------------------------------

    @pytest.mark.parametrize(
        ("mark", "status"),
        [
            ("mark_published", AnchorStatus.PUBLISHED),
            ("mark_failed", AnchorStatus.FAILED),
            ("mark_duplicate", AnchorStatus.DUPLICATE),
        ],
    )
    def test_each_terminal_move_is_idempotent_and_final(self, store, mark, status):
        row = make()
        store.reserve(row)
        moved = getattr(store, mark)(obligation_id=row.obligation_id)
        assert moved == dataclasses.replace(row, status=status)
        assert getattr(store, mark)(obligation_id=row.obligation_id) == moved
        for other in ("mark_published", "mark_failed", "mark_duplicate"):
            if other != mark:
                with pytest.raises(AnchorStateConflict):
                    getattr(store, other)(obligation_id=row.obligation_id)
        assert store.read(obligation_id=row.obligation_id) == moved

    def test_a_move_never_changes_a_stored_value(self, store):
        row = make()
        store.reserve(row)
        moved = store.mark_published(obligation_id=row.obligation_id)
        assert dataclasses.replace(moved, status=AnchorStatus.RESERVED) == row

    # crash and unknown commit ------------------------------------------------------------------------------------

    def test_crash_between_reserve_and_publish_replays_identical_values(self, store):
        row = make()
        publisher = AnchorPublisher(store)
        assert publisher.reserve(row, funded=True, accepted_signed_result=True).outcome is PublishOutcome.RESERVED
        before = publisher.prepare(obligation_id=row.obligation_id)
        restarted = AnchorPublisher(store.restart())  # nothing but the durable rows survives
        after = restarted.prepare(obligation_id=row.obligation_id)
        assert before.outcome is after.outcome is PublishOutcome.PREPARED
        assert before.action == after.action
        assert before.action.call_fingerprint() == after.action.call_fingerprint()
        assert before.action.calldata == build_publish_action(row).calldata
        assert after.obligation == row

    def test_prepare_does_not_recompute_the_commitment_or_draw_an_action_id(self, store):
        row = make()
        store.reserve(row)
        action = AnchorPublisher(store).prepare(obligation_id=row.obligation_id).action
        assert row.commitment in action.calldata and row.action_id in action.calldata
        assert action.action_id == row.action_id

    def test_unknown_commit_after_the_write_is_resolved_by_readback(self, store):
        row = make()
        store.lose_next_commit(after=True)
        result = AnchorPublisher(store).reserve(row, funded=True, accepted_signed_result=True)
        assert result.outcome is PublishOutcome.RESERVED
        assert result.obligation == row
        assert store.read(obligation_id=row.obligation_id) == row

    def test_unknown_commit_before_the_write_reports_unknown_and_a_retry_with_the_same_identity_succeeds(self, store):
        row = make()
        store.lose_next_commit(after=False)
        publisher = AnchorPublisher(store)
        assert publisher.reserve(row, funded=True, accepted_signed_result=True).outcome is PublishOutcome.COMMIT_UNKNOWN
        assert store.read(obligation_id=row.obligation_id) is None
        assert publisher.reserve(row, funded=True, accepted_signed_result=True).outcome is PublishOutcome.RESERVED

    @pytest.mark.parametrize("after", [True, False])
    def test_unknown_commit_on_a_terminal_move(self, store, after):
        row = make()
        store.reserve(row)
        publisher = AnchorPublisher(store)
        store.lose_next_commit(after=after)
        result = publisher.record_published(obligation_id=row.obligation_id)
        if after:
            assert result.outcome is PublishOutcome.ALREADY_PUBLISHED
        else:
            assert result.outcome is PublishOutcome.COMMIT_UNKNOWN
            assert store.read(obligation_id=row.obligation_id).status is AnchorStatus.RESERVED
            assert (
                publisher.record_published(obligation_id=row.obligation_id).outcome is PublishOutcome.ALREADY_PUBLISHED
            )

    # publisher outcomes ------------------------------------------------------------------------------------------

    @pytest.mark.parametrize(("funded", "accepted"), [(True, False), (False, True), (False, False)])
    def test_no_obligation_is_stored_when_the_policy_does_not_require_one(self, store, funded, accepted):
        row = make()
        result = AnchorPublisher(store).reserve(row, funded=funded, accepted_signed_result=accepted)
        assert result == PublishResult(PublishOutcome.NOT_REQUIRED)
        assert store.read(obligation_id=row.obligation_id) is None

    def test_duplicate_anchor_is_a_typed_terminal_outcome_not_an_error(self, store):
        publisher = AnchorPublisher(store)
        first = make(1)
        publisher.reserve(first, funded=True, accepted_signed_result=True)
        result = publisher.reserve(make(2, anchor_id=first.anchor_id), funded=True, accepted_signed_result=True)
        assert result.outcome is PublishOutcome.DUPLICATE_ANCHOR
        marked = publisher.record_duplicate(obligation_id=first.obligation_id)
        assert marked.outcome is PublishOutcome.DUPLICATE_ANCHOR
        assert publisher.prepare(obligation_id=first.obligation_id).outcome is PublishOutcome.DUPLICATE_ANCHOR
        assert publisher.prepare(obligation_id=first.obligation_id).action is None

    def test_failure_is_terminal_and_prepares_no_action(self, store):
        row = make()
        publisher = AnchorPublisher(store)
        publisher.reserve(row, funded=True, accepted_signed_result=True)
        assert publisher.record_failed(obligation_id=row.obligation_id).outcome is PublishOutcome.FAILED
        assert publisher.prepare(obligation_id=row.obligation_id).outcome is PublishOutcome.FAILED
        assert publisher.record_published(obligation_id=row.obligation_id).outcome is PublishOutcome.CONFLICT

    def test_published_obligation_prepares_no_action(self, store):
        row = make()
        publisher = AnchorPublisher(store)
        publisher.reserve(row, funded=True, accepted_signed_result=True)
        publisher.record_published(obligation_id=row.obligation_id)
        result = publisher.prepare(obligation_id=row.obligation_id)
        assert result.outcome is PublishOutcome.ALREADY_PUBLISHED and result.action is None

    def test_unknown_obligation_is_not_found(self, store):
        assert AnchorPublisher(store).prepare(obligation_id=OBLIGATION_ID).outcome is PublishOutcome.NOT_FOUND

    def test_action_is_a_valid_publish_action_bound_to_the_anchor(self, store):
        row = make()
        store.reserve(row)
        action = AnchorPublisher(store).prepare(obligation_id=row.obligation_id).action
        assert action.kind is relay.ActionKind.PUBLISH
        assert action.business_id == row.anchor_id and action.obligation_id == row.obligation_id
        assert action.decision is None and action.deployment == row.deployment

    # no raw receipt, secret or internal id -----------------------------------------------------------------------

    def test_stored_record_has_exactly_the_approved_fields(self, store):
        row = make()
        store.reserve(row)
        stored = store.read(obligation_id=row.obligation_id)
        assert {f.name for f in dataclasses.fields(stored)} == STORED_FIELDS
        assert not hasattr(stored, "__dict__")  # no hidden attribute bag

    def test_no_secret_or_internal_value_reaches_the_record_the_action_or_the_repr(self, store):
        context = AnchorContextV1(31337, DEPLOYMENT.contract, DEPLOYMENT.deployment_id, b"\x01" * 32, SALT)
        payload = b'{"a":1}'
        commitment = result_commitment_v1(payload, SIGNATURE, context)
        row = make(1, anchor_id=context.anchor_id, commitment=commitment)
        publisher = AnchorPublisher(store)
        publisher.reserve(row, funded=True, accepted_signed_result=True)
        action = publisher.prepare(obligation_id=row.obligation_id).action
        forbidden = (SALT, SIGNATURE, payload, PAYLOAD, JOB_ID.bytes, JOB_ID.hex.encode(), str(JOB_ID).encode())
        published = action.calldata + action.expected_digest + action.business_id
        stored = store.read(obligation_id=row.obligation_id)
        text = (repr(stored) + repr(action)).encode()
        for secret in forbidden:
            assert secret not in published
            assert secret not in text and secret.hex().encode() not in text
            for value in dataclasses.astuple(stored):
                if isinstance(value, bytes):
                    assert secret not in value
        assert len(action.calldata) == 132  # selector, anchorId, commitment, scheme word, actionId: nothing else
        assert row.obligation_id.bytes not in action.calldata  # the obligation id is store-internal, not on chain

    # strict types ------------------------------------------------------------------------------------------------

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("anchor_id", b"\x01" * 31),
            ("anchor_id", bytes(32)),
            ("anchor_id", bytearray(b"\x01" * 32)),
            ("anchor_id", "01" * 32),
            ("anchor_id", None),
            ("commitment", bytes(32)),
            ("commitment", bytearray(b"\x01" * 32)),
            ("commitment", 5),
            ("action_id", bytes(32)),
            ("action_id", b"\x01" * 33),
            ("scheme_version", 2),
            ("scheme_version", 0),
            ("scheme_version", True),
            ("scheme_version", 1.0),
            ("scheme_version", "1"),
            ("obligation_id", str(OBLIGATION_ID)),
            ("obligation_id", OBLIGATION_ID.bytes),
            ("deployment", (31337, b"\x11" * 20, b"\xdd" * 32)),
            ("deployment", None),
            ("status", "RESERVED"),
        ],
    )
    def test_the_record_refuses_loosely_typed_input(self, field, value):
        with pytest.raises(ChainValueError) as caught:
            make(**{field: value})
        assert str(caught.value) == field

    def test_the_service_refuses_non_obligations_and_non_uuid_ids(self, store):
        publisher = AnchorPublisher(store)
        with pytest.raises(ChainValueError):
            publisher.reserve({"anchor_id": b"x"}, funded=True, accepted_signed_result=True)
        with pytest.raises(ChainValueError):
            publisher.reserve(
                dataclasses.replace(make(), status=AnchorStatus.PUBLISHED), funded=True, accepted_signed_result=True
            )
        for bad in (str(OBLIGATION_ID), OBLIGATION_ID.bytes, None, 1):
            with pytest.raises(ChainValueError):
                publisher.prepare(obligation_id=bad)
            with pytest.raises(ChainValueError):
                publisher.record_published(obligation_id=bad)

    @pytest.mark.parametrize("flags", [(1, True), (True, 1), ("yes", True), (None, None)])
    def test_the_policy_flags_are_strict_booleans(self, store, flags):
        from gpu_marketplace.settlement.policy import SettlementInputError

        with pytest.raises(SettlementInputError):
            AnchorPublisher(store).reserve(make(), funded=flags[0], accepted_signed_result=flags[1])
        assert store.read(obligation_id=make().obligation_id) is None

    def test_result_dataclasses_are_consistent(self):
        with pytest.raises(ChainValueError):
            PublishResult(PublishOutcome.PREPARED)  # PREPARED needs its action
        with pytest.raises(ChainValueError):
            PublishResult(PublishOutcome.FAILED, make(), build_publish_action(make()))
        with pytest.raises(ChainValueError):
            ReserveResult(ReserveOutcome.RESERVED)
        with pytest.raises(ChainValueError):
            ReserveResult("RESERVED", make())

    # errors never carry values -----------------------------------------------------------------------------------

    def test_no_error_carries_a_value(self, store):
        row = make(commitment=b"\xab" * 32)
        store.reserve(row)
        messages: list[str] = []
        with pytest.raises(ChainValueError) as caught:
            make(commitment=b"\xcd" * 31)
        messages.append(str(caught.value))
        store.mark_failed(obligation_id=row.obligation_id)
        with pytest.raises(AnchorStateConflict) as conflict:
            store.mark_published(obligation_id=row.obligation_id)
        messages.append(str(conflict.value))
        for message in messages:
            assert not re.search(r"[0-9a-fA-F]{8}", message), message
            assert str(row.obligation_id) not in message
            assert "abab" not in message and "cdcd" not in message


class TestFakeAnchorStore(AnchorStoreContract):
    """The only subject today. The fake is test-only and is not evidence about any persistence."""


def test_builder_is_a_pure_function_of_the_obligation():
    row = make()
    first, second = build_publish_action(row), build_publish_action(make())
    assert first == second and first.call_fingerprint() == second.call_fingerprint()
    with pytest.raises(ChainValueError):
        build_publish_action(None)
