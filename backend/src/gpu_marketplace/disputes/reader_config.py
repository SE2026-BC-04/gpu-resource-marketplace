"""Configuration of the Protected Evidence Reader (C-COMPARE, C04A): typed, validated, with NO default value.

Every number is supplied by the caller (an operator setting, or a test). A missing, mistyped, out-of-order or
too-short value is a typed ``ConfigRefusal``: the caller never gets a half-valid configuration, and the reader service
built on a refusal answers every request with the uniform failure (``reader_service``). All values stay PENDING_PARAMS
(``docs/development/handoffs/phase3/TV3_C_COMPARE_READER_PARAMS.md``): nothing here is a production proposal.

The deadline arithmetic accounts for every step of one verdict (DEC-P3-CCOMPARE-READER-G3-02 item 3). One verdict calls
the connection factory ``ACQUISITIONS_PER_VERDICT`` (= 2) times, one after the other, and each acquisition can spend the
pool wait, the connect and the statement:

    required_deadline = ACQUISITIONS * (pool_acquire + connect + statement)
    response_bound    = deadline + cleanup                (the reader always answers within this)
    client_floor      = response_bound + ipc_overhead     (a client timeout below this can cut off a good answer)

No database import: this module is pure and shared by the service and by tests.
"""

from __future__ import annotations

import hashlib
import hmac
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import NoReturn

# Structural facts, not tunable defaults. Kept here (not imported from the repository layer) so this module and the
# service stay free of any database import; a test pins it to ``protected_reader.ACQUISITIONS_PER_VERDICT``.
ACQUISITIONS_PER_VERDICT = 2
MIN_SECRET_BYTES = 32  # 256 bits
MAX_BODY_CEILING = 4096  # a request is three UUIDs: a larger ceiling is never meaningful
MAX_IN_FLIGHT_CEILING = 16
MAX_MS_CEILING = 600_000  # a ten-minute single value is a misconfiguration, not a setting


class ConfigRefusal(StrEnum):
    MISSING_VALUE = "MISSING_VALUE"
    INVALID_VALUE = "INVALID_VALUE"
    UNKNOWN_VALUE = "UNKNOWN_VALUE"
    DEADLINE_TOO_SHORT = "DEADLINE_TOO_SHORT"
    SECRET_INVALID = "SECRET_INVALID"
    SECRET_NOT_DISTINCT = "SECRET_NOT_DISTINCT"


class ReaderConfigRefused(Exception):
    """Raised by constructors that cannot return a refusal. Carries the closed code and nothing else."""

    def __init__(self, code: ConfigRefusal) -> None:
        super().__init__(code.value)
        self.code = code

    def __reduce__(self) -> NoReturn:
        raise TypeError("ReaderConfigRefused is not serialized")


MS_FIELDS = ("pool_acquire_ms", "connect_ms", "statement_ms", "cleanup_ms", "ipc_overhead_ms", "deadline_ms")
COUNT_FIELDS = ("max_in_flight", "max_body_bytes")
ALL_FIELDS = (*MS_FIELDS, *COUNT_FIELDS)


def _is_int(value: object) -> bool:
    return type(value) is int


@dataclass(frozen=True, slots=True)
class ReaderBudget:
    """The numeric inputs of one reader. Built only by :func:`parse_budget`; it has no defaults."""

    pool_acquire_ms: int
    connect_ms: int
    statement_ms: int
    cleanup_ms: int
    ipc_overhead_ms: int
    deadline_ms: int
    max_in_flight: int
    max_body_bytes: int

    def __post_init__(self) -> None:
        refusal = _check(self)
        if refusal is not None:
            raise ReaderConfigRefused(refusal)

    @property
    def required_deadline_ms(self) -> int:
        return ACQUISITIONS_PER_VERDICT * (self.pool_acquire_ms + self.connect_ms + self.statement_ms)

    @property
    def response_bound_ms(self) -> int:
        """The reader answers within this, whatever the database does."""
        return self.deadline_ms + self.cleanup_ms

    @property
    def client_timeout_floor_ms(self) -> int:
        return self.response_bound_ms + self.ipc_overhead_ms

    def __repr__(self) -> str:
        return "ReaderBudget()"


def _check(budget: ReaderBudget) -> ConfigRefusal | None:
    for name in MS_FIELDS:
        value = getattr(budget, name)
        if not _is_int(value) or not 0 < value <= MAX_MS_CEILING:
            return ConfigRefusal.INVALID_VALUE
    if not _is_int(budget.max_in_flight) or not 0 < budget.max_in_flight <= MAX_IN_FLIGHT_CEILING:
        return ConfigRefusal.INVALID_VALUE
    if not _is_int(budget.max_body_bytes) or not 0 < budget.max_body_bytes <= MAX_BODY_CEILING:
        return ConfigRefusal.INVALID_VALUE
    if budget.deadline_ms < budget.required_deadline_ms:
        return ConfigRefusal.DEADLINE_TOO_SHORT
    return None


def parse_budget(values: object) -> ReaderBudget | ConfigRefusal:
    """Exactly the eight keys of ``ALL_FIELDS``, every one a real ``int`` (a bool, float or str is refused)."""
    if not isinstance(values, Mapping):
        return ConfigRefusal.INVALID_VALUE
    if any(name not in values for name in ALL_FIELDS):
        return ConfigRefusal.MISSING_VALUE
    if set(values) - set(ALL_FIELDS):
        return ConfigRefusal.UNKNOWN_VALUE
    try:
        return ReaderBudget(**{name: values[name] for name in ALL_FIELDS})
    except ReaderConfigRefused as refused:
        return refused.code


def secret_digest(secret: object, other_secrets: Sequence[object] = ()) -> bytes | ConfigRefusal:
    """SHA-256 of a valid secret. The reader keeps only the digest, so no repr or dump of it holds the secret.

    A valid secret is a ``str`` or ``bytes`` of at least 256 bits that is not equal to any of ``other_secrets``
    (the JWT secret, the ADR-005 service tokens: the caller passes the ones it knows, the secret is never shared).
    """
    if type(secret) is str:
        raw = secret.encode("utf-8")
    elif type(secret) is bytes:
        raw = secret
    else:
        return ConfigRefusal.SECRET_INVALID
    if len(raw) < MIN_SECRET_BYTES or raw != raw.strip() or not raw.isascii():
        return ConfigRefusal.SECRET_INVALID
    for other in other_secrets:
        candidate = other.encode("utf-8") if type(other) is str else other
        if type(candidate) is bytes and _same(candidate, raw):
            return ConfigRefusal.SECRET_NOT_DISTINCT
    return hashlib.sha256(raw).digest()


def _same(left: bytes, right: bytes) -> bool:
    return hmac.compare_digest(hashlib.sha256(left).digest(), hashlib.sha256(right).digest())


@dataclass(frozen=True, slots=True)
class ReaderConfig:
    budget: ReaderBudget = field(repr=False)
    secret_sha256: bytes = field(repr=False)

    def __repr__(self) -> str:
        return "ReaderConfig()"

    def __reduce__(self) -> NoReturn:
        raise TypeError("ReaderConfig holds a credential digest and cannot be serialized")


def parse_reader_config(
    values: object, *, secret: object, other_secrets: Sequence[object] = ()
) -> ReaderConfig | ConfigRefusal:
    budget = parse_budget(values)
    if type(budget) is ConfigRefusal:
        return budget
    digest = secret_digest(secret, other_secrets)
    if type(digest) is ConfigRefusal:
        return digest
    return ReaderConfig(budget, digest)


def finite_positive(value: object) -> bool:
    """A real positive finite number (not a bool): the shape of an injected timeout in seconds."""
    return type(value) in (int, float) and math.isfinite(value) and value > 0
