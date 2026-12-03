"""Non-durable P2E-16 boundaries using the existing Manager and verifier ports."""

import asyncio
import dataclasses

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import test_trusted_snapshot_v1 as fixtures
import test_unit_of_work as uow_fixtures

from gpu_marketplace.manager.finalization import InboxFinalizationCoordinator
from gpu_marketplace.result_verification.trusted_snapshot_v1 import TrustedReadUnavailableV1
from gpu_marketplace.result_verification.verifier_v1 import (
    EvidenceIntegrityError,
    ParserDriftError,
    RejectionCodeV1,
    KEY_ABSENT,
    RejectedV1Receipt,
    VerifiedV1Receipt,
    TrustedKeyError,
    VerifierInternalError,
)
from gpu_marketplace.repositories.unit_of_work import CommitRolledBack, CommitUnknown


def test_definitive_rejections_are_four_distinct_codes():
    assert {item.value for item in RejectionCodeV1} == {
        "UNKNOWN_KEY", "KEY_WORKER_MISMATCH", "CONTEXT_MISMATCH", "INVALID_SIGNATURE"
    }


def test_real_verified_receipt_preserves_snapshot_provenance_without_writes():
    source = fixtures.snapshot()
    port = fixtures.PortDouble(source)
    receipt = fixtures.run(port)
    assert type(receipt) is VerifiedV1Receipt
    assert receipt.inbox_id == source.inbox.inbox_id
    assert receipt.result_id == source.inbox.result_id
    assert receipt.envelope_sha256 == source.inbox.envelope_sha256
    assert (receipt.job_id, receipt.attempt_id, receipt.worker_id, receipt.listing_id) == (
        source.context.job_id, source.context.attempt_id,
        source.context.worker_id, source.context.listing_id,
    )
    assert receipt.key_id == source.key.key_id
    assert port.writes == []


@pytest.mark.parametrize("code", list(RejectionCodeV1))
def test_real_rejections_preserve_code_and_never_write(code):
    raw = fixtures.signed_envelope()
    key = fixtures.k1_row()
    if code is RejectionCodeV1.UNKNOWN_KEY:
        key = KEY_ABSENT
    elif code is RejectionCodeV1.KEY_WORKER_MISMATCH:
        key = fixtures.k1_row(worker_id=fixtures.OTHER_ID)
    elif code is RejectionCodeV1.CONTEXT_MISMATCH:
        raw = fixtures.signed_envelope(listing_id=str(fixtures.OTHER_ID))
    else:
        raw = fixtures.signed_envelope(Ed25519PrivateKey.generate())
    source = fixtures.snapshot(raw, key=key)
    port = fixtures.PortDouble(source)
    result = fixtures.run(port)
    assert type(result) is RejectedV1Receipt
    assert result.rejection_code is code
    assert (result.inbox_id, result.result_id, result.envelope_sha256) == (
        source.inbox.inbox_id, source.inbox.result_id, source.inbox.envelope_sha256,
    )
    assert port.writes == []


def test_modified_carrier_is_not_proof_of_origin():
    receipt = fixtures.run(fixtures.PortDouble(fixtures.snapshot()))
    modified = dataclasses.replace(receipt, job_id=fixtures.OTHER_ID)
    assert type(modified) is VerifiedV1Receipt
    assert modified.job_id != fixtures.JOB_ID
    # The accepted TV2 locked recheck remains the authority, not the carrier type.


def test_trusted_read_failure_never_calls_verifier(monkeypatch):
    calls = []
    monkeypatch.setattr(fixtures.snapshot_module, "verify_signed_result_v1", lambda *a, **k: calls.append("verify"))
    port = fixtures.PortDouble(error=TimeoutError("synthetic"))
    with pytest.raises(TrustedReadUnavailableV1):
        fixtures.run(port)
    assert calls == []
    assert port.writes == []


def test_incorrect_inbox_binding_is_integrity_fault_without_write():
    raw = fixtures.signed_envelope()
    source = fixtures.snapshot(raw, inbox=fixtures.inbox_for(raw, bound_job_id=fixtures.OTHER_ID))
    port = fixtures.PortDouble(source)
    with pytest.raises(EvidenceIntegrityError):
        fixtures.run(port)
    assert port.writes == []


@pytest.mark.parametrize("sqlstate, expected", [("40001", CommitRolledBack), ("40003", CommitUnknown)])
def test_uow_preserves_commit_uncertainty_and_never_retries(sqlstate, expected):
    session = uow_fixtures._FakeSession(errors={"commit": uow_fixtures._commit_error(sqlstate)})
    result = uow_fixtures._unit(session).write(uow_fixtures._body)
    assert type(result) is expected
    assert result.intended == "outcome"
    assert session.calls.count("body") == session.calls.count("commit") == 1


@pytest.mark.parametrize("fault", [EvidenceIntegrityError, ParserDriftError, TrustedKeyError, VerifierInternalError, TrustedReadUnavailableV1, TimeoutError])
def test_fault_does_not_finalize_and_other_candidate_can_progress(fault):
    async def scenario():
        candidates = iter(("ambiguous", "unrelated"))
        calls = []
        reports = []
        verified = object()

        async def locate():
            return next(candidates)

        async def load(candidate):
            if candidate == "ambiguous" and fault in (TrustedReadUnavailableV1, TimeoutError):
                raise fault()
            return candidate

        async def verify(evidence):
            if evidence == "ambiguous":
                raise fault("synthetic")
            return verified

        async def finalize(candidate, evidence, verdict):
            calls.append((candidate, evidence, verdict))
            return None

        async def deadline():
            return None  # An injected observation, not proof of durable fallback.

        coordinator = InboxFinalizationCoordinator(
            locate_candidate=locate, load_evidence=load, verify=verify,
            finalize=finalize, evaluate_deadlines=deadline,
            is_transient_dependency_failure=lambda exc: isinstance(exc, (TrustedReadUnavailableV1, TimeoutError)),
            report_transient_dependency_failure=lambda candidate, code: reports.append((candidate, code)),
        )
        first = await coordinator.run_once()
        assert first.finalization_outcome is None
        assert calls == []
        assert len(reports) == 1
        await coordinator.run_once()
        assert calls == [("unrelated", "unrelated", verified)]

    asyncio.run(scenario())


def test_empty_candidate_requires_owner_deadline_evaluation():
    async def scenario():
        calls = []
        marker = object()

        async def locate():
            return None

        async def forbidden(*args):
            pytest.fail("empty scan must not invoke candidate processing")

        async def deadline():
            calls.append("owner")
            return marker

        coordinator = InboxFinalizationCoordinator(
            locate_candidate=locate, load_evidence=forbidden, verify=forbidden,
            finalize=forbidden, evaluate_deadlines=deadline,
            is_transient_dependency_failure=lambda exc: False,
            report_transient_dependency_failure=lambda candidate, code: None,
        )
        result = await coordinator.run_once()
        assert result.deadline_outcome is marker
        assert result.finalization_outcome is None
        assert calls == ["owner"]

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", [asyncio.CancelledError, RuntimeError])
def test_cancel_or_unexpected_port_error_propagates_without_retry(failure):
    async def scenario():
        calls = []
        error = failure("synthetic unresolved operation")

        async def locate():
            return "candidate"

        async def value(*args):
            return object()

        async def finalize(*args):
            calls.append("finalize")
            raise error

        async def deadline():
            calls.append("deadline")

        coordinator = InboxFinalizationCoordinator(
            locate_candidate=locate, load_evidence=value, verify=value,
            finalize=finalize, evaluate_deadlines=deadline,
            is_transient_dependency_failure=lambda exc: False,
            report_transient_dependency_failure=lambda candidate, code: None,
        )
        with pytest.raises(failure) as caught:
            await coordinator.run_once()
        assert caught.value is error
        assert calls == ["finalize"]

    asyncio.run(scenario())
