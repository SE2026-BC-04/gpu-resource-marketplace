"""Orchestrate the finish of one faucet claim (PROPOSED; DEC-P3-FAUCETSTORE-HANDOFF-03).

``FaucetStore.finish_claim`` is the one authority that moves a claim out of ``RESERVED``. It matches the claim's
canonical action, obligation id included, and reads its state and quarantine in the transaction that writes. This module
writes nothing and reads no action of its own: it reads the claim, asks the store and returns the store's
``FinishResult``. Nothing here reads a clock.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from gpu_marketplace.chain_accounts.ports import ClaimState, ClaimStatus, FinishResult
from gpu_marketplace.common.chain_values import (
    ChainValueError,
    CommitOutcomeUnknown,
    require,
    require_bytes,
    require_int,
)
from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.faucet.service import FaucetStoreConflict, FaucetUnavailable


class ClaimFinishStore(Protocol):
    """The two ``FaucetStore`` methods a finish uses, with the store's own signatures and errors. A narrowing of that
    port, not another one: any ``FaucetStore`` built for the Manager satisfies it."""

    def finish_claim(self, claim_id: bytes, expected_version: int) -> FinishResult: ...

    def read_claim_by_id(self, claim_id: bytes) -> ClaimState | None:
        """Readback for ``finish_claim``. It must wait for an in-doubt close of the same claim, so that ``RESERVED``
        from it means that close rolled back; when it cannot wait it must raise."""
        ...


class AsyncClaimFinishStore(Protocol):
    """Async sequencing port whose every method owns exactly one admitted UoW."""

    async def finish_claim_async(self, claim_id: bytes, expected_version: int) -> FinishResult: ...

    async def read_claim_by_id_async(self, claim_id: bytes) -> ClaimState | None: ...


class FinishOperationUnresolved(FaucetUnavailable):
    """Manager could not prove completion and cleanup of an accepted UoW.

    A sweep must stop on this signal. It is not a per-claim store failure,
    because continuing could submit later UoWs while the previous ownership
    outcome is unresolved.
    """


class FinishRefusal(StrEnum):
    """Why no ``FinishResult`` can be given. Nothing was written."""

    NOT_FOUND = "NOT_FOUND"
    STALE_VERSION = "STALE_VERSION"  # still ``RESERVED`` under another version than the caller read


class FinishCallDisposition(StrEnum):
    SETTLED = "SETTLED"
    REFUSED = "REFUSED"
    UNRESOLVED = "UNRESOLVED"


class FinishReadbackDisposition(StrEnum):
    NOT_RUN = "NOT_RUN"
    AUTHORITATIVE = "AUTHORITATIVE"
    REFUSED = "REFUSED"
    FAILED = "FAILED"
    UNRESOLVED = "UNRESOLVED"


class FinishReconciliationResolution(StrEnum):
    """What one authoritative read after an unknown close establishes."""

    COMMITTED = "COMMITTED"
    ROLLED_BACK = "ROLLED_BACK"
    AUTHORITATIVE_STATE = "AUTHORITATIVE_STATE"


@dataclass(frozen=True, slots=True)
class FinishDbCallEvidence:
    """Sanitized per-call evidence; operation_id is local call provenance, not a Manager admission ID."""

    operation_id: UUID
    operation_kind: str
    disposition: FinishCallDisposition
    cleanup_report: UowCleanupReport | None
    outcome_type: str
    refusal_reason: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.operation_id, UUID):
            raise TypeError("operation_id is required")
        if self.operation_kind not in {"read", "write"}:
            raise ValueError("operation_kind is invalid")
        if not isinstance(self.disposition, FinishCallDisposition):
            raise TypeError("disposition is invalid")
        if not isinstance(self.outcome_type, str) or not self.outcome_type:
            raise ValueError("outcome_type is required")
        if self.refusal_reason not in {None, "capacity", "closed", "unavailable"}:
            raise ValueError("invalid refusal reason")
        if self.refusal_reason is not None and self.disposition is not FinishCallDisposition.REFUSED:
            raise ValueError("refusal reason requires refused disposition")
        if self.disposition is FinishCallDisposition.SETTLED and (
            not isinstance(self.cleanup_report, UowCleanupReport)
            or self.cleanup_report.disposition
            not in {CleanupDisposition.CLEAN, CleanupDisposition.INVALIDATED}
        ):
            raise ValueError("a settled call needs complete cleanup evidence")


@dataclass(frozen=True, slots=True, repr=False)
class UnknownFinishEvidence:
    """Internal cycle evidence for a close COMMIT that remains unreconciled.

    operation_id identifies the logical ClaimFinisher attempt. The close/readback operation IDs are local call IDs;
    none of these fields claims to be the Manager admission ID.
    """

    claim_id: bytes
    operation_id: UUID
    close_operation_id: UUID | None
    close_disposition: FinishCallDisposition | None
    outcome: str
    close_outcome_type: str
    cleanup: CleanupDisposition | None
    cleanup_evidence: frozenset[CleanupEvidence]
    readback_operation_id: UUID | None
    readback: FinishReadbackDisposition
    readback_cleanup: CleanupDisposition | None
    readback_cleanup_evidence: frozenset[CleanupEvidence]
    readback_outcome: str

    def __repr__(self) -> str:
        return (
            "UnknownFinishEvidence(claim_id=<redacted>, "
            f"operation_id={self.operation_id!r}, close_operation_id={self.close_operation_id!r}, "
            f"close_disposition={self.close_disposition!r}, "
            f"outcome={self.outcome!r}, close_outcome_type={self.close_outcome_type!r}, "
            f"cleanup={self.cleanup!r}, cleanup_evidence={self.cleanup_evidence!r}, "
            f"readback_operation_id={self.readback_operation_id!r}, readback={self.readback!r}, "
            f"readback_cleanup={self.readback_cleanup!r}, "
            f"readback_cleanup_evidence={self.readback_cleanup_evidence!r}, "
            f"readback_outcome={self.readback_outcome!r})"
        )


@dataclass(frozen=True, slots=True, repr=False)
class FinishReconciliationEvidence:
    """Redacted provenance for one successful authoritative read after an unknown close."""

    claim_id: bytes
    operation_id: UUID
    close_operation_id: UUID
    close_disposition: FinishCallDisposition
    close_outcome_type: str
    close_cleanup: CleanupDisposition
    close_cleanup_evidence: frozenset[CleanupEvidence]
    readback_operation_id: UUID
    readback_disposition: FinishReadbackDisposition
    readback_outcome_type: str
    readback_cleanup: CleanupDisposition
    readback_cleanup_evidence: frozenset[CleanupEvidence]
    resolution: FinishReconciliationResolution
    result: FinishResult | FinishRefusal
    observed_state: ClaimStatus
    observed_version: int

    def __post_init__(self) -> None:
        require_bytes(self.claim_id, 32, "claim_id", nonzero=True)
        if not isinstance(self.operation_id, UUID):
            raise TypeError("operation_id is required")
        if not isinstance(self.close_operation_id, UUID) or not isinstance(self.readback_operation_id, UUID):
            raise TypeError("call operation IDs are required")
        if self.close_disposition is not FinishCallDisposition.SETTLED:
            raise ValueError("reconciled close must have settled ownership")
        if self.readback_disposition is not FinishReadbackDisposition.AUTHORITATIVE:
            raise ValueError("reconciliation needs an authoritative readback")
        if not isinstance(self.close_cleanup, CleanupDisposition) or not isinstance(
            self.readback_cleanup, CleanupDisposition
        ):
            raise TypeError("cleanup disposition is required")
        if not isinstance(self.resolution, FinishReconciliationResolution):
            raise TypeError("resolution is required")
        if not isinstance(self.result, (FinishResult, FinishRefusal)):
            raise TypeError("result is required")
        if not isinstance(self.observed_state, ClaimStatus):
            raise TypeError("observed state is required")
        require_int(self.observed_version, "observed_version", minimum=1)

    def __repr__(self) -> str:
        return (
            "FinishReconciliationEvidence(claim_id=<redacted>, "
            f"operation_id={self.operation_id!r}, close_operation_id={self.close_operation_id!r}, "
            f"close_disposition={self.close_disposition!r}, close_outcome_type={self.close_outcome_type!r}, "
            f"close_cleanup={self.close_cleanup!r}, "
            f"close_cleanup_evidence={self.close_cleanup_evidence!r}, "
            f"readback_operation_id={self.readback_operation_id!r}, "
            f"readback_disposition={self.readback_disposition!r}, "
            f"readback_outcome_type={self.readback_outcome_type!r}, readback_cleanup={self.readback_cleanup!r}, "
            f"readback_cleanup_evidence={self.readback_cleanup_evidence!r}, "
            f"resolution={self.resolution!r}, result={self.result!r}, "
            f"observed_state={self.observed_state!r}, observed_version={self.observed_version!r})"
        )


@dataclass(frozen=True, slots=True)
class FinishAttemptReport:
    """Result plus optional evidence that an unknown close was settled by its one immediate readback."""

    result: FinishResult | FinishRefusal
    reconciliation: FinishReconciliationEvidence | None = None


@dataclass(frozen=True, slots=True)
class _ReadbackConclusion:
    result: FinishResult | FinishRefusal
    resolution: FinishReconciliationResolution
    observed_state: ClaimStatus
    observed_version: int


class UnknownFinishOutcome(Exception):
    """A close outcome is still unknown; callers must not retry its mutation."""

    def __init__(self, evidence: UnknownFinishEvidence) -> None:
        self.evidence = evidence
        super().__init__("faucet finish outcome remains unknown")


@dataclass(frozen=True, slots=True, repr=False)
class OwnerUnresolvedFinishEvidence:
    """One claim read whose Manager ownership or outcome delivery did not settle."""

    claim_id: bytes
    operation_id: UUID
    call: FinishDbCallEvidence

    def __repr__(self) -> str:
        return (
            "OwnerUnresolvedFinishEvidence(claim_id=<redacted>, "
            f"operation_id={self.operation_id!r}, call={self.call!r})"
        )


class FinishOwnerUnresolved(Exception):
    """A claim read lost Manager UoW ownership; the caller must stop its cycle."""

    def __init__(self, *, claim_id: bytes, operation_id: UUID, call: FinishDbCallEvidence) -> None:
        self.evidence = OwnerUnresolvedFinishEvidence(claim_id, operation_id, call)
        super().__init__("faucet finish Manager UoW ownership remains unresolved")


class FinishNotRun(FaucetUnavailable):
    """Admission refused the read or the close: nothing was accepted, so the claim has not failed."""

    def __init__(self, reason: str = "unavailable") -> None:
        if reason not in {"capacity", "closed", "unavailable"}:
            raise ValueError("invalid admission refusal reason")
        self.reason = reason
        super().__init__()


def _call[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except Exception:  # noqa: BLE001 - no store or driver detail leaves the finisher
        raise FaucetUnavailable from None


async def _call_async[T](operation: Callable[[], Awaitable[T]]) -> T:
    try:
        return await operation()
    except (FinishOperationUnresolved, FinishNotRun):
        raise
    except Exception:  # noqa: BLE001 - no store or driver detail leaves the finisher
        raise FaucetUnavailable from None


def _checked_claim(claim: object, claim_id: bytes) -> ClaimState:
    """A readback that is not this claim, well-formed, is evidence of nothing."""
    try:
        require(isinstance(claim, ClaimState), "claim")
        assert isinstance(claim, ClaimState)
        require(claim.claim_id == claim_id, "claim_id")
        require(isinstance(claim.state, ClaimStatus), "state")
        require_int(claim.version, "version")
    except ChainValueError:
        raise FaucetStoreConflict from None
    return claim


class ClaimFinisher:
    def __init__(self, claims: ClaimFinishStore | AsyncClaimFinishStore) -> None:
        self._claims = claims

    def finish(self, claim_id: bytes, expected_version: int) -> FinishResult | FinishRefusal:
        """Compatibility API: return the finish answer without exposing its optional reconciliation report."""
        return self.finish_with_evidence(claim_id, expected_version).result

    def finish_with_evidence(self, claim_id: bytes, expected_version: int) -> FinishAttemptReport:
        """Ask the store to close the claim; what it becomes is the store's decision.

        ``expected_version`` is the claim version the caller read. Raises ``ChainValueError`` for a malformed argument,
        ``FaucetUnavailable`` when the store does not answer and its subclass ``FaucetStoreConflict`` when the answer
        cannot be true. The close is asked for at most once: after an unknown COMMIT one readback concludes. Its
        ``operation_id`` is a logical finisher attempt ID; per-call IDs are separately retained and are not Manager
        admission IDs.
        """
        require_bytes(claim_id, 32, "claim_id", nonzero=True)
        require_int(expected_version, "expected_version", minimum=1)
        operation_id = uuid4()

        claim = self._read(claim_id, operation_id)
        if claim is None:
            return FinishAttemptReport(FinishRefusal.NOT_FOUND)
        allowed = set(FinishResult)
        if claim.state is not ClaimStatus.RESERVED:
            # A replay: the store answers it without writing, and it cannot differ from what was just read.
            allowed = {FinishResult(claim.state.value)}
        elif claim.version != expected_version:
            return FinishAttemptReport(FinishRefusal.STALE_VERSION)
        return self._ask(claim, expected_version, allowed, operation_id)

    async def finish_async(
        self, claim_id: bytes, expected_version: int
    ) -> FinishResult | FinishRefusal:
        """Async twin of ``finish`` for a Manager-owned per-UoW store.

        Each read and write is awaited separately. An unknown COMMIT can only
        be followed by a fresh readback after the write call has completed.
        """
        require_bytes(claim_id, 32, "claim_id", nonzero=True)
        require_int(expected_version, "expected_version", minimum=1)

        claim = await self._read_async(claim_id)
        if claim is None:
            return FinishRefusal.NOT_FOUND
        allowed = set(FinishResult)
        if claim.state is not ClaimStatus.RESERVED:
            allowed = {FinishResult(claim.state.value)}
        elif claim.version != expected_version:
            return FinishRefusal.STALE_VERSION
        return await self._ask_async(claim, expected_version, allowed)

    def _read(self, claim_id: bytes, operation_id: UUID) -> ClaimState | None:
        try:
            claim = self._claims.read_claim_by_id(claim_id)
        except Exception:  # noqa: BLE001 - no store or driver detail leaves the finisher
            call = self._last_call_evidence()
            if (
                call is not None
                and call.operation_kind == "read"
                and call.disposition is FinishCallDisposition.UNRESOLVED
            ):
                raise FinishOwnerUnresolved(
                    claim_id=claim_id,
                    operation_id=operation_id,
                    call=call,
                ) from None
            if call is not None and call.operation_kind == "read" and call.disposition is FinishCallDisposition.REFUSED:
                raise FinishNotRun(call.refusal_reason or "unavailable") from None
            raise FaucetUnavailable from None
        return None if claim is None else _checked_claim(claim, claim_id)

    async def _read_async(self, claim_id: bytes) -> ClaimState | None:
        read_async = getattr(self._claims, "read_claim_by_id_async", None)
        if not callable(read_async):
            raise FaucetUnavailable
        claim = await _call_async(lambda: read_async(claim_id))
        return None if claim is None else _checked_claim(claim, claim_id)

    def _ask(
        self,
        before: ClaimState,
        expected_version: int,
        allowed: set[FinishResult],
        operation_id: UUID,
    ) -> FinishAttemptReport:
        """One ``finish_claim``. Its answer is passed on, unless it contradicts a terminal claim just read."""
        try:
            result = self._claims.finish_claim(before.claim_id, expected_version)
        except CommitOutcomeUnknown:
            close_call = self._last_call_evidence()
            if not self._resolved_unknown_close(close_call):
                raise UnknownFinishOutcome(
                    self._unknown_evidence(
                        before.claim_id,
                        operation_id,
                        close_call,
                        readback=None,
                        readback_disposition=FinishReadbackDisposition.NOT_RUN,
                        readback_outcome="cleanup_or_ownership_unresolved",
                    )
                ) from None
            conclusion = self._readback(before, expected_version, operation_id, close_call)
            readback_call = self._last_call_evidence()
            if (
                close_call is None
                or close_call.cleanup_report is None
                or readback_call is None
                or readback_call.cleanup_report is None
            ):
                raise UnknownFinishOutcome(
                    self._unknown_evidence(
                        before.claim_id,
                        operation_id,
                        close_call,
                        readback=readback_call,
                        readback_disposition=FinishReadbackDisposition.UNRESOLVED,
                        readback_outcome="successful_readback_evidence_missing",
                    )
                ) from None
            reconciliation = FinishReconciliationEvidence(
                claim_id=before.claim_id,
                operation_id=operation_id,
                close_operation_id=close_call.operation_id,
                close_disposition=close_call.disposition,
                close_outcome_type=close_call.outcome_type,
                close_cleanup=close_call.cleanup_report.disposition,
                close_cleanup_evidence=close_call.cleanup_report.evidence,
                readback_operation_id=readback_call.operation_id,
                readback_disposition=FinishReadbackDisposition.AUTHORITATIVE,
                readback_outcome_type=readback_call.outcome_type,
                readback_cleanup=readback_call.cleanup_report.disposition,
                readback_cleanup_evidence=readback_call.cleanup_report.evidence,
                resolution=conclusion.resolution,
                result=conclusion.result,
                observed_state=conclusion.observed_state,
                observed_version=conclusion.observed_version,
            )
            return FinishAttemptReport(conclusion.result, reconciliation)
        except Exception:  # noqa: BLE001 - no store or driver detail leaves the finisher
            close_call = self._last_call_evidence()
            if close_call is not None and close_call.disposition is FinishCallDisposition.UNRESOLVED:
                raise UnknownFinishOutcome(
                    self._unknown_evidence(
                        before.claim_id,
                        operation_id,
                        close_call,
                        readback=None,
                        readback_disposition=FinishReadbackDisposition.NOT_RUN,
                        readback_outcome="cleanup_or_ownership_unresolved",
                    )
                ) from None
            if (
                close_call is not None
                and close_call.operation_kind == "write"
                and close_call.disposition is FinishCallDisposition.REFUSED
            ):
                raise FinishNotRun(close_call.refusal_reason or "unavailable") from None
            raise FaucetUnavailable from None
        if not isinstance(result, FinishResult) or result not in allowed:
            raise FaucetStoreConflict
        return FinishAttemptReport(result)

    async def _ask_async(
        self, before: ClaimState, expected_version: int, allowed: set[FinishResult]
    ) -> FinishResult | FinishRefusal:
        finish_async = getattr(self._claims, "finish_claim_async", None)
        if not callable(finish_async):
            raise FaucetUnavailable
        try:
            result = await finish_async(before.claim_id, expected_version)
        except CommitOutcomeUnknown:
            try:
                return await self._readback_async(before, expected_version)
            except Exception:
                # A refused or contradictory readback cannot turn an unknown
                # write into a safe pre-admission refusal.
                raise FinishOperationUnresolved from None
        except (FinishOperationUnresolved, FinishNotRun):
            raise
        except Exception:  # noqa: BLE001 - no store or driver detail leaves the finisher
            raise FaucetUnavailable from None
        if not isinstance(result, FinishResult) or result not in allowed:
            raise FaucetStoreConflict
        return result

    def _readback(
        self,
        before: ClaimState,
        expected_version: int,
        operation_id: UUID,
        close_call: FinishDbCallEvidence,
    ) -> _ReadbackConclusion:
        """Conclude an unknown COMMIT against the claim read before the call."""
        try:
            claim = self._read(before.claim_id, operation_id)
        except FinishOwnerUnresolved as error:
            readback_call = error.evidence.call
            raise UnknownFinishOutcome(
                self._unknown_evidence(
                    before.claim_id,
                    operation_id,
                    close_call,
                    readback=readback_call,
                    readback_disposition=FinishReadbackDisposition.UNRESOLVED,
                    readback_outcome=readback_call.outcome_type,
                )
            ) from None
        except FaucetStoreConflict:
            readback_call = self._last_call_evidence()
            raise UnknownFinishOutcome(
                self._unknown_evidence(
                    before.claim_id,
                    operation_id,
                    close_call,
                    readback=readback_call,
                    readback_disposition=FinishReadbackDisposition.UNRESOLVED,
                    readback_outcome="claim_mismatch_or_malformed",
                )
            ) from None
        except FaucetUnavailable:
            readback_call = self._last_call_evidence()
            if readback_call is None:
                status = FinishReadbackDisposition.UNRESOLVED
                readback_outcome = "readback_evidence_missing"
            elif readback_call.disposition is FinishCallDisposition.REFUSED:
                status = FinishReadbackDisposition.REFUSED
                readback_outcome = readback_call.outcome_type
            elif readback_call.disposition is FinishCallDisposition.UNRESOLVED:
                status = FinishReadbackDisposition.UNRESOLVED
                readback_outcome = readback_call.outcome_type
            else:
                status = FinishReadbackDisposition.FAILED
                readback_outcome = readback_call.outcome_type
            raise UnknownFinishOutcome(
                self._unknown_evidence(
                    before.claim_id,
                    operation_id,
                    close_call,
                    readback=readback_call,
                    readback_disposition=status,
                    readback_outcome=readback_outcome,
                )
            ) from None
        readback_call = self._last_call_evidence()
        if readback_call is not None and not self._resolved_read(readback_call):
            status = (
                FinishReadbackDisposition.UNRESOLVED
                if readback_call.disposition is FinishCallDisposition.UNRESOLVED
                else FinishReadbackDisposition.REFUSED
            )
            raise UnknownFinishOutcome(
                self._unknown_evidence(
                    before.claim_id,
                    operation_id,
                    close_call,
                    readback=readback_call,
                    readback_disposition=status,
                    readback_outcome=readback_call.outcome_type,
                )
            ) from None
        if readback_call is None:
            raise UnknownFinishOutcome(
                self._unknown_evidence(
                    before.claim_id,
                    operation_id,
                    close_call,
                    readback=None,
                    readback_disposition=FinishReadbackDisposition.UNRESOLVED,
                    readback_outcome="readback_evidence_missing",
                )
            ) from None
        if claim is None:
            raise UnknownFinishOutcome(
                self._unknown_evidence(
                    before.claim_id,
                    operation_id,
                    close_call,
                    readback=readback_call,
                    readback_disposition=FinishReadbackDisposition.UNRESOLVED,
                    readback_outcome="claim_missing",
                )
            ) from None
        if before.state is not ClaimStatus.RESERVED:
            if claim != before:
                raise UnknownFinishOutcome(
                    self._unknown_evidence(
                        before.claim_id,
                        operation_id,
                        close_call,
                        readback=readback_call,
                        readback_disposition=FinishReadbackDisposition.UNRESOLVED,
                        readback_outcome="claim_state_conflict",
                    )
                ) from None  # a terminal claim never changes, whatever version the caller read
            return _ReadbackConclusion(
                FinishResult(before.state.value),
                FinishReconciliationResolution.AUTHORITATIVE_STATE,
                claim.state,
                claim.version,
            )
        if claim.state is ClaimStatus.RESERVED:
            if claim.version < expected_version:
                raise UnknownFinishOutcome(
                    self._unknown_evidence(
                        before.claim_id,
                        operation_id,
                        close_call,
                        readback=readback_call,
                        readback_disposition=FinishReadbackDisposition.UNRESOLVED,
                        readback_outcome="claim_state_conflict",
                    )
                ) from None  # a claim version cannot regress behind its pre-read
            if claim.version != expected_version:
                return _ReadbackConclusion(
                    FinishRefusal.STALE_VERSION,
                    FinishReconciliationResolution.AUTHORITATIVE_STATE,
                    claim.state,
                    claim.version,
                )
            return _ReadbackConclusion(
                FinishResult.STILL_OPEN,
                FinishReconciliationResolution.ROLLED_BACK,
                claim.state,
                claim.version,
            )  # the close rolled back
        if claim.version <= expected_version:
            raise UnknownFinishOutcome(
                self._unknown_evidence(
                    before.claim_id,
                    operation_id,
                    close_call,
                    readback=readback_call,
                    readback_disposition=FinishReadbackDisposition.UNRESOLVED,
                    readback_outcome="claim_state_conflict",
                )
            ) from None  # a close raises the version
        return _ReadbackConclusion(
            FinishResult(claim.state.value),
            FinishReconciliationResolution.COMMITTED,
            claim.state,
            claim.version,
        )

    def _last_call_evidence(self) -> FinishDbCallEvidence | None:
        evidence = getattr(self._claims, "last_uow_call", None)
        if callable(evidence):
            evidence = evidence()
        return evidence if isinstance(evidence, FinishDbCallEvidence) else None

    @staticmethod
    def _resolved_unknown_close(call: FinishDbCallEvidence | None) -> bool:
        return bool(
            call is not None
            and call.operation_kind == "write"
            and call.disposition is FinishCallDisposition.SETTLED
            and call.outcome_type in {"CommitUnknown", "CommitOutcomeUnknown"}
            and call.cleanup_report is not None
            and call.cleanup_report.disposition
            in {CleanupDisposition.CLEAN, CleanupDisposition.INVALIDATED}
        )

    @staticmethod
    def _resolved_read(call: FinishDbCallEvidence) -> bool:
        return (
            call.operation_kind == "read"
            and call.disposition is FinishCallDisposition.SETTLED
            and call.cleanup_report is not None
            and call.cleanup_report.disposition
            in {CleanupDisposition.CLEAN, CleanupDisposition.INVALIDATED}
        )

    @staticmethod
    def _unknown_evidence(
        claim_id: bytes,
        operation_id: UUID,
        close_call: FinishDbCallEvidence | None,
        *,
        readback: FinishDbCallEvidence | None,
        readback_disposition: FinishReadbackDisposition,
        readback_outcome: str,
    ) -> UnknownFinishEvidence:
        return UnknownFinishEvidence(
            claim_id=claim_id,
            operation_id=operation_id,
            close_operation_id=None if close_call is None else close_call.operation_id,
            close_disposition=None if close_call is None else close_call.disposition,
            outcome=(
                "UNRESOLVED"
                if close_call is not None and close_call.disposition is FinishCallDisposition.UNRESOLVED
                or readback_disposition is FinishReadbackDisposition.UNRESOLVED
                else "COMMIT_UNKNOWN"
            ),
            close_outcome_type="evidence_missing" if close_call is None else close_call.outcome_type,
            cleanup=(
                None
                if close_call is None or close_call.cleanup_report is None
                else close_call.cleanup_report.disposition
            ),
            cleanup_evidence=(
                frozenset()
                if close_call is None or close_call.cleanup_report is None
                else close_call.cleanup_report.evidence
            ),
            readback_operation_id=None if readback is None else readback.operation_id,
            readback=readback_disposition,
            readback_cleanup=(
                None
                if readback is None or readback.cleanup_report is None
                else readback.cleanup_report.disposition
            ),
            readback_cleanup_evidence=(
                frozenset()
                if readback is None or readback.cleanup_report is None
                else readback.cleanup_report.evidence
            ),
            readback_outcome=readback_outcome,
        )

    async def _readback_async(
        self, before: ClaimState, expected_version: int
    ) -> FinishResult | FinishRefusal:
        claim = await self._read_async(before.claim_id)
        if claim is None:
            raise FaucetStoreConflict
        if before.state is not ClaimStatus.RESERVED:
            if claim != before:
                raise FaucetStoreConflict
            return FinishResult(before.state.value)
        if claim.state is ClaimStatus.RESERVED:
            if claim.version < expected_version:
                raise FaucetStoreConflict
            if claim.version != expected_version:
                return FinishRefusal.STALE_VERSION
            return FinishResult.STILL_OPEN
        if claim.version <= expected_version:
            raise FaucetStoreConflict
        return FinishResult(claim.state.value)
