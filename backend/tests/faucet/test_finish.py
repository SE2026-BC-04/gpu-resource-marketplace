"""C-FAUCET finish (close) rule over STUB doubles of a narrow claim store and the canonical relay readers.

``StubCloseStore`` and ``StubEvidenceReader`` are test doubles, not adapters. They keep rows in memory and take no
lock, so they show what the finisher does with each answer of a port and nothing about PostgreSQL. A real compare and
set, a real competing close and the relay's real evidence are NOT_RUN until the TV2 adapter and the A-RELAY close exist.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.chain_accounts.ports import ClaimStatus, FinishResult
from gpu_marketplace.chain_relay.ports import ActionKind, ActionState, ClosedState, StoredAction
from gpu_marketplace.common.chain_values import ChainValueError, CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.faucet.finish import (
    ClaimCloseView,
    ClaimFinisher,
    CloseWrite,
    FinishOutcome,
    FinishStatus,
    close_target,
)
from gpu_marketplace.faucet.service import FaucetService, FaucetStoreConflict, FaucetUnavailable

TOKEN = DeploymentKey(chain_id=31337, contract=b"\x11" * 20, deployment_id=b"\xdd" * 32)
OTHER_TOKEN = DeploymentKey(chain_id=31337, contract=b"\x11" * 20, deployment_id=b"\xee" * 32)
CLAIM_ID = b"\xc1" * 32


class StubCloseStore:
    """STUB, not an adapter: one claim row, a compare and set on its version, no transaction."""

    def __init__(self, obligation_id: UUID) -> None:
        self.row = ClaimCloseView(CLAIM_ID, ClaimStatus.RESERVED, 3, obligation_id)
        self.reads = 0
        self.close_calls: list[tuple[bytes, int, ClaimStatus]] = []
        self.before_close: Callable[[], None] | None = None  # another finish commits here
        self.unknown_commit: str | None = None  # "applied" or "lost"
        self.read_failure: Exception | None = None
        self.close_failure: Exception | None = None
        self.view_override: ClaimCloseView | None = None

    def read_claim_for_close(self, claim_id: bytes) -> ClaimCloseView | None:
        self.reads += 1
        if self.read_failure is not None:
            raise self.read_failure
        if self.view_override is not None:
            return self.view_override
        return self.row if claim_id == self.row.claim_id else None

    def close_claim(self, claim_id: bytes, expected_version: int, target: ClaimStatus) -> CloseWrite:
        self.close_calls.append((claim_id, expected_version, target))
        if self.close_failure is not None:
            raise self.close_failure
        if self.before_close is not None:
            self.before_close()
        if self.row.state is not ClaimStatus.RESERVED:
            return CloseWrite.TERMINAL
        if self.row.version != expected_version:
            return CloseWrite.STALE_VERSION
        if self.unknown_commit != "lost":
            self.row = ClaimCloseView(claim_id, target, self.row.version + 1, self.row.obligation_id)
        if self.unknown_commit is not None:
            self.unknown_commit = None
            raise CommitOutcomeUnknown
        return CloseWrite.CLOSED

    def finish_elsewhere(self, target: ClaimStatus) -> None:
        """Another finisher wins the compare and set."""
        self.row = ClaimCloseView(self.row.claim_id, target, self.row.version + 1, self.row.obligation_id)


class StubEvidenceReader:
    """STUB, not an adapter: the two canonical relay reads, ``read_action`` and ``read_action_state``."""

    def __init__(self, obligation_id: UUID) -> None:
        self.action = StoredAction(
            action_ref=uuid4(),
            deployment=TOKEN,
            action_id=CLAIM_ID,
            kind=ActionKind.MINT_CLAIM,
            expected_digest=b"\x0d" * 32,
            obligation_id=obligation_id,
            call_fingerprint=b"\x0f" * 32,
        )
        self.state: ActionState | None = ActionState(self.action.action_ref, "PENDING", 1, None)
        self.action_reads = 0
        self.state_reads = 0
        self.failure: Exception | None = None
        self.hidden = False

    def settle(self, state: str, quarantine_reason: str | None = None) -> None:
        self.state = ActionState(self.action.action_ref, state, 2, quarantine_reason)

    def read_action(self, deployment: DeploymentKey, action_id: bytes) -> StoredAction | None:
        self.action_reads += 1
        if self.failure is not None:
            raise self.failure
        if self.hidden or (deployment, action_id) != (self.action.deployment, self.action.action_id):
            return None
        return self.action

    def read_action_state(self, action_ref: UUID) -> ActionState | None:
        self.state_reads += 1
        if self.failure is not None:
            raise self.failure
        return self.state if self.state is not None and self.state.action_ref == action_ref else None


class Bench:
    def __init__(self) -> None:
        self.obligation = uuid4()
        self.store = StubCloseStore(self.obligation)
        self.evidence = StubEvidenceReader(self.obligation)
        self.finisher = ClaimFinisher(TOKEN, self.store, self.evidence)

    def finish(self, expected_version: int = 3, claim_id: bytes = CLAIM_ID) -> FinishOutcome:
        return self.finisher.finish(claim_id, expected_version)


@pytest.fixture
def bench() -> Bench:
    return Bench()


def kept(bench: Bench, version: int = 3) -> None:
    assert bench.store.close_calls == []
    assert bench.store.row.state is ClaimStatus.RESERVED
    assert bench.store.row.version == version


# --- the pure close rule -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "target"),
    [
        (ClosedState.SUCCEEDED.value, ClaimStatus.MINTED),
        (ClosedState.NOT_APPLICABLE.value, ClaimStatus.RELEASED),
        (ClosedState.CONFLICT.value, None),
        ("PENDING", None),
        ("QUARANTINED", None),
        ("", None),
        ("succeeded", None),
        (None, None),
        (ClosedState.SUCCEEDED, ClaimStatus.MINTED),  # the enum member is the same string
        (b"SUCCEEDED", None),
        (1, None),
    ],
)
def test_the_close_rule_closes_only_on_canonical_proof(state: object, target: ClaimStatus | None) -> None:
    assert close_target(state, None) is target


def test_a_quarantined_action_keeps_the_reservation_whatever_its_state() -> None:
    assert close_target("SUCCEEDED", "stuck") is None
    assert close_target("NOT_APPLICABLE", "stuck") is None


# --- close -----------------------------------------------------------------------------------------------------------


def test_succeeded_mint_evidence_closes_the_claim_minted(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    assert bench.finish() == FinishOutcome(FinishStatus.CLOSED, ClaimStatus.MINTED, 4)
    assert bench.store.close_calls == [(CLAIM_ID, 3, ClaimStatus.MINTED)]
    assert bench.store.row.state is ClaimStatus.MINTED


def test_not_applicable_proof_closes_the_claim_released(bench: Bench) -> None:
    bench.evidence.settle("NOT_APPLICABLE")
    assert bench.finish() == FinishOutcome(FinishStatus.CLOSED, ClaimStatus.RELEASED, 4)
    assert bench.store.close_calls == [(CLAIM_ID, 3, ClaimStatus.RELEASED)]


@pytest.mark.parametrize("state", ["PENDING", "CONFLICT", "SOMETHING_NEW", ""])
def test_open_conflicting_or_unknown_evidence_keeps_the_reservation(bench: Bench, state: str) -> None:
    bench.evidence.settle(state)
    assert bench.finish() == FinishOutcome(FinishStatus.KEPT_RESERVED, None, 3)
    kept(bench)


def test_a_quarantined_action_keeps_the_reservation(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED", quarantine_reason="reorg")
    assert bench.finish().status is FinishStatus.KEPT_RESERVED
    kept(bench)


def test_no_action_row_keeps_the_reservation(bench: Bench) -> None:
    bench.evidence.hidden = True
    assert bench.finish().status is FinishStatus.KEPT_RESERVED
    kept(bench)


def test_no_action_state_keeps_the_reservation(bench: Bench) -> None:
    bench.evidence.state = None
    assert bench.finish().status is FinishStatus.KEPT_RESERVED
    kept(bench)


def test_expiry_alone_closes_nothing(bench: Bench) -> None:
    # The finisher takes no clock and no expiry: a claim past its expiry with an open action is still reserved.
    assert bench.finish() == FinishOutcome(FinishStatus.KEPT_RESERVED, None, 3)
    kept(bench)


def test_an_unknown_claim_is_typed_and_closes_nothing(bench: Bench) -> None:
    assert bench.finish(claim_id=b"\xc2" * 32) == FinishOutcome(FinishStatus.NOT_FOUND, None, None)
    assert bench.evidence.action_reads == 0
    kept(bench)


# --- the evidence belongs to the claim -------------------------------------------------------------------------------


def _other(bench: Bench, **changes: object) -> None:
    from dataclasses import replace

    bench.evidence.action = replace(bench.evidence.action, **changes)
    bench.evidence.state = ActionState(bench.evidence.action.action_ref, "SUCCEEDED", 2, None)


@pytest.mark.parametrize(
    "changes",
    [
        {"obligation_id": uuid4()},
        {"action_id": b"\xc2" * 32},
        {"kind": ActionKind.BIND},
        {"deployment": OTHER_TOKEN},
    ],
    ids=["obligation", "action_id", "kind", "deployment"],
)
def test_an_action_that_is_not_this_claims_is_refused(bench: Bench, changes: dict[str, object]) -> None:
    bench.evidence.hidden = False
    _other(bench, **changes)
    # The stub answers by the action's own key, so serve it for the key the claim asks with.
    bench.evidence.read_action = lambda deployment, action_id: bench.evidence.action  # type: ignore[method-assign]
    assert bench.finish() == FinishOutcome(FinishStatus.EVIDENCE_MISMATCH, None, 3)
    kept(bench)


def test_a_state_of_another_action_is_refused(bench: Bench) -> None:
    bench.evidence.state = ActionState(uuid4(), "SUCCEEDED", 2, None)
    bench.evidence.read_action_state = lambda ref: bench.evidence.state  # type: ignore[method-assign]
    assert bench.finish().status is FinishStatus.EVIDENCE_MISMATCH
    kept(bench)


# --- compare and set, stale and replay -------------------------------------------------------------------------------


def test_a_stale_version_is_typed_and_reads_no_evidence(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    assert bench.finish(expected_version=2) == FinishOutcome(FinishStatus.STALE_VERSION, None, 3)
    assert bench.evidence.action_reads == 0
    kept(bench)


def test_a_terminal_claim_replays_whatever_the_evidence_or_version(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    first = bench.finish()
    assert first.status is FinishStatus.CLOSED
    bench.evidence.settle("NOT_APPLICABLE")  # contradicting evidence cannot reopen or flip a terminal state
    for expected_version in (3, 4, 99):
        assert bench.finish(expected_version) == FinishOutcome(FinishStatus.REPLAY, ClaimStatus.MINTED, 4)
    assert len(bench.store.close_calls) == 1
    assert bench.store.row.state is ClaimStatus.MINTED


def test_a_released_claim_replays_released(bench: Bench) -> None:
    bench.evidence.settle("NOT_APPLICABLE")
    bench.finish()
    assert bench.finish() == FinishOutcome(FinishStatus.REPLAY, ClaimStatus.RELEASED, 4)


def test_two_competing_finishes_have_one_winner(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    bench.store.before_close = lambda: bench.store.finish_elsewhere(ClaimStatus.MINTED)
    # This finisher read version 3 and lost the compare and set to the other one.
    assert bench.finish() == FinishOutcome(FinishStatus.REPLAY, ClaimStatus.MINTED, 4)
    assert bench.store.row.version == 4  # one transition only


def test_a_competing_version_change_without_a_close_is_stale(bench: Bench) -> None:
    from dataclasses import replace

    bench.evidence.settle("SUCCEEDED")

    def bump() -> None:
        bench.store.row = replace(bench.store.row, version=9)

    bench.store.before_close = bump
    assert bench.finish() == FinishOutcome(FinishStatus.STALE_VERSION, None, 9)
    assert bench.store.row.state is ClaimStatus.RESERVED


# --- unknown COMMIT while closing ------------------------------------------------------------------------------------


def test_an_unknown_commit_that_applied_is_concluded_by_one_readback(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    bench.store.unknown_commit = "applied"
    assert bench.finish() == FinishOutcome(FinishStatus.CLOSED, ClaimStatus.MINTED, 4)
    assert len(bench.store.close_calls) == 1  # never a second close
    assert bench.store.reads == 2  # the first read and one readback


def test_an_unknown_commit_that_was_lost_keeps_the_reservation_and_closes_once(bench: Bench) -> None:
    bench.evidence.settle("NOT_APPLICABLE")
    bench.store.unknown_commit = "lost"
    assert bench.finish() == FinishOutcome(FinishStatus.KEPT_RESERVED, None, 3)
    assert len(bench.store.close_calls) == 1
    assert bench.store.reads == 2
    assert bench.store.row.state is ClaimStatus.RESERVED


def test_a_loser_of_the_compare_and_set_replays_the_winner_even_with_an_unknown_commit_armed(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    bench.store.unknown_commit = "lost"
    bench.store.before_close = lambda: bench.store.finish_elsewhere(ClaimStatus.RELEASED)
    # The write is refused as TERMINAL before the unknown commit can happen: that is a plain replay of RELEASED.
    assert bench.finish() == FinishOutcome(FinishStatus.REPLAY, ClaimStatus.RELEASED, 4)


def test_an_unknown_commit_readback_that_contradicts_the_target_is_a_conflict(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")

    def contradict(claim_id: bytes, expected_version: int, target: ClaimStatus) -> CloseWrite:
        bench.store.close_calls.append((claim_id, expected_version, target))
        bench.store.finish_elsewhere(ClaimStatus.RELEASED)
        raise CommitOutcomeUnknown

    bench.store.close_claim = contradict  # type: ignore[method-assign]
    with pytest.raises(FaucetStoreConflict):
        bench.finish()
    assert len(bench.store.close_calls) == 1


def test_an_unknown_commit_with_a_failing_readback_is_unavailable_and_closes_once(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")

    def unknown(claim_id: bytes, expected_version: int, target: ClaimStatus) -> CloseWrite:
        bench.store.close_calls.append((claim_id, expected_version, target))
        bench.store.read_failure = RuntimeError("driver detail")
        raise CommitOutcomeUnknown

    bench.store.close_claim = unknown  # type: ignore[method-assign]
    with pytest.raises(FaucetUnavailable) as caught:
        bench.finish()
    assert "driver" not in str(caught.value)
    assert len(bench.store.close_calls) == 1


# --- failures and malformed answers ----------------------------------------------------------------------------------


@pytest.mark.parametrize("claim_id", [b"", b"\x00" * 32, b"\xc1" * 31, "c1" * 32, None])
def test_a_malformed_claim_id_is_refused_before_any_read(bench: Bench, claim_id: object) -> None:
    with pytest.raises(ChainValueError):
        bench.finisher.finish(claim_id, 3)  # type: ignore[arg-type]
    assert bench.store.reads == 0


@pytest.mark.parametrize("version", [-1, "3", None, 2**63])
def test_a_malformed_expected_version_is_refused(bench: Bench, version: object) -> None:
    with pytest.raises(ChainValueError):
        bench.finisher.finish(CLAIM_ID, version)  # type: ignore[arg-type]
    assert bench.store.reads == 0


def test_a_store_failure_is_unavailable_without_detail(bench: Bench) -> None:
    bench.store.read_failure = RuntimeError("password=secret")
    with pytest.raises(FaucetUnavailable) as caught:
        bench.finish()
    assert "secret" not in str(caught.value)


def test_an_evidence_failure_is_unavailable_and_keeps_the_reservation(bench: Bench) -> None:
    bench.evidence.failure = RuntimeError("relay down")
    with pytest.raises(FaucetUnavailable):
        bench.finish()
    kept(bench)


def test_a_close_failure_is_unavailable(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    bench.store.close_failure = RuntimeError("boom")
    with pytest.raises(FaucetUnavailable):
        bench.finish()


@pytest.mark.parametrize(
    "view",
    [
        ClaimCloseView(b"\xc2" * 32, ClaimStatus.RESERVED, 3, uuid4()),  # another claim
        "not a view",
    ],
    ids=["other_claim", "not_a_view"],
)
def test_a_readback_that_is_not_this_claim_fails_closed(bench: Bench, view: object) -> None:
    bench.store.view_override = view  # type: ignore[assignment]
    with pytest.raises(FaucetStoreConflict):
        bench.finish()
    assert bench.store.close_calls == []


def test_a_store_answer_that_is_not_a_close_write_fails_closed(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    bench.store.close_claim = lambda *args: "CLOSED"  # type: ignore[method-assign]
    with pytest.raises(FaucetStoreConflict):
        bench.finish()


# --- a write answer the readback contradicts -------------------------------------------------------------------------


def test_a_close_that_did_not_raise_the_version_is_a_conflict(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")

    def same_version(claim_id: bytes, expected_version: int, target: ClaimStatus) -> CloseWrite:
        bench.store.row = ClaimCloseView(claim_id, target, expected_version, bench.obligation)
        return CloseWrite.CLOSED

    bench.store.close_claim = same_version  # type: ignore[method-assign]
    with pytest.raises(FaucetStoreConflict):
        bench.finish()


def test_a_stale_answer_for_an_unchanged_claim_is_a_conflict(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    bench.store.close_claim = lambda *args: CloseWrite.STALE_VERSION  # type: ignore[method-assign]
    with pytest.raises(FaucetStoreConflict):
        bench.finish()


# --- the existing port is not widened --------------------------------------------------------------------------------


def test_the_existing_finish_port_and_the_api_service_are_unchanged() -> None:
    assert [member.value for member in FinishResult] == ["MINTED", "RELEASED", "STILL_OPEN"]
    assert not any(name.startswith("finish") for name in dir(FaucetService))
