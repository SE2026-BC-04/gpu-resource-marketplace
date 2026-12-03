"""P2E-13 tests for the existing verifier-to-finalizer handoff boundary.

These tests exercise real TV3 snapshot/verifier values and the existing Manager
coordinator. Injected ports record handoff only; they do not model a durable UoW.
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from uuid import UUID

import pytest

import fixtures_p2c16 as fx
from gpu_marketplace.manager.finalization import InboxFinalizationCoordinator
from gpu_marketplace.result_verification.trusted_snapshot_v1 import (
    InboxCandidateSnapshotV1,
    TrustedContextSnapshotV1,
    TrustedReadUnavailableV1,
    VerificationSnapshotV1,
    verify_snapshot_v1,
)
from gpu_marketplace.result_verification.verifier_v1 import (
    EvidenceIntegrityError,
    ParserDriftError,
    RejectedV1Receipt,
    RejectionCodeV1,
    TrustedKeyError,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
    VerifierInternalError,
)

_RECEIVED_AT = datetime(2030, 1, 1, tzinfo=UTC)
_OTHER_JOB_ID = UUID("aaaaaaaa-1111-4111-8111-111111111111")
_WRONG_KEY_ID = UUID("bbbbbbbb-1111-4111-8111-111111111111")


def _snapshot(
    case: fx.SignedCase,
    *,
    raw: bytes | None = None,
    context_job_id: UUID | None = None,
    key: TrustedWorkerKeyV1 | object | None = None,
) -> VerificationSnapshotV1:
    envelope = case.raw if raw is None else raw
    binding = case.binding
    context = TrustedContextSnapshotV1(
        job_id=context_job_id or binding.job_id,
        attempt_id=binding.attempt_id,
        worker_id=binding.worker_id,
        listing_id=binding.listing_id,
    )
    inbox = InboxCandidateSnapshotV1(
        inbox_id=binding.inbox_id,
        result_id=binding.result_id,
        envelope_sha256=hashlib.sha256(envelope).digest(),
        original_envelope_raw=envelope,
        bound_job_id=binding.job_id,
        bound_attempt_id=binding.attempt_id,
        received_at=_RECEIVED_AT,
    )
    return VerificationSnapshotV1(
        inbox=inbox,
        context=context,
        key=case.key if key is None else key,
    )


def _coordinator(*, candidate, evidence, verify, finalize, deadline, **ports):
    async def locate_candidate():
        return candidate

    async def load_evidence(_candidate):
        if isinstance(evidence, BaseException):
            raise evidence
        return evidence

    async def verify_evidence(value):
        result = verify(value)
        if isinstance(result, BaseException):
            raise result
        return result

    async def finalize_candidate(found, loaded, verdict):
        return finalize(found, loaded, verdict)

    async def evaluate_deadlines():
        return deadline

    return InboxFinalizationCoordinator(
        locate_candidate=locate_candidate,
        load_evidence=load_evidence,
        verify=verify_evidence,
        finalize=finalize_candidate,
        evaluate_deadlines=evaluate_deadlines,
        is_transient_dependency_failure=ports.get(
            "is_transient_dependency_failure", lambda _error: False
        ),
        report_transient_dependency_failure=ports.get(
            "report_transient_dependency_failure", lambda _candidate, _category: None
        ),
    )


@pytest.mark.parametrize(
    ("case_factory", "expected_type", "expected_claim"),
    [
        (fx.success_case, VerifiedV1Receipt, ("SUCCESS", None)),
        (fx.worker_fault_case, VerifiedV1Receipt, ("FAILED", "WORKER_FAULT")),
        (fx.job_fault_case, VerifiedV1Receipt, ("FAILED", "JOB_FAULT")),
        (
            fx.unknown_key_case,
            RejectedV1Receipt,
            RejectionCodeV1.UNKNOWN_KEY,
        ),
        (
            fx.key_worker_mismatch_case,
            RejectedV1Receipt,
            RejectionCodeV1.KEY_WORKER_MISMATCH,
        ),
        (
            fx.context_mismatch_case,
            RejectedV1Receipt,
            RejectionCodeV1.CONTEXT_MISMATCH,
        ),
        (
            fx.invalid_signature_case,
            RejectedV1Receipt,
            RejectionCodeV1.INVALID_SIGNATURE,
        ),
    ],
)
def test_real_verifier_result_crosses_finalizer_boundary_unchanged(
    case_factory, expected_type, expected_claim
):
    case = case_factory()
    snapshot = _snapshot(case)
    verdict = verify_snapshot_v1(snapshot, **fx.LIMITS)
    assert type(verdict) is expected_type
    if isinstance(verdict, VerifiedV1Receipt):
        assert (verdict.outcome, verdict.failure_reason) == expected_claim
    else:
        assert verdict.rejection_code is expected_claim

    finalizer_calls = []
    finalizer_result = object()
    deadline_result = object()
    coordinator = _coordinator(
        candidate=snapshot.inbox,
        evidence=snapshot,
        verify=lambda _evidence: verdict,
        finalize=lambda *args: finalizer_calls.append(args) or finalizer_result,
        deadline=deadline_result,
    )
    observation = asyncio.run(coordinator.run_once())

    assert len(finalizer_calls) == 1
    assert finalizer_calls[0] == (snapshot.inbox, snapshot, verdict)
    assert finalizer_calls[0][2] is verdict
    assert observation.finalization_outcome is finalizer_result
    assert observation.deadline_outcome is deadline_result


@pytest.mark.parametrize(
    ("fault_name", "expected_fault", "expected_category"),
    [
        ("binding", EvidenceIntegrityError, "EVIDENCE_INTEGRITY"),
        ("parser", ParserDriftError, "PARSER_DRIFT"),
        ("key", TrustedKeyError, "TRUSTED_KEY"),
        ("internal", VerifierInternalError, "VERIFIER_INTERNAL"),
    ],
)
def test_real_verifier_faults_are_non_verdict_and_never_reach_finalizer(
    fault_name, expected_fault, expected_category
):
    case = fx.success_case()
    if fault_name == "binding":
        snapshot = _snapshot(case, context_job_id=_OTHER_JOB_ID)
    elif fault_name == "parser":
        snapshot = _snapshot(case, raw=fx.malformed_envelope())
    elif fault_name == "key":
        key = TrustedWorkerKeyV1(
            _WRONG_KEY_ID,
            case.binding.worker_id,
            case.key.public_key_raw,
            None,
        )
        snapshot = _snapshot(case, key=key)
    else:
        snapshot = _snapshot(case)

    if fault_name != "internal":
        with pytest.raises(expected_fault):
            verify_snapshot_v1(snapshot, **fx.LIMITS)

    reported = []
    finalizer_calls = []
    deadline_result = object()

    def verify(evidence):
        if fault_name == "internal":
            return VerifierInternalError("SYNTHETIC_PRIMITIVE_FAILURE")
        return verify_snapshot_v1(evidence, **fx.LIMITS)

    coordinator = _coordinator(
        candidate=snapshot.inbox,
        evidence=snapshot,
        verify=verify,
        finalize=lambda *args: finalizer_calls.append(args),
        deadline=deadline_result,
        report_transient_dependency_failure=lambda candidate, category: reported.append(
            (candidate.inbox_id, category)
        ),
    )
    observation = asyncio.run(coordinator.run_once())

    assert finalizer_calls == []
    assert reported == [(snapshot.inbox.inbox_id, expected_category)]
    assert observation.finalization_outcome is None
    assert observation.deadline_outcome is deadline_result


def test_transient_trusted_read_failure_skips_verifier_and_finalizer():
    candidate = object()
    calls = []
    reported = []
    deadline_result = object()

    async def load(_candidate):
        raise TrustedReadUnavailableV1()

    async def verify(_evidence):
        calls.append("verify")

    async def finalize(*_args):
        calls.append("finalize")

    coordinator = InboxFinalizationCoordinator(
        locate_candidate=lambda: _async_value(candidate),
        load_evidence=load,
        verify=verify,
        finalize=finalize,
        evaluate_deadlines=lambda: _async_value(deadline_result),
        is_transient_dependency_failure=lambda error: isinstance(
            error, TrustedReadUnavailableV1
        ),
        report_transient_dependency_failure=lambda found, category: reported.append(
            (found, category)
        ),
    )
    observation = asyncio.run(coordinator.run_once())

    assert calls == []
    assert reported == [(candidate, "verification_dependency_unavailable")]
    assert observation.finalization_outcome is None
    assert observation.deadline_outcome is deadline_result


@pytest.mark.parametrize("failure", [asyncio.CancelledError(), TimeoutError("bounded wait")])
@pytest.mark.parametrize("failing_port", ["verify", "finalize"])
def test_cancellation_and_timeout_propagate_without_retry_or_local_verdict(
    failure, failing_port
):
    case = fx.success_case()
    snapshot = _snapshot(case)
    verdict = verify_snapshot_v1(snapshot, **fx.LIMITS)
    finalizer_calls = []
    deadline_calls = []

    def verify(_evidence):
        if failing_port == "verify":
            return failure
        return verdict

    def finalize(*args):
        finalizer_calls.append(args)
        if failing_port == "finalize":
            raise failure
        return object()

    async def deadline():
        deadline_calls.append("deadline")
        return object()

    async def verify_port(evidence):
        result = verify(evidence)
        if isinstance(result, BaseException):
            raise result
        return result

    coordinator = InboxFinalizationCoordinator(
        locate_candidate=lambda: _async_value(snapshot.inbox),
        load_evidence=lambda _candidate: _async_value(snapshot),
        verify=verify_port,
        finalize=lambda *args: _async_value(finalize(*args)),
        evaluate_deadlines=deadline,
        is_transient_dependency_failure=lambda _error: False,
        report_transient_dependency_failure=lambda *_args: None,
    )

    with pytest.raises(type(failure)) as raised:
        asyncio.run(coordinator.run_once())

    assert raised.value is failure
    assert len(finalizer_calls) == (1 if failing_port == "finalize" else 0)
    assert deadline_calls == []


async def _async_value(value):
    return value
