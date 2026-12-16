from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier, Lock
from uuid import UUID

import pytest

from gpu_marketplace.common.chain_values import CommitOutcomeUnknown
from gpu_marketplace.escrow_intents.admission import AdmitOutcome, AdmitResult
from gpu_marketplace.escrow_intents.admission_consumer import (
    AdmissionConsumer,
    AdmissionContractViolation,
    AdmissionForbidden,
)
from gpu_marketplace.escrow_intents.ports import (
    Intent,
    IntentRecord,
    IntentStoreUnavailable,
    NewIntent,
)
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.storage.ports import IntentState

CLIENT_ID = UUID("73e62b63-19bf-4f87-b732-fbfdf0bdb15a")
FOREIGN_ID = UUID("f2544495-6e3b-4d7b-85d4-278fc8e5709b")
INTENT_ID = UUID("4f517e66-f972-41a4-b267-587fda7f4435")
JOB_ID = UUID("2429f09d-f85c-42b0-a721-f2fef2a8c11b")
LISTING_ID = UUID("bc89a843-4184-4a41-b783-1f61ae597c40")
NOW = datetime(2026, 12, 16, tzinfo=UTC)


def principal(
    user_id: UUID = CLIENT_ID, role: str = "CLIENT"
) -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(user_id=user_id, role=role)  # type: ignore[arg-type]


def intent_record(
    state: IntentState = IntentState.PENDING,
    *,
    job_id: UUID | None = None,
    decided_at: datetime | None = None,
    request_client_id: UUID = CLIENT_ID,
    record_intent_id: UUID = INTENT_ID,
) -> IntentRecord:
    request = NewIntent(
        client_id=request_client_id,
        request_key="admission-request-0001",
        listing_id=LISTING_ID,
        requested_gpu_count=1,
        duration_seconds=300,
        attachment_object_id=None,
    )
    intent = Intent(
        intent_id=record_intent_id,
        request=request,
        state=state,
        created_at=NOW,
        admit_by=NOW + timedelta(hours=1),
        decided_at=decided_at,
        job_id=job_id,
    )
    return IntentRecord(intent=intent, pinned=None, quote=None)


class ScriptedStore:
    def __init__(self, *records: IntentRecord | None) -> None:
        self.records = list(records)
        self.reads: list[tuple[UUID, UUID]] = []

    def read_intent(self, *, intent_id: UUID, client_id: UUID) -> IntentRecord | None:
        self.reads.append((intent_id, client_id))
        if len(self.records) > 1:
            return self.records.pop(0)
        return self.records[0] if self.records else None


class ScriptedAdmission:
    def __init__(self, *outcomes: AdmitOutcome | Exception) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[UUID, UUID, UUID]] = []

    def admit(
        self, *, intent_id: UUID, client_id: UUID, correlation_id: UUID
    ) -> AdmitOutcome:
        self.calls.append((intent_id, client_id, correlation_id))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def consumer(store: ScriptedStore, admission: ScriptedAdmission) -> AdmissionConsumer:
    return AdmissionConsumer(
        store=store,  # type: ignore[arg-type]
        admission=admission,  # type: ignore[arg-type]
    )


def test_non_client_is_refused_before_intent_or_admission_access() -> None:
    store = ScriptedStore(intent_record())
    admission = ScriptedAdmission(AdmitOutcome(AdmitResult.ADMITTED, JOB_ID))

    with pytest.raises(AdmissionForbidden):
        consumer(store, admission).admit(
            principal=principal(role="WORKER"), intent_id=INTENT_ID
        )

    assert store.reads == []
    assert admission.calls == []


def test_owner_scoped_missing_or_foreign_intent_never_calls_admission() -> None:
    store = ScriptedStore(None)
    admission = ScriptedAdmission()

    outcome = consumer(store, admission).admit(
        principal=principal(), intent_id=INTENT_ID
    )

    assert outcome == AdmitOutcome(AdmitResult.INTENT_NOT_FOUND, None)
    assert store.reads == [(INTENT_ID, CLIENT_ID)]
    assert admission.calls == []


@pytest.mark.parametrize(
    ("request_client_id", "record_intent_id"),
    [(FOREIGN_ID, INTENT_ID), (CLIENT_ID, FOREIGN_ID)],
)
def test_mismatched_owner_or_intent_readback_fails_closed(
    request_client_id: UUID, record_intent_id: UUID
) -> None:
    store = ScriptedStore(
        intent_record(
            request_client_id=request_client_id, record_intent_id=record_intent_id
        )
    )
    admission = ScriptedAdmission()

    with pytest.raises(AdmissionContractViolation):
        consumer(store, admission).admit(principal=principal(), intent_id=INTENT_ID)

    assert admission.calls == []


@pytest.mark.parametrize(
    ("state", "job_id", "result"),
    [
        (IntentState.ADMITTED, JOB_ID, AdmitResult.ALREADY_ADMITTED),
        (IntentState.ABORTED_NO_JOB, None, AdmitResult.ALREADY_ABORTED),
    ],
)
def test_decided_replay_uses_authoritative_signature_free_readback(
    state: IntentState, job_id: UUID | None, result: AdmitResult
) -> None:
    store = ScriptedStore(intent_record(state, job_id=job_id, decided_at=NOW))
    admission = ScriptedAdmission()

    outcome = consumer(store, admission).admit(
        principal=principal(), intent_id=INTENT_ID
    )

    assert outcome == AdmitOutcome(result, job_id)
    assert admission.calls == []


def test_pending_intent_delegates_atomic_admission_and_returns_only_committed_job_id() -> (
    None
):
    store = ScriptedStore(intent_record())
    admission = ScriptedAdmission(AdmitOutcome(AdmitResult.ADMITTED, JOB_ID))

    outcome = consumer(store, admission).admit(
        principal=principal(), intent_id=INTENT_ID
    )

    assert outcome == AdmitOutcome(AdmitResult.ADMITTED, JOB_ID)
    assert len(admission.calls) == 1
    assert admission.calls[0][:2] == (INTENT_ID, CLIENT_ID)
    assert isinstance(admission.calls[0][2], UUID)


@pytest.mark.parametrize(
    "result",
    [
        AdmitResult.ESCROW_NOT_FINALIZED,
        AdmitResult.NOT_COMMITTED,
        AdmitResult.NOT_PUBLISHED,
        AdmitResult.DEADLINE_PASSED,
        AdmitResult.PAYER_BINDING_STALE,
        AdmitResult.PROVIDER_STALE,
    ],
)
def test_funding_refusals_and_pending_finality_never_expose_a_job(
    result: AdmitResult,
) -> None:
    store = ScriptedStore(intent_record())
    admission = ScriptedAdmission(AdmitOutcome(result, None))

    outcome = consumer(store, admission).admit(
        principal=principal(), intent_id=INTENT_ID
    )

    assert outcome == AdmitOutcome(result, None)
    assert outcome.result not in {AdmitResult.ADMITTED, AdmitResult.ALREADY_ADMITTED}


def test_unknown_commit_readback_recovers_committed_job_without_retry() -> None:
    store = ScriptedStore(
        intent_record(),
        intent_record(IntentState.ADMITTED, job_id=JOB_ID, decided_at=NOW),
    )
    admission = ScriptedAdmission(CommitOutcomeUnknown())

    outcome = consumer(store, admission).admit(
        principal=principal(), intent_id=INTENT_ID
    )

    assert outcome == AdmitOutcome(AdmitResult.ALREADY_ADMITTED, JOB_ID)
    assert len(admission.calls) == 1
    assert len(store.reads) == 2


def test_unknown_commit_readback_of_abort_returns_no_job_and_does_not_retry() -> None:
    store = ScriptedStore(
        intent_record(),
        intent_record(IntentState.ABORTED_NO_JOB, decided_at=NOW),
    )
    admission = ScriptedAdmission(CommitOutcomeUnknown())

    outcome = consumer(store, admission).admit(
        principal=principal(), intent_id=INTENT_ID
    )

    assert outcome == AdmitOutcome(AdmitResult.ALREADY_ABORTED, None)
    assert len(admission.calls) == 1
    assert len(store.reads) == 2


def test_unknown_commit_pending_readback_retries_once_with_same_correlation_id() -> (
    None
):
    store = ScriptedStore(intent_record(), intent_record())
    admission = ScriptedAdmission(
        CommitOutcomeUnknown(),
        AdmitOutcome(AdmitResult.ADMITTED, JOB_ID),
    )

    outcome = consumer(store, admission).admit(
        principal=principal(), intent_id=INTENT_ID
    )

    assert outcome == AdmitOutcome(AdmitResult.ADMITTED, JOB_ID)
    assert len(admission.calls) == 2
    assert admission.calls[0][2] == admission.calls[1][2]
    assert len(store.reads) == 2


def test_repeated_unknown_commit_never_claims_success_without_decision_readback() -> (
    None
):
    store = ScriptedStore(intent_record(), intent_record(), intent_record())
    admission = ScriptedAdmission(CommitOutcomeUnknown(), CommitOutcomeUnknown())

    with pytest.raises(CommitOutcomeUnknown):
        consumer(store, admission).admit(principal=principal(), intent_id=INTENT_ID)

    assert len(admission.calls) == 2
    assert len(store.reads) == 3


def test_unavailable_authoritative_readback_preserves_unknown_outcome() -> None:
    class UnavailableStore(ScriptedStore):
        def read_intent(
            self, *, intent_id: UUID, client_id: UUID
        ) -> IntentRecord | None:
            if self.reads:
                raise IntentStoreUnavailable
            return super().read_intent(intent_id=intent_id, client_id=client_id)

    store = UnavailableStore(intent_record())
    admission = ScriptedAdmission(CommitOutcomeUnknown())

    with pytest.raises(IntentStoreUnavailable):
        consumer(store, admission).admit(principal=principal(), intent_id=INTENT_ID)

    assert len(admission.calls) == 1


@pytest.mark.parametrize(
    ("state", "job_id", "decided_at"),
    [
        (IntentState.ADMITTED, None, NOW),
        (IntentState.PENDING, JOB_ID, None),
        (IntentState.ABORTED_NO_JOB, JOB_ID, NOW),
    ],
)
def test_inconsistent_authoritative_decision_is_never_reported_as_success(
    state: IntentState, job_id: UUID | None, decided_at: datetime | None
) -> None:
    store = ScriptedStore(intent_record(state, job_id=job_id, decided_at=decided_at))
    admission = ScriptedAdmission()

    with pytest.raises(AdmissionContractViolation):
        consumer(store, admission).admit(principal=principal(), intent_id=INTENT_ID)

    assert admission.calls == []


@pytest.mark.parametrize(
    "outcome",
    [
        AdmitOutcome(AdmitResult.ADMITTED, None),
        AdmitOutcome(AdmitResult.ESCROW_NOT_FINALIZED, JOB_ID),
    ],
)
def test_invalid_port_outcome_cannot_create_a_false_admission_response(
    outcome: AdmitOutcome,
) -> None:
    store = ScriptedStore(intent_record())
    admission = ScriptedAdmission(outcome)

    with pytest.raises(AdmissionContractViolation):
        consumer(store, admission).admit(principal=principal(), intent_id=INTENT_ID)


def test_concurrent_requests_rely_on_canonical_atomic_admit_replay() -> None:
    store = ScriptedStore(intent_record(), intent_record())
    barrier = Barrier(2)
    lock = Lock()
    first = True
    calls = 0

    class ConcurrentAdmission:
        def admit(
            self, *, intent_id: UUID, client_id: UUID, correlation_id: UUID
        ) -> AdmitOutcome:
            nonlocal first, calls
            barrier.wait(timeout=2)
            with lock:
                calls += 1
                result = AdmitResult.ADMITTED if first else AdmitResult.ALREADY_ADMITTED
                first = False
            return AdmitOutcome(result, JOB_ID)

    api = AdmissionConsumer(store=store, admission=ConcurrentAdmission())  # type: ignore[arg-type]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(
            pool.map(
                lambda _: api.admit(principal=principal(), intent_id=INTENT_ID),
                range(2),
            )
        )

    assert calls == 2
    assert {outcome.result for outcome in outcomes} == {
        AdmitResult.ADMITTED,
        AdmitResult.ALREADY_ADMITTED,
    }
    assert {outcome.job_id for outcome in outcomes} == {JOB_ID}
