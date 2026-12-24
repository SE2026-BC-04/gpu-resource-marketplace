"""``EvidenceVersion`` and the extended ``ProtectedVerdict`` (C-COMPARE seam). In-memory, no database."""

from __future__ import annotations

import copy
import pickle
from dataclasses import fields
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.disputes.comparison import COMPARISON_RULE_REVISION
from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject
from gpu_marketplace.disputes.resolution_ports import EvidenceVersion, ProtectedVerdict
from gpu_marketplace.jobs.reputation_policy import ReputationCategory


def subject() -> DisputeSubject:
    return DisputeSubject(dispute_id=uuid4(), job_id=uuid4(), result_id=uuid4())


def match(evidence: EvidenceVersion, rule: str = COMPARISON_RULE_REVISION) -> ProtectedVerdict:
    return ProtectedVerdict(subject(), Comparison.MATCH, None, evidence, rule)


def test_the_rule_revision_is_the_agreed_constant() -> None:
    assert COMPARISON_RULE_REVISION == "c04a-1"


def test_the_verdict_fields_are_exactly_the_port_shape_without_defaults() -> None:
    assert [f.name for f in fields(ProtectedVerdict)] == [
        "subject",
        "comparison",
        "expected_category",
        "evidence",
        "rule_revision",
    ]
    with pytest.raises(TypeError):
        ProtectedVerdict(subject(), Comparison.MATCH, None)  # type: ignore[call-arg]


def test_equal_uuids_are_equal_and_different_uuids_are_not() -> None:
    value = uuid4()
    assert EvidenceVersion(value) == EvidenceVersion(UUID(str(value)))
    assert hash(EvidenceVersion(value)) == hash(EvidenceVersion(UUID(str(value))))
    assert EvidenceVersion(value) != EvidenceVersion(uuid4())
    assert len({EvidenceVersion(value), EvidenceVersion(value)}) == 1


@pytest.mark.parametrize("wrong", (None, 7, "7", str(uuid4()), uuid4().bytes, uuid4().int, object()))
def test_only_a_uuid_is_accepted(wrong: object) -> None:
    with pytest.raises(TypeError):
        EvidenceVersion(wrong)  # type: ignore[arg-type]


def test_a_uuid_subclass_is_not_accepted() -> None:
    class Sub(UUID):
        pass

    with pytest.raises(TypeError):
        EvidenceVersion(Sub(int=1))


def test_it_never_equals_its_raw_value_and_has_no_ordering() -> None:
    value = uuid4()
    assert EvidenceVersion(value) != value
    assert value != EvidenceVersion(value)
    assert EvidenceVersion(value) != str(value)
    with pytest.raises(TypeError):
        _ = EvidenceVersion(value) < EvidenceVersion(uuid4())  # type: ignore[operator]
    with pytest.raises(TypeError):
        sorted([EvidenceVersion(value), EvidenceVersion(uuid4())])  # type: ignore[type-var]


def test_it_is_immutable() -> None:
    held = EvidenceVersion(uuid4())
    with pytest.raises(AttributeError):
        held._value = uuid4()  # type: ignore[misc]
    with pytest.raises(AttributeError):
        held.other = 1  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        del held._value


def test_repr_and_str_show_the_type_and_not_the_value() -> None:
    value = uuid4()
    held = EvidenceVersion(value)
    verdict = match(held)
    for text in (repr(held), str(held), repr(verdict), str(verdict)):
        assert str(value) not in text
        assert value.hex not in text
    assert repr(held) == "EvidenceVersion()"


def test_copy_and_pickle_keep_the_value_through_the_constructor() -> None:
    held = EvidenceVersion(uuid4())
    assert copy.copy(held) == held
    assert copy.deepcopy(held) == held
    assert pickle.loads(pickle.dumps(held)) == held


@pytest.mark.parametrize("wrong", (None, uuid4(), str(uuid4()), 7, object()))
def test_a_verdict_without_evidence_or_with_a_wrong_type_raises(wrong: object) -> None:
    with pytest.raises(TypeError):
        ProtectedVerdict(subject(), Comparison.MATCH, None, wrong, COMPARISON_RULE_REVISION)  # type: ignore[arg-type]


@pytest.mark.parametrize("wrong", (None, 1, b"c04a-1", ("c04a-1",)))
def test_a_rule_revision_of_a_wrong_type_raises(wrong: object) -> None:
    with pytest.raises(TypeError):
        match(EvidenceVersion(uuid4()), wrong)  # type: ignore[arg-type]


def test_an_empty_rule_revision_raises() -> None:
    with pytest.raises(ValueError):
        match(EvidenceVersion(uuid4()), "")


def test_the_category_rule_is_unchanged() -> None:
    evidence = EvidenceVersion(uuid4())
    with pytest.raises(ValueError):
        ProtectedVerdict(subject(), Comparison.MISMATCH, None, evidence, COMPARISON_RULE_REVISION)
    with pytest.raises(ValueError):
        ProtectedVerdict(subject(), Comparison.MATCH, ReputationCategory.NONE, evidence, COMPARISON_RULE_REVISION)
    ok = ProtectedVerdict(
        subject(), Comparison.MISMATCH, ReputationCategory.WORKER_FAULT, evidence, COMPARISON_RULE_REVISION
    )
    assert ok.evidence == evidence


def test_the_pair_form_of_a_version_is_equal_only_to_the_same_pair() -> None:
    reference, receipt = uuid4(), uuid4()
    pair = EvidenceVersion(reference, receipt)
    assert pair == EvidenceVersion(UUID(str(reference)), UUID(str(receipt)))
    assert hash(pair) == hash(EvidenceVersion(reference, receipt))
    assert pair != EvidenceVersion(reference)  # the single form and the pair form never mix
    assert pair != EvidenceVersion(reference, uuid4())  # a changed receipt version
    assert pair != EvidenceVersion(uuid4(), receipt)  # a changed reference version
    assert EvidenceVersion(reference) == EvidenceVersion(reference)
    assert repr(pair) == "EvidenceVersion()" and str(receipt) not in f"{pair!r}{pair}"


@pytest.mark.parametrize("wrong", ["x", 1, b"", object()])
def test_the_receipt_version_of_a_pair_is_a_uuid(wrong: object) -> None:
    with pytest.raises(TypeError):
        EvidenceVersion(uuid4(), wrong)  # type: ignore[arg-type]


def test_a_pair_version_survives_pickle_through_the_constructor_and_stays_equal() -> None:
    pair = EvidenceVersion(uuid4(), uuid4())
    assert pickle.loads(pickle.dumps(pair)) == pair
    single = EvidenceVersion(uuid4())
    assert pickle.loads(pickle.dumps(single)) == single
