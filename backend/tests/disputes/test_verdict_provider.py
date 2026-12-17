"""C-COMPARE (C04A): the protected verdict logic.

DISPOSABLE INPUT ONLY. ``DisposableSource`` is an in-memory stand-in, not the protected evidence source: no runtime
login may read ``simulation_references``. Nothing here proves oracle isolation, real grants or R291-03.
"""

from __future__ import annotations

import ast
import logging
import pickle
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, fields, replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.disputes import verdict_provider
from gpu_marketplace.disputes.comparison import ReceiptFields, ReferenceFields, compare_fields
from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.verdict_provider import (
    EvidenceSnapshot,
    PinnedRefusal,
    PinnedVerdict,
    ProtectedVerdictProvider,
    ResolverVerdictAdapter,
)
from gpu_marketplace.jobs.reputation_policy import ReputationCategory

CLAIMED_DIGEST = "sha256:" + "c1" * 32
EXPECTED_DIGEST = "sha256:" + "e7" * 32
SEED = "918273645546372819"
PROTECTED = (EXPECTED_DIGEST, "e7" * 32, CLAIMED_DIGEST, SEED, "demo-v1-public1", "WORKER_FAULT", "FAILED")


def version(n: int) -> UUID:
    return UUID(int=n)


def subject() -> DisputeSubject:
    return DisputeSubject(dispute_id=uuid4(), job_id=uuid4(), result_id=uuid4())


def snapshot(of: DisputeSubject, number: int = 7, **expected: object) -> EvidenceSnapshot:
    """A claimed SUCCESS against a reference that says the Worker failed, unless ``expected`` overrides it."""
    reference = ReferenceFields(of.job_id, "demo-v1-public1", "FAILED", "WORKER_FAULT", EXPECTED_DIGEST)
    return EvidenceSnapshot(
        subject=of,
        evidence_version=version(number),
        receipt=ReceiptFields(of.job_id, of.result_id, "SUCCESS", None, CLAIMED_DIGEST),
        reference=replace(reference, **expected),  # type: ignore[arg-type]
    )


def matching(of: DisputeSubject, number: int = 7) -> EvidenceSnapshot:
    return snapshot(
        of, number, expected_outcome="SUCCESS", expected_failure_reason=None, expected_digest=CLAIMED_DIGEST
    )


class DisposableSource:
    """Test input. ``after_read`` runs between the read and the version confirmation."""

    def __init__(self, *snapshots: EvidenceSnapshot) -> None:
        self.rows = {row.subject.dispute_id: row for row in snapshots}
        self.after_read = lambda: None

    def read(self, of: DisputeSubject) -> EvidenceSnapshot | Refusal:
        row = self.rows.get(of.dispute_id)
        if row is None:
            return Refusal.SUBJECT_NOT_ELIGIBLE
        self.after_read()
        return row

    def current_version(self, of: DisputeSubject) -> UUID | None:
        row = self.rows.get(of.dispute_id)
        return None if row is None else row.evidence_version


class Raising(DisposableSource):
    """Fails the way a database driver does: the message carries the statement parameters."""

    error: type[Exception] = RuntimeError

    def __init__(self, failing: str, *snapshots: EvidenceSnapshot) -> None:
        super().__init__(*snapshots)
        self.failing = failing

    def _fail(self, name: str) -> None:
        if name == self.failing:
            raise self.error(f"seed_value={SEED} expected_digest={EXPECTED_DIGEST} FAILED WORKER_FAULT")

    def read(self, of: DisputeSubject) -> EvidenceSnapshot | Refusal:
        self._fail("read")
        return super().read(of)

    def current_version(self, of: DisputeSubject) -> UUID | None:
        self._fail("current_version")
        return super().current_version(of)


def verdict_of(source: DisposableSource, of: DisputeSubject) -> PinnedVerdict | PinnedRefusal:
    return ProtectedVerdictProvider(source).verdict(of)


def test_match_pins_the_compared_evidence_and_carries_no_category() -> None:
    of = subject()
    result = verdict_of(DisposableSource(matching(of, 41)), of)
    assert result == PinnedVerdict(of, Comparison.MATCH, None, version(41))


@pytest.mark.parametrize(
    ("reason", "category"),
    (("WORKER_FAULT", ReputationCategory.WORKER_FAULT), ("JOB_FAULT", ReputationCategory.NONE)),
)
def test_mismatch_carries_only_the_category_of_the_reference(reason: str, category: ReputationCategory) -> None:
    of = subject()
    result = verdict_of(DisposableSource(snapshot(of, expected_failure_reason=reason)), of)
    assert result == PinnedVerdict(of, Comparison.MISMATCH, category, version(7))


def test_the_boundary_types_hold_identity_verdict_category_and_version_only() -> None:
    assert [f.name for f in fields(PinnedVerdict)] == ["subject", "comparison", "expected_category", "evidence_version"]
    assert [f.name for f in fields(PinnedRefusal)] == ["subject", "reason", "evidence_version"]
    assert issubclass(PinnedRefusal, Refused)


@pytest.mark.parametrize("make", (matching, snapshot), ids=("match", "mismatch"))
def test_no_protected_value_in_the_result_its_repr_or_the_log(
    make, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    of = subject()
    row = make(of)
    with caplog.at_level(logging.DEBUG):
        result = verdict_of(DisposableSource(row), of)
    seen = [repr(result), str(result), repr(row), caplog.text, *capsys.readouterr()]
    seen.append(pickle.dumps(result).decode("latin-1"))
    if isinstance(result, PinnedVerdict) and result.expected_category is not None:
        # The category is the one value allowed out. Its enum spells the same word as the failure reason.
        seen = [text.replace(result.expected_category.value, "") for text in seen]
    for protected in PROTECTED:
        assert not any(protected in text for text in seen), protected


@pytest.mark.parametrize("error", (RuntimeError, PermissionError), ids=("fault", "not-permitted"))
@pytest.mark.parametrize("failing", ("read", "current_version"))
def test_a_source_error_becomes_a_refusal_without_its_message(
    failing: str, error: type[Exception], caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    of = subject()
    source = Raising(failing, snapshot(of))
    source.error = error
    with caplog.at_level(logging.DEBUG):
        result = verdict_of(source, of)
    # A failed confirmation still names the version that was read; a failed read has none to name.
    read = None if failing == "read" else version(7)
    assert result == PinnedRefusal(of, Refusal.CAPABILITY_UNAVAILABLE, read)
    seen = repr(result) + caplog.text + "".join(capsys.readouterr())
    assert not any(protected in seen for protected in PROTECTED)


def test_an_unknown_or_closed_dispute_is_refused() -> None:
    of = subject()
    assert verdict_of(DisposableSource(), of) == PinnedRefusal(of, Refusal.SUBJECT_NOT_ELIGIBLE, None)


@pytest.mark.parametrize("changed", ("dispute_id", "job_id", "result_id"))
def test_a_wrong_or_changed_subject_gets_no_verdict(changed: str) -> None:
    asked = subject()
    held = replace(asked, **{changed: uuid4()})
    source = DisposableSource(matching(held))
    source.rows = {asked.dispute_id: source.rows[held.dispute_id]}
    # The version of another subject's evidence is not handed out.
    assert verdict_of(source, asked) == PinnedRefusal(asked, Refusal.IDENTITY_MISMATCH, None)


@pytest.mark.parametrize("new_version", (8, 6, None), ids=("newer", "older", "gone"))
def test_evidence_changed_while_comparing_gets_no_verdict(new_version: int | None) -> None:
    of = subject()
    source = DisposableSource(matching(of))

    def change() -> None:
        if new_version is None:
            source.rows.clear()
        else:
            source.rows[of.dispute_id] = snapshot(of, new_version)

    original = source.rows[of.dispute_id]
    source.read = lambda _: (change(), original)[1]  # type: ignore[method-assign]
    assert verdict_of(source, of) == PinnedRefusal(of, Refusal.EVIDENCE_UNAVAILABLE, version(7))


@pytest.mark.parametrize("unknown", (None, 7, "7", EXPECTED_DIGEST), ids=("none", "int", "str", "digest"))
def test_evidence_of_an_unknown_version_gets_no_verdict_and_is_not_echoed(unknown: object) -> None:
    of = subject()
    row = replace(matching(of), evidence_version=unknown)  # type: ignore[arg-type]
    result = verdict_of(DisposableSource(row), of)
    assert result == PinnedRefusal(of, Refusal.REFERENCE_UNSUPPORTED, None)
    assert EXPECTED_DIGEST not in repr(result) + repr(row)


@pytest.mark.parametrize(
    ("changes", "refusal"),
    (
        ({"receipt": None}, Refusal.EVIDENCE_UNAVAILABLE),
        ({"reference": None}, Refusal.REFERENCE_UNAVAILABLE),
    ),
)
def test_refusals_of_the_landed_rule_pass_through(changes: dict[str, None], refusal: Refusal) -> None:
    of = subject()
    result = verdict_of(DisposableSource(replace(matching(of), **changes)), of)
    assert result == PinnedRefusal(of, refusal, version(7))


@pytest.mark.parametrize("answer", (None, "MATCH", EXPECTED_DIGEST, object()))
def test_an_answer_that_is_not_evidence_is_refused(answer: object) -> None:
    of = subject()
    source = DisposableSource()
    source.read = lambda _: answer  # type: ignore[method-assign,assignment,return-value]
    assert verdict_of(source, of) == PinnedRefusal(of, Refusal.CAPABILITY_UNAVAILABLE, None)


def test_concurrent_calls_keep_their_own_subject_and_verdict() -> None:
    first, second = subject(), subject()
    source = DisposableSource(matching(first, 1), snapshot(second, 2))
    barrier = threading.Barrier(8)
    source.after_read = lambda: barrier.wait(timeout=10)
    provider = ProtectedVerdictProvider(source)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(provider.verdict, [first, second] * 4))
    assert results[0::2] == [PinnedVerdict(first, Comparison.MATCH, None, version(1))] * 4
    mismatch = PinnedVerdict(second, Comparison.MISMATCH, ReputationCategory.WORKER_FAULT, version(2))
    assert results[1::2] == [mismatch] * 4


def test_a_dispute_resolved_first_gets_no_verdict_in_flight_or_later() -> None:
    of = subject()
    source = DisposableSource(matching(of))
    # Four callers have read the OPEN Dispute; it is resolved before any of them confirms the version.
    barrier = threading.Barrier(4, action=source.rows.clear)
    source.after_read = lambda: barrier.wait(timeout=10)
    held = source.rows[of.dispute_id]
    source.read = lambda _: (source.after_read(), held)[1]  # type: ignore[method-assign]
    provider = ProtectedVerdictProvider(source)
    with ThreadPoolExecutor(max_workers=4) as pool:
        in_flight = list(pool.map(provider.verdict, [of] * 4))
    assert in_flight == [PinnedRefusal(of, Refusal.EVIDENCE_UNAVAILABLE, version(7))] * 4
    del source.read
    source.after_read = lambda: None
    assert verdict_of(source, of) == PinnedRefusal(of, Refusal.SUBJECT_NOT_ELIGIBLE, None)


def test_the_module_cannot_open_a_transaction_or_log_and_holds_no_rule_of_its_own() -> None:
    tree = ast.parse(Path(verdict_provider.__file__).read_text(encoding="utf-8"))
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imported |= {name.name for node in ast.walk(tree) if isinstance(node, ast.Import) for name in node.names}
    assert imported == {
        "__future__",
        "collections.abc",
        "dataclasses",
        "typing",
        "uuid",
        "gpu_marketplace.disputes.comparison",
        "gpu_marketplace.disputes.comparison_ports",
        "gpu_marketplace.jobs.reputation_policy",
    }
    assert verdict_provider.compare_fields.__module__ == "gpu_marketplace.disputes.comparison"
    assert verdict_provider.category.__module__ == "gpu_marketplace.disputes.comparison"


@dataclass(frozen=True, slots=True)
class ResolverVerdict:
    """Stand-in with the fields of ``ProtectedVerdict`` (PR #291), which is not on ``main``."""

    subject: DisputeSubject
    comparison: Comparison
    expected_category: ReputationCategory | None


def adapter_of(source: DisposableSource | None) -> ResolverVerdictAdapter:
    return ResolverVerdictAdapter(ProtectedVerdictProvider(source), ResolverVerdict)


def test_without_a_protected_source_every_verdict_is_capability_unavailable() -> None:
    of = subject()
    assert ProtectedVerdictProvider().verdict(of) == PinnedRefusal(of, Refusal.CAPABILITY_UNAVAILABLE, None)
    result = adapter_of(None).verdict(of)
    assert type(result) is Refused
    assert result == Refused(of, Refusal.CAPABILITY_UNAVAILABLE)


@pytest.mark.parametrize(
    "changes",
    (
        {},
        {"expected_failure_reason": "JOB_FAULT"},
        {"expected_outcome": "SUCCESS", "expected_failure_reason": None, "expected_digest": CLAIMED_DIGEST},
        {"expected_outcome": "SUCCESS", "expected_failure_reason": None},
        {"algorithm_version": "other"},
        {"expected_digest": "sha256:short"},
        {"job_id": UUID(int=1)},
    ),
    ids=("worker-fault", "job-fault", "match", "digest-differs", "version", "malformed", "other-job"),
)
def test_the_provider_decides_exactly_what_compare_fields_decides(changes: dict[str, object]) -> None:
    of = subject()
    row = snapshot(of, **changes)
    expected = compare_fields(of, row.receipt, row.reference)
    result = verdict_of(DisposableSource(row), of)
    if isinstance(expected, Refused):
        assert result == PinnedRefusal(of, expected.reason, version(7))
    else:
        assert isinstance(result, PinnedVerdict)
        assert (result.subject, result.comparison) == (expected.subject, expected.comparison)


@pytest.mark.parametrize("make", (matching, snapshot), ids=("match", "mismatch"))
def test_the_adapter_gives_the_exact_resolver_type_and_keeps_the_version_apart(make) -> None:
    of = subject()
    pinned = verdict_of(DisposableSource(make(of, 41)), of)
    assert isinstance(pinned, PinnedVerdict)
    adapted = adapter_of(DisposableSource(make(of, 41))).pinned(of)
    assert type(adapted.verdict) is ResolverVerdict
    assert adapted.verdict == ResolverVerdict(of, pinned.comparison, pinned.expected_category)
    assert adapted.evidence_version == version(41)
    assert adapter_of(DisposableSource(make(of, 41))).verdict(of) == adapted.verdict


def test_the_adapter_gives_the_exact_refused_type_and_keeps_the_version_apart() -> None:
    of = subject()
    adapted = adapter_of(DisposableSource(replace(matching(of), reference=None))).pinned(of)
    assert type(adapted.verdict) is Refused
    assert adapted.verdict == Refused(of, Refusal.REFERENCE_UNAVAILABLE)
    assert adapted.evidence_version == version(7)


@pytest.mark.parametrize("make", (matching, snapshot), ids=("match", "mismatch"))
def test_nothing_protected_leaves_through_the_adapter(make, caplog: pytest.LogCaptureFixture) -> None:
    of = subject()
    with caplog.at_level(logging.DEBUG):
        adapted = adapter_of(DisposableSource(make(of))).pinned(of)
    text = [repr(adapted), str(adapted), pickle.dumps(adapted).decode("latin-1"), caplog.text]
    for protected in (EXPECTED_DIGEST, "e7" * 32, SEED, "demo-v1-public1"):
        assert not any(protected in seen for seen in text), protected


def test_the_unvalidated_snapshot_cannot_be_pickled() -> None:
    with pytest.raises(TypeError) as raised:
        pickle.dumps(snapshot(subject()))
    seen = str(raised.value) + repr(raised.value)
    assert not any(protected in seen for protected in PROTECTED)
