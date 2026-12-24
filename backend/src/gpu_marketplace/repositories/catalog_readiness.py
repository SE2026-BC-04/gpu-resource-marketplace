"""D-CATALOG Provider readiness read port, isolation design B (``DEC-P3-DCATALOG-READINESS-FINAL-02``).

One set-based, read-only statement over at most ``MAX_WORKERS`` Worker ids, run by its own ``PostgresUnitOfWork``
after the baseline Listing unit of work has been released. The unit of work owns the session, the read-only
transaction and both timeouts, so the caller builds one instance for the catalog with the ancillary timeouts
(PENDING_PARAMS, TV5 composes them) and never reuses the Listing unit of work. No lock is taken, no grant is added and
no ``fn_registry_freshness_bound()`` is called.

Result contract, the whole of what the caller may rely on:

* ``read`` returns exactly one entry per distinct requested Worker id, in request order, and never raises for an
  ancillary fault. Every fault, absence or doubt is ``UNKNOWN``: a denied or missing table or column, a lock or statement
  timeout, a lost connection, a Worker the statement did not return, a state the statement did not define, a missing
  deployment or an unusable freshness bound, and a page above ``MAX_WORKERS``. Nothing is ever promoted to ``READY`` or
  ``NOT_READY`` by an error.
* ``evaluated_at`` is the database clock of the one statement, and it is ``None`` whenever the statement did not
  evaluate (fault, no deployment, bad bound, over-large page, no Worker). It is never the application clock.
* ``evaluated`` is the set of Workers the statement returned a row for. It is what tells a Worker that was really
  evaluated to ``UNKNOWN`` (stale or pending evidence, a quarantined stream) from a Worker with no row (unknown id,
  fault, over-large page), which is ``UNKNOWN`` by default. ``evaluated_at`` belongs to the page, so a caller shows it
  for a Worker only when that Worker is in ``evaluated``; ``evaluated`` is empty exactly when ``evaluated_at`` is ``None``.
* While the deployment or the bound is missing or unusable, every Worker is ``UNKNOWN``, a held one included: the
  statement is not run and nothing is evaluated, so there is no instant to attach to a ``NOT_READY``. The consumer must
  not rely on a hold to explain an ``UNKNOWN``. Whether a hold should read ``NOT_READY`` even then is a decision for TV1.
* Any exception from the read after the baseline page was built (a release or ownership fault included) is ancillary
  and gives ``UNKNOWN``; only a caller-programming error raises, and it raises before anything is read.
* The statement's internal ``basis`` is dropped here: a hold must not be exposed through a state, a reason or a timing.
* A caller-programming error (a non-UUID id, a non-``DeploymentKey``) raises ``ChainValueError``; it is not a fault of
  the database.

The statement is the one TV3 proposed in ``TV3_D_CATALOG_READINESS_PROJECTION.md``, copied without change. READY is a
display snapshot: it is not a payee or wallet check, a quote, a reservation or an admission guarantee.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
import logging
from typing import Any, Mapping
from uuid import UUID

from sqlalchemy import text

from gpu_marketplace.common.chain_values import DeploymentKey, require
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable, PostgresUnitOfWork, Transaction

logger = logging.getLogger(__name__)

MAX_WORKERS = 101  # the Listing page cap

_MAX_BOUND_MICROS = timedelta.max // timedelta(microseconds=1)
_MAX_BOUND_ADJUSTED = len(str(_MAX_BOUND_MICROS)) - 7  # decimal exponent of the largest whole second

READINESS_SQL = """
WITH clock AS (
    SELECT clock_timestamp() AS now_ts
), cfg AS (
    SELECT CAST(:chain_id AS bigint) AS chain_id, CAST(:contract AS bytea) AS contract,
           CAST(:deployment_id AS bytea) AS deployment_id,
           CASE WHEN CAST(:bound_seconds AS numeric) > 0
                 AND CAST(:bound_seconds AS numeric) < 'Infinity'::numeric
                THEN CAST(:bound_seconds AS numeric) END AS bound_seconds
), stream AS (
    SELECT cfg.chain_id, cfg.contract, cfg.deployment_id, cfg.bound_seconds, clock.now_ts,
           c.chain_id IS NOT NULL AS has_checkpoint,
           c.quarantine_reason IS NOT NULL AS quarantined,
           c.block_number AS checkpoint_block,
           COALESCE(v.chain_id IS NOT NULL
                    AND v.verified_block_number = c.block_number
                    AND v.verified_block_hash = c.block_hash
                    AND v.verified_generation = c.generation, false) AS evidence_matches,
           v.verified_at
    FROM cfg CROSS JOIN clock
    LEFT JOIN public.indexer_checkpoints AS c
        ON c.chain_id = cfg.chain_id AND c.contract = cfg.contract AND c.deployment_id = cfg.deployment_id
    LEFT JOIN public.indexer_stream_verifications AS v
        ON v.chain_id = c.chain_id AND v.contract = c.contract AND v.deployment_id = c.deployment_id
), authority AS (
    SELECT s.*, s.has_checkpoint AND NOT s.quarantined AS readable,
           COALESCE(s.has_checkpoint AND NOT s.quarantined AND s.bound_seconds IS NOT NULL
                    AND s.evidence_matches AND s.verified_at <= s.now_ts
                    AND EXTRACT(EPOCH FROM (s.now_ts - s.verified_at)) < s.bound_seconds, false) AS fresh
    FROM stream AS s
), basis AS (
    SELECT w.id AS worker_id, a.now_ts AS evaluated_at,
           CASE
               WHEN w.security_hold THEN 'HELD'
               WHEN p.id IS NULL AND a.fresh THEN 'ABSENT_AUTHORITATIVE'
               WHEN p.id IS NULL THEN 'ABSENT_UNVERIFIED'
               WHEN NOT a.readable THEN 'EVIDENCE_UNREADABLE'
               WHEN p.chain_version = 0 THEN 'NOT_FINALIZED'
               WHEN p.pending_action_id IS NOT NULL THEN 'PENDING'
               WHEN NOT COALESCE(a.fresh AND a.checkpoint_block >= p.block_number, false) THEN 'EVIDENCE_NOT_FRESH'
               WHEN NOT p.chain_active THEN 'FINALIZED_INACTIVE'
               ELSE 'FRESH_ACTIVE'
           END AS basis
    FROM public.workers AS w CROSS JOIN authority AS a
    LEFT JOIN public.provider_registrations AS p
        ON p.worker_id = w.id AND p.chain_id = a.chain_id AND p.contract = a.contract
       AND p.deployment_id = a.deployment_id
    WHERE w.id = ANY (CAST(:worker_ids AS uuid[])) AND cardinality(CAST(:worker_ids AS uuid[])) <= 101
)
SELECT worker_id, evaluated_at, basis,
       CASE basis
           WHEN 'FRESH_ACTIVE' THEN 'READY'
           WHEN 'HELD' THEN 'NOT_READY'
           WHEN 'ABSENT_AUTHORITATIVE' THEN 'NOT_READY'
           WHEN 'FINALIZED_INACTIVE' THEN 'NOT_READY'
           ELSE 'UNKNOWN'
       END AS state
FROM basis
"""


class Readiness(StrEnum):
    READY = "READY"
    NOT_READY = "NOT_READY"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class ReadinessPage:
    states: Mapping[UUID, Readiness]
    evaluated_at: datetime | None
    evaluated: frozenset[UUID] = frozenset()


def bound_micros(seconds: object) -> int | None:
    """The freshness bound as whole microseconds, or ``None`` when it is unusable (fail closed).

    Only an exact ``Decimal`` or ``int`` is accepted, never a ``bool`` or a binary double. A sub-microsecond part (at any
    number of digits), zero, a negative, NaN, infinity and a value above the ``timedelta`` limit are refused, as the quote
    store and the admission function resolve exactly at microseconds. The arithmetic is on integers, so the decimal
    context never rounds an input. The magnitude is checked first, so an extreme exponent or a very long coefficient
    never builds a huge integer.
    """
    if isinstance(seconds, bool) or not isinstance(seconds, Decimal | int):
        return None
    value = Decimal(seconds)
    if not value.is_finite() or value <= 0:
        return None
    if not -6 <= value.adjusted() <= _MAX_BOUND_ADJUSTED:
        return None  # below one microsecond, or far above the limit
    _, digits, exponent = value.as_tuple()
    assert isinstance(exponent, int)
    coefficient = "".join(map(str, digits))
    significant = coefficient.rstrip("0")
    shift = exponent + 6 + len(coefficient) - len(significant)  # seconds to microseconds
    if shift < 0:
        return None  # a sub-microsecond part
    micros = int(significant) * 10**shift
    if micros > _MAX_BOUND_MICROS:
        return None
    return micros


def _unknown(worker_ids: Sequence[UUID]) -> ReadinessPage:
    return ReadinessPage({worker: Readiness.UNKNOWN for worker in worker_ids}, None, frozenset())


class PostgresCatalogReadiness:
    def __init__(self, unit_of_work: PostgresUnitOfWork) -> None:
        require(isinstance(unit_of_work, PostgresUnitOfWork), "unit_of_work")
        self._unit = unit_of_work
        self._statement = text(READINESS_SQL)

    def read(
        self, deployment: DeploymentKey | None, bound_seconds: Decimal | int | None, worker_ids: Sequence[UUID]
    ) -> ReadinessPage:
        require(deployment is None or isinstance(deployment, DeploymentKey), "deployment")
        require(isinstance(worker_ids, Sequence) and not isinstance(worker_ids, str | bytes), "worker_ids")
        for worker in worker_ids:
            require(type(worker) is UUID, "worker_ids")
        distinct = tuple(dict.fromkeys(worker_ids))
        if not distinct:
            return ReadinessPage({}, None)
        micros = bound_micros(bound_seconds)
        if deployment is None or micros is None or len(distinct) > MAX_WORKERS:
            return _unknown(distinct)
        parameters: dict[str, Any] = {
            "chain_id": deployment.chain_id,
            "contract": deployment.contract,
            "deployment_id": deployment.deployment_id,
            "bound_seconds": Decimal(micros) / 1_000_000,
            "worker_ids": list(distinct),
        }

        def body(tx: Transaction) -> list[Any]:
            return list(tx.execute(self._statement, parameters).all())

        try:
            rows = self._unit.read(body)
        except DependencyUnavailable:
            return _unknown(distinct)
        except Exception as error:  # noqa: BLE001 - a release or ownership fault after the read is ancillary too
            logger.warning("catalog_readiness_unavailable", extra={"error_type": type(error).__name__})
            return _unknown(distinct)
        states = {worker: Readiness.UNKNOWN for worker in distinct}
        instants: set[datetime] = set()
        evaluated: set[UUID] = set()
        for row in rows:
            worker, state = row.worker_id, row.state
            if worker not in states or state not in (Readiness.READY, Readiness.NOT_READY, Readiness.UNKNOWN):
                continue
            if not isinstance(row.evaluated_at, datetime) or row.evaluated_at.tzinfo is None:
                continue
            states[worker] = Readiness(state)
            evaluated.add(worker)
            instants.add(row.evaluated_at)
        if len(instants) != 1:
            return _unknown(distinct)  # the one statement has one clock: anything else is not trusted
        return ReadinessPage(states, next(iter(instants)), frozenset(evaluated))
