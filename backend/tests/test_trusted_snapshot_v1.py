"""TV3-P2C-12: immutable trusted snapshot contract and context/key negative tests.

Pure tests: no database, HTTP, Session or clock. Keys are generated in memory. The size
and depth limits are the PROPOSED_* values (PENDING_PARAMS), passed explicitly.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import inspect
import json
import subprocess
import sys
import traceback
from datetime import datetime, timezone
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from gpu_marketplace.result_verification import trusted_snapshot_v1 as snapshot_module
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
    SIGNED_RESULT_V1_PREFIX,
    EvidenceIntegrityError,
    ParserDriftError,
    RejectedV1Receipt,
    RejectionCodeV1,
    TrustedKeyError,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
    VerifierInternalError,
    read_signed_key_id_v1,
)
from gpu_marketplace.result_verification.wire_v1 import (
    PROPOSED_MAX_ENVELOPE_BYTES,
    PROPOSED_MAX_NESTING_DEPTH,
    extract_signed_parts_v1,
)

LIMITS = {"max_bytes": PROPOSED_MAX_ENVELOPE_BYTES, "max_depth": PROPOSED_MAX_NESTING_DEPTH}
RECEIVED_AT = datetime(2026, 10, 18, 8, 0, 1, tzinfo=timezone.utc)
RETIRED_AT = datetime(2026, 10, 19, 0, 0, 0, tzinfo=timezone.utc)
INBOX_ID = UUID("77777777-7777-4777-8777-777777777777")
RESULT_ID = UUID("11111111-1111-4111-8111-111111111111")
JOB_ID = UUID("22222222-2222-4222-8222-222222222222")
ATTEMPT_ID = UUID("33333333-3333-4333-8333-333333333333")
WORKER_ID = UUID("44444444-4444-4444-8444-444444444444")
LISTING_ID = UUID("55555555-5555-4555-8555-555555555555")
K1_ID = UUID("66666666-6666-4666-8666-666666666666")
OTHER_ID = UUID("aaaaaaaa-1111-4111-8111-111111111111")


# --- helpers ------------------------------------------------------------------------


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def public_bytes(private: Ed25519PrivateKey) -> bytes:
    return private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


K1 = Ed25519PrivateKey.generate()  # in memory only


def make_envelope(payload: dict, signature: str) -> bytes:
    return json.dumps(
        {"payload": payload, "signature": signature, "signature_encoding": "base64url-no-padding"},
        separators=(",", ":"),
    ).encode("utf-8")


def signed_envelope(private: Ed25519PrivateKey = K1, **changes: str) -> bytes:
    """A genuinely signed envelope; ``changes`` alter the payload *before* signing."""
    payload = {
        "schema_version": "1",
        "result_id": str(RESULT_ID),
        "job_id": str(JOB_ID),
        "attempt_id": str(ATTEMPT_ID),
        "worker_id": str(WORKER_ID),
        "listing_id": str(LISTING_ID),
        "outcome": "SUCCESS",
        "failure_reason": None,
        "result_digest": "sha256:" + "0" * 64,
        "finished_at": "2026-10-18T08:00:00.000000Z",
        "key_id": str(K1_ID),
    }
    payload.update(changes)
    jcs = extract_signed_parts_v1(make_envelope(payload, b64url(bytes(64))), **LIMITS)[0]
    return make_envelope(payload, b64url(private.sign(SIGNED_RESULT_V1_PREFIX + jcs)))


def inbox_for(raw: bytes, **over) -> InboxCandidateSnapshotV1:
    values = {
        "inbox_id": INBOX_ID,
        "result_id": RESULT_ID,
        "envelope_sha256": hashlib.sha256(raw).digest(),
        "original_envelope_raw": raw,
        "bound_job_id": JOB_ID,
        "bound_attempt_id": ATTEMPT_ID,
        "received_at": RECEIVED_AT,
    }
    values.update(over)
    return InboxCandidateSnapshotV1(**values)


def context(**over) -> TrustedContextSnapshotV1:
    values = {"job_id": JOB_ID, "attempt_id": ATTEMPT_ID, "worker_id": WORKER_ID, "listing_id": LISTING_ID}
    values.update(over)
    return TrustedContextSnapshotV1(**values)


def k1_row(**over) -> TrustedWorkerKeyV1:
    values = {"key_id": K1_ID, "worker_id": WORKER_ID, "public_key_raw": public_bytes(K1), "retired_at": None}
    values.update(over)
    return TrustedWorkerKeyV1(**values)


def snapshot(raw: bytes | None = None, *, inbox=None, ctx=None, key=None) -> VerificationSnapshotV1:
    raw = signed_envelope() if raw is None else raw
    return VerificationSnapshotV1(
        inbox=inbox_for(raw) if inbox is None else inbox,
        context=context() if ctx is None else ctx,
        key=k1_row() if key is None else key,
    )


class PortDouble:
    """Read port double. The write methods exist only to prove that nothing calls them."""

    def __init__(self, answer=None, error: BaseException | None = None) -> None:
        self.answer = answer
        self.error = error
        self.reads: list[UUID] = []
        self.writes: list[str] = []

    def read_verification_snapshot(self, inbox_id: UUID):
        self.reads.append(inbox_id)
        if self.error is not None:
            raise self.error
        return self.answer

    def reject_candidate(self, *_args) -> None:
        self.writes.append("reject_candidate")

    def finalize_one(self, *_args) -> None:
        self.writes.append("finalize_one")


@pytest.fixture
def verifier_calls(monkeypatch) -> list:
    """Records every call to the verifier made by the snapshot module (and still runs it)."""
    calls: list = []
    real = snapshot_module.verify_signed_result_v1

    def spy(raw, **kwargs):
        calls.append((raw, kwargs))
        return real(raw, **kwargs)

    monkeypatch.setattr(snapshot_module, "verify_signed_result_v1", spy)
    return calls


def run(port: PortDouble):
    return read_and_verify_v1(port, INBOX_ID, **LIMITS)


# --- baseline and binding -----------------------------------------------------------


def test_matching_snapshot_is_verified_with_one_read_and_no_write() -> None:
    port = PortDouble(snapshot())
    result = run(port)
    assert type(result) is VerifiedV1Receipt
    assert (result.inbox_id, result.result_id) == (INBOX_ID, RESULT_ID)
    assert (result.job_id, result.attempt_id) == (JOB_ID, ATTEMPT_ID)
    assert (result.worker_id, result.listing_id, result.key_id) == (WORKER_ID, LISTING_ID, K1_ID)
    assert port.reads == [INBOX_ID] and port.writes == []


# --- negative: signed correctly, wrong against the trusted context or key ------------


@pytest.mark.parametrize("field", ["worker_id", "listing_id", "attempt_id", "job_id"])
def test_validly_signed_but_wrong_context_is_context_mismatch(field: str) -> None:
    port = PortDouble(snapshot(signed_envelope(**{field: str(OTHER_ID)})))
    result = run(port)
    assert type(result) is RejectedV1Receipt
    assert result.rejection_code is RejectionCodeV1.CONTEXT_MISMATCH
    # The receipt names the trusted binding, never the signed claim.
    assert (result.job_id, result.attempt_id) == (JOB_ID, ATTEMPT_ID)
    assert port.writes == []


def test_unregistered_signed_key_id_with_key_absent_is_unknown_key() -> None:
    port = PortDouble(snapshot(signed_envelope(key_id=str(OTHER_ID)), key=KEY_ABSENT))
    result = run(port)
    assert result.rejection_code is RejectionCodeV1.UNKNOWN_KEY
    assert port.writes == []


def test_signed_key_id_registered_to_another_worker_is_key_worker_mismatch() -> None:
    port = PortDouble(snapshot(key=k1_row(worker_id=OTHER_ID)))
    result = run(port)
    assert result.rejection_code is RejectionCodeV1.KEY_WORKER_MISMATCH
    assert port.writes == []


def test_a_row_for_another_key_id_is_a_fault_and_not_a_rejection() -> None:
    port = PortDouble(snapshot(key=k1_row(key_id=OTHER_ID)))
    with pytest.raises(TrustedKeyError):
        run(port)
    assert port.writes == []


def test_signature_from_a_different_private_key_is_invalid_signature() -> None:
    port = PortDouble(snapshot(signed_envelope(Ed25519PrivateKey.generate())))
    assert run(port).rejection_code is RejectionCodeV1.INVALID_SIGNATURE
    assert port.writes == []


@pytest.mark.parametrize(
    ("raw_changes", "key", "expected"),
    [
        ({"listing_id": str(OTHER_ID)}, KEY_ABSENT, RejectionCodeV1.CONTEXT_MISMATCH),
        ({"listing_id": str(OTHER_ID)}, k1_row(worker_id=OTHER_ID), RejectionCodeV1.CONTEXT_MISMATCH),
        ({}, KEY_ABSENT, RejectionCodeV1.UNKNOWN_KEY),
        ({}, k1_row(worker_id=OTHER_ID, public_key_raw=bytes(31)), RejectionCodeV1.KEY_WORKER_MISMATCH),
    ],
    ids=["context-before-unknown-key", "context-before-key-worker", "unknown-key", "key-worker-before-material"],
)
def test_rejection_order_of_the_verifier_is_preserved(raw_changes, key, expected) -> None:
    port = PortDouble(snapshot(signed_envelope(Ed25519PrivateKey.generate(), **raw_changes), key=key))
    assert run(port).rejection_code is expected


def test_retired_k1_still_verifies_its_historical_receipt() -> None:
    result = run(PortDouble(snapshot(key=k1_row(retired_at=RETIRED_AT))))
    assert type(result) is VerifiedV1Receipt and result.key_id == K1_ID


# --- read failures: no verifier call, no rejection ----------------------------------


@pytest.mark.parametrize(
    "error",
    [TrustedReadUnavailableV1(), TimeoutError("db secret-marker"), PermissionError("secret-marker"),
     RuntimeError("secret-marker")],
    ids=["typed", "timeout", "permission", "unexpected"],
)
def test_port_read_failure_never_calls_the_verifier(error, verifier_calls) -> None:
    port = PortDouble(error=error)
    with pytest.raises(TrustedReadUnavailableV1) as caught:
        run(port)
    assert verifier_calls == [] and port.writes == []
    assert "secret-marker" not in str(caught.value) + repr(caught.value)
    assert caught.value.__suppress_context__ is True or caught.value is error


def test_evidence_fault_raised_by_the_adapter_keeps_its_type(verifier_calls) -> None:
    """The adapter needs the signed key_id; a drift fault there is R2, not "unavailable"."""
    raw = b"{}"
    with pytest.raises(ParserDriftError) as drift:
        read_signed_key_id_v1(raw, envelope_sha256=hashlib.sha256(raw).digest(), **LIMITS)
    with pytest.raises(ParserDriftError):
        run(PortDouble(error=drift.value))
    assert verifier_calls == []


@pytest.mark.parametrize("answer", [None, KEY_ABSENT, object()], ids=["none", "key-absent", "object"])
def test_a_non_snapshot_answer_is_a_programming_error(answer, verifier_calls) -> None:
    with pytest.raises(TypeError):
        run(PortDouble(answer))
    assert verifier_calls == []


def test_snapshot_of_another_inbox_row_is_an_integrity_fault(verifier_calls) -> None:
    raw = signed_envelope()
    port = PortDouble(snapshot(raw, inbox=inbox_for(raw, inbox_id=OTHER_ID)))
    with pytest.raises(EvidenceIntegrityError):
        run(port)
    assert verifier_calls == [] and port.writes == []


@pytest.mark.parametrize("field", ["job_id", "attempt_id"])
def test_context_that_disagrees_with_the_bound_row_is_an_integrity_fault(field, verifier_calls) -> None:
    with pytest.raises(EvidenceIntegrityError):
        run(PortDouble(snapshot(ctx=context(**{field: OTHER_ID}))))
    assert verifier_calls == []


@pytest.mark.parametrize("limits", [{"max_bytes": 0, "max_depth": 4}, {"max_bytes": 4096, "max_depth": 0}])
def test_limits_are_required_and_checked_by_the_verifier(limits) -> None:
    with pytest.raises(ValueError):
        verify_snapshot_v1(snapshot(), **limits)
    with pytest.raises(TypeError):
        verify_snapshot_v1(snapshot())  # type: ignore[call-arg]


def test_verify_snapshot_refuses_anything_but_a_snapshot() -> None:
    with pytest.raises(TypeError):
        verify_snapshot_v1(object(), **LIMITS)  # type: ignore[arg-type]


# --- DEC-P2C-TRUSTED-READ-01 --------------------------------------------------------


def test_candidate_that_is_no_longer_pending_is_unavailable_and_never_rejected(verifier_calls) -> None:
    """A settled row is stale/non-actionable: the provider returns no snapshot and raises."""
    port = PortDouble(error=TrustedReadUnavailableV1())
    with pytest.raises(TrustedReadUnavailableV1):
        run(port)
    assert port.reads == [INBOX_ID]  # no blind retry
    assert verifier_calls == [] and port.writes == []


class DependencyUnavailableDouble(Exception):
    """Shaped like the shared UoW failure of #113, which is not on this branch."""

    def __init__(self) -> None:
        super().__init__("database dependency unavailable")
        self.sqlstate = "55P03"
        self.constraint = "secret-marker"


def chained(error: BaseException, cause: BaseException) -> BaseException:
    error.__cause__ = cause
    return error


SENSITIVE = f"secret-marker {INBOX_ID} {JOB_ID} envelope-bytes"


@pytest.mark.parametrize(
    "error",
    [
        DependencyUnavailableDouble(),
        RuntimeError(SENSITIVE),
        chained(TrustedReadUnavailableV1(), RuntimeError(SENSITIVE)),
    ],
    ids=["shared-uow-dependency", "unexpected", "typed-with-cause"],
)
def test_unavailable_error_is_sanitized(error, verifier_calls) -> None:
    with pytest.raises(TrustedReadUnavailableV1) as caught:
        run(PortDouble(error=error))
    raised = caught.value
    assert type(raised) is TrustedReadUnavailableV1
    assert raised.args == ("TRUSTED_READ_UNAVAILABLE",)
    assert raised.__cause__ is None and raised.__suppress_context__ is True
    rendered = str(raised) + repr(raised) + "".join(traceback.format_exception(raised))
    # The traceback quotes this file's source lines, so look for the values, not their names.
    for leaked in ("secret-marker " + str(INBOX_ID), str(JOB_ID), "55P03"):
        assert leaked not in rendered
    assert verifier_calls == []


@pytest.mark.parametrize(
    "fault",
    [EvidenceIntegrityError("X"), ParserDriftError("X"), TrustedKeyError("X"), VerifierInternalError("X")],
    ids=["integrity", "parser-drift", "trusted-key", "internal"],
)
def test_every_verifier_fault_from_the_read_stays_a_fault_without_a_verdict(fault, verifier_calls) -> None:
    port = PortDouble(error=fault)
    with pytest.raises(type(fault)) as caught:
        run(port)
    assert caught.value is fault
    assert verifier_calls == [] and port.writes == []


@pytest.mark.parametrize(
    "function",
    [read_and_verify_v1, verify_snapshot_v1, read_signed_key_id_v1],
    ids=["read-and-verify", "verify-snapshot", "provider-key-id-read"],
)
def test_parser_limits_have_no_default_anywhere_in_the_api(function) -> None:
    parameters = inspect.signature(function).parameters
    for name in ("max_bytes", "max_depth"):
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert parameters[name].default is inspect.Parameter.empty


def test_consumer_passes_its_explicit_limits_to_the_verifier_unchanged(verifier_calls) -> None:
    limits = {"max_bytes": PROPOSED_MAX_ENVELOPE_BYTES - 1, "max_depth": PROPOSED_MAX_NESTING_DEPTH + 1}
    read_and_verify_v1(PortDouble(snapshot()), INBOX_ID, **limits)
    passed = verifier_calls[0][1]
    assert (passed["max_bytes"], passed["max_depth"]) == (limits["max_bytes"], limits["max_depth"])


def test_envelope_that_does_not_parse_under_the_limits_is_a_fault_not_a_verdict() -> None:
    port = PortDouble(snapshot())
    with pytest.raises(ParserDriftError):
        read_and_verify_v1(port, INBOX_ID, max_bytes=8, max_depth=PROPOSED_MAX_NESTING_DEPTH)
    assert port.writes == []


# --- immutability and retained bytes ------------------------------------------------


@pytest.mark.parametrize("value", [inbox_for(b"x"), context(), snapshot()], ids=["inbox", "context", "snapshot"])
def test_snapshots_are_frozen_and_slotted(value) -> None:
    assert not hasattr(value, "__dict__")
    for field in dataclasses.fields(value):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(value, field.name, None)
        with pytest.raises(dataclasses.FrozenInstanceError):
            delattr(value, field.name)


def test_bytes_are_passed_through_unchanged(verifier_calls) -> None:
    raw = signed_envelope()
    before = hashlib.sha256(raw).digest()
    taken = snapshot(raw)
    result = run(PortDouble(taken))
    assert taken.inbox.original_envelope_raw is raw
    assert verifier_calls[0][0] is raw
    assert hashlib.sha256(taken.inbox.original_envelope_raw).digest() == before == result.envelope_sha256


def test_stored_hash_that_differs_from_the_bytes_is_an_integrity_fault() -> None:
    raw = signed_envelope()
    with pytest.raises(EvidenceIntegrityError):
        verify_snapshot_v1(snapshot(raw, inbox=inbox_for(raw, envelope_sha256=bytes(32))), **LIMITS)


def test_repr_does_not_contain_the_envelope() -> None:
    raw = signed_envelope()
    assert "original_envelope_raw" not in repr(snapshot(raw))
    assert "original_envelope_raw" not in repr(inbox_for(raw))


@pytest.mark.parametrize(
    ("over", "error"),
    [
        ({"original_envelope_raw": bytearray(b"x")}, TypeError),
        ({"original_envelope_raw": memoryview(b"x")}, TypeError),
        ({"envelope_sha256": bytearray(32)}, TypeError),
        ({"envelope_sha256": bytes(31)}, ValueError),
        ({"inbox_id": str(INBOX_ID)}, TypeError),
        ({"result_id": None}, TypeError),
        ({"bound_job_id": None}, TypeError),
        ({"bound_attempt_id": None}, TypeError),
        ({"received_at": None}, TypeError),
        ({"received_at": datetime(2026, 10, 18)}, ValueError),
    ],
)
def test_inbox_snapshot_refuses_mutable_missing_or_wrong_values(over, error) -> None:
    with pytest.raises(error):
        inbox_for(b"x", **over)


@pytest.mark.parametrize("field", ["job_id", "attempt_id", "worker_id", "listing_id"])
def test_context_snapshot_requires_uuids(field: str) -> None:
    with pytest.raises(TypeError):
        context(**{field: None})


@pytest.mark.parametrize(
    "over",
    [{"inbox": object()}, {"context": object()}, {"key": None}, {"key": object()},
     {"key": k1_row(public_key_raw=bytearray(32))}],
    ids=["inbox", "context", "key-none", "key-object", "mutable-public-key"],
)
def test_composite_snapshot_accepts_only_immutable_snapshot_values(over) -> None:
    values = {"inbox": inbox_for(b"x"), "context": context(), "key": k1_row()}
    values.update(over)
    with pytest.raises(TypeError):
        VerificationSnapshotV1(**values)


def test_importing_the_module_pulls_in_no_database_http_or_logging_module() -> None:
    code = (
        "import sys, json\n"
        "import gpu_marketplace.result_verification.trusted_snapshot_v1\n"
        "banned = ('sqlalchemy', 'fastapi', 'httpx', 'psycopg', 'logging', 'starlette', 'socket')\n"
        "print(json.dumps([m for m in banned if m in sys.modules]))\n"
    )
    completed = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert json.loads(completed.stdout.strip().splitlines()[-1]) == []
