"""Client-side orchestration for the canonical B-ADMIT capability.

This consumer does not submit a BIND transaction or decide funding finality. It
delegates those authoritative checks and the atomic Job creation to
``IntentAdmission``. It only owns authenticated Client scoping and recovery of
an ambiguous admission commit through ``EscrowIntentStore.read_intent``.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from gpu_marketplace.common.chain_values import CommitOutcomeUnknown
from gpu_marketplace.escrow_intents.admission import (
    AdmitOutcome,
    AdmitResult,
    IntentAdmission,
)
from gpu_marketplace.escrow_intents.ports import (
    EscrowIntentStore,
    Intent,
    IntentRecord,
    NewIntent,
)
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.storage.ports import IntentState


class AdmissionForbidden(PermissionError):
    """The authenticated principal is not a Client."""


class AdmissionContractViolation(RuntimeError):
    """A consumer dependency returned an outcome outside the accepted port."""


class AdmissionConsumer:
    """Scope B-ADMIT to an authenticated Client and reconcile unknown commits."""

    def __init__(self, *, store: EscrowIntentStore, admission: IntentAdmission) -> None:
        self._store = store
        self._admission = admission

    def admit(
        self, *, principal: AuthenticatedPrincipal, intent_id: UUID
    ) -> AdmitOutcome:
        """Attempt the one canonical atomic admission for the owning Client.

        A committed decision is read from the signature-free intent record. A
        ``CommitOutcomeUnknown`` is never treated as success: authoritative
        readback decides whether it committed, rolled back, or remains unknown.
        Only a confirmed ``ADMITTED`` result carries a Job ID to the caller.
        """
        client_id = self._client_id(principal)
        if not isinstance(intent_id, UUID):
            raise TypeError("intent_id")

        record = self._store.read_intent(intent_id=intent_id, client_id=client_id)
        if record is None:
            return AdmitOutcome(AdmitResult.INTENT_NOT_FOUND, None)
        decided = _decision_from_record(
            record, intent_id=intent_id, client_id=client_id
        )
        if decided is not None:
            return decided

        correlation_id = uuid4()
        try:
            return _validate_outcome(
                self._admission.admit(
                    intent_id=intent_id,
                    client_id=client_id,
                    correlation_id=correlation_id,
                )
            )
        except CommitOutcomeUnknown:
            record = self._store.read_intent(intent_id=intent_id, client_id=client_id)
            if record is None:
                return AdmitOutcome(AdmitResult.INTENT_NOT_FOUND, None)
            decided = _decision_from_record(
                record, intent_id=intent_id, client_id=client_id
            )
            if decided is not None:
                return decided

            # The read takes the same intent lock as the write, so PENDING is
            # authoritative evidence of rollback. Repeat once with the same
            # correlation ID; a second unknown outcome must remain unknown.
            try:
                return _validate_outcome(
                    self._admission.admit(
                        intent_id=intent_id,
                        client_id=client_id,
                        correlation_id=correlation_id,
                    )
                )
            except CommitOutcomeUnknown:
                record = self._store.read_intent(
                    intent_id=intent_id, client_id=client_id
                )
                if record is None:
                    return AdmitOutcome(AdmitResult.INTENT_NOT_FOUND, None)
                decided = _decision_from_record(
                    record, intent_id=intent_id, client_id=client_id
                )
                if decided is not None:
                    return decided
                raise CommitOutcomeUnknown from None

    @staticmethod
    def _client_id(principal: AuthenticatedPrincipal) -> UUID:
        if (
            type(principal) is not AuthenticatedPrincipal
            or principal.status != "ACTIVE"
            or principal.role != "CLIENT"
            or not isinstance(principal.user_id, UUID)
        ):
            raise AdmissionForbidden
        return principal.user_id


def _decision_from_record(
    record: IntentRecord, *, intent_id: UUID, client_id: UUID
) -> AdmitOutcome | None:
    if type(record) is not IntentRecord or type(record.intent) is not Intent:
        raise AdmissionContractViolation("invalid signature-free intent readback")
    intent = record.intent
    if (
        intent.intent_id != intent_id
        or type(intent.request) is not NewIntent
        or intent.request.client_id != client_id
    ):
        raise AdmissionContractViolation(
            "owner-scoped intent readback changed identity"
        )
    if intent.state is IntentState.PENDING:
        if intent.job_id is not None or intent.decided_at is not None:
            raise AdmissionContractViolation("pending intent carries a decision")
        return None
    if intent.state is IntentState.ADMITTED:
        if not isinstance(intent.job_id, UUID) or not isinstance(
            intent.decided_at, datetime
        ):
            raise AdmissionContractViolation(
                "admitted intent lacks its committed Job identity"
            )
        return AdmitOutcome(AdmitResult.ALREADY_ADMITTED, intent.job_id)
    if intent.state is IntentState.ABORTED_NO_JOB:
        if intent.job_id is not None or not isinstance(intent.decided_at, datetime):
            raise AdmissionContractViolation(
                "aborted intent has an invalid decision identity"
            )
        return AdmitOutcome(AdmitResult.ALREADY_ABORTED, None)
    raise AdmissionContractViolation("unknown intent state")


def _validate_outcome(outcome: AdmitOutcome) -> AdmitOutcome:
    if type(outcome) is not AdmitOutcome or not isinstance(outcome.result, AdmitResult):
        raise AdmissionContractViolation("invalid B-ADMIT outcome")
    if outcome.result in {AdmitResult.ADMITTED, AdmitResult.ALREADY_ADMITTED}:
        if not isinstance(outcome.job_id, UUID):
            raise AdmissionContractViolation(
                "successful admission lacks a Job identity"
            )
    elif outcome.job_id is not None:
        raise AdmissionContractViolation("non-admission outcome carries a Job identity")
    return outcome
