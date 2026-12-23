"""Orchestrate the finish of one faucet claim (PROPOSED; DEC-P3-FAUCETSTORE-HANDOFF-03).

``FaucetStore.finish_claim`` is the one authority that moves a claim out of ``RESERVED``. It matches the claim's
canonical action, obligation id included, and reads its state and quarantine in the transaction that writes. This module
writes nothing and reads no action of its own: it reads the claim, asks the store and returns the store's
``FinishResult``. Nothing here reads a clock.
"""

from __future__ import annotations

from collections.abc import Callable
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


@dataclass(frozen=True, slots=True)
class FinishDbCallEvidence:
    """Sanitized per-call Manager UoW evidence; no SQL, parameters, or driver text."""

    operation_id: UUID
    operation_kind: str
    disposition: FinishCallDisposition
    cleanup_report: UowCleanupReport | None
    outcome_type: str

    def __post_init__(self) -> None:
        if not isinstance(self.operation_id, UUID):
            raise TypeError("operation_id is required")
        if self.operation_kind not in {"read", "write"}:
            raise ValueError("operation_kind is invalid")
        if not isinstance(self.disposition, FinishCallDisposition):
            raise TypeError("disposition is invalid")
        if not isinstance(self.outcome_type, str) or not self.outcome_type:
            raise ValueError("outcome_type is required")
        if self.disposition is FinishCallDisposition.SETTLED and (
            not isinstance(self.cleanup_report, UowCleanupReport)
            or self.cleanup_report.disposition
            not in {CleanupDisposition.CLEAN, CleanupDisposition.INVALIDATED}
        ):
            raise ValueError("a settled call needs complete cleanup evidence")


@dataclass(frozen=True, slots=True, repr=False)
class UnknownFinishEvidence:
    """Internal cycle evidence for a close COMMIT that remains unreconciled."""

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


def _call[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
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
    def __init__(self, claims: ClaimFinishStore) -> None:
        self._claims = claims

    def finish(self, claim_id: bytes, expected_version: int) -> FinishResult | FinishRefusal:
        """Ask the store to close the claim; what it becomes is the store's decision.

        ``expected_version`` is the claim version the caller read. Raises ``ChainValueError`` for a malformed argument,
        ``FaucetUnavailable`` when the store does not answer and its subclass ``FaucetStoreConflict`` when the answer
        cannot be true. The close is asked for at most once: after an unknown COMMIT one readback concludes.
        """
        require_bytes(claim_id, 32, "claim_id", nonzero=True)
        require_int(expected_version, "expected_version", minimum=1)
        operation_id = uuid4()

        claim = self._read(claim_id, operation_id)
        if claim is None:
            return FinishRefusal.NOT_FOUND
        allowed = set(FinishResult)
        if claim.state is not ClaimStatus.RESERVED:
            # A replay: the store answers it without writing, and it cannot differ from what was just read.
            allowed = {FinishResult(claim.state.value)}
        elif claim.version != expected_version:
            return FinishRefusal.STALE_VERSION
        return self._ask(claim, expected_version, allowed, operation_id)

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
            raise FaucetUnavailable from None
        return None if claim is None else _checked_claim(claim, claim_id)

    def _ask(
        self,
        before: ClaimState,
        expected_version: int,
        allowed: set[FinishResult],
        operation_id: UUID,
    ) -> FinishResult | FinishRefusal:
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
            return self._readback(before, expected_version, operation_id, close_call)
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
    ) -> FinishResult | FinishRefusal:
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
            raise FaucetStoreConflict  # a claim that existed cannot have vanished
        if before.state is not ClaimStatus.RESERVED:
            if claim != before:
                raise FaucetStoreConflict  # a terminal claim never changes, whatever version the caller read
            return FinishResult(before.state.value)
        if claim.state is ClaimStatus.RESERVED:
            if claim.version != expected_version:
                return FinishRefusal.STALE_VERSION
            return FinishResult.STILL_OPEN  # the close rolled back
        if claim.version <= expected_version:
            raise FaucetStoreConflict  # a close raises the version
        return FinishResult(claim.state.value)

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
