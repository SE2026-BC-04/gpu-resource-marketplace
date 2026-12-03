"""TV3 GA-6: RED tests for the trusted rejection assessment (``DEC-P2C-GA6-SEAM-DIRECTION-01``).

Three groups, test-first, with no production change:

1. PIN (runs, green today). Behaviour of the existing verifier that any seam must keep: the four
   definitive codes in their fixed order, the typed faults that are never verdicts, a retired key
   still verifying, and the CURRENT provenance gap of ``RejectedV1Receipt`` that the seam closes.
2. SEAM (strict ``xfail``). Written against the API PROPOSED in ``ga6_seam_proposal_DRAFT.md``
   (module ``gpu_marketplace.result_verification.trusted_assessment_v1``). That module does not
   exist and is not created here, so each test fails with ``ModuleNotFoundError`` and is reported
   ``xfailed`` = BLOCKED, never PASS. ``raises=ModuleNotFoundError`` means that once the module
   exists a wrong API fails loudly instead of staying hidden, and a pass fails the strict marker
   so the marker has to be removed on purpose.
3. NATIVE / DURABLE. Real PostgreSQL, two connections, native roles. The ports do not exist, so each
   case is a plan with a body that raises ``BlockedNative``; it is ``xfailed`` where a disposable
   cluster is configured and ``NOT_RUN`` (skipped by ``test_database``) everywhere else. Nothing
   here mocks the database.

No test here is evidence for durable rejection: ``DURABLE_REJECTION_HOLD`` stays. All limits are the
``PROPOSED_*`` values of ``key_fixtures_v1.LIMITS`` (``PENDING_PARAMS``), passed explicitly.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import importlib
import inspect
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from gpu_marketplace.result_verification import trusted_snapshot_v1, verifier_v1, wire_v1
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
from key_fixtures_v1 import LIMITS, Signer, binding_for, lookup_then_verify, new_signer, signed_envelope

SEAM_MODULE = "gpu_marketplace.result_verification.trusted_assessment_v1"
BLOCKED_GA6 = pytest.mark.xfail(
    strict=True,
    raises=ModuleNotFoundError,
    reason="BLOCKED: GA-6 seam not approved (DEC-P2C-GA6-SEAM-DIRECTION-01)",
)

WORKER_A = UUID("44444444-4444-4444-8444-444444444444")
WORKER_B = UUID("bbbbbbbb-4444-4444-8444-444444444444")
K1_ID = UUID("66666666-6666-4666-8666-666666666666")
K2_ID = UUID("cccccccc-6666-4666-8666-666666666666")
INBOX_ID = UUID("77777777-7777-4777-8777-777777777777")  # the id ``key_fixtures_v1.binding_for`` uses
OTHER_ID = UUID("99999999-9999-4999-8999-999999999999")
RECEIVED_AT = datetime(2026, 12, 3, 8, 0, 0, tzinfo=timezone.utc)
RETIRED_AT = datetime(2026, 12, 1, tzinfo=timezone.utc)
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


# =========================================================================== group 2: SEAM
#
# API PROPOSED in ga6_seam_proposal_DRAFT.md, section 2. Nothing below exists in production.


def seam():
    """The proposed module. ``ModuleNotFoundError`` today is the whole point of the xfail."""
    return importlib.import_module(SEAM_MODULE)


def key_facts(mod, case: Case, **over):
    key = case.key
    if isinstance(key, TrustedWorkerKeyV1):
        facts = {
            "present": True,
            "owner_worker_id": key.worker_id,
            "public_key_sha256": hashlib.sha256(key.public_key_raw).digest(),
            "retired_at": key.retired_at,
        }
    else:
        facts = {"present": False, "owner_worker_id": None, "public_key_sha256": None, "retired_at": None}
    facts.update(over)
    return mod.KeyFactsV1(**facts)


def locked_for(mod, case: Case, *, key_over: dict | None = None, **over):
    """What the Manager adapter re-reads under its locks for ``case``."""
    values = {
        "inbox_id": INBOX_ID,
        "original_envelope_raw": case.raw,
        "envelope_sha256": hashlib.sha256(case.raw).digest(),
        "job_id": case.job_id,
        "attempt_id": case.attempt_id,
        "worker_id": case.worker_id,
        "listing_id": case.listing_id,
        "signed_key_id": K1_ID,
        "key": key_facts(mod, case, **(key_over or {})),
        "state": "PENDING",
    }
    values.update(over)
    return mod.LockedEvidenceV1(**values)


def authority(mod):
    return mod.TrustedAssessmentAuthority(**LIMITS)


def issue(mod, auth, code: RejectionCodeV1, case: Case | None = None):
    case = case or case_for(code)
    assessment = auth.assess(case.snapshot())
    assert type(assessment) is mod.RejectionAssessmentV1
    assert assessment.code is code
    return case, assessment


def refusal(mod, auth, assessment, locked, *, expected_inbox_id: UUID = INBOX_ID):
    with pytest.raises(mod.AssessmentRefused) as caught:
        auth.confirm(assessment, expected_inbox_id=expected_inbox_id, locked=locked)
    return caught.value.reason


@BLOCKED_GA6
@pytest.mark.parametrize("code", FOUR_CODES)
def test_seam_an_honest_assessment_confirms_with_its_own_code_and_identity(code) -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, code)
    confirmed = auth.confirm(assessment, expected_inbox_id=INBOX_ID, locked=locked_for(mod, case))
    assert type(confirmed) is mod.ConfirmedRejectionV1
    assert confirmed.code is code
    assert (confirmed.inbox_id, confirmed.job_id, confirmed.attempt_id) == (
        INBOX_ID,
        case.job_id,
        case.attempt_id,
    )


@BLOCKED_GA6
def test_seam_a_verified_result_is_returned_unchanged_and_is_not_an_assessment() -> None:
    mod = seam()
    case = case_for(None)
    result = authority(mod).assess(case.snapshot())
    assert type(result) is VerifiedV1Receipt


@BLOCKED_GA6
@pytest.mark.parametrize(
    ("honest", "swapped"),
    [(a, b) for a in FOUR_CODES for b in FOUR_CODES if a is not b],
    ids=lambda code: code.name,
)
def test_seam_a_swapped_code_is_refused(honest, swapped) -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, honest)
    forged = dataclasses.replace(assessment, code=swapped)
    assert refusal(mod, auth, forged, locked_for(mod, case)) is mod.RefusalReason.NOT_ISSUED


@BLOCKED_GA6
def test_seam_a_carrier_the_verifier_did_not_issue_is_refused() -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, RejectionCodeV1.INVALID_SIGNATURE)
    locked = locked_for(mod, case)
    look_alike = SimpleNamespace(**{f.name: getattr(assessment, f.name) for f in dataclasses.fields(assessment)})
    old_carrier = case.verify()  # today's RejectedV1Receipt
    other_assessment = issue(mod, authority(mod), RejectionCodeV1.INVALID_SIGNATURE, case)[1]
    for carrier in (look_alike, old_carrier, None, other_assessment):
        assert refusal(mod, auth, carrier, locked) is mod.RefusalReason.NOT_ISSUED


@BLOCKED_GA6
def test_seam_any_edited_field_of_an_issued_assessment_is_refused() -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, RejectionCodeV1.INVALID_SIGNATURE)
    locked = locked_for(mod, case)
    edits = {
        "operation_id": OTHER_ID,
        "envelope_sha256": hashlib.sha256(b"x").digest(),
        "signed_key_id": K2_ID,
        "key": key_facts(mod, case, public_key_sha256=hashlib.sha256(b"y").digest()),
        "worker_id": WORKER_B,
    }
    for name, value in edits.items():
        edited = dataclasses.replace(assessment, **{name: value})
        assert refusal(mod, auth, edited, locked) is mod.RefusalReason.NOT_ISSUED, name


@BLOCKED_GA6
def test_seam_an_assessment_is_single_use() -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, RejectionCodeV1.UNKNOWN_KEY)
    locked = locked_for(mod, case)
    auth.confirm(assessment, expected_inbox_id=INBOX_ID, locked=locked)
    assert refusal(mod, auth, assessment, locked) is mod.RefusalReason.REPLAYED


@BLOCKED_GA6
def test_seam_a_refused_assessment_is_spent_and_a_fresh_one_needs_a_fresh_verification() -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, RejectionCodeV1.UNKNOWN_KEY)
    stale = locked_for(mod, case, key_over={"present": True})
    assert refusal(mod, auth, assessment, stale) is mod.RefusalReason.KEY_FACTS_CHANGED
    assert refusal(mod, auth, assessment, locked_for(mod, case)) is mod.RefusalReason.REPLAYED


@BLOCKED_GA6
def test_seam_it_is_bound_to_the_operation_it_was_issued_for() -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, RejectionCodeV1.INVALID_SIGNATURE)
    assert refusal(mod, auth, assessment, locked_for(mod, case), expected_inbox_id=OTHER_ID) is (
        mod.RefusalReason.WRONG_OPERATION
    )
    _, second = issue(mod, auth, RejectionCodeV1.INVALID_SIGNATURE, case)
    assert refusal(mod, auth, second, locked_for(mod, case, inbox_id=OTHER_ID)) is mod.RefusalReason.WRONG_OPERATION


@BLOCKED_GA6
def test_seam_stale_stored_bytes_are_refused() -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, RejectionCodeV1.INVALID_SIGNATURE)
    other_bytes = case.raw + b"\n"  # same JSON, other exact bytes, with its own consistent hash
    changed = locked_for(
        mod, case, original_envelope_raw=other_bytes, envelope_sha256=hashlib.sha256(other_bytes).digest()
    )
    assert refusal(mod, auth, assessment, changed) is mod.RefusalReason.STALE_BYTES
    _, again = issue(mod, auth, RejectionCodeV1.INVALID_SIGNATURE, case)
    inconsistent = locked_for(mod, case, envelope_sha256=hashlib.sha256(b"not these bytes").digest())
    assert refusal(mod, auth, again, inconsistent) is mod.RefusalReason.STALE_BYTES


@BLOCKED_GA6
@pytest.mark.parametrize("name", ["job_id", "attempt_id", "worker_id", "listing_id"])
def test_seam_a_locked_row_with_another_trusted_identity_is_refused(name) -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, RejectionCodeV1.INVALID_SIGNATURE)
    assert refusal(mod, auth, assessment, locked_for(mod, case, **{name: OTHER_ID})) is (
        mod.RefusalReason.BINDING_MISMATCH
    )


@BLOCKED_GA6
@pytest.mark.parametrize(
    ("code", "key_over"),
    [
        pytest.param(RejectionCodeV1.UNKNOWN_KEY, {"present": True}, id="registered-after-verification"),
        pytest.param(
            RejectionCodeV1.KEY_WORKER_MISMATCH, {"owner_worker_id": WORKER_A}, id="owner-now-matches"
        ),
        pytest.param(
            RejectionCodeV1.INVALID_SIGNATURE,
            {"public_key_sha256": hashlib.sha256(b"another key").digest()},
            id="other-public-key",
        ),
        pytest.param(
            RejectionCodeV1.INVALID_SIGNATURE,
            {"present": False, "owner_worker_id": None, "public_key_sha256": None},
            id="key-gone",
        ),
        pytest.param(RejectionCodeV1.INVALID_SIGNATURE, {"owner_worker_id": WORKER_B}, id="other-owner"),
    ],
)
def test_seam_key_facts_that_changed_between_verification_and_write_are_refused(code, key_over) -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, code)
    assert refusal(mod, auth, assessment, locked_for(mod, case, key_over=key_over)) is (
        mod.RefusalReason.KEY_FACTS_CHANGED
    )


@BLOCKED_GA6
def test_seam_a_key_retired_after_verification_does_not_change_a_signature_rejection() -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, RejectionCodeV1.INVALID_SIGNATURE)
    confirmed = auth.confirm(
        assessment, expected_inbox_id=INBOX_ID, locked=locked_for(mod, case, key_over={"retired_at": RETIRED_AT})
    )
    assert confirmed.code is RejectionCodeV1.INVALID_SIGNATURE


@BLOCKED_GA6
def test_seam_a_context_mismatch_depends_on_no_key_fact() -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, RejectionCodeV1.CONTEXT_MISMATCH)
    unrelated = {"present": False, "owner_worker_id": None, "public_key_sha256": None}
    confirmed = auth.confirm(assessment, expected_inbox_id=INBOX_ID, locked=locked_for(mod, case, key_over=unrelated))
    assert confirmed.code is RejectionCodeV1.CONTEXT_MISMATCH


@BLOCKED_GA6
@pytest.mark.parametrize("state", ["ACCEPTED", "REJECTED", "PROCESSED"])
def test_seam_a_row_that_is_no_longer_pending_is_refused(state) -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, RejectionCodeV1.UNKNOWN_KEY)
    assert refusal(mod, auth, assessment, locked_for(mod, case, state=state)) is mod.RefusalReason.NOT_PENDING


@BLOCKED_GA6
@pytest.mark.parametrize("kind", FAULTS)
def test_seam_a_non_verdict_fault_yields_no_assessment(kind, monkeypatch) -> None:
    mod = seam()
    raw, binding, key = _fault_inputs(kind, monkeypatch)
    case = dataclasses.replace(case_for(None), key=key)
    snapshot = case.snapshot(raw=raw, sha256=binding.envelope_sha256)
    with pytest.raises(FAULTS[kind]):
        authority(mod).assess(snapshot)


@BLOCKED_GA6
def test_seam_an_assessment_and_its_confirmation_never_show_the_stored_bytes_or_signature() -> None:
    mod = seam()
    auth = authority(mod)
    case, assessment = issue(mod, auth, RejectionCodeV1.INVALID_SIGNATURE)
    confirmed = auth.confirm(assessment, expected_inbox_id=INBOX_ID, locked=locked_for(mod, case))
    signature = json_signature(case.raw)
    for value in (assessment, confirmed):
        shown = repr(value) + str(value)
        assert signature not in shown and case.raw.decode() not in shown
        assert not any(type(getattr(value, f.name)) is bytes and len(getattr(value, f.name)) > 32 for f in dataclasses.fields(value))


def json_signature(raw: bytes) -> str:
    return json.loads(raw)["signature"]


@BLOCKED_GA6
def test_seam_the_limits_are_required_and_there_is_no_default() -> None:
    mod = seam()
    with pytest.raises(TypeError):
        mod.TrustedAssessmentAuthority()
    with pytest.raises(ValueError):
        mod.TrustedAssessmentAuthority(max_bytes=0, max_depth=4)


@BLOCKED_GA6
def test_seam_the_module_imports_no_repository_manager_or_database_code() -> None:
    mod = seam()
    tree = ast.parse(Path(mod.__file__ or "").read_text(encoding="utf-8"))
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
    forbidden = ("gpu_marketplace.repositories", "gpu_marketplace.manager", "sqlalchemy", "psycopg", "fastapi")
    assert not [name for name in imported if name.startswith(forbidden)]


# ================================================================ group 3: NATIVE / DURABLE


class BlockedNative(Exception):
    """The real port, role or lock does not exist yet: the case cannot run, so it is never a pass."""


BLOCKED_NATIVE = pytest.mark.xfail(
    strict=True,
    raises=BlockedNative,
    reason="BLOCKED: native GA-6 case needs the approved seam, key lock and writer ports (DEC-P2C-GA6-SEAM-DIRECTION-01)",
)


def blocked(plan: str) -> None:
    raise BlockedNative(plan)


@BLOCKED_NATIVE
def test_native_registration_commits_before_the_rejection_so_unknown_key_is_not_written(test_database) -> None:
    """Order A. Connection 1 (provisioning identity): BEGIN, exclusive key_id lock, INSERT the key row, hold.
    Connection 2 (native gpm_manager_app): assess UNKNOWN_KEY outside locks, then reject_candidate waits on the
    shared key_id lock. Connection 1 COMMITs. Expected: connection 2 rereads under the lock, finds the key, writes
    nothing, the Inbox row stays PENDING and no SYSTEM_FAULT exists. Needs: key lock, reject_candidate, writer."""
    blocked("order A")


@BLOCKED_NATIVE
def test_native_rejection_commits_before_the_registration_and_stays_a_correct_historical_verdict(test_database) -> None:
    """Order B. Connection 2 takes the shared key_id lock and writes REJECTED/UNKNOWN_KEY; connection 1's exclusive
    registration waits (lock_timeout bounded) and then commits. Expected: the row stays REJECTED, the key row exists,
    no row is resurrected, and a later receipt for the same key verifies normally."""
    blocked("order B")


@BLOCKED_NATIVE
def test_native_two_rejections_of_the_same_key_id_do_not_block_each_other(test_database) -> None:
    """Two connections hold the shared key_id lock at once for two Inbox rows of different Jobs. Expected: neither
    waits for the other (pg_locks shows two granted shared advisory locks on one key)."""
    blocked("shared mode")


@BLOCKED_NATIVE
def test_native_k1_retirement_during_a_rejection_keeps_a_retired_key_valid(test_database) -> None:
    """Rotation step 4 (exclusive Worker lock, then exclusive key lock of K1) races a signature rejection of a K1
    receipt. Expected: retirement waits or follows; the verdict depends on the fingerprint, never on retired_at; a
    genuine K1 receipt is finalized, not rejected."""
    blocked("rotation race")


@BLOCKED_NATIVE
def test_native_all_path_pairs_never_deadlock_under_the_total_order(test_database) -> None:
    """Concurrent pairs from {allocate (Worker shared), reject (key shared), finalize (key shared), register K2 (Worker
    exclusive, key exclusive), retire K1 (Worker exclusive, key exclusive), retention (key exclusive)} with hash
    collisions forced between two key_ids. Expected: no 40P01 in any pair; 55P03 only as a bounded lock_timeout."""
    blocked("deadlock matrix")


@BLOCKED_NATIVE
def test_native_the_native_manager_login_can_take_the_key_lock_and_the_api_login_cannot_write_keys(test_database) -> None:
    """As gpm_manager_app: EXECUTE of pg_advisory_xact_lock_shared(int, int) works. As gpm_api_app and as
    gpm_manager_app: INSERT/UPDATE/DELETE on worker_public_keys is denied (42501). Expected: the set of roles able to
    write the table equals the provisioning identity only."""
    blocked("roles")


@BLOCKED_NATIVE
def test_native_a_writer_that_skips_the_key_lock_is_detected_by_the_coverage_audit(test_database) -> None:
    """Writer coverage proof. Enumerate every role and SECURITY DEFINER function with a write privilege on
    worker_public_keys (pg_class.relacl, column ACL, ownership). Expected: only the provisioning writer, and that
    writer takes the lock. Until this holds UNKNOWN_KEY must not be durable."""
    blocked("writer coverage")


@BLOCKED_NATIVE
def test_native_a_registry_outage_or_lock_timeout_under_the_lock_writes_nothing(test_database) -> None:
    """Hold the key_id lock exclusively past lock_timeout, then kill the registry read. Expected: DependencyUnavailable
    (55P03 or connection), zero rows changed, Inbox row PENDING, no SYSTEM_FAULT, nothing retried blindly."""
    blocked("outage")


@BLOCKED_NATIVE
def test_native_reject_and_finalize_of_the_same_row_leave_exactly_one_outcome(test_database) -> None:
    """Two connections on one PENDING row: finalize_one with a verified receipt and reject_candidate with a stale
    assessment. Expected: one durable outcome, the other is a no-write refusal; the Job graph stays consistent."""
    blocked("reject vs finalize")
