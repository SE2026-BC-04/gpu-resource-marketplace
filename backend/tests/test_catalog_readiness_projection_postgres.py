"""D-CATALOG readiness projection: native proof of the proposed set-based statement (TV3, PROPOSED).

Design and semantics: ``docs/development/handoffs/phase3/TV3_D_CATALOG_READINESS_PROJECTION.md``. This module is the
test of that document. It proves the READINESS statement and two failure-isolation demonstrations on a disposable
PostgreSQL 16 cluster only (the shared ``db_safety`` guards apply; otherwise the DB tests are NOT_RUN with the shared
reason).

Binding disposition DEC-P3-DCATALOG-READINESS-FINAL-02: finalized inactive is NOT_READY only on fresh authoritative
evidence, any pending change is UNKNOWN unless an authoritative local hold already makes it NOT_READY, and failure
isolation is design B (a separate bounded read-only readiness session after the baseline read has released its
connection). Design A (SAVEPOINT) is a rejected alternative kept below only as a documented control.

TEST-ONLY schema. The real revisions are not applied and not changed. The tables below are copied from the real DDL
columns of 0020 (``indexer_checkpoints``), 0025 (``provider_registrations``, ``indexer_stream_verifications``) and the
columns of ``workers`` / ``gpu_listings`` that the statement reads. Foreign keys to tables that are not needed
(``chain_blocks``, ``chain_events``, ``chain_actions``, ``wallet_bindings``) and the owner-only triggers are left out, so
``verified_at`` is written by the fixture (the real trigger sets it from the database clock). The API privileges are
NOT invented: the fixture grants ``gpm_api_rw`` exactly what the migration modules declare in ``RUNTIME_GRANTS`` /
``PHASE1_API_GRANTS`` (read from the migration files at test time), then runs the statement as that role.

All numbers (bounds, ages, row counts) are explicit test inputs. None of them is a production parameter.

Not covered here (needs a TV2 artifact that is not on main, or a runtime): the real Listing reader ``_select()`` of
``origin/feat/tv2-phase3-final`` (the baseline statement below is a test stand-in), a real Indexer cycle and any
measurement of cadence or verification age (the measurement plan is in the document, NOT_RUN).
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from conftest import BACKEND_ROOT, REPOSITORY_ROOT, reset_schema
from db_safety import TestDatabase
from sqlalchemy import event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError

API = "gpm_api_rw"
CHAIN = 11155111
REGISTRY = b"\x66" * 20
DEPLOYMENT = b"\x22" * 32
OTHER_REGISTRY = b"\x67" * 20
STREAM = {"chain_id": CHAIN, "contract": REGISTRY, "deployment_id": DEPLOYMENT}
BOUND = 60.0  # TEST-ONLY numeric input. Not a production value.
T0 = datetime(2030, 1, 1, 12, 0, 0, tzinfo=UTC)  # frozen "now" for the exact boundary cases
DOC = REPOSITORY_ROOT / "docs" / "development" / "handoffs" / "phase3" / "TV3_D_CATALOG_READINESS_PROJECTION.md"

# --------------------------------------------------------------------------------------------------------------------
# The statement under proof. The document embeds this text byte-for-byte (test_document_embeds_the_tested_statement).
# One statement for a page of Workers. It reads: workers(id, security_hold), provider_registrations(...),
# indexer_checkpoints(...), indexer_stream_verifications(...). It takes no lock (no FOR UPDATE/SHARE, no advisory
# lock), calls no function of the database that is owner-only, and reads the clock once (``clock``).
# --------------------------------------------------------------------------------------------------------------------
READINESS_SQL = """\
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
FROM basis"""

CLOCK_LINE = "SELECT clock_timestamp() AS now_ts"
FROZEN_READINESS_SQL = READINESS_SQL.replace(CLOCK_LINE, "SELECT CAST(:test_now AS timestamptz) AS now_ts")

# Test stand-in of the baseline Listing page (the real one is TV2's ``_select()``). One statement, newest first.
BASELINE_SQL = (
    "SELECT l.id AS listing_id, l.worker_id, l.status FROM public.gpu_listings AS l"
    " JOIN public.workers AS w ON w.id = l.worker_id"
    " ORDER BY l.created_at DESC, l.id DESC LIMIT :limit"
)

# What the test role reads, per table (the statement text above and the grants must agree).
READ_COLUMNS = {
    "workers": {"id", "security_hold"},
    "provider_registrations": {
        "id",
        "worker_id",
        "chain_id",
        "contract",
        "deployment_id",
        "chain_version",
        "chain_active",
        "pending_action_id",
        "block_number",
    },
    "indexer_checkpoints": {
        "chain_id",
        "contract",
        "deployment_id",
        "block_number",
        "block_hash",
        "generation",
        "quarantine_reason",
    },
    "indexer_stream_verifications": {
        "chain_id",
        "contract",
        "deployment_id",
        "verified_block_number",
        "verified_block_hash",
        "verified_generation",
        "verified_at",
    },
}

# TEST-ONLY copy of the real columns (0020, 0025) with the unneeded foreign keys and owner triggers left out.
DDL = (
    (
        "CREATE TABLE public.workers (id uuid PRIMARY KEY, user_id uuid NOT NULL,"
        " security_hold boolean NOT NULL DEFAULT false)"
    ),
    (
        "CREATE TABLE public.gpu_listings (id uuid PRIMARY KEY, worker_id uuid NOT NULL REFERENCES public.workers (id),"
        " status varchar(16) NOT NULL DEFAULT 'ACTIVE', created_at timestamptz NOT NULL DEFAULT clock_timestamp())"
    ),
    """CREATE TABLE public.indexer_checkpoints (
    chain_id bigint NOT NULL, contract bytea NOT NULL, deployment_id bytea NOT NULL,
    deploy_block_number bigint NOT NULL, block_number bigint NOT NULL, block_hash bytea NOT NULL,
    generation bigint NOT NULL DEFAULT 0, quarantine_reason varchar(64),
    CONSTRAINT pk_indexer_checkpoints PRIMARY KEY (chain_id, contract, deployment_id),
    CONSTRAINT ck_indexer_checkpoints_position CHECK (deploy_block_number >= 0
        AND block_number >= deploy_block_number AND generation >= 0 AND octet_length(block_hash) = 32),
    CONSTRAINT ck_indexer_checkpoints_quarantine_reason CHECK (quarantine_reason ~ '^[A-Z][A-Z0-9_]{0,63}$'))""",
    """CREATE TABLE public.indexer_stream_verifications (
    chain_id bigint NOT NULL, contract bytea NOT NULL, deployment_id bytea NOT NULL,
    verified_block_number bigint NOT NULL, verified_block_hash bytea NOT NULL, verified_generation bigint NOT NULL,
    verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT pk_indexer_stream_verifications PRIMARY KEY (chain_id, contract, deployment_id),
    CONSTRAINT fk_indexer_stream_verifications_checkpoint FOREIGN KEY (chain_id, contract, deployment_id)
        REFERENCES public.indexer_checkpoints (chain_id, contract, deployment_id) ON DELETE RESTRICT,
    CONSTRAINT ck_indexer_stream_verifications_values CHECK (coalesce(verified_block_number >= 0
        AND octet_length(verified_block_hash) = 32 AND verified_generation >= 0, false)))""",
    """CREATE TABLE public.provider_registrations (
    id uuid NOT NULL, worker_id uuid NOT NULL, chain_id bigint NOT NULL, contract bytea NOT NULL,
    deployment_id bytea NOT NULL, provider_ref bytea NOT NULL, chain_version bigint NOT NULL DEFAULT 0,
    chain_active boolean NOT NULL DEFAULT false, wallet bytea, wallet_binding_id uuid, wallet_binding_version bigint,
    block_number bigint, tx_hash bytea, log_index bigint, version bigint NOT NULL DEFAULT 1,
    pending_action_id bytea, pending_kind varchar(10), pending_action_digest bytea, pending_expected_version bigint,
    pending_binding_id uuid, pending_binding_version bigint, pending_wallet bytea,
    CONSTRAINT pk_provider_registrations PRIMARY KEY (id),
    CONSTRAINT uq_provider_registrations_ref UNIQUE (chain_id, contract, deployment_id, provider_ref),
    CONSTRAINT uq_provider_registrations_worker UNIQUE (chain_id, contract, deployment_id, worker_id),
    CONSTRAINT fk_provider_registrations_worker FOREIGN KEY (worker_id) REFERENCES public.workers (id),
    CONSTRAINT ck_provider_registrations_projection CHECK (coalesce(chain_version >= 0 AND version >= 1
        AND (chain_version > 0 OR NOT chain_active)
        AND num_nonnulls(wallet, wallet_binding_id, wallet_binding_version, block_number, tx_hash, log_index)
            = CASE WHEN chain_version = 0 THEN 0 ELSE 6 END, false)),
    CONSTRAINT ck_provider_registrations_pending CHECK ((pending_action_id IS NULL) = (pending_kind IS NULL)))""",
)
TABLES = ("provider_registrations", "indexer_stream_verifications", "indexer_checkpoints", "gpu_listings", "workers")


# ------------------------------------------------------------------------------------------------ static (no database)
def _migration_module(revision: str):
    script = ScriptDirectory.from_config(Config(str(BACKEND_ROOT / "alembic.ini")))
    return script.get_revision(revision).module


def api_grants() -> list[tuple[str, tuple[str, ...] | None]]:
    """(table, columns) the API group holds per the migration files; ``None`` is a table-level SELECT."""
    found: list[tuple[str, tuple[str, ...] | None]] = []
    for revision in ("0020_chain_index_schema", "0025_provider_registrations"):
        for group, privilege, table, columns in _migration_module(revision).RUNTIME_GRANTS:
            if group == API and privilege == "SELECT" and table in READ_COLUMNS:
                found.append((table, tuple(columns)))
    for group, privilege, table, columns in _migration_module("0007_phase2b_r2_grants").PHASE1_API_GRANTS:
        if group == API and privilege == "SELECT" and table in ("workers", "gpu_listings"):
            found.append((table, None if columns is None else tuple(columns)))
    return found


def test_statement_reads_only_columns_the_api_group_is_granted_by_the_migration_files() -> None:
    """Static ACL proof: every column the statement reads is covered by a SELECT grant of ``gpm_api_rw`` that the
    migration modules declare. No new grant is needed; nothing here is a runtime privilege check (see the DB test)."""
    granted: dict[str, set[str] | None] = {}
    for table, columns in api_grants():
        if columns is None:
            granted[table] = None
        elif granted.get(table, set()) is not None:
            granted[table] = (granted.get(table) or set()) | set(columns)
    for table, needed in READ_COLUMNS.items():
        assert table in granted, f"no API SELECT grant found for {table}"
        assert granted[table] is None or needed <= granted[table], (table, needed - (granted[table] or set()))


def test_statement_has_no_lock_clause_no_owner_function_and_one_clock_read() -> None:
    lowered = READINESS_SQL.lower()
    for forbidden in ("for update", "for share", "for key share", "for no key update", "pg_advisory", "skip locked"):
        assert forbidden not in lowered
    assert "fn_registry_freshness_bound" not in lowered and "read_current" not in lowered
    assert lowered.count("clock_timestamp()") == 1 and READINESS_SQL.count(CLOCK_LINE) == 1
    assert "make_interval" not in lowered  # an oversized bound must not be able to raise inside the statement
    assert set(re.findall(r"public\.(\w+)", READINESS_SQL)) == set(READ_COLUMNS) | set()


def test_document_embeds_the_tested_statement() -> None:
    body = DOC.read_text(encoding="utf-8").replace("\r\n", "\n")
    match = re.search(r"<!-- READINESS_SQL:BEGIN -->\n```sql\n(.*?)\n```\n<!-- READINESS_SQL:END -->", body, re.DOTALL)
    assert match is not None, "the document must embed the statement between the READINESS_SQL markers"
    assert match.group(1) == READINESS_SQL


# ------------------------------------------------------------------------- shared bound: exact conversion (no database)
MAX_BOUND_MICROS = timedelta.max // timedelta(
    microseconds=1
)  # representability limit of the Python consumer, not policy


def bound_micros(value: object) -> int | None:
    """Reference conversion of ``registry_stream_evidence_max_age_seconds`` to whole microseconds, or None (fail closed).

    One exact unit for every consumer: ``timedelta`` (quote store), ``interval`` (owner-only admission function) and the
    catalog statement all resolve to whole microseconds. Rejected: bool, non-numbers, NaN/infinity, zero, negative,
    a value with a sub-microsecond part (two consumers would round differently) and an unrepresentable one.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    micros = (Decimal(repr(value)) if isinstance(value, float) else Decimal(value)) * 1_000_000
    if micros != micros.to_integral_value() or micros <= 0 or micros > MAX_BOUND_MICROS:
        return None
    return int(micros)


def agreed_bound_micros(*configured: object) -> int | None:
    """Equality across catalog, quote and admission: one common valid value, otherwise None (fail closed)."""
    converted = {bound_micros(value) for value in configured}
    return converted.pop() if len(converted) == 1 and None not in converted else None


@pytest.mark.parametrize(
    ("value", "micros"),
    [
        (60.0, 60_000_000),
        (60, 60_000_000),
        (0.1, 100_000),
        (1e-6, 1),
        (59.999999, 59_999_999),
        (1234567890.123457, 1_234_567_890_123_457),
        (86400.0, 86_400_000_000),
    ],
)
def test_conversion_of_float_seconds_to_whole_microseconds_is_exact(value: object, micros: int) -> None:
    assert bound_micros(value) == micros
    assert timedelta(microseconds=micros) == timedelta(seconds=value)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "value",
    [None, True, False, "60", b"60", Decimal(60), 0, 0.0, -1.0, -1, math.nan, math.inf, -math.inf, 1e-7, 1.5e-6, 1e300],
    ids=lambda v: repr(v),
)
def test_conversion_rejects_invalid_nonfinite_bool_sub_microsecond_and_oversized(value: object) -> None:
    assert bound_micros(value) is None


def test_the_largest_representable_bound_converts_and_one_microsecond_more_does_not() -> None:
    assert bound_micros(timedelta.max.total_seconds()) is None  # the float rounds past the exact maximum
    largest = MAX_BOUND_MICROS - MAX_BOUND_MICROS % 1_000_000
    assert bound_micros(largest // 1_000_000) == largest
    assert bound_micros(largest // 1_000_000 + 1_000_000) is None
    with pytest.raises(OverflowError):
        timedelta(seconds=1e300)


def test_mismatched_or_invalid_consumers_fail_closed() -> None:
    assert agreed_bound_micros(60.0, 60, 60.000000) == 60_000_000
    assert agreed_bound_micros(60.0, 60.000001, 60.0) is None  # one microsecond apart
    assert agreed_bound_micros(60.0, None, 60.0) is None  # a consumer without a value
    assert agreed_bound_micros(60.0, math.nan, 60.0) is None
    assert agreed_bound_micros(True, True, True) is None
    assert agreed_bound_micros() is None


# ------------------------------------------------------------------------------------------------------- db fixtures
@pytest.fixture(scope="module")
def readiness_db(db_engine: Engine, test_database: TestDatabase, cluster_roles: None) -> Iterator[Engine]:
    reset_schema(db_engine, test_database)
    with db_engine.begin() as connection:
        for statement in DDL:
            connection.execute(text(statement))
        connection.execute(text(f"GRANT USAGE ON SCHEMA public TO {API}"))  # real: 0002 GRANT USAGE ON SCHEMA public
        for table, columns in api_grants():
            target = f"({', '.join(columns)})" if columns is not None else ""
            connection.execute(text(f"GRANT SELECT {target} ON public.{table} TO {API}"))
    try:
        yield db_engine
    finally:
        reset_schema(db_engine, test_database)


@pytest.fixture
def db(readiness_db: Engine) -> Iterator[Engine]:
    yield readiness_db
    with readiness_db.begin() as connection:
        connection.execute(text(f"TRUNCATE {', '.join('public.' + t for t in TABLES)} CASCADE"))


@dataclass
class Scene:
    """Owner-side fixture writer. Everything is committed by the caller's connection."""

    connection: Connection
    hash_: bytes = b"\xaa" * 32

    def _run(self, statement: object, params: dict[str, object] | None = None) -> object:
        self.connection.execute(text("RESET ROLE"))  # fixture writes are the owner's, never the API group's
        return self.connection.execute(statement, params)

    def worker(self, *, hold: bool = False) -> UUID:
        worker_id = uuid4()
        self._run(
            text("INSERT INTO public.workers (id, user_id, security_hold) VALUES (:i, :u, :h)"),
            {"i": worker_id, "u": uuid4(), "h": hold},
        )
        return worker_id

    def listing(self, worker_id: UUID, *, age_seconds: int = 0) -> UUID:
        listing_id = uuid4()
        self._run(
            text(
                "INSERT INTO public.gpu_listings (id, worker_id, created_at)"
                " VALUES (:i, :w, clock_timestamp() - make_interval(secs => :age))"
            ),
            {"i": listing_id, "w": worker_id, "age": age_seconds},
        )
        return listing_id

    def stream(
        self,
        *,
        contract: bytes = REGISTRY,
        block: int = 100,
        generation: int = 0,
        quarantine: str | None = None,
        verified: tuple[int, bytes, int] | None = None,
        verified_at: datetime | None = None,
    ) -> None:
        """One checkpoint and, unless ``verified`` is ``False``-like, its evidence. ``verified_at`` None = now()."""
        self._run(
            text(
                "INSERT INTO public.indexer_checkpoints (chain_id, contract, deployment_id, deploy_block_number,"
                " block_number, block_hash, generation, quarantine_reason)"
                " VALUES (:c, :k, :d, 1, :b, :h, :g, :q)"
            ),
            {"c": CHAIN, "k": contract, "d": DEPLOYMENT, "b": block, "h": self.hash_, "g": generation, "q": quarantine},
        )
        number, block_hash, gen = verified if verified is not None else (block, self.hash_, generation)
        self._run(
            text(
                "INSERT INTO public.indexer_stream_verifications (chain_id, contract, deployment_id,"
                " verified_block_number, verified_block_hash, verified_generation, verified_at)"
                " VALUES (:c, :k, :d, :n, :h, :g, COALESCE(:at, clock_timestamp()))"
            ),
            {"c": CHAIN, "k": contract, "d": DEPLOYMENT, "n": number, "h": block_hash, "g": gen, "at": verified_at},
        )

    def set_evidence(self, **values: object) -> None:
        sets = ", ".join(f"{name} = :{name}" for name in values)
        self._run(
            text(f"UPDATE public.indexer_stream_verifications SET {sets} WHERE contract = :k"),
            {**values, "k": REGISTRY},
        )

    def set_checkpoint(self, **values: object) -> None:
        sets = ", ".join(f"{name} = :{name}" for name in values)
        self._run(text(f"UPDATE public.indexer_checkpoints SET {sets} WHERE contract = :k"), {**values, "k": REGISTRY})

    def registration(
        self,
        worker_id: UUID,
        *,
        contract: bytes = REGISTRY,
        version: int = 1,
        active: bool = True,
        block: int = 50,
        pending: bool = False,
    ) -> None:
        finalized = version >= 1
        self._run(
            text(
                "INSERT INTO public.provider_registrations (id, worker_id, chain_id, contract, deployment_id,"
                " provider_ref, chain_version, chain_active, wallet, wallet_binding_id, wallet_binding_version,"
                " block_number, tx_hash, log_index, pending_action_id, pending_kind)"
                " VALUES (:i, :w, :c, :k, :d, :r, :v, :a, :wa, :wb, :wv, :bn, :tx, :li, :pa, :pk)"
            ),
            {
                "i": uuid4(),
                "w": worker_id,
                "c": CHAIN,
                "k": contract,
                "d": DEPLOYMENT,
                "r": uuid4().bytes * 2,
                "v": version,
                "a": active and finalized,
                "wa": b"\x44" * 20 if finalized else None,
                "wb": uuid4() if finalized else None,
                "wv": 1 if finalized else None,
                "bn": block if finalized else None,
                "tx": b"\x01" * 32 if finalized else None,
                "li": 0 if finalized else None,
                "pa": b"\x09" * 32 if pending else None,
                "pk": "UPDATE" if pending else None,
            },
        )


def as_api(connection: Connection) -> Connection:
    """The statement always runs as the API group on the owner connection (the 0020/0025 tests do the same)."""
    connection.execute(text(f"SET LOCAL ROLE {API}"))
    return connection


def exact_bound(bound: object) -> object:
    """Bind a float bound as its exact shortest decimal, never as a binary double: ``CAST(double AS numeric)`` keeps
    only 15 significant digits and would move the boundary (see test_a_double_bound_is_lossy_...). Non-floats pass
    through untouched so that the statement's own totality can be proved for them."""
    return Decimal(repr(bound)) if isinstance(bound, float) else bound


def readiness_rows(
    connection: Connection,
    worker_ids: list[UUID],
    *,
    bound: object = BOUND,
    now: datetime | None = None,
    stream: dict[str, object] | None = None,
) -> list[object]:
    """Run the proposed statement once. ``now`` swaps the single clock read for a frozen instant (test-only)."""
    as_api(connection)
    params: dict[str, object] = {
        **(stream or STREAM),
        "bound_seconds": exact_bound(bound),
        "worker_ids": [str(w) for w in worker_ids],
    }
    if now is not None:
        params["test_now"] = now
    statement = FROZEN_READINESS_SQL if now is not None else READINESS_SQL
    rows = connection.execute(text(statement), params).all()
    assert len({row.evaluated_at for row in rows}) <= 1  # one clock instant for the whole page
    return rows


def readiness(
    connection: Connection,
    worker_ids: list[UUID],
    *,
    bound: object = BOUND,
    now: datetime | None = None,
    stream: dict[str, object] | None = None,
) -> dict[UUID, tuple[str, str]]:
    rows = readiness_rows(connection, worker_ids, bound=bound, now=now, stream=stream)
    return {row.worker_id: (row.state, row.basis) for row in rows}


@contextmanager
def api_tx(engine: Engine) -> Iterator[tuple[Connection, Scene]]:
    """One owner transaction that is rolled back; the fixture rows and the statement share it."""
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection, Scene(connection)
        finally:
            transaction.rollback()


def ready_scene(scene: Scene, **stream: object) -> UUID:
    worker = scene.worker()
    scene.stream(**stream)  # type: ignore[arg-type]
    scene.registration(worker)
    return worker


# ---------------------------------------------------------------------------------------------- state mapping + bound
def test_ready_only_for_fresh_finalized_active_non_quarantined_matching_evidence(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        worker = ready_scene(scene)
        as_api(connection)
        assert readiness(connection, [worker]) == {worker: ("READY", "FRESH_ACTIVE")}


@pytest.mark.parametrize(
    ("label", "age", "expected"),
    [
        ("just below the bound", BOUND - 1e-6, ("READY", "FRESH_ACTIVE")),
        ("age zero", 0.0, ("READY", "FRESH_ACTIVE")),
        ("exactly at the bound (strict <)", BOUND, ("UNKNOWN", "EVIDENCE_NOT_FRESH")),
        ("just above the bound", BOUND + 1e-6, ("UNKNOWN", "EVIDENCE_NOT_FRESH")),
        ("verified_at in the future", -1e-6, ("UNKNOWN", "EVIDENCE_NOT_FRESH")),
        ("far in the future", -3600.0, ("UNKNOWN", "EVIDENCE_NOT_FRESH")),
    ],
)
def test_boundary_below_at_above_and_future_on_a_frozen_clock(
    db: Engine, label: str, age: float, expected: tuple[str, str]
) -> None:
    with api_tx(db) as (connection, scene):
        worker = ready_scene(scene, verified_at=T0 - timedelta(seconds=age))
        as_api(connection)
        assert readiness(connection, [worker], now=T0) == {worker: expected}, label


def test_the_unfrozen_statement_uses_the_database_clock_for_age(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        fresh = ready_scene(scene)
        other = scene.worker()
        scene.registration(other, contract=OTHER_REGISTRY)  # different stream: no row in the pinned one
        scene.set_evidence(verified_at=datetime.now(UTC) - timedelta(seconds=BOUND * 10))
        stale = scene.worker()
        scene.registration(stale)
        as_api(connection)
        assert readiness(connection, [fresh, stale])[fresh] == ("UNKNOWN", "EVIDENCE_NOT_FRESH")
        scene.set_evidence(verified_at=datetime.now(UTC) + timedelta(hours=1))
        assert readiness(connection, [fresh])[fresh] == ("UNKNOWN", "EVIDENCE_NOT_FRESH")
        scene.set_evidence(verified_at=datetime.now(UTC) - timedelta(seconds=1))
        assert readiness(connection, [fresh])[fresh] == ("READY", "FRESH_ACTIVE")


@pytest.mark.parametrize(
    "bound",
    [None, 0, 0.0, -1.0, math.nan, math.inf, -math.inf],
    ids=["none", "zero-int", "zero", "negative", "nan", "inf", "-inf"],
)
def test_missing_or_invalid_bound_is_never_ready_and_never_authoritative_absence(db: Engine, bound: object) -> None:
    with api_tx(db) as (connection, scene):
        registered = ready_scene(scene)
        absent = scene.worker()
        as_api(connection)
        result = readiness(connection, [registered, absent], bound=bound)
        assert result[registered] == ("UNKNOWN", "EVIDENCE_NOT_FRESH")
        assert result[absent] == ("UNKNOWN", "ABSENT_UNVERIFIED")


def test_oversized_but_finite_bound_cannot_raise_inside_the_statement(db: Engine) -> None:
    """No ceiling is invented here. The statement stays total for any finite positive double; a ceiling is a
    configuration-validation matter (PENDING_PARAMS), which the document lists for TV1/TV2."""
    with api_tx(db) as (connection, scene):
        worker = ready_scene(scene, verified_at=T0 - timedelta(days=3650))
        as_api(connection)
        assert readiness(connection, [worker], bound=1e300, now=T0)[worker][0] == "READY"
        assert readiness(connection, [worker], bound=1e-300, now=T0)[worker][0] == "UNKNOWN"


def test_a_double_bound_is_lossy_so_the_statement_binds_exact_decimal_seconds(db: Engine) -> None:
    """``CAST(double AS numeric)`` keeps 15 significant digits, so a 16-digit microsecond bound moves by up to a
    microsecond at the boundary. The statement therefore takes ``numeric`` and the caller binds the exact decimal."""
    value = 1234567890.123457
    with api_tx(db) as (connection, scene):
        lossy = connection.execute(
            text("SELECT CAST(CAST(CAST(:v AS double precision) AS numeric) AS text)"), {"v": value}
        )
        assert lossy.scalar_one() != repr(value)  # the double path is not exact
        age = timedelta(microseconds=bound_micros(value))  # type: ignore[arg-type]
        worker = ready_scene(scene, verified_at=T0 - age)
        as_api(connection)
        assert readiness(connection, [worker], bound=value, now=T0)[worker] == NOT_FRESH  # age == bound: strict <
        connection.execute(text("RESET ROLE"))
        scene.set_evidence(verified_at=T0 - age + timedelta(microseconds=1))
        as_api(connection)
        assert readiness(connection, [worker], bound=value, now=T0)[worker][0] == "READY"  # one microsecond younger


def test_microsecond_bounds_agree_between_python_timedelta_and_database_interval(db: Engine) -> None:
    with api_tx(db) as (connection, _scene):
        for value in (60.0, 0.1, 1e-6, 59.999999, 1234567890.123457, 86400.0):
            micros = bound_micros(value)
            assert micros is not None
            epoch_micros = connection.execute(
                text(
                    "SELECT CAST(EXTRACT(EPOCH FROM (CAST(:m AS bigint) * interval '1 microsecond')) * 1000000 AS bigint)"
                ),
                {"m": micros},
            ).scalar_one()
            assert epoch_micros == micros == timedelta(seconds=value) // timedelta(microseconds=1)


def test_oversized_bound_is_unsafe_in_interval_arithmetic_but_total_in_the_statement(db: Engine) -> None:
    """Why the statement avoids ``make_interval``: an oversized double silently wraps to a NEGATIVE interval (which
    would make every age look fresh or never fresh by accident) and, used in timestamp arithmetic, raises."""
    with api_tx(db) as (connection, scene):
        worker = ready_scene(scene)
        wrapped = connection.execute(text("SELECT make_interval(secs => 1e300) < interval '0'")).scalar_one()
        assert wrapped is True
        with pytest.raises(DBAPIError), connection.begin_nested():
            connection.execute(text("SELECT now() - make_interval(secs => 1e300)"))
        as_api(connection)
        assert readiness(connection, [worker], bound=1e300)[worker][0] == "READY"  # total, but Python rejects it first
        assert bound_micros(1e300) is None


def test_non_numeric_bound_is_a_statement_error_that_the_isolation_designs_must_absorb(db: Engine) -> None:
    """A bool/str bound is rejected by the Python guard before the statement (as ``read_current`` does). If it ever
    reached the database it is a SQL error, which is exactly the ancillary fault of the isolation tests."""
    with api_tx(db) as (connection, scene):
        worker = ready_scene(scene)
        as_api(connection)
        with pytest.raises(DBAPIError):
            readiness(connection, [worker], bound="not-a-number")


def test_held_worker_is_never_ready_and_the_basis_is_not_a_public_field(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        scene.stream()
        held = scene.worker(hold=True)
        scene.registration(held)
        held_unregistered = scene.worker(hold=True)
        as_api(connection)
        result = readiness(connection, [held, held_unregistered])
        assert result[held] == ("NOT_READY", "HELD") and result[held_unregistered] == ("NOT_READY", "HELD")
        scene.set_evidence(verified_at=T0 - timedelta(days=1))  # stale evidence does not change a hold
        assert readiness(connection, [held], now=T0)[held][0] == "NOT_READY"


def test_finalized_inactive_is_not_ready_and_quarantine_makes_it_unknown(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        scene.stream()
        inactive = scene.worker()
        scene.registration(inactive, active=False)
        as_api(connection)
        assert readiness(connection, [inactive])[inactive] == ("NOT_READY", "FINALIZED_INACTIVE")
        connection.execute(text("RESET ROLE"))
        scene.set_checkpoint(quarantine_reason="FINALIZED_REORG")
        as_api(connection)
        assert readiness(connection, [inactive])[inactive] == ("UNKNOWN", "EVIDENCE_UNREADABLE")


def test_authoritative_absence_needs_fresh_non_quarantined_pinned_stream_evidence(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        scene.stream()
        absent = scene.worker()
        elsewhere = scene.worker()  # registered only on another registry: absent from the pinned one
        scene.registration(elsewhere, contract=OTHER_REGISTRY)
        as_api(connection)
        assert readiness(connection, [absent, elsewhere]) == {
            absent: ("NOT_READY", "ABSENT_AUTHORITATIVE"),
            elsewhere: ("NOT_READY", "ABSENT_AUTHORITATIVE"),
        }
        assert readiness(connection, [absent], now=T0 + timedelta(days=1))[absent] == ("UNKNOWN", "ABSENT_UNVERIFIED")
        connection.execute(text("RESET ROLE"))
        scene.set_checkpoint(quarantine_reason="FINALIZED_REORG")
        as_api(connection)
        assert readiness(connection, [absent])[absent] == ("UNKNOWN", "ABSENT_UNVERIFIED")


def test_missing_stream_or_identity_is_unknown_not_absent(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        worker = scene.worker()
        as_api(connection)
        assert readiness(connection, [worker])[worker] == ("UNKNOWN", "ABSENT_UNVERIFIED")  # no checkpoint at all
        scene.stream()
        assert readiness(connection, [worker], stream={**STREAM, "contract": OTHER_REGISTRY})[worker][0] == "UNKNOWN"
        null_identity = {"chain_id": None, "contract": None, "deployment_id": None}
        assert readiness(connection, [worker], stream=null_identity)[worker] == ("UNKNOWN", "ABSENT_UNVERIFIED")
        assert readiness(connection, [worker])[worker][0] == "NOT_READY"  # the pinned identity does answer


def test_pending_unfinalized_and_unregistered_never_ready(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        scene.stream()
        pending = scene.worker()
        scene.registration(pending, pending=True)
        unfinalized = scene.worker()
        scene.registration(unfinalized, version=0, pending=True)
        as_api(connection)
        result = readiness(connection, [pending, unfinalized])
        assert result[pending] == ("UNKNOWN", "PENDING")
        assert result[unfinalized] == ("UNKNOWN", "NOT_FINALIZED")


def test_registration_finalized_after_the_verified_checkpoint_is_not_ready(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        worker = scene.worker()
        scene.stream(block=100)
        scene.registration(worker, block=101)  # the event block is past the checkpoint head the evidence covers
        as_api(connection)
        assert readiness(connection, [worker])[worker] == ("UNKNOWN", "EVIDENCE_NOT_FRESH")


@pytest.mark.parametrize(
    "drift",
    [
        (99, b"\xaa" * 32, 0),  # evidence for an older block
        (100, b"\xbb" * 32, 0),  # same height, other hash
        (100, b"\xaa" * 32, 1),  # other generation
    ],
    ids=["block", "hash", "generation"],
)
def test_checkpoint_hash_or_generation_drift_is_unknown_until_observed_again(
    db: Engine, drift: tuple[int, bytes, int]
) -> None:
    with api_tx(db) as (connection, scene):
        worker = ready_scene(scene, verified=drift)
        as_api(connection)
        assert readiness(connection, [worker])[worker] == ("UNKNOWN", "EVIDENCE_NOT_FRESH")
        connection.execute(text("RESET ROLE"))
        scene.set_evidence(verified_block_number=100, verified_block_hash=b"\xaa" * 32, verified_generation=0)
        as_api(connection)
        assert readiness(connection, [worker])[worker][0] == "READY"


def test_stalled_indexer_and_backlog_age_out_and_only_a_new_observation_renews(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        worker = ready_scene(scene, verified_at=T0)
        as_api(connection)
        assert readiness(connection, [worker], now=T0 + timedelta(seconds=BOUND - 1))[worker][0] == "READY"
        assert readiness(connection, [worker], now=T0 + timedelta(seconds=BOUND))[worker][0] == "UNKNOWN"  # stall
        connection.execute(text("RESET ROLE"))
        # backlog: the checkpoint advanced but the Indexer has not observed it (no heartbeat renews evidence)
        scene.set_checkpoint(block_number=120, block_hash=b"\xcc" * 32)
        scene.set_evidence(verified_at=T0 + timedelta(seconds=BOUND))
        as_api(connection)
        assert readiness(connection, [worker], now=T0 + timedelta(seconds=BOUND))[worker][0] == "UNKNOWN"
        connection.execute(text("RESET ROLE"))
        scene.set_evidence(verified_block_number=120, verified_block_hash=b"\xcc" * 32)  # observe
        as_api(connection)
        assert readiness(connection, [worker], now=T0 + timedelta(seconds=BOUND))[worker][0] == "READY"


def test_ready_is_a_display_snapshot_and_a_later_statement_can_disagree(db: Engine) -> None:
    """UI-to-commit staleness: READY at ``evaluated_at`` is not a reservation. A hold or a stale evidence after it
    changes the next answer, so a commit-time check must repeat the checks under its own locks."""
    with db.begin() as connection:
        scene = Scene(connection)
        worker = ready_scene(scene)
    with db.connect() as connection:
        with connection.begin():
            as_api(connection)
            first = connection.execute(
                text(READINESS_SQL), {**STREAM, "bound_seconds": exact_bound(BOUND), "worker_ids": [str(worker)]}
            ).one()
        assert first.state == "READY"
    with db.begin() as connection:
        connection.execute(text("UPDATE public.workers SET security_hold = true WHERE id = :w"), {"w": worker})
    with db.connect() as connection, connection.begin():
        as_api(connection)
        second = connection.execute(
            text(READINESS_SQL), {**STREAM, "bound_seconds": exact_bound(BOUND), "worker_ids": [str(worker)]}
        ).one()
    assert (second.state, second.basis) == ("NOT_READY", "HELD") and second.evaluated_at > first.evaluated_at


# ---------------------------------------------------- DEC-P3-DCATALOG-READINESS-FINAL-02 section 1: mapping additions
INACTIVE_NOT_READY = ("NOT_READY", "FINALIZED_INACTIVE")
NOT_FRESH = ("UNKNOWN", "EVIDENCE_NOT_FRESH")


@pytest.mark.parametrize(
    ("label", "age", "expected"),
    [
        ("age zero", 0.0, INACTIVE_NOT_READY),
        ("just below the bound", BOUND - 1e-6, INACTIVE_NOT_READY),
        ("exactly at the bound (strict <)", BOUND, NOT_FRESH),
        ("just above the bound", BOUND + 1e-6, NOT_FRESH),
        ("stale: observed inactive a day ago", 86400.0, NOT_FRESH),
        ("verified_at in the future", -1e-6, NOT_FRESH),
    ],
)
def test_finalized_inactive_is_not_ready_only_on_fresh_evidence_with_the_exact_bound(
    db: Engine, label: str, age: float, expected: tuple[str, str]
) -> None:
    with api_tx(db) as (connection, scene):
        scene.stream(verified_at=T0 - timedelta(seconds=age))
        inactive = scene.worker()
        scene.registration(inactive, active=False)
        as_api(connection)
        assert readiness(connection, [inactive], now=T0) == {inactive: expected}, label


def test_inactive_turns_unknown_as_the_same_evidence_ages_past_the_bound(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        scene.stream(verified_at=T0)
        inactive = scene.worker()
        scene.registration(inactive, active=False)
        as_api(connection)
        assert readiness(connection, [inactive], now=T0 + timedelta(seconds=1))[inactive] == INACTIVE_NOT_READY
        assert readiness(connection, [inactive], now=T0 + timedelta(seconds=BOUND))[inactive] == NOT_FRESH


@pytest.mark.parametrize(
    "drift",
    [(99, b"\xaa" * 32, 0), (100, b"\xbb" * 32, 0), (100, b"\xaa" * 32, 1)],
    ids=["block", "hash", "generation"],
)
def test_inactive_with_checkpoint_hash_or_generation_mismatch_is_unknown(
    db: Engine, drift: tuple[int, bytes, int]
) -> None:
    with api_tx(db) as (connection, scene):
        scene.stream(verified=drift)
        inactive = scene.worker()
        scene.registration(inactive, active=False)
        absent = scene.worker()
        as_api(connection)
        assert readiness(connection, [inactive, absent]) == {
            inactive: NOT_FRESH,
            absent: ("UNKNOWN", "ABSENT_UNVERIFIED"),
        }


def test_inactive_and_active_registered_beyond_the_checkpoint_are_unknown_and_the_equal_block_is_accepted(
    db: Engine,
) -> None:
    with api_tx(db) as (connection, scene):
        scene.stream(block=100)
        newer_inactive, newer_active, equal_inactive, equal_active = (scene.worker() for _ in range(4))
        scene.registration(newer_inactive, active=False, block=101)
        scene.registration(newer_active, block=101)
        scene.registration(equal_inactive, active=False, block=100)
        scene.registration(equal_active, block=100)
        as_api(connection)
        assert readiness(connection, [newer_inactive, newer_active, equal_inactive, equal_active]) == {
            newer_inactive: NOT_FRESH,
            newer_active: NOT_FRESH,
            equal_inactive: INACTIVE_NOT_READY,
            equal_active: ("READY", "FRESH_ACTIVE"),
        }


def test_missing_evidence_row_or_invalid_bound_makes_inactive_absent_and_active_unknown(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        scene.stream()
        inactive, active, absent = scene.worker(), scene.worker(), scene.worker()
        scene.registration(inactive, active=False)
        scene.registration(active)
        as_api(connection)
        for bound in (None, math.nan, math.inf, 0.0, -1.0):
            assert readiness(connection, [inactive, active, absent], bound=bound) == {
                inactive: NOT_FRESH,
                active: NOT_FRESH,
                absent: ("UNKNOWN", "ABSENT_UNVERIFIED"),
            }
        connection.execute(text("RESET ROLE"))
        connection.execute(text("DELETE FROM public.indexer_stream_verifications"))  # the Indexer never observed it
        as_api(connection)
        assert readiness(connection, [inactive, active, absent]) == {
            inactive: NOT_FRESH,
            active: NOT_FRESH,
            absent: ("UNKNOWN", "ABSENT_UNVERIFIED"),
        }


def test_any_pending_change_is_unknown_including_reactivation_and_deactivation(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        scene.stream()
        reactivating, deactivating, activating = scene.worker(), scene.worker(), scene.worker()
        scene.registration(reactivating, active=False, pending=True)  # finalized inactive, reactivation in flight
        scene.registration(deactivating, pending=True)  # finalized active, deactivation or change in flight
        scene.registration(activating, version=0, pending=True)  # first activation in flight
        as_api(connection)
        expected = {
            reactivating: ("UNKNOWN", "PENDING"),
            deactivating: ("UNKNOWN", "PENDING"),
            activating: ("UNKNOWN", "NOT_FINALIZED"),
        }
        assert readiness(connection, [reactivating, deactivating, activating]) == expected
        # stale evidence changes nothing: pending is UNKNOWN whatever the chain freshness
        stale = readiness(connection, [reactivating, deactivating, activating], now=T0 + timedelta(days=1))
        assert {state for state, _ in stale.values()} == {"UNKNOWN"}


def test_a_local_hold_is_not_ready_regardless_of_pending_staleness_drift_quarantine_or_missing_stream(
    db: Engine,
) -> None:
    with api_tx(db) as (connection, scene):
        held_reactivating = scene.worker(hold=True)
        held_unregistered = scene.worker(hold=True)
        held_newer = scene.worker(hold=True)
        released_pending = scene.worker()
        as_api(connection)
        everyone = [held_reactivating, held_unregistered, held_newer, released_pending]
        connection.execute(text("RESET ROLE"))
        # no stream at all: the hold already establishes NOT_READY, the unheld pending Worker has no registration
        as_api(connection)
        result = readiness(connection, everyone)
        assert {w: result[w][0] for w in everyone} == {
            held_reactivating: "NOT_READY",
            held_unregistered: "NOT_READY",
            held_newer: "NOT_READY",
            released_pending: "UNKNOWN",
        }
        connection.execute(text("RESET ROLE"))
        scene.stream(
            block=100, verified_at=T0 - timedelta(days=30), verified=(90, b"\xbb" * 32, 3)
        )  # stale AND drifted
        scene.set_checkpoint(quarantine_reason="FINALIZED_REORG")
        scene.registration(held_reactivating, active=False, pending=True)
        scene.registration(held_newer, block=500)
        scene.registration(released_pending, pending=True)
        as_api(connection)
        result = readiness(connection, everyone, now=T0)
        assert {w: result[w] for w in everyone} == {
            held_reactivating: ("NOT_READY", "HELD"),
            held_unregistered: ("NOT_READY", "HELD"),
            held_newer: ("NOT_READY", "HELD"),
            released_pending: ("UNKNOWN", "EVIDENCE_UNREADABLE"),
        }


def test_unreadable_hold_capability_is_an_error_that_isolation_maps_to_unknown(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        worker = ready_scene(scene)
        connection.execute(text(f"REVOKE SELECT ON public.workers FROM {API}"))
        connection.execute(text(f"GRANT SELECT (id) ON public.workers TO {API}"))
        as_api(connection)
        with pytest.raises(DBAPIError) as raised:
            readiness(connection, [worker])
        assert getattr(raised.value.orig, "sqlstate", None) == "42501"  # never NOT_READY, never READY


def test_only_a_fresh_authoritative_active_registration_without_pending_or_hold_is_ready(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        scene.stream(verified_at=T0)
        ready, held, pending, inactive, absent = (scene.worker(hold=i == 1) for i in range(5))
        for worker in (ready, held, pending):
            scene.registration(worker, pending=worker == pending)
        scene.registration(inactive, active=False)
        as_api(connection)
        result = readiness(connection, [ready, held, pending, inactive, absent], now=T0)
        assert [w for w, (state, _) in result.items() if state == "READY"] == [ready]
        assert result[absent] == ("NOT_READY", "ABSENT_AUTHORITATIVE")  # fresh authoritative absence


# ----------------------------------------------------------------------------------- statement count, locks, ACL, plan
def test_one_statement_for_a_page_of_n_and_the_page_cap(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        scene.stream()
        workers = [scene.worker() for _ in range(101)]
        for worker in workers[:50]:
            scene.registration(worker)
        as_api(connection)
        issued: list[str] = []
        event.listen(connection, "before_cursor_execute", lambda *args: issued.append(args[2]))
        result = readiness(connection, workers)
        ours = [s for s in issued if "AS now_ts" in s]
        assert len(ours) == 1 and len(result) == 101  # N+1 would show up as more than one such statement
        assert sum(1 for v in result.values() if v[0] == "READY") == 50
        assert readiness(connection, workers + [uuid4()]) == {}  # 102 ids: no rows, so the caller maps all to UNKNOWN


def test_the_statement_takes_no_advisory_row_or_stream_lock(db: Engine) -> None:
    with db.begin() as connection:
        worker = ready_scene(Scene(connection))
    with db.connect() as connection, connection.begin():  # a fresh transaction: only the statement's own locks
        readiness(connection, [worker])
        held = connection.execute(
            text("SELECT locktype, mode FROM pg_locks WHERE pid = pg_backend_pid() AND locktype <> 'virtualxid'")
        ).all()
        assert held and {row.locktype for row in held} == {"relation"}
        assert {row.mode for row in held} == {"AccessShareLock"}  # no transactionid, tuple or advisory lock either


def test_readiness_is_not_blocked_by_a_stream_advisory_lock_or_row_locks(db: Engine) -> None:
    with db.begin() as connection:
        worker = ready_scene(Scene(connection))
    with db.connect() as writer:
        txn = writer.begin()
        try:
            writer.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('registry-stream', 0))"))
            writer.execute(text("SELECT id FROM public.workers WHERE id = :w FOR UPDATE"), {"w": worker})
            writer.execute(
                text("SELECT id FROM public.provider_registrations WHERE worker_id = :w FOR UPDATE"), {"w": worker}
            )
            writer.execute(text("SELECT contract FROM public.indexer_checkpoints FOR UPDATE"))
            with db.connect() as reader, reader.begin():
                as_api(reader)
                reader.execute(text("SET LOCAL lock_timeout = '1s'"))
                started = time.monotonic()
                assert readiness(reader, [worker])[worker][0] == "READY"
                assert time.monotonic() - started < 1.0
        finally:
            txn.rollback()


def test_the_api_group_can_run_the_statement_with_only_the_migration_grants(db: Engine) -> None:
    """Runtime ACL proof on the test schema: the grants were applied from the migration files, nothing more."""
    with api_tx(db) as (connection, scene):
        worker = ready_scene(scene)
        as_api(connection)
        assert readiness(connection, [worker])[worker][0] == "READY"
        for denied in (
            "UPDATE public.indexer_stream_verifications SET verified_at = clock_timestamp()",  # Indexer-only write
            "DELETE FROM public.provider_registrations",  # nobody holds DELETE
        ):
            with pytest.raises(DBAPIError), connection.begin_nested():
                connection.execute(text(denied))


def test_unreadable_quarantine_column_is_an_error_not_a_ready(db: Engine) -> None:
    with api_tx(db) as (connection, scene):
        worker = ready_scene(scene)
        connection.execute(text(f"REVOKE SELECT (quarantine_reason) ON public.indexer_checkpoints FROM {API}"))
        as_api(connection)
        with pytest.raises(DBAPIError) as raised:
            readiness(connection, [worker])
        assert getattr(raised.value.orig, "sqlstate", None) == "42501"  # the isolation designs map this to UNKNOWN


# ------------------------------------------------------------------------------------------- failure isolation
# Design B is selected (DEC-P3-DCATALOG-READINESS-FINAL-02 section 4): a separate bounded read-only readiness session
# after the baseline read released its connection. ``page_with_savepoint`` (design A) is a REJECTED ALTERNATIVE; its
# tests stay below the B tests as documented controls only.
@dataclass(frozen=True)
class Page:
    """What a handler holds after the demonstration read: the baseline rows and one state per Worker."""

    listings: list[tuple[UUID, UUID]]
    states: dict[UUID, str]
    ancillary_failed: bool
    snapshots_shared: bool
    evaluated_at: datetime | None = None  # set only when the readiness statement actually evaluated rows


class BaselineFailure(Exception):
    """A true baseline Listing fault. The handler maps it to 503; readiness is never consulted."""


def _baseline(connection: Connection, limit: int) -> list[tuple[UUID, UUID]]:
    try:
        return [(r.listing_id, r.worker_id) for r in connection.execute(text(BASELINE_SQL), {"limit": limit})]
    except DBAPIError as error:
        raise BaselineFailure from error


def _states(workers: list[UUID], rows: dict[UUID, tuple[str, str]] | None) -> dict[UUID, str]:
    """Missing, errored or unreadable readiness is UNKNOWN. Nothing is ever promoted to READY here."""
    return {w: (rows[w][0] if rows is not None and w in rows else "UNKNOWN") for w in workers}


def page_with_savepoint(connection: Connection, limit: int, *, isolation: str | None = None) -> Page:
    """Design A: baseline statement, then the readiness statement inside a SAVEPOINT of the same transaction."""
    with connection.begin():
        as_api(connection)
        if isolation is not None:
            connection.execute(text(f"SET TRANSACTION ISOLATION LEVEL {isolation}"))
        listings = _baseline(connection, limit)
        workers = sorted({w for _, w in listings}, key=str)
        rows: dict[UUID, tuple[str, str]] | None
        try:
            with connection.begin_nested():  # SAVEPOINT; an error rolls back to it and the transaction stays usable
                rows = readiness(connection, workers)
            failed = False
        except DBAPIError:
            rows, failed = None, True
        return Page(listings, _states(workers, rows), failed, isolation == "REPEATABLE READ")


def page_with_second_session(engine: Engine, limit: int, *, timeout_ms: int | None = None) -> Page:
    """Design B: the baseline transaction ends first; readiness runs on its own connection and transaction.

    The ancillary session is read-only and bounded by ``statement_timeout`` when one is injected. ``evaluated_at`` is
    taken from the evaluated rows only: a failure, a timeout or an over-large page yields None and UNKNOWN states.
    """
    with engine.connect() as baseline, baseline.begin():
        as_api(baseline)
        listings = _baseline(baseline, limit)
    workers = sorted({w for _, w in listings}, key=str)  # the baseline connection is already back in the pool here
    rows: dict[UUID, tuple[str, str]] | None
    evaluated_at: datetime | None = None
    try:
        with engine.connect() as ancillary, ancillary.begin():
            ancillary.execute(text("SET TRANSACTION READ ONLY"))
            if timeout_ms is not None:
                ancillary.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))
            result = readiness_rows(ancillary, workers)
            rows = {row.worker_id: (row.state, row.basis) for row in result}
            evaluated_at = result[0].evaluated_at if result else None
        failed = False
    except DBAPIError:
        rows, failed, evaluated_at = None, True, None
    return Page(listings, _states(workers, rows), failed, False, evaluated_at)


@contextmanager
def committed_fault(engine: Engine, apply: str, restore: str) -> Iterator[None]:
    with engine.begin() as connection:
        for statement in apply.split(";"):
            connection.execute(text(statement))
    try:
        yield
    finally:
        with engine.begin() as connection:
            for statement in restore.split(";"):
                connection.execute(text(statement))


FAULTS = {
    "permission": (
        f"REVOKE SELECT (quarantine_reason) ON public.indexer_checkpoints FROM {API}",
        f"GRANT SELECT (quarantine_reason) ON public.indexer_checkpoints TO {API}",
    ),
    "pre-0025 table missing": (
        "ALTER TABLE public.indexer_stream_verifications RENAME TO indexer_stream_verifications_off",
        "ALTER TABLE public.indexer_stream_verifications_off RENAME TO indexer_stream_verifications",
    ),
    "column missing": (
        "ALTER TABLE public.indexer_checkpoints RENAME COLUMN quarantine_reason TO quarantine_reason_off",
        "ALTER TABLE public.indexer_checkpoints RENAME COLUMN quarantine_reason_off TO quarantine_reason",
    ),
    "evidence table denied": (
        f"REVOKE SELECT ON public.indexer_stream_verifications FROM {API}",
        (
            f"GRANT SELECT ({', '.join(sorted(READ_COLUMNS['indexer_stream_verifications']))})"
            f" ON public.indexer_stream_verifications TO {API}"
        ),
    ),
    "hold column unreadable": (
        f"REVOKE SELECT ON public.workers FROM {API}; GRANT SELECT (id) ON public.workers TO {API}",
        f"REVOKE SELECT (id) ON public.workers FROM {API}; GRANT SELECT ON public.workers TO {API}",
    ),
}


def seed_page(engine: Engine, count: int = 5) -> list[UUID]:
    with engine.begin() as connection:
        scene = Scene(connection)
        scene.stream()
        workers = []
        for index in range(count):
            worker = scene.worker()
            scene.registration(worker)
            scene.listing(worker, age_seconds=index)
            workers.append(worker)
        return workers


# ----------------------------------------------------------------------------- design B (selected) primary tests
class PoolWatch:
    """Counts connections checked out of one pool at the same time (a second checkout while the first is held)."""

    def __init__(self, engine: Engine) -> None:
        self.outstanding = 0
        self.maximum = 0
        self.checkouts = 0
        self._lock = threading.Lock()
        event.listen(engine, "checkout", self._out)
        event.listen(engine, "checkin", self._in)

    def _out(self, *_args: object) -> None:
        with self._lock:
            self.outstanding += 1
            self.checkouts += 1
            self.maximum = max(self.maximum, self.outstanding)

    def _in(self, *_args: object) -> None:
        with self._lock:
            self.outstanding -= 1


def test_design_b_sequential_pool_behaviour_with_a_pool_of_one_never_holds_two_checkouts(db: Engine) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.pool import QueuePool

    seed_page(db)
    single = create_engine(
        db.url, poolclass=QueuePool, pool_size=1, max_overflow=0, pool_timeout=2, connect_args={"connect_timeout": 5}
    )
    try:
        watch = PoolWatch(single)
        page = page_with_second_session(single, 10)
        assert not page.ancillary_failed and set(page.states.values()) == {"READY"}
        assert watch.checkouts == 2 and watch.maximum == 1 and watch.outstanding == 0
        faulted_apply, faulted_restore = FAULTS["permission"]
        with committed_fault(db, faulted_apply, faulted_restore):
            page = page_with_second_session(single, 10)  # the pool is still usable after an ancillary fault
        assert page.ancillary_failed and watch.maximum == 1 and watch.outstanding == 0
        assert not page_with_second_session(single, 10).ancillary_failed
    finally:
        single.dispose()


def test_design_b_connection_level_failure_in_the_readiness_session_keeps_the_baseline_and_recovers(db: Engine) -> None:
    from sqlalchemy import create_engine

    workers = seed_page(db)
    healthy = page_with_second_session(db, 10)
    victim = create_engine(db.url, connect_args={"connect_timeout": 5})

    def kill_backend_before_readiness(_connection: object, cursor: object, statement: str, *_rest: object) -> None:
        if "AS now_ts" not in statement:
            return
        pid = cursor.connection.info.backend_pid  # type: ignore[attr-defined]
        with db.connect() as killer:
            killer.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
            for _ in range(100):
                if not killer.execute(text("SELECT 1 FROM pg_stat_activity WHERE pid = :p"), {"p": pid}).first():
                    break
                time.sleep(0.05)

    try:
        event.listen(victim, "before_cursor_execute", kill_backend_before_readiness)
        page = page_with_second_session(victim, 10)
        event.remove(victim, "before_cursor_execute", kill_backend_before_readiness)
        assert page.ancillary_failed and page.evaluated_at is None  # nothing fabricated
        assert set(page.states.values()) == {"UNKNOWN"} and page.listings == healthy.listings
        assert len(page.listings) == len(workers)
        recovered = page_with_second_session(victim, 10)  # the dead connection was discarded, not reused
        assert not recovered.ancillary_failed and set(recovered.states.values()) == {"READY"}
    finally:
        victim.dispose()


@pytest.mark.parametrize("fault", sorted(FAULTS))
def test_design_b_denied_or_missing_ancillary_schema_leaves_the_baseline_unchanged_and_never_fabricates_time(
    db: Engine, fault: str
) -> None:
    seed_page(db)
    healthy = page_with_second_session(db, 10)
    assert not healthy.ancillary_failed and healthy.evaluated_at is not None
    apply, restore = FAULTS[fault]
    with committed_fault(db, apply, restore):
        faulted = page_with_second_session(db, 10)
    assert faulted.ancillary_failed and faulted.evaluated_at is None
    assert set(faulted.states.values()) == {"UNKNOWN"}
    assert faulted.listings == healthy.listings  # the baseline rows are identical to the healthy page
    assert not page_with_second_session(db, 10).ancillary_failed  # restored


def test_design_b_timeout_bounds_a_blocked_readiness_statement_and_maps_to_unknown(db: Engine) -> None:
    """A lock held on the evidence table blocks only the ancillary session; ``statement_timeout`` ends it. The baseline
    does not touch that table and is not delayed. The 200 ms value is a test input, not a proposed parameter."""
    workers = seed_page(db)
    with db.connect() as blocker:
        txn = blocker.begin()
        try:
            blocker.execute(text("LOCK TABLE public.indexer_stream_verifications IN ACCESS EXCLUSIVE MODE"))
            started = time.monotonic()
            page = page_with_second_session(db, 10, timeout_ms=200)
            elapsed = time.monotonic() - started
        finally:
            txn.rollback()
    assert page.ancillary_failed and page.evaluated_at is None and set(page.states.values()) == {"UNKNOWN"}
    assert len(page.listings) == len(workers) and elapsed < 5.0
    assert not page_with_second_session(db, 10, timeout_ms=200).ancillary_failed  # no lingering lock


def test_design_b_bounded_statement_count_one_set_based_query_in_a_read_only_session(db: Engine) -> None:
    workers = seed_page(db, 101)
    issued: list[str] = []

    def record(_connection: object, _cursor: object, statement: str, *_rest: object) -> None:
        issued.append(statement)

    event.listen(db, "before_cursor_execute", record)
    try:
        page = page_with_second_session(db, 101)
    finally:
        event.remove(db, "before_cursor_execute", record)
    assert len(page.listings) == len(workers) == 101 and set(page.states.values()) == {"READY"}
    queries = [s for s in issued if not s.upper().startswith(("SET ", "BEGIN", "COMMIT", "ROLLBACK"))]
    assert sum("gpu_listings" in s for s in queries) == 1 and sum("AS now_ts" in s for s in queries) == 1
    assert len(queries) == 2  # one baseline plus ONE readiness query for 101 Workers: no N+1, no nested lookups
    assert "SET TRANSACTION READ ONLY" in issued  # the readiness session is declared read-only


def test_design_b_evaluated_at_is_the_database_clock_of_the_evaluated_rows_only(db: Engine) -> None:
    seed_page(db, 102)
    with db.connect() as probe:
        before = probe.execute(text("SELECT clock_timestamp()")).scalar_one()
        page = page_with_second_session(db, 10)
        after = probe.execute(text("SELECT clock_timestamp()")).scalar_one()
    assert page.evaluated_at is not None and before <= page.evaluated_at <= after
    oversized = page_with_second_session(db, 102)  # 102 Worker ids: the statement returns no rows
    assert len(oversized.listings) == 102 and not oversized.ancillary_failed
    assert oversized.evaluated_at is None and set(oversized.states.values()) == {"UNKNOWN"}


# ------------------------------------------------------------ design A (REJECTED ALTERNATIVE): documented controls only


def test_savepoint_design_healthy_page_is_one_baseline_plus_one_readiness_statement(db: Engine) -> None:
    workers = seed_page(db)
    issued: list[str] = []
    with db.connect() as connection:
        event.listen(connection, "before_cursor_execute", lambda *args: issued.append(args[2]))
        page = page_with_savepoint(connection, 10)
    assert not page.ancillary_failed and set(page.states.values()) == {"READY"} and len(page.listings) == len(workers)
    assert sum("AS now_ts" in s for s in issued) == 1 and sum("gpu_listings" in s for s in issued) == 1
    extra = [s for s in issued if "now_ts" not in s and "gpu_listings" not in s]
    assert [s.split()[0].upper() for s in extra if not s.upper().startswith("SET LOCAL")] == ["SAVEPOINT", "RELEASE"]


@pytest.mark.parametrize("fault", sorted(FAULTS))
def test_savepoint_design_ancillary_fault_keeps_the_baseline_and_yields_unknown(db: Engine, fault: str) -> None:
    workers = seed_page(db)
    apply, restore = FAULTS[fault]
    with committed_fault(db, apply, restore), db.connect() as connection:
        page = page_with_savepoint(connection, 10)
        # the same connection is still usable after the page: the savepoint, not the transaction, absorbed it
        assert connection.execute(text("SELECT 1")).scalar_one() == 1
    assert page.ancillary_failed and len(page.listings) == len(workers)
    assert set(page.states.values()) == {"UNKNOWN"}  # never READY after a fault


def test_control_without_a_savepoint_the_same_fault_poisons_the_transaction(db: Engine) -> None:
    """Why TV1 is right: an error in the readiness statement aborts the whole transaction, baseline included."""
    seed_page(db)
    apply, restore = FAULTS["permission"]
    with committed_fault(db, apply, restore), db.connect() as connection, connection.begin():
        as_api(connection)
        listings = _baseline(connection, 10)
        assert listings
        with pytest.raises(DBAPIError):
            readiness(connection, [w for _, w in listings])
        with pytest.raises(DBAPIError) as raised:  # even a trivial statement now fails: the page would be lost
            connection.execute(text("SELECT 1"))
        assert getattr(raised.value.orig, "sqlstate", None) == "25P02"


def test_savepoint_design_lock_wait_on_a_table_is_bounded_and_ancillary(db: Engine) -> None:
    """A migration-style ACCESS EXCLUSIVE lock blocks only the readiness statement, and a timeout ends it as UNKNOWN."""
    seed_page(db)
    with db.connect() as blocker:
        txn = blocker.begin()
        try:
            blocker.execute(text("LOCK TABLE public.indexer_stream_verifications IN ACCESS EXCLUSIVE MODE"))
            with db.connect() as connection, connection.begin():
                as_api(connection)
                connection.execute(text("SET LOCAL lock_timeout = '200ms'"))
                listings = _baseline(connection, 10)  # not blocked: the baseline does not touch the table
                with pytest.raises(DBAPIError) as raised, connection.begin_nested():
                    readiness(connection, [w for _, w in listings])
                assert getattr(raised.value.orig, "sqlstate", None) == "55P03"
                assert connection.execute(text("SELECT 1")).scalar_one() == 1
        finally:
            txn.rollback()


def test_savepoint_design_true_baseline_fault_is_a_baseline_failure_and_skips_readiness(db: Engine) -> None:
    seed_page(db)
    issued: list[str] = []
    with (
        committed_fault(
            db,
            "ALTER TABLE public.gpu_listings RENAME TO gpu_listings_off",
            "ALTER TABLE public.gpu_listings_off RENAME TO gpu_listings",
        ),
        db.connect() as connection,
    ):
        event.listen(connection, "before_cursor_execute", lambda *args: issued.append(args[2]))
        with pytest.raises(BaselineFailure):  # the handler turns this into 503
            page_with_savepoint(connection, 10)
    assert not any("AS now_ts" in s for s in issued)


def test_savepoint_design_snapshot_semantics_read_committed_vs_repeatable_read(db: Engine) -> None:
    """Under READ COMMITTED each statement has its own snapshot, so readiness can be newer than the baseline page. With
    REPEATABLE READ both share one snapshot. The Listing UoW is READ COMMITTED today (``listings.py``), so sharing
    needs a different isolation contract: a decision, not made here."""
    workers = seed_page(db, 2)

    def run(isolation: str | None) -> str:
        with db.connect() as connection, connection.begin():
            as_api(connection)
            if isolation is not None:
                connection.execute(text(f"SET TRANSACTION ISOLATION LEVEL {isolation}"))
            listings = _baseline(connection, 10)
            with db.begin() as other:  # a committed change between the two statements
                other.execute(text("UPDATE public.workers SET security_hold = true WHERE id = :w"), {"w": workers[0]})
            try:
                with connection.begin_nested():
                    states = readiness(connection, [w for _, w in listings])
                return states[workers[0]][0]
            finally:
                with db.begin() as other:
                    other.execute(
                        text("UPDATE public.workers SET security_hold = false WHERE id = :w"), {"w": workers[0]}
                    )

    assert run(None) == "NOT_READY"  # READ COMMITTED: the later statement sees the committed hold
    assert run("REPEATABLE READ") == "READY"  # shared snapshot: consistent with the baseline, older than the hold


@pytest.mark.parametrize("fault", sorted(FAULTS))
def test_second_session_design_ancillary_fault_keeps_the_baseline_and_yields_unknown(db: Engine, fault: str) -> None:
    workers = seed_page(db)
    apply, restore = FAULTS[fault]
    with committed_fault(db, apply, restore):
        page = page_with_second_session(db, 10)
    assert page.ancillary_failed and len(page.listings) == len(workers)
    assert set(page.states.values()) == {"UNKNOWN"}


def test_second_session_design_healthy_page_and_true_baseline_fault(db: Engine) -> None:
    workers = seed_page(db)
    page = page_with_second_session(db, 10)
    assert not page.ancillary_failed and set(page.states.values()) == {"READY"} and len(page.listings) == len(workers)
    with (
        committed_fault(
            db,
            "ALTER TABLE public.gpu_listings RENAME TO gpu_listings_off",
            "ALTER TABLE public.gpu_listings_off RENAME TO gpu_listings",
        ),
        pytest.raises(BaselineFailure),
    ):
        page_with_second_session(db, 10)


def test_second_session_design_needs_two_connections_so_it_must_not_hold_one_while_waiting_for_the_other(
    db: Engine,
) -> None:
    """The baseline connection is returned before the readiness connection is requested: with a pool of size one the
    sequence still completes (no hold-and-wait). A design that nested the two would deadlock here."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import QueuePool

    seed_page(db)
    single = create_engine(
        db.url, poolclass=QueuePool, pool_size=1, max_overflow=0, pool_timeout=2, connect_args={"connect_timeout": 5}
    )
    try:
        page = page_with_second_session(single, 10)
        assert not page.ancillary_failed and set(page.states.values()) == {"READY"}
    finally:
        single.dispose()


def test_concurrent_pages_do_not_block_each_other_or_a_stream_writer(db: Engine) -> None:
    seed_page(db, 5)
    barrier = threading.Barrier(4)

    def run() -> Page:
        barrier.wait(timeout=10)
        return page_with_second_session(db, 10)

    with db.connect() as writer:
        txn = writer.begin()
        try:
            writer.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('registry-stream', 0))"))
            writer.execute(text("UPDATE public.indexer_stream_verifications SET verified_at = clock_timestamp()"))
            with ThreadPoolExecutor(max_workers=4) as pool:
                pages = [f.result(timeout=20) for f in [pool.submit(run) for _ in range(4)]]
        finally:
            txn.rollback()
    assert all(not p.ancillary_failed and set(p.states.values()) == {"READY"} for p in pages)


def test_helpers_never_promote_a_missing_row_to_ready() -> None:
    worker = uuid4()
    assert _states([worker], None) == {worker: "UNKNOWN"}
    assert _states([worker], {}) == {worker: "UNKNOWN"}
    assert _states([worker], {worker: ("READY", "FRESH_ACTIVE")}) == {worker: "READY"}
