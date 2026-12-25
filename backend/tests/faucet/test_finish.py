"""C-FAUCET finish orchestration over a STUB double of ``FaucetStore``.

``StubFaucetStore`` is a test double, not an adapter. It keeps one row in memory and takes no lock, so it shows what
the finisher does with each answer of the port and nothing about PostgreSQL. A real compare and set, the claim lock of
a readback and the store's own matching of the action, its quarantine included, are not shown here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from inspect import signature
from uuid import uuid4

import pytest
from gpu_marketplace.chain_accounts.ports import (
    ClaimState,
    ClaimStatus,
    FaucetStore,
    FinishResult,
)
from gpu_marketplace.common.chain_values import ChainValueError, CommitOutcomeUnknown
from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.faucet import finish as finish_module
from gpu_marketplace.faucet.finish import (
    ClaimFinisher,
    ClaimFinishStore,
    FinishOperationUnresolved,
    FinishAttemptReport,
    FinishCallDisposition,
    FinishDbCallEvidence,
    FinishReadbackDisposition,
    FinishReconciliationResolution,
    FinishRefusal,
    UnknownFinishOutcome,
)
from gpu_marketplace.faucet.service import (
    FaucetService,
    FaucetStoreConflict,
    FaucetUnavailable,
)

CLAIM_ID = b"\xc1" * 32


def claim_row(state: ClaimStatus = ClaimStatus.RESERVED, version: int = 3, claim_id: bytes = CLAIM_ID) -> ClaimState:
    return ClaimState(claim_id, b"\x0f" * 32, state, version, uuid4(), b"\x22" * 20, 20000, 1_800_000_000)


class StaleInStore(Exception):
    """STUB of the adapter's own stale-version error, which the port does not declare."""


class StubFaucetStore:
    """STUB, not an adapter: one claim row. ``decision`` stands for what the adapter concludes from its own read."""

    def __init__(self) -> None:
        self.decision = FinishResult.STILL_OPEN
        self.row = claim_row()
        self.reads = 0
        self.finish_calls: list[tuple[bytes, int]] = []
        self.before_finish: Callable[[], None] | None = None  # another finish commits here
        self.unknown_commit: str | None = None  # "applied" or "lost"
        self.read_failure: Exception | None = None
        self.read_failure_after_finish: Exception | None = None
        self.finish_failure: Exception | None = None
        self.view_override: object = None
        self.last_call: FinishDbCallEvidence | None = None
        self.readback_call_disposition = FinishCallDisposition.SETTLED
        self.cleanup_unresolved_on_finish = False

    def last_uow_call(self) -> FinishDbCallEvidence | None:
        return self.last_call

    @staticmethod
    def _cleanup_report(disposition: CleanupDisposition = CleanupDisposition.CLEAN) -> UowCleanupReport:
        evidence = {
            CleanupDisposition.CLEAN: frozenset(
                {CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}
            ),
            CleanupDisposition.INVALIDATED: frozenset(
                {
                    CleanupEvidence.SESSION_CLOSED,
                    CleanupEvidence.CHECKOUT_ENDED,
                    CleanupEvidence.PHYSICAL_DISCARD,
                }
            ),
        }
        return UowCleanupReport(disposition, evidence[disposition])

    def _call(self, kind: str, disposition: FinishCallDisposition, outcome_type: str) -> None:
        report = (
            None
            if disposition is not FinishCallDisposition.SETTLED
            else self._cleanup_report()
        )
        self.last_call = FinishDbCallEvidence(uuid4(), kind, disposition, report, outcome_type)

    def read_claim_by_id(self, claim_id: bytes) -> ClaimState | None:
        self.reads += 1
        if self.read_failure is not None:
            self._call("read", self.readback_call_disposition, type(self.read_failure).__name__)
            raise self.read_failure
        self._call("read", FinishCallDisposition.SETTLED, "ClaimState")
        if self.view_override is not None:
            return self.view_override  # type: ignore[return-value]
        return self.row if claim_id == self.row.claim_id else None

    def finish_claim(self, claim_id: bytes, expected_version: int) -> FinishResult:
        self.finish_calls.append((claim_id, expected_version))
        if self.finish_failure is not None:
            self._call("write", FinishCallDisposition.SETTLED, type(self.finish_failure).__name__)
            raise self.finish_failure
        if self.cleanup_unresolved_on_finish:
            self.last_call = FinishDbCallEvidence(
                uuid4(), "write", FinishCallDisposition.UNRESOLVED, None, "CommitUnknown"
            )
            raise RuntimeError("settlement unresolved")
        if self.before_finish is not None:
            self.before_finish()
        if self.row.state is not ClaimStatus.RESERVED:
            return FinishResult(self.row.state.value)
        if self.row.version != expected_version:
            raise StaleInStore
        target = self.decision
        if target is FinishResult.STILL_OPEN:
            return target
        if self.unknown_commit != "lost":
            self.row = replace(self.row, state=ClaimStatus(target.value), version=self.row.version + 1)
        if self.unknown_commit is not None:
            self.unknown_commit = None
            self._call("write", FinishCallDisposition.SETTLED, "CommitOutcomeUnknown")
            if self.read_failure_after_finish is not None:
                self.read_failure = self.read_failure_after_finish
            raise CommitOutcomeUnknown
        self._call("write", FinishCallDisposition.SETTLED, "FinishResult")
        return target

    def finish_elsewhere(self, state: ClaimStatus) -> None:
        """Another finisher wins."""
        self.row = replace(self.row, state=state, version=self.row.version + 1)


class Bench:
    def __init__(self) -> None:
        self.store = StubFaucetStore()
        self.finisher = ClaimFinisher(self.store)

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
    for gone in (
        "ClaimCloseStore",
        "CloseWrite",
        "ClaimCloseView",
        "FinishOutcome",
        "FinishStatus",
        "CloseEvidenceReader",
        "close_target",
    ):
        assert not hasattr(finish_module, gone), gone


def test_the_existing_finish_result_and_the_api_service_are_unchanged() -> None:
    assert [member.value for member in FinishResult] == ["MINTED", "RELEASED", "STILL_OPEN"]
    assert not any(name.startswith("finish") for name in dir(FaucetService))


# --- close -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("decision", list(FinishResult))
def test_the_stores_decision_is_the_answer(bench: Bench, decision: FinishResult) -> None:
    bench.store.decision = decision
    assert bench.finish() is decision
    assert bench.store.finish_calls == [(CLAIM_ID, 3)]
    assert bench.store.reads == 1  # the typed answer of the store is the answer


def test_expiry_alone_closes_nothing(bench: Bench) -> None:
    # The finisher takes no clock and no expiry: what an expired claim becomes is the store's decision.
    bench.store.row = replace(bench.store.row, expires_at=1)
    assert bench.finish() is FinishResult.STILL_OPEN
    assert bench.store.row.state is ClaimStatus.RESERVED


def test_an_unknown_claim_is_typed_and_closes_nothing(bench: Bench) -> None:
    assert bench.finish(claim_id=b"\xc2" * 32) is FinishRefusal.NOT_FOUND
    kept(bench)


# --- stale and replay ------------------------------------------------------------------------------------------------


def test_a_stale_version_is_typed_and_asks_for_no_close(bench: Bench) -> None:
    assert bench.finish(expected_version=2) is FinishRefusal.STALE_VERSION
    kept(bench)


@pytest.mark.parametrize("state", [ClaimStatus.MINTED, ClaimStatus.RELEASED])
def test_a_terminal_claim_replays_the_stores_answer(bench: Bench, state: ClaimStatus) -> None:
    bench.store.row = claim_row(state, 4)
    for expected_version in (3, 4, 99):
        assert bench.finish(expected_version).value == state.value
    assert bench.store.row == replace(bench.store.row, state=state, version=4)


def test_two_competing_finishes_have_one_transition(bench: Bench) -> None:
    bench.store.decision = FinishResult.MINTED
    bench.store.before_finish = lambda: bench.store.finish_elsewhere(ClaimStatus.MINTED)
    assert bench.finish() is FinishResult.MINTED
    assert bench.store.row.version == 4


def test_a_replay_that_contradicts_the_readback_is_a_conflict(bench: Bench) -> None:
    bench.store.row = claim_row(ClaimStatus.MINTED, 4)
    bench.store.finish_claim = lambda claim_id, version: FinishResult.RELEASED  # type: ignore[method-assign]
    with pytest.raises(FaucetStoreConflict):
        bench.finish()


@pytest.mark.parametrize("answer", ["MINTED", None, True])
def test_an_answer_that_is_not_a_finish_result_fails_closed(bench: Bench, answer: object) -> None:
    bench.store.finish_claim = lambda claim_id, version: answer  # type: ignore[method-assign]
    with pytest.raises(FaucetStoreConflict):
        bench.finish()


# --- unknown COMMIT while closing ------------------------------------------------------------------------------------


def test_an_unknown_commit_that_applied_is_concluded_by_one_readback(bench: Bench) -> None:
    bench.store.decision = FinishResult.MINTED
    bench.store.unknown_commit = "applied"
    assert bench.finish() is FinishResult.MINTED
    assert len(bench.store.finish_calls) == 1  # never a second close
    assert bench.store.reads == 2  # the first read and one readback


@pytest.mark.parametrize(
    ("unknown_commit", "decision", "expected_result", "expected_resolution", "expected_state", "expected_version"),
    [
        (
            "applied",
            FinishResult.MINTED,
            FinishResult.MINTED,
            FinishReconciliationResolution.COMMITTED,
            ClaimStatus.MINTED,
            4,
        ),
        (
            "lost",
            FinishResult.RELEASED,
            FinishResult.STILL_OPEN,
            FinishReconciliationResolution.ROLLED_BACK,
            ClaimStatus.RESERVED,
            3,
        ),
    ],
    ids=["committed-readback", "rolled-back-readback"],
)
def test_successful_unknown_commit_readback_retains_typed_provenance(
    bench: Bench,
    unknown_commit: str,
    decision: FinishResult,
    expected_result: FinishResult,
    expected_resolution: FinishReconciliationResolution,
    expected_state: ClaimStatus,
    expected_version: int,
) -> None:
    bench.store.decision = decision
    bench.store.unknown_commit = unknown_commit

    attempt = bench.finisher.finish_with_evidence(CLAIM_ID, 3)

    assert isinstance(attempt, FinishAttemptReport)
    assert attempt.result is expected_result
    evidence = attempt.reconciliation
    assert evidence is not None
    assert evidence.claim_id == CLAIM_ID
    assert evidence.resolution is expected_resolution
    assert evidence.result is expected_result
    assert evidence.observed_state is expected_state
    assert evidence.observed_version == expected_version
    assert evidence.close_outcome_type == "CommitOutcomeUnknown"
    assert evidence.readback_disposition is FinishReadbackDisposition.AUTHORITATIVE
    assert evidence.close_operation_id != evidence.readback_operation_id
    assert evidence.close_cleanup is CleanupDisposition.CLEAN
    assert evidence.readback_cleanup is CleanupDisposition.CLEAN
    assert CLAIM_ID.hex() not in repr(evidence)
    assert len(bench.store.finish_calls) == 1
    assert bench.store.reads == 2


def test_an_unknown_commit_that_was_lost_keeps_the_reservation_and_closes_once(bench: Bench) -> None:
    bench.store.decision = FinishResult.RELEASED
    bench.store.unknown_commit = "lost"
    assert bench.finish() is FinishResult.STILL_OPEN
    assert len(bench.store.finish_calls) == 1
    assert bench.store.reads == 2
    assert bench.store.row.state is ClaimStatus.RESERVED


def _unknown_then(bench: Bench, change: Callable[[], None]) -> None:
    def finish_claim(claim_id: bytes, expected_version: int) -> FinishResult:
        bench.store.finish_calls.append((claim_id, expected_version))
        change()
        bench.store._call("write", FinishCallDisposition.SETTLED, "CommitOutcomeUnknown")
        raise CommitOutcomeUnknown

    bench.store.finish_claim = finish_claim  # type: ignore[method-assign]


@pytest.mark.parametrize(
    ("state", "version"),
    [(ClaimStatus.RELEASED, 3), (ClaimStatus.MINTED, 3)],
    ids=["released", "minted"],
)
def test_a_terminal_readback_without_a_version_step_stays_unknown(
    bench: Bench, state: ClaimStatus, version: int
) -> None:
    _unknown_then(bench, lambda: setattr(bench.store, "row", claim_row(state, version)))
    with pytest.raises(UnknownFinishOutcome) as caught:
        bench.finish()
    assert caught.value.evidence.outcome == "UNRESOLVED"
    assert caught.value.evidence.readback is FinishReadbackDisposition.UNRESOLVED
    assert caught.value.evidence.readback_outcome == "claim_state_conflict"
    assert len(bench.store.finish_calls) == 1
    assert bench.store.reads == 2


def test_a_reserved_readback_under_another_version_is_stale(bench: Bench) -> None:
    _unknown_then(bench, lambda: setattr(bench.store, "row", claim_row(version=9)))
    assert bench.finish() is FinishRefusal.STALE_VERSION


def test_a_reserved_readback_with_a_regressed_version_stays_unknown(bench: Bench) -> None:
    _unknown_then(bench, lambda: setattr(bench.store, "row", claim_row(version=2)))

    with pytest.raises(UnknownFinishOutcome) as caught:
        bench.finish()

    assert caught.value.evidence.outcome == "UNRESOLVED"
    assert caught.value.evidence.readback is FinishReadbackDisposition.UNRESOLVED
    assert caught.value.evidence.readback_outcome == "claim_state_conflict"
    assert len(bench.store.finish_calls) == 1
    assert bench.store.reads == 2


def test_an_unknown_commit_with_a_failing_readback_is_typed_and_closes_once(bench: Bench) -> None:
    # A readback waits on the claim lock; a lock timeout there is unavailable, never a rollback.
    _unknown_then(bench, lambda: setattr(bench.store, "read_failure", RuntimeError("driver detail")))
    with pytest.raises(UnknownFinishOutcome) as caught:
        bench.finish()
    evidence = caught.value.evidence
    assert evidence.claim_id == CLAIM_ID
    assert evidence.operation_id and evidence.close_operation_id and evidence.readback_operation_id
    assert evidence.outcome == "COMMIT_UNKNOWN"
    assert evidence.cleanup is CleanupDisposition.CLEAN
    assert evidence.readback is FinishReadbackDisposition.FAILED
    assert "driver" not in str(caught.value) and "driver" not in repr(evidence)
    assert len(bench.store.finish_calls) == 1


@pytest.mark.parametrize(
    ("disposition", "expected"),
    [
        (FinishCallDisposition.REFUSED, FinishReadbackDisposition.REFUSED),
        (FinishCallDisposition.UNRESOLVED, FinishReadbackDisposition.UNRESOLVED),
    ],
    ids=["refused-readback", "unresolved-readback"],
)
def test_unknown_commit_refused_or_unresolved_readback_stays_typed_unknown(
    bench: Bench,
    disposition: FinishCallDisposition,
    expected: FinishReadbackDisposition,
) -> None:
    bench.store.decision = FinishResult.MINTED
    bench.store.unknown_commit = "applied"
    bench.store.read_failure_after_finish = RuntimeError("readback unavailable")
    bench.store.readback_call_disposition = disposition

    with pytest.raises(UnknownFinishOutcome) as caught:
        bench.finisher.finish_with_evidence(CLAIM_ID, 3)

    evidence = caught.value.evidence
    assert evidence.readback is expected
    assert evidence.close_outcome_type == "CommitOutcomeUnknown"
    assert evidence.readback_operation_id is not None
    assert len(bench.store.finish_calls) == 1
    assert bench.store.reads == 2


def test_committed_terminal_with_failed_readback_stays_unknown_and_is_not_replayed(bench: Bench) -> None:
    def apply_terminal_then_fail_readback() -> None:
        bench.store.row = replace(bench.store.row, state=ClaimStatus.MINTED, version=4)
        bench.store.read_failure = RuntimeError("readback transport detail")

    _unknown_then(bench, apply_terminal_then_fail_readback)
    with pytest.raises(UnknownFinishOutcome) as caught:
        bench.finish()
    assert caught.value.evidence.outcome == "COMMIT_UNKNOWN"
    assert caught.value.evidence.readback is FinishReadbackDisposition.FAILED
    assert bench.store.row.state is ClaimStatus.MINTED
    assert bench.store.finish_calls == [(CLAIM_ID, 3)]
    assert bench.store.reads == 2


def test_invalidated_close_needs_full_cleanup_evidence_before_one_readback(bench: Bench) -> None:
    bench.store.decision = FinishResult.MINTED
    bench.store.unknown_commit = "applied"
    clean = bench.store._cleanup_report
    bench.store._cleanup_report = lambda disposition=CleanupDisposition.CLEAN: StubFaucetStore._cleanup_report(
        CleanupDisposition.INVALIDATED
    )
    assert bench.finish() is FinishResult.MINTED
    assert bench.store.reads == 2 and len(bench.store.finish_calls) == 1
    bench.store._cleanup_report = clean


def test_invalidated_cleanup_evidence_is_retained_on_unknown_readback_failure(bench: Bench) -> None:
    bench.store._cleanup_report = lambda disposition=CleanupDisposition.CLEAN: StubFaucetStore._cleanup_report(
        CleanupDisposition.INVALIDATED
    )
    _unknown_then(bench, lambda: setattr(bench.store, "read_failure", RuntimeError("readback busy")))

    with pytest.raises(UnknownFinishOutcome) as caught:
        bench.finish()

    evidence = caught.value.evidence
    assert evidence.cleanup is CleanupDisposition.INVALIDATED
    assert CleanupEvidence.PHYSICAL_DISCARD in evidence.cleanup_evidence
    assert evidence.readback is FinishReadbackDisposition.FAILED
    assert evidence.readback_cleanup is CleanupDisposition.INVALIDATED
    assert evidence.readback_cleanup_evidence == StubFaucetStore._cleanup_report(
        CleanupDisposition.INVALIDATED
    ).evidence


def test_unresolved_close_cleanup_fails_closed_without_readback(bench: Bench) -> None:
    bench.store.cleanup_unresolved_on_finish = True
    with pytest.raises(UnknownFinishOutcome) as caught:
        bench.finish()
    assert caught.value.evidence.outcome == "UNRESOLVED"
    assert caught.value.evidence.close_outcome_type == "CommitUnknown"
    assert caught.value.evidence.cleanup is None
    assert caught.value.evidence.readback is FinishReadbackDisposition.NOT_RUN
    assert bench.store.reads == 1
    assert len(bench.store.finish_calls) == 1


def test_rollback_readback_failure_does_not_queue_or_reuse_the_old_operation(bench: Bench) -> None:
    original_finish = bench.store.finish_claim
    _unknown_then(bench, lambda: setattr(bench.store, "read_failure", RuntimeError("busy")))
    with pytest.raises(UnknownFinishOutcome) as caught:
        bench.finish()
    old_close_operation = caught.value.evidence.close_operation_id
    assert bench.store.row.state is ClaimStatus.RESERVED
    assert len(bench.store.finish_calls) == 1

    bench.store.read_failure = None
    bench.store.finish_claim = original_finish  # type: ignore[method-assign]
    bench.store.decision = FinishResult.MINTED
    assert bench.finish() is FinishResult.MINTED
    assert len(bench.store.finish_calls) == 2
    assert bench.store.reads == 3  # fresh authoritative state read before the new close
    assert bench.store.last_call is not None
    assert bench.store.last_call.operation_id != old_close_operation


@pytest.mark.parametrize(
    ("disposition", "expected"),
    [
        (FinishCallDisposition.REFUSED, FinishReadbackDisposition.REFUSED),
        (FinishCallDisposition.UNRESOLVED, FinishReadbackDisposition.UNRESOLVED),
    ],
)
def test_refused_or_unresolved_readback_keeps_unknown_provenance(
    bench: Bench,
    disposition: FinishCallDisposition,
    expected: FinishReadbackDisposition,
) -> None:
    _unknown_then(bench, lambda: setattr(bench.store, "read_failure", RuntimeError("readback unavailable")))
    bench.store.readback_call_disposition = disposition
    with pytest.raises(UnknownFinishOutcome) as caught:
        bench.finish()
    assert caught.value.evidence.readback is expected
    assert caught.value.evidence.cleanup is CleanupDisposition.CLEAN
    assert caught.value.evidence.close_operation_id != caught.value.evidence.readback_operation_id
    assert len(bench.store.finish_calls) == 1


def test_initial_read_unresolved_preserves_manager_call_and_never_closes_claim(bench: Bench) -> None:
    bench.store.read_failure = RuntimeError("private driver detail")
    bench.store.readback_call_disposition = FinishCallDisposition.UNRESOLVED

    unresolved_type = getattr(finish_module, "FinishOwnerUnresolved", FaucetUnavailable)
    with pytest.raises(unresolved_type) as caught:
        bench.finish()

    evidence = caught.value.evidence
    assert evidence.claim_id == CLAIM_ID
    assert evidence.call.operation_kind == "read"
    assert evidence.call.disposition is FinishCallDisposition.UNRESOLVED
    assert evidence.call.outcome_type == "RuntimeError"
    assert bench.store.finish_calls == []
    assert "private driver detail" not in str(caught.value)


def test_unresolved_readback_marks_the_whole_unknown_cycle_unresolved(bench: Bench) -> None:
    def make_readback_unresolved() -> None:
        bench.store.read_failure = RuntimeError("private readback detail")
        bench.store.readback_call_disposition = FinishCallDisposition.UNRESOLVED

    bench.store.before_finish = make_readback_unresolved
    bench.store.decision = FinishResult.MINTED
    bench.store.unknown_commit = "applied"

    with pytest.raises(UnknownFinishOutcome) as caught:
        bench.finish()

    assert caught.value.evidence.outcome == "UNRESOLVED"
    assert caught.value.evidence.readback is FinishReadbackDisposition.UNRESOLVED
    assert caught.value.evidence.readback_operation_id is not None
    assert caught.value.evidence.close_operation_id != caught.value.evidence.readback_operation_id
    assert len(bench.store.finish_calls) == 1


def _unknown_replay(bench: Bench, state: ClaimStatus, after: Callable[[ClaimState], ClaimState | None]) -> None:
    """A replay of a terminal claim whose COMMIT answer is lost; ``after`` is what the one readback then sees."""
    bench.store.row = claim_row(state, 4)

    def finish_claim(claim_id: bytes, expected_version: int) -> FinishResult:
        bench.store.finish_calls.append((claim_id, expected_version))
        bench.store.view_override = after(bench.store.row)
        if bench.store.view_override is None:
            bench.store.row = claim_row(claim_id=b"\xc2" * 32)  # the claim is gone
        bench.store._call("write", FinishCallDisposition.SETTLED, "CommitOutcomeUnknown")
        raise CommitOutcomeUnknown

    bench.store.finish_claim = finish_claim  # type: ignore[method-assign]


@pytest.mark.parametrize("expected_version", [3, 4, 5], ids=["below", "equal", "above"])
@pytest.mark.parametrize("state", [ClaimStatus.MINTED, ClaimStatus.RELEASED])
def test_a_terminal_replay_survives_an_unknown_commit(bench: Bench, state: ClaimStatus, expected_version: int) -> None:
    _unknown_replay(bench, state, lambda row: row)
    assert bench.finish(expected_version).value == state.value
    assert len(bench.store.finish_calls) == 1
    assert bench.store.reads == 2


@pytest.mark.parametrize("expected_version", [3, 4, 5], ids=["below", "equal", "above"])
@pytest.mark.parametrize(
    ("state", "other"),
    [(ClaimStatus.MINTED, ClaimStatus.RELEASED), (ClaimStatus.RELEASED, ClaimStatus.MINTED)],
    ids=["minted", "released"],
)
@pytest.mark.parametrize("change", ["other_state", "reserved", "version_up", "version_down", "other_field", "gone"])
def test_a_readback_that_contradicts_a_terminal_claim_stays_unknown(
    bench: Bench, state: ClaimStatus, other: ClaimStatus, expected_version: int, change: str
) -> None:
    changes: dict[str, Callable[[ClaimState], ClaimState | None]] = {
        "other_state": lambda row: replace(row, state=other),
        "reserved": lambda row: replace(row, state=ClaimStatus.RESERVED),
        "version_up": lambda row: replace(row, version=5),
        "version_down": lambda row: replace(row, version=3),
        "other_field": lambda row: replace(row, recipient=b"\x33" * 20),
        "gone": lambda row: None,
    }
    _unknown_replay(bench, state, changes[change])
    with pytest.raises(UnknownFinishOutcome) as caught:
        bench.finish(expected_version)
    assert caught.value.evidence.outcome == "UNRESOLVED"
    assert caught.value.evidence.readback is FinishReadbackDisposition.UNRESOLVED
    assert caught.value.evidence.readback_outcome == (
        "claim_missing" if change == "gone" else "claim_state_conflict"
    )
    assert len(bench.store.finish_calls) == 1
    assert bench.store.reads == 2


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


@pytest.mark.parametrize("failure", [RuntimeError("boom"), StaleInStore()], ids=["driver", "adapter_stale"])
def test_a_finish_failure_is_unavailable_and_is_not_retried(bench: Bench, failure: Exception) -> None:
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


def test_async_finisher_awaits_pre_read_and_write_as_separate_calls(bench: Bench) -> None:
    async def scenario() -> None:
        events: list[str] = []

        class AsyncStore:
            async def read_claim_by_id_async(self, claim_id):
                events.append("read")
                await asyncio.sleep(0)
                return bench.store.read_claim_by_id(claim_id)

            async def finish_claim_async(self, claim_id, version):
                events.append("write")
                await asyncio.sleep(0)
                return bench.store.finish_claim(claim_id, version)

        bench.store.decision = FinishResult.MINTED
        result = await ClaimFinisher(AsyncStore()).finish_async(CLAIM_ID, 3)

        assert result is FinishResult.MINTED
        assert events == ["read", "write"]

    asyncio.run(scenario())


def test_async_finisher_unknown_commit_uses_a_new_readback_call(bench: Bench) -> None:
    async def scenario() -> None:
        events: list[str] = []

        class AsyncStore:
            async def read_claim_by_id_async(self, claim_id):
                events.append("read")
                await asyncio.sleep(0)
                return bench.store.read_claim_by_id(claim_id)

            async def finish_claim_async(self, claim_id, version):
                events.append("write")
                await asyncio.sleep(0)
                return bench.store.finish_claim(claim_id, version)

        bench.store.decision = FinishResult.MINTED
        bench.store.unknown_commit = "applied"
        result = await ClaimFinisher(AsyncStore()).finish_async(CLAIM_ID, 3)

        assert result is FinishResult.MINTED
        assert events == ["read", "write", "read"]
        assert len(bench.store.finish_calls) == 1

    asyncio.run(scenario())


def test_async_finisher_propagates_unresolved_manager_ownership() -> None:
    async def scenario() -> None:
        class UnresolvedStore:
            async def read_claim_by_id_async(self, _claim_id):
                raise FinishOperationUnresolved

            async def finish_claim_async(self, _claim_id, _version):
                pytest.fail("no write can follow an unresolved read")

        with pytest.raises(FinishOperationUnresolved):
            await ClaimFinisher(UnresolvedStore()).finish_async(CLAIM_ID, 3)

    asyncio.run(scenario())


def test_async_unknown_commit_with_refused_readback_stops(bench: Bench) -> None:
    from gpu_marketplace.faucet.finish import FinishNotRun

    async def scenario() -> None:
        class Store:
            reads = 0

            async def read_claim_by_id_async(self, claim_id):
                self.reads += 1
                if self.reads == 2:
                    raise FinishNotRun
                return bench.store.read_claim_by_id(claim_id)

            async def finish_claim_async(self, claim_id, version):
                return bench.store.finish_claim(claim_id, version)

        bench.store.decision = FinishResult.MINTED
        bench.store.unknown_commit = "applied"
        with pytest.raises(FinishOperationUnresolved):
            await ClaimFinisher(Store()).finish_async(CLAIM_ID, 3)
        assert len(bench.store.finish_calls) == 1

    asyncio.run(scenario())


def test_async_unknown_commit_with_regressed_reserved_version_stops(bench: Bench) -> None:
    async def scenario() -> None:
        class Store:
            reads = 0

            async def read_claim_by_id_async(self, claim_id):
                self.reads += 1
                row = bench.store.read_claim_by_id(claim_id)
                return replace(row, version=2) if self.reads == 2 else row

            async def finish_claim_async(self, claim_id, version):
                raise CommitOutcomeUnknown

        with pytest.raises(FinishOperationUnresolved):
            await ClaimFinisher(Store()).finish_async(CLAIM_ID, 3)

    asyncio.run(scenario())
