"""C-COMPARE (C04A): the comparison rule and the port types. Pure: no database, no API."""

from __future__ import annotations

import logging
from dataclasses import FrozenInstanceError, fields, replace
from typing import Any
from uuid import UUID, uuid4

import pytest
from gpu_marketplace.disputes.comparison import (
    ReceiptFields,
    ReferenceFields,
    category,
    compare_fields,
)
from gpu_marketplace.disputes.comparison_ports import (
    Compared,
    Comparison,
    DisputeSubject,
    Refusal,
    Refused,
)
from gpu_marketplace.jobs.reference import create_simulation_reference
from gpu_marketplace.jobs.reputation_policy import ReputationCategory

DIGEST = "sha256:" + "a1" * 32
OTHER_DIGEST = "sha256:" + "b2" * 32
SENTINEL_DIGEST = "sha256:" + "5e" * 32
# What must never be shown. "5e5e" catches a truncated sentinel.
RECEIPT_OUTCOME_SENTINEL = "TV5-RECEIPT-OUTCOME-5f219a"
RECEIPT_FAILURE_SENTINEL = "TV5-RECEIPT-FAILURE-8c40d1"
REFERENCE_OUTCOME_SENTINEL = "TV5-REFERENCE-OUTCOME-c79a34"
PROTECTED = (
    SENTINEL_DIGEST,
    "5e5e",
    "WORKER_FAULT",
    "demo-v1-public1",
    DIGEST,
    RECEIPT_OUTCOME_SENTINEL,
    RECEIPT_FAILURE_SENTINEL,
    REFERENCE_OUTCOME_SENTINEL,
)
# Fixed, so that every run scans the same text.
SUBJECT = DisputeSubject(
    dispute_id=UUID("00000000-0000-4000-8000-000000000001"),
    job_id=UUID("00000000-0000-4000-8000-000000000002"),
    result_id=UUID("00000000-0000-4000-8000-000000000003"),
)
# The job_id of a failed CI run: a valid identity that contains "5e5e".
COLLIDING_SUBJECT = replace(
    SUBJECT, job_id=UUID("cd07f27c-5e5e-462f-9345-a0a3a3328cd0")
)


def receipt(**changes: object) -> ReceiptFields:
    values = ReceiptFields(SUBJECT.job_id, SUBJECT.result_id, "SUCCESS", None, DIGEST)
    return replace(values, **changes)  # type: ignore[arg-type]


def reference(**changes: object) -> ReferenceFields:
    values = ReferenceFields(SUBJECT.job_id, "demo-v1-public1", "SUCCESS", None, DIGEST)
    return replace(values, **changes)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("outcome", "failure_reason"),
    (("SUCCESS", None), ("FAILED", "WORKER_FAULT"), ("FAILED", "JOB_FAULT")),
)
def test_equal_fields_match(outcome: str, failure_reason: str | None) -> None:
    result = compare_fields(
        SUBJECT,
        receipt(outcome=outcome, failure_reason=failure_reason),
        reference(expected_outcome=outcome, expected_failure_reason=failure_reason),
    )
    assert result == Compared(SUBJECT, Comparison.MATCH)


def test_a_reference_built_at_submit_matches_the_same_claim() -> None:
    created = create_simulation_reference(
        job_id=SUBJECT.job_id,
        listing_id=uuid4(),
        worker_id=uuid4(),
        requested_gpu_count=1,
        duration_seconds=2,
    )
    result = compare_fields(
        SUBJECT,
        receipt(
            outcome=created.expected_outcome,
            failure_reason=created.expected_failure_reason,
            result_digest=created.expected_digest,
        ),
        ReferenceFields(
            SUBJECT.job_id,
            created.algorithm_version,
            created.expected_outcome,
            created.expected_failure_reason,
            created.expected_digest,
        ),
    )
    assert result == Compared(SUBJECT, Comparison.MATCH)


@pytest.mark.parametrize(
    ("claimed", "expected"),
    (
        ({"result_digest": OTHER_DIGEST}, {}),
        ({"outcome": "FAILED", "failure_reason": "JOB_FAULT"}, {}),
        # A correct digest with the wrong failure reason changes the reputation category.
        (
            {"outcome": "FAILED", "failure_reason": "JOB_FAULT"},
            {"expected_outcome": "FAILED", "expected_failure_reason": "WORKER_FAULT"},
        ),
    ),
)
def test_any_differing_field_is_a_mismatch(
    claimed: dict[str, object], expected: dict[str, object]
) -> None:
    result = compare_fields(SUBJECT, receipt(**claimed), reference(**expected))
    assert result == Compared(SUBJECT, Comparison.MISMATCH)


@pytest.mark.parametrize(
    ("given_receipt", "given_reference", "reason"),
    (
        (None, reference(), Refusal.EVIDENCE_UNAVAILABLE),
        (receipt(), None, Refusal.REFERENCE_UNAVAILABLE),
        (receipt(job_id=uuid4()), reference(), Refusal.IDENTITY_MISMATCH),
        (receipt(result_id=uuid4()), reference(), Refusal.IDENTITY_MISMATCH),
        (receipt(), reference(job_id=uuid4()), Refusal.IDENTITY_MISMATCH),
        (
            receipt(result_digest="sha256:" + "A1" * 32),
            reference(),
            Refusal.EVIDENCE_UNAVAILABLE,
        ),
        (
            receipt(result_digest=DIGEST + "\n"),
            reference(),
            Refusal.EVIDENCE_UNAVAILABLE,
        ),
        (receipt(result_digest=None), reference(), Refusal.EVIDENCE_UNAVAILABLE),
        (
            receipt(failure_reason="JOB_FAULT"),
            reference(),
            Refusal.EVIDENCE_UNAVAILABLE,
        ),
        (receipt(outcome="FAILED"), reference(), Refusal.EVIDENCE_UNAVAILABLE),
        (
            receipt(),
            reference(algorithm_version="demo-v1-public2"),
            Refusal.REFERENCE_UNSUPPORTED,
        ),
        (receipt(), reference(expected_digest=""), Refusal.REFERENCE_UNSUPPORTED),
        (
            receipt(),
            reference(expected_outcome="FAILED"),
            Refusal.REFERENCE_UNSUPPORTED,
        ),
        (
            receipt(),
            reference(
                expected_outcome="FAILED", expected_failure_reason="SYSTEM_FAULT"
            ),
            Refusal.REFERENCE_UNSUPPORTED,
        ),
    ),
)
def test_unusable_input_is_refused_and_never_decided(
    given_receipt: ReceiptFields | None,
    given_reference: ReferenceFields | None,
    reason: Refusal,
) -> None:
    assert compare_fields(SUBJECT, given_receipt, given_reference) == Refused(
        SUBJECT, reason
    )


@pytest.mark.parametrize(
    ("outcome", "failure_reason", "expected"),
    (
        ("SUCCESS", None, ReputationCategory.SUCCESS),
        ("FAILED", "WORKER_FAULT", ReputationCategory.WORKER_FAULT),
        ("FAILED", "JOB_FAULT", ReputationCategory.NONE),
    ),
)
def test_category_of_an_outcome(
    outcome: str, failure_reason: str | None, expected: ReputationCategory
) -> None:
    assert category(outcome, failure_reason) is expected


def test_category_refuses_a_pair_no_receipt_can_carry() -> None:
    for pair in (
        ("SUCCESS", "JOB_FAULT"),
        ("FAILED", None),
        ("FAILED", "SYSTEM_FAULT"),
    ):
        with pytest.raises(ValueError):
            category(*pair)


def test_results_carry_only_the_subject_and_one_verdict_and_cannot_change() -> None:
    assert [item.name for item in fields(Compared)] == ["subject", "comparison"]
    assert [item.name for item in fields(Refused)] == ["subject", "reason"]
    result = compare_fields(SUBJECT, receipt(), reference())
    with pytest.raises(FrozenInstanceError):
        result.comparison = Comparison.MISMATCH  # type: ignore[misc,union-attr]
    with pytest.raises(TypeError):
        Compared(SUBJECT, "MATCH")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        DisputeSubject(dispute_id=str(uuid4()), job_id=uuid4(), result_id=uuid4())  # type: ignore[arg-type]


def test_constructor_errors_carry_no_input() -> None:
    sentinel = "SENTINEL-DIGEST-do-not-print"
    wrong: Any = sentinel
    attempts = (
        lambda: DisputeSubject(dispute_id=wrong, job_id=uuid4(), result_id=uuid4()),
        lambda: DisputeSubject(dispute_id=uuid4(), job_id=wrong, result_id=uuid4()),
        lambda: DisputeSubject(dispute_id=uuid4(), job_id=uuid4(), result_id=wrong),
        lambda: Compared(wrong, Comparison.MATCH),
        lambda: Compared(SUBJECT, wrong),
        lambda: Refused(wrong, Refusal.EVIDENCE_UNAVAILABLE),
        lambda: Refused(SUBJECT, wrong),
    )
    for attempt in attempts:
        with pytest.raises(TypeError) as caught:
            attempt()
        error = caught.value
        assert sentinel not in str(error) + repr(error)
        assert error.__context__ is None and error.__cause__ is None


def test_category_errors_carry_no_input() -> None:
    sentinel = "SENTINEL-DIGEST-do-not-print"
    wrong: Any = sentinel.encode()
    attempts: tuple[tuple[type[Exception], Any, Any], ...] = (
        (ValueError, sentinel, None),
        (ValueError, "SUCCESS", sentinel),
        (ValueError, "FAILED", sentinel),
        (TypeError, wrong, None),
        (TypeError, "FAILED", wrong),
    )
    for expected, outcome, failure_reason in attempts:
        with pytest.raises(expected) as caught:
            category(outcome, failure_reason)
        error = caught.value
        assert sentinel not in str(error) + repr(error)
        assert error.__context__ is None and error.__cause__ is None


def assert_reference_hidden(
    subject: DisputeSubject, values: tuple[object, ...], log_text: str
) -> None:
    shown = "".join(repr(value) for value in values)
    # The subject identity may be shown. Only its three exact UUIDs are masked before the search.
    for identity in (subject.dispute_id, subject.job_id, subject.result_id):
        shown = shown.replace(str(identity), "<id>")
        log_text = log_text.replace(str(identity), "<id>")
    for secret in PROTECTED:
        assert secret not in shown
        assert secret not in log_text


def shown_values(
    subject: DisputeSubject,
) -> tuple[ReferenceFields, ReceiptFields, Compared | Refused]:
    protected = reference(
        job_id=subject.job_id,
        expected_outcome="FAILED",
        expected_failure_reason="WORKER_FAULT",
        expected_digest=SENTINEL_DIGEST,
    )
    claimed = receipt(job_id=subject.job_id, result_id=subject.result_id)
    return protected, claimed, compare_fields(subject, claimed, protected)


def test_reference_values_reach_no_repr_result_or_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    assert_reference_hidden(SUBJECT, shown_values(SUBJECT), caplog.text)


@pytest.mark.parametrize(
    ("row_factory", "field_name", "secret"),
    (
        (receipt, "outcome", RECEIPT_OUTCOME_SENTINEL),
        (receipt, "failure_reason", RECEIPT_FAILURE_SENTINEL),
        (reference, "expected_outcome", REFERENCE_OUTCOME_SENTINEL),
    ),
    ids=("receipt-outcome", "receipt-failure-reason", "reference-expected-outcome"),
)
def test_sensitive_outcome_fields_are_absent_from_row_repr_and_logs(
    row_factory: Any, field_name: str, secret: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    row = replace(row_factory(), **{field_name: secret})
    logging.getLogger("gpu_marketplace.disputes.comparison").debug(
        "evidence row=%r", row
    )
    assert secret not in repr(row) + caplog.text


def test_a_job_id_that_contains_the_fragment_is_not_a_leak(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    values = shown_values(COLLIDING_SUBJECT)
    assert values[2] == Compared(COLLIDING_SUBJECT, Comparison.MISMATCH)
    assert "5e5e" in repr(values)
    logging.getLogger("gpu_marketplace.disputes.comparison").debug(
        "job=%s", COLLIDING_SUBJECT.job_id
    )
    assert_reference_hidden(COLLIDING_SUBJECT, values, caplog.text)


class Leak:
    """A fake that shows a protected value."""

    def __init__(self, value: str) -> None:
        self.value = value

    def __repr__(self) -> str:
        return f"Leak(expected={self.value!r})"


@pytest.mark.parametrize("channel", ("repr", "result", "log"))
@pytest.mark.parametrize(
    "secret",
    PROTECTED,
    ids=(
        "digest",
        "fragment",
        "reason",
        "version",
        "claimed",
        "receipt-outcome",
        "receipt-failure",
        "reference-outcome",
    ),
)
def test_the_redaction_check_detects_a_leak(
    channel: str, secret: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    protected, claimed, result = shown_values(COLLIDING_SUBJECT)
    # Nothing but the injected leak makes the check fail.
    assert_reference_hidden(
        COLLIDING_SUBJECT, (protected, claimed, result), caplog.text
    )
    values: tuple[object, ...] = (protected, claimed, result)
    if channel == "repr":
        values = (Leak(secret), claimed, result)
    elif channel == "result":
        values = (protected, claimed, (result, Leak(secret)))
    else:
        logging.getLogger("gpu_marketplace.disputes.comparison").debug(
            "expected=%s", secret
        )
    with pytest.raises(AssertionError):
        assert_reference_hidden(COLLIDING_SUBJECT, values, caplog.text)
