"""C-FAUCET finish orchestration over STUB doubles of ``FaucetStore`` and the canonical relay readers.

``StubFaucetStore`` and ``StubEvidenceReader`` are test doubles, not adapters. They keep rows in memory and take no
lock, so they show what the finisher does with each answer of a port and nothing about PostgreSQL. A real compare and
set, the claim lock of a readback and the relay's real evidence are not shown here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from inspect import signature
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.chain_accounts.ports import ClaimState, ClaimStatus, FaucetStore, FinishResult
from gpu_marketplace.chain_relay.ports import ActionKind, ActionState, ClosedState, StoredAction
from gpu_marketplace.common.chain_values import ChainValueError, CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.faucet import finish as finish_module
from gpu_marketplace.faucet.finish import ClaimFinisher, ClaimFinishStore, FinishRefusal, close_target
from gpu_marketplace.faucet.service import FaucetService, FaucetStoreConflict, FaucetUnavailable

TOKEN = DeploymentKey(chain_id=31337, contract=b"\x11" * 20, deployment_id=b"\xdd" * 32)
OTHER_TOKEN = DeploymentKey(chain_id=31337, contract=b"\x11" * 20, deployment_id=b"\xee" * 32)
CLAIM_ID = b"\xc1" * 32


def claim_row(state: ClaimStatus = ClaimStatus.RESERVED, version: int = 3, claim_id: bytes = CLAIM_ID) -> ClaimState:
    return ClaimState(claim_id, b"\x0f" * 32, state, version, uuid4(), b"\x22" * 20, 20000, 1_800_000_000)


class StaleInStore(Exception):
    """STUB of the adapter's own stale-version error, which the port does not declare."""


class StubFaucetStore:
    """STUB, not an adapter: one claim row. Like the adapter it decides the target from the action state it reads."""

    def __init__(self, evidence: StubEvidenceReader) -> None:
        self.evidence = evidence
        self.row = claim_row()
        self.reads = 0
        self.finish_calls: list[tuple[bytes, int]] = []
        self.before_finish: Callable[[], None] | None = None  # another finish commits here
        self.unknown_commit: str | None = None  # "applied" or "lost"
        self.read_failure: Exception | None = None
        self.finish_failure: Exception | None = None
        self.view_override: object = None

    def read_claim_by_id(self, claim_id: bytes) -> ClaimState | None:
        self.reads += 1
        if self.read_failure is not None:
            raise self.read_failure
        if self.view_override is not None:
            return self.view_override  # type: ignore[return-value]
        return self.row if claim_id == self.row.claim_id else None

    def finish_claim(self, claim_id: bytes, expected_version: int) -> FinishResult:
        self.finish_calls.append((claim_id, expected_version))
        if self.finish_failure is not None:
            raise self.finish_failure
        if self.before_finish is not None:
            self.before_finish()
        if self.row.state is not ClaimStatus.RESERVED:
            return FinishResult(self.row.state.value)
        if self.row.version != expected_version:
            raise StaleInStore
        state = None if self.evidence.state is None else self.evidence.state.state
        closes = {"SUCCEEDED": FinishResult.MINTED, "NOT_APPLICABLE": FinishResult.RELEASED}
        target = closes.get(state or "")
        if target is None:
            return FinishResult.STILL_OPEN
        if self.unknown_commit != "lost":
            self.row = replace(self.row, state=ClaimStatus(target.value), version=self.row.version + 1)
        if self.unknown_commit is not None:
            self.unknown_commit = None
            raise CommitOutcomeUnknown
        return target

    def finish_elsewhere(self, state: ClaimStatus) -> None:
        """Another finisher wins."""
        self.row = replace(self.row, state=state, version=self.row.version + 1)


class StubEvidenceReader:
    """STUB, not an adapter: the two canonical relay reads, ``read_action`` and ``read_action_state``."""

    def __init__(self) -> None:
        self.action = StoredAction(
            action_ref=uuid4(),
            deployment=TOKEN,
            action_id=CLAIM_ID,
            kind=ActionKind.MINT_CLAIM,
            expected_digest=b"\x0d" * 32,
            obligation_id=uuid4(),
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
        self.evidence = StubEvidenceReader()
        self.store = StubFaucetStore(self.evidence)
        self.finisher = ClaimFinisher(TOKEN, self.store, self.evidence)

    def finish(self, expected_version: int = 3, claim_id: bytes = CLAIM_ID) -> FinishResult | FinishRefusal:
        return self.finisher.finish(claim_id, expected_version)


@pytest.fixture
def bench() -> Bench:
    return Bench()


def kept(bench: Bench) -> None:
    """Nothing was asked to write and the reservation stands."""
    assert bench.store.finish_calls == []
    assert bench.store.row.state is ClaimStatus.RESERVED
    assert bench.store.row.version == 3


# --- one finish authority --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["finish_claim", "read_claim_by_id"])
def test_the_store_seam_is_the_faucet_stores_own_signature(name: str) -> None:
    assert signature(getattr(ClaimFinishStore, name)) == signature(getattr(FaucetStore, name))


def test_the_module_offers_no_second_write_path() -> None:
    declared = {name for name in vars(ClaimFinishStore) if not name.startswith("_")}
    assert declared == {"finish_claim", "read_claim_by_id"}
    for gone in ("ClaimCloseStore", "CloseWrite", "ClaimCloseView", "FinishOutcome", "FinishStatus"):
        assert not hasattr(finish_module, gone), gone


def test_the_existing_finish_result_and_the_api_service_are_unchanged() -> None:
    assert [member.value for member in FinishResult] == ["MINTED", "RELEASED", "STILL_OPEN"]
    assert not any(name.startswith("finish") for name in dir(FaucetService))


# --- the pure close rule -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "target"),
    [
        (ClosedState.SUCCEEDED.value, FinishResult.MINTED),
        (ClosedState.NOT_APPLICABLE.value, FinishResult.RELEASED),
        (ClosedState.CONFLICT.value, None),
        ("PENDING", None),
        ("QUARANTINED", None),
        ("", None),
        ("succeeded", None),
        (None, None),
        (ClosedState.SUCCEEDED, FinishResult.MINTED),  # the enum member is the same string
        (b"SUCCEEDED", None),
        (1, None),
    ],
)
def test_the_close_rule_closes_only_on_canonical_proof(state: object, target: FinishResult | None) -> None:
    assert close_target(state, None) is target


def test_a_quarantined_action_keeps_the_reservation_whatever_its_state() -> None:
    assert close_target("SUCCEEDED", "stuck") is None
    assert close_target("NOT_APPLICABLE", "stuck") is None


# --- close -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "result"), [("SUCCEEDED", FinishResult.MINTED), ("NOT_APPLICABLE", FinishResult.RELEASED)]
)
def test_canonical_proof_closes_through_finish_claim(bench: Bench, state: str, result: FinishResult) -> None:
    bench.evidence.settle(state)
    assert bench.finish() is result
    assert bench.store.finish_calls == [(CLAIM_ID, 3)]
    assert bench.store.row.state.value == result.value
    assert bench.store.reads == 1  # the typed answer of the store is the answer


@pytest.mark.parametrize("state", ["PENDING", "CONFLICT", "SOMETHING_NEW", ""])
def test_open_conflicting_or_unknown_evidence_keeps_the_reservation(bench: Bench, state: str) -> None:
    bench.evidence.settle(state)
    assert bench.finish() is FinishResult.STILL_OPEN
    kept(bench)


@pytest.mark.parametrize("state", ["SUCCEEDED", "NOT_APPLICABLE"])
def test_a_quarantined_close_is_never_sent_to_the_store(bench: Bench, state: str) -> None:
    # The adapter reads only the action state, so this gate is the one that holds a quarantined action back.
    bench.evidence.settle(state, quarantine_reason="reorg")
    assert bench.finish() is FinishResult.STILL_OPEN
    kept(bench)


def test_no_action_row_keeps_the_reservation(bench: Bench) -> None:
    bench.evidence.hidden = True
    assert bench.finish() is FinishResult.STILL_OPEN
    kept(bench)


def test_no_action_state_keeps_the_reservation(bench: Bench) -> None:
    bench.evidence.state = None
    assert bench.finish() is FinishResult.STILL_OPEN
    kept(bench)


def test_expiry_alone_closes_nothing(bench: Bench) -> None:
    # The finisher takes no clock and no expiry: a claim past its expiry with an open action is still reserved.
    bench.store.row = replace(bench.store.row, expires_at=1)
    assert bench.finish() is FinishResult.STILL_OPEN
    kept(bench)


def test_a_still_open_answer_of_the_store_is_passed_on(bench: Bench) -> None:
    # The store also matches the obligation id, which the claim read does not carry: it may refuse what looked proven.
    bench.evidence.settle("SUCCEEDED")
    bench.store.finish_claim = lambda claim_id, version: FinishResult.STILL_OPEN  # type: ignore[method-assign]
    assert bench.finish() is FinishResult.STILL_OPEN


def test_an_unknown_claim_is_typed_and_closes_nothing(bench: Bench) -> None:
    assert bench.finish(claim_id=b"\xc2" * 32) is FinishRefusal.NOT_FOUND
    assert bench.evidence.action_reads == 0
    kept(bench)


# --- the evidence belongs to the claim -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [{"action_id": b"\xc2" * 32}, {"kind": ActionKind.BIND}, {"deployment": OTHER_TOKEN}],
    ids=["action_id", "kind", "deployment"],
)
def test_an_action_that_is_not_this_claims_is_refused(bench: Bench, changes: dict[str, object]) -> None:
    other = replace(bench.evidence.action, **changes)
    bench.evidence.state = ActionState(other.action_ref, "SUCCEEDED", 2, None)
    # The stub answers by the action's own key, so serve it for the key the claim asks with.
    bench.evidence.read_action = lambda deployment, action_id: other  # type: ignore[method-assign]
    assert bench.finish() is FinishRefusal.EVIDENCE_MISMATCH
    kept(bench)


def test_a_state_of_another_action_is_refused(bench: Bench) -> None:
    bench.evidence.state = ActionState(uuid4(), "SUCCEEDED", 2, None)
    bench.evidence.read_action_state = lambda ref: bench.evidence.state  # type: ignore[method-assign]
    assert bench.finish() is FinishRefusal.EVIDENCE_MISMATCH
    kept(bench)


# --- stale and replay ------------------------------------------------------------------------------------------------


def test_a_stale_version_is_typed_and_reads_no_evidence(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    assert bench.finish(expected_version=2) is FinishRefusal.STALE_VERSION
    assert bench.evidence.action_reads == 0
    kept(bench)


@pytest.mark.parametrize("state", [ClaimStatus.MINTED, ClaimStatus.RELEASED])
def test_a_terminal_claim_replays_the_stores_answer_whatever_the_evidence(bench: Bench, state: ClaimStatus) -> None:
    bench.store.row = claim_row(state, 4)
    bench.evidence.failure = RuntimeError("relay down")  # a replay needs no evidence
    for expected_version in (3, 4, 99):
        assert bench.finish(expected_version).value == state.value
    assert bench.evidence.action_reads == 0
    assert bench.store.row == replace(bench.store.row, state=state, version=4)


def test_two_competing_finishes_have_one_transition(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    bench.store.before_finish = lambda: bench.store.finish_elsewhere(ClaimStatus.MINTED)
    assert bench.finish() is FinishResult.MINTED
    assert bench.store.row.version == 4


def test_a_terminal_answer_that_contradicts_the_evidence_is_a_conflict(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    bench.store.before_finish = lambda: bench.store.finish_elsewhere(ClaimStatus.RELEASED)
    with pytest.raises(FaucetStoreConflict):
        bench.finish()


def test_a_replay_that_contradicts_the_readback_is_a_conflict(bench: Bench) -> None:
    bench.store.row = claim_row(ClaimStatus.MINTED, 4)
    bench.store.finish_claim = lambda claim_id, version: FinishResult.RELEASED  # type: ignore[method-assign]
    with pytest.raises(FaucetStoreConflict):
        bench.finish()


@pytest.mark.parametrize("answer", ["MINTED", None, True])
def test_an_answer_that_is_not_a_finish_result_fails_closed(bench: Bench, answer: object) -> None:
    bench.evidence.settle("SUCCEEDED")
    bench.store.finish_claim = lambda claim_id, version: answer  # type: ignore[method-assign]
    with pytest.raises(FaucetStoreConflict):
        bench.finish()


# --- unknown COMMIT while closing ------------------------------------------------------------------------------------


def test_an_unknown_commit_that_applied_is_concluded_by_one_readback(bench: Bench) -> None:
    bench.evidence.settle("SUCCEEDED")
    bench.store.unknown_commit = "applied"
    assert bench.finish() is FinishResult.MINTED
    assert len(bench.store.finish_calls) == 1  # never a second close
    assert bench.store.reads == 2  # the first read and one readback


def test_an_unknown_commit_that_was_lost_keeps_the_reservation_and_closes_once(bench: Bench) -> None:
    bench.evidence.settle("NOT_APPLICABLE")
    bench.store.unknown_commit = "lost"
    assert bench.finish() is FinishResult.STILL_OPEN
    assert len(bench.store.finish_calls) == 1
    assert bench.store.reads == 2
    assert bench.store.row.state is ClaimStatus.RESERVED


def _unknown_then(bench: Bench, change: Callable[[], None]) -> None:
    def finish_claim(claim_id: bytes, expected_version: int) -> FinishResult:
        bench.store.finish_calls.append((claim_id, expected_version))
        change()
        raise CommitOutcomeUnknown

    bench.evidence.settle("SUCCEEDED")
    bench.store.finish_claim = finish_claim  # type: ignore[method-assign]


@pytest.mark.parametrize(
    ("state", "version"),
    [(ClaimStatus.RELEASED, 4), (ClaimStatus.MINTED, 3)],
    ids=["other_state", "version_not_raised"],
)
def test_a_readback_that_no_close_of_this_call_could_leave_is_a_conflict(
    bench: Bench, state: ClaimStatus, version: int
) -> None:
    _unknown_then(bench, lambda: setattr(bench.store, "row", claim_row(state, version)))
    with pytest.raises(FaucetStoreConflict):
        bench.finish()
    assert len(bench.store.finish_calls) == 1


def test_a_reserved_readback_under_another_version_is_stale(bench: Bench) -> None:
    _unknown_then(bench, lambda: setattr(bench.store, "row", claim_row(version=9)))
    assert bench.finish() is FinishRefusal.STALE_VERSION


def test_an_unknown_commit_with_a_failing_readback_is_unavailable_and_closes_once(bench: Bench) -> None:
    # A readback waits on the claim lock; a lock timeout there is unavailable, never a rollback.
    _unknown_then(bench, lambda: setattr(bench.store, "read_failure", RuntimeError("driver detail")))
    with pytest.raises(FaucetUnavailable) as caught:
        bench.finish()
    assert "driver" not in str(caught.value)
    assert len(bench.store.finish_calls) == 1


# --- failures and malformed answers ----------------------------------------------------------------------------------


@pytest.mark.parametrize("claim_id", [b"", b"\x00" * 32, b"\xc1" * 31, "c1" * 32, None])
def test_a_malformed_claim_id_is_refused_before_any_read(bench: Bench, claim_id: object) -> None:
    with pytest.raises(ChainValueError):
        bench.finisher.finish(claim_id, 3)  # type: ignore[arg-type]
    assert bench.store.reads == 0


@pytest.mark.parametrize("version", [-1, 0, "3", None, 2**63])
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


@pytest.mark.parametrize("failure", [RuntimeError("boom"), StaleInStore()], ids=["driver", "adapter_stale"])
def test_a_finish_failure_is_unavailable_and_is_not_retried(bench: Bench, failure: Exception) -> None:
    bench.evidence.settle("SUCCEEDED")
    bench.store.finish_failure = failure
    with pytest.raises(FaucetUnavailable):
        bench.finish()
    assert len(bench.store.finish_calls) == 1


@pytest.mark.parametrize("view", [claim_row(claim_id=b"\xc2" * 32), "not a claim"], ids=["other_claim", "not_a_claim"])
def test_a_readback_that_is_not_this_claim_fails_closed(bench: Bench, view: object) -> None:
    bench.store.view_override = view
    with pytest.raises(FaucetStoreConflict):
        bench.finish()
    assert bench.store.finish_calls == []
