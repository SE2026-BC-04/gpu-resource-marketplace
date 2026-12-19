"""Wire format of the Protected Evidence Reader (C-COMPARE, C04A): strict, closed, verdict-only. Pure, no database.

Request: exactly ``{"dispute_id", "job_id", "signed_result_id"}``, each a canonical lowercase UUID string.
Response, one of:

* verdict ``{"verdict": "MATCH"|"MISMATCH", "evidence_version": {"reference": uuid, "receipt": uuid}, "rule_revision":
  str}`` plus ``"expected_category"`` exactly for MISMATCH;
* refusal ``{"refusal": <closed Refusal code>}``.

Nothing else crosses the boundary: no raw evidence field, no row, no error text. Parsing rejects duplicate keys, extra or
missing keys, a wrong type, a non-canonical UUID, NaN/Infinity, a byte-order mark and trailing data.

The pair (reference version, receipt version) is the PRODUCTION contract. A single version (``receipt`` null) is
compatibility/test-only and is encoded and accepted only when the caller passes ``allow_single_version=True``.
"""

from __future__ import annotations

import json
import re
from uuid import UUID

from gpu_marketplace.disputes.comparison import COMPARISON_RULE_REVISION
from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.resolution_ports import EvidenceVersion, ProtectedVerdict
from gpu_marketplace.jobs.reputation_policy import ReputationCategory

CONTENT_TYPE = "application/json"
REQUEST_KEYS = frozenset({"dispute_id", "job_id", "signed_result_id"})
MAX_RULE_REVISION_CHARS = 64
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_REVISION = re.compile(r"[A-Za-z0-9._-]{1,64}")


class _Duplicate(ValueError):
    pass


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _Duplicate
        result[key] = value
    return result


def _constant(name: str) -> object:
    raise ValueError("NaN and Infinity are not JSON")


def parse_object(raw: object) -> dict[str, object] | None:
    """The one JSON object of ``raw``, or ``None`` for anything that is not exactly that."""
    if type(raw) is not bytes:
        return None
    try:
        text = raw.decode("utf-8")  # strict; a byte-order mark stays in the text and breaks the JSON parse below
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, RecursionError):
        return None
    return value if type(value) is dict else None


def _uuid(value: object) -> UUID | None:
    if type(value) is not str or _UUID.fullmatch(value) is None:
        return None
    try:
        parsed = UUID(value)
    except ValueError:
        return None
    return parsed if str(parsed) == value else None


def parse_request(raw: object) -> DisputeSubject | None:
    body = parse_object(raw)
    if body is None or set(body) != REQUEST_KEYS:
        return None
    dispute_id, job_id, result_id = (_uuid(body[key]) for key in ("dispute_id", "job_id", "signed_result_id"))
    if dispute_id is None or job_id is None or result_id is None:
        return None
    return DisputeSubject(dispute_id=dispute_id, job_id=job_id, result_id=result_id)


def encode_request(subject: DisputeSubject) -> bytes:
    body = {
        "dispute_id": str(subject.dispute_id),
        "job_id": str(subject.job_id),
        "signed_result_id": str(subject.result_id),
    }
    return json.dumps(body, separators=(",", ":")).encode("ascii")


def _version_parts(evidence: object) -> tuple[UUID, UUID | None] | None:
    """The identities inside an ``EvidenceVersion``, read through its documented pickle form (it has no accessor)."""
    if type(evidence) is not EvidenceVersion:
        return None
    rebuild, args = evidence.__reduce__()
    if rebuild is not EvidenceVersion or len(args) not in (1, 2) or any(type(a) is not UUID for a in args):
        return None
    return args[0], (args[1] if len(args) == 2 else None)


def encode_response(result: object, *, allow_single_version: bool = False) -> bytes | None:
    """The wire bytes of a verdict or refusal, or ``None`` when ``result`` is not exactly one of the two.

    ``None`` is a failure of the reader itself (the service then sends the uniform failure): an unexpected type, a
    single version in production mode and a rule revision that is not this build's are never put on the wire.
    """
    if type(result) is Refused:
        return json.dumps({"refusal": result.reason.value}, separators=(",", ":")).encode("ascii")
    if type(result) is not ProtectedVerdict:
        return None
    parts = _version_parts(result.evidence)
    if parts is None or (parts[1] is None and not allow_single_version):
        return None
    if result.rule_revision != COMPARISON_RULE_REVISION:
        return None
    body: dict[str, object] = {
        "verdict": result.comparison.value,
        "evidence_version": {"reference": str(parts[0]), "receipt": None if parts[1] is None else str(parts[1])},
        "rule_revision": result.rule_revision,
    }
    if result.comparison is Comparison.MISMATCH:
        body["expected_category"] = result.expected_category.value  # type: ignore[union-attr]
    return json.dumps(body, separators=(",", ":")).encode("ascii")


def parse_response(
    raw: object, subject: DisputeSubject, *, allow_single_version: bool = False
) -> ProtectedVerdict | Refused | None:
    """The verdict or refusal on the wire, bound to ``subject``; ``None`` for anything that is not exactly one.

    A well-formed verdict of another rule revision is a ``REFUSAL`` of this build (``REFERENCE_UNSUPPORTED``), as the
    provider does for its own source; every other malformed answer is ``None``.
    """
    body = parse_object(raw)
    if body is None:
        return None
    if set(body) == {"refusal"}:
        try:
            return Refused(subject, Refusal(body["refusal"]))  # type: ignore[arg-type]
        except ValueError:
            return None
    comparison = _comparison(body.get("verdict"))
    expected_keys = {"verdict", "evidence_version", "rule_revision"}
    if comparison is Comparison.MISMATCH:
        expected_keys = expected_keys | {"expected_category"}
    if comparison is None or set(body) != expected_keys:
        return None
    revision = body["rule_revision"]
    if type(revision) is not str or _REVISION.fullmatch(revision) is None:
        return None
    evidence = _evidence(body["evidence_version"], allow_single_version)
    if evidence is None:
        return None
    category = None
    if comparison is Comparison.MISMATCH:
        try:
            category = ReputationCategory(body["expected_category"])  # type: ignore[arg-type]
        except ValueError:
            return None
    if revision != COMPARISON_RULE_REVISION:
        return Refused(subject, Refusal.REFERENCE_UNSUPPORTED)
    return ProtectedVerdict(subject, comparison, category, evidence, revision)


def _comparison(value: object) -> Comparison | None:
    if type(value) is not str:
        return None
    try:
        return Comparison(value)
    except ValueError:
        return None


def _evidence(value: object, allow_single_version: bool) -> EvidenceVersion | None:
    if type(value) is not dict or set(value) != {"reference", "receipt"}:
        return None
    reference = _uuid(value["reference"])
    if reference is None:
        return None
    if value["receipt"] is None:
        return EvidenceVersion(reference) if allow_single_version else None
    receipt = _uuid(value["receipt"])
    return None if receipt is None else EvidenceVersion(reference, receipt)
