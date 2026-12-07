"""Bounded API owner for callback UoW cleanup reports and late completion."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import logging
import math
from threading import Condition, Lock
from typing import Any
from uuid import uuid4

from gpu_marketplace.common.uow_cleanup import CleanupDisposition, UowCleanupReport
from gpu_marketplace.result_ingress.ports import (
    DependencyUnavailable,
    Collision,
    ExactDuplicate,
    Ineligible,
    IngestOutcome,
    Stored,
    UntrustedContext,
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _Operation:
    operation_id: str
    issued: set[str] = field(default_factory=lambda: {"write"})
    reports: dict[str, UowCleanupReport] = field(default_factory=dict)
    delivery_fault: bool = False


@dataclass(frozen=True, slots=True)
class _UnresolvedOperation:
    operation_id: str
    reports: tuple[UowCleanupReport, ...]
    outcome: object | None
    fault_type: str | None


class CallbackCleanupOwner:
    """Own each ingress write and any read-only COMMIT reconciliation.

    A report is operation-bound by its one-shot closure. Missing, duplicate, or
    UNRESOLVED cleanup is retained under a redacted operation id and turns callback
    admission fail-closed. The provider's business COMMIT outcome is not rewritten.
    """

    def __init__(self, provider: Any, *, max_in_flight: int) -> None:
        if type(max_in_flight) is not int or max_in_flight < 1:
            raise ValueError("max_in_flight must be a positive integer")
        self._provider = provider
        self._max_in_flight = max_in_flight
        self._condition = Condition(Lock())
        self._accepting = True
        self._in_flight: dict[str, _Operation] = {}
        self._unresolved: dict[str, _UnresolvedOperation] = {}

    def ingest_signed_result(
        self, raw: bytes, ctx: UntrustedContext, listing_hint: Any
    ) -> IngestOutcome:
        operation = self._begin()
        try:
            result = self._provider.ingest_signed_result(
                raw,
                ctx,
                listing_hint,
                report=self._sink(operation, "write"),
                reconcile_report=lambda: self._issue_reconciliation_sink(operation),
            )
        except BaseException as primary:
            self._finish(operation, fault=primary)
            raise
        if type(result) not in {Stored, ExactDuplicate, Collision, Ineligible}:
            with self._condition:
                operation.delivery_fault = True
            self._finish(operation, result=result, fault=TypeError("invalid result type"))
            raise DependencyUnavailable() from None
        if not self._finish(operation, result=result):
            # The write result may be durable; report dependency failure so the exact
            # immutable callback receipt can be retried through the provider's dedupe.
            raise DependencyUnavailable() from None
        return result

    def _begin(self) -> _Operation:
        with self._condition:
            if (
                not self._accepting
                or self._unresolved
                or len(self._in_flight) >= self._max_in_flight
            ):
                raise DependencyUnavailable()
            operation = _Operation(str(uuid4()))
            self._in_flight[operation.operation_id] = operation
            return operation

    def _sink(self, operation: _Operation, phase: str) -> Callable[[UowCleanupReport], None]:
        def receive(report: UowCleanupReport) -> None:
            with self._condition:
                if (
                    type(report) is not UowCleanupReport
                    or phase not in operation.issued
                    or phase in operation.reports
                ):
                    operation.delivery_fault = True
                    return
                operation.reports[phase] = report
                self._condition.notify_all()

        return receive

    def _issue_reconciliation_sink(self, operation: _Operation) -> Callable[[UowCleanupReport], None]:
        with self._condition:
            if "write" not in operation.reports or "reconcile" in operation.issued:
                operation.delivery_fault = True
                return self._sink(operation, "reconcile")
            operation.issued.add("reconcile")
        return self._sink(operation, "reconcile")

    def _finish(
        self,
        operation: _Operation,
        *,
        result: object | None = None,
        fault: BaseException | None = None,
    ) -> bool:
        with self._condition:
            complete = (
                not operation.delivery_fault
                and set(operation.reports) == operation.issued
                and bool(operation.reports)
            )
            reports = tuple(operation.reports.values())
            all_reports_safe = all(
                report.disposition
                in {
                    CleanupDisposition.CLEAN,
                    CleanupDisposition.INVALIDATED,
                    CleanupDisposition.NO_OWNERSHIP_ACQUIRED,
                }
                for report in reports
            )
            successful_receipt = type(result) in {Stored, ExactDuplicate}
            if successful_receipt and any(
                report.disposition
                not in {CleanupDisposition.CLEAN, CleanupDisposition.INVALIDATED}
                for report in reports
            ):
                all_reports_safe = False
            safe = complete and all_reports_safe
            self._in_flight.pop(operation.operation_id, None)
            if not safe:
                self._unresolved[operation.operation_id] = _UnresolvedOperation(
                    operation_id=operation.operation_id,
                    reports=reports,
                    outcome=result,
                    fault_type=type(fault).__name__ if fault is not None else None,
                )
                dispositions = ",".join(report.disposition.value for report in reports) or "missing"
                logger.error("callback_cleanup_unresolved dispositions=%s", dispositions)
            else:
                dispositions = ",".join(report.disposition.value for report in reports)
                logger.info("callback_cleanup_verified dispositions=%s", dispositions)
            self._condition.notify_all()
            return safe

    def is_ready(self) -> bool:
        with self._condition:
            return self._accepting and not self._unresolved

    def snapshot(self) -> dict[str, object]:
        """Redacted owner state; report contents and business identifiers are omitted."""
        with self._condition:
            return {
                "accepting": self._accepting,
                "in_flight": len(self._in_flight),
                "unresolved_operation_ids": tuple(sorted(self._unresolved)),
                "unresolved_cleanup_dispositions": {
                    operation_id: tuple(report.disposition.value for report in item.reports)
                    for operation_id, item in sorted(self._unresolved.items())
                },
            }

    async def close_and_drain(self, timeout_seconds: float) -> bool:
        try:
            valid_timeout = (
                type(timeout_seconds) in (int, float)
                and math.isfinite(timeout_seconds)
                and timeout_seconds > 0
            )
        except OverflowError:
            valid_timeout = False
        if not valid_timeout:
            raise ValueError("timeout_seconds must be positive")
        with self._condition:
            self._accepting = False

        def wait_for_calls() -> bool:
            with self._condition:
                drained = self._condition.wait_for(
                    lambda: not self._in_flight, timeout=float(timeout_seconds)
                )
                return drained and not self._unresolved

        return await asyncio.to_thread(wait_for_calls)
