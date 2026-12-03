"""TV3 GA-6: tests for the rejection assessment issued from a trusted snapshot.

Authority: ``DEC-P2B-GA6-SEAM-ACCEPT-03`` (#140, comment 7368891546) and TV3's issuance contract
(#140, comment 7370362764). Scope is the pure verifier side only: ``KeyFactsV1``,
``RejectionAssessmentV1``, ``assess_rejection_v1`` and the optional ``report`` keyword of the trusted
read port, all in ``result_verification/trusted_snapshot_v1.py``.

1. PIN. Behaviour of the existing verifier that the assessment must keep: the four definitive codes in
   their fixed order, the typed faults that are never verdicts, a retired key still verifying, and the
   CURRENT provenance gap of ``RejectedV1Receipt``. These tests do not use the new API.
2. ASSESSMENT. The new API, called directly through port doubles defined here. No ``xfail``.

Nothing here touches a database, a lock or a write: durable rejection stays on HOLD
(``DURABLE_REJECTION_HOLD``). All limits are the ``PROPOSED_*`` values of ``key_fixtures_v1.LIMITS``
(``PENDING_PARAMS``), passed explicitly.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import inspect
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from gpu_marketplace.result_verification import (
    trusted_snapshot_v1,
    verifier_v1,
    wire_v1,
)
from gpu_marketplace.result_verification.trusted_snapshot_v1 import (
    InboxCandidateSnapshotV1,
    TrustedContextSnapshotV1,
    TrustedReadUnavailableV1,
    VerificationSnapshotV1,
    read_and_verify_v1,
    verify_snapshot_v1,
)
from gpu_marketplace.result_verification.verifier_v1 import (
    KEY_ABSENT,
    EvidenceIntegrityError,
    ParserDriftError,
    RejectedV1Receipt,
    RejectionCodeV1,
    SignedV1VerificationFault,
    TrustedKeyError,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
    VerifierInternalError,
    verify_signed_result_v1,
)
from key_fixtures_v1 import (
    LIMITS,
    Signer,
    binding_for,
    lookup_then_verify,
    new_signer,
    signed_envelope,
)

WORKER_A = UUID("44444444-4444-4444-8444-444444444444")
WORKER_B = UUID("bbbbbbbb-4444-4444-8444-444444444444")
K1_ID = UUID("66666666-6666-4666-8666-666666666666")
K2_ID = UUID("cccccccc-6666-4666-8666-666666666666")
INBOX_ID = UUID("77777777-7777-4777-8777-777777777777")  # the id ``key_fixtures_v1.binding_for`` uses
OTHER_ID = UUID("99999999-9999-4999-8999-999999999999")
RECEIVED_AT = datetime(2026, 12, 3, 8, 0, 0, tzinfo=UTC)
RETIRED_AT = datetime(2026, 12, 1, tzinfo=UTC)
FOUR_CODES = list(RejectionCodeV1)


# =============================================================================== scenarios


@dataclass(frozen=True)
class Case:
    """One stored envelope with the trusted rows a verification of it reads."""

    raw: bytes
    key: TrustedWorkerKeyV1 | verifier_v1.KeyAbsentV1
    job_id: UUID
    attempt_id: UUID
    worker_id: UUID
    listing_id: UUID

    def binding(self) -> verifier_v1.TrustedInboxBindingV1:
        return dataclasses.replace(
            binding_for(self.raw),
            job_id=self.job_id,
            attempt_id=self.attempt_id,
            worker_id=self.worker_id,
            listing_id=self.listing_id,
        )

    def verify(self):
        return verify_signed_result_v1(self.raw, binding=self.binding(), key=self.key, **LIMITS)

    def snapshot(self, *, raw: bytes | None = None, sha256: bytes | None = None) -> VerificationSnapshotV1:
        binding = self.binding()
        return VerificationSnapshotV1(
            inbox=InboxCandidateSnapshotV1(
                inbox_id=binding.inbox_id,
                result_id=binding.result_id,
                envelope_sha256=sha256 or hashlib.sha256(raw or self.raw).digest(),
                original_envelope_raw=raw or self.raw,
                bound_job_id=binding.job_id,
                bound_attempt_id=binding.attempt_id,
                received_at=RECEIVED_AT,
            ),
            context=TrustedContextSnapshotV1(
                job_id=binding.job_id,
                attempt_id=binding.attempt_id,
                worker_id=binding.worker_id,
                listing_id=binding.listing_id,
            ),
            key=self.key,
        )


def signer_k1() -> Signer:
    return new_signer(K1_ID, WORKER_A)


def case_for(code: RejectionCodeV1 | None, signer: Signer | None = None) -> Case:
    """A stored envelope for which the verifier answers ``code`` (``None``: it verifies)."""
    signer = signer or signer_k1()
    raw = signed_envelope(signer)
    base = binding_for(raw)
    ids = {
        "job_id": base.job_id,
        "attempt_id": base.attempt_id,
        "worker_id": base.worker_id,
        "listing_id": base.listing_id,
    }
    key: TrustedWorkerKeyV1 | verifier_v1.KeyAbsentV1 = signer.row()
    if code is RejectionCodeV1.UNKNOWN_KEY:
        key = KEY_ABSENT
    elif code is RejectionCodeV1.KEY_WORKER_MISMATCH:
        key = signer.row(worker_id=WORKER_B)
    elif code is RejectionCodeV1.INVALID_SIGNATURE:
        key = new_signer(K1_ID, WORKER_A).row()  # same registry identity, another public key
    elif code is RejectionCodeV1.CONTEXT_MISMATCH:
        ids["listing_id"] = OTHER_ID
    return Case(raw=raw, key=key, **ids)


def outcome(case: Case):
    """``("verdict", receipt)`` or ``("fault", exception)``; any other exception is a test bug."""
    try:
        return "verdict", case.verify()
    except SignedV1VerificationFault as fault:
        return "fault", fault


# ============================================================================ group 1: PIN


@pytest.mark.parametrize("code", FOUR_CODES)
def test_pin_each_definitive_code_is_produced_with_the_examined_rows_identity(code) -> None:
    case = case_for(code)
    receipt = case.verify()
    assert type(receipt) is RejectedV1Receipt
    assert receipt.rejection_code is code
    binding = case.binding()
    assert (receipt.inbox_id, receipt.result_id, receipt.job_id, receipt.attempt_id) == (
        binding.inbox_id,
        binding.result_id,
        binding.job_id,
        binding.attempt_id,
    )
    assert receipt.envelope_sha256 == hashlib.sha256(case.raw).digest()


def test_pin_the_closed_enum_has_exactly_the_four_codes() -> None:
    assert {code.value for code in RejectionCodeV1} == {
        "UNKNOWN_KEY",
        "KEY_WORKER_MISMATCH",
        "CONTEXT_MISMATCH",
        "INVALID_SIGNATURE",
    }


def test_pin_an_honest_receipt_is_verified_not_rejected() -> None:
    receipt = case_for(None).verify()
    assert type(receipt) is VerifiedV1Receipt


def _two_failures(first: RejectionCodeV1, second: RejectionCodeV1) -> Case:
    """An envelope that satisfies the condition of both ``first`` and ``second``."""
    wanted = {first, second}
    case = case_for(None)
    if RejectionCodeV1.CONTEXT_MISMATCH in wanted:
        case = dataclasses.replace(case, listing_id=OTHER_ID)
    if RejectionCodeV1.UNKNOWN_KEY in wanted:
        return dataclasses.replace(case, key=KEY_ABSENT)
    key = new_signer(K1_ID, WORKER_A).row()  # another public key: the signature fails
    if RejectionCodeV1.KEY_WORKER_MISMATCH in wanted:
        key = dataclasses.replace(key, worker_id=WORKER_B)
    return dataclasses.replace(case, key=key)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (RejectionCodeV1.CONTEXT_MISMATCH, RejectionCodeV1.UNKNOWN_KEY),
        (RejectionCodeV1.CONTEXT_MISMATCH, RejectionCodeV1.KEY_WORKER_MISMATCH),
        (RejectionCodeV1.CONTEXT_MISMATCH, RejectionCodeV1.INVALID_SIGNATURE),
        (RejectionCodeV1.KEY_WORKER_MISMATCH, RejectionCodeV1.INVALID_SIGNATURE),
    ],
    ids=["context>unknown-key", "context>worker-mismatch", "context>signature", "worker-mismatch>signature"],
)
def test_pin_when_two_conditions_hold_the_earlier_code_wins(first, second) -> None:
    kind, receipt = outcome(_two_failures(first, second))
    assert kind == "verdict" and receipt.rejection_code is first


def test_pin_an_absent_key_is_unknown_key_even_with_a_broken_signature() -> None:
    envelope = json.loads(case_for(None).raw)
    envelope["signature"] = "A" * 86
    broken = json.dumps(envelope, separators=(",", ":")).encode("utf-8")
    case = dataclasses.replace(case_for(RejectionCodeV1.UNKNOWN_KEY), raw=broken)
    kind, receipt = outcome(case)
    assert kind == "verdict" and receipt.rejection_code is RejectionCodeV1.UNKNOWN_KEY


def test_pin_a_key_row_that_is_not_the_signed_key_id_is_a_fault_not_unknown_key() -> None:
    case = case_for(None)
    kind, fault = outcome(dataclasses.replace(case, key=dataclasses.replace(case.key, key_id=K2_ID)))
    assert kind == "fault" and type(fault) is TrustedKeyError


def _fault_inputs(kind: str, monkeypatch: pytest.MonkeyPatch):
    case = case_for(None)
    binding = case.binding()
    raw = case.raw
    key = case.key
    if kind == "EVIDENCE_INTEGRITY":
        binding = dataclasses.replace(binding, envelope_sha256=hashlib.sha256(b"other bytes").digest())
    elif kind == "PARSER_DRIFT":
        raw = b"{"
        binding = dataclasses.replace(binding, envelope_sha256=hashlib.sha256(raw).digest())
    elif kind == "TRUSTED_KEY":
        key = dataclasses.replace(key, public_key_raw=bytes.fromhex("01" + "00" * 31))
    elif kind == "VERIFIER_INTERNAL":

        class Exploding:
            @staticmethod
            def from_public_bytes(_raw: bytes):
                class Loaded:
                    @staticmethod
                    def verify(*_args):
                        raise RuntimeError("backend failure")

                return Loaded()

        monkeypatch.setattr(verifier_v1, "Ed25519PublicKey", Exploding)
    return raw, binding, key


FAULTS = {
    "EVIDENCE_INTEGRITY": EvidenceIntegrityError,
    "PARSER_DRIFT": ParserDriftError,
    "TRUSTED_KEY": TrustedKeyError,
    "VERIFIER_INTERNAL": VerifierInternalError,
}


@pytest.mark.parametrize("kind", FAULTS)
def test_pin_the_four_typed_faults_never_produce_a_verdict(kind, monkeypatch) -> None:
    raw, binding, key = _fault_inputs(kind, monkeypatch)
    verdict = None
    with pytest.raises(FAULTS[kind]) as caught:
        verdict = verify_signed_result_v1(raw, binding=binding, key=key, **LIMITS)
    assert verdict is None
    assert type(caught.value) is FAULTS[kind] and caught.value.category == kind


def test_pin_a_trusted_read_that_fails_is_not_a_verdict_and_the_verifier_is_not_called(monkeypatch) -> None:
    class Unavailable:
        def read_verification_snapshot(self, _inbox_id: UUID):
            raise OSError("registry unreachable")

    def verifier_must_not_run(*_args, **_kwargs):
        raise AssertionError("verifier called after a failed read")

    monkeypatch.setattr(trusted_snapshot_v1, "verify_snapshot_v1", verifier_must_not_run)
    with pytest.raises(TrustedReadUnavailableV1):
        read_and_verify_v1(Unavailable(), INBOX_ID, **LIMITS)


def test_pin_a_retired_key_still_verifies_what_it_signed_beside_an_active_successor() -> None:
    k1, k2 = signer_k1(), new_signer(K2_ID, WORKER_A)
    raw = signed_envelope(k1)
    registry = {K1_ID: k1.row(retired_at=RETIRED_AT), K2_ID: k2.row()}
    receipt = lookup_then_verify(raw, registry)
    assert type(receipt) is VerifiedV1Receipt and receipt.key_id == K1_ID


def test_pin_a_retired_key_with_another_public_key_is_a_signature_rejection_not_unknown_key() -> None:
    signer = signer_k1()
    retired_other = new_signer(K1_ID, WORKER_A).row(retired_at=RETIRED_AT)
    receipt = lookup_then_verify(signed_envelope(signer), {K1_ID: retired_other})
    assert type(receipt) is RejectedV1Receipt
    assert receipt.rejection_code is RejectionCodeV1.INVALID_SIGNATURE


def test_pin_the_active_key_count_is_not_a_verification_input() -> None:
    parameters = set(inspect.signature(verify_signed_result_v1).parameters)
    assert parameters == {"original_envelope_raw", "binding", "key", "max_bytes", "max_depth"}


def test_pin_verifier_modules_import_neither_repositories_nor_manager_nor_sqlalchemy() -> None:
    forbidden = ("gpu_marketplace.repositories", "gpu_marketplace.manager", "sqlalchemy", "psycopg")
    for module in (verifier_v1, trusted_snapshot_v1, wire_v1):
        tree = ast.parse(Path(module.__file__ or "").read_text(encoding="utf-8"))
        imported = [
            name
            for node in ast.walk(tree)
            for name in (
                [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
        ]
        assert not [name for name in imported if name.startswith(forbidden)], module.__name__


# ----- the CURRENT provenance gap of today's carrier (why a trusted assessment is needed)
# These three tests pin the CURRENT gap: a caller-supplied ``rejection_code`` cannot be trusted, which is why
# #128 refuses to write one (GA-6). They are expected to flip when the GA-6 seam lands.


def test_pin_current_gap_a_rejection_code_can_be_swapped_and_nothing_notices() -> None:
    """Pins the CURRENT gap: a caller-supplied ``rejection_code`` cannot be trusted, which is why #128
    refuses to write one (GA-6, ``RejectionProvenanceBlocked``). Expected to flip when the GA-6 seam lands.
    """
    honest = case_for(RejectionCodeV1.INVALID_SIGNATURE).verify()
    swapped = dataclasses.replace(honest, rejection_code=RejectionCodeV1.UNKNOWN_KEY)
    assert type(swapped) is RejectedV1Receipt
    assert swapped.rejection_code is RejectionCodeV1.UNKNOWN_KEY
    assert dataclasses.replace(swapped, rejection_code=honest.rejection_code) == honest


def test_pin_current_gap_any_in_process_code_can_build_a_rejection_carrier() -> None:
    """Pins the CURRENT gap: a caller-supplied ``rejection_code`` cannot be trusted, which is why #128
    refuses to write one (GA-6, ``RejectionProvenanceBlocked``). Expected to flip when the GA-6 seam lands.
    """
    honest = case_for(RejectionCodeV1.INVALID_SIGNATURE).verify()
    forged = RejectedV1Receipt(
        inbox_id=honest.inbox_id,
        result_id=honest.result_id,
        envelope_sha256=honest.envelope_sha256,
        job_id=honest.job_id,
        attempt_id=honest.attempt_id,
        rejection_code=RejectionCodeV1.UNKNOWN_KEY,
        _issuer=verifier_v1._ISSUER,
    )
    assert forged.rejection_code is RejectionCodeV1.UNKNOWN_KEY


def test_pin_current_gap_the_rejection_carrier_holds_no_key_or_binding_fact_to_recheck() -> None:
    """Pins the CURRENT gap: a caller-supplied ``rejection_code`` cannot be trusted, which is why #128
    refuses to write one (GA-6, ``RejectionProvenanceBlocked``). Expected to flip when the GA-6 seam lands.
    """
    names = {field.name for field in dataclasses.fields(RejectedV1Receipt)}
    assert names == {"inbox_id", "result_id", "envelope_sha256", "job_id", "attempt_id", "rejection_code", "_issuer"}
    # Absent: signed key_id, key presence / owner / fingerprint, worker and listing identity.
    assert not names & {"key_id", "worker_id", "listing_id", "public_key_sha256", "operation_id"}


def test_pin_the_snapshot_bridge_gives_the_same_verdict_as_the_direct_call() -> None:
    for code in FOUR_CODES:
        case = case_for(code)
        bridged = verify_snapshot_v1(case.snapshot(), **LIMITS)
        assert bridged == case.verify()

# ======================================================================= group 2: ASSESSMENT

snap = trusted_snapshot_v1


class SnapshotPort:
    """A trusted read port with the ORIGINAL signature: no ``report`` keyword."""

    def __init__(self, snapshot: VerificationSnapshotV1 | None = None, error: BaseException | None = None) -> None:
        self.snapshot, self.error, self.calls = snapshot, error, []

    def read_verification_snapshot(self, inbox_id: UUID) -> VerificationSnapshotV1:
        self.calls.append(inbox_id)
        if self.error is not None:
            raise self.error
        assert self.snapshot is not None
        return self.snapshot


class ReportPort:
    """A port that accepts the optional keyword and records exactly which keywords it was given."""

    def __init__(self, snapshot: VerificationSnapshotV1) -> None:
        self.snapshot, self.calls = snapshot, []

    def read_verification_snapshot(self, inbox_id: UUID, **keywords) -> VerificationSnapshotV1:
        self.calls.append((inbox_id, keywords))
        return self.snapshot


class CountingSink:
    """A cleanup report sink. The bridge must never call it."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, report, /) -> None:
        self.calls += 1


def assess(port, **over):
    return snap.assess_rejection_v1(port, INBOX_ID, **{**LIMITS, **over})


def assessment_for(code: RejectionCodeV1 = RejectionCodeV1.INVALID_SIGNATURE, case: Case | None = None):
    case = case or case_for(code)
    return case, assess(SnapshotPort(case.snapshot()))


@pytest.mark.parametrize("code", FOUR_CODES)
def test_assessment_carries_the_verifiers_own_code_and_identity(code) -> None:
    case = case_for(code)
    snapshot = case.snapshot()
    expected = verify_snapshot_v1(snapshot, **LIMITS)
    port = SnapshotPort(snapshot)
    assessment = assess(port)
    assert type(assessment) is snap.RejectionAssessmentV1
    assert assessment.code is expected.rejection_code is code
    assert (assessment.inbox_id, assessment.result_id) == (expected.inbox_id, expected.result_id)
    assert port.calls == [INBOX_ID]  # exactly one port read


@pytest.mark.parametrize("code", FOUR_CODES)
def test_assessment_holds_the_exact_assessed_bytes_and_their_hash(code) -> None:
    case, assessment = assessment_for(code)
    assert type(assessment.envelope_raw) is bytes and assessment.envelope_raw == case.raw
    assert len(assessment.envelope_sha256) == 32
    assert assessment.envelope_sha256 == hashlib.sha256(assessment.envelope_raw).digest()


@pytest.mark.parametrize("code", FOUR_CODES)
def test_assessment_preserves_trusted_received_at(code) -> None:
    snapshot = case_for(code).snapshot()
    assessment = assess(SnapshotPort(snapshot))
    assert assessment.received_at == snapshot.inbox.received_at
    with pytest.raises(ValueError):
        dataclasses.replace(assessment, received_at=RECEIVED_AT.replace(tzinfo=None))
    with pytest.raises(TypeError):
        dataclasses.replace(assessment, received_at="2026-12-03")


def test_trusted_identities_come_from_the_snapshot_never_from_the_payload() -> None:
    case, assessment = assessment_for(RejectionCodeV1.CONTEXT_MISMATCH)
    payload = json.loads(case.raw)["payload"]
    assert str(assessment.listing_id) != payload["listing_id"]  # the payload names another Listing
    assert assessment.listing_id == OTHER_ID == case.listing_id
    assert (assessment.job_id, assessment.attempt_id, assessment.worker_id) == (
        case.job_id,
        case.attempt_id,
        case.worker_id,
    )


@pytest.mark.parametrize("code", FOUR_CODES)
def test_signed_key_id_is_the_key_id_that_was_signed(code) -> None:
    case, assessment = assessment_for(code)
    assert assessment.signed_key_id == K1_ID == UUID(json.loads(case.raw)["payload"]["key_id"])


def test_an_absent_key_is_present_false_with_no_other_fact() -> None:
    _, assessment = assessment_for(RejectionCodeV1.UNKNOWN_KEY)
    assert assessment.key == snap.KeyFactsV1(present=False, owner_worker_id=None, public_key_sha256=None)


@pytest.mark.parametrize("code", [RejectionCodeV1.INVALID_SIGNATURE, RejectionCodeV1.CONTEXT_MISMATCH])
def test_a_present_key_records_its_owner_and_the_fingerprint_of_the_registered_bytes(code) -> None:
    case, assessment = assessment_for(code)
    assert assessment.key.present is True
    assert assessment.key.owner_worker_id == case.key.worker_id
    assert assessment.key.public_key_sha256 == hashlib.sha256(case.key.public_key_raw).digest()


def test_a_key_of_another_worker_shows_an_owner_that_is_not_the_workers() -> None:
    _case, assessment = assessment_for(RejectionCodeV1.KEY_WORKER_MISMATCH)
    assert assessment.key.present is True
    assert assessment.key.owner_worker_id == WORKER_B != assessment.worker_id == WORKER_A


def test_key_facts_have_no_retired_at() -> None:
    assert {f.name for f in dataclasses.fields(snap.KeyFactsV1)} == {
        "present",
        "owner_worker_id",
        "public_key_sha256",
    }


def test_a_retired_key_still_verifies_and_yields_no_assessment() -> None:
    signer = signer_k1()
    case = dataclasses.replace(case_for(None, signer), key=signer.row(retired_at=RETIRED_AT))
    result = assess(SnapshotPort(case.snapshot()))
    assert type(result) is VerifiedV1Receipt and result.key_id == K1_ID


def test_a_retired_key_with_another_public_key_gives_the_same_shape_of_facts() -> None:
    case = dataclasses.replace(
        case_for(RejectionCodeV1.INVALID_SIGNATURE), key=new_signer(K1_ID, WORKER_A).row(retired_at=RETIRED_AT)
    )
    _, assessment = assessment_for(case=case)
    assert assessment.code is RejectionCodeV1.INVALID_SIGNATURE and assessment.key.present is True


def test_a_verified_result_is_returned_exactly_as_the_snapshot_bridge_returns_it() -> None:
    snapshot = case_for(None).snapshot()
    result = assess(SnapshotPort(snapshot))
    assert type(result) is VerifiedV1Receipt
    assert result == verify_snapshot_v1(snapshot, **LIMITS)


@pytest.mark.parametrize("kind", FAULTS)
def test_a_verifier_fault_propagates_and_yields_no_assessment(kind, monkeypatch) -> None:
    raw, binding, key = _fault_inputs(kind, monkeypatch)
    snapshot = dataclasses.replace(case_for(None), key=key).snapshot(raw=raw, sha256=binding.envelope_sha256)
    result = None
    with pytest.raises(FAULTS[kind]):
        result = assess(SnapshotPort(snapshot))
    assert result is None


def test_a_fault_raised_by_the_port_propagates_unchanged() -> None:
    fault = EvidenceIntegrityError("ENVELOPE_HASH_MISMATCH")
    with pytest.raises(EvidenceIntegrityError) as caught:
        assess(SnapshotPort(error=fault))
    assert caught.value is fault


@pytest.mark.parametrize("error", [OSError("unreachable"), TrustedReadUnavailableV1(), RuntimeError("boom")])
def test_an_unreadable_trusted_row_is_the_typed_read_failure_without_its_cause(error) -> None:
    with pytest.raises(TrustedReadUnavailableV1) as caught:
        assess(SnapshotPort(error=error))
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_a_snapshot_for_another_inbox_row_is_an_integrity_fault() -> None:
    snapshot = case_for(RejectionCodeV1.INVALID_SIGNATURE).snapshot()
    with pytest.raises(EvidenceIntegrityError):
        snap.assess_rejection_v1(SnapshotPort(snapshot), OTHER_ID, **LIMITS)


def test_no_parameter_lets_a_caller_supply_the_code() -> None:
    parameters = inspect.signature(snap.assess_rejection_v1).parameters
    assert list(parameters) == ["port", "inbox_id", "max_bytes", "max_depth", "report"]
    for name in ("max_bytes", "max_depth"):
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert parameters[name].default is inspect.Parameter.empty  # required, no default
    assert parameters["report"].default is None


def test_the_limits_are_required_and_checked() -> None:
    port = SnapshotPort(case_for(None).snapshot())
    with pytest.raises(TypeError):
        snap.assess_rejection_v1(port, INBOX_ID)  # type: ignore[call-arg]
    with pytest.raises(ValueError):
        assess(port, max_bytes=0)
    with pytest.raises(TypeError):
        snap.assess_rejection_v1(port, "not-a-uuid", **LIMITS)  # type: ignore[arg-type]


def test_the_assessment_never_shows_the_bytes_or_the_signature_in_its_text() -> None:
    case, assessment = assessment_for()
    signature = json.loads(case.raw)["signature"]
    for shown in (repr(assessment), str(assessment), repr(assessment.key)):
        assert signature not in shown and case.raw.decode() not in shown


def test_an_assessment_is_a_frozen_value() -> None:
    _, assessment = assessment_for()
    with pytest.raises(dataclasses.FrozenInstanceError):
        assessment.code = RejectionCodeV1.UNKNOWN_KEY  # type: ignore[misc]


# ----- a hand-built value must be self-consistent


def test_a_hand_built_assessment_with_a_hash_that_is_not_the_bytes_is_refused() -> None:
    _, assessment = assessment_for()
    with pytest.raises(ValueError):
        dataclasses.replace(assessment, envelope_sha256=hashlib.sha256(b"other").digest())
    with pytest.raises(ValueError):
        dataclasses.replace(assessment, envelope_raw=assessment.envelope_raw + b" ")


@pytest.mark.parametrize("code", ["UNKNOWN_KEY", None, 7, "INVALID_SIGNATURE"])
def test_a_hand_built_assessment_needs_a_real_rejection_code(code) -> None:
    _, assessment = assessment_for()
    with pytest.raises((TypeError, ValueError)):
        dataclasses.replace(assessment, code=code)


@pytest.mark.parametrize(
    "bad",
    [
        {"present": False, "owner_worker_id": WORKER_A, "public_key_sha256": None},
        {"present": False, "owner_worker_id": None, "public_key_sha256": bytes(32)},
        {"present": True, "owner_worker_id": None, "public_key_sha256": bytes(32)},
        {"present": True, "owner_worker_id": WORKER_A, "public_key_sha256": None},
        {"present": True, "owner_worker_id": WORKER_A, "public_key_sha256": bytes(31)},
    ],
    ids=["absent-with-owner", "absent-with-fingerprint", "present-without-owner", "present-without-hash", "short-hash"],
)
def test_inconsistent_key_facts_are_refused(bad) -> None:
    with pytest.raises(ValueError):
        snap.KeyFactsV1(**bad)


@pytest.mark.parametrize(
    "bad",
    [
        {"present": 1, "owner_worker_id": None, "public_key_sha256": None},
        {"present": True, "owner_worker_id": str(WORKER_A), "public_key_sha256": bytes(32)},
        {"present": True, "owner_worker_id": WORKER_A, "public_key_sha256": bytearray(32)},
    ],
    ids=["present-not-bool", "owner-is-text", "hash-is-bytearray"],
)
def test_key_facts_of_the_wrong_type_are_refused(bad) -> None:
    with pytest.raises(TypeError):
        snap.KeyFactsV1(**bad)


def test_an_assessment_field_of_the_wrong_type_is_refused() -> None:
    _, assessment = assessment_for()
    for name, value in (("job_id", str(assessment.job_id)), ("envelope_raw", bytearray(assessment.envelope_raw)), ("key", None)):
        with pytest.raises(TypeError):
            dataclasses.replace(assessment, **{name: value})


# ----- the optional ``report`` keyword


BRIDGES = {
    "read_and_verify_v1": lambda port, **over: snap.read_and_verify_v1(port, INBOX_ID, **{**LIMITS, **over}),
    "assess_rejection_v1": lambda port, **over: assess(port, **over),
}


@pytest.mark.parametrize("bridge", BRIDGES)
def test_a_sink_is_handed_to_the_port_exactly_once_and_never_called(bridge) -> None:
    sink = CountingSink()
    port = ReportPort(case_for(RejectionCodeV1.INVALID_SIGNATURE).snapshot())
    BRIDGES[bridge](port, report=sink)
    assert port.calls == [(INBOX_ID, {"report": sink})]
    assert sink.calls == 0


@pytest.mark.parametrize("bridge", BRIDGES)
def test_without_a_sink_the_port_gets_no_report_keyword(bridge) -> None:
    port = ReportPort(case_for(RejectionCodeV1.INVALID_SIGNATURE).snapshot())
    BRIDGES[bridge](port)
    assert port.calls == [(INBOX_ID, {})]


@pytest.mark.parametrize("bridge", BRIDGES)
def test_an_older_port_without_the_keyword_keeps_working(bridge) -> None:
    port = SnapshotPort(case_for(RejectionCodeV1.INVALID_SIGNATURE).snapshot())
    BRIDGES[bridge](port)
    assert port.calls == [INBOX_ID]


@pytest.mark.parametrize("bridge", BRIDGES)
def test_a_sink_given_to_a_port_that_cannot_take_it_fails_closed_before_any_verdict(bridge) -> None:
    sink = CountingSink()
    port = SnapshotPort(case_for(RejectionCodeV1.INVALID_SIGNATURE).snapshot())
    verdict = None
    with pytest.raises(TrustedReadUnavailableV1):
        verdict = BRIDGES[bridge](port, report=sink)
    assert verdict is None and sink.calls == 0 and port.calls == []


def test_the_port_protocol_declares_an_optional_keyword_only_report() -> None:
    parameter = inspect.signature(trusted_snapshot_v1.TrustedVerificationReadPortV1.read_verification_snapshot).parameters["report"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY and parameter.default is None


def test_the_bridges_take_report_as_an_optional_keyword() -> None:
    for function in (snap.read_and_verify_v1, snap.assess_rejection_v1):
        parameter = inspect.signature(function).parameters["report"]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY and parameter.default is None


# ----- import hygiene


def test_the_snapshot_module_imports_no_repository_manager_database_or_web_code() -> None:
    source = Path(trusted_snapshot_v1.__file__ or "").read_text(encoding="utf-8")
    tree = ast.parse(source)

    def modules(nodes) -> list[str]:
        found: list[str] = []
        for node in ast.walk(ast.Module(body=list(nodes), type_ignores=[])):
            if isinstance(node, ast.Import):
                found += [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                found.append(node.module or "")
        return found

    forbidden = ("gpu_marketplace.repositories", "gpu_marketplace.manager", "sqlalchemy", "psycopg", "fastapi")
    assert not [name for name in modules(tree.body) if name.startswith(forbidden)]
    guarded = [node for node in tree.body if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test)]
    top_level = [node for node in tree.body if not isinstance(node, ast.If)]
    assert "gpu_marketplace.common.uow_cleanup" in modules(guarded)  # imported for typing only
    assert "gpu_marketplace.common.uow_cleanup" not in modules(top_level)
