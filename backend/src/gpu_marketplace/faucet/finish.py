"""Orchestrate the finish of one faucet claim (PROPOSED; DEC-P3-FAUCETSTORE-HANDOFF-03).

``FaucetStore.finish_claim`` is the one authority that moves a claim out of ``RESERVED``. It matches the claim's
canonical action, obligation id included, and reads its state and quarantine in the transaction that writes. This module
writes nothing and reads no action of its own: it reads the claim, asks the store and returns the store's
``FinishResult``. Nothing here reads a clock.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Protocol

from gpu_marketplace.chain_accounts.ports import ClaimState, ClaimStatus, FinishResult
from gpu_marketplace.common.chain_values import (
    ChainValueError,
    CommitOutcomeUnknown,
    require,
    require_bytes,
    require_int,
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


def _call[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except Exception:  # noqa: BLE001 - no store or driver detail leaves the finisher
        raise FaucetUnavailable from None


async def _call_async[T](operation: Callable[[], Awaitable[T]]) -> T:
    try:
        return await operation()
    except FinishOperationUnresolved:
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
        """Ask the store to close the claim; what it becomes is the store's decision.

        ``expected_version`` is the claim version the caller read. Raises ``ChainValueError`` for a malformed argument,
        ``FaucetUnavailable`` when the store does not answer and its subclass ``FaucetStoreConflict`` when the answer
        cannot be true. The close is asked for at most once: after an unknown COMMIT one readback concludes.
        """
        require_bytes(claim_id, 32, "claim_id", nonzero=True)
        require_int(expected_version, "expected_version", minimum=1)

        claim = self._read(claim_id)
        if claim is None:
            return FinishRefusal.NOT_FOUND
        allowed = set(FinishResult)
        if claim.state is not ClaimStatus.RESERVED:
            # A replay: the store answers it without writing, and it cannot differ from what was just read.
            allowed = {FinishResult(claim.state.value)}
        elif claim.version != expected_version:
            return FinishRefusal.STALE_VERSION
        return self._ask(claim, expected_version, allowed)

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

    def _read(self, claim_id: bytes) -> ClaimState | None:
        claim = _call(lambda: self._claims.read_claim_by_id(claim_id))
        return None if claim is None else _checked_claim(claim, claim_id)

    async def _read_async(self, claim_id: bytes) -> ClaimState | None:
        read_async = getattr(self._claims, "read_claim_by_id_async", None)
        if not callable(read_async):
            raise FaucetUnavailable
        claim = await _call_async(lambda: read_async(claim_id))
        return None if claim is None else _checked_claim(claim, claim_id)

    def _ask(
        self, before: ClaimState, expected_version: int, allowed: set[FinishResult]
    ) -> FinishResult | FinishRefusal:
        """One ``finish_claim``. Its answer is passed on, unless it contradicts a terminal claim just read."""
        try:
            result = self._claims.finish_claim(before.claim_id, expected_version)
        except CommitOutcomeUnknown:
            return self._readback(before, expected_version)
        except Exception:  # noqa: BLE001 - no store or driver detail leaves the finisher
            raise FaucetUnavailable from None
        if not isinstance(result, FinishResult) or result not in allowed:
            raise FaucetStoreConflict
        return result

    async def _ask_async(
        self, before: ClaimState, expected_version: int, allowed: set[FinishResult]
    ) -> FinishResult | FinishRefusal:
        finish_async = getattr(self._claims, "finish_claim_async", None)
        if not callable(finish_async):
            raise FaucetUnavailable
        try:
            result = await finish_async(before.claim_id, expected_version)
        except CommitOutcomeUnknown:
            return await self._readback_async(before, expected_version)
        except FinishOperationUnresolved:
            raise
        except Exception:  # noqa: BLE001 - no store or driver detail leaves the finisher
            raise FaucetUnavailable from None
        if not isinstance(result, FinishResult) or result not in allowed:
            raise FaucetStoreConflict
        return result

    def _readback(self, before: ClaimState, expected_version: int) -> FinishResult | FinishRefusal:
        """Conclude an unknown COMMIT against the claim read before the call."""
        claim = self._read(before.claim_id)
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
            if claim.version != expected_version:
                return FinishRefusal.STALE_VERSION
            return FinishResult.STILL_OPEN
        if claim.version <= expected_version:
            raise FaucetStoreConflict
        return FinishResult(claim.state.value)
